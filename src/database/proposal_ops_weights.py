"""Weight proposals (#984 Wave 4, design items 5 and 6; #64, #447).

* ``weight.set`` -- ``set_explicit_edge_weight``: the weight a student
  types, on one parent-child edge, anchored. Siblings are never touched.
* ``weight.range`` -- ``set_subject_weight_range``: a subject's published
  band, a percentage of the whole exam.
* ``weight.rebalance`` -- ``rebalance_sibling_edge_weights``, the one
  operation that redistributes, and only when asked (#447). Refused on a
  top-level subject, as the weight panel's button is.
* ``weight.batch`` -- several ``weight.set`` and ``weight.range`` items as
  ONE proposal, built while the assistant and the student talk a document
  through (owner's answer 19). One invalid item refuses the whole batch;
  accepting applies every item or none. The card shows each axis's and
  each parent's coverage band with the import planner's own function
  (``SubjectImportMixin._import_weight_coverage``), and an axis whose band
  does not span 100% carries the import's own sentence. **Nothing is ever
  rescaled** (#64): coverage is surfaced, never corrected.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .exceptions import ValidationError
from .proposal_ops import Op, digest
from .proposal_ops_content import field, int_value, number_value, subject_row

MAX_BATCH_ITEMS = 200


def _edge(db, edge_id):
    row = db.fetchone(
        "SELECT se.*, p.name AS parent_name, c.name AS child_name,"
        " p.status AS parent_status, c.status AS child_status,"
        " c.dimension_id AS dimension_id, c.exam_context AS exam_context"
        " FROM subject_edges se JOIN subject_nodes p ON p.id = se.parent_id"
        " JOIN subject_nodes c ON c.id = se.child_id WHERE se.id = ?", (edge_id,))
    if row is None or row["parent_status"] != "active" or row["child_status"] != "active":
        return None
    return row


def _edge_state(db, edge_id):
    row = db.fetchone("SELECT relative_weight, is_anchor, weight_source FROM"
                      " subject_edges WHERE id = ?", (edge_id,))
    return dict(row) if row else None


def _pct(value) -> str:
    return "empty (0%)" if value is None else f"{float(value):g}%"


# -- weight.set ---------------------------------------------------------------

def _resolve_edge_id(db, payload) -> int:
    edge_id = int_value(payload, "edge_id", "edge_id", required=False)
    if edge_id is not None:
        return edge_id
    child = int_value(payload, "subject_id", "subject_id")
    parent = int_value(payload, "parent_id", "parent_id", required=False)
    edges = db.get_edges_for_child(child)
    if not edges:
        raise ValidationError(
            f"Subject {child} is at the top of its tree, so its weight is a "
            f"range of the exam: propose a weight range instead.")
    if parent is None:
        if len(edges) > 1:
            raise ValidationError(
                "That subject has several parents; say which one the weight is under.")
        return edges[0]["edge_id"]
    for e in edges:
        if e["parent_id"] == parent:
            return e["edge_id"]
    raise ValidationError(f"Subject {child} is not under subject {parent}.")


def _set_validate(db, payload):
    edge_id = _resolve_edge_id(db, payload)
    if _edge(db, edge_id) is None:
        raise ValidationError(f"There is no weight {edge_id} between two active subjects.")
    unit = (payload.get("unit") or "%").strip()
    if unit not in ("%", "Q"):
        raise ValidationError("unit is '%' or 'Q' (questions).")
    value = number_value(payload, "value", "The weight")
    if unit == "%" and not (0 <= value <= 100):
        raise ValidationError("A weight is a percentage, from 0 to 100.")
    if unit == "Q":
        if value < 0:
            raise ValidationError("A question count cannot be negative.")
        budget = db._parent_q_typical(_edge(db, edge_id)["parent_id"])
        if not budget:
            raise ValidationError(
                "This exam has no length, so a weight cannot be given in "
                "questions. Give a percentage instead.")
        if value / float(budget) * 100.0 > 100:
            raise ValidationError(
                f"{value:g} questions is more than this subject's parent holds "
                f"({budget} questions), so it cannot be its weight.")
    return {"edge_id": edge_id, "value": value, "unit": unit}


def _set_line(db, payload) -> str:
    row = _edge(db, payload["edge_id"])
    unit = "%" if payload["unit"] == "%" else " questions"
    return (f"{row['child_name']} under {row['parent_name']}: "
            f"{_pct(row['relative_weight'])} now, {payload['value']:g}{unit} proposed")


def _set_describe(db, payload):
    row = _edge(db, payload["edge_id"])
    return {"sentence": f"Set the weight of {row['child_name']} under {row['parent_name']}.",
            "fields": [
                field("now", "Weight now", _pct(row["relative_weight"])),
                field("value", "Proposed" + (" (questions)" if payload["unit"] == "Q" else " (%)"),
                      payload["value"], kind="number", editable=True),
                field("siblings", "Its siblings", "Unchanged. Rebalance siblings, in the "
                      "weight panel, shares out a remainder only when you ask."),
                field("coverage", f"{row['parent_name']}'s children would total",
                      _parent_band_line(db, row["parent_id"], {payload["edge_id"]: payload})),
            ]}


def _set_fingerprint(db, payload):
    return digest("edge", payload["edge_id"], _edge_state(db, payload["edge_id"]))


def _set_capture(db, payload):
    return _edge_state(db, payload["edge_id"])


def _set_apply(db, payload, _dependency):
    result = db.set_explicit_edge_weight(payload["edge_id"], payload["value"],
                                         payload["unit"], "Accepted from an assistant")
    return {"edge_id": payload["edge_id"],
            "applied_relative_weight": result["applied_relative_weight"]}


def _set_state(db, payload, result):
    return digest("edge", payload["edge_id"], _edge_state(db, payload["edge_id"]))


def restore_edge_weight(db, edge_id, before, reason) -> Optional[str]:
    """Put one edge's weight, anchor and source back to ``before``
    ({relative_weight, is_anchor, weight_source}), through the weight
    editor's own writer, which also writes the ``subject_nodes`` copy the
    legacy reads use -- so an undo never leaves the edge and the node
    disagreeing (#984 T4.0). Returns a note when an empty weight could only
    be put back as 0%."""
    note = None
    old = before.get("relative_weight")
    if old is None:
        old = 0.0
        note = "was empty before and is back to 0%"
    db.set_explicit_edge_weight(edge_id, float(old), "%", reason)
    db.set_edge_anchor(edge_id, bool(before.get("is_anchor")), reason)
    if before.get("weight_source"):
        db.set_edge_weight_source(edge_id, before["weight_source"])
    return note


def _set_inverse(db, before, result):
    note = restore_edge_weight(db, result["edge_id"], before,
                               "Undo of an assistant's weight")
    return {"notes": ["A weight that was empty before is back to 0%."]} if note else None


# -- weight.range -------------------------------------------------------------

def _range_validate(db, payload):
    sid = int_value(payload, "subject_id", "subject_id")
    if subject_row(db, sid) is None:
        raise ValidationError(f"There is no active subject {sid}.")
    low = number_value(payload, "low", "The low end")
    high = number_value(payload, "high", "The high end", required=False)
    high = low if high is None else high
    for value in (low, high):
        if not 0 <= value <= 100:
            raise ValidationError("A weight is a percentage of the exam, from 0 to 100.")
    if low > high:
        raise ValidationError("The low end of a range cannot be above its high end.")
    return {"subject_id": sid, "low": low, "high": high}


def _band(low, high) -> str:
    if low is None and high is None:
        return "none"
    low = low or 0
    high = low if high is None else high
    return f"{low:g}%" if low == high else f"{low:g}–{high:g}%"


def _range_describe(db, payload):
    row = subject_row(db, payload["subject_id"], active=False)
    fields = [
        field("now", "Range now", _band(row["exam_weight_low"], row["exam_weight_high"])),
        field("low", "Proposed low (% of the exam)", payload["low"], kind="number", editable=True),
        field("high", "Proposed high (% of the exam)", payload["high"], kind="number",
              editable=True),
    ]
    if not db.get_edges_for_child(row["id"]):
        line, warning = _axis_band(db, row["dimension_id"], row["exam_context"],
                                   {row["id"]: payload})
        fields.append(field("coverage", "Top-level subjects would total", line))
        if warning:
            fields.append(field("coverage_warning", "WIMI says", warning))
    return {"sentence": f"Set the published weight of {row['name']}.", "fields": fields}


def _range_state(db, payload, _result=None):
    row = subject_row(db, payload["subject_id"], active=False)
    return digest("range", payload["subject_id"],
                  (row["exam_weight_low"], row["exam_weight_high"], row["status"]) if row else None)


def _range_capture(db, payload):
    row = subject_row(db, payload["subject_id"], active=False)
    return {"low": row["exam_weight_low"], "high": row["exam_weight_high"]}


def _range_apply(db, payload, _dependency):
    db.set_subject_weight_range(payload["subject_id"], payload["low"], payload["high"],
                                reason="Accepted from an assistant")
    return {"subject_id": payload["subject_id"]}


def _range_inverse(db, before, result):
    low, high = before.get("low"), before.get("high")
    db.set_subject_weight_range(result["subject_id"], low if low is not None else 0,
                                high if high is not None else (low or 0),
                                reason="Undo of an assistant's weight range")
    if low is None and high is None:
        # set_subject_weight_range keeps the old value for None, so an
        # empty range can only come back as 0%; say so (#64: 0 is data).
        row = subject_row(db, result["subject_id"], active=False)
        name = row["name"] if row else "A subject"
        return {"notes": [f"{name} had no published range before; it is back "
                          f"to 0%, not empty."]}
    return None


# -- weight.rebalance ---------------------------------------------------------

ROOT_REFUSAL = "Root nodes have no parent to rebalance under"


def _rebalance_validate(db, payload):
    sid = int_value(payload, "subject_id", "subject_id")
    if subject_row(db, sid) is None:
        raise ValidationError(f"There is no active subject {sid}.")
    edges = db.get_edges_for_child(sid)
    if not edges:
        raise ValidationError(
            f"{ROOT_REFUSAL}: a top-level subject's weight is typed by hand.")
    parent = int_value(payload, "parent_id", "parent_id", required=False)
    if parent is None:
        parent = edges[0]["parent_id"]
    elif not any(e["parent_id"] == parent for e in edges):
        raise ValidationError(f"Subject {sid} is not under subject {parent}.")
    return {"subject_id": sid, "parent_id": parent}


def _siblings(db, parent_id) -> List[Dict[str, Any]]:
    return [dict(r) for r in db.fetchall(
        "SELECT se.id, se.child_id, c.name, se.relative_weight, se.is_anchor,"
        " se.weight_source FROM subject_edges se JOIN subject_nodes c ON c.id ="
        " se.child_id WHERE se.parent_id = ? AND c.status = 'active' ORDER BY se.id",
        (parent_id,))]


def _rebalance_describe(db, payload):
    parent = subject_row(db, payload["parent_id"], active=False)
    sibs = _siblings(db, payload["parent_id"])
    now = "; ".join(f"{s['name']} {_pct(s['relative_weight'])}"
                    + (" (anchored, left as it is)" if s["is_anchor"] else "") for s in sibs)
    return {"sentence": f"Rebalance the subjects under {parent['name']} so they share 100%.",
            "fields": [field("now", "Now", now),
                       field("how", "How", "Weights you typed (anchored) stay as they are; "
                             "the rest share what is left.")]}


def _rebalance_fingerprint(db, payload):
    return digest("siblings", payload["parent_id"], _siblings(db, payload["parent_id"]))


def _rebalance_capture(db, payload):
    return {"siblings": _siblings(db, payload["parent_id"])}


def _rebalance_apply(db, payload, _dependency):
    db.rebalance_sibling_edge_weights(payload["parent_id"],
                                      reason="Accepted from an assistant")
    return {"parent_id": payload["parent_id"]}


def _rebalance_state(db, payload, result):
    return digest("siblings", result["parent_id"], _siblings(db, result["parent_id"]))


def _rebalance_inverse(db, before, result):
    now = {s["id"]: s for s in _siblings(db, result["parent_id"])}
    notes = []
    for old in before.get("siblings") or []:
        cur = now.get(old["id"])
        if cur is None or (cur["relative_weight"], cur["weight_source"]) == (
                old["relative_weight"], old["weight_source"]):
            continue
        note = restore_edge_weight(db, old["id"], old,
                                   "Undo of an assistant's rebalance")
        if note:
            notes.append(f"{old['name']} {note}.")
    return {"notes": notes} if notes else None


# -- coverage bands, with the import planner's own function -------------------

def _records(rows) -> List[Dict[str, Any]]:
    return [{"name": r["name"], "parent_ref": None, "weight_low": r["low"],
             "weight_high": r["high"], "weight_problem": None} for r in rows]


def _axis_band(db, dimension_id, exam_name, overrides) -> tuple:
    """The axis's top-level coverage after ``overrides`` ({subject_id:
    {low, high}}), and the import's sentence when it does not span 100%.
    Coverage is per axis and never summed (#241)."""
    rows = db.fetchall(
        "SELECT sn.id, sn.name, sn.exam_weight_low, sn.exam_weight_high FROM"
        " subject_nodes sn WHERE sn.exam_context = ? AND sn.status = 'active'"
        " AND sn.dimension_id IS ? AND NOT EXISTS (SELECT 1 FROM subject_edges se"
        " JOIN subject_nodes p ON p.id = se.parent_id WHERE se.child_id = sn.id"
        " AND p.status = 'active') ORDER BY sn.id", (exam_name, dimension_id))
    roots = []
    for r in rows:
        o = overrides.get(r["id"])
        roots.append({"name": r["name"],
                      "low": o["low"] if o else r["exam_weight_low"],
                      "high": o["high"] if o else r["exam_weight_high"]})
    records = _records(roots)
    coverage = db._import_weight_coverage(records)
    axis_name = None
    if dimension_id is not None:
        found = db.fetchone("SELECT name FROM exam_dimensions WHERE id = ? AND status = 'active'", (dimension_id,))
        axis_name = found["name"] if found else None
    warnings = db._import_weight_warnings([], coverage, axis_name=axis_name)
    line = (f"{coverage['low']:g}–{coverage['high']:g}% of the exam, over "
            f"{coverage['root_count']} top-level subjects")
    return line, (warnings[0] if warnings else None)


def _parent_band_line(db, parent_id, overrides) -> str:
    """A parent's children's total after ``overrides`` ({edge_id: item}),
    with the same coverage function. Percent items only; a question count
    is converted by the write, so it is shown as given."""
    rows = []
    for s in _siblings(db, parent_id):
        o = overrides.get(s["id"])
        value = s["relative_weight"]
        if o is not None and o.get("unit", "%") == "%":
            value = o["value"]
        rows.append({"name": s["name"], "low": value, "high": value})
    coverage = db._import_weight_coverage(_records(rows))
    return f"{coverage['low']:g}% across {coverage['root_count']} subjects (not rescaled)"


# -- weight.batch -------------------------------------------------------------

ITEM_OPS = {"weight": (_set_validate, _set_apply, _set_capture, _set_state, _set_inverse),
            "range": (_range_validate, _range_apply, _range_capture, _range_state,
                      _range_inverse)}


def _batch_validate(db, payload):
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise ValidationError("A weight batch needs at least one item.")
    if len(items) > MAX_BATCH_ITEMS:
        raise ValidationError(f"A weight batch holds at most {MAX_BATCH_ITEMS} items.")
    out, seen = [], set()
    for number, item in enumerate(items, start=1):
        if not isinstance(item, dict) or item.get("kind") not in ITEM_OPS:
            raise ValidationError(
                f"Item {number} needs a kind, 'weight' (one subject under one "
                f"parent) or 'range' (a published range), so nothing in the "
                f"batch was proposed.")
        try:
            clean = ITEM_OPS[item["kind"]][0](db, item)
        except ValidationError as exc:
            raise ValidationError(
                f"Item {number} cannot be proposed, so nothing in the batch was: {exc}") from None
        key = (item["kind"], clean.get("edge_id") or clean.get("subject_id"))
        if key in seen:
            raise ValidationError(
                f"Item {number} sets a weight the batch already sets, so nothing "
                f"in the batch was proposed.")
        seen.add(key)
        clean["kind"] = item["kind"]
        out.append(clean)
    source = payload.get("source")
    return {"items": out, "source": str(source)[:300] if source else None}


def _batch_describe(db, payload):
    fields = []
    ranges_by_axis: Dict[tuple, Dict[int, Any]] = {}
    weights_by_parent: Dict[int, Dict[int, Any]] = {}
    for number, item in enumerate(payload["items"], start=1):
        if item["kind"] == "weight":
            line = _set_line(db, item)
            parent = _edge(db, item["edge_id"])["parent_id"]
            weights_by_parent.setdefault(parent, {})[item["edge_id"]] = item
        else:
            row = subject_row(db, item["subject_id"], active=False)
            line = (f"{row['name']}: {_band(row['exam_weight_low'], row['exam_weight_high'])}"
                    f" now, {_band(item['low'], item['high'])} proposed")
            if not db.get_edges_for_child(row["id"]):
                ranges_by_axis.setdefault((row["dimension_id"], row["exam_context"]),
                                          {})[row["id"]] = item
        fields.append(field(f"item_{number}", f"Item {number}", line))
    for (dimension_id, exam_name), overrides in ranges_by_axis.items():
        line, warning = _axis_band(db, dimension_id, exam_name, overrides)
        axis = "this exam"
        if dimension_id is not None:
            found = db.fetchone("SELECT name FROM exam_dimensions WHERE id = ? AND status = 'active'", (dimension_id,))
            axis = found["name"] if found else axis
        fields.append(field(f"coverage_axis_{dimension_id}",
                            f"Top-level subjects in {axis} would total", line))
        if warning:
            fields.append(field(f"coverage_warning_{dimension_id}", "WIMI says", warning))
    for parent_id, overrides in weights_by_parent.items():
        parent = subject_row(db, parent_id, active=False)
        fields.append(field(f"coverage_parent_{parent_id}",
                            f"{parent['name']}'s children would total",
                            _parent_band_line(db, parent_id, overrides)))
    if payload.get("source"):
        fields.append(field("source", "From", payload["source"]))
    fields.append(field("all_or_none", "Accepting",
                        "Sets every item above, or none of them. Nothing is rescaled."))
    n = len(payload["items"])
    return {"sentence": f"Set {n} weight{'s' if n != 1 else ''} at once.", "fields": fields}


def _batch_fingerprint(db, payload):
    return digest("weight.batch", [ITEM_OPS[i["kind"]][3](db, i, None) for i in payload["items"]])


def _batch_capture(db, payload):
    return [ITEM_OPS[i["kind"]][2](db, i) for i in payload["items"]]


def _batch_apply(db, payload, _dependency):
    # Every item inside the store's savepoint for this proposal: one item
    # failing rolls back the ones before it.
    return {"kinds": [i["kind"] for i in payload["items"]],
            "results": [ITEM_OPS[i["kind"]][1](db, i, None) for i in payload["items"]]}


def _batch_state(db, payload, result):
    return _batch_fingerprint(db, payload)


def _batch_inverse(db, before, result):
    notes: List[str] = []
    rows = list(zip(result["kinds"], before, result["results"]))
    for kind, snapshot, res in reversed(rows):
        outcome = ITEM_OPS[kind][4](db, snapshot, res)
        if isinstance(outcome, dict):
            notes.extend(outcome.get("notes") or [])
    return {"notes": notes} if notes else None


# -- marks (#1117) -------------------------------------------------------------

def _set_marks(db, payload, result):
    return [("subject_edge", result["edge_id"], "relative_weight")]


def _range_marks(db, payload, result):
    return [("subject", result["subject_id"], "exam_weight")]


def _rebalance_marks(db, payload, result):
    # The parent whose children were shared out: which edges moved depends
    # on the anchors at the time, so the bubble sits on the parent.
    return [("subject", result["parent_id"], "children_weights")]


def _batch_marks(db, payload, result):
    out = []
    for item, res in zip(payload["items"], result["results"]):
        out.extend(_set_marks(db, item, res) if item["kind"] == "weight"
                   else _range_marks(db, item, res))
    return out


OPERATIONS = (
    Op(name="weight.set", target_kind="subject_edge", title="A weight",
       validate=_set_validate, describe=_set_describe, fingerprint=_set_fingerprint,
       capture=_set_capture, apply=_set_apply, applied_state=_set_state,
       inverse=_set_inverse, target_key="edge_id", marks=_set_marks),
    Op(name="weight.range", target_kind="subject", title="A published weight range",
       validate=_range_validate, describe=_range_describe,
       fingerprint=lambda db, p: _range_state(db, p), capture=_range_capture,
       apply=_range_apply, applied_state=_range_state, inverse=_range_inverse,
       target_key="subject_id", marks=_range_marks),
    Op(name="weight.rebalance", target_kind="subject", title="Rebalance siblings",
       validate=_rebalance_validate, describe=_rebalance_describe,
       fingerprint=_rebalance_fingerprint, capture=_rebalance_capture,
       apply=_rebalance_apply, applied_state=_rebalance_state,
       inverse=_rebalance_inverse, target_key="subject_id", marks=_rebalance_marks),
    Op(name="weight.batch", target_kind="subject", title="Several weights at once",
       validate=_batch_validate, describe=_batch_describe,
       fingerprint=_batch_fingerprint, capture=_batch_capture,
       apply=_batch_apply, applied_state=_batch_state, inverse=_batch_inverse,
       marks=_batch_marks),
)
