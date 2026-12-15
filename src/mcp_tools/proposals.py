"""The MCP server's write path (#984 Wave 1; direct changes since #1117 Wave 2).

Every change an assistant asks for becomes a row in WIMI's proposal store.
Since #1117 (owner, 2026-11-24: "i meant everything") WIMI then makes the
change at once where a window is open, marks it "Entered by the AI
assistant" and keeps a one-press undo; a removal asks the student first.
The row is the record of what the assistant did and how to undo it. This
module holds the server's half:

* :func:`propose` -- the one helper every proposing tool goes through.
  It reads the write switch FRESH on every call (so stdio follows a change
  in Settings with no restart), validates on the read-only connection, and
  only then opens a short-lived PROPOSAL-WRITER connection
  (``UserDatabase(..., proposal_writer=True)``) to insert the row. That
  connection's authorizer allows INSERT into ``assistant_batches`` and
  ``assistant_proposals`` and nothing else; it is an ordinary connection
  rather than ``mode=ro``, so the same route works on Python 3.11, and the
  reader keeps its no-checkpoint-on-close guarantee because it is a
  different connection. Then, when the server has a window
  (``ServerContext.apply``: the assistant panel and the in-app SSE /
  Streamable HTTP server), it hands the row's id to that hop, which applies
  it on the GUI thread through the window's own connection and answers
  ``applied``, ``stale``, ``failed``, ``rejected`` (a removal the student
  turned down) or ``pending``. **The proposal writer is not widened**: the
  GUI's connection does the writing (``app.assistant.direct_changes``).
  A server with no window (``--mcp-server`` over stdio) leaves the change
  pending in WIMI's review list, as before, and the reply says so.
* :func:`proposing_tool` -- the decorator the proposing tools register with:
  each runs on a worker thread, so a removal waiting for the student (no
  time limit) never holds up the server's event loop.
* :func:`register` -- the tools: ``get_proposal_status`` always, and
  ``propose_test_operation`` where the developer tools are (a checkout or a
  test build). That tool refuses anything that is not a test operation, and
  test operations exist only in a ``--test-mode`` process.

A batch is implicit per MCP session: the first change on a session opens
one and later ones join it, whichever tool module files them
(:func:`batches_for`), unless the caller names a ``batch_id``. So undoing a
batch on the history list undoes a whole conversation's changes.
"""
from __future__ import annotations

import functools
import json
import weakref
from typing import Any, Callable, Dict, Optional

import anyio
from mcp.server.fastmcp import Context, FastMCP

from mcp_tools._paging import dump
from mcp_tools.context import (
    ProfileUnavailable, ServerContext, open_served_profile,
)

__all__ = ["WRITES_OFF_MESSAGE", "WRITE_SWITCH_LABEL", "batches_for", "notes_for",
           "propose", "proposing_tool", "register", "served_key", "session_of",
           "READ_FIRST_CODE", "PAGE_READ", "PAGE_READ_TOOLS", "READ_PAGE_FIRST_MESSAGE",
           "note_page_read", "page_read_refusal"]

#: The switch's label in Settings -> MCP Server and on the panel's notice.
#: Named here so the refusal points at a control that exists (#174); a test
#: ties the two together. The column is still ``mcp_write_enabled``.
WRITE_SWITCH_LABEL = "Let assistants make changes"

WRITES_OFF_MESSAGE = (
    "Changing things is turned off on this computer. In WIMI, open "
    f"Settings, then MCP Server, and turn on \"{WRITE_SWITCH_LABEL}\". "
    "Then WIMI makes each change at once and marks it for the student, who "
    "can undo it; a removal still asks them first."
)

#: Where a change waits when nothing applied it, in the student's words.
WAITS_IN_LIST = ("It waits in WIMI's Assistant changes page, where the "
                 "student can accept or reject it.")

#: What a tool reply says after a change was made, so the model corrects its
#: own change rather than filing a second one (#1117 run finding 1).
APPLIED_NEXT = (
    "Done: WIMI made this change and marks it for the student as entered by "
    "the AI assistant; they can undo it. To correct it, change it with the "
    "matching _change tool (propose_entry_change for an entry), never by "
    "filing it again.")


#: #1102 decision 8: a removal asks the student first and waits with no time
#: limit, which would hold an unattended run, so inside a run it is refused.
#: ``app.assistant.loop_runs`` logs the question as skipped on this code.
REMOVAL_REFUSED_CODE = "removal_refused"
REMOVAL_REFUSED_MESSAGE = (
    "Nothing was removed. This is a run over a session, and WIMI does not "
    "remove, archive or detach anything inside a run, because a removal "
    "asks the student first. Say in your reply what you would have removed, "
    "then carry on with this question.")

#: #1203 (owner's Q11, "All but removals"): every Anki change that asks the
#: student first is refused inside a run, under the same code, so the run
#: logs the question as skipped.
ANKI_ASKS_FIRST_IN_RUN_MESSAGE = (
    "Nothing was changed in Anki. This is a run over a session, and WIMI makes "
    "no Anki change that asks the student first inside a run: a deletion, or a "
    "change to more than 50 cards or notes. Say in your reply what you would "
    "have changed, then carry on with this question.")

#: #1102 decision 6: a run's entries go into its review session.
RUN_SESSION_CODE = "outside_run_session"
RUN_SESSION_MESSAGE = (
    "Nothing was changed. Every entry in this run goes into review session "
    "{session_id}: give review_session_id {session_id}. A run never creates "
    "a session.")

#: #1102 decision 1: a metadata-only run records right or wrong, the
#: subject and the time, and never the question's text or explanation.
METADATA_ONLY_CODE = "metadata_only"
METADATA_ONLY_MESSAGE = (
    "Nothing was changed. The student chose metadata only for this run, so "
    "do not copy the question's text or explanation into WIMI. Record only "
    "whether it was answered right or wrong, the subject and the time "
    "spent, and leave {fields} out.")

#: #1153 (owner, 2026-12-04, comment 15753: "Treat images like text"): a
#: metadata-only run refuses every image add and attach, whatever the
#: image's source; a run that copies text allows them.
IMAGE_OPS = ("media.add", "media.attach")
METADATA_ONLY_IMAGE_MESSAGE = (
    "Nothing was changed. The student chose metadata only for this run, so "
    "WIMI adds no image to an entry during it. Record only whether it was "
    "answered right or wrong, the subject and the time spent.")

#: #1203 Wave 4: the Anki operations that write card text, refused in a
#: metadata-only run (Design, 6). An image into an Anki note is NOT refused
#: there (owner, #1203 comment 16444: "No, allow images"); #1153's rule for
#: images on WIMI's own entries (IMAGE_OPS above) is unchanged.
ANKI_TEXT_OPS = ("anki.add_notes", "anki.update_note")
METADATA_ONLY_ANKI_MESSAGE = (
    "Nothing was changed in Anki. The student chose metadata only for this "
    "run, so do not copy the question's text into Anki cards. You may still "
    "suspend, move or tag cards, and change a note's tags.")

#: The run's batch was undone while the run was going on.
RUN_BATCH_UNDONE_MESSAGE = (
    "Nothing was changed. The student undid this run's changes, so WIMI "
    "files nothing more for it. End this question and say so.")

#: #1193 Wave 8 (owner, Q11 on #1193, comment 15857: "Refuse it"): nobody
#: watches a run over a session, so ``ask_user`` is refused in one at once,
#: before anything is drawn, and the model carries on without asking.
ASK_USER_IN_RUN_CODE = "unattended_run"
ASK_USER_IN_RUN_MESSAGE = (
    "Nothing was asked. This is a run over a session and nobody is watching "
    "it, so WIMI puts no questions to the student during it. Carry on "
    "without asking: decide from the page and the student's instruction, "
    "or end this question as failed and say what you would have asked.")

#: Operations that create a review session. A run never does (decision 6).
_SESSION_CREATING_OPS = ("sessions.create_review_session", "import.session")
#: Operations that put entries into a session, with the payload key naming it.
_ENTRY_PLACING_OPS = ("entry.create", "entry.block_results")
#: Fields that would carry copied text, per operation, in a metadata run.
_TEXT_FIELDS_BY_OP = {
    "entry.create": ("explanation", "reflection"),
    "entry.update": ("explanation", "reflection"),
    "note.create": ("content_html",),
    "note.update": ("content_html",),
}


def loop_run_refusal(scope, db, prepared: Dict[str, Any]) -> Optional[tuple]:
    """``(code, message)`` refusing ``prepared`` inside the loop run
    ``scope``, or ``None`` when the run allows it (#1102 Wave 1)."""
    from database import proposal_ops
    op_name = prepared.get("op")
    payload = prepared.get("payload") or {}
    try:
        op = proposal_ops.get(op_name)
        asks_first = proposal_ops.op_asks_first(op, db, payload)
    except Exception:  # noqa: BLE001 - an op that cannot say is treated as one that asks
        asks_first = True
    if asks_first:
        if op_name.startswith("anki."):
            # #1203 Q11 ("All but removals"): an Anki change that asks first
            # (a deletion, or one over 50 cards or notes) is not made in a run.
            return REMOVAL_REFUSED_CODE, ANKI_ASKS_FIRST_IN_RUN_MESSAGE
        return REMOVAL_REFUSED_CODE, REMOVAL_REFUSED_MESSAGE
    if op_name in _SESSION_CREATING_OPS:
        return RUN_SESSION_CODE, RUN_SESSION_MESSAGE.format(session_id=scope.session_id)
    if op_name in _ENTRY_PLACING_OPS and payload.get("review_session_id") != scope.session_id:
        return RUN_SESSION_CODE, RUN_SESSION_MESSAGE.format(session_id=scope.session_id)
    if scope.collect_mode != "with_text" and op_name in IMAGE_OPS:
        return METADATA_ONLY_CODE, METADATA_ONLY_IMAGE_MESSAGE
    if scope.collect_mode != "with_text" and op_name in ANKI_TEXT_OPS:
        # #1203 Wave 4 (Design, 6): card text in a metadata-only run is
        # refused by the run's own rule, before the words check is reached.
        from database.proposal_ops_anki_notes import card_text_given
        if card_text_given(op_name, payload):
            return METADATA_ONLY_CODE, METADATA_ONLY_ANKI_MESSAGE
    if scope.collect_mode != "with_text":
        given = [name for name in _TEXT_FIELDS_BY_OP.get(op_name, ())
                 if str(payload.get(name) or "").strip()]
        if given:
            return METADATA_ONLY_CODE, METADATA_ONLY_MESSAGE.format(
                fields=" and ".join(given))
    return None


def _error(code: str, message: str, **extra) -> str:
    return json.dumps({"error": message, "code": code, **extra}, indent=2)


class _SessionBatches:
    """The implicit batch of each MCP session, per profile file.

    Keyed weakly by the session object, so a closed session's entry goes
    with it. A session with no object (a direct call from a test) uses
    ``None`` and gets a fresh batch each time unless one is named.
    """

    def __init__(self):
        self._by_session: "weakref.WeakKeyDictionary[Any, Dict[str, int]]" = (
            weakref.WeakKeyDictionary())

    def get(self, session, db_path: str) -> Optional[int]:
        if session is None:
            return None
        try:
            return self._by_session.get(session, {}).get(db_path)
        except TypeError:
            return None

    def set(self, session, db_path: str, batch_id: int) -> None:
        if session is None:
            return
        try:
            self._by_session.setdefault(session, {})[db_path] = batch_id
        except TypeError:
            pass


def batches_for(ctx: ServerContext) -> _SessionBatches:
    """The implicit-batch map shared by every proposing tool on ``ctx``'s
    server, so one MCP session's changes land in ONE batch whichever
    tool module filed them (#984 Waves 3 and 4; #1117 Wave 2 made
    ``propose_content`` use it too, where it had kept a map of its own)."""
    batches = getattr(ctx, "_proposal_batches", None)
    if batches is None:
        batches = _SessionBatches()
        ctx._proposal_batches = batches
    return batches


class _SessionNotes:
    """What each MCP session has already done that a later tool depends on
    (#1193 Wave 7): a rule a tool description states, such as "call
    prepare_block_results first", enforced by the tool that depends on it.

    Kept the way :class:`_SessionBatches` keeps a session's batch, weakly
    by the session object, so a closed session's notes go with it and a
    new conversation (a new session) starts with none. A call with no
    session object (a direct call from a test, or an engine that calls the
    server's handler without a request) uses one set of notes for the whole
    server; a panel server is built per conversation, so that is still one
    conversation's notes.
    """

    def __init__(self):
        self._by_session: "weakref.WeakKeyDictionary[Any, Dict[Any, Any]]" = (
            weakref.WeakKeyDictionary())
        self._without_session: Dict[Any, Any] = {}

    def _notes(self, session, create: bool) -> Dict[Any, Any]:
        if session is None:
            return self._without_session
        try:
            if create:
                return self._by_session.setdefault(session, {})
            return self._by_session.get(session, {})
        except TypeError:
            return self._without_session

    def note(self, session, key, value: Any = True) -> None:
        self._notes(session, True)[key] = value

    def get(self, session, key, default: Any = None) -> Any:
        return self._notes(session, False).get(key, default)


def notes_for(ctx: ServerContext) -> _SessionNotes:
    """The per-session notes shared by every tool on ``ctx``'s server
    (#1193 Wave 7), held on the context as :func:`batches_for` holds the
    batch map."""
    notes = getattr(ctx, "_session_notes", None)
    if notes is None:
        notes = _SessionNotes()
        ctx._session_notes = notes
    return notes


def served_key(ctx: ServerContext) -> Optional[str]:
    """The served profile's file, as the key that keeps one profile's notes
    apart from another's (the in-app server follows a profile switch), or
    ``None`` when no profile can be served (the tool's own path then
    reports why)."""
    try:
        return str(ctx.profile_resolver().db_path)
    except Exception:  # noqa: BLE001 - the real call reports the problem
        return None


#: #1193 Wave 7: a change tool whose description says to read something
#: first refuses until this conversation (its MCP session) has read it.
#: ``propose_content.READ_FIRST_CODE`` is this same code.
READ_FIRST_CODE = "read_first"

#: #1198 (owner, 2026-12-10, PR #1197 comment 15917, answer 4): in a run
#: over a session, a change is refused until this question's MCP session has
#: read the page. The note a successful read leaves, and the tools that
#: leave it.
PAGE_READ = ("bank_page_read",)
PAGE_READ_TOOLS = ("read_bank_page", "read_bank_page_code", "bank_snapshot")
READ_PAGE_FIRST_MESSAGE = (
    "Nothing was changed. This is a run over a session: read the page "
    "first, in this question, with read_bank_page or bank_snapshot (or "
    "read_bank_page_code), to see the question the pane is on now. Then "
    "make the change.")


def note_page_read(ctx: ServerContext, session) -> None:
    """Record that ``session`` has read the question bank page (one of
    :data:`PAGE_READ_TOOLS` answered with the page), #1198."""
    notes_for(ctx).note(session, PAGE_READ)


def page_read_refusal(ctx: ServerContext, session) -> Optional[tuple]:
    """``(code, message)`` when this call is a loop run's question and its
    MCP session has not read the page yet (#1198), else ``None``. Outside a
    run nothing is required. Each question of a run is a new conversation
    with its own MCP session, so a read on an earlier question does not
    count for this one."""
    if getattr(ctx, "loop_run", None) is None:
        return None
    if notes_for(ctx).get(session, PAGE_READ):
        return None
    return READ_FIRST_CODE, READ_PAGE_FIRST_MESSAGE


def session_of(context) -> Any:
    """The MCP session behind a tool's ``Context``, or None outside a
    request (a direct call from a test)."""
    try:
        return context.session
    except Exception:  # noqa: BLE001 - no request context
        return None


def proposing_tool(mcp: FastMCP, **tool_kwargs):
    """``@mcp.tool()`` for a proposing tool: the tool's own (synchronous)
    body runs on a worker thread, so applying a change on the GUI thread, or
    waiting with no time limit for the student's answer on a removal, never
    blocks the server's event loop and every other client with it."""
    def decorate(fn):
        @functools.wraps(fn)
        async def run(*args, **kwargs):
            return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))
        return mcp.tool(**tool_kwargs)(run)
    return decorate


def _client_name(session) -> Optional[str]:
    try:
        info = session.client_params.clientInfo
    except AttributeError:
        return None
    name = getattr(info, "name", None)
    version = getattr(info, "version", None)
    if not name:
        return None
    return f"{name} {version}" if version else name


def _who(session) -> Dict[str, Any]:
    """Who filed the change, for the outside hop: the client's name as the
    pane's bar shows it, and a key for its MCP connection. Display and
    bookkeeping only; the name decides nothing."""
    try:
        from app.outside_activity import client_label
        info = session.client_params.clientInfo
        client = client_label(getattr(info, "name", None))
    except Exception:  # noqa: BLE001 - no session, or no app package (stdio)
        client = None
    return {"client": client,
            "session": None if session is None else f"session-{id(session)}"}


def _outcome_reply(outcome: Dict[str, Any]) -> Dict[str, Any]:
    """The reply's status and next step for what the apply hop answered."""
    status = outcome.get("status") or "pending"
    asked = bool(outcome.get("asked"))
    if status == "applied":
        out = {"status": "applied", "result": outcome.get("result"),
               "marks": outcome.get("marks") or [], "next": APPLIED_NEXT}
        if asked:
            out["asked_first"] = True
            out["next"] = ("The student accepted this removal, so WIMI made it. "
                           "They can undo it.")
        return out
    if status == "rejected":
        note = outcome.get("reject_note")
        return {"status": "rejected", "asked_first": True, "note": note,
                "next": "The student said no to this removal, so nothing was "
                        "removed." + (" Their note says why." if note else "")}
    if status == "stale":
        return {"status": "stale", "error": outcome.get("error"),
                "next": "Nothing was changed: what this change was made "
                        "against has changed since. Read it again, then make "
                        "the change again if it is still wanted."}
    if status in ("failed", "undone"):
        return {"status": status, "error": outcome.get("error"),
                "next": "Nothing was changed. " + (outcome.get("error") or "")}
    # pending: a removal the student has not answered yet, or a change WIMI
    # could not make by itself (its card asks the student something, or it
    # depends on a change not yet made).
    out = {"status": "pending", "next": WAITS_IN_LIST}
    if outcome.get("anki_waiting"):
        # #1203 Design 2: the change was started in Anki and had not been
        # made when the wait ended.
        out["next"] = ("WIMI is still waiting for Anki to make this change. "
                       "get_proposal_status(batch_id) says how it ended.")
        return out
    if asked:
        out["asked_first"] = True
        out["next"] = ("This removal asked the student first, and the wait "
                       "ended before they answered (they pressed Stop, started "
                       "a new conversation or switched profiles), so nothing "
                       "was removed. " + WAITS_IN_LIST)
    elif outcome.get("error"):
        out["error"] = outcome["error"]
        out["next"] = "WIMI did not make this change yet: " + outcome["error"] + " " + WAITS_IN_LIST
    return out


def propose(ctx: ServerContext, op: str, payload: Dict[str, Any], *,
            rationale: Optional[str] = None, batch_id: Optional[int] = None,
            depends_on_proposal_id: Optional[int] = None,
            session=None, batches: Optional[_SessionBatches] = None,
            new_batch_title: Optional[str] = None,
            summarise: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None) -> str:
    """Record one change on the served profile and, where WIMI's window is
    open, make it (or ask first, for a removal); returns the JSON reply.

    ``new_batch_title`` files it in a batch of its own with that title,
    which does not become the session's implicit batch (#831 Wave 4: a
    block's results are undone on their own, never with whatever else the
    conversation changed). ``summarise(prepared)`` replaces the reply's
    full preview with a short summary, for a change whose card is too big
    to send back (a block of 100 rows)."""
    from database import UserDatabase
    from database.exceptions import ProfileSchemaMismatchError, ProposalError

    batches = batches if batches is not None else batches_for(ctx)
    # #1198: in a run, read the page first; before anything is opened.
    unread = page_read_refusal(ctx, session)
    if unread is not None:
        return _error(*unread)
    from database import proposal_ops
    try:
        # #1203: a change in Anki, and the verdict op an Anki tool files
        # (owner's Q14), are gated by the Anki switches (Q8).
        in_anki = proposal_ops.is_anki_op(proposal_ops.get(op))
    except proposal_ops.UnknownOperation:
        in_anki = False  # prepare_proposal says so in its own words
    try:
        with open_served_profile(ctx) as (served, db):
            # Read fresh, every call: never cached at import or per session.
            if in_anki:
                # #1203 Wave 2 (owner's Q8, "No existing switch"; #1203
                # comment 16215): a change in Anki has its own two switches,
                # and "Let assistants make changes" does not gate it.
                from mcp_tools.anki_access import anki_switch_refusal
                refusal = anki_switch_refusal(db, change=True)
                if refusal is not None:
                    return _error(*refusal, profile=served.username)
            elif not db.is_mcp_write_enabled():
                return _error("writes_off", WRITES_OFF_MESSAGE,
                              profile=served.username)
            prepared = db.prepare_proposal(op, payload)
            scope = ctx.loop_run
            if scope is not None:
                refusal = loop_run_refusal(scope, db, prepared)
                if refusal is not None:
                    return _error(*refusal, profile=served.username)
            key = str(served.db_path)
            chosen = batch_id if batch_id is not None else batches.get(session, key)
            if new_batch_title is not None:
                chosen = None
            if scope is not None:
                # #1102: one batch per run, whatever the question's session
                # or the tool asked for, so the run undoes as one.
                chosen, new_batch_title = scope.batch_id, None
            if chosen is not None:
                existing = db.get_assistant_batch(chosen)
                if existing is None or existing["undone_at"]:
                    if scope is not None:
                        return _error("run_batch_undone", RUN_BATCH_UNDONE_MESSAGE,
                                      profile=served.username)
                    if batch_id is not None:
                        raise ProposalError(
                            f"There is no open batch {batch_id} in this profile. "
                            "Leave batch_id out: WIMI then files the change "
                            "in this conversation's own batch, opening one "
                            "if there is none yet.")
                    chosen = None
            writer = UserDatabase(
                served.db_path, served.user_id, served.username,
                device_id=served.device_id, proposal_writer=True)
            try:
                if chosen is None:
                    chosen = writer.create_assistant_batch(
                        ctx.origin_kind, origin_client=_client_name(session),
                        title=new_batch_title)["id"]
                    if new_batch_title is None:
                        batches.set(session, key, chosen)
                proposal_id = writer.record_proposal(
                    chosen, prepared, rationale=rationale,
                    depends_on_proposal_id=depends_on_proposal_id)
            finally:
                writer.close()
            username = served.username
    except ProfileUnavailable as exc:
        return _error(exc.code, str(exc))
    except ProfileSchemaMismatchError as exc:
        return _error(f"profile_schema_{exc.state}", str(exc))
    except ProposalError as exc:
        return _error("proposal_refused", str(exc))

    shown = ({"summary": summarise(prepared)} if summarise is not None
             else {"preview": prepared["preview"]})
    body: Dict[str, Any] = {"batch_id": chosen, "proposal_id": proposal_id,
                            "profile": username, **shown}
    hop = ctx.apply
    if hop is None:
        # No window (stdio): the old workflow, the one place it survives.
        body.update(status="pending", next=(
            "WIMI is not open on this server, so it did not make the change. "
            + WAITS_IN_LIST + " get_proposal_status(batch_id) says what they did."))
        return dump(body)
    try:
        outcome = hop(proposal_id, _who(session)) or {}
    except Exception:  # noqa: BLE001 - the change is recorded; say where it is
        outcome = {"status": "pending",
                   "error": "WIMI could not make the change just now."}
    reply = _outcome_reply(outcome)
    return dump({**body, **reply})


def register(mcp: FastMCP, ctx: ServerContext) -> None:
    """Add the proposal tools to ``mcp``."""
    batches = batches_for(ctx)

    @mcp.tool()
    def get_proposal_status(batch_id: int) -> str:
        """What happened to each change in a batch: applied, pending (a
        removal waiting for the student, or one filed with WIMI closed),
        rejected, stale, failed or undone, the note the student left when
        they said no to a removal, and any error."""
        from database.exceptions import ProfileSchemaMismatchError, ProposalError
        try:
            with open_served_profile(ctx) as (served, db):
                status = db.get_proposal_status(batch_id)
                status["profile"] = served.username
                return dump(status)
        except ProfileUnavailable as exc:
            return _error(exc.code, str(exc))
        except ProfileSchemaMismatchError as exc:
            return _error(f"profile_schema_{exc.state}", str(exc))
        except ProposalError as exc:
            return _error("not_found", str(exc))

    if not ctx.dev_tools:
        return

    @proposing_tool(mcp)
    def propose_test_operation(op: str, payload: dict, context: Context,
                               rationale: Optional[str] = None,
                               batch_id: Optional[int] = None,
                               depends_on_proposal_id: Optional[int] = None) -> str:
        """Developer tool: make a TEST operation's change (or, for one that
        asks first, ask). Exists only in a checkout or a test build, and only
        test operations (which a --test-mode process registers) are
        accepted."""
        from database import proposal_ops
        try:
            if not proposal_ops.get(op).test_only:
                raise proposal_ops.UnknownOperation(op)
        except proposal_ops.UnknownOperation:
            return _error("unknown_operation",
                          f"{op!r} is not a test operation in this process.")
        return propose(ctx, op, payload, rationale=rationale,
                       batch_id=batch_id,
                       depends_on_proposal_id=depends_on_proposal_id,
                       session=session_of(context), batches=batches)
