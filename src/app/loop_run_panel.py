"""The window's half of an assistant loop run (#1102 Wave 3).

A loop run takes one question of a question bank block at a time, each its
own short turn on a fresh conversation (owner's decision 4 on #1102). Wave 0
keeps its record (``database.domains.assistant_loops``) and Wave 1 drives it
(``app.assistant.loop_runs.LoopRunDriver``, on the panel's jobs thread).
This module is what starts, pauses and resumes a run from the window, on the
GUI thread, for two callers:

* **the assistant panel** (``AssistantPanelBridge``'s ``startLoopRun``,
  ``pauseLoopRun``, ``resumeLoopRun``, ``endLoopRun`` and
  ``getLoopRunState``): the run dialog, the progress line and Resume;
* **an outside MCP client** (owner 2026-12-01: on the pane's activity bar):
  ``start_loop_run`` (``mcp_tools.loop_runs``) files a *waiting* run through
  :meth:`LoopRunPanel.file_outside_run`, and only the student's Start on the
  bar (:meth:`start`) runs it, with the collect choice made there.

Either way the run is driven by WIMI's own assistant: the model chosen in
Settings, WIMI, through the panel's transport, with the panel's switches.

The rules kept here, each the owner's on #1102:

* **Start is refused with a sentence while browser control is off**
  (decision 2), and with no review session named (decision 6: the entry
  form's session, which the pane already follows, #991). Starting a run
  never creates a session.
* **The question cap and the pause are remembered; the collect choice never
  is** (decisions 1 and 5): the dialog's fields start from the remembered
  values (``RunStore.start`` remembers them on a first start) and the
  collect choice starts on metadata only every time.
* **Everything that stops a run pauses it** (the plan's *Stop*): the panel's
  Stop, New, the student touching the pane (decision 2, Wave 2's
  ``PaneTouchWatcher``, armed here for the length of a run), the bar's Stop
  for an outside client's run, browser control turned off, a profile switch
  and closing WIMI. :meth:`settle` pauses a run a close left ``running``
  when its profile next opens, so Resume is offered after a restart.

Only the GUI thread calls this. The driver reaches the run's record through
:meth:`_on_gui_for`, the panel's queued hop, and only while the profile the
run started in is still the one open.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

__all__ = ["ACCOUNT_WARNING", "LoopRunPanel", "NO_SESSION_MESSAGE", "REASON_TEXT",
           "TEXT_COPY_WARNING", "progress_line", "session_label"]

logger = logging.getLogger(__name__)

#: The warning shown before EVERY run (decision 2: "warn, then allow"),
#: naming the risk to the student's question bank account. The panel's
#: dialog (assistant.html) carries the same words; a test keeps them equal.
ACCOUNT_WARNING = (
    "WIMI will work through your question bank by itself, pressing its "
    "buttons one question after another. A question bank may treat that as "
    "automated use against its terms and could lock or close your account. "
    "Stay nearby: touching the question bank pane, or Stop, pauses the run.")

#: Beside the text-copying choice (decision 1), asked every run.
TEXT_COPY_WARNING = (
    "WIMI copies the question's text and explanation from your question "
    "bank into your entries, each marked as copied from the bank. Your "
    "bank's terms may not allow copying, and the text goes to the model you "
    "chose. This choice is for this run only.")

#: Start with no review session open (decision 6).
NO_SESSION_MESSAGE = (
    "A run belongs to a review session. Open the session on the entry form "
    "first (Session setup starts one), then start the run.")

UNDONE_MESSAGE = (
    "You undid this run's changes, so it cannot carry on. Start a new run "
    "over the session.")

NOT_PAUSED_MESSAGE = "That run is not paused, so there is nothing to resume."

NOTHING_RUNNING_MESSAGE = "No run is going, so there is nothing to stop."

#: Why a run paused or ended, as the panel says it. Keys are
#: ``assistant_loop_runs.pause_reason`` values.
REASON_TEXT = {
    "stop_pressed": "You pressed Stop.",
    "pane_touched": "You touched the question bank pane.",
    "bar_stop": "You pressed Stop on the question bank pane's bar.",
    "control_off": "\"Control the bank page\" was turned off.",
    "failures": "Three questions in a row failed.",
    "closed": "WIMI closed, or the profile changed, while it ran.",
    "undone": "You undid the run's changes.",
    "batch_deleted": "The run's changes were deleted.",
    "ended": "You ended it.",
    "declined": "You chose Don't on the question bank pane's bar.",
    "client_gone": "The app that asked for it was gone before you answered.",
    "not_started": "It could not start.",
    # #1193 Q6: the plan's usage limit pauses a run at once.
    "usage_limit": "Your plan reached its usage limit. Press Resume once it resets.",
}


def _counts(run: Dict[str, Any]) -> str:
    parts = []
    if run.get("items_failed"):
        parts.append(f"{run['items_failed']} failed")
    if run.get("items_skipped"):
        parts.append(f"{run['items_skipped']} skipped")
    return (", " + ", ".join(parts)) if parts else ""


def progress_line(run: Dict[str, Any]) -> str:
    """The run's one line: *"Question 14 of 40, 2 skipped"* while it runs,
    and where it stopped, with why, once it has (plan, Wave 3)."""
    n, cap = int(run.get("items_total") or 0), int(run.get("question_cap") or 0)
    status = run.get("status")
    counts = _counts(run)
    reason = REASON_TEXT.get(run.get("pause_reason") or "", "")
    if status == "running":
        if n == 0:
            return f"Starting the run, up to {cap} questions."
        return f"Question {n} of {cap}{counts}."
    if status == "waiting":
        return f"Waiting for you to press Start: up to {cap} questions."
    if status == "paused":
        line = (f"Paused at question {n} of {cap}{counts}." if n
                else f"Paused before its first question, up to {cap}.")
        return (line + " " + reason).strip()
    if status == "finished":
        done = "question" if n == 1 else "questions"
        return f"Finished after {n} {done} of up to {cap}{counts}."
    line = f"Ended after {n} of up to {cap} questions{counts}."
    return (line + " " + reason).strip()


def session_label(db, session_id: Optional[int]) -> Optional[str]:
    """How the panel names a review session: its exam, its day and its
    bank, or ``None`` when there is no such session."""
    if session_id is None:
        return None
    try:
        session = db.get_review_session(int(session_id))
    except Exception:  # noqa: BLE001 - a label is never worth a failure
        return None
    if session is None:
        return None
    parts = [getattr(session, "session_name", None) or getattr(session, "exam_name", None)
             or f"Session {session_id}", str(getattr(session, "date_encountered", "") or "")]
    source = getattr(session, "source_name", None)
    if source:
        parts.append(source)
    return ", ".join(p for p in parts if p)


class LoopRunPanel:
    """Starts, pauses and resumes loop runs for ``panel`` (an
    ``AssistantPanelBridge``), on the GUI thread. See the module."""

    #: How many paused runs the panel lists with Resume.
    PAUSED_SHOWN = 3

    def __init__(self, panel):
        self._panel = panel
        #: The run the panel's jobs are driving: ``{"run_id", "pin",
        #: "started_by"}``, or ``None``.
        self._active: Optional[Dict[str, Any]] = None

    # -- the window's other halves --------------------------------------------

    @property
    def _bridge(self):
        return self._panel._bridge

    def _db(self):
        return getattr(self._bridge, "user_db", None)

    def _pane(self):
        getter = getattr(self._bridge, "_get_browser_pane_controller", None)
        try:
            return getter() if callable(getter) else None
        except Exception:  # noqa: BLE001 - no pane is no watcher
            return None

    def _outside(self):
        driver = getattr(self._bridge, "_screen_driver", None)
        return getattr(driver, "outside", None)

    def attach(self) -> None:
        """Answer outside clients' runs on the activity bar."""
        outside = self._outside()
        if outside is not None and hasattr(outside, "offer_loop_run"):
            outside.loop_runs = self

    @property
    def active_run_id(self) -> Optional[int]:
        return self._active["run_id"] if self._active else None

    # -- what the panel reads -------------------------------------------------

    def view(self, db, run: Dict[str, Any]) -> Dict[str, Any]:
        """A run as the panel and ``loop_run_status`` show it."""
        keep = ("id", "instruction", "status", "pause_reason", "question_cap",
                "pause_seconds", "collect_mode", "session_id", "started_by",
                "items_total", "items_done", "items_failed", "items_skipped",
                "batch_id")
        out = {k: run.get(k) for k in keep}
        out["progress"] = progress_line(run)
        out["reason_text"] = REASON_TEXT.get(run.get("pause_reason") or "")
        out["session_label"] = session_label(db, run.get("session_id"))
        out["active"] = run.get("id") == self.active_run_id
        return out

    def state(self) -> Dict[str, Any]:
        """What the run dialog and the run strip draw."""
        db = self._db()
        if db is None:
            return {"profile": False}
        session_id = self._panel._entry_form_session()
        runs: List[Dict[str, Any]] = []
        try:
            running = db.list_loop_runs(statuses=("running",))
            paused = db.list_loop_runs(statuses=("paused",))[: self.PAUSED_SHOWN]
            runs = [self.view(db, r) for r in running + paused]
            defaults = {"question_cap": db.get_loop_question_cap(),
                        "pause_seconds": db.get_loop_pause_seconds()}
            control = bool(db.is_browser_control_enabled())
        except Exception as exc:  # noqa: BLE001 - the panel still draws
            logger.warning("loop run state: %s", type(exc).__name__)
            defaults, control = {"question_cap": 40, "pause_seconds": 3}, False
        return {
            "profile": True,
            "session_id": session_id,
            "session_label": session_label(db, session_id),
            "defaults": defaults,
            "ranges": {"question_cap": list(db.LOOP_QUESTION_CAP_RANGE),
                       "pause_seconds": list(db.LOOP_PAUSE_SECONDS_RANGE)},
            "browser_control_enabled": control,
            "runs": runs,
        }

    # -- refusals -------------------------------------------------------------

    def _launch_problem(self, db) -> Optional[Dict[str, Any]]:
        """Why no run can start now, as ``{"ok": False, ...}``, or ``None``."""
        from app.assistant.loop_runs import CONTROL_OFF_MESSAGE
        problem = self._panel._setup_problem()
        if problem is not None:
            return {"ok": False, "code": problem[0], "message": problem[1]}
        if not db.is_browser_control_enabled():
            return {"ok": False, "code": "control_off", "message": CONTROL_OFF_MESSAGE}
        if self._panel.jobs.busy:
            from app.assistant.jobs import BUSY_MESSAGE
            return {"ok": False, "code": "busy", "message": BUSY_MESSAGE}
        return None

    @staticmethod
    def _int_or_none(value: Any) -> Any:
        if value in (None, ""):
            return None
        if isinstance(value, str) and value.strip().lstrip("-").isdigit():
            return int(value.strip())
        return value

    # -- the panel's dialog ----------------------------------------------------

    def start_new(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """The run dialog's Start: file the run for the entry form's session
        and start it. The dialog's collect choice applies to this run only."""
        from database.exceptions import ValidationError
        db = self._db()
        if db is None:
            from app.bridge_domains.assistant_panel import SETUP_MESSAGES
            return {"ok": False, "code": "no_profile", "message": SETUP_MESSAGES["no_profile"]}
        session_id = self._panel._entry_form_session()
        if session_id is None:
            return {"ok": False, "code": "no_session", "message": NO_SESSION_MESSAGE}
        problem = self._launch_problem(db)
        if problem is not None:
            return problem
        try:
            run = db.create_loop_run(
                params.get("instruction"), session_id=session_id,
                collect_mode=params.get("collect_mode") or "metadata",
                question_cap=self._int_or_none(params.get("question_cap")),
                pause_seconds=self._int_or_none(params.get("pause_seconds")),
                started_by="panel")
        except ValidationError as exc:
            return {"ok": False, "code": "refused", "message": str(exc)}
        launched = self._launch(db, run["id"], "panel")
        if not launched.get("ok"):
            try:
                db.set_loop_run_status(run["id"], "stopped", pause_reason="not_started")
            except ValidationError:
                pass
            return launched
        # The driver starts it on the jobs thread; its events draw the strip.
        return {"ok": True, "run_id": run["id"]}

    def resume(self, run_id: int) -> Dict[str, Any]:
        """Resume a paused run, also one paused by a close or a restart."""
        db = self._db()
        if db is None:
            from app.bridge_domains.assistant_panel import SETUP_MESSAGES
            return {"ok": False, "code": "no_profile", "message": SETUP_MESSAGES["no_profile"]}
        run = db.get_loop_run(run_id)
        if run is None or run["status"] != "paused":
            return {"ok": False, "code": "not_paused", "message": NOT_PAUSED_MESSAGE}
        refused = self._batch_problem(db, run)
        if refused is not None:
            return refused
        problem = self._launch_problem(db)
        if problem is not None:
            return problem
        launched = self._launch(db, run["id"], run["started_by"])
        if not launched.get("ok"):
            return launched
        return {"ok": True, "run_id": run["id"]}

    @staticmethod
    def _batch_problem(db, run: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        from app.assistant.loop_runs import BATCH_DELETED_MESSAGE
        if run["batch_id"] is None:
            if run["items_total"]:
                return {"ok": False, "code": "batch_deleted", "message": BATCH_DELETED_MESSAGE}
            return None
        batch = db.get_assistant_batch(run["batch_id"])
        if batch is None:
            return {"ok": False, "code": "batch_deleted", "message": BATCH_DELETED_MESSAGE}
        if batch.get("undone_at"):
            return {"ok": False, "code": "undone", "message": UNDONE_MESSAGE}
        return None

    def pause(self) -> Dict[str, Any]:
        """The run strip's Stop: pause the run going now. The question under
        way is redone on Resume (the driver leaves it pending)."""
        if self._active is None or not self._panel.jobs.busy:
            return {"ok": False, "code": "nothing_running", "message": NOTHING_RUNNING_MESSAGE}
        self._panel._stop_browser()
        self._panel.jobs.cancel()
        return {"ok": True}

    def end(self, run_id: int) -> Dict[str, Any]:
        """End a paused run for good: it is no longer offered for Resume.
        What it already changed stays, with its batch's Undo."""
        from database.exceptions import ValidationError
        db = self._db()
        run = db.get_loop_run(run_id) if db is not None else None
        if run is None or run["status"] not in ("paused", "waiting"):
            return {"ok": False, "code": "not_paused",
                    "message": "Only a paused run can be ended here."}
        try:
            run = db.set_loop_run_status(run["id"], "stopped", pause_reason="ended")
        except ValidationError as exc:
            return {"ok": False, "code": "refused", "message": str(exc)}
        return {"ok": True, "run": self.view(db, run)}

    # -- outside clients (owner 2026-12-01: on the activity bar) ---------------

    def file_outside_run(self, client: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """``start_loop_run``'s work, on the GUI thread: file the run as
        waiting, metadata only until the student chooses, and offer it on
        the bar. Nothing runs until the student's Start there."""
        from database.exceptions import ValidationError
        db = self._db()
        outside = self._outside()
        if db is None:
            return {"ok": False, "code": "no_profile", "message": "No profile is open in WIMI."}
        if outside is None:
            return {"ok": False, "code": "pane_not_available",
                    "message": "This WIMI has no question bank pane."}
        try:
            run = db.create_loop_run(
                args.get("instruction"), session_id=args.get("session_id"),
                question_cap=args.get("question_cap"),
                pause_seconds=args.get("pause_seconds"), started_by=client)
        except ValidationError as exc:
            return {"ok": False, "code": "refused", "message": str(exc)}
        view = self.view(db, run)
        outside.offer_loop_run(client, {"run_id": run["id"], **{k: view[k] for k in (
            "instruction", "question_cap", "pause_seconds", "session_label")}})
        return {"ok": True, "run": view}

    def start(self, run_id: int, collect_mode: str) -> Dict[str, Any]:
        """The bar's Start, with the student's collect choice. Refused with
        a sentence the bar shows; the run then stays waiting."""
        from database.exceptions import ValidationError
        db = self._db()
        run = db.get_loop_run(run_id) if db is not None else None
        if run is None or run["status"] != "waiting":
            return {"ok": False, "code": "not_waiting", "message": "That run is no longer waiting."}
        problem = self._launch_problem(db)
        if problem is not None:
            return problem
        try:
            db.set_loop_run_collect_mode(run["id"], collect_mode)
        except ValidationError as exc:
            return {"ok": False, "code": "refused", "message": str(exc)}
        return self._launch(db, run["id"], run["started_by"])

    def decline(self, run_id: int) -> Dict[str, Any]:
        """The bar's Don't: the run is stopped, never started."""
        from database.exceptions import ValidationError
        db = self._db()
        run = db.get_loop_run(run_id) if db is not None else None
        if run is None or run["status"] != "waiting":
            return {"ok": False, "message": "That run is no longer waiting."}
        try:
            db.set_loop_run_status(run["id"], "stopped", pause_reason="declined")
        except ValidationError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    def stop_client(self, client: str) -> None:
        """The bar's Stop for ``client``: pause the run it started, if that
        is the run going now."""
        active = self._active
        if active is None or active.get("started_by") != client:
            return
        self._pause_now("bar_stop")

    # -- starting the driver ----------------------------------------------------

    def _on_gui_for(self, pin):
        """The driver's store hop: ``work(db)`` on this thread, against the
        window's connection, only while ``pin`` is still the open profile."""
        from app.bridge_domains.assistant_panel import PROFILE_CHANGED_MESSAGE
        panel = self._panel

        def on_gui(work, timeout):
            def run():
                db = self._db()
                if db is None or (db.user_id, Path(db.db_path)) != pin:
                    return {"ok": False, "code": "profile_changed",
                            "message": PROFILE_CHANGED_MESSAGE}
                return work(db)
            return panel._on_gui(run, "loop run", timeout, failure={
                "ok": False, "code": "store_failed",
                "message": "WIMI could not update the run just now."})
        return on_gui

    def _system_prompt(self) -> Optional[str]:
        from app.assistant.client import panel_system_prompt
        from app.assistant.conversation import Conversation
        holder = Conversation()
        holder.set_open_session(self._panel._entry_form_session())
        self._panel._snapshot_memories(holder)
        return panel_system_prompt(memories=holder.memory_note())

    def _launch(self, db, run_id: int, started_by: str) -> Dict[str, Any]:
        from app.assistant.loop_runs import LoopRunDriver, RunStore
        from app.bridge_domains.assistant_panel import SETUP_MESSAGES
        panel = self._panel
        try:
            engine = panel._engine()
        except Exception as exc:  # noqa: BLE001
            logger.warning("loop run engine: %s", type(exc).__name__)
            return {"ok": False, "code": "no_provider", "message": SETUP_MESSAGES["no_provider"]}
        pin = (db.user_id, Path(db.db_path))
        driver = LoopRunDriver(
            run_id, store=RunStore(self._on_gui_for(pin)), engine=engine,
            open_session=panel._open_session_for, emit=panel._from_jobs,
            system=self._system_prompt(), step_cap=panel._step_limit(),
            repeat_stop=panel._repeat_stop())
        confirmations = panel._confirmations()
        if started_by != "panel":
            # An outside client's run asks on the activity bar, as that
            # client (owner, #1102 comment 15625). Starting or resuming it
            # is the student's Resume for that client: a Stop pressed on the
            # bar before this holds no more.
            outside = self._outside()
            if outside is not None:
                outside.resume(started_by)
        elif confirmations is not None:
            confirmations.begin_turn()  # a Stop before this run holds no more
        started = panel.jobs.run_loop(driver)
        if not started.get("ok"):
            return {"ok": False, "code": started.get("code"), "message": started.get("message")}
        self._active = {"run_id": int(run_id), "pin": pin, "started_by": started_by,
                        "job_id": started.get("job_id")}
        self._arm()
        return {"ok": True, "job_id": started.get("job_id")}

    # -- the student's touch (decision 2, Wave 2's watcher) ----------------------

    def _watcher(self):
        return getattr(self._pane(), "touch_watcher", None)

    def _arm(self) -> None:
        watcher = self._watcher()
        if watcher is not None:
            watcher.arm(self._on_touch)

    def _disarm(self) -> None:
        watcher = self._watcher()
        if watcher is not None:
            watcher.disarm()

    def _on_touch(self, _kind: str) -> None:
        """The student touched the pane while a run acts: pause it, now."""
        self._pause_now("pane_touched")

    def _pause_now(self, reason: str) -> None:
        """Pause the active run with ``reason`` before the driver's own
        interrupt (which keeps a reason something else gave first), then
        stop the question under way."""
        from database.exceptions import ValidationError
        active = self._active
        if active is None:
            return
        db = self._db()
        if db is not None and (db.user_id, Path(db.db_path)) == active["pin"]:
            try:
                run = db.get_loop_run(active["run_id"])
                if run is not None and run["status"] == "running":
                    db.set_loop_run_status(run["id"], "paused", pause_reason=reason)
            except ValidationError:
                pass
        self._panel.jobs.cancel()

    # -- events, a close and a profile switch ------------------------------------

    def on_event(self, event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """A driver event reached the GUI thread. Returns the progress event
        for the panel's page (``loop_run_progress``), or ``None``."""
        kind = event.get("kind")
        if kind not in ("loop_run_started", "loop_question_started",
                        "loop_question_ended", "loop_run_ended"):
            return None
        active = self._active
        run_id = event.get("run_id")
        # The job id too: a paused run's last event, arriving after the
        # student already pressed Resume, belongs to the job that ended.
        ours = (active is not None and run_id == active["run_id"]
                and event.get("job_id") in (None, active.get("job_id")))
        if kind == "loop_run_ended" and ours:
            self._disarm()
            self._active = None
        db = self._db()
        if not ours or db is None or (db.user_id, Path(db.db_path)) != active["pin"]:
            return None
        run = db.get_loop_run(run_id)
        if run is None:
            return None
        view = self.view(db, run)
        if kind == "loop_run_ended" and event.get("status") in ("refused", "interrupted"):
            view["message"] = event.get("message")
            if run["status"] == "waiting" and run["started_by"] == "panel":
                # The dialog's run never started (browser control went off
                # between Start and the driver, say): it is not left waiting
                # for a Start nobody will be asked for.
                from database.exceptions import ValidationError
                try:
                    run = db.set_loop_run_status(run_id, "stopped", pause_reason="not_started")
                    view.update(self.view(db, run), message=view["message"])
                except ValidationError:
                    pass
        if active["started_by"] != "panel" and kind in ("loop_question_ended", "loop_run_ended"):
            outside = self._outside()
            if outside is not None:
                outside.record(active["started_by"], "Run: " + view["progress"])
        return {"kind": "loop_run_progress", "event": kind, "run": view}

    def settle(self) -> None:
        """A profile opened (or the window started on one): a run a close
        left ``running`` comes back paused with Resume, and a waiting run
        whose client cannot be answered any more is stopped."""
        self._disarm()
        self._active = None
        outside = self._outside()
        if outside is not None and hasattr(outside, "drop_loop_run_offers"):
            outside.drop_loop_run_offers()
        db = self._db()
        if db is None:
            return
        try:
            db.pause_running_loop_runs("closed")
            db.stop_waiting_loop_runs("client_gone")
        except Exception as exc:  # noqa: BLE001 - a profile still opens
            logger.warning("loop runs not settled: %s", type(exc).__name__)

    def close(self) -> None:
        """The window is closing: the run going now is paused here, on this
        thread, because the driver's own pause may not reach it in time."""
        active = self._active
        self._disarm()
        if active is None:
            return
        db = self._db()
        if db is not None and (db.user_id, Path(db.db_path)) == active["pin"]:
            try:
                db.pause_running_loop_runs("closed")
            except Exception as exc:  # noqa: BLE001
                logger.warning("loop run not paused at close: %s", type(exc).__name__)
        self._active = None
