"""Wave 3's proposal operations (#984): the calendar, the weekly goal,
review sessions, exams, question banks, preferences and error-type lists.

Every operation here follows :mod:`database.proposal_ops`'s contract, and
every ``apply`` and ``inverse`` calls an EXISTING public mixin method
(#15, #67: never a second write path). Validation is the domain's own
public check -- ``normalise_planned_fields``, ``validate_weekly_goal``,
``validate_review_session``, ``validate_exam_whole``,
``normalise_exam_length``, ``validate_preference_changes``,
``url_rules.checked_bank_url`` -- so a value the page refuses is refused
here, and the reverse.

Decisions this module carries, each one a test:

* **Calendar proposals are accepted in the Calendar** (#984 decision 10).
  The three ``plans.*`` operations carry ``review_surface='calendar'``; the
  review list links to the Calendar and cannot accept them, and
  :func:`calendar_ghosts` is what the Calendar draws: a ghost chip on every
  day in view the proposal touches, a weekly series on each occurrence,
  with its rule written out.
* **Removing a weekly series never cascades away a started occurrence's
  plan row** (owner's answer 4 on the plan, option (b)). A series with a
  started occurrence is ENDED the day before its next unstarted date
  (``CalendarMixin.plan_series_removal``); one with none is deleted.
  An occurrence is cancelled, as the Calendar's own Remove does; a started
  plan is refused.
* **Preferences**: only ``PREFERENCE_PROPOSABLE_FIELDS``, checked when the
  proposal is filed AND inside ``apply``, because ``update_preferences``
  writes each keyword's name into its SQL (T3.5).
* **A bank's address** is http or https after ``normalize_url``;
  ``javascript:`` and ``file:`` are refused (T3.6).
* **Error types (#888)**: a name the library already has LISTS that row
  on the exam and never copies it; a new type goes on the proposal's own
  exam only (4a); there is no delete-for-good operation (4b); Remove from
  this exam keeps every ``entry_tags`` row; nothing here seeds the default
  types.
* There is no review-session delete operation: it would delete the
  session's entries. Undoing a session the assistant ADDED deletes it,
  and only while it still has no entries (the applied-state check).
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Optional

from . import proposal_ops
from .base_db import BaseDatabaseError
from .domains._calendar_recurrence import RecurrenceRuleError, expand_weekly, parse_rrule
from .exceptions import DatabaseError, ValidationError
from .proposal_ops import Op, digest
from .proposal_ops_content import PROPOSED_SESSION_TOTALS_SOURCE

__all__ = ["CALENDAR_OPS", "PLAN_OPERATIONS", "calendar_ghosts", "describe_rule",
           "register_all"]

_WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
                  "Saturday", "Sunday")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _checked(fn, *args, **kwargs):
    """Run a domain check, turning its refusal into the ``ValidationError``
    the proposal store reports as a sentence."""
    try:
        return fn(*args, **kwargs)
    except ValidationError:
        raise
    except (DatabaseError, BaseDatabaseError, RecurrenceRuleError, ValueError, TypeError) as exc:
        raise ValidationError(str(exc)) from None


def _field(key, label, value, kind="text", editable=False):
    return {"key": key, "label": label, "value": value, "kind": kind,
            "editable": editable}


def _id(payload, key, what, *, required=True):
    value = payload.get(key)
    if value in (None, ""):
        if required:
            raise ValidationError(f"{key} must be {what}'s id")
        return None
    if isinstance(value, bool):
        raise ValidationError(f"{key} must be {what}'s id")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{key} must be {what}'s id") from None


def _whole(value, what, *, required=False):
    if value in (None, ""):
        if required:
            raise ValidationError(f"{what} is required")
        return None
    if isinstance(value, bool):
        raise ValidationError(f"{what} must be a whole number")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, int):
        raise ValidationError(f"{what} must be a whole number")
    return value


def _text(value, what, *, limit=200, required=False):
    if value is None:
        if required:
            raise ValidationError(f"{what} is required")
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{what} must be text")
    value = value.strip()
    if not value:
        if required:
            raise ValidationError(f"{what} is required")
        return None
    if len(value) > limit:
        raise ValidationError(f"{what} is at most {limit} characters")
    return value


def _only(payload, allowed: Iterable[str]):
    if not isinstance(payload, dict):
        raise ValidationError("The proposal's details must be an object")
    unknown = sorted(set(payload) - set(allowed))
    if unknown:
        raise ValidationError(f"Unknown field(s): {', '.join(unknown)}")


def _long_date(iso: Optional[str]) -> Optional[str]:
    if not iso:
        return None
    d = date.fromisoformat(iso)
    return f"{_WEEKDAY_NAMES[d.weekday()]} {d.day} {d.strftime('%B %Y')}"


def _exam_name(db, exam_id):
    if exam_id is None:
        return None
    exam = db.get_exam_context_config(exam_id)
    return exam.exam_name if exam else f"exam {exam_id}"


def _bank_name(db, source_id):
    if source_id is None:
        return None
    source = db.get_question_source(source_id)
    return source.source_name if source else f"question bank {source_id}"


def _row(db, sql, params):
    row = db.fetchone(sql, params)
    return dict(row) if row else None


def describe_rule(rule: Optional[str], start_iso: str) -> Optional[str]:
    """A weekly rule written out for a person: "Every week on Tuesday and
    Thursday, from Tuesday 17 November 2026 until Tuesday 15 December
    2026"."""
    if not rule:
        return None
    parsed = parse_rrule(rule)
    start = date.fromisoformat(start_iso)
    days = [_WEEKDAY_NAMES[d] for d in (parsed.by_day or (start.weekday(),))]
    on = days[0] if len(days) == 1 else ", ".join(days[:-1]) + " and " + days[-1]
    every = "Every week" if parsed.interval == 1 else f"Every {parsed.interval} weeks"
    text = f"{every} on {on}, from {_long_date(start_iso)}"
    if parsed.until is not None:
        text += f" until {_long_date(parsed.until.isoformat())}"
    elif parsed.count is not None:
        text += f", {parsed.count} time{'s' if parsed.count != 1 else ''}"
    else:
        text += ", with no end date"
    return text


def _calendar_link(day: Optional[str]) -> Dict[str, str]:
    href = "calendar.html" + (f"?date={day}" if day else "")
    return {"label": "Review in Calendar", "href": href}


# ---------------------------------------------------------------------------
# The calendar (decision 10: reviewed in the Calendar)
# ---------------------------------------------------------------------------

_PLAN_FIELDS = ("planned_date", "exam_context_id", "question_source_id", "goal_id",
                "title", "planned_start_time", "planned_duration_minutes",
                "planned_questions", "notes", "recurrence_rule")
_PLAN_LABELS = {
    "planned_date": "Day", "exam_context_id": "Exam",
    "question_source_id": "Question bank", "goal_id": "Goal", "title": "Title",
    "planned_start_time": "Start time", "planned_duration_minutes": "Length (minutes)",
    "planned_questions": "Questions", "notes": "Notes", "recurrence_rule": "Repeats",
}
_PLAN_EDITABLE = {"planned_date", "title", "planned_start_time",
                  "planned_duration_minutes", "planned_questions", "notes"}
_PLAN_NUMBERS = {"planned_duration_minutes", "planned_questions"}


def _plan_inputs(payload) -> Dict[str, Any]:
    """The plan fields of ``payload`` with their shapes checked; the domain
    normaliser checks their meaning."""
    out = {}
    for key in _PLAN_FIELDS:
        if key not in payload:
            continue
        value = payload[key]
        if key in ("exam_context_id", "question_source_id", "goal_id"):
            value = _id(payload, key, "an exam" if key == "exam_context_id" else
                        "a question bank" if key == "question_source_id" else "a goal",
                        required=False)
        elif key in _PLAN_NUMBERS:
            value = _whole(value, _PLAN_LABELS[key])
        elif key == "notes":
            value = _text(value, "Notes", limit=2000)
        elif key in ("title", "planned_start_time", "recurrence_rule", "planned_date"):
            value = _text(value, _PLAN_LABELS[key], limit=200)
        out[key] = value
    return out


def _plan_value_text(db, key, value):
    if key == "exam_context_id":
        return _exam_name(db, value)
    if key == "question_source_id":
        return _bank_name(db, value)
    if key == "planned_date":
        return value
    return value


def _plan_row(db, planned_id):
    return _row(db, "SELECT * FROM planned_sessions WHERE id = ? AND user_id = ?",
                (planned_id, db.user_id))


def _plan_state(row):
    if row is None:
        return None
    return {k: row.get(k) for k in (
        "id", "status", "planned_date", "exam_context_id", "question_source_id",
        "goal_id", "title", "planned_start_time", "planned_duration_minutes",
        "planned_questions", "notes", "recurrence_rule", "recurrence_parent_id",
        "review_session_id")}


def _children(db, series_id):
    return [dict(r) for r in db.fetchall(
        "SELECT * FROM planned_sessions WHERE recurrence_parent_id = ?"
        " ORDER BY planned_date", (series_id,))]


def _context_state(db, payload):
    """What a plan's create reads: its exam, its bank's listing, its goal."""
    exam_id = payload.get("exam_context_id")
    exam = _row(db, "SELECT id, is_active FROM exam_contexts WHERE id = ?",
                (exam_id,)) if exam_id is not None else None
    source_id = payload.get("question_source_id")
    listed = (db.source_is_on_exam(source_id, exam_id)
              if source_id is not None and exam_id is not None else None)
    goal_id = payload.get("goal_id")
    goal = _row(db, "SELECT id, is_active FROM user_goals WHERE id = ?",
                (goal_id,)) if goal_id is not None else None
    return exam, listed, goal


# -- plans.create ------------------------------------------------------------

def _create_plan_validate(db, payload):
    _only(payload, _PLAN_FIELDS)
    inputs = _plan_inputs(payload)
    if not inputs.get("planned_date"):
        raise ValidationError("planned_date is required (YYYY-MM-DD, the student's local day)")
    f = _checked(db.normalise_planned_fields, inputs.pop("planned_date"), **inputs)
    f.pop("template_id", None)
    return f


def _create_plan_describe(db, payload):
    rule = describe_rule(payload.get("recurrence_rule"), payload["planned_date"])
    exam = _exam_name(db, payload.get("exam_context_id")) or "no exam"
    if rule:
        sentence = f"Plan a weekly series of sessions for {exam}: {rule}."
    else:
        sentence = f"Plan a session for {exam} on {_long_date(payload['planned_date'])}."
    fields = []
    for key in _PLAN_FIELDS:
        if key == "recurrence_rule":
            if rule:
                fields.append(_field("rule_text", "Repeats", rule))
            continue
        value = payload.get(key)
        if key in ("goal_id",) and value is None:
            continue
        fields.append(_field(key, _PLAN_LABELS[key], _plan_value_text(db, key, value),
                             "number" if key in _PLAN_NUMBERS else "text",
                             key in _PLAN_EDITABLE))
    return {"sentence": sentence, "fields": fields,
            "review_in": _calendar_link(payload["planned_date"])}


def _create_plan_fingerprint(db, payload):
    return digest("plans.create", *_context_state(db, payload))


def _create_plan_apply(db, payload, _dependency):
    plan = db.create_planned_session(payload["planned_date"], **{
        k: payload.get(k) for k in _PLAN_FIELDS if k != "planned_date"})
    return {"planned_id": plan["id"]}


def _plan_with_children_state(db, payload, result):
    pid = result["planned_id"]
    return digest("plan", _plan_state(_plan_row(db, pid)),
                  [_plan_state(c) for c in _children(db, pid)])


def _create_plan_inverse(db, _before, result):
    db.delete_planned_session(result["planned_id"])


# -- target resolution for change and removal --------------------------------

def _target(db, payload):
    """``(row or None, series row or None, occurrence day or None)`` for a
    payload naming ``planned_id`` or ``series_id`` + ``occurrence_date``."""
    planned_id = _id(payload, "planned_id", "a planned session", required=False)
    series_id = _id(payload, "series_id", "a weekly series", required=False)
    if (planned_id is None) == (series_id is None):
        raise ValidationError(
            "Name the plan with planned_id, or one occurrence of a weekly series "
            "with series_id and occurrence_date")
    if planned_id is not None:
        row = _plan_row(db, planned_id)
        if row is None:
            raise ValidationError(f"Planned session {planned_id} does not exist")
        series = _plan_row(db, row["recurrence_parent_id"]) if row["recurrence_parent_id"] else None
        day = row["planned_date"] if series else None
        return row, series, day
    series = _plan_row(db, series_id)
    if series is None or not series["recurrence_rule"]:
        raise ValidationError(f"Planned session {series_id} is not a weekly series")
    day = _text(payload.get("occurrence_date"), "occurrence_date")
    if not day:
        raise ValidationError("occurrence_date is required with series_id")
    try:
        d = date.fromisoformat(day)
    except ValueError:
        raise ValidationError(f"occurrence_date is written YYYY-MM-DD, not {day!r}") from None
    child = _row(db, "SELECT * FROM planned_sessions WHERE recurrence_parent_id = ?"
                 " AND planned_date = ?", (series_id, d.isoformat()))
    if child is None:
        rule = parse_rrule(series["recurrence_rule"])
        if d not in expand_weekly(date.fromisoformat(series["planned_date"]), rule, d, d):
            raise ValidationError(f"{d.isoformat()} is not a day this series falls on")
    return child, series, d.isoformat()


def _target_payload(payload):
    out = {}
    for key in ("planned_id", "series_id"):
        if payload.get(key) not in (None, ""):
            out[key] = int(payload[key])
    if payload.get("occurrence_date"):
        out["occurrence_date"] = str(payload["occurrence_date"]).strip()
    return out


def _target_state(db, payload):
    row, series, day = _target(db, payload)
    return digest(_plan_state(row), _plan_state(series), day)


def _target_values(db, payload):
    """The plan's current values: its own row, or for an occurrence not yet
    materialised, the series' values on that day."""
    row, series, day = _target(db, payload)
    base = row or dict(series, planned_date=day, recurrence_rule=None)
    return row, series, day, base


def _materialised_id(db, payload):
    row, series, day = _target(db, payload)
    if row is not None:
        return row["id"], False
    return db.materialise_occurrence(series["id"], day)["id"], True


# -- plans.change ------------------------------------------------------------

_CHANGE_TARGET = ("planned_id", "series_id", "occurrence_date")


def _change_plan_validate(db, payload):
    _only(payload, _CHANGE_TARGET + _PLAN_FIELDS)
    row, series, day, base = _target_values(db, payload)
    if row is not None and row["status"] != "planned":
        raise ValidationError(
            f"That plan is {row['status']}; only a plan still to come can be changed")
    changes = _plan_inputs(payload)
    if not changes:
        raise ValidationError("Name at least one field to change")
    if "recurrence_rule" in changes and not (row and row.get("recurrence_rule")):
        raise ValidationError(
            "Only a weekly series has a rule to change; an occurrence or a single "
            "plan does not")
    merged = {k: base.get(k) for k in _PLAN_FIELDS}
    merged.update(changes)
    if not (row and row.get("recurrence_rule")):
        merged["recurrence_rule"] = None
    f = _checked(db.normalise_planned_fields, merged.pop("planned_date"), **merged)
    if series is not None and "planned_date" in changes and f["planned_date"] != day:
        # The Calendar finds an occurrence's own row by its series and its
        # day, so a moved occurrence is drawn nowhere and the generated one
        # comes back on the old day (#984 review of PR #1002).
        raise ValidationError(
            "An occurrence of a weekly series stays on its own day. To study on "
            "another day, remove this occurrence and plan a new session there")
    if (row and row.get("recurrence_rule")
            and ("recurrence_rule" in changes
                 or ("planned_date" in changes and f["planned_date"] != row["planned_date"]))
            and _children(db, row["id"])):
        # Each child row is matched to its series by day; a new rule or a new
        # start moves the days, so a started occurrence would vanish from the
        # history owner answer 4(b) keeps (#984 review of PR #1002).
        raise ValidationError(
            "This weekly series already has occurrences of its own (started, "
            "removed or changed), and changing its days or its start would take "
            "them off your calendar. End the series and plan a new one instead")
    out = _target_payload(payload)
    for key in changes:
        out[key] = f[key]
    return out


def _change_plan_describe(db, payload):
    row, series, day, base = _target_values(db, payload)
    when = base["planned_date"]
    what = "this occurrence of a weekly series" if series else (
        "the weekly series" if row and row.get("recurrence_rule") else "the plan")
    changed = [k for k in _PLAN_FIELDS if k in payload]
    sentence = f"Change {what} on {_long_date(when)}: " + ", ".join(
        _PLAN_LABELS[k].lower() for k in changed) + "."
    fields = []
    for key in changed:
        number = key in _PLAN_NUMBERS
        now = base.get(key)
        if key == "recurrence_rule":
            fields.append(_field("now_rule", "Repeats now", describe_rule(now, base["planned_date"])))
            fields.append(_field("rule_text", "Will repeat",
                                 describe_rule(payload[key], base["planned_date"])))
            continue
        fields.append(_field("now_" + key, _PLAN_LABELS[key] + " now",
                             _plan_value_text(db, key, now), "number" if number else "text"))
        editable = key in _PLAN_EDITABLE and not (series is not None and key == "planned_date")
        fields.append(_field(key, _PLAN_LABELS[key], _plan_value_text(db, key, payload[key]),
                             "number" if number else "text", editable))
    return {"sentence": sentence, "fields": fields, "review_in": _calendar_link(when)}


def _change_plan_capture(db, payload):
    row, series, day, base = _target_values(db, payload)
    return {"values": {k: base.get(k) for k in _PLAN_FIELDS if k in payload}}


def _change_plan_apply(db, payload, _dependency):
    planned_id, materialised = _materialised_id(db, payload)
    changes = {k: payload[k] for k in _PLAN_FIELDS if k in payload}
    db.update_planned_session(planned_id, **changes)
    return {"planned_id": planned_id, "materialised": materialised}


def _row_state(db, payload, result):
    return digest("plan", _plan_state(_plan_row(db, result["planned_id"])))


def _change_plan_inverse(db, before, result):
    if result.get("materialised"):
        # Accepting gave a generated occurrence its own row; undo removes the
        # row, so the day follows its series again (#984 review of PR #1002).
        db.delete_planned_session(result["planned_id"])
    else:
        db.update_planned_session(result["planned_id"], **before["values"])


# -- plans.remove ------------------------------------------------------------

def _removal(db, payload):
    """What the removal does: ``("occurrence" | "plan" | "series", row,
    series, day, series_plan)``."""
    row, series, day = _target(db, payload)
    if row is not None and row["status"] == "started":
        raise ValidationError(
            "That plan was started, so it is part of your history and cannot be "
            "removed; its session stays as it is")
    if series is not None:
        if row is not None and row["status"] == "cancelled":
            raise ValidationError("That occurrence is already removed")
        return "occurrence", row, series, day, None
    if row.get("recurrence_rule"):
        plan = _checked(db.plan_series_removal, row["id"])
        if plan["action"] == "delete" and _off_rule_children(db, row):
            # Undo re-materialises each occurrence on its day, which a day the
            # rule does not generate refuses (#984 review of PR #1002).
            raise ValidationError(
                "One occurrence of this series was moved off the series' days, so "
                "removing the series could not be undone. Remove it in the Calendar")
        return "series", row, None, None, plan
    return "plan", row, None, None, None


def _off_rule_children(db, series):
    rule = parse_rrule(series["recurrence_rule"])
    start = date.fromisoformat(series["planned_date"])
    off = []
    for child in _children(db, series["id"]):
        d = date.fromisoformat(child["planned_date"])
        if d not in expand_weekly(start, rule, d, d):
            off.append(child["planned_date"])
    return off


def _remove_plan_validate(db, payload):
    _only(payload, _CHANGE_TARGET)
    _removal(db, payload)
    return _target_payload(payload)


def _remove_plan_describe(db, payload):
    mode, row, series, day, plan = _removal(db, payload)
    when = day or row["planned_date"]
    exam = _exam_name(db, (row or series).get("exam_context_id")) or "no exam"
    if mode == "occurrence":
        sentence = (f"Remove the {exam} session on {_long_date(when)}. This removes only "
                    f"this occurrence from your calendar. The weekly series continues.")
    elif mode == "plan":
        sentence = (f"Remove the {exam} session planned for {_long_date(when)}. The plan is "
                    f"removed from your calendar.")
    elif plan["action"] == "delete":
        sentence = (f"Remove the weekly {exam} series. This removes the whole weekly series "
                    f"and every occurrence of it.")
    else:
        sentence = (f"End the weekly {exam} series. It has started occurrences, so it is "
                    f"ended rather than deleted: it stops after "
                    f"{_long_date(plan['until'])}, every started occurrence stays with its "
                    f"session, and nothing from {_long_date(plan['first_removed'])} on is "
                    f"planned.")
    fields = [_field("day", "Day" if mode != "series" else "Series starts", when)]
    rule = (row or {}).get("recurrence_rule") or (series or {}).get("recurrence_rule")
    if mode == "series" and rule:
        fields.append(_field("rule_text", "Repeats now", describe_rule(rule, row["planned_date"])))
        if plan["action"] == "end":
            fields.append(_field("ends", "Will end after", plan["until"]))
    return {"sentence": sentence, "fields": fields,
            "review_in": _calendar_link(when if mode != "series" else
                                        (plan.get("first_removed") or when))}


def _remove_plan_fingerprint(db, payload):
    row, series, day = _target(db, payload)
    owner = series or row
    return digest("plans.remove", _plan_state(row), _plan_state(series), day,
                  [_plan_state(c) for c in _children(db, owner["id"])]
                  if owner and owner.get("recurrence_rule") else None)


def _remove_plan_capture(db, payload):
    mode, row, series, day, plan = _removal(db, payload)
    if mode == "occurrence":
        return {"mode": mode, "prior_status": row["status"] if row else "planned"}
    if mode == "plan":
        return {"mode": mode, "row": _plan_state(row)}
    if plan["action"] == "end":
        return {"mode": "series_end", "rule": row["recurrence_rule"]}
    return {"mode": "series_delete", "row": _plan_state(row),
            "children": [_plan_state(c) for c in _children(db, row["id"])]}


def _remove_plan_apply(db, payload, _dependency):
    mode, row, series, day, plan = _removal(db, payload)
    if mode == "occurrence":
        planned_id, materialised = _materialised_id(db, payload)
        db.set_planned_session_status(planned_id, "cancelled")
        return {"mode": mode, "planned_id": planned_id, "materialised": materialised}
    if mode == "plan":
        db.delete_planned_session(row["id"])
        return {"mode": mode, "planned_id": row["id"]}
    # The same apply as the Calendar's End the series here (#1003).
    db.end_planned_series(row["id"], plan=plan)
    if plan["action"] == "end":
        return {"mode": "series_end", "planned_id": row["id"], "rule": plan["rule"]}
    return {"mode": "series_delete", "planned_id": row["id"]}


def _remove_plan_state(db, payload, result):
    return digest("plan", _plan_state(_plan_row(db, result["planned_id"])))


def _recreate(db, state):
    fields = {k: state.get(k) for k in _PLAN_FIELDS if k != "planned_date"}
    plan = db.create_planned_session(state["planned_date"], **fields)
    if state.get("status") in ("skipped", "cancelled"):
        db.set_planned_session_status(plan["id"], state["status"])
    return plan["id"]


def _remove_plan_inverse(db, before, result):
    mode = result["mode"]
    if mode == "occurrence" and result.get("materialised"):
        db.delete_planned_session(result["planned_id"])
    elif mode == "occurrence":
        db.set_planned_session_status(result["planned_id"], before["prior_status"])
    elif mode == "series_end":
        db.update_planned_session(result["planned_id"], recurrence_rule=before["rule"])
    elif mode == "plan":
        _recreate(db, before["row"])
    else:  # series_delete: the series again, then each occurrence it had
        new_id = _recreate(db, before["row"])
        for child in before["children"]:
            made = db.materialise_occurrence(new_id, child["planned_date"])
            own = {k: child.get(k) for k in ("title", "planned_start_time",
                                             "planned_duration_minutes",
                                             "planned_questions", "notes")
                   if child.get(k) != made.get(k)}
            if own:
                db.update_planned_session(made["id"], **own)
            if child.get("status") in ("skipped", "cancelled"):
                db.set_planned_session_status(made["id"], child["status"])


# ---------------------------------------------------------------------------
# The weekly goal
# ---------------------------------------------------------------------------

def _goal_validate(db, payload):
    _only(payload, ("target", "exam_context_id"))
    target = _whole(payload.get("target"), "The target", required=True)
    exam_id = _id(payload, "exam_context_id", "an exam", required=False)
    target, exam_id = _checked(db.validate_weekly_goal, target, exam_id)
    return {"target": target, "exam_context_id": exam_id}


def _goal_describe(db, payload):
    exam_id = payload.get("exam_context_id")
    current = db.get_weekly_goal(exam_id)
    progress = None
    for goal in db.get_user_goals(exam_id) or []:
        if current and goal.get("goal_id") == current["id"]:
            progress = goal
    scope = f"for {_exam_name(db, exam_id)}" if exam_id else "across all exams"
    verb = "Change" if current else "Set"
    fields = [
        _field("current", "Target now", current["target_value"] if current else None, "number"),
        _field("target", "New target (entries a week)", payload["target"], "number", True),
    ]
    if progress is not None:
        line = f"{progress['current_value']} of {progress['target_value']} entries logged this week"
        if progress.get("drafts_remaining"):
            line += f", {progress['drafts_remaining']} drafts remaining"
        fields.append(_field("progress", "This week so far", line))
    return {"sentence": f"{verb} the weekly goal {scope} to {payload['target']} entries.",
            "fields": fields}


def _goal_fingerprint(db, payload):
    return digest("goal", db.get_weekly_goal(payload.get("exam_context_id")))


def _goal_capture(db, payload):
    return db.get_weekly_goal(payload.get("exam_context_id"))


def _goal_apply(db, payload, _dependency):
    existing = db.get_weekly_goal(payload.get("exam_context_id"))
    result = db.set_weekly_goal(payload["target"], payload.get("exam_context_id"))
    return {"goal_id": result["goal_id"], "created": existing is None,
            "exam_context_id": payload.get("exam_context_id")}


def _goal_state(db, payload, result):
    return digest("goal", _row(db, "SELECT id, target_value, is_active FROM user_goals"
                                   " WHERE id = ?", (result["goal_id"],)))


def _goal_inverse(db, before, result):
    if result["created"]:
        db.clear_weekly_goal(result["goal_id"])
    else:
        db.set_weekly_goal(before["target_value"], result.get("exam_context_id"))


# ---------------------------------------------------------------------------
# Review sessions
# ---------------------------------------------------------------------------

_SESSION_FIELDS = ("exam_context_id", "total_questions", "total_incorrect",
                   "question_source_id", "date_encountered", "session_duration_minutes",
                   "session_name", "session_kind")
_SESSION_LABELS = {
    "exam_context_id": "Exam", "total_questions": "Questions",
    "total_incorrect": "Missed", "question_source_id": "Question bank",
    "date_encountered": "Day", "session_duration_minutes": "Length (minutes)",
    "session_name": "Name", "session_kind": "Kind",
}
#: How the card shows a kind (#998): the words session setup's badge uses.
_SESSION_KIND_TEXT = {"practice": "Practice", "practice_exam": "Practice exam",
                      None: "Unspecified"}
_SESSION_NUMBERS = {"total_questions", "total_incorrect", "session_duration_minutes"}
#: What an assistant may give a NEW session (#831 Wave 2, owner): no totals.
#: A session it adds is counted from its entries ('logged'), as one started
#: on Session setup is, so the two numbers are not asked for.
_SESSION_CREATE_FIELDS = tuple(k for k in _SESSION_FIELDS
                               if k not in ("total_questions", "total_incorrect"))


def _session_inputs(payload):
    out = {}
    for key in _SESSION_FIELDS:
        if key not in payload:
            continue
        if key in ("exam_context_id", "question_source_id"):
            out[key] = _id(payload, key, "an exam" if key == "exam_context_id"
                           else "a question bank", required=False)
        elif key in _SESSION_NUMBERS:
            out[key] = _whole(payload[key], _SESSION_LABELS[key])
        elif key == "session_kind":
            # #998: 'practice' or 'practice_exam'; null is unspecified.
            if payload[key] is not None and payload[key] not in ("practice", "practice_exam"):
                raise ValidationError(
                    "A session's kind is practice or practice_exam, "
                    f"not {payload[key]!r}")
            out[key] = payload[key]
        else:
            out[key] = _text(payload[key], _SESSION_LABELS[key], limit=255)
    return out


def _session_value_text(db, key, value):
    if key == "exam_context_id":
        return _exam_name(db, value)
    if key == "question_source_id":
        return _bank_name(db, value)
    if key == "session_kind":
        return _SESSION_KIND_TEXT.get(value, value)
    return value


def _session_create_validate(db, payload):
    if isinstance(payload, dict) and ("total_questions" in payload
                                      or "total_incorrect" in payload):
        # #831 Wave 2: refused with a sentence rather than "Unknown field",
        # because an assistant written before this change would send them.
        raise ValidationError(
            "A new session counts its questions from the entries logged in it, "
            "so it takes no total_questions or total_incorrect; leave them out")
    _only(payload, _SESSION_CREATE_FIELDS)
    i = _session_inputs(payload)
    out = _checked(db.validate_review_session,
                   i.get("exam_context_id"), None, None,
                   question_source_id=i.get("question_source_id"),
                   date_encountered=i.get("date_encountered"),
                   session_duration_minutes=i.get("session_duration_minutes"),
                   session_name=i.get("session_name"),
                   session_kind=i.get("session_kind"),
                   totals_source=PROPOSED_SESSION_TOTALS_SOURCE)
    # The placeholder totals and the kind of totals are the domain's to
    # write, not the proposal's: they are never shown and never read.
    for key in ("total_questions", "total_incorrect", "totals_source"):
        out.pop(key, None)
    return out


def _session_create_describe(db, payload):
    fields = [_field(k, _SESSION_LABELS[k], _session_value_text(db, k, payload.get(k)),
                     "number" if k in _SESSION_NUMBERS else "text",
                     k in ("date_encountered", "session_name", "session_duration_minutes"))
              for k in _SESSION_CREATE_FIELDS]
    return {"sentence": (f"Add a review session for {_exam_name(db, payload['exam_context_id'])}"
                         f" on {_long_date(payload['date_encountered'])}. It counts its"
                         f" questions from the entries you log in it."),
            "fields": fields}


def _session_create_fingerprint(db, payload):
    return digest("sessions.create", _row(db, "SELECT id, is_active FROM exam_contexts"
                                              " WHERE id = ?", (payload["exam_context_id"],)),
                  db.source_is_on_exam(payload["question_source_id"], payload["exam_context_id"])
                  if payload.get("question_source_id") else None)


def _session_create_apply(db, payload, _dependency):
    session = db.create_review_session(
        exam_context_id=payload["exam_context_id"],
        total_questions=None,
        total_incorrect=None,
        totals_source=PROPOSED_SESSION_TOTALS_SOURCE,
        question_source_id=payload.get("question_source_id"),
        session_name=payload.get("session_name"),
        date_encountered=date.fromisoformat(payload["date_encountered"]),
        session_duration_minutes=payload.get("session_duration_minutes"),
        session_kind=payload.get("session_kind"))
    return {"session_id": session.id}


def _session_stable(db, session_id):
    row = _row(db, "SELECT id, exam_context_id, question_source_id, session_name,"
                   " date_encountered, total_questions, total_incorrect, entries_completed,"
                   " session_status, session_kind FROM review_sessions WHERE id = ?",
               (session_id,))
    entries = db.fetchone("SELECT COUNT(*) AS n FROM question_entries WHERE"
                          " review_session_id = ?", (session_id,))["n"]
    return row, entries


def _session_state(db, payload, result):
    return digest("session", *_session_stable(db, result["session_id"]))


def _session_create_inverse(db, _before, result):
    # Undo of a session the assistant added. The applied-state check has
    # already proved it still has no entries, so this deletes nothing else.
    db.delete_review_session(result["session_id"])


_SESSION_CHANGE = ("session_name", "total_questions", "total_incorrect",
                   "date_encountered", "question_source_id", "session_kind")


def _session_change_validate(db, payload):
    _only(payload, ("session_id",) + _SESSION_CHANGE)
    session_id = _id(payload, "session_id", "a review session")
    session = db.get_review_session(session_id)
    if session is None or session.user_id != db.user_id:
        raise ValidationError(f"Review session {session_id} does not exist")
    changes = _session_inputs(payload)
    if not changes:
        raise ValidationError("Name at least one field to change")
    logged = session.totals_source == "logged"
    if logged and ("total_questions" in changes or "total_incorrect" in changes):
        # #831 decision 5: a new session counts its totals from its entries.
        raise ValidationError(
            "This session counts its questions from the entries logged in it, "
            "so its totals cannot be changed; an entry is deleted instead")
    merged = {
        "exam_context_id": session.exam_context_id,
        "total_questions": session.total_questions,
        "total_incorrect": session.total_incorrect,
        "question_source_id": session.question_source_id,
        "date_encountered": str(session.date_encountered)[:10],
        "session_name": session.session_name,
    }
    merged.update(changes)
    v = _checked(db.validate_review_session, merged["exam_context_id"],
                 merged["total_questions"], merged["total_incorrect"],
                 question_source_id=merged["question_source_id"],
                 date_encountered=merged["date_encountered"],
                 session_name=merged["session_name"],
                 bank_must_be_listed="question_source_id" in changes,
                 session_kind=changes.get("session_kind"),
                 totals_source=session.totals_source)
    if not logged and v["total_incorrect"] < (session.entries_completed or 0):
        raise ValidationError(
            f"{session.entries_completed} entries are already logged in this session, "
            f"so it cannot have fewer missed questions than that")
    out = {"session_id": session_id}
    for key in changes:
        out[key] = v[key]
    return out


def _session_change_describe(db, payload):
    session = db.get_review_session(payload["session_id"])
    fields = []
    for key in _SESSION_CHANGE:
        if key not in payload:
            continue
        now = getattr(session, key)
        if key == "date_encountered":
            now = str(now)[:10]
        number = key in _SESSION_NUMBERS
        fields.append(_field("now_" + key, _SESSION_LABELS[key] + " now",
                             _session_value_text(db, key, now), "number" if number else "text"))
        fields.append(_field(key, _SESSION_LABELS[key], _session_value_text(db, key, payload[key]),
                             "number" if number else "text",
                             key not in ("question_source_id", "session_kind")))
    return {"sentence": f"Change the review session {session.session_name}.",
            "fields": fields}


def _session_change_fingerprint(db, payload):
    return digest("session", *_session_stable(db, payload["session_id"]))


def _session_change_capture(db, payload):
    row, _ = _session_stable(db, payload["session_id"])
    return {k: row[k] for k in _SESSION_CHANGE if k in payload}


def _session_change_apply(db, payload, _dependency):
    db.update_review_session(payload["session_id"], **{
        k: payload[k] for k in _SESSION_CHANGE if k in payload})
    return {"session_id": payload["session_id"]}


def _session_change_inverse(db, before, result):
    db.update_review_session(result["session_id"], **before)


# ---------------------------------------------------------------------------
# Exams
# ---------------------------------------------------------------------------

_EXAM_FIELDS = ("exam_name", "exam_description", "exam_date", "color_hex", "length",
                "dimensions", "hierarchy_levels", "notes")


def _length_text(length):
    if not length:
        return None
    kind = length.get("kind")
    if kind == "unknown":
        return "Not known"
    if kind == "fixed":
        text = f"{length.get('typical')} questions"
    else:
        text = (f"{length.get('min')} to {length.get('max')} questions, usually "
                f"{length.get('typical')}")
    return text + (f" ({length['note']})" if length.get("note") else "")


def _exam_create_validate(db, payload):
    _only(payload, _EXAM_FIELDS)
    for key in ("exam_description", "notes"):
        payload = dict(payload, **{key: _text(payload.get(key), key, limit=2000)})
    return _checked(db.validate_exam_whole, payload.get("exam_name"), **{
        k: payload.get(k) for k in _EXAM_FIELDS if k != "exam_name"})


def _exam_create_describe(db, payload):
    fields = [
        _field("exam_name", "Name", payload["exam_name"], "text", True),
        _field("exam_date", "Exam date", payload.get("exam_date"), "text", True),
        _field("exam_description", "Description", payload.get("exam_description"), "text", True),
        _field("color_hex", "Color", payload.get("color_hex")),
        _field("length_text", "Length", _length_text(payload.get("length"))),
        _field("dimensions_text", "Dimensions",
               ", ".join(a["name"] for a in payload.get("dimensions") or []) or None),
        _field("levels_text", "Levels",
               ", ".join(payload.get("hierarchy_levels") or []) or None),
    ]
    return {"sentence": f"Create the exam {payload['exam_name']}.", "fields": fields}


def _exam_create_fingerprint(db, payload):
    row = db.fetchone("SELECT COUNT(*) AS n FROM exam_contexts WHERE user_id = ?"
                      " AND exam_name = ?", (db.user_id, payload["exam_name"]))
    return digest("exams.create", payload["exam_name"], row["n"])


def _exam_create_apply(db, payload, _dependency):
    made = db.create_exam_whole(payload["exam_name"], **{
        k: payload.get(k) for k in _EXAM_FIELDS if k != "exam_name"})
    return {"exam_id": made["exam"].id, "dimension_ids": made["dimension_ids"]}


def _exam_counts(db, exam_id):
    """Every row that names the exam, so an undo that would hard-delete it
    sees ANY work attached since accepting (#984 review of PR #1002: a goal
    or a session template on the exam was missed when this counted five
    tables by hand).

    Read from the schema: every table with a foreign key to
    ``exam_contexts``, plus the tables keyed by the exam's name
    (``EXAM_NAME_KEYED_TABLES``). Archived rows count too (#210: an axis
    archived since is a change to the exam)."""
    from .domains.exam_contexts import EXAM_NAME_KEYED_TABLES
    out = {}
    tables = [r["name"] for r in db.fetchall(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND name NOT LIKE 'sqlite_%' ORDER BY name", ())]
    for table in tables:
        cols = [fk["from"] for fk in db.fetchall(
            f"PRAGMA foreign_key_list('{table}')", ()) if fk["table"] == "exam_contexts"]
        for col in cols:
            rows = db.fetchall(f'SELECT * FROM "{table}" WHERE "{col}" = ?'
                               f"  -- includes-archived", (exam_id,))
            out[f"{table}.{col}"] = sorted(_json_row(r) for r in rows)
    name = db.fetchone("SELECT exam_name FROM exam_contexts WHERE id = ?", (exam_id,))
    if name is not None:
        for table in EXAM_NAME_KEYED_TABLES:
            if table in tables:
                rows = db.fetchall(f'SELECT * FROM "{table}" WHERE exam_context = ?',
                                   (name["exam_name"],))
                out[f"{table}.exam_context"] = sorted(_json_row(r) for r in rows)
    return out


def _json_row(row):
    import json
    return json.dumps(dict(row), sort_keys=True, default=str)


_EXAM_STABLE = ("id", "exam_name", "exam_description", "exam_date", "color_hex",
                "notes", "is_active", "length_kind", "length_min", "length_max",
                "length_typical", "length_note")


def _exam_row(db, exam_id):
    row = _row(db, "SELECT * FROM exam_contexts WHERE id = ? AND user_id = ?",
               (exam_id, db.user_id))
    return {k: row.get(k) for k in _EXAM_STABLE} if row else None


def _exam_create_state(db, payload, result):
    return digest("exam", _exam_row(db, result["exam_id"]), _exam_counts(db, result["exam_id"]))


def _exam_create_inverse(db, _before, result):
    # Undo of an exam the assistant created, which the applied-state check
    # has proved is still as accepted: no subjects, sessions or plans since.
    db.update_exam_context_settings(result["exam_id"], is_active=False)
    db.hard_delete_exam_context(result["exam_id"])


_EXAM_CHANGE = ("exam_name", "exam_description", "exam_date", "color_hex", "notes", "length")


def _exam_change_validate(db, payload):
    _only(payload, ("exam_context_id",) + _EXAM_CHANGE)
    exam_id = _id(payload, "exam_context_id", "an exam")
    row = _exam_row(db, exam_id)
    if row is None:
        raise ValidationError(f"Exam {exam_id} is not one of this profile's exams")
    changes = {k: payload[k] for k in _EXAM_CHANGE if k in payload}
    if not changes:
        raise ValidationError("Name at least one field to change")
    out: Dict[str, Any] = {"exam_context_id": exam_id}
    if "exam_name" in changes:
        name = _text(changes["exam_name"], "An exam's name", required=True)
        if name != row["exam_name"]:
            # The same two refusals the wizard's rename makes (#718).
            probe = _checked(db.validate_exam_whole, name)
            name = probe["exam_name"]
        out["exam_name"] = name
    if "exam_description" in changes:
        out["exam_description"] = _text(changes["exam_description"], "Description", limit=2000)
    if "notes" in changes:
        out["notes"] = _text(changes["notes"], "Notes", limit=2000)
    if "exam_date" in changes:
        out["exam_date"] = _exam_date(changes["exam_date"])
    if "color_hex" in changes:
        value = changes["color_hex"]
        if value in (None, ""):
            out["color_hex"] = None
        else:
            value = str(value).strip().lower()
            if not db._EXAM_COLOUR.fullmatch(value):
                raise ValidationError(f"An exam color is written #rrggbb, not {changes['color_hex']!r}")
            out["color_hex"] = value
    if "length" in changes:
        length = changes["length"]
        if not isinstance(length, dict):
            raise ValidationError("An exam's length is {kind, min, max, typical, note}")
        out["length"] = _checked(db.normalise_exam_length, length.get("kind") or "unknown",
                                 length.get("min"), length.get("max"),
                                 length.get("typical"), length.get("note"))
    return out


def _exam_date(value):
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ValidationError(f"An exam date is written YYYY-MM-DD, not {value!r}") from None


def _exam_length_now(row):
    return {"kind": row["length_kind"] or "unknown", "min": row["length_min"],
            "max": row["length_max"], "typical": row["length_typical"],
            "note": row["length_note"]}


_EXAM_LABELS = {"exam_name": "Name", "exam_description": "Description",
                "exam_date": "Exam date", "color_hex": "Color", "notes": "Notes",
                "length": "Length"}


def _exam_change_describe(db, payload):
    row = _exam_row(db, payload["exam_context_id"])
    fields = []
    for key in _EXAM_CHANGE:
        if key not in payload:
            continue
        if key == "length":
            fields.append(_field("now_length", "Length now", _length_text(_exam_length_now(row))))
            fields.append(_field("length_text", "Length", _length_text(payload["length"])))
            continue
        fields.append(_field("now_" + key, _EXAM_LABELS[key] + " now", row[key]))
        fields.append(_field(key, _EXAM_LABELS[key], payload[key], "text",
                             key in ("exam_name", "exam_description", "exam_date", "notes")))
    return {"sentence": f"Change the exam {row['exam_name']}.", "fields": fields}


def _exam_change_fingerprint(db, payload):
    return digest("exam", _exam_row(db, payload["exam_context_id"]))


def _exam_change_capture(db, payload):
    row = _exam_row(db, payload["exam_context_id"])
    before = {k: row[k] for k in _EXAM_CHANGE if k in payload and k != "length"}
    if "length" in payload:
        before["length"] = _exam_length_now(row)
    return before


def _exam_edit(db, exam_id, values):
    settings: Dict[str, Any] = {}
    if "exam_name" in values:
        settings["exam_name"] = values["exam_name"]
    if "exam_description" in values:
        settings["exam_description"] = values["exam_description"] or ""
    if "notes" in values:
        settings["notes"] = values["notes"] or ""
    if "exam_date" in values:
        if values["exam_date"]:
            settings["exam_date"] = date.fromisoformat(str(values["exam_date"])[:10])
        else:
            settings["clear_exam_date"] = True
    if "color_hex" in values:
        if values["color_hex"]:
            settings["color_hex"] = values["color_hex"]
        else:
            settings["clear_color"] = True
    db.save_exam_edit(exam_id, settings, length=values.get("length"))


def _exam_change_apply(db, payload, _dependency):
    _exam_edit(db, payload["exam_context_id"],
               {k: payload[k] for k in _EXAM_CHANGE if k in payload})
    return {"exam_id": payload["exam_context_id"]}


def _exam_change_state(db, payload, result):
    return digest("exam", _exam_row(db, result["exam_id"]))


def _exam_change_inverse(db, before, result):
    _exam_edit(db, result["exam_id"], before)


# ---------------------------------------------------------------------------
# Question banks
# ---------------------------------------------------------------------------

_SOURCE_FIELDS = ("source_name", "source_type", "url", "description",
                  "total_questions", "exam_ids")
_SOURCE_LABELS = {"source_name": "Name", "source_type": "Type", "url": "Address",
                  "description": "Description", "total_questions": "Questions in the bank",
                  "exam_ids": "Listed on"}


def _bank_url(value):
    from .url_rules import checked_bank_url
    try:
        return checked_bank_url(value)
    except ValueError as exc:
        raise ValidationError(str(exc)) from None


def _source_inputs(db, payload, *, creating):
    from .models import QuestionSource
    out = {}
    if creating or "source_name" in payload:
        out["source_name"] = _text(payload.get("source_name"), "A name", required=True)
    if creating or "source_type" in payload:
        kind = payload.get("source_type") or "other"
        if kind not in QuestionSource.VALID_SOURCE_TYPES:
            raise ValidationError(
                f"A bank's type is one of {', '.join(sorted(QuestionSource.VALID_SOURCE_TYPES))}")
        out["source_type"] = kind
    if "url" in payload:
        out["url"] = _bank_url(payload.get("url"))
    if "description" in payload:
        out["description"] = _text(payload.get("description"), "Description", limit=2000)
    if "total_questions" in payload:
        total = _whole(payload.get("total_questions"), "The number of questions")
        if total is not None and total < 1:
            raise ValidationError("A bank holds at least one question")
        out["total_questions"] = total
    if creating or "exam_ids" in payload:
        exams = payload.get("exam_ids") or []
        out["exam_ids"] = _checked(db._validated_exam_ids, exams)
    return out


def _same_name_bank(db, name, but=None):
    return db.fetchone("SELECT id FROM question_sources WHERE user_id = ? AND is_active = 1"
                       " AND lower(source_name) = lower(?) AND id IS NOT ?",
                       (db.user_id, name, but))


def _source_create_validate(db, payload):
    _only(payload, _SOURCE_FIELDS)
    out = _source_inputs(db, payload, creating=True)
    if _same_name_bank(db, out["source_name"]):
        raise ValidationError(
            f"You already have a question bank called {out['source_name']}; propose a "
            f"change to it instead")
    return out


def _exams_text(db, ids):
    return ", ".join(_exam_name(db, i) for i in ids or []) or "no exam"


def _source_create_describe(db, payload):
    fields = []
    for key in _SOURCE_FIELDS:
        value = payload.get(key)
        if key == "exam_ids":
            fields.append(_field("exams_text", "Listed on", _exams_text(db, value)))
            continue
        fields.append(_field(key, _SOURCE_LABELS[key], value,
                             "number" if key == "total_questions" else "text",
                             key in ("source_name", "url", "description", "total_questions")))
    return {"sentence": f"Add the question bank {payload['source_name']}, listed on "
                        f"{_exams_text(db, payload.get('exam_ids'))}.", "fields": fields}


def _source_create_fingerprint(db, payload):
    return digest("sources.create", bool(_same_name_bank(db, payload["source_name"])))


def _source_create_apply(db, payload, _dependency):
    source = db.create_question_source(
        payload["source_name"], source_type=payload.get("source_type") or "other",
        description=payload.get("description"), url=payload.get("url"),
        total_questions=payload.get("total_questions"),
        exam_ids=payload.get("exam_ids") or [])
    return {"source_id": source.id}


def _source_stable(db, source_id):
    row = _row(db, "SELECT id, source_name, source_type, description, url,"
                   " total_questions, is_active FROM question_sources WHERE id = ?",
               (source_id,))
    links = [r["exam_context_id"] for r in db.fetchall(
        "SELECT exam_context_id FROM question_source_exams WHERE question_source_id = ?"
        " ORDER BY exam_context_id", (source_id,))]
    used = db.fetchone("SELECT (SELECT COUNT(*) FROM review_sessions WHERE question_source_id = ?)"
                       " + (SELECT COUNT(*) FROM planned_sessions WHERE question_source_id = ?)"
                       " AS n", (source_id, source_id))["n"]
    return row, links, used


def _source_state(db, payload, result):
    return digest("source", *_source_stable(db, result["source_id"]))


def _source_create_inverse(db, _before, result):
    db.set_question_source_exams(result["source_id"], [])
    db.delete_question_source(result["source_id"])


def _source_change_validate(db, payload):
    _only(payload, ("source_id",) + _SOURCE_FIELDS)
    source_id = _id(payload, "source_id", "a question bank")
    if not db._owns_source(source_id):
        raise ValidationError(f"Question bank {source_id} is not one of this profile's banks")
    out = _source_inputs(db, payload, creating=False)
    if not out:
        raise ValidationError("Name at least one field to change")
    if "source_name" in out and _same_name_bank(db, out["source_name"], source_id):
        raise ValidationError(f"Another question bank is already called {out['source_name']}")
    return {"source_id": source_id, **out}


def _source_change_describe(db, payload):
    row, links, _ = _source_stable(db, payload["source_id"])
    fields = []
    for key in _SOURCE_FIELDS:
        if key not in payload:
            continue
        if key == "exam_ids":
            fields.append(_field("now_exams", "Listed on now", _exams_text(db, links)))
            fields.append(_field("exams_text", "Listed on", _exams_text(db, payload[key])))
            continue
        number = key == "total_questions"
        fields.append(_field("now_" + key, _SOURCE_LABELS[key] + " now", row[key],
                             "number" if number else "text"))
        fields.append(_field(key, _SOURCE_LABELS[key], payload[key],
                             "number" if number else "text", key != "source_type"))
    return {"sentence": f"Change the question bank {row['source_name']}.", "fields": fields}


def _source_change_fingerprint(db, payload):
    row, links, _ = _source_stable(db, payload["source_id"])
    return digest("source", row, links)


def _source_change_capture(db, payload):
    row, links, _ = _source_stable(db, payload["source_id"])
    before = {k: row[k] for k in _SOURCE_FIELDS if k in payload and k != "exam_ids"}
    if "exam_ids" in payload:
        before["exam_ids"] = links
    return before


def _source_write(db, source_id, values):
    plain = {k: v for k, v in values.items() if k != "exam_ids"}
    if plain:
        db.update_question_source(source_id, **plain)
    if "exam_ids" in values:
        db.set_question_source_exams(source_id, values["exam_ids"])


def _source_change_apply(db, payload, _dependency):
    _source_write(db, payload["source_id"],
                  {k: payload[k] for k in _SOURCE_FIELDS if k in payload})
    return {"source_id": payload["source_id"]}


def _source_change_state(db, payload, result):
    row, links, _ = _source_stable(db, result["source_id"])
    return digest("source", row, links)


def _source_change_inverse(db, before, result):
    _source_write(db, result["source_id"], before)


# ---------------------------------------------------------------------------
# Preferences (user-level only)
# ---------------------------------------------------------------------------

#: The Settings page's labels, so a card names a setting the way the page
#: does. A test holds every proposable field to a label here.
PREFERENCE_LABELS = {
    "analytics_detail_level": "Analytics Detail Level",
    "calendar_default_view": "Calendar default view",
    "dashboard_auto_refresh_seconds": "Auto-Refresh Interval (seconds)",
    "default_break_interval_minutes": "Short Break Duration (minutes)",
    "default_long_break_minutes": "Long Break Duration (minutes)",
    "default_session_duration_minutes": "Default Work Round Duration (minutes)",
    "entry_review_default_sort_field": "Default Sort Field",
    "entry_review_items_per_page": "Items Per Page",
    "font_family": "Font Family",
    "font_size_scale": "Font Size (as a scale; 1 is the default)",
    "hotkey_timer_end_round": "End Round shortcut",
    "hotkey_timer_new_round": "New Round shortcut",
    "hotkey_timer_pause_resume": "Pause / Resume Timer shortcut",
    "long_break_interval_rounds": "Long Break Every N Rounds",
    "manual_break_control": "Only take breaks when I ask",
    "pane_default_source_id": "Question bank to open",
    "pane_open_mode": "When the pane opens",
    "pane_shortcut_opens": "Question bank shortcuts",
    "primary_color_hex": "Primary Color",
    "secondary_color_hex": "Secondary Color",
    "show_animations": "Show Animations",
    "show_mistake_patterns": "Show Mistake Patterns",
    "show_performance_trends": "Show Performance Trends",
    "show_subject_breakdown": "Show Subject Breakdown",
    "show_time_analytics": "Show Time Analytics",
    "show_weekend_in_calendar": "Show Saturday and Sunday",
    "stt_priming_enabled": "Prime the recognizer with my own subject names",
    "theme_name": "Theme",
    "timer_display_size": "Timer Display Size",
    "ui_density": "UI Density",
}


def _prefs_validate(db, payload):
    return _checked(db.validate_preference_changes, payload)


def _pref_now(db, keys):
    prefs = db.get_preferences()
    return {k: getattr(prefs, k, None) for k in keys}


def _prefs_describe(db, payload):
    now = _pref_now(db, payload)
    fields = []
    for key, value in payload.items():
        label = PREFERENCE_LABELS.get(key, key)
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        fields.append(_field("now_" + key, label + " now", now.get(key),
                             "number" if number else "text"))
        fields.append(_field(key, label, value, "number" if number else "text",
                             not isinstance(value, bool)))
    names = ", ".join(PREFERENCE_LABELS.get(k, k) for k in payload)
    return {"sentence": f"Change {'this setting' if len(payload) == 1 else 'these settings'}"
                        f": {names}.", "fields": fields}


def _prefs_fingerprint(db, payload):
    return digest("prefs", _pref_now(db, sorted(payload)))


def _prefs_capture(db, payload):
    return _pref_now(db, payload)


def _prefs_apply(db, payload, _dependency):
    # Checked AGAIN here (T3.5): update_preferences writes each keyword's
    # name into its SQL, so nothing reaches it that is not proposable.
    checked = db.validate_preference_changes(payload)
    db.update_settings(**checked)
    return {"fields": sorted(checked)}


def _prefs_state(db, payload, result):
    return digest("prefs", _pref_now(db, result["fields"]))


def _prefs_inverse(db, before, _result):
    db.update_settings(**db.validate_preference_changes(before))


# ---------------------------------------------------------------------------
# Error types (#888: one library, a list per exam)
# ---------------------------------------------------------------------------

def _tag_exam(db, payload):
    exam_id = _id(payload, "exam_context_id", "an exam")
    exam = db.get_exam_context_config(exam_id)
    if exam is None or exam.user_id != db.user_id:
        raise ValidationError(f"Exam {exam_id} is not one of this profile's exams")
    return exam


def _tag_row(db, tag_id):
    return _row(db, "SELECT id, tag_name, description, parent_id, is_group, is_active"
                    " FROM tags WHERE id = ?", (tag_id,))


def _listed_ids(db, exam_id):
    return sorted(r["tag_id"] for r in db.fetchall(
        "SELECT tag_id FROM exam_error_types WHERE exam_context_id = ?", (exam_id,)))


def _usage(db, tag_id):
    return db.fetchone("SELECT COUNT(*) AS n FROM entry_tags WHERE tag_id = ?",
                       (tag_id,))["n"]


def _new_type_inputs(db, payload, *, group):
    _only(payload, ("exam_context_id", "name", "description",
                    "parent_id" if group else "group_id"))
    exam = _tag_exam(db, payload)
    name = _text(payload.get("name"), "A name", required=True, limit=100)
    description = _text(payload.get("description"), "A definition", limit=1000)
    parent_key = "parent_id" if group else "group_id"
    parent_id = _id(payload, parent_key, "a group", required=False)
    if parent_id is not None:
        parent = _tag_row(db, parent_id)
        if parent is None or not parent["is_group"] or not parent["is_active"]:
            raise ValidationError(f"{parent_id} is not a group of error types")
        if db._get_tag_depth(parent_id) >= 2:
            raise ValidationError("Error types nest at most three levels deep")
    existing = db._find_library_tag(name, parent_id, group)
    if existing and existing.get("is_active", 1) and db._is_listed(exam.id, existing["id"]):
        raise ValidationError(f'"{name}" is already offered on {exam.exam_name}')
    out = {"exam_context_id": exam.id, "name": name, "description": description,
           parent_key: parent_id}
    return out


def _type_validate(db, payload):
    return _new_type_inputs(db, payload, group=False)


def _group_validate(db, payload):
    return _new_type_inputs(db, payload, group=True)


def _new_type_describe(db, payload, *, group):
    exam = _exam_name(db, payload["exam_context_id"])
    parent_key = "parent_id" if group else "group_id"
    existing = db._find_library_tag(payload["name"], payload.get(parent_key), group)
    kind = "group of error types" if group else "error type"
    parent = _tag_row(db, payload[parent_key]) if payload.get(parent_key) else None
    fields = [_field("name", "Name", payload["name"]),
              _field("group", "In group", parent["tag_name"] if parent else None),
              _field("exam", "Listed on", exam)]
    if existing:
        sentence = (f'"{payload["name"]}" is already in your error-type library, so it '
                    f"will be listed on {exam}, not copied. Its definition is shared "
                    f"with every exam that lists it.")
        fields.append(_field("shared_definition", "Definition (shared)", existing.get("description")))
    else:
        sentence = f'Add the {kind} "{payload["name"]}", listed on {exam} only.'
        fields.append(_field("description", "Definition", payload.get("description"), "text", True))
    return {"sentence": sentence, "fields": fields}


def _new_type_fingerprint(db, payload, *, group):
    parent_key = "parent_id" if group else "group_id"
    existing = db._find_library_tag(payload["name"], payload.get(parent_key), group)
    listed = db._is_listed(payload["exam_context_id"], existing["id"]) if existing else None
    return digest("error_types.new", dict(existing) if existing else None, listed)


def _new_type_apply(db, payload, *, group):
    exam = db.get_exam_context_config(payload["exam_context_id"])
    parent_key = "parent_id" if group else "group_id"
    existing = db._find_library_tag(payload["name"], payload.get(parent_key), group)
    listed_before = set(_listed_ids(db, exam.id))
    if group:
        tag = db.create_tag_group(exam.exam_name, payload["name"],
                                  parent_id=payload.get("parent_id"),
                                  description=payload.get("description"))
    elif payload.get("group_id"):
        tag = db.create_hierarchical_tag(exam.exam_name, payload["name"],
                                         payload["group_id"],
                                         description=payload.get("description"))
    else:
        tag = db.create_tag(exam.exam_name, payload["name"],
                            description=payload.get("description"))
    return {"tag_id": tag.id, "created": existing is None,
            "exam_context_id": payload["exam_context_id"],
            # Listing a type lists every group above it (_list_on_exam), so
            # undo must take those rows off as well (#984 review of PR #1002).
            "added": sorted(set(_listed_ids(db, exam.id)) - listed_before)}


def _new_type_state(db, payload, result):
    tag_id = result["tag_id"]
    others = db.fetchone("SELECT COUNT(*) AS n FROM exam_error_types WHERE tag_id = ?"
                         " AND exam_context_id != ?", (tag_id, result["exam_context_id"]))["n"]
    children = db.fetchone("SELECT COUNT(*) AS n FROM tags WHERE parent_id = ?",
                           (tag_id,))["n"]
    return digest("error_type", _tag_row(db, tag_id),
                  _listed_ids(db, result["exam_context_id"]), _usage(db, tag_id),
                  others, children)


def _new_type_inverse(db, _before, result):
    exam = db.get_exam_context_config(result["exam_context_id"])
    if result["created"]:
        # Undo of a type (or group) this proposal created. The applied-state
        # check has proved no entry carries it and no other exam lists it,
        # so this removes exactly what accepting made (#888 4b holds: there
        # is no delete-for-good operation an assistant can propose).
        db.delete_tag(result["tag_id"], exam.exam_name)
    elif db._is_listed(exam.id, result["tag_id"]):
        db.remove_tag_from_exam(exam.exam_name, result["tag_id"])
    if "added" in result:
        _restore_list(db, exam, set(_listed_ids(db, exam.id)) - set(result["added"]))


def _restore_list(db, exam, target):
    """Take off the exam's list every row not in ``target``, through
    ``remove_tag_from_exam``: types first, then a group only once nothing
    in ``target`` sits under it (removing a group takes its types too)."""
    extra = set(_listed_ids(db, exam.id)) - set(target)
    rows = {i: _tag_row(db, i) for i in extra}
    for tag_id in sorted(extra, key=lambda i: bool(rows[i] and rows[i]["is_group"])):
        if not db._is_listed(exam.id, tag_id):
            continue
        if rows[tag_id] and rows[tag_id]["is_group"]:
            if set(db._tag_descendant_ids(tag_id)) & set(target):
                continue
        db.remove_tag_from_exam(exam.exam_name, tag_id)


def _list_validate(db, payload, *, adding):
    _only(payload, ("exam_context_id", "tag_id"))
    exam = _tag_exam(db, payload)
    tag_id = _id(payload, "tag_id", "an error type")
    tag = _tag_row(db, tag_id)
    if tag is None or (adding and not tag["is_active"]):
        raise ValidationError(f"Error type {tag_id} is not in your library")
    listed = db._is_listed(exam.id, tag_id)
    if adding and listed and not tag["is_group"]:
        raise ValidationError(f'"{tag["tag_name"]}" is already offered on {exam.exam_name}')
    if not adding and not listed:
        raise ValidationError(f'"{tag["tag_name"]}" is not offered on {exam.exam_name}')
    return {"exam_context_id": exam.id, "tag_id": tag_id}


def _entries_keeping(db, exam_id, tag_id):
    ids = [tag_id] + db._tag_descendant_ids(tag_id)
    marks = ",".join("?" * len(ids))
    return db.fetchone(
        f"SELECT COUNT(DISTINCT et.question_entry_id) AS n FROM entry_tags et"
        f" JOIN question_entries qe ON qe.id = et.question_entry_id"
        f" JOIN review_sessions rs ON rs.id = qe.review_session_id"
        f" WHERE rs.exam_context_id = ? AND et.tag_id IN ({marks})",
        (exam_id, *ids))["n"]


def _add_describe(db, payload):
    tag = _tag_row(db, payload["tag_id"])
    exam = _exam_name(db, payload["exam_context_id"])
    what = "the group" if tag["is_group"] else "the error type"
    return {"sentence": f'List {what} "{tag["tag_name"]}" on {exam}. It is the same '
                        f"type your other exams use, not a copy.",
            "fields": [_field("name", "Error type", tag["tag_name"]),
                       _field("definition", "Definition (shared)", tag["description"]),
                       _field("exam", "Listed on", exam)]}


def _remove_describe(db, payload):
    tag = _tag_row(db, payload["tag_id"])
    exam = _exam_name(db, payload["exam_context_id"])
    keeping = _entries_keeping(db, payload["exam_context_id"], payload["tag_id"])
    return {"sentence": (f'Remove "{tag["tag_name"]}" from {exam}. It is no longer offered '
                         f"there, and {keeping} of this exam's entries keep it."),
            "fields": [_field("name", "Error type", tag["tag_name"]),
                       _field("exam", "Exam", exam),
                       _field("keeping", "Entries that keep it", keeping, "number")]}


def _list_fingerprint(db, payload):
    return digest("error_types.list", _tag_row(db, payload["tag_id"]),
                  _listed_ids(db, payload["exam_context_id"]))


def _list_capture(db, payload):
    return {"listed": _listed_ids(db, payload["exam_context_id"])}


def _add_apply(db, payload, _dependency):
    exam = db.get_exam_context_config(payload["exam_context_id"])
    before = set(_listed_ids(db, exam.id))
    db.add_tag_to_exam(exam.exam_name, payload["tag_id"])
    return {"exam_context_id": exam.id,
            "added": sorted(set(_listed_ids(db, exam.id)) - before)}


def _remove_apply(db, payload, _dependency):
    exam = db.get_exam_context_config(payload["exam_context_id"])
    before = set(_listed_ids(db, exam.id))
    db.remove_tag_from_exam(exam.exam_name, payload["tag_id"])
    return {"exam_context_id": exam.id,
            "removed": sorted(before - set(_listed_ids(db, exam.id)))}


def _list_state(db, payload, result):
    return digest("error_types.list", _listed_ids(db, result["exam_context_id"]))


def _add_inverse(db, before, result):
    exam = db.get_exam_context_config(result["exam_context_id"])
    added = set(result["added"])
    rows = {i: _tag_row(db, i) for i in added}
    # Types first, then a group only if nothing listed before sits under it.
    for tag_id in sorted(added, key=lambda i: bool(rows[i] and rows[i]["is_group"])):
        row = rows[tag_id]
        if row is None or not db._is_listed(exam.id, tag_id):
            continue
        if row["is_group"]:
            below = set(db._tag_descendant_ids(tag_id)) & set(_listed_ids(db, exam.id))
            if below - added:
                continue
        db.remove_tag_from_exam(exam.exam_name, tag_id)


def _remove_inverse(db, before, result):
    exam = db.get_exam_context_config(result["exam_context_id"])
    removed = result["removed"]
    rows = {i: _tag_row(db, i) for i in removed}
    types = [i for i in removed if rows[i] and not rows[i]["is_group"]]
    for tag_id in types:
        db.add_tag_to_exam(exam.exam_name, tag_id)
    for tag_id in removed:
        if rows[tag_id] and rows[tag_id]["is_group"] and not db._is_listed(exam.id, tag_id):
            db.add_tag_to_exam(exam.exam_name, tag_id)
    # Re-listing a group lists every active type in it, including types the
    # exam did not offer before the removal; take those back off so the list
    # is exactly what it was (#984 review of PR #1002).
    _restore_list(db, exam, set(before["listed"]))


# ---------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------

_none = lambda db, p: None  # noqa: E731


# -- marks (#1117): what each change touched ---------------------------------

def _object_mark(kind, key):
    """A whole-object mark on ``result[key]``."""
    return lambda db, p, r: [(kind, r[key], None)]


def _field_marks(kind, key, fields):
    """One mark per field in ``fields`` the payload changes, on ``result[key]``."""
    return lambda db, p, r: [(kind, r[key], f) for f in fields if f in p]


def _exam_create_marks(db, payload, result):
    return ([("exam", result["exam_id"], None)]
            + [("dimension", d, None) for d in result.get("dimension_ids") or []])


def _goal_marks(db, payload, result):
    return [("goal", result["goal_id"], "target")]


def _prefs_marks(db, payload, result):
    # The preferences are one per profile and name no row: target 0 (m057).
    return [("preferences", 0, f) for f in result["fields"]]


def _added_types_marks(db, payload, result):
    return [("error_type", t, None) for t in result.get("added") or []]


def _new_type_marks(db, payload, result):
    return [("error_type", result["tag_id"], None)]


def _removed_type_marks(db, payload, result):
    return [("error_type", payload["tag_id"], None)]

PLAN_OPERATIONS = (
    Op(name="plans.create_planned_session", target_kind="planned_session",
       title="New planned session", validate=_create_plan_validate,
       describe=_create_plan_describe, fingerprint=_create_plan_fingerprint,
       capture=_none, apply=_create_plan_apply,
       applied_state=_plan_with_children_state, inverse=_create_plan_inverse,
       review_surface="calendar", marks=_object_mark("planned_session", "planned_id")),
    Op(name="plans.change_planned_session", target_kind="planned_session",
       title="Change a planned session", validate=_change_plan_validate,
       describe=_change_plan_describe, fingerprint=_target_state,
       capture=_change_plan_capture, apply=_change_plan_apply,
       applied_state=_row_state, inverse=_change_plan_inverse,
       target_key="planned_id", review_surface="calendar",
       marks=_field_marks("planned_session", "planned_id", _PLAN_FIELDS)),
    Op(name="plans.remove_planned_session", target_kind="planned_session",
       title="Remove a planned session", validate=_remove_plan_validate,
       describe=_remove_plan_describe, fingerprint=_remove_plan_fingerprint,
       capture=_remove_plan_capture, apply=_remove_plan_apply,
       applied_state=_remove_plan_state, inverse=_remove_plan_inverse,
       target_key="planned_id", review_surface="calendar",
       marks=_object_mark("planned_session", "planned_id"), asks_first=True),
    Op(name="goals.set_weekly_goal", target_kind="goal", title="Weekly goal",
       validate=_goal_validate, describe=_goal_describe,
       fingerprint=_goal_fingerprint, capture=_goal_capture, apply=_goal_apply,
       applied_state=_goal_state, inverse=_goal_inverse, marks=_goal_marks),
    Op(name="sessions.create_review_session", target_kind="review_session",
       title="New review session", validate=_session_create_validate,
       describe=_session_create_describe, fingerprint=_session_create_fingerprint,
       capture=_none, apply=_session_create_apply, applied_state=_session_state,
       inverse=_session_create_inverse,
       marks=_object_mark("review_session", "session_id")),
    Op(name="sessions.change_review_session", target_kind="review_session",
       title="Change a review session", validate=_session_change_validate,
       describe=_session_change_describe, fingerprint=_session_change_fingerprint,
       capture=_session_change_capture, apply=_session_change_apply,
       applied_state=_session_state, inverse=_session_change_inverse,
       target_key="session_id",
       marks=_field_marks("review_session", "session_id", _SESSION_CHANGE)),
    Op(name="exams.create_exam", target_kind="exam", title="New exam",
       validate=_exam_create_validate, describe=_exam_create_describe,
       fingerprint=_exam_create_fingerprint, capture=_none,
       apply=_exam_create_apply, applied_state=_exam_create_state,
       inverse=_exam_create_inverse, marks=_exam_create_marks),
    Op(name="exams.change_exam", target_kind="exam", title="Change an exam",
       validate=_exam_change_validate, describe=_exam_change_describe,
       fingerprint=_exam_change_fingerprint, capture=_exam_change_capture,
       apply=_exam_change_apply, applied_state=_exam_change_state,
       inverse=_exam_change_inverse, target_key="exam_context_id",
       marks=_field_marks("exam", "exam_id", _EXAM_CHANGE)),
    Op(name="sources.create_question_source", target_kind="question_source",
       title="New question bank", validate=_source_create_validate,
       describe=_source_create_describe, fingerprint=_source_create_fingerprint,
       capture=_none, apply=_source_create_apply, applied_state=_source_state,
       inverse=_source_create_inverse,
       marks=_object_mark("question_source", "source_id")),
    Op(name="sources.change_question_source", target_kind="question_source",
       title="Change a question bank", validate=_source_change_validate,
       describe=_source_change_describe, fingerprint=_source_change_fingerprint,
       capture=_source_change_capture, apply=_source_change_apply,
       applied_state=_source_change_state, inverse=_source_change_inverse,
       target_key="source_id",
       marks=_field_marks("question_source", "source_id", _SOURCE_FIELDS)),
    Op(name="settings.update_preferences", target_kind="preferences",
       title="Change settings", validate=_prefs_validate, describe=_prefs_describe,
       fingerprint=_prefs_fingerprint, capture=_prefs_capture, apply=_prefs_apply,
       applied_state=_prefs_state, inverse=_prefs_inverse, marks=_prefs_marks),
    Op(name="error_types.create_error_type", target_kind="error_type",
       title="New error type", validate=_type_validate,
       describe=lambda db, p: _new_type_describe(db, p, group=False),
       fingerprint=lambda db, p: _new_type_fingerprint(db, p, group=False),
       capture=_none, apply=lambda db, p, d: _new_type_apply(db, p, group=False),
       applied_state=_new_type_state, inverse=_new_type_inverse,
       marks=_new_type_marks),
    Op(name="error_types.create_group", target_kind="error_type",
       title="New group of error types", validate=_group_validate,
       describe=lambda db, p: _new_type_describe(db, p, group=True),
       fingerprint=lambda db, p: _new_type_fingerprint(db, p, group=True),
       capture=_none, apply=lambda db, p, d: _new_type_apply(db, p, group=True),
       applied_state=_new_type_state, inverse=_new_type_inverse,
       marks=_new_type_marks),
    Op(name="error_types.add_to_exam", target_kind="error_type",
       title="List an error type on an exam",
       validate=lambda db, p: _list_validate(db, p, adding=True),
       describe=_add_describe, fingerprint=_list_fingerprint,
       capture=_list_capture, apply=_add_apply, applied_state=_list_state,
       inverse=_add_inverse, target_key="tag_id", marks=_added_types_marks),
    Op(name="error_types.remove_from_exam", target_kind="error_type",
       title="Remove an error type from an exam",
       validate=lambda db, p: _list_validate(db, p, adding=False),
       describe=_remove_describe, fingerprint=_list_fingerprint,
       capture=_list_capture, apply=_remove_apply, applied_state=_list_state,
       inverse=_remove_inverse, target_key="tag_id", marks=_removed_type_marks,
       asks_first=True),
)

#: The operations the Calendar reviews (decision 10).
CALENDAR_OPS = tuple(op.name for op in PLAN_OPERATIONS if op.review_surface == "calendar")


def register_all() -> None:
    """Register Wave 3's operations. Idempotent."""
    for op in PLAN_OPERATIONS:
        proposal_ops.register(op)


# ---------------------------------------------------------------------------
# What the Calendar draws (decision 10)
# ---------------------------------------------------------------------------

def _occurrences(rule: str, start_iso: str, first: date, last: date,
                 from_iso: Optional[str] = None) -> List[str]:
    start = date.fromisoformat(start_iso)
    lo = max(first, date.fromisoformat(from_iso)) if from_iso else first
    if lo > last:
        return []
    return [d.isoformat() for d in expand_weekly(start, parse_rrule(rule), lo, last)]


def _ghosts_for(db, card, first: date, last: date):
    """``(ghosts, exam_context_id, rule_text)`` for one pending card."""
    p = card.get("payload") or {}
    op = card["op"]
    ghosts: List[Dict[str, Any]] = []
    in_range = lambda iso: first.isoformat() <= iso <= last.isoformat()  # noqa: E731
    if op == "plans.create_planned_session":
        exam_id = p.get("exam_context_id")
        rule = p.get("recurrence_rule")
        if rule:
            days = _occurrences(rule, p["planned_date"], first, last)
            ghosts = [{"date": d, "role": "new", "series": True} for d in days]
        elif in_range(p["planned_date"]):
            ghosts = [{"date": p["planned_date"], "role": "new", "series": False}]
        values = {k: p.get(k) for k in _PLAN_FIELDS}
        return ghosts, exam_id, describe_rule(rule, p["planned_date"]), values
    row, series, day, base = _target_values(db, p)
    exam_id = p.get("exam_context_id", base.get("exam_context_id"))
    if op == "plans.change_planned_session":
        values = dict(base)
        values.update({k: p[k] for k in _PLAN_FIELDS if k in p})
        rule = values.get("recurrence_rule") if row and row.get("recurrence_rule") else None
        if rule:
            ghosts = [{"date": d, "role": "change", "series": True}
                      for d in _occurrences(base["recurrence_rule"], base["planned_date"], first, last)]
        else:
            old, new = base["planned_date"], values["planned_date"]
            if old != new:
                ghosts = [g for g in ({"date": old, "role": "from", "series": bool(series)},
                                      {"date": new, "role": "to", "series": bool(series)})
                          if in_range(g["date"])]
            elif in_range(old):
                ghosts = [{"date": old, "role": "change", "series": bool(series)}]
        return ghosts, exam_id, describe_rule(rule, base["planned_date"]), values
    # plans.remove_planned_session
    mode, row, series, day, plan = _removal(db, p)
    if mode == "series":
        days = _occurrences(row["recurrence_rule"], row["planned_date"], first, last,
                            from_iso=plan["first_removed"])
        ghosts = [{"date": d, "role": "removed", "series": True} for d in days]
        rule = row["recurrence_rule"]
        return ghosts, exam_id, describe_rule(rule, row["planned_date"]), dict(base)
    when = day or row["planned_date"]
    if in_range(when):
        ghosts = [{"date": when, "role": "removed", "series": mode == "occurrence"}]
    return ghosts, exam_id, None, dict(base)


def calendar_ghosts(db, first: date, last: date,
                    exam_context_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Every pending calendar proposal that touches a day in ``[first,
    last]``: its review card, plus ``ghosts`` (``{date, role, series}``,
    role one of ``new``, ``change``, ``from``, ``to``, ``removed``), the
    exam it belongs to, the rule written out, and the plan's values as they
    would be (``plan``) for the chip's label. A proposal whose target has
    gone since is left out here; the review list still shows it."""
    out = []
    for card in db.pending_proposal_cards(CALENDAR_OPS):
        try:
            ghosts, exam_id, rule_text, values = _ghosts_for(db, card, first, last)
        except Exception:  # noqa: BLE001 - a target removed since: nothing to draw
            continue
        if not ghosts:
            continue
        if exam_context_id is not None and exam_id != exam_context_id:
            continue
        out.append({**card, "ghosts": ghosts, "exam_context_id": exam_id,
                    "rule_text": rule_text,
                    "plan": {k: values.get(k) for k in (
                        "planned_date", "title", "planned_start_time",
                        "planned_duration_minutes", "planned_questions")}})
    return out
