"""Import proposals (#984 Wave 4, design item 4; #67, #241, #605).

``import.subjects`` stores the REQUEST -- the file read through
``read_import_request``, the same reader the tree editor uses -- never a
plan. The card runs the planner; the fingerprint is the plan's digest; the
apply re-plans inside its own transaction, compares, and only then calls
``apply_subject_import`` or ``apply_whole_exam_import``, the importer's own
apply (#67: one planner, never a second path).

* **Risk is judged from ``counts`` and ``dimensions_removed``, never from
  ``warnings``**: an axis removal is never in ``plan['warnings']``
  (measured 2026-10-07), so a check reading warnings would pass the most
  destructive thing an import can do. :func:`risk_lines` is that check.
* **The first-axis question (#605) is asked in the review**, as a choice
  on the card, and is never filled in by the assistant: the tool takes no
  such argument and the payload's ``first_axis_choice`` comes only from
  the student's answer on the card. Accepting without answering is
  refused with a sentence.
* An empty file, or ``"dimensions": []``, removes nothing -- the planner's
  own rule, unchanged here.
* **Level conflicts (#1159 decision 3) are the assistant's to answer, or
  to leave to the student.** A matched subject whose level the file only
  implies by position, and which differs from the level it has, is a
  conflict. Filing an import that raises any is refused, listing them,
  until the payload carries ``level_conflicts``: ``"keep"``, ``"file"``, a
  map of subject id to one of the two, or ``"ask"``. ``"ask"`` puts one
  choice per conflict (and one for all of them) on the card, and Accept is
  refused until each is answered, exactly as the first-axis question is.
  This is the only answer an assistant may give on an import: the
  first-axis question stays the student's.
* **Into an exam proposed in the same batch (#1023).** With
  ``exam_proposal_id`` the planner cannot run until the exam exists, so the
  card shows what the file contains until then, and WIMI's own plan once the
  exam is made. Accepting re-plans against the new exam and imports ONLY if
  that plan archives nothing and asks no first-axis question; otherwise it
  refuses. A file is checked against the proposed exam when it is filed: a
  whole-exam file must list every axis the exam proposes, because a
  whole-exam import archives an axis it does not list.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .exceptions import ValidationError
from .proposal_ops import Op, digest
from . import proposal_ops_pending as pending
from .proposal_ops_content import field, int_value

FIRST_AXIS_QUESTION = "Move your existing subjects into an axis?"
CHOOSE_FIRST = ("Choose what happens to your existing subjects (the question "
                "on this card) before accepting.")
CHOOSE_LEVELS = ("Choose, for each subject listed, whether to keep its level "
                 "or take the file's.")
LEVEL_ANSWERS = ("keep", "file")
#: The card's choice for every conflict at once, and one per conflict.
LEVELS_ALL_KEY = "level_conflicts_all"
LEVEL_KEY_PREFIX = "level_conflict."
#: How many conflicts a filing refusal names before it gives the total.
LEVELS_LISTED = 20


def _exam_name(db, exam_id):
    config = db.get_exam_context_config(exam_id)
    return config.exam_name if config else None


def plan_for(db, payload) -> Dict[str, Any]:
    request = payload["request"]
    if request.get("declares_dimensions"):
        return db.plan_whole_exam_import(payload["exam_context_id"], request["dimensions"])
    return db.plan_subject_import(payload["exam_context_id"], request["root_nodes"],
                                  dimension_id=request.get("dimension_id"))


def risk_lines(plan: Dict[str, Any]) -> List[str]:
    """What the import would destroy, from ``counts`` and
    ``dimensions_removed`` and NOTHING else (never ``warnings``)."""
    lines = []
    for axis in plan.get("dimensions_removed") or []:
        lines.append(f"Archives the axis {axis['name']} and its "
                     f"{axis['subject_count']} subjects.")
    removed = (plan.get("counts") or {}).get("removed", 0)
    if removed:
        lines.append(f"Archives {removed} subject{'s' if removed != 1 else ''} "
                     f"the file no longer lists.")
    return lines


def _offer(plan) -> Optional[Dict[str, Any]]:
    return plan.get("first_axis_offer")


def choice_options(offer) -> List[Dict[str, str]]:
    options = [{"value": "", "label": "Choose..."},
               {"value": "aside", "label": "Keep them aside, outside every axis"}]
    for axis in offer.get("axes") or []:
        options.append({"value": f"move:{axis['index']}",
                        "label": f"Move them all into {axis['name']}"})
    return options


def _validate_choice(plan, value) -> Optional[str]:
    offer = _offer(plan)
    if value in (None, ""):
        return None
    if offer is None:
        raise ValidationError("This import gives the exam no first axis, so there "
                              "is nothing to choose.")
    allowed = {o["value"] for o in choice_options(offer)} - {""}
    if value not in allowed:
        raise ValidationError("That is not one of the choices on the card.")
    return value


def existing_subjects_answer(plan, choice) -> Optional[Dict[str, Any]]:
    offer = _offer(plan)
    if offer is None or choice is None:
        return None
    if choice == "aside":
        return {"action": "aside"}
    index = int(choice.split(":", 1)[1])
    order = [a["index"] for a in offer["axes"]]
    assignments = []
    for root in offer["roots"]:
        clash = set(root.get("import_id_clash_axes") or [])
        target = index if index not in clash else next(
            (i for i in order if i not in clash), None)
        assignments.append({"subject_id": root["subject_id"], "axis": target})
    return {"action": "move", "assignments": assignments}


# -- level conflicts (#1159 decision 3) ----------------------------------------

def _conflicts(plan) -> List[Dict[str, Any]]:
    return list(plan.get("level_conflicts") or [])


def _describe_conflict(conflict) -> str:
    return (f"'{conflict['name']}' (id {conflict['subject_id']}) is "
            f"'{conflict['current']}' now, the file gives '{conflict['from_file']}'")


def _levels_refusal(conflicts, lead: str = "") -> str:
    """Nothing imported, and why: up to :data:`LEVELS_LISTED` conflicts by
    name, id and both levels, then the total, then what to send."""
    n = len(conflicts)
    listed = "; ".join(_describe_conflict(c) for c in conflicts[:LEVELS_LISTED])
    more = f"; and {n - LEVELS_LISTED} more" if n > LEVELS_LISTED else ""
    return (f"Nothing was imported. {lead}{n} subject{'s' if n != 1 else ''} "
            f"already {'have' if n != 1 else 'has'} a level that differs from "
            f"the one this file gives {'them' if n != 1 else 'it'} by position: "
            f"{listed}{more}. Call propose_import again with level_conflicts: "
            f"'keep', 'file', a map of subject id to 'keep' or 'file', or 'ask' "
            f"to let the student choose.")


def _fold_level_edits(payload, conflicts):
    """The student's answers on the card folded into ``level_conflicts``.

    Only an ``"ask"`` takes them, and only once every conflict is answered:
    the all-at-once choice if it is keep or file, otherwise one answer per
    conflict. Partial answers leave ``"ask"``, which :func:`_ready` refuses.
    """
    everyone = payload.get(LEVELS_ALL_KEY)
    if everyone in LEVEL_ANSWERS:
        return everyone
    answers = {}
    for conflict in conflicts:
        value = payload.get(f"{LEVEL_KEY_PREFIX}{conflict['subject_id']}")
        if value in (None, ""):
            return "ask"
        if value not in LEVEL_ANSWERS:
            raise ValidationError("That is not one of the choices on the card.")
        answers[str(conflict["subject_id"])] = value
    return answers


def _validate_levels(payload, conflicts):
    """``level_conflicts`` checked against the plan's conflicts. Refused
    when the plan raises any and the payload answers none, or answers them
    badly; the sentence lists the conflicts, so the assistant sees them."""
    value = payload.get("level_conflicts")
    if isinstance(value, str) and value.strip().startswith("{"):
        # A client that sends the map as JSON text.
        import json
        try:
            value = json.loads(value)
        except ValueError:
            raise ValidationError("level_conflicts could not be read as a map "
                                  "of subject id to 'keep' or 'file'.") from None
    if not conflicts:
        if value not in (None, "", "keep", "file", "ask") and value != {}:
            raise ValidationError(
                "This import changes no subject's level, so level_conflicts "
                "has nothing to answer. Leave it out.")
        return None
    if value in (None, ""):
        raise ValidationError(_levels_refusal(conflicts))
    if value == "ask":
        return _fold_level_edits(payload, conflicts)
    if value in LEVEL_ANSWERS:
        return value
    if not isinstance(value, dict):
        raise ValidationError(
            "level_conflicts must be 'keep', 'file', 'ask', or a map of subject "
            "id to 'keep' or 'file'.")
    ids = {c["subject_id"] for c in conflicts}
    answers = {}
    for key, answer in value.items():
        try:
            subject_id = int(key)
        except (TypeError, ValueError):
            raise ValidationError(f"level_conflicts names '{key}', which is not "
                                  f"a subject id.") from None
        if subject_id not in ids:
            raise ValidationError(_levels_refusal(
                conflicts, f"level_conflicts names subject {subject_id}, whose "
                           f"level this file does not change. "))
        if answer not in LEVEL_ANSWERS:
            raise ValidationError(f"The answer for subject {subject_id} must be "
                                  f"'keep' or 'file'.")
        answers[str(subject_id)] = answer
    missing = [c for c in conflicts if str(c["subject_id"]) not in answers]
    if missing:
        raise ValidationError(_levels_refusal(
            missing, "level_conflicts leaves some unanswered. "))
    return answers


def level_resolutions(plan, value) -> Optional[Dict[int, str]]:
    """``level_conflicts`` as the importer takes it, ``{subject_id: answer}``;
    None when the plan raises no conflict. ``"ask"`` (unanswered) is refused."""
    conflicts = _conflicts(plan)
    if not conflicts:
        return None
    if value in LEVEL_ANSWERS:
        return {c["subject_id"]: value for c in conflicts}
    if isinstance(value, dict):
        return {int(k): v for k, v in value.items()}
    raise ValidationError(CHOOSE_LEVELS)


def _level_fields(payload, conflicts) -> List[Dict[str, Any]]:
    """The card's level conflicts: a list when the assistant answered them,
    and one choice per conflict plus one for all of them when it left them
    to the student (``"ask"``). The choices ship empty, like the first-axis
    question, so the student answers each one."""
    value = payload.get("level_conflicts")
    n = len(conflicts)
    label = (f"Level conflicts: {n} subject{'s' if n != 1 else ''} the file "
             f"places at another level by position")
    listed = "; ".join(_describe_conflict(c) for c in conflicts)
    if value != "ask":
        if value in LEVEL_ANSWERS:
            answer = ("Keep every current level" if value == "keep"
                      else "Take every level from the file")
        else:
            kept = sum(1 for v in (value or {}).values() if v == "keep")
            answer = f"{kept} kept, {n - kept} taken from the file"
        return [field("level_conflicts", label, f"{listed}. The assistant chose: {answer}.")]
    fields = [
        field("level_conflicts", label, listed + "."),
        field(LEVELS_ALL_KEY, "What happens to these subjects' levels?",
              payload.get(LEVELS_ALL_KEY) or "", kind="choice", editable=True,
              options=[{"value": "", "label": "Choose one by one"},
                       {"value": "keep", "label": "Keep every current level"},
                       {"value": "file", "label": "Take every level from the file"}]),
    ]
    for conflict in conflicts:
        key = f"{LEVEL_KEY_PREFIX}{conflict['subject_id']}"
        fields.append(field(
            key, f"{' › '.join(str(p) for p in conflict.get('path') or [conflict['name']])}"
                 + (f" ({conflict['axis']})" if conflict.get("axis") else ""),
            payload.get(key) or "", kind="choice", editable=True,
            options=[{"value": "", "label": "Choose..."},
                     {"value": "keep", "label": f'Keep "{conflict["current"]}"'},
                     {"value": "file", "label": f'Take "{conflict["from_file"]}"'}]))
    return fields


def _read_request(payload) -> Dict[str, Any]:
    from .domains.subject_import import read_import_request
    if "request" in payload and isinstance(payload["request"], dict):
        return read_import_request({
            "root_nodes": payload["request"].get("root_nodes"),
            "dimension_id": payload["request"].get("dimension_id"),
            "exam_context": payload["request"].get("file_exam_name"),
            **({"dimensions": payload["request"]["dimensions"]}
               if payload["request"].get("declares_dimensions") else {}),
        })
    source = payload.get("file")
    if source is None:
        raise ValidationError("An import needs the file's contents.")
    try:
        return read_import_request(source)
    except ValueError as exc:
        raise ValidationError(f"The file is not JSON WIMI can read: {exc}") from None


def _is_pending(payload) -> bool:
    return payload.get("exam_context_id") in (None, "") and \
        payload.get("exam_proposal_id") not in (None, "")


def _validate_pending(db, payload):
    if payload.get("first_axis_choice") not in (None, ""):
        raise ValidationError("A new exam has no subjects yet, so there is nothing to choose.")
    # 'ask' when unsure costs nothing here, as on an import that raises no
    # conflict; only a map naming subjects is refused.
    if payload.get("level_conflicts") not in (None, "", "keep", "file", "ask"):
        raise ValidationError("A new exam has no subjects yet, so no level can "
                              "conflict. Leave level_conflicts out.")
    exam_pid = int_value(payload, "exam_proposal_id", "exam_proposal_id")
    frame = pending.exam_frame(pending.require(
        db, exam_pid, pending.EXAM_CREATE_OP, "a proposed exam"))
    request = _read_request(payload)
    if request.get("declares_dimensions"):
        named = [str(a.get("name") or "") for a in request.get("dimensions") or []
                 if isinstance(a, dict)]
        missing = [a for a in frame["axes"] if pending.find_axis(named, a) is None]
        if missing:
            raise ValidationError(
                "A whole-exam file says which axes the exam has, so it must list "
                "every axis the proposed exam has, or importing it would archive "
                "the ones it leaves out. Missing: " + ", ".join(missing) + ".")
    else:
        if frame["axes"]:
            raise ValidationError(
                "The proposed exam has axes (" + ", ".join(frame["axes"]) + "), so "
                "use the whole-exam form: a top-level dimensions list with one "
                "entry per axis, each with its own root_nodes.")
        if request.get("dimension_id") not in (None, ""):
            raise ValidationError(
                "dimension_id names an axis that exists; leave it out for a new exam.")
    if pending.count_file_subjects(request) == 0:
        raise ValidationError("The file lists no subjects.")
    return {"exam_proposal_id": exam_pid, "request": request}


def _validate(db, payload):
    if _is_pending(payload):
        return _validate_pending(db, payload)
    if payload.get("exam_proposal_id") not in (None, ""):
        raise ValidationError(
            "Give exam_context_id for an exam that exists, or exam_proposal_id "
            "for one proposed in this batch, not both.")
    exam_id = int_value(payload, "exam_context_id", "exam_context_id")
    if _exam_name(db, exam_id) is None:
        raise ValidationError(f"There is no exam {exam_id}.")
    request = _read_request(payload)
    out = {"exam_context_id": exam_id, "request": request}
    plan = plan_for(db, out)
    if plan.get("errors"):
        raise ValidationError("WIMI cannot import this file: " + "; ".join(plan["errors"]))
    if "first_axis_choice" in payload:
        if payload["first_axis_choice"] in (None, "") and _offer(plan) is not None:
            raise ValidationError(CHOOSE_FIRST)
        out["first_axis_choice"] = _validate_choice(plan, payload["first_axis_choice"])
    levels = _validate_levels(payload, _conflicts(plan))
    if levels is not None:
        out["level_conflicts"] = levels
    out["plan_digest"] = payload.get("plan_digest") or digest(plan)
    return out


def _coverage_lines(plan) -> List[str]:
    if plan.get("axes"):
        lines = []
        for axis in plan["axes"]:
            c = axis.get("coverage") or {}
            if c.get("weighted_roots"):
                lines.append(f"{axis['name']}: {c['low']:g}–{c['high']:g}% of the exam")
        return lines
    c = plan.get("coverage") or {}
    return [f"{c['low']:g}–{c['high']:g}% of the exam"] if c.get("weighted_roots") else []


def _describe_pending(db, payload):
    exam = pending.proposal(db, payload["exam_proposal_id"])
    frame = pending.exam_frame(exam)
    request = payload["request"]
    if frame["exam_id"] is not None:
        # The exam is made: show WIMI's own plan, minus the first-axis
        # choice, which a new exam's import never asks (the apply refuses).
        shown = _describe(db, {"exam_context_id": frame["exam_id"], "request": request})
        shown["fields"] = [f for f in shown["fields"] if f.get("key") != "first_axis_choice"]
        return shown
    axes = [str(a.get("name")) for a in request.get("dimensions") or [] if isinstance(a, dict)]
    fields = [
        field("file", "The file describes",
              "the whole exam" if request.get("declares_dimensions") else "one tree"),
        field("added", "Subjects in the file", pending.count_file_subjects(request),
              kind="number"),
    ]
    if axes:
        fields.append(field("axes", "Axes in the file", ", ".join(axes)))
    fields.append(field("risk", "What it removes", "Nothing: the exam is new."))
    fields.append(field("preview", "WIMI's import preview",
                        "Shown here once the exam is made. Accepting both together "
                        "imports the file only if it archives nothing."))
    return {"sentence": f"Import a file into {frame['exam_name']}, the exam this "
                        f"batch also proposes.", "fields": fields}


def _level_lines(levels) -> List[str]:
    """Each level the file adds to the exam's list, and where (#1159)."""
    lines = []
    for item in (levels or {}).get("added") or []:
        if item.get("after"):
            lines.append(f"{item['name']} (after {item['after']})")
        elif item.get("before"):
            lines.append(f"{item['name']} (before {item['before']})")
        else:
            lines.append(str(item["name"]))
    return lines


def _describe(db, payload):
    if _is_pending(payload):
        return _describe_pending(db, payload)
    plan = plan_for(db, payload)
    counts = plan.get("counts") or {}
    exam = _exam_name(db, payload["exam_context_id"])
    kind = "the whole exam" if payload["request"].get("declares_dimensions") else "one tree"
    risks = risk_lines(plan)
    file_exam = payload["request"].get("file_exam_name")
    mismatch = (file_exam is not None and exam is not None
                and str(file_exam).strip().lower() != str(exam).strip().lower())
    fields = [
        field("file", "The file describes", kind),
        field("added", "Subjects added", counts.get("added", 0), kind="number"),
        field("updated", "Subjects changed", counts.get("updated", 0), kind="number"),
        field("removed", "Subjects archived", counts.get("removed", 0), kind="number"),
        field("kept", "Kept because entries are on them", counts.get("kept_in_use", 0),
              kind="number"),
    ]
    if file_exam is not None:
        # The tree editor's preview says this too (#103 decision 2): it is
        # what stops a file being merged into the wrong exam's tree.
        fields.append(field("file_exam", "The file was written for",
                            f"{file_exam} (not {exam}, the exam it goes into)"
                            if mismatch else str(file_exam)))
    if payload["request"].get("declares_dimensions"):
        fields.append(field("axes_added", "Axes added", counts.get("dimensions_added", 0),
                            kind="number"))
        fields.append(field("axes_removed", "Axes archived",
                            ", ".join(a["name"] for a in plan.get("dimensions_removed") or [])
                            or "none"))
    fields.append(field("risk", "What it removes",
                        " ".join(risks) if risks else "Nothing: no subject or axis is archived."))
    coverage = _coverage_lines(plan)
    if coverage:
        fields.append(field("coverage", "Top-level weights total",
                            "; ".join(coverage) + " (imported as written, never rescaled)"))
    level_lines = _level_lines(plan.get("levels"))
    if level_lines:
        fields.append(field("levels", "Levels added to the exam's list",
                            "; ".join(level_lines)))
    if plan.get("warnings"):
        fields.append(field("warnings", "WIMI's notes on the file", " ".join(plan["warnings"])))
    offer = _offer(plan)
    conflicts = _conflicts(plan)
    if conflicts:
        fields.extend(_level_fields(payload, conflicts))
    if offer is not None:
        fields.append(field(
            "first_axis_choice", FIRST_AXIS_QUESTION
            + f" {offer.get('subject_count', 0)} subjects are outside every axis now.",
            payload.get("first_axis_choice") or "", kind="choice", editable=True,
            options=choice_options(offer)))
    sentence = f"Import a file into {exam}."
    if conflicts and payload.get("level_conflicts") == "ask":
        sentence += " Choose a level for the subjects listed below."
    if mismatch:
        sentence += f" The file was written for {file_exam}, a different exam."
    if risks:
        sentence += " It archives things; read below."
    return {"sentence": sentence, "fields": fields}


def _ready(db, payload):
    """Accepting needs the student's answer to the first-axis question
    when the import asks it (#605), and to every level conflict the
    assistant left to them (#1159 decision 3): refused before anything is
    written, so the proposal stays pending."""
    if _is_pending(payload):
        return  # a new exam's import never asks it; the apply refuses if it would
    plan = plan_for(db, payload)
    if (payload["request"].get("declares_dimensions")
            and payload.get("first_axis_choice") in (None, "")
            and _offer(plan) is not None):
        raise ValidationError(CHOOSE_FIRST)
    if _conflicts(plan) and payload.get("level_conflicts") in (None, "", "ask"):
        raise ValidationError(CHOOSE_LEVELS)


def _fingerprint(db, payload):
    if _is_pending(payload):
        # The exam does not exist when this is filed; the apply's own
        # additive-only check stands in for the plan digest.
        return digest("import.pending", payload["exam_proposal_id"], payload["request"])
    return digest(plan_for(db, payload))


NOT_ADDITIVE = (
    "The new exam has changed since this was proposed, and importing the file "
    "into it now would archive subjects or move them between axes. Nothing was "
    "imported. Ask for the import again.")


def _apply(db, payload, dependency):
    request = payload["request"]
    if _is_pending(payload):
        exam_id = pending.made(dependency, "exam_id", "exam")
        plan = plan_for(db, {"exam_context_id": exam_id, "request": request})
        if plan.get("errors"):
            raise ValidationError("WIMI cannot import this file: " + "; ".join(plan["errors"]))
        if risk_lines(plan) or _offer(plan) is not None:
            raise ValidationError(NOT_ADDITIVE)
        return _run(db, exam_id, request, plan, None)
    plan = plan_for(db, payload)
    if digest(plan) != payload["plan_digest"]:
        raise ValidationError(
            "What this import would do has changed since it was proposed, so "
            "nothing was imported. Ask for it again.")
    return _run(db, payload["exam_context_id"], request, plan,
                payload.get("first_axis_choice"), payload.get("level_conflicts"))


def _run(db, exam_id, request, plan, choice, levels=None):
    resolutions = level_resolutions(plan, levels)
    if request.get("declares_dimensions"):
        if _offer(plan) is not None and choice in (None, ""):
            raise ValidationError(CHOOSE_FIRST)
        result = db.apply_whole_exam_import(
            exam_id, request["dimensions"],
            existing_subjects=existing_subjects_answer(plan, choice),
            level_resolutions=resolutions)
        return {"created_ids": result["created_ids"],
                "updated_ids": result["updated_ids"],
                "delete_batch_ids": result["delete_batch_ids"],
                "created_dimension_ids": result["created_dimension_ids"],
                "dimension_delete_batch_ids": result["dimension_delete_batch_ids"],
                "moved_existing": bool(result.get("moved_existing")),
                "levels_added": _added_level_names(result)}
    result = db.apply_subject_import(exam_id, request["root_nodes"],
                                     dimension_id=request.get("dimension_id"),
                                     level_resolutions=resolutions)
    return {"created_ids": result["created_ids"], "updated_ids": result["updated_ids"],
            "delete_batch_ids": result["delete_batch_ids"],
            "created_dimension_ids": [], "dimension_delete_batch_ids": [],
            "moved_existing": False,
            "levels_added": _added_level_names(result)}


def _added_level_names(result) -> List[str]:
    """The levels the import added to the exam's list (#1159), by name."""
    return [str(level["name"]) for level in result.get("levels_added") or []]


def _state(db, payload, result):
    created = [tuple(db.fetchone("SELECT id, name, status FROM subject_nodes WHERE id = ?",
                                 (i,)) or ()) for i in result["created_ids"]]
    archived = [db.fetchone("SELECT COUNT(*) AS n FROM subject_nodes WHERE"
                            " deleted_batch_id = ?", (b,))["n"]
                for b in result["delete_batch_ids"]]
    axes = [tuple(db.fetchone("SELECT id, status FROM exam_dimensions WHERE id = ?",
                              (i,)) or ()) for i in result["created_dimension_ids"]]
    return digest("import", created, archived, axes)


def _inverse(db, _before, result):
    from .exceptions import SubjectRestoreError
    notes = []
    created = set(result.get("created_ids") or [])
    for dimension_id in result.get("created_dimension_ids") or []:
        # An axis the import made may now hold the student's OWN subjects,
        # moved into it by their answer to the first-axis question (#605).
        # Archiving the axis archives every tree in it, so those would go
        # too; and WIMI has no way to move a subject back outside every
        # axis. So such an axis stays, and only what the import added to it
        # is archived (below).
        kept = [r["id"] for r in db.fetchall(
            "SELECT id FROM subject_nodes WHERE dimension_id = ? AND status = 'active'",
            (dimension_id,)) if r["id"] not in created]
        if kept:
            row = db.fetchone("SELECT name FROM exam_dimensions WHERE id = ? AND status = 'active'",
                              (dimension_id,))
            notes.append(
                f"The axis {row['name'] if row else dimension_id} stays: your answer "
                f"moved your existing subjects into it, and archiving the axis "
                f"would archive them too. The subjects the import added to it "
                f"were archived.")
            continue
        db.archive_dimension(dimension_id)
    for node_id in result.get("created_ids") or []:
        row = db.fetchone("SELECT status FROM subject_nodes WHERE id = ?", (node_id,))
        if row is not None and row["status"] == "active":
            db.delete_subject_subtree(node_id)
    for batch_id in result.get("dimension_delete_batch_ids") or []:
        db.restore_dimension_delete_batch(batch_id)
    for batch_id in result.get("delete_batch_ids") or []:
        try:
            db.restore_subject_delete_batch(batch_id)
        except SubjectRestoreError as exc:
            notes.append(str(exc))
    if result.get("created_ids") or result.get("created_dimension_ids"):
        notes.append("What the import added is in the tree editor's Archived "
                     "panel, because WIMI never deletes a subject outright.")
    if result.get("updated_ids"):
        n = len(result["updated_ids"])
        notes.append(f"{n} subject{'s' if n != 1 else ''} the import changed keep "
                     f"the file's names, places and weights.")
    added_levels = result.get("levels_added") or []
    if added_levels:
        # #1159: undo archives what the import added and nothing else, and a
        # level is the exam's list, not a subject; it stays.
        n = len(added_levels)
        notes.append(f"The level{'s' if n != 1 else ''} the import added to the "
                     f"exam's list stay{'s' if n == 1 else ''}: "
                     f"{', '.join(added_levels)}.")
    return {"notes": notes} if notes else None


# -- marks and asks_first (#1117) ---------------------------------------------

def _marks(db, payload, result):
    out = [("subject", i, None) for i in result.get("created_ids") or []]
    out += [("subject", i, None) for i in result.get("updated_ids") or []]
    out += [("dimension", i, None) for i in result.get("created_dimension_ids") or []]
    return out


def _asks_first(db, payload):
    """An import whose plan archives anything asks first (#1117 decision
    6), judged by :func:`risk_lines` -- ``counts`` and ``dimensions_removed``,
    never ``warnings``. An import into an exam still to be made is
    additive by construction, and a plan WIMI cannot make asks too, so a
    failure to read it never applies anything directly."""
    if _is_pending(payload):
        return False
    try:
        plan = plan_for(db, payload)
    except Exception:  # noqa: BLE001 - unreadable: the student decides
        return True
    return bool(risk_lines(plan))


OPERATIONS = (
    Op(name="import.subjects", target_kind="exam", title="Import a subject file",
       validate=_validate, describe=_describe, fingerprint=_fingerprint,
       capture=lambda db, p: None, apply=_apply, applied_state=_state,
       inverse=_inverse, target_key="exam_context_id", ready=_ready,
       marks=_marks, asks_first=_asks_first),
)
