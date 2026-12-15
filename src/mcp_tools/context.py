"""What one MCP server instance serves, and how it opens it (#984 Wave 0).

A :class:`ServerContext` is built once per server instance and handed to
``mcp_server.build_server``. It names the data folder and a
``profile_resolver``: a callable returning the :class:`ServedProfile` this
connection serves, or raising :class:`ProfileUnavailable` with a sentence a
student can act on.

* **stdio** (:func:`stdio_context`): ``--profile`` if given, else WIMI's own
  launch rule (``app.profile_choice``), resolved on the first call and then
  kept, so one connection serves one profile.
* **in-app** (built by ``McpServerBridgeMixin``): the profile open in the
  GUI, re-read on every call, so a profile switch is followed at once.

Every tool opens the served profile with :func:`open_served_profile`, which
uses ``UserDatabase(..., read_only=True)``: no migrations, no writes on open
or close, and a ``sqlite3`` authorizer that refuses INSERT, UPDATE, DELETE
and DDL on that connection. The connection is closed after each call, so
the server never holds a profile's file open between calls -- on Windows a
held handle is what stops a profile being replaced (#151, #124). DURING a
call it does hold one, so the in-app server carries a :class:`ProfileGate`:
the code that replaces the open profile pauses it, which waits for calls in
flight to finish and refuses new ones until the replace is done.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Optional, Sequence, Tuple, Union

__all__ = [
    "LoopRunScope", "ProfileGate", "ProfileUnavailable", "ServedProfile", "ServerContext",
    "open_served_profile", "open_master_read_only", "stdio_context",
    "stdio_profile_resolver", "student_messages_of", "open_session_of", "turn_policy_of",
]


class ProfileUnavailable(Exception):
    """No profile can be served. ``code`` is stable; the message is a
    sentence for the student, naming what to do."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class ProfileGate:
    """Keeps the in-app server's calls off a profile that is being replaced.

    Each call holds the gate for as long as it has the profile open
    (:meth:`call`). :meth:`paused` waits until no call holds it, then refuses
    new calls with ``profile_being_replaced`` until it is left. Without it,
    ``keep_remote`` replacing the open profile could meet a server call that
    still had the file open, and on Windows ``os.replace`` refuses a file
    something holds open, so the student's "use the newer copy" failed.
    """

    #: How long :meth:`paused` waits for calls in flight. A call is normally
    #: well under a second; past this the replace goes ahead, and on Windows
    #: may then be refused and rolled back as it would have been before.
    DRAIN_TIMEOUT_S = 15.0

    def __init__(self):
        self._cond = threading.Condition()
        self._in_flight = 0
        self._paused = 0

    @contextmanager
    def call(self):
        with self._cond:
            if self._paused:
                raise ProfileUnavailable(
                    'profile_being_replaced',
                    "WIMI is replacing this profile with another copy right "
                    "now. Try again in a moment.",
                )
            self._in_flight += 1
        try:
            yield
        finally:
            with self._cond:
                self._in_flight -= 1
                self._cond.notify_all()

    @contextmanager
    def paused(self, timeout: Optional[float] = None):
        """Refuse new calls and wait for the ones in flight; returns whether
        they all finished in time."""
        with self._cond:
            self._paused += 1
            drained = self._cond.wait_for(
                lambda: self._in_flight == 0,
                self.DRAIN_TIMEOUT_S if timeout is None else timeout)
        try:
            yield drained
        finally:
            with self._cond:
                self._paused -= 1


@dataclass(frozen=True)
class ServedProfile:
    """The profile a call is answered from.

    ``chosen_by`` says how it was picked: ``'open_in_wimi'`` (in-app),
    ``'--profile'``, ``'last_used'`` or ``'only_profile'`` (stdio).
    """
    user_id: int
    username: str
    db_path: Path
    device_id: Optional[str]
    chosen_by: str


def _default_dev_tools() -> bool:
    # Answer 10 on #984: the developer tools exist in a checkout and a test
    # build, never in a release build -- the same predicate that gates the
    # remote debugger (#144).
    from app.cli import test_mode_allowed
    return test_mode_allowed()


@dataclass
class ServerContext:
    """Everything a server instance needs that is not a tool.

    ``connection_policy`` is ``'read_only'`` in Wave 0: every profile
    connection refuses all writes. Wave 1 adds the policy that allows rows
    in the two proposal tables and nothing else.
    """
    app_data_dir: Path
    profile_resolver: Callable[[], ServedProfile]
    transport: str = 'stdio'
    dev_tools: bool = field(default_factory=_default_dev_tools)
    connection_policy: str = 'read_only'
    #: The in-app server's :class:`ProfileGate`; ``None`` on stdio, where
    #: the profile is never replaced from inside this process.
    gate: Optional[ProfileGate] = None
    #: The student's own messages in the conversation this server answers
    #: (decision 14 on #984), as a callable returning them, or a list.
    #: The in-app panel fills it (Wave 6); an outside client's conversation
    #: is invisible to WIMI, so it stays ``None`` and an entry's explanation
    #: and reflection are labelled on the card instead of checked.
    student_messages: Optional[Union[Callable[[], Sequence[str]], Sequence[str]]] = None
    #: The window's screen driver (#984 Wave 5), as a callable returning
    #: it or ``None``, read on every call. ``None`` on stdio and on any
    #: server with no window: every screen tool then answers "screen
    #: control not available".
    screen: Optional[Callable[[], object]] = None
    # ``screen_origin`` ('mcp' or 'panel') stood here until #1104: an
    # outside client's move was an OFFER the student pressed "Go there" on
    # (#984 answer 18). The owner replaced that with "move at once" for every
    # client (2026-11-23), so nothing read the field any more and it went.
    #: Who files this server's proposals, stamped on every batch as
    #: ``assistant_batches.origin_kind``: ``'mcp'`` (an outside client, the
    #: default) or ``'panel'`` (WIMI's own assistant panel, #984 Wave 6).
    #: The review list labels each batch with it.
    origin_kind: str = 'mcp'
    #: The review session the window's entry form is on (#831 Wave 4), as
    #: a callable returning its id or ``None``. The in-app panel fills it
    #: with the conversation's snapshot, copied on the GUI thread when the
    #: student pressed Send; ``prepare_block_results`` uses it when no
    #: session is named. An outside client has none and must name one.
    open_session: Optional[Callable[[], Optional[int]]] = None
    #: The assistant's memory (#1089), as a callable ``memory(op, args)``
    #: returning a dict, called on a worker thread. The in-app panel fills
    #: it with its GUI-thread hop, which writes through the window's own
    #: connection, and since #1104 the in-app SSE / Streamable HTTP server
    #: fills it with the same kind of hop for outside clients
    #: (``McpServerBridgeMixin._outside_memory_hop``). stdio never has it,
    #: and the memory tools are registered only where it is set
    #: (``mcp_tools.assistant_memory``). It never widens the read-only
    #: reader or the proposal writer.
    memory: Optional[Callable[[str, dict], dict]] = None
    #: The direct-change hop (#1117 Wave 2), as a callable
    #: ``apply(proposal_id, who)`` returning a dict, called on a worker
    #: thread right after a proposing tool has recorded its row. It applies
    #: the change on the GUI thread, through the window's own connection
    #: (``ProposalsMixin.apply_direct``), and for a removal waits for the
    #: student's Accept or Reject with no time limit
    #: (``app.assistant.direct_changes``). The panel fills it with its
    #: hop, the in-app SSE / Streamable HTTP server with
    #: ``McpServerBridgeMixin._outside_apply_hop``. stdio never has it, so
    #: a change filed there stays pending in the review list. It never
    #: widens the proposal writer: the GUI's connection does the writing.
    apply: Optional[Callable[[int, dict], dict]] = None
    #: The image hop (#1153 Wave 3), as a callable ``media(action, args)``
    #: returning a dict, called on a worker thread by the image tools
    #: (``mcp_tools.images``): ``save`` writes an assistant's checked image
    #: as a media file, ``release`` and ``discard`` remove one no change
    #: needs (``app.assistant.media_release.media_op``). The panel and the
    #: in-app server fill it with a GUI-thread hop that uses the window's
    #: own ``MediaManager``, in the profile the call was made for. stdio
    #: leaves it ``None`` and the tools use a ``MediaManager`` of their own
    #: for the served profile. No database row is written through it.
    media: Optional[Callable[[str, dict], dict]] = None
    #: The loop run this server answers one question of (#1102 Wave 1), or
    #: ``None`` for an ordinary conversation. Set only by the run driver's
    #: own session (``app.assistant.loop_runs``). While it is set
    #: :func:`mcp_tools.proposals.propose` files every change into the
    #: run's batch, refuses a removal (decision 8), refuses an entry outside
    #: the run's review session or a new session (decision 6), and in a
    #: metadata-only run refuses copied text (decision 1).
    loop_run: Optional["LoopRunScope"] = None
    #: The turn policy the server applies around each tool call (#1193
    #: Wave 1): an ``app.assistant.engines.TurnPolicy``, or a callable
    #: returning the current one or ``None``, read on every call. Set, the
    #: server asks it before each call (a refusal comes back as an error
    #: result and the tool does not run) and passes each result through it
    #: (the repetition guard's note), as WIMI's own loop does. For an engine
    #: whose loop WIMI cannot hook (the ChatGPT plan, Wave 4); ``None``
    #: everywhere until then. :func:`turn_policy_of` reads it.
    turn_policy: Optional[object] = None
    #: The panel's questions hop (#1193 Wave 8), as a callable
    #: ``ask_user(questions)`` returning the tool's reply as a dict, called
    #: on a worker thread. It draws the questions in the assistant panel and
    #: waits for the student's answers with no time limit
    #: (``app.assistant.questions.QuestionWaits``). Only the panel fills it,
    #: and ``ask_user`` is registered on the panel transport alone (owner,
    #: Q11 on #1193: "No, panel only"); with it ``None`` the tool refuses.
    ask_user: Optional[Callable[[list], dict]] = None
    #: The panel's progress hop (#1193 Wave 9), as a callable
    #: ``progress(action, args)`` returning the tool's reply as a dict, with
    #: ``action`` ``"set"`` (``{"title", "steps"}``) or ``"mark"``
    #: (``{"step", "state"}``). It changes the list the panel's
    #: ``Conversation`` holds and redraws it in the panel
    #: (``app.assistant.progress``). Only the panel fills it, and the two
    #: progress tools are registered on the panel transport alone, never on
    #: a run's question (``mcp_tools.progress``).
    progress: Optional[Callable[[str, dict], dict]] = None
    #: The Anki hop (#1203 Wave 1), as a callable ``anki(work, port,
    #: timeout=None)`` returning ``work(client)``'s answer, called on a tool's
    #: worker thread. It runs ``work`` on the window's one Anki worker
    #: (``AnkiBridgeMixin._assistant_anki_hop``), so the assistant's calls
    #: queue behind the page's and never race them. The panel and the in-app
    #: server fill it; stdio leaves it ``None`` and builds its own client
    #: (``mcp_tools.anki_access.run_anki``). It touches no database.
    anki: Optional[Callable[..., object]] = None


def turn_policy_of(ctx) -> Optional[object]:
    """The turn policy in force for ``ctx`` right now, or ``None``."""
    value = getattr(ctx, 'turn_policy', None)
    if value is None:
        return None
    if callable(value) and not hasattr(value, 'before_tool'):
        return value()
    return value


@dataclass(frozen=True)
class LoopRunScope:
    """What a loop run fixes for each of its questions' MCP sessions."""
    run_id: int
    batch_id: int
    session_id: int
    #: ``'metadata'`` or ``'with_text'`` (decision 1, chosen per run).
    collect_mode: str = 'metadata'
    #: Who started the run: ``'panel'``, or an outside MCP client's cleaned
    #: label (#1102 Wave 3). An outside client's run asks its risky clicks
    #: on the pane's activity bar, as that client's own actions do (owner,
    #: #1102 comment 15625); a panel run asks in the panel.
    started_by: str = 'panel'

    @property
    def outside_client(self) -> Optional[str]:
        """The outside client that started the run, or ``None``."""
        who = (self.started_by or '').strip()
        return None if who in ('', 'panel') else who

    @classmethod
    def from_dict(cls, value) -> Optional["LoopRunScope"]:
        """A scope from the plain dict a run's conversation carries (the
        jobs thread may not import this module), or ``None``."""
        if isinstance(value, cls):
            return value
        if not isinstance(value, dict):
            return None
        try:
            return cls(run_id=int(value['run_id']), batch_id=int(value['batch_id']),
                       session_id=int(value['session_id']),
                       collect_mode=str(value.get('collect_mode') or 'metadata'),
                       started_by=str(value.get('started_by') or 'panel'))
        except (KeyError, TypeError, ValueError):
            return None


@contextmanager
def open_master_read_only(app_data_dir: Path):
    """``users.db`` in ``app_data_dir``, read-only, or ProfileUnavailable."""
    from database import MasterDatabase
    if not (Path(app_data_dir) / 'users.db').exists():
        raise ProfileUnavailable(
            'no_data_folder',
            f"There is no WIMI data in {app_data_dir}. Open WIMI and create "
            "a profile, or start the server with --app-data-dir pointing at "
            "WIMI's data folder.",
        )
    master = MasterDatabase(data_dir=app_data_dir, read_only=True)
    try:
        yield master
    finally:
        master.close()


_NO_CHOICE = {
    'always_ask': (
        "WIMI is set to ask which profile to open at launch, so the server "
        "cannot choose one. Start it with --profile <username>."
    ),
    'no_profiles': (
        "There are no profiles yet. Open WIMI and create one."
    ),
    'several_profiles': (
        "There are several profiles and none was used last. Start the "
        "server with --profile <username>, or open the one you want in WIMI "
        "once."
    ),
}


def _find_user(master, wanted: str):
    users = master.get_all_users()
    if wanted.isdigit():
        for user in users:
            if user.id == int(wanted):
                return user
    for user in users:
        if user.username == wanted:
            return user
    return None


def resolve_stdio_profile(app_data_dir: Path,
                          profile: Optional[str]) -> ServedProfile:
    """Pick the stdio server's profile: ``--profile`` or the launch rule.

    Never the first row of ``get_all_users()``, which is the newest profile.
    """
    from app.profile_choice import choose_startup_profile
    with open_master_read_only(app_data_dir) as master:
        if profile is not None:
            user = _find_user(master, profile)
            if user is None or user.account_status != 'active':
                raise ProfileUnavailable(
                    'unknown_profile',
                    f"No active profile is called {profile!r} in "
                    f"{app_data_dir}. Check the username given to --profile.",
                )
            chosen_by = '--profile'
        else:
            choice = choose_startup_profile(master)
            if choice.user is None:
                raise ProfileUnavailable(choice.reason, _NO_CHOICE[choice.reason])
            user, chosen_by = choice.user, choice.reason
        db_path = master.users_dir / user.database_filename
        device_id = master.get_device_id()
    if not db_path.exists():
        raise ProfileUnavailable(
            'profile_never_opened',
            f"The profile {user.username!r} has not been opened in WIMI yet. "
            "Open it in WIMI once, then try again.",
        )
    return ServedProfile(user.id, user.username, db_path, device_id, chosen_by)


def stdio_profile_resolver(app_data_dir: Path,
                           profile: Optional[str]) -> Callable[[], ServedProfile]:
    """A resolver that chooses on its first successful call and then keeps
    that profile for the life of the process: one connection, one profile.
    A failure is not kept, so a student who opens WIMI and creates the
    profile can retry without restarting the client."""
    chosen: list[ServedProfile] = []

    def resolve() -> ServedProfile:
        if not chosen:
            chosen.append(resolve_stdio_profile(app_data_dir, profile))
        return chosen[0]

    return resolve


def stdio_context(app_data_dir: Path, profile: Optional[str] = None,
                  dev_tools: Optional[bool] = None) -> ServerContext:
    ctx = ServerContext(
        app_data_dir=Path(app_data_dir),
        profile_resolver=stdio_profile_resolver(Path(app_data_dir), profile),
        transport='stdio',
    )
    if dev_tools is not None:
        ctx.dev_tools = dev_tools
    return ctx


@contextmanager
def open_served_profile(ctx: ServerContext) -> Iterator[Tuple[ServedProfile, object]]:
    """Resolve the served profile and open it read-only for one call."""
    from database import UserDatabase
    if ctx.connection_policy != 'read_only':  # pragma: no cover - Wave 1
        raise ValueError(f"unknown connection policy {ctx.connection_policy!r}")
    with (ctx.gate.call() if ctx.gate is not None else _no_gate()):
        served = ctx.profile_resolver()
        db = UserDatabase(
            served.db_path, served.user_id, served.username,
            device_id=served.device_id, read_only=True,
        )
        try:
            yield served, db
        finally:
            db.close()


@contextmanager
def _no_gate():
    yield


def open_session_of(ctx: ServerContext) -> Optional[int]:
    """The entry form's session from the panel's snapshot, or ``None``."""
    source = ctx.open_session
    if source is None:
        return None
    try:
        value = source() if callable(source) else source
    except Exception:  # noqa: BLE001 - a snapshot that cannot be read is none
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def student_messages_of(ctx: ServerContext) -> Optional[list]:
    """The student's messages, or ``None`` when this server has none to
    check against (every outside client)."""
    source = ctx.student_messages
    if source is None:
        return None
    messages = source() if callable(source) else source
    return [str(m) for m in (messages or [])]
