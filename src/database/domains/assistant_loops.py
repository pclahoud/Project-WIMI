"""The record of an assistant loop run (#1102 Wave 0, m059).

A loop run takes one question of a question bank block at a time, each
question its own short assistant turn on a fresh conversation (owner's
decision 4 on #1102). This mixin keeps the run's progress in the profile, so
a run can be paused and resumed, also after a restart. It drives nothing:
the run driver (Wave 1) and the panel (Wave 3) call it. Plan:
``docs/planning/ASSISTANT_LOOP_TASKS_PLAN.md``.

The rules kept here, so every caller meets the same ones:

* A run belongs to a review session (decision 6) that must exist; starting
  a run never creates one.
* ``collect_mode`` is :data:`COLLECT_MODES` and is never remembered
  (decision 1); the question cap and the pause are checked with
  ``PreferencesMixin``'s ranges (decision 5) but remembering them is the
  caller's choice (``set_loop_question_cap`` / ``set_loop_pause_seconds``).
* A run moves only along :data:`RUN_TRANSITIONS`; ``finished`` and
  ``stopped`` are final. Stop, the student touching the pane, browser
  control turned off, a close or a profile switch all PAUSE a run (the
  plan's *Stop*), so a run is ``stopped`` only when the student ends it.
* A run never takes more questions than its cap.
* :meth:`consecutive_loop_failures` counts the failed questions at the
  tail; three pause the run (decision 7, :data:`FAILURES_TO_PAUSE`). A
  skip (a refused removal, decision 8) does not count toward them.

Every write is ``self.transaction()``; nothing here commits on its own.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from ..exceptions import ValidationError

__all__ = ["AssistantLoopsMixin", "COLLECT_MODES", "RUN_STATUSES",
           "ITEM_STATUSES", "RUN_TRANSITIONS", "FAILURES_TO_PAUSE",
           "MAX_NOTE_CHARS"]

#: What a run may collect (decision 1): metadata only, or with the
#: question text and explanation.
COLLECT_MODES = ("metadata", "with_text")

#: A run's status (m059's CHECK).
RUN_STATUSES = ("waiting", "running", "paused", "finished", "stopped")

#: A question's status (m059's CHECK).
ITEM_STATUSES = ("pending", "done", "failed", "skipped")

#: Where a run may go from each status. ``finished`` and ``stopped`` are
#: final. A waiting run (an outside client's, waiting for the student's
#: Start on the activity bar) either starts or is declined.
RUN_TRANSITIONS = {
    "waiting": ("running", "stopped"),
    "running": ("paused", "finished", "stopped"),
    "paused": ("running", "stopped"),
    "finished": (),
    "stopped": (),
}

#: Failed questions in a row that pause a run (decision 7).
FAILURES_TO_PAUSE = 3

#: A question's note is the driver's short summary; longer text is cut.
MAX_NOTE_CHARS = 300

_RUN_SELECT = (
    "SELECT r.id, r.instruction, r.collect_mode, r.question_cap,"
    " r.pause_seconds, r.session_id, r.batch_id, r.started_by, r.status,"
    " r.pause_reason, r.created_at, r.updated_at,"
    " (SELECT COUNT(*) FROM assistant_loop_items i WHERE i.run_id = r.id) AS items_total,"
    " (SELECT COUNT(*) FROM assistant_loop_items i WHERE i.run_id = r.id"
    "   AND i.status = 'done') AS items_done,"
    " (SELECT COUNT(*) FROM assistant_loop_items i WHERE i.run_id = r.id"
    "   AND i.status = 'failed') AS items_failed,"
    " (SELECT COUNT(*) FROM assistant_loop_items i WHERE i.run_id = r.id"
    "   AND i.status = 'skipped') AS items_skipped,"
    " (SELECT COUNT(*) FROM assistant_loop_items i WHERE i.run_id = r.id"
    "   AND i.status = 'pending') AS items_pending"
    " FROM assistant_loop_runs r"
)

_ITEM_SELECT = (
    "SELECT id, run_id, ordinal, status, reason, started_at, finished_at, note"
    " FROM assistant_loop_items"
)


def _int_id(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _text_or_none(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class AssistantLoopsMixin:
    """Create, read and advance the record of an assistant loop run."""

    # -- runs ---------------------------------------------------------------

    def create_loop_run(self, instruction: Any, *, session_id: Any,
                        collect_mode: str = "metadata",
                        question_cap: Any = None,
                        pause_seconds: Any = None,
                        started_by: Any = "panel",
                        batch_id: Any = None) -> Dict[str, Any]:
        """File a new run as ``waiting`` and return it.

        ``question_cap`` / ``pause_seconds`` of ``None`` take the student's
        remembered values (or the defaults). Nothing is remembered here.
        Refused with a sentence: an empty instruction, an unknown collect
        mode, a number outside its range, a session that does not exist, an
        empty ``started_by``, or a batch that does not exist."""
        text = _text_or_none(instruction) if isinstance(instruction, str) else None
        if not text:
            raise ValidationError("A loop run needs an instruction.")
        if collect_mode not in COLLECT_MODES:
            raise ValidationError(
                f"A loop run collects 'metadata' or 'with_text', not {collect_mode!r}.")
        cap = (self.get_loop_question_cap() if question_cap is None
               else self.check_loop_question_cap(question_cap))
        pause = (self.get_loop_pause_seconds() if pause_seconds is None
                 else self.check_loop_pause_seconds(pause_seconds))
        who = _text_or_none(started_by) if isinstance(started_by, str) else None
        if not who:
            raise ValidationError("A loop run must say who started it.")
        sid = _int_id(session_id)
        if sid is None or not self.fetchone(
                "SELECT 1 FROM review_sessions WHERE id = ?", (sid,)):
            raise ValidationError(
                "A loop run belongs to a review session. Open the session "
                "first, then start the run.")
        bid = None
        if batch_id is not None:
            bid = self._loop_batch_id(batch_id)
        with self.transaction():
            cur = self.execute(
                "INSERT INTO assistant_loop_runs (instruction, collect_mode,"
                " question_cap, pause_seconds, session_id, batch_id, started_by)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (text, collect_mode, cap, pause, sid, bid, who))
            run_id = cur.lastrowid
        return self.get_loop_run(run_id)

    def get_loop_run(self, run_id: Any) -> Optional[Dict[str, Any]]:
        """One run with its item counts, or ``None``."""
        rid = _int_id(run_id)
        if rid is None:
            return None
        return self.fetchone(_RUN_SELECT + " WHERE r.id = ?", (rid,))

    def list_loop_runs(self, *, session_id: Any = None,
                       statuses: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
        """Runs, newest first, optionally of one session and of some
        statuses (``statuses=('paused',)`` lists what Resume can offer)."""
        where, params = [], []
        if session_id is not None:
            sid = _int_id(session_id)
            if sid is None:
                return []
            where.append("r.session_id = ?")
            params.append(sid)
        if statuses is not None:
            wanted = list(statuses)
            for status in wanted:
                if status not in RUN_STATUSES:
                    raise ValidationError(f"There is no loop run status {status!r}.")
            if not wanted:
                return []
            where.append("r.status IN (%s)" % ",".join("?" * len(wanted)))
            params.extend(wanted)
        sql = (_RUN_SELECT + (" WHERE " + " AND ".join(where) if where else "")
               + " ORDER BY r.created_at DESC, r.id DESC")
        return self.fetchall(sql, tuple(params))

    def set_loop_run_status(self, run_id: Any, status: str, *,
                            pause_reason: Any = None) -> Dict[str, Any]:
        """Move a run to ``status`` along :data:`RUN_TRANSITIONS`.

        ``pause_reason`` is kept for a paused or stopped run (why it
        stopped: ``stop_pressed``, ``pane_touched``, ``control_off``,
        ``failures``, ``closed`` ... free text) and cleared otherwise. A run
        that starts running needs its batch first (:meth:`set_loop_run_batch`)."""
        run = self._loop_run_or_refuse(run_id)
        if status not in RUN_STATUSES:
            raise ValidationError(f"There is no loop run status {status!r}.")
        if status not in RUN_TRANSITIONS[run["status"]]:
            raise ValidationError(
                f"A {run['status']} loop run cannot become {status}.")
        if status == "running" and run["batch_id"] is None:
            raise ValidationError("A loop run needs its batch before it runs.")
        reason = _text_or_none(pause_reason) if status in ("paused", "stopped") else None
        with self.transaction():
            self.execute(
                "UPDATE assistant_loop_runs SET status = ?, pause_reason = ?,"
                " updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (status, reason, run["id"]))
        return self.get_loop_run(run["id"])

    def set_loop_run_batch(self, run_id: Any, batch_id: Any) -> Dict[str, Any]:
        """Name the run's one ``assistant_batches`` row. Set once: a run's
        changes are one batch (decision 4)."""
        run = self._loop_run_or_refuse(run_id)
        bid = self._loop_batch_id(batch_id)
        if run["batch_id"] is not None and run["batch_id"] != bid:
            raise ValidationError("This loop run already has its batch.")
        with self.transaction():
            self.execute(
                "UPDATE assistant_loop_runs SET batch_id = ?,"
                " updated_at = CURRENT_TIMESTAMP WHERE id = ?", (bid, run["id"]))
        return self.get_loop_run(run["id"])

    def pause_running_loop_runs(self, reason: Any = "closed") -> int:
        """Pause every run still marked ``running``: what a close, a profile
        switch or a restart finds. Returns how many it paused."""
        why = _text_or_none(reason) or "closed"
        with self.transaction():
            cur = self.execute(
                "UPDATE assistant_loop_runs SET status = 'paused', pause_reason = ?,"
                " updated_at = CURRENT_TIMESTAMP WHERE status = 'running'", (why,))
        return cur.rowcount

    def set_loop_run_collect_mode(self, run_id: Any, collect_mode: str) -> Dict[str, Any]:
        """Record the student's collect choice for a WAITING run (#1102
        Wave 3): an outside client's run is filed before the student has
        chosen, and the choice is made on the pane's activity bar at Start.
        Refused once the run has started, so a run never changes what it may
        collect part way through, and never remembered (decision 1)."""
        run = self._loop_run_or_refuse(run_id)
        if collect_mode not in COLLECT_MODES:
            raise ValidationError(
                f"A loop run collects 'metadata' or 'with_text', not {collect_mode!r}.")
        if run["status"] != "waiting":
            raise ValidationError(
                "What a run may collect is chosen before it starts.")
        with self.transaction():
            self.execute(
                "UPDATE assistant_loop_runs SET collect_mode = ?,"
                " updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (collect_mode, run["id"]))
        return self.get_loop_run(run["id"])

    def loop_run_for_batch(self, batch_id: Any) -> Optional[Dict[str, Any]]:
        """The run whose changes are ``batch_id``, or ``None`` (#1102 Wave 3:
        the Assistant changes page draws a run's batch as the run)."""
        bid = _int_id(batch_id)
        if bid is None:
            return None
        return self.fetchone(_RUN_SELECT + " WHERE r.batch_id = ?"
                             " ORDER BY r.id DESC LIMIT 1", (bid,))

    def stop_waiting_loop_runs(self, reason: Any = "not_started") -> int:
        """Stop every run still ``waiting`` for the student's Start: what a
        restart or a profile switch finds, when the outside client that
        asked is no longer there to be answered (#1102 Wave 3). Returns how
        many it stopped."""
        why = _text_or_none(reason) or "not_started"
        with self.transaction():
            cur = self.execute(
                "UPDATE assistant_loop_runs SET status = 'stopped', pause_reason = ?,"
                " updated_at = CURRENT_TIMESTAMP WHERE status = 'waiting'", (why,))
        return cur.rowcount

    # -- questions ------------------------------------------------------------

    def add_loop_item(self, run_id: Any) -> Dict[str, Any]:
        """Start the run's next question: a ``pending`` item at the next
        ordinal. Refused on a run that is not running and past the cap."""
        run = self._loop_run_or_refuse(run_id)
        if run["status"] != "running":
            raise ValidationError(
                f"A {run['status']} loop run takes no more questions.")
        with self.transaction():
            row = self.fetchone(
                "SELECT COALESCE(MAX(ordinal), 0) AS n FROM assistant_loop_items"
                " WHERE run_id = ?", (run["id"],))
            ordinal = row["n"] + 1
            if ordinal > run["question_cap"]:
                raise ValidationError(
                    f"This loop run stops at {run['question_cap']} questions.")
            cur = self.execute(
                "INSERT INTO assistant_loop_items (run_id, ordinal, status, started_at)"
                " VALUES (?, ?, 'pending', CURRENT_TIMESTAMP)", (run["id"], ordinal))
            self.execute(
                "UPDATE assistant_loop_runs SET updated_at = CURRENT_TIMESTAMP"
                " WHERE id = ?", (run["id"],))
            item_id = cur.lastrowid
        return self.get_loop_item(item_id)

    def get_loop_item(self, item_id: Any) -> Optional[Dict[str, Any]]:
        iid = _int_id(item_id)
        if iid is None:
            return None
        return self.fetchone(_ITEM_SELECT + " WHERE id = ?", (iid,))

    def list_loop_items(self, run_id: Any) -> List[Dict[str, Any]]:
        """A run's questions in order."""
        rid = _int_id(run_id)
        if rid is None:
            return []
        return self.fetchall(_ITEM_SELECT + " WHERE run_id = ? ORDER BY ordinal", (rid,))

    def update_loop_item(self, item_id: Any, status: str, *,
                         reason: Any = None, note: Any = None) -> Dict[str, Any]:
        """Record how a question ended (``done``, ``failed``, ``skipped``),
        with a ``reason`` (``step_cap``, ``stuck``, ``removal_refused`` ...)
        and a short ``note``, cut to :data:`MAX_NOTE_CHARS`.

        ``pending`` puts a question back to be redone on Resume (the panel's
        Stop mid-question, plan's *Stop*), clearing its end, reason and note."""
        item = self.get_loop_item(item_id)
        if item is None:
            raise ValidationError("There is no such question in a loop run.")
        if status not in ITEM_STATUSES:
            raise ValidationError(f"There is no loop question status {status!r}.")
        if status == "pending":
            why, text = None, None
        else:
            why = _text_or_none(reason)
            text = _text_or_none(note)
            if text is not None and len(text) > MAX_NOTE_CHARS:
                text = text[:MAX_NOTE_CHARS - 1].rstrip() + "…"
        with self.transaction():
            self.execute(
                "UPDATE assistant_loop_items SET status = ?, reason = ?, note = ?,"
                " finished_at = CASE WHEN ? = 'pending' THEN NULL ELSE CURRENT_TIMESTAMP END"
                " WHERE id = ?", (status, why, text, status, item["id"]))
            self.execute(
                "UPDATE assistant_loop_runs SET updated_at = CURRENT_TIMESTAMP"
                " WHERE id = ?", (item["run_id"],))
        return self.get_loop_item(item["id"])

    def consecutive_loop_failures(self, run_id: Any) -> int:
        """Failed questions at the tail of the run, newest back. A skip
        (decision 8) and a question still pending are passed over: neither
        counts toward :data:`FAILURES_TO_PAUSE`, and neither ends the
        streak. A done question ends it."""
        count = 0
        for item in reversed(self.list_loop_items(run_id)):
            if item["status"] == "failed":
                count += 1
            elif item["status"] == "done":
                break
        return count

    # -- helpers ----------------------------------------------------------------

    def _loop_run_or_refuse(self, run_id: Any) -> Dict[str, Any]:
        run = self.get_loop_run(run_id)
        if run is None:
            raise ValidationError("There is no such loop run.")
        return run

    def _loop_batch_id(self, batch_id: Any) -> int:
        bid = _int_id(batch_id)
        if bid is None or not self.fetchone(
                "SELECT 1 FROM assistant_batches WHERE id = ?", (bid,)):
            raise ValidationError("There is no such batch of assistant changes.")
        return bid
