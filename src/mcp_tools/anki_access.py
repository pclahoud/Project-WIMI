"""How an MCP tool reaches Anki, and files a change to it (#1203 Wave 1).

Not a tool module: the Anki tools (Waves 2 to 5) call these.

* :func:`run_anki` runs ``work(client)`` against the student's AnkiConnect
  and answers what it returns. Where the server has a window
  (``ServerContext.anki``, the panel and the in-app server) the work runs on
  the window's one ``wimi-anki`` worker, queued behind the page's own Anki
  jobs; on stdio, which has no window and no worker, the tool's thread
  builds its own ``AnkiConnectClient`` (#1203 *Design, 8*: a read changes
  nothing, and AnkiConnect serves one request at a time). The port is the
  served profile's ``ankiconnect_port`` for this computer, read on the
  read-only connection without creating a row.
* :func:`propose_remote` is :func:`mcp_tools.proposals.propose` for an
  operation with ``Op.remote``: it first reads what the change reads
  (``RemoteSpec.read``) and the loaded Anki profile, and files the payload
  with them as ``observed`` and ``anki_profile``, so the card can be drawn
  and the fingerprint is real with no Anki call at filing. **When Anki does
  not answer, nothing is recorded** (*Design, 1*): the reply is
  ``anki_closed``.

Neither touches the window's database: the read-only connection is the
server's own, opened and closed for one call.

**The switches (#1203 Wave 2, owner's Q8: "No existing switch").** A read
needs ``assistant_anki_read_enabled``; a change needs
``assistant_anki_change_enabled`` **and** the read switch, because a change
starts with a read. Both are read fresh on every call, on the served
profile (:func:`anki_switch_refusal`). Neither ``anki_integration_enabled``
(the entry page's Anki panel) nor ``mcp_write_enabled`` (the assistant's
changes in WIMI) is consulted: Wave 1 gated changes on the latter until
these switches existed (owner, #1203 comment 16215: "OK until Wave 2").

**The capability probe (*Design, 1*).** A conversation's first Anki call
asks the add-on ``version``, ``apiReflect`` and ``getActiveProfile``, and
whether it speaks API v1, and keeps the answer for that MCP session
(:func:`probe`); a tool whose actions the add-on lacks answers
``anki_action_missing``. The answer is dropped when Anki stops answering,
so the next call asks again.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from mcp_tools.context import ProfileUnavailable, ServerContext, open_served_profile

__all__ = ["ANKI_ACTION_MISSING_CODE", "ANKI_CHANGES_OFF_CODE", "ANKI_CHANGES_OFF_MESSAGE",
           "ANKI_CLOSED_CODE", "ANKI_CLOSED_MESSAGE", "ANKI_READ_OFF_CODE",
           "ANKI_READ_OFF_MESSAGE", "ANKI_STOPPED_CODE", "ANKI_STOPPED_MESSAGE", "Probe",
           "anki_switch_refusal", "forget_probe", "stopped_refusal",
           "missing_message", "probe", "propose_remote", "run_anki",
           "served_switch_refusal"]

ANKI_CLOSED_CODE = "anki_closed"
ANKI_CLOSED_MESSAGE = ("Anki is not open, or AnkiConnect is not installed. "
                       "Open Anki and ask again.")

#: The two switches' refusals (#1203 Wave 2, owner's Q8). Each names the
#: Settings page, and says WIMI cannot turn it on: both are refused as
#: preference proposals (``PREFERENCE_REFUSALS``).
ANKI_READ_OFF_CODE = "anki_read_off"
ANKI_READ_OFF_MESSAGE = (
    "Reading the student's Anki is off on this computer. Only the student can "
    "turn it on: \"Let WIMI read your Anki cards\" in Settings, WIMI. Tell "
    "them where it is; do not try another way.")
ANKI_CHANGES_OFF_CODE = "anki_changes_off"
ANKI_CHANGES_OFF_MESSAGE = (
    "Nothing was changed. Changing the student's Anki is off on this "
    "computer. Only the student can turn it on: \"Let WIMI change your Anki "
    "cards\" in Settings, WIMI, which needs \"Let WIMI read your Anki cards\" "
    "on too. \"Let assistants make changes\" does not cover Anki.")

ANKI_ACTION_MISSING_CODE = "anki_action_missing"


def anki_switch_refusal(db, *, change: bool = False) -> Optional[Tuple[str, str]]:
    """``(code, message)`` when the student's switches refuse this call, else
    ``None``. A read needs the read switch; a change needs both (a change
    starts with a read). Read fresh from ``db``, which may be the server's
    read-only connection: neither check creates a row."""
    if not db.is_assistant_anki_read_enabled():
        if change:
            return ANKI_CHANGES_OFF_CODE, ANKI_CHANGES_OFF_MESSAGE
        return ANKI_READ_OFF_CODE, ANKI_READ_OFF_MESSAGE
    if change and not db.is_assistant_anki_change_enabled():
        return ANKI_CHANGES_OFF_CODE, ANKI_CHANGES_OFF_MESSAGE
    return None


def served_switch_refusal(ctx: ServerContext, *,
                          change: bool = False) -> Optional[Tuple[str, str]]:
    """:func:`anki_switch_refusal` on the served profile, opened for this
    one check. Raises ``ProfileUnavailable`` as :func:`open_served_profile`
    does."""
    with open_served_profile(ctx) as (_served, db):
        return anki_switch_refusal(db, change=change)


# -- the capability probe ----------------------------------------------------

class Probe:
    """What the add-on said about itself (``version``, ``apiReflect``,
    ``getActiveProfile`` and API v1), kept for one MCP session.

    ``actions`` is ``None`` when the add-on cannot say which actions it has
    (an add-on with no ``apiReflect``, or one whose ``apiReflect`` has no
    ``actions`` scope): then nothing is refused as missing, and an action
    the add-on lacks fails with Anki's own words when it is called."""

    __slots__ = ("version", "actions", "profile", "api_v1", "v1_methods")

    def __init__(self, version: Optional[int], actions: Optional[frozenset],
                 profile: Optional[str], api_v1: bool,
                 v1_methods: Optional[frozenset] = None):
        #: Legacy ``version``: the add-on's API version (6 on every current
        #: release), never its release number, which it reports nowhere.
        self.version = version
        self.actions = actions
        self.profile = profile
        self.api_v1 = api_v1
        self.v1_methods = v1_methods

    @property
    def can_reschedule(self) -> bool:
        """WIMI's minimum AnkiConnect check (#1203 comment 16706)."""
        from database.proposal_ops_anki_options import can_reschedule
        return can_reschedule(self.v1_methods)

    def missing(self, wanted: Iterable[str]) -> List[str]:
        if self.actions is None:
            return []
        return [name for name in wanted if name not in self.actions]


def _probe_key(ctx: ServerContext) -> tuple:
    from mcp_tools.proposals import served_key
    return ("anki_probe", served_key(ctx))


def _ask(client) -> Probe:
    from app.anki.errors import AnkiError, AnkiErrorKind
    version = client.version()
    try:
        names = client.api_reflect()
    except AnkiError as exc:
        if exc.kind is AnkiErrorKind.UNAVAILABLE:
            raise
        names = []  # an add-on with no apiReflect: it cannot say
    actions = frozenset(names) if names else None
    profile = client.active_profile()
    try:
        v1_methods = client.v1_methods()
    except AnkiError as exc:
        if exc.kind is AnkiErrorKind.UNAVAILABLE:
            raise
        v1_methods = None
    return Probe(version, actions, profile, v1_methods is not None, v1_methods)


def probe(ctx: ServerContext, session=None) -> Probe:
    """This MCP session's probe, asked on its first Anki call and kept.
    Raises ``AnkiError`` as :func:`run_anki` does, and forgets any kept
    answer when Anki does not answer."""
    from app.anki.errors import AnkiError, AnkiErrorKind
    from mcp_tools.proposals import notes_for
    notes, key = notes_for(ctx), _probe_key(ctx)
    kept = notes.get(session, key)
    if isinstance(kept, Probe):
        return kept
    try:
        found = run_anki(ctx, _ask)
    except AnkiError as exc:
        if exc.kind is AnkiErrorKind.UNAVAILABLE:
            forget_probe(ctx, session)
        raise
    notes.note(session, key, found)
    return found


def forget_probe(ctx: ServerContext, session=None) -> None:
    """Drop this session's probe (Anki stopped answering), so the next call
    asks the add-on again."""
    from mcp_tools.proposals import notes_for
    notes_for(ctx).note(session, _probe_key(ctx), None)


def missing_message(actions: Iterable[str]) -> str:
    names = ", ".join(actions)
    return (f"The student's AnkiConnect does not have {names}, which this needs. "
            "They can update AnkiConnect in Anki under Tools, Add-ons; until then "
            "WIMI cannot do this in Anki.")


def _port(ctx: ServerContext) -> int:
    with open_served_profile(ctx) as (_served, db):
        return db.ankiconnect_port_of_device()


def run_anki(ctx: ServerContext, work: Callable[[Any], Any], *,
             timeout: Optional[float] = None) -> Any:
    """``work(client)``'s answer. Raises ``AnkiError`` (Anki closed, Anki
    refused, no answer in time) and ``ProfileUnavailable`` as they are."""
    port = _port(ctx)
    hop = ctx.anki
    if hop is not None:
        return hop(work, port, timeout)
    from app.anki.client import AnkiConnectClient
    client = (AnkiConnectClient(port) if timeout is None
              else AnkiConnectClient(port, timeout=timeout))
    return work(client)


# -- read first (#1203 Design 7, #1193 Wave 7's mechanism) ----------------------
#
# Every change to an existing card, note or deck refuses unless this MCP
# session (one conversation) has read it with an anki_ read tool: a blind
# change to something the model never saw is the mistake this prevents, and
# it matters more with no cap on a change (owner's Q13). A change named by an
# Anki search counts as read when this conversation ran that same search.

_SEEN_KEY = "anki_seen"

#: The refusal's code, shared with the other read-first rules.
ANKI_READ_FIRST_CODE = "read_first"


def _seen(ctx: ServerContext, session) -> Dict[str, set]:
    from mcp_tools.proposals import notes_for, served_key
    notes, key = notes_for(ctx), (_SEEN_KEY, served_key(ctx))
    seen = notes.get(session, key)
    if not isinstance(seen, dict):
        seen = {"cards": set(), "notes": set(), "decks": set(),
                "card_searches": set(), "note_searches": set()}
        notes.note(session, key, seen)
    return seen


def _int(value) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def note_anki_read(ctx: ServerContext, session, tool: str, reply: Any) -> None:
    """Record the cards, notes, decks and searches an Anki read answered, for
    this session's later changes. ``reply`` is the read's answer (a dict)."""
    if not isinstance(reply, dict) or reply.get("error"):
        return
    seen = _seen(ctx, session)

    def walk(value):
        if isinstance(value, dict):
            for key in ("card_id", "cardId"):
                if _int(value.get(key)):
                    seen["cards"].add(_int(value[key]))
            for key in ("note_id", "noteId"):
                if _int(value.get(key)):
                    seen["notes"].add(_int(value[key]))
            for key in ("card_ids", "cards"):
                items = value.get(key)
                if isinstance(items, list):
                    seen["cards"].update(i for i in map(_int, items) if i)
            deck = value.get("deck")
            if isinstance(deck, str) and deck:
                seen["decks"].add(deck.lower())
            for deck in value.get("decks_using_it") or []:
                if isinstance(deck, str):
                    seen["decks"].add(deck.lower())
            for child in value.values():
                if isinstance(child, (dict, list)):
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(reply)
    # #1203 Wave 5: a deck's options and a note type are read first too, by
    # the read that shows them whole (the read-first rule for presets and
    # note types, *Design 7*).
    if tool == "anki_get_deck_options":
        for deck in [reply.get("deck"), *(reply.get("decks_using_it") or [])]:
            if isinstance(deck, str) and deck:
                seen.setdefault("deck_options", set()).add(deck.lower())
    if tool == "anki_get_note_type" and isinstance(reply.get("note_type"), str):
        seen.setdefault("note_types", set()).add(reply["note_type"].lower())
    query = reply.get("query")
    if isinstance(query, str) and query:
        if tool == "anki_find_cards":
            seen["card_searches"].add(query)
        elif tool == "anki_find_notes":
            seen["note_searches"].add(query)


def unread_refusal(ctx: ServerContext, session, *, cards=(), notes=(), decks=(),
                   card_search: Optional[str] = None,
                   note_search: Optional[str] = None,
                   deck_options=(), note_types=()) -> Optional[Tuple[str, str]]:
    """``(code, message)`` naming what this conversation has not read yet,
    or ``None`` when it has read all of it."""
    seen = _seen(ctx, session)
    if card_search is not None and card_search not in seen["card_searches"]:
        return ANKI_READ_FIRST_CODE, (
            "Nothing was changed. Run that search with anki_find_cards first, in "
            "this conversation, to see the cards it finds; then make the change.")
    if note_search is not None and note_search not in seen["note_searches"]:
        return ANKI_READ_FIRST_CODE, (
            "Nothing was changed. Run that search with anki_find_notes first, in "
            "this conversation, to see the notes it finds; then make the change.")
    unread = [c for c in cards if c not in seen["cards"]]
    if unread:
        return ANKI_READ_FIRST_CODE, (
            f"Nothing was changed. Read card {', '.join(map(str, unread[:10]))} first, "
            "in this conversation, with anki_get_cards or anki_find_cards; then make "
            "the change.")
    unread = [n for n in notes if n not in seen["notes"]]
    if unread:
        return ANKI_READ_FIRST_CODE, (
            f"Nothing was changed. Read note {', '.join(map(str, unread[:10]))} first, "
            "in this conversation, with anki_get_notes or anki_find_notes; then make "
            "the change.")
    unread = [d for d in decks if d.lower() not in seen["decks"]]
    if unread:
        return ANKI_READ_FIRST_CODE, (
            f"Nothing was changed. Look at the deck {unread[0]} first, in this "
            "conversation, with anki_list_decks or anki_get_deck_options; then make "
            "the change.")
    # #1203 Wave 5: a deck's options and a note type, read whole first.
    unread = [d for d in deck_options if d.lower() not in seen.get("deck_options", ())]
    if unread:
        return ANKI_READ_FIRST_CODE, (
            f"Nothing was changed. Read the options of the deck {unread[0]} first, in "
            "this conversation, with anki_get_deck_options; then make the change.")
    unread = [m for m in note_types if m.lower() not in seen.get("note_types", ())]
    if unread:
        return ANKI_READ_FIRST_CODE, (
            f"Nothing was changed. Read the note type {unread[0]} first, in this "
            "conversation, with anki_get_note_type; then make the change.")
    return None


#: An outside client's Anki read or change after the student pressed Stop on
#: the activity bar (owner's Q10: "the bar's Stop also stops their Anki
#: calls"). ``mcp_tools.anki.ANKI_STOPPED_MESSAGE`` is this same text.
ANKI_STOPPED_CODE = "stopped"
ANKI_STOPPED_MESSAGE = (
    "The student pressed Stop on WIMI's activity bar, so WIMI will not read "
    "or change their Anki for this app until they press Resume there. Do not "
    "try it another way; ask the student instead.")


def stopped_refusal(access) -> Optional[Tuple[str, str]]:
    """``(code, message)`` when ``access`` is an outside client the student
    stopped on the bar, else ``None``. The panel's own Stop is per turn and
    is a different thing (#1104)."""
    if access is not None and getattr(access, "is_outside", False) and access.stopped:
        return ANKI_STOPPED_CODE, ANKI_STOPPED_MESSAGE
    return None


def propose_remote(ctx: ServerContext, op_name: str, payload: Dict[str, Any], *,
                   access=None, tool: Optional[str] = None, **propose_kwargs) -> str:
    """Read what ``op_name`` changes from Anki, then file it through
    :func:`mcp_tools.proposals.propose` with ``observed`` and
    ``anki_profile`` in the payload. Returns the tool's JSON reply.

    ``access`` (``mcp_tools.pane_access.Access``, #1203 Wave 3, #1203
    comment 16258) is who is asking, where the server has a window. An
    outside client the student stopped on the activity bar is refused before
    Anki is asked anything, until Resume there (owner's Q10). Its read shows
    the pane while it runs, and its change is a line on the bar after, in the
    words ``tool``'s panel row uses
    (:func:`app.assistant.anki_actions.change_bar_line`)."""
    from contextlib import nullcontext

    from app.anki.errors import AnkiError, AnkiErrorKind
    from database import proposal_ops
    from mcp_tools.proposals import _error, propose

    try:
        op = proposal_ops.get(op_name)
    except proposal_ops.UnknownOperation as exc:
        return _error("unknown_operation", str(exc))
    if op.remote is None:
        return _error("not_anki", f"{op_name} is not a change in Anki.")
    spec = op.remote
    # #1203 Wave 2: the Anki switches, before Anki is asked anything.
    try:
        refusal = served_switch_refusal(ctx, change=True)
    except ProfileUnavailable as exc:
        return _error(exc.code, str(exc))
    if refusal is not None:
        return _error(*refusal)
    # #1203 Wave 3 (#1203 comment 16258): the bar's Stop refuses changes too.
    stopped = stopped_refusal(access)
    if stopped is not None:
        return _error(*stopped)
    asked = dict(payload or {})
    asked.pop("observed", None)  # only ever what WIMI read itself
    asked.pop("_wimi_tags", None)  # only ever what WIMI hands its own worker

    def read(client):
        return client.active_profile(), spec.read(client, asked)

    outside = access is not None and getattr(access, "is_outside", False)
    # The pane shows while Anki is read; not while a change that asks first
    # waits for the student, which has no time limit.
    with access.acting() if outside else nullcontext():
        try:
            profile, state = run_anki(ctx, read)
        except ProfileUnavailable as exc:
            return _error(exc.code, str(exc))
        except AnkiError as exc:
            if exc.kind is AnkiErrorKind.UNAVAILABLE:
                return _error(ANKI_CLOSED_CODE, ANKI_CLOSED_MESSAGE)
            return _error("anki_failed", "Nothing was changed. Anki refused while WIMI "
                                         f"was reading it: {exc.detail or exc.kind.value}")
        except ValueError as exc:  # the spec refusing what it was asked to read
            return _error("proposal_refused", f"Nothing was changed. {exc}")
    reply = propose(ctx, op_name, {**asked, "observed": state, "anki_profile": profile},
                    **propose_kwargs)
    if outside and tool and getattr(access, "outside", None) is not None:
        from app.assistant.anki_actions import change_bar_line
        line = change_bar_line(tool, payload, reply)
        if line:
            access.outside.record(access.client, line)
    return reply
