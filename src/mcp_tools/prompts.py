"""Prompts: three ready-made requests a student can pick in a client
(#984 Wave 2). Each names the tools it will use and what the model will
see, so the student knows what of theirs is read before they send it.
Nothing here writes: the server is read-only.
"""
from __future__ import annotations

from typing import Optional


def _exam_clause(exam_context_id: Optional[int]) -> str:
    if exam_context_id is None:
        return "across all of my exams (list_exams names them)"
    return f"for exam {exam_context_id}"


def review_my_week(exam_context_id: Optional[int] = None) -> str:
    return (
        f"Review my last seven days of study in WIMI {_exam_clause(exam_context_id)}.\n\n"
        "Use these read-only tools: get_analytics_overview, get_goals, "
        "list_sessions (sort date-desc), list_entries with date_from set to "
        "seven days ago, get_tag_analytics and get_study_streak.\n\n"
        "What you will see: my session names, dates and question counts; the "
        "entries I logged, with their subjects, error types and my answers; "
        "my weekly goal and progress; and my mistake counts by error type. "
        "Unless a tool says otherwise, treat every number as a count of "
        "mistakes: older sessions record only the questions I got wrong.\n\n"
        "Tell me what I studied, which subjects and error types came up most, "
        "how I did against my goal, and one thing to change next week."
    )


def plan_next_week(exam_context_id: Optional[int] = None) -> str:
    return (
        f"Help me plan next week's study in WIMI {_exam_clause(exam_context_id)}.\n\n"
        "Use these read-only tools: get_goals, get_goal_plan_summary, "
        "list_planned_sessions for the next seven days, list_session_templates, "
        "get_weight_analysis and get_subject_analytics.\n\n"
        "What you will see: my planned sessions and templates, my weekly goal, "
        "my mistake counts by subject, and each subject's share of my "
        "mistakes against its published exam weight.\n\n"
        "Suggest which days to study, how many questions, and which subjects "
        "to favor, as a list I can enter myself. You cannot change my "
        "calendar: this server only reads."
    )


def explain_a_weak_subject(subject_id: int, exam_context_id: Optional[int] = None) -> str:
    exam = "" if exam_context_id is None else f", exam_context_id {exam_context_id}"
    return (
        f"Explain my weak spot in subject {subject_id} using WIMI's data.\n\n"
        f"Use these read-only tools: get_subject_deep_dive (subject_id {subject_id}"
        f"{exam}), list_entries with subject_ids [{subject_id}], get_entry_detail "
        "for a few of those entries, get_notes_by_subjects and "
        "get_subject_relations.\n\n"
        "What you will see: my mistakes on this subject, my reflections and "
        "explanations, the notes I tagged with it, its error types and the "
        "topics I related to it, with my reasons.\n\n"
        "Find the pattern in my mistakes, explain the concept I keep missing "
        "in plain terms, and suggest what to review."
    )


def register(mcp, ctx) -> None:
    mcp.prompt(name="review_my_week",
               description="Review the last seven days: sessions, entries, "
                           "goal and error types (read-only).")(review_my_week)
    mcp.prompt(name="plan_next_week",
               description="Suggest next week's sessions from the goal, the "
                           "calendar and mistakes against weights (read-only; "
                           "nothing is written).")(plan_next_week)
    mcp.prompt(name="explain_a_weak_subject",
               description="Explain the pattern in one subject's mistakes from "
                           "its deep dive, entries and notes "
                           "(read-only).")(explain_a_weak_subject)
