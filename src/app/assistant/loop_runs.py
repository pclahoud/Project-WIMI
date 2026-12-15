"""The loop run driver (#1102 Wave 1): one instruction over every question
of a session, one question per short turn.

Plan: ``docs/planning/ASSISTANT_LOOP_TASKS_PLAN.md`` (owner's decisions on
#1102, comments 15064 and 15264). For each question the driver

1. asks the GUI thread for the next question (:meth:`RunStore.next_question`):
   the run's record decides whether there is one (the cap, a Stop, browser
   control turned off, the run's changes undone) and numbers it;
2. builds a **fresh** :class:`Conversation` carrying the run's scope
   (``loop_scope``: run, batch, session, collect mode, profile), opens its
   own MCP session through the same ``open_session`` the panel uses, and
   runs ONE turn (:func:`run_turn`) on :func:`run_brief`, with the student's
   step limit for that one question (decision 9);
3. records how the question ended (:meth:`RunStore.end_question`): ``done``
   on the model's ``LOOP: next`` / ``LOOP: last`` line (or, since #1198, its
   ``report_loop_question`` call with the same outcome when it wrote no
   line), ``skipped`` with
   ``removal_refused`` when the server refused a removal in it (decision 8),
   and ``failed`` otherwise (``step_cap``, ``stuck``, ``no_report``, the
   provider's own code, the model's ``LOOP: failed``, or
   ``click_not_answered``: a click that waited its 60 s for the student's
   Allow and got none, so nothing was clicked; owner, on #1102 after
   Wave 1). Three failed
   questions in a row pause the run (decision 7); a skip neither counts nor
   breaks the streak (Wave 0's ``consecutive_loop_failures``);
4. waits the run's pause (decision 3) and goes on, until the cap, the
   model's ``LOOP: last``, or something pauses the run.

**WIMI does not move the pane itself.** The brief tells the model to press
the bank's own Next control with the ``bank_*`` tools before it reports
``LOOP: next``; WIMI does not guess any bank's layout.

What the server enforces for a run lives with the server, not here
(``mcp_tools.proposals.loop_run_refusal``): every change is filed into the
run's ONE batch, a removal is refused, an entry outside the run's session or
a new session is refused, and a metadata-only run refuses copied text.

Threads
-------
The driver runs on :class:`app.assistant.jobs.AssistantJobs`' loop
(:meth:`AssistantJobs.run_loop`), like a turn. It reaches the database only
as the panel does: the questions' MCP sessions (read-only reader, proposal
writer, the panel's apply hop) and, for the run's own record, the GUI-thread
hop it is given (``on_gui(work, timeout)``, the shape
``app.assistant.direct_changes`` uses: ``work(db)`` runs on the GUI thread
against the window's own connection and returns a dict, or the hop returns
``{"ok": False, "code", "message"}``). Every store call is made from a worker
thread (``asyncio.to_thread``), so the jobs loop never blocks on the GUI.

This module imports neither Qt nor ``database``;
``tests/app/test_assistant_loop_runs.py`` reads its imports to keep it so.

Stopping
--------
:meth:`AssistantJobs.cancel` (the panel's Stop) cancels the run's task. The
question under way goes back to ``pending``, so Resume redoes it, and the
run is paused ``stop_pressed`` unless something else (Wave 2's pane touch)
paused it first. A run found ``paused`` or ``stopped`` between questions
ends quietly with whatever reason it was given. Starting a run again
(:meth:`RunStore.start`) is Resume for a paused one.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from .conversation import Conversation
from .engines import USAGE_LIMIT, as_engine, release_engine_state
from .loop import DEFAULT_STEP_CAP, TurnOutcome, tools_for_provider
from .providers.base import CancelToken

__all__ = [
    "FAILURES_TO_PAUSE", "LoopRunDriver", "RunStore", "parse_report", "run_brief",
    "run_batch_title", "REPORT_LAST", "REPORT_NEXT", "REPORT_FAILED", "REPORT_TOOL",
    "tool_report",
]

logger = logging.getLogger(__name__)

#: Failed questions in a row that pause a run (decision 7). The same number
#: as ``database.domains.assistant_loops.FAILURES_TO_PAUSE``, which this
#: module may not import; a test keeps the two equal.
FAILURES_TO_PAUSE = 3

#: The code the server's refusal of a removal inside a run carries
#: (``mcp_tools.proposals.REMOVAL_REFUSED_CODE``; a test keeps them equal).
REMOVAL_REFUSED = "removal_refused"

#: How long one store call waits for the GUI thread.
STORE_TIMEOUT_S = 15.0

#: The model's last line, saying how the question ended.
REPORT_NEXT = "next"
REPORT_LAST = "last"
REPORT_FAILED = "failed"
_REPORT = re.compile(r"^\s*LOOP:\s*(next|last|failed)\b[ \t:,-]*(.*)$",
                     re.IGNORECASE | re.MULTILINE)

#: The tool a question may report with instead of the ``LOOP:`` line
#: (#1198, owner 2026-12-10: an alternative, not required until ``no_report``
#: has been measured). ``mcp_tools.loop_runs.REPORT_TOOL_NAME``; a test keeps
#: them equal. Its reply carries ``report`` (next, last or failed) and
#: ``note``.
REPORT_TOOL = "report_loop_question"

#: What the model is told, every question. ``{collect}`` is one of
#: :data:`COLLECT_RULES`.
RUN_BRIEF = """\
This is a run over a block of questions in the question bank pane. You \
handle ONE question per turn, and this is question {ordinal} of at most \
{cap}. Each question starts a new conversation, so nothing from an earlier \
question is shown to you.

The student's instruction for every question:
{instruction}

What you may record: {collect}

Rules for this run:
- Read the page first (read_bank_page or bank_snapshot) to see the \
question the pane is on now. WIMI refuses every change until this \
question has read the page.
- Every entry goes into review session {session_id}: give \
review_session_id {session_id}. Do not create sessions.
- Do not remove, archive or detach anything. WIMI refuses removals inside \
a run; if one seems needed, say so in your reply.
- Do not end, submit, pause or reset the block, and do not press anything \
that would.
- Nobody is watching this run, so do not ask the student anything: WIMI \
refuses ask_user here. Decide from the page and the instruction, or end \
the question as failed and say what you would have asked.
- When you are done with this question, move the pane to the next question \
yourself: find the bank's own Next control with bank_snapshot or bank_find \
and press it with bank_click. WIMI does not know the bank's layout.
- End your reply with exactly one of these lines:
LOOP: next (you finished this question and the pane is on the next one)
LOOP: last (you finished this question and there is no next question)
LOOP: failed <a few words on why> (you could not finish this question; \
move to the next question first if you can)
Instead of the line you may call report_loop_question once, as your last \
step, with outcome next, last or failed (and a note saying why, for \
failed). If you write the line too, the line counts."""

COLLECT_RULES = {
    "metadata": (
        "metadata only. Record whether the question was answered right or "
        "wrong, its subject and the time spent. Do not copy the question's "
        "text, its answer choices or its explanation into WIMI."),
    "with_text": (
        "metadata, and also the question's text and its explanation. The "
        "student chose this for this run. Copy only what the question and "
        "its explanation say, into the entry's explanation."),
}

#: The run's batch title on the Assistant changes page.
RUN_BATCH_TITLE = "Run over a session: {instruction}"
RUN_BATCH_TITLE_CHARS = 120

#: Why a question ended, as recorded on its item.
REASON_STEP_CAP = "step_cap"
REASON_STUCK = "stuck"
REASON_NO_REPORT = "no_report"
REASON_MODEL = "model_failed"
REASON_INTERNAL = "internal"
REASON_CLICK_NOT_ANSWERED = "click_not_answered"
#: Not an item status: the question hit the plan's usage limit (#1193 Q6) and
#: the run pauses with it, leaving the question pending.
REASON_USAGE_LIMIT = "usage_limit"

#: The code a ``bank_*`` click carries when it looked irreversible, waited
#: its 60 s for the student's Allow and got no answer
#: (``mcp_tools.bank_browser._confirm``; a test keeps them equal).
CLICK_NOT_ANSWERED = "not_answered"

#: Sentences for the panel (Wave 3 draws them).
CONTROL_OFF_MESSAGE = (
    "A run needs \"Control the bank page\" on. Turn it on beside Send, or "
    "in Settings, Assistant, then start the run again.")
BATCH_DELETED_MESSAGE = (
    "This run's changes were deleted, so it cannot carry on. Start a new "
    "run over the session.")
INTERRUPTED_MESSAGE = (
    "The run stopped because WIMI's window did not answer. Anything it "
    "already changed stays changed; you can resume the run.")

OnGui = Callable[[Callable[[Any], Dict[str, Any]], float], Dict[str, Any]]
Emit = Callable[[Dict[str, Any]], None]


def run_batch_title(instruction: str) -> str:
    text = " ".join(str(instruction or "").split())
    title = RUN_BATCH_TITLE.format(instruction=text)
    if len(title) > RUN_BATCH_TITLE_CHARS:
        title = title[:RUN_BATCH_TITLE_CHARS - 1].rstrip() + "…"
    return title


def run_brief(run: Dict[str, Any], ordinal: int) -> str:
    """The question's one message: the student's instruction and the run's
    rules. The collect choice decides what it permits (decision 1)."""
    mode = run.get("collect_mode")
    return RUN_BRIEF.format(
        ordinal=ordinal, cap=run["question_cap"], instruction=run["instruction"],
        collect=COLLECT_RULES.get(mode, COLLECT_RULES["metadata"]),
        session_id=run["session_id"])


def parse_report(text: str) -> Tuple[Optional[str], str]:
    """The model's ``LOOP:`` line, the last one in ``text``: ``(kind,
    detail)`` with kind :data:`REPORT_NEXT`, :data:`REPORT_LAST`,
    :data:`REPORT_FAILED`, or ``(None, "")`` when there is none."""
    found = list(_REPORT.finditer(text or ""))
    if not found:
        return None, ""
    match = found[-1]
    return match.group(1).lower(), match.group(2).strip()


def tool_report(messages) -> Tuple[Optional[str], str]:
    """The last :data:`REPORT_TOOL` call the server accepted in
    ``messages`` (a conversation's :meth:`Conversation.wire`): ``(kind,
    detail)`` as :func:`parse_report` gives them, or ``(None, "")`` when
    the question made none (#1198). A refused call (an error result, or a
    reply with no valid ``report``) does not count."""
    for m in reversed(list(messages or [])):
        if m.get("role") != "tool" or m.get("name") != REPORT_TOOL or m.get("is_error"):
            continue
        try:
            body = json.loads(m.get("content") or "")
        except (TypeError, ValueError):
            continue
        if not isinstance(body, dict) or body.get("error"):
            continue
        kind = str(body.get("report") or "").lower()
        if kind in (REPORT_NEXT, REPORT_LAST, REPORT_FAILED):
            return kind, str(body.get("note") or "").strip()
    return None, ""


def _refusal(exc: Exception) -> Dict[str, Any]:
    # A ValidationError carries a sentence for the student; anything else
    # is logged and named only by its kind.
    if type(exc).__name__ == "ValidationError":
        return {"ok": False, "code": "refused", "message": str(exc)}
    logger.warning("loop run store: %s", type(exc).__name__)
    return {"ok": False, "code": "store_failed",
            "message": "WIMI could not update the run just now."}


class RunStore:
    """The run's record, read and written on the GUI thread.

    Each method is a ``work(db)`` handed to ``on_gui``; ``db`` is the
    window's ``UserDatabase`` (``AssistantLoopsMixin``, Wave 0). Every
    method returns a dict: ``{"ok": False, "code", "message"}`` when it
    could not run, else ``{"ok": True, "run": ...}`` and, when the run will
    take no more questions, ``"stop"`` (the run's status) and ``"reason"``.
    """

    def __init__(self, on_gui: OnGui, *, timeout: float = STORE_TIMEOUT_S):
        self._on_gui = on_gui
        self._timeout = timeout

    def _call(self, work: Callable[[Any], Dict[str, Any]]) -> Dict[str, Any]:
        def guarded(db):
            try:
                return work(db)
            except Exception as exc:  # noqa: BLE001 - the driver must get an answer
                return _refusal(exc)
        try:
            out = self._on_gui(guarded, self._timeout)
        except Exception as exc:  # noqa: BLE001
            return _refusal(exc)
        return out if isinstance(out, dict) else {"ok": False, "code": "store_failed",
                                                   "message": INTERRUPTED_MESSAGE}

    @staticmethod
    def _stopped(db, run: Dict[str, Any], status: str, reason: Optional[str]) -> Dict[str, Any]:
        run = db.set_loop_run_status(run["id"], status, pause_reason=reason)
        return {"ok": True, "run": run, "stop": status, "reason": reason}

    def start(self, run_id: int) -> Dict[str, Any]:
        """Start a waiting run, or resume a paused one: open its one titled
        batch the first time, set it running and, on a first start, remember
        its question cap and pause for the next run's fields (decision 5).
        The collect choice is never remembered. Refused while browser
        control is off (decision 2)."""
        def work(db):
            run = db.get_loop_run(run_id)
            if run is None:
                return {"ok": False, "code": "no_run", "message": "There is no such run."}
            if run["status"] not in ("waiting", "paused"):
                return {"ok": False, "code": "not_startable",
                        "message": f"This run is {run['status']}, so it cannot start."}
            if not db.is_browser_control_enabled():
                return {"ok": False, "code": "control_off", "message": CONTROL_OFF_MESSAGE}
            if run["batch_id"] is None and run["items_total"]:
                # m059: a deleted batch leaves its run with no batch
                # (ON DELETE SET NULL). The run's changes so far are gone,
                # so it does not quietly carry on into a second batch.
                return {"ok": False, "code": "batch_deleted",
                        "message": BATCH_DELETED_MESSAGE}
            first = run["status"] == "waiting"
            with db.transaction():
                if run["batch_id"] is None:
                    panel = run["started_by"] == "panel"
                    batch = db.create_assistant_batch(
                        "panel" if panel else "mcp",
                        origin_client=None if panel else run["started_by"],
                        title=run_batch_title(run["instruction"]))
                    db.set_loop_run_batch(run["id"], batch["id"])
                run = db.set_loop_run_status(run["id"], "running")
                if first:
                    db.set_loop_question_cap(run["question_cap"])
                    db.set_loop_pause_seconds(run["pause_seconds"])
            return {"ok": True, "run": run,
                    "profile": [db.user_id, str(db.db_path)]}
        return self._call(work)

    def next_question(self, run_id: int) -> Dict[str, Any]:
        """The question to do next: the one a Stop left pending (``redo``),
        else a new one. ``stop`` instead when the run is no longer running,
        browser control is off (paused ``control_off``), its batch was undone
        (paused ``undone``) or deleted (paused ``batch_deleted``) or it has used its cap (``finished``)."""
        def work(db):
            run = db.get_loop_run(run_id)
            if run is None:
                return {"ok": False, "code": "no_run", "message": "There is no such run."}
            if run["status"] != "running":
                return {"ok": True, "run": run, "stop": run["status"],
                        "reason": run["pause_reason"]}
            if not db.is_browser_control_enabled():
                return self._stopped(db, run, "paused", "control_off")
            batch = db.get_assistant_batch(run["batch_id"]) if run["batch_id"] else None
            if batch is None:
                return self._stopped(db, run, "paused", "batch_deleted")
            if batch.get("undone_at"):
                return self._stopped(db, run, "paused", "undone")
            pending = [i for i in db.list_loop_items(run["id"]) if i["status"] == "pending"]
            if pending:
                return {"ok": True, "run": run, "item": pending[-1], "redo": True}
            if run["items_total"] >= run["question_cap"]:
                return self._stopped(db, run, "finished", None)
            item = db.add_loop_item(run["id"])
            return {"ok": True, "run": db.get_loop_run(run["id"]), "item": item,
                    "redo": False}
        return self._call(work)

    def end_question(self, run_id: int, item_id: int, status: str, *,
                     reason: Optional[str] = None, note: Optional[str] = None,
                     last: bool = False) -> Dict[str, Any]:
        """Record how a question ended; then pause the run on the third
        failure in a row (decision 7), or finish it on the model's ``last``
        or at the cap."""
        def work(db):
            with db.transaction():
                db.update_loop_item(item_id, status, reason=reason, note=note)
                run = db.get_loop_run(run_id)
                if run["status"] != "running":
                    return {"ok": True, "run": run, "stop": run["status"],
                            "reason": run["pause_reason"]}
                if (status == "failed"
                        and db.consecutive_loop_failures(run_id) >= FAILURES_TO_PAUSE):
                    return self._stopped(db, run, "paused", "failures")
                if last or run["items_total"] >= run["question_cap"]:
                    return self._stopped(db, run, "finished", None)
                return {"ok": True, "run": run}
        return self._call(work)

    def interrupt(self, run_id: int, reason: str = "stop_pressed") -> Dict[str, Any]:
        """A Stop (or a close): a run still running is paused with
        ``reason``; one something else already paused keeps its reason. The
        question under way is left ``pending`` (it was made pending and
        nothing ended it), so Resume redoes it."""
        def work(db):
            run = db.get_loop_run(run_id)
            if run is None:
                return {"ok": False, "code": "no_run", "message": "There is no such run."}
            if run["status"] == "running":
                return self._stopped(db, run, "paused", reason)
            return {"ok": True, "run": run, "stop": run["status"],
                    "reason": run["pause_reason"]}
        return self._call(work)


class LoopRunDriver:
    """Runs one loop run to its end, a pause, or a Stop. See the module.

    ``open_session(conversation)`` is the panel's (or a test's) async
    context manager yielding a connected MCP ``ClientSession`` for that
    conversation; it reads ``conversation.loop_scope``. ``system`` is the
    system prompt (the panel's, read on the GUI thread at Start).
    ``step_cap`` is the student's step limit, applied to EACH question
    (decision 9); ``repeat_stop`` the repetition guard's setting.
    ``sleep`` is the pause between pages (a test passes a fake).

    ``engine`` runs each question's turn (#1193 Wave 1,
    :class:`app.assistant.engines.Engine`). ``provider`` is the older name:
    a bare provider is wrapped in :class:`app.assistant.engines.ApiEngine`.
    """

    def __init__(self, run_id: int, *, store: RunStore, engine=None, provider=None,
                 open_session: Callable[[Conversation], Any],
                 emit: Emit, system: Optional[str] = None,
                 step_cap: Optional[int] = None,
                 repeat_stop: Optional[int] = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if engine is not None and provider is not None:
            raise TypeError("LoopRunDriver takes an engine or a provider, not both")
        self.run_id = int(run_id)
        self.store = store
        self.engine = as_engine(engine if engine is not None else provider)
        self.open_session = open_session
        self.emit = emit
        self.system = system
        self.step_cap = DEFAULT_STEP_CAP if step_cap is None else int(step_cap)
        self.repeat_stop = repeat_stop
        self.sleep = sleep
        self._profile: Optional[list] = None

    # -- the store, off the loop -------------------------------------------

    async def _store(self, method: str, *args, **kwargs) -> Dict[str, Any]:
        return await asyncio.to_thread(getattr(self.store, method), *args, **kwargs)

    def _end(self, status: str, reason: Optional[str] = None,
             message: Optional[str] = None, run: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        event = {"kind": "loop_run_ended", "run_id": self.run_id, "status": status,
                 "reason": reason, "message": message}
        if run is not None:
            event["counts"] = {k: run.get(k) for k in (
                "items_total", "items_done", "items_failed", "items_skipped")}
        self.emit(event)
        return event

    # -- the run ----------------------------------------------------------------

    async def run(self, cancel: CancelToken, emit: Optional[Emit] = None) -> Dict[str, Any]:
        """Run until the run finishes, pauses or is stopped. Returns the
        ``loop_run_ended`` event it emitted. ``emit`` replaces the one given
        at construction (``AssistantJobs.run_loop`` adds its job id)."""
        if emit is not None:
            self.emit = emit
        start = asyncio.ensure_future(self._store("start", self.run_id))
        try:
            started = await asyncio.shield(start)
        except asyncio.CancelledError:
            # Stopped while starting: let the start finish, then pause it,
            # so a run is never left running with no driver.
            started = await start
            if started.get("ok"):
                return await self._interrupted()
            return self._end("refused", started.get("code"), started.get("message"))
        if not started.get("ok"):
            return self._end("refused", started.get("code"), started.get("message"))
        run = started["run"]
        self._profile = started.get("profile")
        self.emit({"kind": "loop_run_started", "run_id": self.run_id,
                   "question_cap": run["question_cap"], "batch_id": run["batch_id"]})
        try:
            while True:
                nxt = await self._store("next_question", self.run_id)
                if not nxt.get("ok"):
                    return self._end("interrupted", nxt.get("code"),
                                     nxt.get("message") or INTERRUPTED_MESSAGE)
                if "stop" in nxt:
                    return self._end(nxt["stop"], nxt.get("reason"), run=nxt.get("run"))
                run, item = nxt["run"], nxt["item"]
                status, reason, note, last = await self._question(run, item, cancel)
                if status == REASON_USAGE_LIMIT:
                    return await self._usage_limit(note)
                ended = await self._store("end_question", self.run_id, item["id"], status,
                                          reason=reason, note=note, last=last)
                self.emit({"kind": "loop_question_ended", "run_id": self.run_id,
                           "ordinal": item["ordinal"], "status": status,
                           "reason": reason, "note": note})
                if not ended.get("ok"):
                    return self._end("interrupted", ended.get("code"),
                                     ended.get("message") or INTERRUPTED_MESSAGE)
                if "stop" in ended:
                    return self._end(ended["stop"], ended.get("reason"), run=ended.get("run"))
                await self.sleep(run["pause_seconds"])
        except asyncio.CancelledError:
            return await self._interrupted()

    async def _interrupted(self) -> Dict[str, Any]:
        """After a Stop: pause the run (``stop_pressed``) unless something
        else paused it first, and say so."""
        pending = asyncio.ensure_future(self._store("interrupt", self.run_id, "stop_pressed"))
        try:
            out = await asyncio.shield(pending)
        except asyncio.CancelledError:
            # Cancelled again (shutdown): the store call still runs on its
            # thread and pauses the run; report what it is doing.
            out = {}
        return self._end(out.get("stop") or "paused",
                         out.get("reason") or "stop_pressed", run=out.get("run"))

    async def _usage_limit(self, message: Optional[str]) -> Dict[str, Any]:
        """The plan's usage limit (#1193 Q6): pause the run now with
        ``usage_limit``. The question under way stays pending, so Resume
        redoes it, and the failure streak does not move."""
        pending = asyncio.ensure_future(self._store("interrupt", self.run_id, USAGE_LIMIT))
        try:
            out = await asyncio.shield(pending)
        except asyncio.CancelledError:
            out = {}
        return self._end(out.get("stop") or "paused", out.get("reason") or USAGE_LIMIT,
                         message, run=out.get("run"))

    def _scope(self, run: Dict[str, Any]) -> Dict[str, Any]:
        return {"run_id": run["id"], "batch_id": run["batch_id"],
                "session_id": run["session_id"], "collect_mode": run["collect_mode"],
                "started_by": run.get("started_by") or "panel",
                "profile": self._profile}

    async def _question(self, run: Dict[str, Any], item: Dict[str, Any],
                        cancel: CancelToken) -> Tuple[str, Optional[str], Optional[str], bool]:
        """One question's turn on a fresh conversation. Returns ``(status,
        reason, note, last)`` for its item. A Stop raises CancelledError."""
        ordinal = item["ordinal"]
        self.emit({"kind": "loop_question_started", "run_id": self.run_id,
                   "ordinal": ordinal, "question_cap": run["question_cap"]})
        conversation = Conversation()
        conversation.loop_scope = self._scope(run)
        conversation.set_open_session(run["session_id"])
        conversation.add_user(run_brief(run, ordinal))
        texts, refused, unanswered = [], [], []

        def emit(event: Dict[str, Any]) -> None:
            if event.get("kind") == "text":
                texts.append(event.get("text") or "")
            elif event.get("kind") == "tool_finished" and event.get("code") == REMOVAL_REFUSED:
                refused.append(event.get("name"))
            elif event.get("kind") == "tool_finished" and event.get("code") == CLICK_NOT_ANSWERED:
                unanswered.append(event.get("name"))
            self.emit({**event, "loop_run_id": self.run_id, "ordinal": ordinal})

        try:
            if getattr(self.engine, "opens_own_server", False):
                # #1193 Wave 3: a plan engine serves this question's server to
                # its own program; its client is closed with the question.
                try:
                    outcome = await self.engine.run_turn(
                        conversation, open_tools=None, cancel=cancel, emit=emit,
                        system=self.system, step_cap=self.step_cap,
                        repeat_stop=self.repeat_stop)
                finally:
                    await asyncio.shield(release_engine_state(conversation))
            else:
                async with self.open_session(conversation) as session:
                    async def open_tools():
                        return session.call_tool, tools_for_provider(await session.list_tools())
                    outcome = await self.engine.run_turn(
                        conversation, open_tools=open_tools, cancel=cancel, emit=emit,
                        system=self.system, step_cap=self.step_cap,
                        repeat_stop=self.repeat_stop)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one question, not the run
            # Something inside WIMI failed on this question (its MCP session
            # would not open, say). It is a failed question like any other,
            # so three in a row pause the run rather than leave it running.
            logger.error("loop run question failed: %s", type(exc).__name__)
            return "failed", REASON_INTERNAL, None, False
        if outcome.state == TurnOutcome.CANCELLED or cancel.is_set():
            raise asyncio.CancelledError()
        if outcome.state == TurnOutcome.FAILED and outcome.code == USAGE_LIMIT:
            # #1193 Q6: the plan's usage limit pauses the run at once. The
            # question is not ended (Resume redoes it) and is not a failure.
            return REASON_USAGE_LIMIT, USAGE_LIMIT, outcome.message, False
        kind, detail = parse_report("".join(texts))
        if kind is None:
            # #1198: report_loop_question is the alternative to the line; the
            # line, when there is one, still decides.
            kind, detail = tool_report(conversation.wire())
        last = kind == REPORT_LAST
        if unanswered:
            # Owner, on #1102 after Wave 1: a click that waited its 60 s for
            # Allow and got no answer clicks nothing, and the question counts
            # as failed (toward the three-in-a-row pause).
            return ("failed", REASON_CLICK_NOT_ANSWERED,
                    "A click waited for Allow and got no answer, so nothing was clicked.", last)
        if refused:
            # Decision 8: logged with the reason, and the run goes on.
            return "skipped", REMOVAL_REFUSED, "A removal was refused inside the run.", last
        if outcome.state == TurnOutcome.STEP_CAP:
            return "failed", REASON_STEP_CAP, None, False
        if outcome.state == TurnOutcome.STUCK:
            return "failed", REASON_STUCK, None, False
        if outcome.state != TurnOutcome.DONE:
            return "failed", outcome.code or outcome.state, outcome.message, False
        if kind in (REPORT_NEXT, REPORT_LAST):
            return "done", None, None, last
        if kind == REPORT_FAILED:
            return "failed", REASON_MODEL, detail or None, False
        return "failed", REASON_NO_REPORT, None, False
