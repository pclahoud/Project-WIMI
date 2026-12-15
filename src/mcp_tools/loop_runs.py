"""Runs over a session for outside MCP clients (#1102 Wave 3, decision 10).

Owner, 2026-11-28 (#1102 comment 15264, answer 6): *"outside MCP clients
(#1104) may start a run too"*; and 2026-12-01 (comment 15336): the per-run
warning and the collect choice appear **on the pane's activity bar**.

* ``start_loop_run`` files a run over one review session as *waiting* and
  offers it on the activity bar (``app.outside_activity.OutsideActivity.
  offer_loop_run``). The bar shows the account warning and the collect
  choice, metadata only preselected, with Start and Don't. Only the
  student's Start there runs it, so the client cannot choose text copying,
  and no answer means no run.
* ``loop_run_status`` reports a run's progress and its questions, so the
  client does not have to poll the page.

Once started, the run is WIMI's own assistant's work (the model chosen in
Settings, WIMI), one question per turn, exactly as a run started in the
panel (``app.loop_run_panel``); its changes are one batch on the Assistant
changes page, named after the client.

Registered on :data:`mcp_tools.pane_access.PANE_TRANSPORTS`, so the panel
and the in-app server list the same tools (#1104's 1-1), and never on stdio,
which has no pane. On the panel's own transport ``start_loop_run`` is
refused: the student starts a run from the panel's own dialog, and a
question inside a run must not start another one.

``report_loop_question`` (#1198, owner 2026-12-10, PR #1197 comment 15917,
answer 3) is the alternative to the brief's ``LOOP:`` line: a run's
question may say how it ended with it instead.
``app.assistant.loop_runs.tool_report`` reads the accepted call off the
question's conversation, and the line, when there is one, still decides.
It is not required. It is registered only on a server answering one
question of a run (``ServerContext.loop_run`` set, which only the run
driver's own session does), so no other conversation lists it; called
without a run it refuses.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

import anyio
from mcp.server.fastmcp import FastMCP

from mcp_tools.context import ProfileUnavailable, ServerContext, open_served_profile
from mcp_tools.pane_access import (
    OUTSIDE_STOPPED_MESSAGE, PANE_TRANSPORTS, client_name, is_outside,
)

__all__ = ["NOT_IN_RUN_MESSAGE", "PANEL_MESSAGE", "REPORT_TOOL_NAME", "TOOL_NAMES",
           "WAITING_MESSAGE", "register"]

TOOL_NAMES = ("start_loop_run", "loop_run_status")

#: #1198: a run's question says how it ended
#: (``app.assistant.loop_runs.REPORT_TOOL``; a test keeps them equal).
REPORT_TOOL_NAME = "report_loop_question"
REPORT_OUTCOMES = ("next", "last", "failed")
NOT_IN_RUN_MESSAGE = (
    "Nothing was recorded. report_loop_question is only for a run over a "
    "session, and this conversation is not one of its questions. Just "
    "answer the student.")
BAD_OUTCOME_MESSAGE = (
    "Nothing was recorded. outcome is next (you finished this question and "
    "the pane is on the next one), last (you finished it and there is no "
    "next question) or failed (you could not finish it; say why in note).")
REPORTED_MESSAGE = (
    "WIMI will record this question as {kind} when your reply ends. End "
    "your reply now; you do not need the LOOP: line as well.")

#: ``start_loop_run`` in WIMI's own panel.
PANEL_MESSAGE = (
    "In WIMI's panel the student starts a run themselves, with the Run "
    "over a session button. Tell them to press it; do not start one here.")

#: What the client is told once the run is filed.
WAITING_MESSAGE = (
    "The run is waiting for the student. WIMI shows a warning and asks "
    "what the run may copy on the bar along the top of its question bank "
    "pane; nothing runs until they press Start there. Check it with "
    "loop_run_status.")

CONTROL_OFF_MESSAGE = (
    "A run needs \"Control the bank page\" on, and it is off. The student "
    "can turn it on beside Send in WIMI's panel, or in WIMI's Settings, "
    "under WIMI. Ask them to, then call start_loop_run again.")

#: The most questions ``loop_run_status`` lists, newest last.
STATUS_ITEMS = 50

#: How long filing the run may wait for WIMI's window.
FILE_TIMEOUT_S = 15.0


def _error(code: str, message: str) -> str:
    return json.dumps({"ok": False, "error": message, "code": code}, indent=2)


def _driver(ctx: ServerContext):
    source = ctx.screen
    if source is None:
        return None
    return source() if callable(source) else source


def register(mcp: FastMCP, ctx: ServerContext) -> None:
    """Add ``start_loop_run`` and ``loop_run_status`` on every transport
    with a window; never on stdio (#1104)."""
    if ctx.transport not in PANE_TRANSPORTS:
        return
    if ctx.loop_run is not None:
        _register_report(mcp, ctx)

    @mcp.tool(name="start_loop_run", description=(
        "Ask the student to let WIMI's own assistant run one instruction over "
        "every question of a block in the question bank pane, one question at "
        "a time, filing what it finds into review session session_id. WIMI "
        "shows the student a warning about their question bank account and "
        "asks what the run may copy, on the bar along the top of the pane; "
        "the run starts only when they press Start there. Up to question_cap "
        "questions (1 to 200) with pause_seconds (1 to 30) between pages; "
        "leave them out for the student's own remembered values. Needs "
        "\"Control the bank page\" on. Returns the run's id; follow it with "
        "loop_run_status. For apps outside WIMI; in WIMI's own panel the "
        "student starts a run with its Run over a session button."))
    async def start_loop_run(instruction: str, session_id: int,
                             question_cap: Optional[int] = None,
                             pause_seconds: Optional[int] = None) -> str:
        if not is_outside(ctx) or ctx.loop_run is not None:
            return _error("use_the_panel", PANEL_MESSAGE)
        from database.exceptions import ProfileSchemaMismatchError
        try:
            with open_served_profile(ctx) as (_served, db):
                enabled = db.is_browser_control_enabled()
        except ProfileUnavailable as exc:
            return _error(exc.code, str(exc))
        except ProfileSchemaMismatchError as exc:
            return _error(f"profile_schema_{exc.state}", str(exc))
        if not enabled:
            return _error("browser_control_off", CONTROL_OFF_MESSAGE)
        driver = _driver(ctx)
        outside = getattr(driver, "outside", None)
        runs = getattr(outside, "loop_runs", None)
        # The window's GUI-thread hop: the screen driver's channel's (the
        # one the memory writes use), or a stand-in's own.
        hop = getattr(getattr(driver, "channel", None), "call_on_gui", None) or getattr(
            driver, "call_on_gui", None)
        if driver is None or hop is None or runs is None:
            return _error("pane_not_available", "This WIMI has no question bank pane.")
        client = client_name(mcp)
        if outside.stopped(client):
            return _error("stopped", OUTSIDE_STOPPED_MESSAGE)
        args: Dict[str, Any] = {"instruction": instruction, "session_id": session_id,
                                "question_cap": question_cap, "pause_seconds": pause_seconds}

        def work(answer):
            answer(runs.file_outside_run(client, args))

        result = await anyio.to_thread.run_sync(
            lambda: hop(work, FILE_TIMEOUT_S))
        if not result.get("ok"):
            return _error(result.get("code") or "refused",
                          result.get("message") or "WIMI could not file the run.")
        run = result["run"]
        return json.dumps({"ok": True, "run_id": run["id"], "status": run["status"],
                           "question_cap": run["question_cap"],
                           "pause_seconds": run["pause_seconds"],
                           "session_id": run["session_id"],
                           "message": WAITING_MESSAGE}, indent=2, ensure_ascii=False)

    @mcp.tool(name="loop_run_status", description=(
        "A run over a session's progress: its status (waiting, running, "
        "paused, finished, stopped), why it paused or stopped, how many "
        "questions it has taken of its cap, how many were done, failed or "
        "skipped, and its questions, newest last."))
    async def loop_run_status(run_id: int) -> str:
        from app.loop_run_panel import REASON_TEXT, progress_line
        from database.exceptions import ProfileSchemaMismatchError
        try:
            with open_served_profile(ctx) as (_served, db):
                run = db.get_loop_run(run_id)
                items = db.list_loop_items(run_id) if run is not None else []
        except ProfileUnavailable as exc:
            return _error(exc.code, str(exc))
        except ProfileSchemaMismatchError as exc:
            return _error(f"profile_schema_{exc.state}", str(exc))
        if run is None:
            return _error("no_run", "There is no such run.")
        shown = items[-STATUS_ITEMS:]
        return json.dumps({
            "ok": True, "run_id": run["id"], "status": run["status"],
            "pause_reason": run["pause_reason"],
            "why": REASON_TEXT.get(run["pause_reason"] or ""),
            "progress": progress_line(run),
            "question_cap": run["question_cap"], "collect_mode": run["collect_mode"],
            "session_id": run["session_id"], "batch_id": run["batch_id"],
            "questions": run["items_total"], "done": run["items_done"],
            "failed": run["items_failed"], "skipped": run["items_skipped"],
            "items": [{k: i[k] for k in ("ordinal", "status", "reason", "note")}
                      for i in shown],
            "items_cut": len(items) - len(shown),
        }, indent=2, ensure_ascii=False)


def _register_report(mcp: FastMCP, ctx: ServerContext) -> None:
    """``report_loop_question``, on a server answering one question of a
    run (#1198)."""

    @mcp.tool(name=REPORT_TOOL_NAME, description=(
        "Only in a run over a session: say how this question ended, instead "
        "of ending your reply with the LOOP: line. outcome is next (you "
        "finished this question and the pane is on the next one), last (you "
        "finished it and there is no next question) or failed (you could "
        "not finish it; give a few words on why in note, and move the pane "
        "to the next question first if you can). Call it once, as your last "
        "step, then end your reply. If you also write a LOOP: line, the line "
        "counts. It changes nothing else in WIMI."))
    async def report_loop_question(outcome: str, note: Optional[str] = None) -> str:
        if ctx.loop_run is None:
            return _error("not_in_run", NOT_IN_RUN_MESSAGE)
        kind = str(outcome or "").strip().lower()
        if kind not in REPORT_OUTCOMES:
            return _error("bad_outcome", BAD_OUTCOME_MESSAGE)
        text = " ".join(str(note or "").split())[:300]
        return json.dumps({"ok": True, "report": kind, "note": text,
                           "message": REPORTED_MESSAGE.format(kind=kind)},
                          indent=2, ensure_ascii=False)
