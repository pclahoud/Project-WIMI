"""Calendar and scheduling domain mixin (#778, Wave 0).

Composed into :class:`UserDatabase`. Owns ``planned_sessions`` and
``session_templates`` (m033) and the one read the calendar page needs,
:meth:`get_calendar_range`.

Decisions this module encodes (owner, 2026-10-12, #778 comments #10729 and
#10743; the plan is ``docs/planning/CALENDAR_SCHEDULING_IMPLEMENTATION_PLAN.md``):

- **A plan is its own row, never a ``review_sessions`` row.** Starting a plan
  goes through :meth:`SessionsMixin.create_review_session`, the single
  ``INSERT INTO review_sessions`` in the tree, so #286's local-day guarantee
  and the timer round come for free, and ``total_sessions`` counts nothing
  until a session really exists.
- **Exam-less plans are allowed** (``exam_context_id`` nullable); scoping is
  by ``user_id``.
- **Weekly recurrence is expanded on read**, never stored
  (:mod:`._calendar_recurrence`). A series row carries ``recurrence_rule``;
  an occurrence the student starts, skips or edits is *materialised* as a
  child row with ``recurrence_parent_id`` and the occurrence's date, and that
  child then shadows the generated occurrence for that date.
- **A missed plan stays ``planned`` and reads as overdue** until the student
  acts; nothing here flips state on a timer (#382's rule).
- **Starting a past-dated plan writes ``date_encountered = planned_date``**
  unless the caller overrides it; the streak and heatmap read that column.
- **The goal link is a display projection** (#70, #71 untouched):
  :meth:`get_goal_plan_summary` recounts and stores nothing.

Dates: ``planned_date`` is the student's LOCAL calendar day, handled as
:class:`datetime.date` in Python and compared in Python. Nothing here uses
SQLite's ``date('now')``, which is UTC (#286).
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from app_logging import ErrorCategory

from ..base_db import DatabaseIntegrityError
from ..exceptions import PlannedSessionError
from ._calendar_recurrence import (
    RecurrenceRuleError,
    WeeklyRule,
    _iter_occurrences,
    expand_weekly,
    parse_rrule,
)

# start_planned_session's "the caller did not say" marker, distinct from None
# ("no bank", "no time limit"), so an older caller keeps the plan's values.
_FROM_PLAN = object()

_PLAN_STATUSES = ("planned", "started", "skipped", "cancelled")
_EDITABLE_WHILE_PLANNED = (
    "title", "planned_date", "planned_start_time", "planned_duration_minutes",
    "planned_questions", "question_source_id", "goal_id", "notes",
    "exam_context_id", "recurrence_rule",
)
# A plan field the caller did not name. A template fills only these: a field
# the caller named, even as None, is what the student chose (#1047).
_UNSET: Any = object()
_TEMPLATE_FILLED = (
    ("exam_context_id", "exam_context_id"),
    ("question_source_id", "question_source_id"),
    ("planned_start_time", "default_start_time"),
    ("planned_duration_minutes", "default_duration_minutes"),
    ("planned_questions", "default_questions"),
    ("title", "name"),
)
_TEMPLATE_FIELDS = (
    "question_source_id", "name", "default_start_time",
    "default_duration_minutes", "default_questions", "notes",
)


def _iso(d: Optional[date]) -> Optional[str]:
    return d.isoformat() if d is not None else None


def _as_date(value: Any, what: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise PlannedSessionError(f"{what} must be a date written YYYY-MM-DD, not {value!r}") from None
    raise PlannedSessionError(f"{what} must be a date, not {type(value).__name__}")


def _check_time(value: Optional[str]) -> Optional[str]:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        raise PlannedSessionError(f"a start time is written HH:MM, not {value!r}")
    hh, mm = value[:2], value[3:]
    if not (hh.isdigit() and mm.isdigit() and 0 <= int(hh) <= 23 and 0 <= int(mm) <= 59):
        raise PlannedSessionError(f"a start time is written HH:MM on a 24-hour clock, not {value!r}")
    return value


# The Plan dialog's and Session setup's question inputs both say max="1000";
# the database refuses the same ceiling so the two cannot disagree (#1057).
PLANNED_QUESTIONS_MAX = 1000


def _check_minutes(value: Optional[int], what: str) -> Optional[int]:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 1440:
        raise PlannedSessionError(f"{what} must be a whole number of minutes between 1 and 1440.")
    return value


def _check_question_count(value: Optional[int], what: str) -> Optional[int]:
    """A planned number of questions: a whole number from 1 to
    :data:`PLANNED_QUESTIONS_MAX`. ``what`` is the student's word for the
    field, never a column name (#1057)."""
    if value is None:
        return None
    if (not isinstance(value, int) or isinstance(value, bool)
            or not 1 <= value <= PLANNED_QUESTIONS_MAX):
        raise PlannedSessionError(
            f"{what} must be a whole number between 1 and {PLANNED_QUESTIONS_MAX}.")
    return value


class CalendarMixin:
    """Planned sessions, templates, the calendar range read and reminders."""

    # ------------------------------------------------------------- validation

    def _calendar_check_exam(self, exam_context_id: Optional[int]) -> None:
        if exam_context_id is None:
            return
        exam = self.get_exam_context_config(exam_context_id)
        if exam is None or exam.user_id != self.user_id:
            raise PlannedSessionError(f"Exam {exam_context_id} is not one of this profile's exams")

    def _calendar_check_source(self, question_source_id: Optional[int],
                               exam_context_id: Optional[int]) -> None:
        if question_source_id is None:
            return
        source = self.get_question_source(question_source_id)
        if source is None or source.user_id != self.user_id:
            raise PlannedSessionError(f"Question bank {question_source_id} does not exist")
        if exam_context_id is None:
            raise PlannedSessionError("A question bank belongs to an exam; choose the exam first")
        # A bank fits an exam it is listed on (question_source_exams, #989).
        if not self._calendar_source_fits_exam(source, exam_context_id):
            raise PlannedSessionError(
                f"Question bank {question_source_id} is not listed on this exam")

    def _calendar_source_fits_exam(self, source, exam_context_id: int) -> bool:
        return self.source_is_on_exam(source.id, exam_context_id)

    def _calendar_check_goal(self, goal_id: Optional[int]) -> None:
        if goal_id is None:
            return
        row = self.fetchone("SELECT id FROM user_goals WHERE id = ? AND user_id = ?",
                            (goal_id, self.user_id))
        if row is None:
            raise PlannedSessionError(f"Goal {goal_id} is not one of this profile's goals")

    def _calendar_check_template(self, template_id: Optional[int]) -> Optional[Dict[str, Any]]:
        if template_id is None:
            return None
        row = self.fetchone("SELECT * FROM session_templates WHERE id = ? AND user_id = ?",
                            (template_id, self.user_id))
        if row is None:
            raise PlannedSessionError(f"Template {template_id} is not one of this profile's templates")
        return row

    @staticmethod
    def _calendar_check_rule(rule: Optional[str], start: date) -> Optional[str]:
        if rule is None or rule == "":
            return None
        try:
            parsed = parse_rrule(rule)
        except RecurrenceRuleError as e:
            raise PlannedSessionError(str(e)) from None
        # A series that falls on no day is drawn nowhere, and the page has no
        # way to reach a series row, so it would sit unseen feeding the
        # reminders and the export (#1048). The parser already refuses
        # COUNT=0; an end date before the first session is the other way in.
        if parsed.until is not None and parsed.until < start:
            raise PlannedSessionError(
                f"A weekly series cannot end ({parsed.until.isoformat()}) before it "
                f"starts ({start.isoformat()}). Choose an end date on or after the first session")
        if next(_iter_occurrences(start, parsed), None) is None:
            raise PlannedSessionError(
                f"This weekly series ends ({parsed.until.isoformat()}) before its first "
                "session, so it would never appear on your calendar. Choose a later end date")
        return parsed.to_rrule(start)

    # ------------------------------------------------------------- planned sessions

    def normalise_planned_fields(
        self,
        planned_date: Any,
        *,
        exam_context_id: Optional[int] = _UNSET,
        question_source_id: Optional[int] = _UNSET,
        template_id: Optional[int] = None,
        goal_id: Optional[int] = None,
        title: Optional[str] = _UNSET,
        planned_start_time: Optional[str] = _UNSET,
        planned_duration_minutes: Optional[int] = _UNSET,
        planned_questions: Optional[int] = _UNSET,
        notes: Optional[str] = None,
        recurrence_rule: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Every check :meth:`create_planned_session` makes before it writes,
        and the values it would write, as one public read (#984 T3.2).

        Both the Calendar's own create and an assistant's proposal go
        through this, so a time, a length, a bank or a rule refused by one
        is refused by the other. A template fills only a field the caller
        did not name: one named as ``None`` was cleared on purpose and stays
        cleared, so the Calendar's dialog, which names every field, saves
        exactly what its form shows (#1047).
        Raises :class:`PlannedSessionError` with a sentence; writes nothing.
        """
        day = _as_date(planned_date, "planned_date")
        template = self._calendar_check_template(template_id)
        given = {
            "exam_context_id": exam_context_id, "question_source_id": question_source_id,
            "planned_start_time": planned_start_time,
            "planned_duration_minutes": planned_duration_minutes,
            "planned_questions": planned_questions, "title": title,
        }
        for field, template_field in _TEMPLATE_FILLED:
            if given[field] is _UNSET:
                given[field] = template[template_field] if template is not None else None
        exam_context_id, question_source_id = given["exam_context_id"], given["question_source_id"]
        planned_start_time, title = given["planned_start_time"], given["title"]
        planned_duration_minutes = given["planned_duration_minutes"]
        planned_questions = given["planned_questions"]
        self._calendar_check_exam(exam_context_id)
        self._calendar_check_source(question_source_id, exam_context_id)
        self._calendar_check_goal(goal_id)
        return {
            "planned_date": day.isoformat(),
            "exam_context_id": exam_context_id,
            "question_source_id": question_source_id,
            "template_id": template_id,
            "goal_id": goal_id,
            "title": title,
            "planned_start_time": _check_time(planned_start_time),
            "planned_duration_minutes": _check_minutes(
                planned_duration_minutes, "The planned length"),
            "planned_questions": _check_question_count(planned_questions, "The number of questions"),
            "notes": notes,
            "recurrence_rule": self._calendar_check_rule(recurrence_rule, day),
        }

    def plan_series_removal(self, series_id: int) -> Dict[str, Any]:
        """What removing a weekly series would do, without doing it (#984,
        owner's answer 4 on the plan: option (b)).

        A series none of whose occurrences was started is deleted whole, as
        :meth:`delete_planned_session` does. A series with a started
        occurrence is never deleted: that would cascade away the started
        occurrences' plan rows and leave their sessions with no plan. It is
        ENDED instead -- its rule gains ``UNTIL`` the day before the first
        unstarted occurrence after the last started one -- so every started
        occurrence keeps its row and its link to its session, and nothing
        after it is drawn again.

        Returns ``{"action": "delete" | "end", "series_id", "started": [...],
        "until": "YYYY-MM-DD" | None, "rule": new rule | None,
        "first_removed": "YYYY-MM-DD" | None}``. Raises
        :class:`PlannedSessionError` when there is nothing left to remove.
        """
        series = self._plan_row_or_raise(series_id)
        if not series["recurrence_rule"]:
            raise PlannedSessionError(f"Planned session {series_id} is not a series")
        started = [r["planned_date"] for r in self.fetchall(
            "SELECT planned_date FROM planned_sessions WHERE recurrence_parent_id = ?"
            " AND status = 'started' ORDER BY planned_date", (series_id,))]
        if not started:
            return {"action": "delete", "series_id": series_id, "started": [],
                    "until": None, "rule": None, "first_removed": series["planned_date"]}
        last = date.fromisoformat(started[-1])
        rule = parse_rrule(series["recurrence_rule"])
        start = date.fromisoformat(series["planned_date"])
        started_set = set(started)
        first_unstarted = None
        # The occurrence after the last started one; COUNT and UNTIL bound
        # the generator, and a year past ``last`` bounds an open-ended one
        # (no weekly rule here skips more than 52 weeks).
        for day in expand_weekly(start, rule, last + timedelta(days=1),
                                 last + timedelta(days=7 * 53)):
            if day.isoformat() not in started_set:
                first_unstarted = day
                break
        if first_unstarted is None:
            raise PlannedSessionError(
                "Every occurrence of this series has already been started, so "
                "there is nothing left to remove")
        until = first_unstarted - timedelta(days=1)
        ended = WeeklyRule(interval=rule.interval, by_day=rule.by_day or (start.weekday(),),
                           until=until, count=None)
        return {"action": "end", "series_id": series_id, "started": started,
                "until": until.isoformat(), "rule": ended.to_rrule(start),
                "first_removed": first_unstarted.isoformat()}

    def end_planned_series(self, series_id: int, *,
                           plan: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Apply :meth:`plan_series_removal`'s rule. This is the one place it
        is applied: by the Calendar's *End the series here* (#1003, owner
        2026-11-17) and by an accepted assistant removal (#984 Wave 3).

        ``plan`` is a plan the caller already read (the proposal path reads
        it to describe and capture the change); without one it is read here.
        An ``end`` plan gives the series row its ended rule, so every started
        occurrence keeps its row and its link to its session; a ``delete``
        plan (nothing started) deletes the series as
        :meth:`delete_planned_session` does. Returns the plan with
        ``applied`` set to the action taken.
        """
        if plan is None:
            plan = self.plan_series_removal(series_id)
        if plan["action"] == "end":
            self.update_planned_session(series_id, recurrence_rule=plan["rule"])
        else:
            self.delete_planned_session(series_id)
        return {**plan, "applied": plan["action"]}

    def create_planned_session(
        self,
        planned_date: Any,
        *,
        exam_context_id: Optional[int] = _UNSET,
        question_source_id: Optional[int] = _UNSET,
        template_id: Optional[int] = None,
        goal_id: Optional[int] = None,
        title: Optional[str] = _UNSET,
        planned_start_time: Optional[str] = _UNSET,
        planned_duration_minutes: Optional[int] = _UNSET,
        planned_questions: Optional[int] = _UNSET,
        notes: Optional[str] = None,
        recurrence_rule: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a plan, or a weekly series when ``recurrence_rule`` is given.

        A template supplies any field the caller did not name (#1047). Every refusal
        is a :class:`PlannedSessionError` sentence, never an ``IntegrityError``
        from three frames down (#66 2.2).
        """
        f = self.normalise_planned_fields(
            planned_date, exam_context_id=exam_context_id,
            question_source_id=question_source_id, template_id=template_id,
            goal_id=goal_id, title=title, planned_start_time=planned_start_time,
            planned_duration_minutes=planned_duration_minutes,
            planned_questions=planned_questions, notes=notes,
            recurrence_rule=recurrence_rule)
        day = date.fromisoformat(f["planned_date"])
        exam_context_id, question_source_id = f["exam_context_id"], f["question_source_id"]
        template_id, goal_id, title, notes = f["template_id"], f["goal_id"], f["title"], f["notes"]
        start_time, duration = f["planned_start_time"], f["planned_duration_minutes"]
        questions, rule = f["planned_questions"], f["recurrence_rule"]
        with self.transaction():
            cur = self.execute(
                "INSERT INTO planned_sessions (uid, user_id, exam_context_id, question_source_id, "
                "template_id, goal_id, recurrence_rule, title, planned_date, planned_start_time, "
                "planned_duration_minutes, planned_questions, notes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (uuid.uuid4().hex, self.user_id, exam_context_id, question_source_id,
                 template_id, goal_id, rule, title, day.isoformat(), start_time,
                 duration, questions, notes),
            )
            new_id = cur.lastrowid
        if self.error_logger:
            self.error_logger.info(f"Planned session {new_id} created for {day.isoformat()}",
                                   category=ErrorCategory.DATABASE)
        return self.get_planned_session(new_id)

    def get_planned_session(self, planned_id: int) -> Optional[Dict[str, Any]]:
        row = self.fetchone("SELECT * FROM planned_sessions WHERE id = ? AND user_id = ?",
                            (planned_id, self.user_id))
        return self._plan_dict(row) if row else None

    def _plan_dict(self, row: Dict[str, Any], *, occurrence_date: Optional[date] = None) -> Dict[str, Any]:
        """A plan row as the page sees it. A generated (unmaterialised)
        occurrence of a series is the series row with ``id`` None,
        ``series_id`` set and ``planned_date`` the occurrence's date."""
        out = dict(row)
        out["is_series"] = bool(row.get("recurrence_rule"))
        out["series_id"] = row.get("recurrence_parent_id")
        if occurrence_date is not None:
            out["id"] = None
            out["series_id"] = row["id"]
            out["planned_date"] = occurrence_date.isoformat()
            out["is_series"] = False
            out["recurrence_rule"] = None
            out["review_session_id"] = None
            out["status"] = "planned"
            out["started_at"] = None
        return out

    def _plan_row_or_raise(self, planned_id: int) -> Dict[str, Any]:
        row = self.fetchone("SELECT * FROM planned_sessions WHERE id = ? AND user_id = ?",
                            (planned_id, self.user_id))
        if row is None:
            raise PlannedSessionError(f"Planned session {planned_id} does not exist")
        return row

    def update_planned_session(self, planned_id: int, **fields: Any) -> Dict[str, Any]:
        """Change a plan that has not been started. Once ``status`` is anything
        but ``planned``, only ``notes`` may change: the plan is a record of
        what happened by then."""
        row = self._plan_row_or_raise(planned_id)
        unknown = set(fields) - set(_EDITABLE_WHILE_PLANNED)
        if unknown:
            raise PlannedSessionError(f"Cannot change {', '.join(sorted(unknown))} on a planned session")
        if row["status"] != "planned" and set(fields) - {"notes"}:
            raise PlannedSessionError(
                f"Planned session {planned_id} is {row['status']}; only its notes can change now")
        if "recurrence_rule" in fields and row["recurrence_parent_id"] is not None:
            raise PlannedSessionError("An occurrence cannot carry its own recurrence rule; edit the series")
        merged = {**row, **fields}
        day = _as_date(merged["planned_date"], "planned_date")
        if row["recurrence_parent_id"] is not None and day.isoformat() != row["planned_date"]:
            # The Calendar matches an occurrence's own row to its series by
            # series and DAY, so a moved occurrence is drawn nowhere and the
            # generated one comes back on the old day; the reminders and the
            # export lose it too. The assistant's change refuses the same
            # move (proposal_ops_plans._change_plan_validate) (#1044).
            raise PlannedSessionError(
                "An occurrence of a weekly series stays on its own day. To study on "
                "another day, skip this one and plan a new session there")
        self._calendar_check_exam(merged["exam_context_id"])
        self._calendar_check_source(merged["question_source_id"], merged["exam_context_id"])
        self._calendar_check_goal(merged["goal_id"])
        values = {
            "title": merged["title"],
            "planned_date": day.isoformat(),
            "planned_start_time": _check_time(merged["planned_start_time"]),
            "planned_duration_minutes": _check_minutes(merged["planned_duration_minutes"], "The planned length"),
            "planned_questions": _check_question_count(merged["planned_questions"], "The number of questions"),
            "question_source_id": merged["question_source_id"],
            "goal_id": merged["goal_id"],
            "notes": merged["notes"],
            "exam_context_id": merged["exam_context_id"],
            "recurrence_rule": self._calendar_check_rule(merged["recurrence_rule"], day),
        }
        try:
            with self.transaction():
                self.execute(
                    "UPDATE planned_sessions SET " + ", ".join(f"{k} = ?" for k in values)
                    + " WHERE id = ?",
                    tuple(values.values()) + (planned_id,),
                )
        except DatabaseIntegrityError:
            # idx_planned_sessions_occurrence: one row per series and day. The
            # move above is refused first, so this is the backstop that keeps
            # a raw "UNIQUE constraint failed" off the page (#1044).
            raise PlannedSessionError(
                f"This weekly series already has a plan of its own on {values['planned_date']}"
            ) from None
        return self.get_planned_session(planned_id)

    def set_planned_session_status(self, planned_id: int, status: str) -> Dict[str, Any]:
        """``skipped``, ``cancelled``, or back to ``planned``. ``started`` is
        written only by :meth:`start_planned_session`."""
        if status not in ("planned", "skipped", "cancelled"):
            raise PlannedSessionError(
                f"A plan can be marked planned, skipped or cancelled here, not {status!r}; "
                "start it through start_planned_session")
        row = self._plan_row_or_raise(planned_id)
        if row["status"] == "started":
            raise PlannedSessionError(f"Planned session {planned_id} was started; it cannot be re-marked")
        if row["recurrence_rule"]:
            raise PlannedSessionError("Mark one occurrence of a series, not the series itself")
        with self.transaction():
            self.execute("UPDATE planned_sessions SET status = ? WHERE id = ?", (status, planned_id))
        return self.get_planned_session(planned_id)

    def delete_planned_session(self, planned_id: int) -> bool:
        """Delete a plan, or a whole series with its materialised occurrences
        (``recurrence_parent_id ... ON DELETE CASCADE``). The real session a
        started plan created is untouched: it is the student's study."""
        self._plan_row_or_raise(planned_id)
        with self.transaction():
            cur = self.execute("DELETE FROM planned_sessions WHERE id = ? AND user_id = ?",
                               (planned_id, self.user_id))
        return cur.rowcount > 0

    # ------------------------------------------------------------- recurrence

    def materialise_occurrence(self, series_id: int, occurrence_date: Any) -> Dict[str, Any]:
        """Give one generated occurrence of a series its own row, so it can be
        started, skipped or edited. Returns the existing row if the date was
        already materialised. The date must be one the rule generates."""
        series = self._plan_row_or_raise(series_id)
        if not series["recurrence_rule"]:
            raise PlannedSessionError(f"Planned session {series_id} is not a series")
        day = _as_date(occurrence_date, "occurrence_date")
        existing = self.fetchone(
            "SELECT * FROM planned_sessions WHERE recurrence_parent_id = ? AND planned_date = ?",
            (series_id, day.isoformat()))
        if existing:
            return self._plan_dict(existing)
        rule = parse_rrule(series["recurrence_rule"])
        start = date.fromisoformat(series["planned_date"])
        if day not in expand_weekly(start, rule, day, day):
            raise PlannedSessionError(
                f"{day.isoformat()} is not a day this series falls on")
        with self.transaction():
            cur = self.execute(
                "INSERT INTO planned_sessions (uid, user_id, exam_context_id, question_source_id, "
                "template_id, goal_id, recurrence_parent_id, title, planned_date, "
                "planned_start_time, planned_duration_minutes, planned_questions, notes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (uuid.uuid4().hex, self.user_id, series["exam_context_id"],
                 series["question_source_id"], series["template_id"], series["goal_id"],
                 series_id, series["title"], day.isoformat(), series["planned_start_time"],
                 series["planned_duration_minutes"], series["planned_questions"], series["notes"]),
            )
            new_id = cur.lastrowid
        return self.get_planned_session(new_id)

    def get_planned_occurrence(self, series_id: int, occurrence_date: Any) -> Dict[str, Any]:
        """One occurrence of a series as the page sees it, WITHOUT writing
        anything (#1058). The occurrence's own row if it has one (made by
        Skip, Edit or an earlier start); otherwise the generated occurrence
        (``id`` None, ``series_id`` set), as the calendar range read draws it.
        Session setup reads this to pre-fill from an occurrence, so that
        backing out of the page leaves no row behind."""
        series = self._plan_row_or_raise(series_id)
        if not series["recurrence_rule"]:
            raise PlannedSessionError(f"Planned session {series_id} is not a series")
        day = _as_date(occurrence_date, "occurrence_date")
        existing = self.fetchone(
            "SELECT * FROM planned_sessions WHERE recurrence_parent_id = ? AND planned_date = ?",
            (series_id, day.isoformat()))
        if existing:
            return self._plan_dict(existing)
        rule = parse_rrule(series["recurrence_rule"])
        start = date.fromisoformat(series["planned_date"])
        if day not in expand_weekly(start, rule, day, day):
            raise PlannedSessionError(
                f"{day.isoformat()} is not a day this series falls on")
        return self._plan_dict(series, occurrence_date=day)

    def _expand_series_rows(self, rows: Iterable[Dict[str, Any]], range_start: date,
                            range_end: date) -> List[Dict[str, Any]]:
        """Plain rows pass through; a series row becomes its occurrences in
        range, each replaced by its materialised child where one exists."""
        rows = list(rows)
        children_by_key: Dict[tuple, Dict[str, Any]] = {}
        for r in rows:
            if r["recurrence_parent_id"] is not None:
                children_by_key[(r["recurrence_parent_id"], r["planned_date"])] = r
        out: List[Dict[str, Any]] = []
        for r in rows:
            if r["recurrence_rule"]:
                rule = parse_rrule(r["recurrence_rule"])
                start = date.fromisoformat(r["planned_date"])
                for day in expand_weekly(start, rule, range_start, range_end):
                    child = children_by_key.get((r["id"], day.isoformat()))
                    out.append(self._plan_dict(child) if child else
                               self._plan_dict(r, occurrence_date=day))
            elif r["recurrence_parent_id"] is not None:
                # A materialised occurrence is emitted by its series above,
                # unless the series is gone from the set (filtered); then on
                # its own.
                parent_present = any(p["id"] == r["recurrence_parent_id"] for p in rows if p["recurrence_rule"])
                if not parent_present and range_start.isoformat() <= r["planned_date"] <= range_end.isoformat():
                    out.append(self._plan_dict(r))
            else:
                if range_start.isoformat() <= r["planned_date"] <= range_end.isoformat():
                    out.append(self._plan_dict(r))
        out.sort(key=lambda p: (p["planned_date"], p["planned_start_time"] or "", p["id"] or 0))
        return out

    # ------------------------------------------------------------- starting

    def start_planned_session(
        self,
        planned_id: int,
        *,
        total_questions: Optional[int] = None,
        total_incorrect: Optional[int] = None,
        date_encountered: Any = None,
        session_name: Optional[str] = None,
        exam_context_id: Optional[int] = None,
        occurrence_date: Any = None,
        question_source_id: Any = _FROM_PLAN,
        session_duration_minutes: Any = _FROM_PLAN,
        session_kind: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Turn a plan into a real review session, in one transaction.

        ``session_kind`` is the kind the student chose on Session setup
        (#998): ``'practice'``, ``'practice_exam'``, or ``None`` for
        unspecified. A plan has no kind of its own.

        Calls :meth:`create_review_session` (the one ``INSERT INTO
        review_sessions``), then stamps the plan ``started`` with the new
        session's id. ``date_encountered`` defaults to the planned day (owner
        decision 4). An exam-less plan must be given ``exam_context_id`` here,
        because a review session always has one, and the plan row keeps that
        exam (#1046). For a series, pass ``occurrence_date``; the occurrence
        is materialised first, INSIDE this method's transaction, so a start
        that is refused or fails leaves no occurrence row behind (#1058). An
        occurrence that already had its row keeps it.

        ``question_source_id`` and ``session_duration_minutes`` are what the
        student chose on Session setup (#1045); ``None`` means *no bank* /
        *no time limit*. Left out, they fall back to the plan's own values,
        and a plan bank that no longer fits the exam is dropped quietly. A
        bank the caller passes that does not fit the exam is refused.

        With no totals the session is a new one, counted from its entries
        (``totals_source='logged'``, #831 Wave 2): Session setup no longer
        asks for them. Given both, it is the older, typed kind.
        """
        logged = total_questions is None and total_incorrect is None
        # One transaction from the materialise to the link (#1058): a refusal
        # or failure anywhere below rolls the new occurrence row back too.
        with self.transaction():
            row = self._plan_row_or_raise(planned_id)
            if row["recurrence_rule"]:
                if occurrence_date is None:
                    raise PlannedSessionError("Starting a series needs the occurrence_date to start")
                row = dict(self.materialise_occurrence(planned_id, occurrence_date))
                row = self._plan_row_or_raise(row["id"])
            if row["status"] == "started":
                raise PlannedSessionError(
                    f"Planned session {row['id']} was already started as review session "
                    f"{row['review_session_id']}")
            if row["status"] in ("skipped", "cancelled"):
                raise PlannedSessionError(
                    f"Planned session {row['id']} is {row['status']}; mark it planned again before starting it")
            exam_id = exam_context_id if exam_context_id is not None else row["exam_context_id"]
            if exam_id is None:
                raise PlannedSessionError("This plan has no exam; choose one to start a session")
            self._calendar_check_exam(exam_id)
            if question_source_id is _FROM_PLAN:
                source_id = row["question_source_id"]
                if source_id is not None:
                    src = self.get_question_source(source_id)
                    if src is None or not self._calendar_source_fits_exam(src, exam_id):
                        source_id = None
            else:
                source_id = question_source_id
                self._calendar_check_source(source_id, exam_id)
            if session_duration_minutes is _FROM_PLAN:
                duration = row["planned_duration_minutes"]
            else:
                duration = _check_minutes(session_duration_minutes, "The session length")
            day = _as_date(date_encountered, "date_encountered") if date_encountered is not None \
                else date.fromisoformat(row["planned_date"])
            session = self.create_review_session(
                exam_context_id=exam_id,
                question_source_id=source_id,
                session_name=session_name or row["title"],
                date_encountered=day,
                total_questions=total_questions,
                total_incorrect=total_incorrect,
                totals_source='logged' if logged else 'typed',
                session_duration_minutes=duration,
                session_kind=session_kind,
            )
            self.execute(
                "UPDATE planned_sessions SET status = 'started', review_session_id = ?, "
                "started_at = CURRENT_TIMESTAMP, exam_context_id = ? WHERE id = ?",
                (session.id, exam_id, row["id"]),
            )
        return {"planned": self.get_planned_session(row["id"]), "review_session": session}

    # ------------------------------------------------------------- the range read

    def get_calendar_range(self, start: Any, end: Any, *,
                           exam_context_id: Optional[int] = None) -> Dict[str, Any]:
        """Everything the calendar page draws for ``[start, end]`` inclusive.

        ``planned``: plans and expanded series occurrences, any status.
        ``sessions``: real review sessions by ``date_encountered`` (local
        days), each with ``planned_session_id`` so a plan that became a
        session draws one card. ``entry_counts``: entries per day in the
        heatmap's own query shape, drafts included (#12). ``exam_dates``:
        each active exam's ``exam_date`` inside the range (owner decision 13).
        """
        range_start = _as_date(start, "start")
        range_end = _as_date(end, "end")
        if range_end < range_start:
            raise PlannedSessionError("The range ends before it starts")
        if (range_end - range_start).days > 800:
            raise PlannedSessionError("A calendar range is at most 800 days")
        exam_clause = ""
        params: List[Any] = [self.user_id]
        if exam_context_id is not None:
            exam_clause = " AND exam_context_id = ?"
            params.append(exam_context_id)
        # Series rows are fetched regardless of their start date: their
        # occurrences may fall in range. Plain rows are filtered by date.
        plan_rows = self.fetchall(
            "SELECT * FROM planned_sessions WHERE user_id = ?" + exam_clause
            + " AND (recurrence_rule IS NOT NULL OR planned_date BETWEEN ? AND ?)",
            tuple(params) + (range_start.isoformat(), range_end.isoformat()),
        )
        # Children of in-range series need fetching even when dated outside
        # the plain-row window; one extra query keyed on the series ids.
        series_ids = [r["id"] for r in plan_rows if r["recurrence_rule"]]
        if series_ids:
            marks = ",".join("?" for _ in series_ids)
            children = self.fetchall(
                f"SELECT * FROM planned_sessions WHERE recurrence_parent_id IN ({marks}) "
                "AND planned_date BETWEEN ? AND ?",
                tuple(series_ids) + (range_start.isoformat(), range_end.isoformat()),
            )
            known = {r["id"] for r in plan_rows}
            plan_rows.extend(c for c in children if c["id"] not in known)
        planned = self._expand_series_rows(plan_rows, range_start, range_end)

        sess_params: List[Any] = [self.user_id, range_start.isoformat(), range_end.isoformat()]
        sess_clause = ""
        if exam_context_id is not None:
            sess_clause = " AND rs.exam_context_id = ?"
            sess_params.append(exam_context_id)
        sessions = self.fetchall(
            "SELECT rs.id, rs.exam_context_id, ec.exam_name, rs.question_source_id, "
            "rs.session_name, rs.date_encountered, "
            + self.session_totals_select('rs') + ", "
            # The page draws a new session with nothing logged as such (#831).
            + ("rs.totals_source, " if self._has_totals_source() else "")
            + "rs.entries_completed, rs.session_status, rs.session_duration_minutes, "
            "ps.id AS planned_session_id "
            "FROM review_sessions rs "
            "JOIN exam_contexts ec ON ec.id = rs.exam_context_id "
            "LEFT JOIN planned_sessions ps ON ps.review_session_id = rs.id "
            "WHERE rs.user_id = ? AND DATE(rs.date_encountered) BETWEEN ? AND ?" + sess_clause
            + " ORDER BY rs.date_encountered, rs.id",
            tuple(sess_params),
        )
        count_params: List[Any] = [self.user_id, range_start.isoformat(), range_end.isoformat()]
        count_clause = ""
        if exam_context_id is not None:
            count_clause = " AND rs.exam_context_id = ?"
            count_params.append(exam_context_id)
        entry_counts = self.fetchall(
            "SELECT DATE(rs.date_encountered) AS date, COUNT(DISTINCT qe.id) AS count "
            "FROM question_entries qe JOIN review_sessions rs ON qe.review_session_id = rs.id "
            "WHERE rs.user_id = ? AND DATE(rs.date_encountered) >= ? AND DATE(rs.date_encountered) <= ?"
            + count_clause + " GROUP BY DATE(rs.date_encountered) ORDER BY 1",
            tuple(count_params),
        )
        exam_params: List[Any] = [self.user_id, range_start.isoformat(), range_end.isoformat()]
        exam_date_clause = ""
        if exam_context_id is not None:
            exam_date_clause = " AND id = ?"
            exam_params.append(exam_context_id)
        exam_dates = self.fetchall(
            "SELECT id AS exam_context_id, exam_name, exam_date, color_hex FROM exam_contexts "
            "WHERE user_id = ? AND is_active = 1 AND exam_date IS NOT NULL "
            "AND DATE(exam_date) BETWEEN ? AND ?" + exam_date_clause + " ORDER BY exam_date",
            tuple(exam_params),
        )
        return {
            "range": {"start": range_start.isoformat(), "end": range_end.isoformat()},
            "planned": planned,
            # A session's totals as they are (#831: a logged session's are
            # counted from its entries), under the keys the page reads.
            "sessions": [self._calendar_session_row(s) for s in sessions],
            "entry_counts": [dict(c) for c in entry_counts],
            "exam_dates": [dict(e) for e in exam_dates],
            # #984 decision 10: what an assistant proposes for the calendar
            # is reviewed IN the calendar, so the range read carries every
            # pending calendar proposal with the days it would be drawn on.
            "proposals": self.calendar_proposals_in_range(
                range_start, range_end, exam_context_id=exam_context_id),
        }

    @staticmethod
    def _calendar_session_row(row) -> Dict[str, Any]:
        out = dict(row)
        out["total_questions"] = out.pop("counted_total_questions")
        out["total_incorrect"] = out.pop("counted_total_incorrect")
        return out

    def calendar_proposals_in_range(self, range_start: date, range_end: date, *,
                                    exam_context_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Pending calendar proposals with a ghost on a day in range, each a
        review card plus ``ghosts`` (one per day to draw). See
        :func:`database.proposal_ops_plans.calendar_ghosts`."""
        from ..proposal_ops_plans import calendar_ghosts
        return calendar_ghosts(self, range_start, range_end, exam_context_id)

    # ------------------------------------------------------------- reminders

    def get_session_reminders(self, today: Optional[date] = None) -> Dict[str, Any]:
        """Plans due ``today`` and plans overdue (dated before today, still
        ``planned``), series occurrences included. ``today`` is Python's
        LOCAL date; never SQLite's ``date('now')`` (#286). Pure read."""
        today = today or date.today()
        horizon = today - timedelta(days=366)
        rows = self.fetchall(
            "SELECT * FROM planned_sessions WHERE user_id = ? AND "
            "(recurrence_rule IS NOT NULL OR recurrence_parent_id IS NOT NULL "
            " OR (status = 'planned' AND planned_date <= ?))",
            (self.user_id, today.isoformat()),
        )
        expanded = self._expand_series_rows(rows, horizon, today)
        due = [p for p in expanded if p["status"] == "planned" and p["planned_date"] == today.isoformat()]
        overdue = [p for p in expanded if p["status"] == "planned" and p["planned_date"] < today.isoformat()]
        return {"today": today.isoformat(), "due_today": due, "overdue": overdue}

    # ------------------------------------------------------------- goals (display only)

    def get_goal_plan_summary(self, goal_id: int, today: Optional[date] = None) -> Dict[str, Any]:
        """What a plan's goal link shows: the goal's live count for the current
        week (Monday to Sunday, local, as ``get_user_goals`` computes it) via
        the one dispatch point ``_count_goal_progress_in_period`` (#58, #70),
        beside the questions still planned for that week. **Stores nothing.**"""
        goal = self.fetchone(
            "SELECT id, goal_type, target_value, exam_context_id FROM user_goals "
            "WHERE id = ? AND user_id = ?", (goal_id, self.user_id))
        if goal is None:
            raise PlannedSessionError(f"Goal {goal_id} is not one of this profile's goals")
        today = today or datetime.now().date()
        week_start = today - timedelta(days=today.weekday())
        week_end = week_start + timedelta(days=6)
        current = self._count_goal_progress_in_period(
            goal["goal_type"], week_start, week_end, goal["exam_context_id"])
        plans = self.get_calendar_range(week_start, week_end,
                                        exam_context_id=goal["exam_context_id"])["planned"]
        remaining = [p for p in plans if p["status"] == "planned" and p["planned_date"] >= today.isoformat()]
        return {
            "goal_id": goal["id"],
            "goal_type": goal["goal_type"],
            "target_value": goal["target_value"],
            "period_start": week_start.isoformat(),
            "period_end": week_end.isoformat(),
            "current_value": current,
            "planned_sessions_remaining": len(remaining),
            "planned_questions_remaining": sum(p["planned_questions"] or 0 for p in remaining),
        }

    # ------------------------------------------------------------- templates

    def create_session_template(self, name: str, *, exam_context_id: Optional[int] = None,
                                question_source_id: Optional[int] = None,
                                default_start_time: Optional[str] = None,
                                default_duration_minutes: Optional[int] = None,
                                default_questions: Optional[int] = None,
                                notes: Optional[str] = None) -> Dict[str, Any]:
        if not isinstance(name, str) or not name.strip():
            raise PlannedSessionError("A template needs a name")
        self._calendar_check_exam(exam_context_id)
        self._calendar_check_source(question_source_id, exam_context_id)
        values = (self.user_id, exam_context_id, question_source_id, name.strip(),
                  _check_time(default_start_time),
                  _check_minutes(default_duration_minutes, "The template's length"),
                  _check_question_count(default_questions, "The template's number of questions"), notes)
        clash = self.fetchone(
            "SELECT id FROM session_templates WHERE user_id = ? AND COALESCE(exam_context_id, 0) = "
            "COALESCE(?, 0) AND name = ? AND is_active = 1",
            (self.user_id, exam_context_id, name.strip()))
        if clash:
            raise PlannedSessionError(f"A template named {name.strip()!r} already exists for this exam")
        with self.transaction():
            cur = self.execute(
                "INSERT INTO session_templates (user_id, exam_context_id, question_source_id, name, "
                "default_start_time, default_duration_minutes, default_questions, notes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", values)
            new_id = cur.lastrowid
        return self.get_session_template(new_id)

    def get_session_template(self, template_id: int) -> Optional[Dict[str, Any]]:
        row = self.fetchone("SELECT * FROM session_templates WHERE id = ? AND user_id = ?",
                            (template_id, self.user_id))
        return dict(row) if row else None

    def get_session_templates(self, *, exam_context_id: Optional[int] = None,
                              include_archived: bool = False) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM session_templates WHERE user_id = ?"
        params: List[Any] = [self.user_id]
        if exam_context_id is not None:
            sql += " AND (exam_context_id = ? OR exam_context_id IS NULL)"
            params.append(exam_context_id)
        if not include_archived:
            sql += " AND is_active = 1"
        sql += " ORDER BY name, id"
        return [dict(r) for r in self.fetchall(sql, tuple(params))]

    def update_session_template(self, template_id: int, **fields: Any) -> Dict[str, Any]:
        row = self.fetchone("SELECT * FROM session_templates WHERE id = ? AND user_id = ?",
                            (template_id, self.user_id))
        if row is None:
            raise PlannedSessionError(f"Template {template_id} does not exist")
        unknown = set(fields) - set(_TEMPLATE_FIELDS) - {"exam_context_id"}
        if unknown:
            raise PlannedSessionError(f"Cannot change {', '.join(sorted(unknown))} on a template")
        merged = {**row, **fields}
        name = merged["name"]
        if not isinstance(name, str) or not name.strip():
            raise PlannedSessionError("A template needs a name")
        self._calendar_check_exam(merged["exam_context_id"])
        self._calendar_check_source(merged["question_source_id"], merged["exam_context_id"])
        clash = self.fetchone(
            "SELECT id FROM session_templates WHERE user_id = ? AND COALESCE(exam_context_id, 0) = "
            "COALESCE(?, 0) AND name = ? AND is_active = 1 AND id != ?",
            (self.user_id, merged["exam_context_id"], name.strip(), template_id))
        if clash and row["is_active"]:
            raise PlannedSessionError(f"A template named {name.strip()!r} already exists for this exam")
        values = {
            "exam_context_id": merged["exam_context_id"],
            "question_source_id": merged["question_source_id"],
            "name": name.strip(),
            "default_start_time": _check_time(merged["default_start_time"]),
            "default_duration_minutes": _check_minutes(merged["default_duration_minutes"], "The template's length"),
            "default_questions": _check_question_count(merged["default_questions"], "The template's number of questions"),
            "notes": merged["notes"],
        }
        with self.transaction():
            self.execute(
                "UPDATE session_templates SET " + ", ".join(f"{k} = ?" for k in values) + " WHERE id = ?",
                tuple(values.values()) + (template_id,))
        return self.get_session_template(template_id)

    def archive_session_template(self, template_id: int) -> Dict[str, Any]:
        """Hide a template and free its name. Plans made from it keep their
        ``template_id``; nothing is deleted."""
        row = self.fetchone("SELECT id FROM session_templates WHERE id = ? AND user_id = ?",
                            (template_id, self.user_id))
        if row is None:
            raise PlannedSessionError(f"Template {template_id} does not exist")
        with self.transaction():
            self.execute("UPDATE session_templates SET is_active = 0 WHERE id = ?", (template_id,))
        return self.get_session_template(template_id)
