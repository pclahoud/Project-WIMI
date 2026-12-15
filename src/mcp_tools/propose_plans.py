"""Change tools for the calendar, goals, sessions and settings (#984 Wave 3;
direct changes since #1117 Wave 2).

Every tool here records the change through
:func:`mcp_tools.proposals.propose`, and where WIMI's window is open WIMI
makes it at once, marks it for the student and keeps an undo (#1117
decision 1). Removing a plan or taking an error type off an exam is a
removal, so it asks the student first (decision 6), in a dialog over the
page. With no window (stdio) a change waits in the Assistant changes page
and, for a plan, as a ghost chip in the Calendar. Each reply says which,
names the profile, and carries the card. The tool names keep their
``propose_`` prefix, because renaming a tool breaks the clients that call it.

The operations and their rules live in ``database/proposal_ops_plans.py``;
these tools only shape arguments into a payload and hand it to
:func:`mcp_tools.proposals.propose`, which reads the write switch fresh on
every call and refuses with a sentence naming the setting while it is off.

What is deliberately NOT here: deleting a review session (it would delete
its entries), deleting an error type for good (#888 4b: it would untag
every exam's entries), seeding the default error types, any device-local
setting or the write switch itself (#126), and anything reaching the two
parked decisions, #831 and #146.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from mcp.server.fastmcp import Context

from mcp_tools.proposals import batches_for, propose, proposing_tool, session_of

__all__ = ["register"]


def _drop_none(values: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in values.items() if v is not None}


def register(mcp, ctx) -> None:
    batches = batches_for(ctx)

    def file(op: str, payload: Dict[str, Any], context: Context,
             rationale: Optional[str], batch_id: Optional[int],
             depends_on_proposal_id: Optional[int] = None) -> str:
        return propose(ctx, op, payload, rationale=rationale, batch_id=batch_id,
                       depends_on_proposal_id=depends_on_proposal_id,
                       session=session_of(context), batches=batches)

    # -- the calendar -----------------------------------------------------

    @proposing_tool(mcp)
    def propose_planned_session(planned_date: str, context: Context,
                                exam_context_id: Optional[int] = None,
                                question_source_id: Optional[int] = None,
                                goal_id: Optional[int] = None,
                                title: Optional[str] = None,
                                planned_start_time: Optional[str] = None,
                                planned_duration_minutes: Optional[int] = None,
                                planned_questions: Optional[int] = None,
                                notes: Optional[str] = None,
                                recurrence_rule: Optional[str] = None,
                                rationale: Optional[str] = None,
                                batch_id: Optional[int] = None) -> str:
        """Plan a session on the calendar, or a weekly series, at once.

        planned_date is the student's local day, YYYY-MM-DD (a series'
        first day). recurrence_rule, for a series, is FREQ=WEEKLY with
        optional INTERVAL, BYDAY (MO,TU,...) and UNTIL=YYYYMMDD or COUNT.
        planned_start_time is HH:MM; the length is 1-1440 minutes. A bank
        must be listed on the exam. WIMI marks the plan for the student, who
        can undo it; to fix it, use propose_planned_session_change."""
        return file("plans.create_planned_session", _drop_none({
            "planned_date": planned_date, "exam_context_id": exam_context_id,
            "question_source_id": question_source_id, "goal_id": goal_id,
            "title": title, "planned_start_time": planned_start_time,
            "planned_duration_minutes": planned_duration_minutes,
            "planned_questions": planned_questions, "notes": notes,
            "recurrence_rule": recurrence_rule}), context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_planned_session_change(changes: dict, context: Context,
                                       planned_id: Optional[int] = None,
                                       series_id: Optional[int] = None,
                                       occurrence_date: Optional[str] = None,
                                       rationale: Optional[str] = None,
                                       batch_id: Optional[int] = None) -> str:
        """Change a plan that has not started, at once: name it by
        planned_id, or one occurrence of a weekly series by series_id and
        occurrence_date (YYYY-MM-DD). changes maps fields to new values:
        planned_date, title, planned_start_time, planned_duration_minutes,
        planned_questions, question_source_id, goal_id, notes,
        exam_context_id, and recurrence_rule (a series only). The student
        can undo it."""
        if not isinstance(changes, dict):
            changes = {}
        payload = _drop_none({"planned_id": planned_id, "series_id": series_id,
                              "occurrence_date": occurrence_date})
        payload.update(changes)
        return file("plans.change_planned_session", payload, context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_planned_session_removal(context: Context,
                                        planned_id: Optional[int] = None,
                                        series_id: Optional[int] = None,
                                        occurrence_date: Optional[str] = None,
                                        rationale: Optional[str] = None,
                                        batch_id: Optional[int] = None) -> str:
        """Remove a plan: by planned_id, or one occurrence of a
        weekly series by series_id and occurrence_date. One occurrence is
        removed alone and the series continues. A whole series with a
        started occurrence is ENDED the day before its next unstarted date,
        never deleted, so started sessions keep their plan. A started plan
        is refused. This is a removal, so WIMI asks the student first and
        waits for their answer."""
        return file("plans.remove_planned_session", _drop_none({
            "planned_id": planned_id, "series_id": series_id,
            "occurrence_date": occurrence_date}), context, rationale, batch_id)

    # -- the weekly goal --------------------------------------------------

    @proposing_tool(mcp)
    def propose_weekly_goal(target: int, context: Context,
                            exam_context_id: Optional[int] = None,
                            rationale: Optional[str] = None,
                            batch_id: Optional[int] = None) -> str:
        """Set the weekly goal, at once: a target of 1-1000 finished entries a
        week, for one exam or (no exam_context_id) across all. A draft does
        not count toward it until finished. The student can undo it."""
        return file("goals.set_weekly_goal", _drop_none({
            "target": target, "exam_context_id": exam_context_id}),
            context, rationale, batch_id)

    # -- review sessions --------------------------------------------------

    @proposing_tool(mcp)
    def propose_review_session(exam_context_id: int, context: Context,
                               question_source_id: Optional[int] = None,
                               date_encountered: Optional[str] = None,
                               session_duration_minutes: Optional[int] = None,
                               session_name: Optional[str] = None,
                               session_kind: Optional[str] = None,
                               rationale: Optional[str] = None,
                               batch_id: Optional[int] = None) -> str:
        """Make a review session on an exam, at once. A new session counts its
        questions from the entries logged in it, right and wrong, so it
        takes no totals. date_encountered is the student's local day
        (YYYY-MM-DD, today if omitted). A bank must be listed on the exam.
        session_kind is practice or practice_exam; omit it when the student
        has not said, and the session is unspecified. Entries are added
        separately; the reply's result names the new session."""
        return file("sessions.create_review_session", _drop_none({
            "exam_context_id": exam_context_id, "question_source_id": question_source_id,
            "date_encountered": date_encountered,
            "session_duration_minutes": session_duration_minutes,
            "session_name": session_name, "session_kind": session_kind}),
            context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_review_session_change(session_id: int, changes: dict, context: Context,
                                      rationale: Optional[str] = None,
                                      batch_id: Optional[int] = None) -> str:
        """Change a review session, at once. changes may set session_name,
        date_encountered (YYYY-MM-DD), question_source_id and session_kind
        (practice or practice_exam), and, on an older session whose totals
        were typed (totals_source 'typed'), total_questions and
        total_incorrect. A session whose totals_source is 'logged' counts
        its totals from its entries, so they cannot be changed. There is no
        tool to delete a session."""
        payload = {"session_id": session_id}
        payload.update(changes if isinstance(changes, dict) else {})
        return file("sessions.change_review_session", payload, context, rationale, batch_id)

    # -- exams ------------------------------------------------------------

    @proposing_tool(mcp)
    def propose_exam(exam_name: str, context: Context,
                     exam_description: Optional[str] = None,
                     exam_date: Optional[str] = None,
                     color_hex: Optional[str] = None,
                     length: Optional[dict] = None,
                     dimensions: Optional[List[dict]] = None,
                     hierarchy_levels: Optional[List[str]] = None,
                     notes: Optional[str] = None,
                     rationale: Optional[str] = None,
                     batch_id: Optional[int] = None) -> str:
        """Make a new exam, whole in one step and at once: name, date
        (YYYY-MM-DD), colour (#rrggbb), length ({kind: fixed|range|unknown,
        min, max, typical, note}), dimensions ([{name, description,
        is_required, allow_multiple}]) and level names. Subjects are not
        part of this: to fill a new exam from its outline, pass this reply's
        proposal_id as exam_proposal_id to propose_import (the whole tree,
        see get_import_format) or propose_subject. The student can undo it."""
        return file("exams.create_exam", _drop_none({
            "exam_name": exam_name, "exam_description": exam_description,
            "exam_date": exam_date, "color_hex": color_hex, "length": length,
            "dimensions": dimensions, "hierarchy_levels": hierarchy_levels,
            "notes": notes}), context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_exam_change(exam_context_id: int, changes: dict, context: Context,
                            rationale: Optional[str] = None,
                            batch_id: Optional[int] = None) -> str:
        """Change an exam's details, at once: exam_name, exam_description,
        exam_date (null clears it), color_hex (null clears it), notes, and
        length. Dimensions are not changed through this tool."""
        payload = {"exam_context_id": exam_context_id}
        payload.update(changes if isinstance(changes, dict) else {})
        return file("exams.change_exam", payload, context, rationale, batch_id)

    # -- question banks ---------------------------------------------------

    @proposing_tool(mcp)
    def propose_question_source(source_name: str, context: Context,
                                exam_ids: Optional[List[int]] = None,
                                url: Optional[str] = None,
                                source_type: Optional[str] = None,
                                description: Optional[str] = None,
                                total_questions: Optional[int] = None,
                                rationale: Optional[str] = None,
                                batch_id: Optional[int] = None) -> str:
        """Add a question bank, at once, listed on the exams named. The address
        must be an ordinary web address (http or https)."""
        return file("sources.create_question_source", _drop_none({
            "source_name": source_name, "exam_ids": exam_ids or [], "url": url,
            "source_type": source_type, "description": description,
            "total_questions": total_questions}), context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_question_source_change(source_id: int, changes: dict, context: Context,
                                       rationale: Optional[str] = None,
                                       batch_id: Optional[int] = None) -> str:
        """Change a question bank, at once: source_name, source_type, url
        (http or https), description, total_questions, or exam_ids (the
        whole list of exams it is listed on)."""
        payload = {"source_id": source_id}
        payload.update(changes if isinstance(changes, dict) else {})
        return file("sources.change_question_source", payload, context, rationale, batch_id)

    # -- preferences ------------------------------------------------------

    @proposing_tool(mcp)
    def propose_preferences(changes: dict, context: Context,
                            rationale: Optional[str] = None,
                            batch_id: Optional[int] = None) -> str:
        """Change settings that belong to the profile, at once. Only the
        fields get_settings_schema lists can be changed; a setting that
        belongs to this computer, and the switch that lets assistants make
        changes, cannot. The student can undo it."""
        return file("settings.update_preferences",
                    changes if isinstance(changes, dict) else {},
                    context, rationale, batch_id)

    # -- error types (#888) -----------------------------------------------

    @proposing_tool(mcp)
    def propose_error_type(exam_context_id: int, name: str, context: Context,
                           description: Optional[str] = None,
                           group_id: Optional[int] = None,
                           rationale: Optional[str] = None,
                           batch_id: Optional[int] = None) -> str:
        """Add an error type on one exam, at once. A new type is listed on that
        exam only. If the library already has a type of that name in that
        group, that type is listed on the exam instead; it is never
        copied, and its definition is shared."""
        return file("error_types.create_error_type", _drop_none({
            "exam_context_id": exam_context_id, "name": name,
            "description": description, "group_id": group_id}),
            context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_error_type_group(exam_context_id: int, name: str, context: Context,
                                 description: Optional[str] = None,
                                 parent_id: Optional[int] = None,
                                 rationale: Optional[str] = None,
                                 batch_id: Optional[int] = None) -> str:
        """Add a group of error types on one exam, at once (a library group of
        that name is listed instead of copied)."""
        return file("error_types.create_group", _drop_none({
            "exam_context_id": exam_context_id, "name": name,
            "description": description, "parent_id": parent_id}),
            context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_add_error_type_to_exam(exam_context_id: int, tag_id: int,
                                       context: Context,
                                       rationale: Optional[str] = None,
                                       batch_id: Optional[int] = None) -> str:
        """List a type (or a whole group) from the library on
        another exam, the way "Add from your other exams" does."""
        return file("error_types.add_to_exam", {
            "exam_context_id": exam_context_id, "tag_id": tag_id},
            context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_remove_error_type_from_exam(exam_context_id: int, tag_id: int,
                                            context: Context,
                                            rationale: Optional[str] = None,
                                            batch_id: Optional[int] = None) -> str:
        """Take a type off one exam's list. This is a removal, so WIMI asks
        the student first and waits for their answer. Entries that carry it
        keep it, and other exams still offer it. There is no tool to delete
        a type for good."""
        return file("error_types.remove_from_exam", {
            "exam_context_id": exam_context_id, "tag_id": tag_id},
            context, rationale, batch_id)
