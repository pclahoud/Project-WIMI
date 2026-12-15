"""Review sessions, timer rounds and the calendar (#984 Wave 2).

``list_sessions`` carries session setup's sort and filters (#978), worked
on the server with the page's own rules: a session is *completed* when
its status says so OR every incorrect question has been logged, which is
why the status filter is not a plain read of ``session_status``.

A planned session is its own table and counts for nothing (#778); a
calendar day is the student's local day (#286).
"""
from __future__ import annotations

import math
import re
from typing import Optional

from mcp_tools._common import BadArgument, NotFound, call, opt_date
from mcp_tools._paging import page_of

SESSION_SORTS = ("recent", "date-desc", "date-asc", "name-asc", "mistakes-desc")
SESSION_STATUSES = ("all", "in_progress", "completed", "abandoned")
#: The kind filter (#998): the entry browser's four choices.
SESSION_KIND_FILTERS = ("all", "practice", "practice_exam", "unspecified")
#: The calendar's longest window, as the plan states (#984 Wave 2): a
#: quarter, enough for any view and small enough to stay under the cap.
MAX_CALENDAR_DAYS = 92


def status_key(s) -> str:
    """session_setup.js's ``sessionStatusKey``, server side (#978).

    A ``logged`` session (#831) has no typed number to reach, so it is shown
    complete only when it is: its finished-mistake count says nothing.
    """
    if getattr(s, "totals_source", "typed") == "logged":
        if s.session_status in ("completed", "abandoned"):
            return s.session_status
        return "in_progress"
    incorrect = _number(s.total_incorrect)
    logged = _number(s.entries_completed)
    # The page rounds the percentage with Math.round, which takes 99.5 up.
    complete_by_count = (incorrect <= 0
                         or math.floor(logged / incorrect * 100 + 0.5) >= 100)
    if s.session_status == "completed" or complete_by_count:
        return "completed"
    if s.session_status == "abandoned":
        return "abandoned"
    return "in_progress"


def session_item(s) -> dict:
    return {
        "id": s.id,
        "name": s.session_name,
        "exam_context_id": s.exam_context_id,
        "exam_name": s.exam_name,
        "source_id": s.question_source_id,
        "source_name": s.source_name,
        "status": s.session_status,
        "shown_as": status_key(s),
        "date": s.date_encountered,
        "total_questions": s.total_questions,
        "total_incorrect": s.total_incorrect,
        # #831: "typed" (the student typed the totals; mistakes only) or
        # "logged" (the totals are counted from the session's entries).
        "totals_source": s.totals_source,
        "entries_completed": s.entries_completed,
        "duration_minutes": s.session_duration_minutes,
        # #998: "practice", "practice_exam", or null for unspecified (every
        # session before m047; nothing is guessed).
        "kind": s.session_kind,
        "last_activity_at": s.last_activity_at,
    }


def _number(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def name_key(name: str) -> list:
    """Session setup's name order: ``localeCompare`` with ``numeric: true``
    and ``sensitivity: 'base'``, so "Block 2" comes before "Block 10"."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part.casefold())
            for part in re.split(r"(\d+)", name) if part != ""]


def sessions(db, exam_context_id=None, status="all", source="all",
             query="", sort="recent", kind="all") -> list:
    if sort not in SESSION_SORTS:
        raise BadArgument(f"sort must be one of {', '.join(SESSION_SORTS)}")
    if status not in SESSION_STATUSES:
        raise BadArgument(f"status must be one of {', '.join(SESSION_STATUSES)}")
    if kind not in SESSION_KIND_FILTERS:
        raise BadArgument(f"kind must be one of {', '.join(SESSION_KIND_FILTERS)}")
    rows = db.get_review_sessions(exam_context_id=exam_context_id)
    needle = (query or "").casefold()

    def source_matches(s):
        if source == "all":
            return True
        if source == "none":
            return s.question_source_id is None
        return str(s.question_source_id) == str(source)

    rows = [s for s in rows
            if (status == "all" or status_key(s) == status)
            and source_matches(s)
            and (kind == "all"
                 or (s.session_kind is None if kind == "unspecified"
                     else s.session_kind == kind))
            and (not needle or needle in (s.session_name or "Untitled Session").casefold())]
    # sorted() is stable, so equal keys keep the recent-activity order the
    # database returned, exactly as Array.prototype.sort does on the page.
    if sort == "date-desc":
        rows = sorted(rows, key=lambda s: (str(s.date_encountered or ""), s.id), reverse=True)
    elif sort == "date-asc":
        rows = sorted(rows, key=lambda s: (str(s.date_encountered or ""), s.id))
    elif sort == "name-asc":
        rows = sorted(rows, key=lambda s: (name_key(s.session_name or "Untitled Session"), s.id))
    elif sort == "mistakes-desc":
        rows = sorted(rows, key=lambda s: -_number(s.total_incorrect))
    return [session_item(s) for s in rows]


def timer_item(r) -> dict:
    return {
        "id": r.id,
        "round_number": r.round_number,
        "duration_minutes": r.duration_minutes,
        "started_at": r.started_at,
        "ended_at": r.ended_at,
        "actual_studied_seconds": r.actual_studied_seconds,
        "total_break_seconds": r.total_break_seconds,
    }


def session_detail(db, session_id: int) -> dict:
    s = db.get_review_session(session_id)
    if s is None:
        raise NotFound(f"Session {session_id} not found")
    return {
        **session_item(s),
        "started_at": s.started_at,
        "completed_at": s.completed_at,
        "total_break_seconds": s.total_break_seconds,
        "timer_rounds": [timer_item(r) for r in db.get_timer_rounds(session_id)],
        "planned_session_id": _planned_id(db, s),
    }


def _planned_id(db, s):
    """The plan this session was started from, read from the calendar's own
    day view, which joins the two (#778)."""
    day = opt_date(str(s.date_encountered)[:10], "date_encountered")
    for row in db.get_calendar_range(day, day)["sessions"]:
        if row["id"] == s.id:
            return row.get("planned_session_id")
    return None


def register(mcp, ctx) -> None:
    @mcp.tool()
    def list_sessions(exam_context_id: Optional[int] = None,
                      status: str = "all", source: str = "all",
                      query: str = "", sort: str = "recent",
                      kind: str = "all",
                      limit: Optional[int] = None,
                      offset: Optional[int] = None) -> str:
        """List review sessions with session setup's sort and filters.

        status: all, in_progress, completed or abandoned (completed includes
        a session whose every incorrect question has been logged, as the
        page shows it; shown_as gives that reading per session). source:
        all, none, or a question bank id. query: part of the session name.
        sort: recent (last activity first), date-desc, date-asc, name-asc,
        mistakes-desc. kind: all, practice, practice_exam, or unspecified
        (no kind recorded); each session's kind is null when unspecified."""
        return call(ctx, lambda db: page_of(
            sessions(db, exam_context_id, status, str(source), query, sort, kind),
            limit, offset))

    @mcp.tool()
    def get_session_detail(session_id: int) -> str:
        """One review session with its timer rounds, and the planned
        session it was started from, if any."""
        return call(ctx, lambda db: session_detail(db, session_id))

    @mcp.tool()
    def get_timer_rounds(session_id: int, limit: Optional[int] = None,
                         offset: Optional[int] = None) -> str:
        """Timer rounds for one session."""
        return call(ctx, lambda db: page_of(
            [timer_item(r) for r in db.get_timer_rounds(session_id)],
            limit, offset))

    @mcp.tool()
    def list_planned_sessions(start: str, end: str,
                              exam_context_id: Optional[int] = None,
                              limit: Optional[int] = None,
                              offset: Optional[int] = None) -> str:
        """Planned sessions on the calendar from start to end (YYYY-MM-DD,
        the student's local days, at most 92 days), a weekly series shown
        once per occurrence. A plan counts for nothing until it is started;
        review_session_id names the session it became. The reply also
        carries the range."""
        def read(db):
            first, last = opt_date(start, "start"), opt_date(end, "end")
            if first is None or last is None:
                raise BadArgument("start and end are both required")
            if last < first:
                raise BadArgument("end must not be before start")
            if (last - first).days + 1 > MAX_CALENDAR_DAYS:
                raise BadArgument(
                    f"a calendar read covers at most {MAX_CALENDAR_DAYS} days")
            result = db.get_calendar_range(first, last,
                                           exam_context_id=exam_context_id)
            return {**page_of(result["planned"], limit, offset),
                    "range": result["range"]}
        return call(ctx, read)

    @mcp.tool()
    def list_session_templates(exam_context_id: Optional[int] = None,
                               include_archived: bool = False,
                               limit: Optional[int] = None,
                               offset: Optional[int] = None) -> str:
        """Session templates (Settings -> Calendar): a name and default
        exam, bank, start time, length and question count."""
        return call(ctx, lambda db: page_of(db.get_session_templates(
            exam_context_id=exam_context_id,
            include_archived=include_archived), limit, offset))

    @mcp.tool()
    def get_session_reminders() -> str:
        """Today's planned sessions and the overdue ones (a missed plan
        stays planned; WIMI never marks it skipped), as of the local
        date."""
        return call(ctx, lambda db: db.get_session_reminders())
