"""Proposals that build on other proposals in the same batch (#1023).

A student who gives the assistant an exam's outline should be able to see the
whole thing at once: the new exam, its subject tree and the aliases. Before
#1023, ``subject.create`` needed a parent that already existed and
``import.subjects`` an exam that already existed, so each level waited for the
student to accept the one above it.

These helpers let three operations name a PROPOSED exam or subject instead:

* ``subject.create`` with ``exam_proposal_id`` (the top of a proposed exam,
  in the axis ``dimension_name`` names) or ``parent_proposal_id`` (under a
  proposed subject, in its axis);
* ``alias.create`` with ``subject_proposal_id``;
* ``import.subjects`` with ``exam_proposal_id``.

The store's ``depends_on_proposal_id`` (decision 17 on #984, already used by
an entry on a proposed session) does the rest: the dependency is applied
first and its result handed to the dependent apply, and rejecting or undoing
it fails what depends on it. Each dependent form keeps the same apply as the
form that names an existing row (#15, #67: never a second write path).
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .exceptions import ValidationError

EXAM_CREATE_OP = "exams.create_exam"
SUBJECT_CREATE_OP = "subject.create"

#: ``create_exam_context``'s own default list, used when a proposed exam
#: names no levels (``exam_contexts.py``).
DEFAULT_LEVELS = ("System", "Subsystem", "Topic", "Subtopic", "Child")

#: A dependency in any other state fails its dependents already; naming one
#: is refused with a sentence rather than filed to fail later.
_LIVE = ("pending", "applied")

#: A chain of proposed subjects longer than this is a loop or a mistake.
_MAX_CHAIN = 64


def proposal(db, proposal_id) -> Optional[Dict[str, Any]]:
    """One proposal row with its payload and applied result decoded."""
    row = db.fetchone(
        "SELECT id, op, status, payload_json, result_json FROM assistant_proposals"
        " WHERE id = ?", (proposal_id,))
    if row is None:
        return None
    result = json.loads(row["result_json"]) if row["result_json"] else None
    if isinstance(result, dict) and "proposed_payload" in result:
        result = result.get("result")
    return {"id": row["id"], "op": row["op"], "status": row["status"],
            "payload": json.loads(row["payload_json"] or "{}"), "result": result}


def require(db, proposal_id: int, op: str, what: str) -> Dict[str, Any]:
    """The proposal ``proposal_id``, which must be a live ``op``."""
    found = proposal(db, proposal_id)
    if found is None or found["op"] != op:
        raise ValidationError(f"Proposal {proposal_id} is not {what}.")
    if found["status"] not in _LIVE:
        raise ValidationError(
            f"Proposal {proposal_id} is {found['status']}, so nothing can be "
            f"built on it.")
    return found


def exam_frame(exam_proposal: Dict[str, Any]) -> Dict[str, Any]:
    """What a proposed exam gives the subjects and files built on it."""
    payload = exam_proposal["payload"]
    levels = [str(level) for level in payload.get("hierarchy_levels") or DEFAULT_LEVELS]
    axes = [str(a.get("name")) for a in payload.get("dimensions") or []
            if isinstance(a, dict) and a.get("name")]
    exam_id = None
    if exam_proposal["status"] == "applied" and isinstance(exam_proposal["result"], dict):
        exam_id = exam_proposal["result"].get("exam_id")
    return {"exam_name": payload.get("exam_name"), "exam_id": exam_id,
            "levels": levels or list(DEFAULT_LEVELS), "axes": axes}


def find_axis(axes: List[str], name: Optional[str]) -> Optional[str]:
    """``name`` as the exam spells it, matched the way the importer matches
    an axis (case and surrounding space aside), or None."""
    wanted = (name or "").strip().lower()
    for axis in axes:
        if axis.strip().lower() == wanted:
            return axis
    return None


def child_level(levels: List[str], parent_level: Optional[str]) -> Optional[str]:
    """``derive_child_level_type``'s rule (#82, #1159) on a list in hand: one
    step below the parent's level, or the parent's own level at the bottom of
    the list or outside it. The same ``next_level``, so the two cannot drift;
    a proposed exam has no subjects yet, so no axis skip applies."""
    from .domains._level_order import next_level

    return next_level(levels, parent_level)


def subject_frame(db, subject_proposal: Dict[str, Any], depth: int = 0) -> Dict[str, Any]:
    """Where a proposed subject sits: its name and level, its exam's name and
    level list, and its axis's name. Walks up a chain of proposed parents."""
    if depth > _MAX_CHAIN:
        raise ValidationError("These proposed subjects form a chain too long to follow.")
    payload = subject_proposal["payload"]
    out = {"name": payload.get("name"), "level_type": payload.get("level_type")}
    if payload.get("parent_proposal_id") is not None:
        parent = require(db, payload["parent_proposal_id"], SUBJECT_CREATE_OP,
                         "a proposed subject")
        above = subject_frame(db, parent, depth + 1)
        out.update(exam_name=above["exam_name"], levels=above["levels"],
                   axis=above["axis"])
        return out
    if payload.get("exam_proposal_id") is not None:
        exam = require(db, payload["exam_proposal_id"], EXAM_CREATE_OP, "a proposed exam")
        frame = exam_frame(exam)
        out.update(exam_name=frame["exam_name"], levels=frame["levels"],
                   axis=payload.get("dimension_name"))
        return out
    exam_id = payload.get("exam_context_id")
    config = db.get_exam_context_config(exam_id) if exam_id is not None else None
    axis = None
    if payload.get("dimension_id") is not None:
        row = db.fetchone("SELECT name FROM exam_dimensions WHERE id = ?"
                          " AND status = 'active'", (payload["dimension_id"],))
        axis = row["name"] if row else None
    out.update(exam_name=config.exam_name if config else None,
               levels=[level.level_name for level in db.get_hierarchy_levels(exam_id)]
               if config else [],
               axis=axis)
    return out


def made(dependency: Any, key: str, what: str) -> int:
    """The id a dependency's apply returned, or a sentence when it has not
    been made (the store applies dependencies first, so this means the
    proposal was filed without naming its dependency)."""
    if isinstance(dependency, dict) and dependency.get(key) is not None:
        return int(dependency[key])
    raise ValidationError(f"The {what} this builds on has not been made yet; accept it first.")


def count_file_subjects(request: Dict[str, Any]) -> int:
    """Subjects a read import request lists, at every depth, every axis."""
    def walk(nodes) -> int:
        total = 0
        for node in nodes or []:
            if isinstance(node, dict):
                total += 1 + walk(node.get("children"))
        return total
    if request.get("declares_dimensions"):
        return sum(walk(axis.get("root_nodes") or axis.get("subjects"))
                   for axis in request.get("dimensions") or [] if isinstance(axis, dict))
    return walk(request.get("root_nodes"))
