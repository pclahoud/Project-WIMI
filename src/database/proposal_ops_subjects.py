"""Subject proposals (#984 Wave 4, design items 3 and 4).

Create, rename, move, add or remove a parent, archive, restore, aliases and
relations, each through the method the tree editor or the deep dive calls:

* ``subject.create`` -- ``create_subject_node``, at the level
  ``derive_child_level_type`` gives (#82, #106) and in the parent's axis.
  Undo archives it (``delete_subject_subtree``): WIMI has no hard delete
  for a subject, so an undone subject waits in the Archived panel.
  **A level the exam's list does not have joins the list** (#1159, owner's
  answer 1 on comment 15411), in the same apply and before the subject,
  placed by ``merge_level_order`` after the parent's level; the card says
  so and the level carries its own mark. Undo removes that level again
  only while no other subject uses it. A repeat of the parent's own
  unlisted level adds nothing (#82's last resort), and a level over 50
  characters is refused, since the list could never hold it.
* ``subject.rename`` -- ``rename_subject``.
* ``subject.move`` -- ``add_edge`` to the new parent as primary, then
  ``remove_edge`` of the old one, re-filing its entries under the new
  parent (#738). An axis is never crossed (cross-dimensional edges are a
  Non-Goal).
* ``subject.add_parent`` (#1162) -- ``add_edge`` to one more parent in the
  same exam and axis, keeping the parents it has: the primary edge is never
  touched, and a top-level subject's first parent becomes its primary, as
  in ``subject.move``. The link is written with NO weight (NULL, which the
  allocator reads as 0%, as on import, #64). Made at once. Entries on the
  subject with no parent chosen start counting under the new parent too,
  and the card says how many (owner, #1162 comment 15405), counting only
  entries whose primary subject this is (owner, on PR #1172). Undo is
  ``remove_edge``.
* **Digest versions (#1170).** ``_node_state`` has two versions, chosen by
  :func:`database.proposal_ops.digest_version`: version 1 (digests stored
  before #1170) saw only how many edges a subject has; version 2 sees
  their values. Each stored digest is compared under its own version.
* ``subject.remove_parent`` (#1162) -- ``remove_edge`` of one non-primary
  link, never the only one, re-filing the entries filed under it to the
  ``entries_to_parent_id`` the card names (the primary remaining parent by
  default, #738). It removes a link, so it asks first (#1117 decision 6).
  Undo puts the link back as non-primary with its weight, anchor and
  source, and re-files only the entries this removal moved.
* ``subject.archive`` / ``subject.restore`` -- ``delete_subject_subtree`` /
  ``restore_subject_delete_batch`` or ``restore_dimension_delete_batch``.
  They store the REQUEST; the card runs the planner, the fingerprint is the
  plan's digest, and the apply re-plans in its own transaction and refuses
  if the digest moved. Undo of an archive is a restore (#37) and nothing
  else.
* ``alias.create`` -- ``create_subject_alias``.
* **Building on a proposal (#1023).** ``subject.create`` may name a
  proposed exam (``exam_proposal_id``, with ``dimension_name`` on an exam
  with axes) or a proposed parent (``parent_proposal_id``) instead of rows
  that exist, and ``alias.create`` a proposed subject
  (``subject_proposal_id``). The level is derived the same way, from the
  proposals' own levels (:mod:`database.proposal_ops_pending`). The apply is
  the same ``create_subject_node`` / ``create_subject_alias``; only where
  the ids come from differs.
* ``relation.create`` -- ``create_subject_relation`` with ``origin='user'``
  and the reason the student confirmed (#14 decision 2, #60): no new origin
  value, because m019's CHECK allows only ``user`` and ``extracted`` and
  ``UNCONFIRMED_IS_HIDDEN`` keys on ``extracted``.

  A pair the student marked *Never related* (an m027 ``not_related`` row,
  #1007 Wave 1) is refused at both points. Filing raises with a sentence
  for the model. A rejection recorded after filing enters the fingerprint,
  so accepting marks the proposal out of date, and the card offers Reject
  only (``target_gone``, which the cards and ``apply_proposals`` already
  read as "cannot be accepted"). The lookup is ``is_relation_rejected``,
  the same canonical pairing m027's writer keys with, asked with no entry:
  a ``misread`` rejection belongs to one entry's text, and an assistant's
  proposal has none.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from .exceptions import ValidationError
from .proposal_ops import Op, digest, digest_version
from . import proposal_ops_pending as pending
from .proposal_ops_content import field, int_value, subject_row, text_value
from .domains._level_order import LEVEL_NAME_MAX_LENGTH, level_key, merge_level_order


def _exam_name(db, exam_id):
    config = db.get_exam_context_config(exam_id) if exam_id is not None else None
    return config.exam_name if config else None


def _require_subject(db, payload, key="subject_id", label="subject"):
    sid = int_value(payload, key, key)
    row = subject_row(db, sid)
    if row is None:
        raise ValidationError(f"There is no active {label} {sid}.")
    return row


def _exam_id_of(db, row):
    found = db.fetchone("SELECT id FROM exam_contexts WHERE exam_name = ? AND user_id = ?",
                        (row["exam_context"], db.user_id))
    return found["id"] if found else None


def _node_state(db, sid):
    """A subject's row, every edge into or out of it, and its tag count.

    Two versions (#1170). Version 1 took ``tuple()`` over the dicts
    ``fetchall`` returns, which is the column NAMES: it saw how many edges
    there were and nothing about them, so a primary flag or a weight that
    moved left it unchanged. It is kept exactly as it was, because digests
    taken with it are stored in ``assistant_proposals`` and are still
    compared with it (:func:`database.proposal_ops.state_matches`).
    Version 2 digests each edge's values."""
    row = subject_row(db, sid, active=False)
    if digest_version() >= 2:
        edges = [[r["id"], r["parent_id"], r["child_id"], r["is_primary"],
                  r["relative_weight"], r["is_anchor"], r["weight_source"]]
                 for r in db.fetchall(
                     "SELECT id, parent_id, child_id, is_primary, relative_weight,"
                     " is_anchor, weight_source FROM subject_edges"
                     " WHERE child_id = ? OR parent_id = ? ORDER BY id", (sid, sid))]
        tagged = db.fetchone("SELECT COUNT(*) AS n FROM entry_subject_mappings"
                             " WHERE subject_node_id = ?", (sid,))["n"]
        return digest("subject.v2", dict(row) if row else None, edges, tagged)
    # Version 1, unchanged.
    edges = [tuple(r) for r in db.fetchall(
        "SELECT id, parent_id, is_primary, relative_weight FROM subject_edges"
        " WHERE child_id = ? OR parent_id = ? ORDER BY id", (sid, sid))]
    tagged = db.fetchone("SELECT COUNT(*) AS n FROM entry_subject_mappings"
                         " WHERE subject_node_id = ?", (sid,))["n"]
    return digest("subject", dict(row) if row else None, edges, tagged)


# -- subject.create -----------------------------------------------------------

#: The three ways to say where a new subject goes; exactly one is given.
_PLACES = ("exam_context_id", "exam_proposal_id", "parent_proposal_id")

PLACE_REFUSAL = (
    "Say where the subject goes with exactly one of: exam_context_id, for an "
    "exam that exists (with parent_id for a parent that exists); "
    "exam_proposal_id, for the top of an exam proposed in this batch; or "
    "parent_proposal_id, for a parent proposed in this batch.")


def _given(payload, key):
    return payload.get(key) not in (None, "")


def _create_validate(db, payload):
    places = [k for k in _PLACES if _given(payload, k)]
    if len(places) != 1:
        raise ValidationError(PLACE_REFUSAL)
    if places[0] != "exam_context_id":
        return _create_validate_pending(db, payload, places[0])
    if _given(payload, "dimension_name"):
        raise ValidationError(
            "dimension_name is for an exam proposed in this batch; on an exam "
            "that exists, give dimension_id.")
    exam_id = int_value(payload, "exam_context_id", "exam_context_id")
    exam_name = _exam_name(db, exam_id)
    if exam_name is None:
        raise ValidationError(f"There is no exam {exam_id}.")
    name = (text_value(payload, "name", "A name", required=True, limit=200) or "").strip()
    parent_id = int_value(payload, "parent_id", "parent_id", required=False)
    dimension_id = int_value(payload, "dimension_id", "dimension_id", required=False)
    if parent_id is not None:
        parent = subject_row(db, parent_id)
        if parent is None or parent["exam_context"] != exam_name:
            raise ValidationError(f"There is no active subject {parent_id} in {exam_name}.")
        if dimension_id is not None and parent["dimension_id"] not in (None, dimension_id):
            raise ValidationError(
                "A subject goes in its parent's axis; a link across axes is not "
                "something WIMI keeps.")
        dimension_id = parent["dimension_id"]
    elif dimension_id is not None:
        found = db.fetchone("SELECT id FROM exam_dimensions WHERE id = ? AND exam_id = ?"
                            " AND status = 'active'", (dimension_id, exam_id))
        if found is None:
            raise ValidationError(f"There is no active axis {dimension_id} in {exam_name}.")
    level = (text_value(payload, "level_type", "The level", limit=200) or "").strip()
    if not level:
        level = db.derive_child_level_type(exam_id, parent_id) or "System"
    if len(level) > LEVEL_NAME_MAX_LENGTH:
        # It could never join the list (#1159: subject_nodes.level_type is
        # VARCHAR(50), and the list refuses longer names).
        raise ValidationError(
            f'The level "{level}" is {len(level)} characters long; a level name can '
            f'be at most {LEVEL_NAME_MAX_LENGTH}.')
    listed = next((n for n in _level_names(db, exam_id)
                   if level_key(n) == level_key(level)), None)
    return {"exam_context_id": exam_id, "name": name, "parent_id": parent_id,
            "dimension_id": dimension_id, "level_type": listed or level}


def _level_names(db, exam_id):
    return [lvl.level_name for lvl in db.get_hierarchy_levels(exam_id)]


def _level_to_add(db, payload) -> Optional[Dict[str, Any]]:
    """Where a new subject's level joins the exam's list (#1159, owner's
    answer 1 on comment 15411: "Add it to the list"), or None.

    None when the list has the level, or when the level is the parent's own
    (a repeat: #82's last resort under an unlisted parent level, which adds
    nothing a list could order). Otherwise ``merge_level_order`` places it
    with the one pair (parent's level, new level) as evidence; with no
    parent it goes at the end. Returns ``{"name", "after", "before",
    "order"}``, ``order`` being the whole list as it will read.
    """
    exam_id = payload.get("exam_context_id")
    if exam_id is None:
        return None
    level = payload["level_type"]
    names = _level_names(db, exam_id)
    if any(level_key(n) == level_key(level) for n in names):
        return None
    parent = subject_row(db, payload["parent_id"]) if payload.get("parent_id") else None
    parent_level = parent["level_type"] if parent else None
    if parent_level and level_key(parent_level) == level_key(level):
        return None
    pairs = [(parent_level, level)] if parent_level else []
    merged = merge_level_order(names, pairs, [level], [level])
    if not merged["added"]:
        return None
    added = merged["added"][0]
    return {"name": added["name"], "after": added["after"], "before": added["before"],
            "order": merged["order"]}


def _create_validate_pending(db, payload, place):
    name = (text_value(payload, "name", "A name", required=True, limit=200) or "").strip()
    level = text_value(payload, "level_type", "The level", limit=100)
    for key in ("parent_id", "dimension_id"):
        if _given(payload, key):
            raise ValidationError(
                f"{key} names a row that exists; a subject built on a proposal "
                f"takes its place from that proposal.")
    if place == "exam_proposal_id":
        exam_pid = int_value(payload, "exam_proposal_id", "exam_proposal_id")
        frame = pending.exam_frame(pending.require(
            db, exam_pid, pending.EXAM_CREATE_OP, "a proposed exam"))
        wanted = text_value(payload, "dimension_name", "dimension_name", limit=200)
        axis = None
        if frame["axes"]:
            axis = pending.find_axis(frame["axes"], wanted)
            if axis is None:
                raise ValidationError(
                    "The proposed exam has axes, so name the one this subject "
                    "goes in with dimension_name: " + ", ".join(frame["axes"]) + ".")
        elif wanted:
            raise ValidationError("The proposed exam has no axes, so leave dimension_name out.")
        return {"exam_proposal_id": exam_pid, "name": name, "dimension_name": axis,
                "level_type": (level or frame["levels"][0]).strip()}
    if _given(payload, "dimension_name"):
        raise ValidationError(
            "A subject goes in its parent's axis, so leave dimension_name out.")
    parent_pid = int_value(payload, "parent_proposal_id", "parent_proposal_id")
    parent = pending.subject_frame(db, pending.require(
        db, parent_pid, pending.SUBJECT_CREATE_OP, "a proposed subject"))
    level = level or pending.child_level(parent["levels"], parent["level_type"]) or "System"
    return {"parent_proposal_id": parent_pid, "name": name, "level_type": level.strip()}


def _create_describe_pending(db, payload):
    if payload.get("exam_proposal_id") is not None:
        frame = pending.exam_frame(pending.proposal(db, payload["exam_proposal_id"]))
        where = f"at the top of {frame['exam_name']}, the exam this batch also proposes"
        axis = payload.get("dimension_name")
    else:
        parent = pending.subject_frame(db, pending.proposal(db, payload["parent_proposal_id"]))
        where = f"under {parent['name']}, which this batch also proposes"
        axis = parent.get("axis")
    return {"sentence": f"Add the subject {payload['name']} {where}.", "fields": [
        field("name", "Name", payload["name"], editable=True),
        field("level_type", "Level", payload["level_type"], editable=True),
        field("where", "Where", where),
        field("axis", "Axis", axis),
        field("weight", "Weight", "0% until you set one (WIMI never shares out a remainder by itself)."),
    ]}


def _create_describe(db, payload):
    if payload.get("exam_context_id") is None:
        return _create_describe_pending(db, payload)
    parent = subject_row(db, payload["parent_id"], active=False) if payload.get("parent_id") else None
    where = f"under {parent['name']}" if parent else "at the top of the tree"
    axis = None
    if payload.get("dimension_id"):
        row = db.fetchone("SELECT name FROM exam_dimensions WHERE id = ? AND status = 'active'",
                          (payload["dimension_id"],))
        axis = row["name"] if row else None
    fields = [
        field("name", "Name", payload["name"], editable=True),
        field("level_type", "Level", payload["level_type"], editable=True),
        field("where", "Where", where),
        field("axis", "Axis", axis),
        field("weight", "Weight", "0% until you set one (WIMI never shares out a remainder by itself)."),
    ]
    adding = _level_to_add(db, payload)
    if adding is not None:
        exam = _exam_name(db, payload["exam_context_id"])
        place = (f"after {adding['after']}" if adding["after"]
                 else f"before {adding['before']}" if adding["before"]
                 else "as its only level")
        fields.append(field("level_added", "Level list",
                            f"Also adds the level {adding['name']} to {exam}'s list, {place}."))
    return {"sentence": f"Add the subject {payload['name']} {where}.", "fields": fields}


def _create_fingerprint(db, payload):
    if payload.get("exam_context_id") is None:
        # Nothing it reads exists until its dependency is accepted, and the
        # store refuses it while that is undecided; the proposal itself is
        # the state.
        return digest("subject.create.pending", payload.get("exam_proposal_id"),
                      payload.get("parent_proposal_id"), payload["name"])
    parent = payload.get("parent_id")
    clash = db.fetchone(
        "SELECT COUNT(*) AS n FROM subject_nodes WHERE exam_context = ? AND name = ?"
        " AND status = 'active'", (_exam_name(db, payload["exam_context_id"]), payload["name"]))["n"]
    base = ("subject.create", _node_state(db, parent) if parent else None, clash)
    if _level_to_add(db, payload) is None:
        return digest(*base)
    # #1159: the list it adds the level to is part of what it reads. Only
    # then, so a create at a listed level digests as it always has.
    return digest(*base, _level_names(db, payload["exam_context_id"]))


def _create_apply_pending(db, payload, dependency):
    if payload.get("exam_proposal_id") is not None:
        exam_id = pending.made(dependency, "exam_id", "exam")
        exam_name = _exam_name(db, exam_id)
        dimension_id = None
        if payload.get("dimension_name"):
            row = db.fetchone(
                "SELECT id FROM exam_dimensions WHERE exam_id = ? AND status = 'active'"
                " AND LOWER(TRIM(name)) = LOWER(TRIM(?))", (exam_id, payload["dimension_name"]))
            if row is None:
                raise ValidationError(
                    f"{exam_name} has no axis called {payload['dimension_name']} now.")
            dimension_id = row["id"]
        parent_id = None
    else:
        parent_id = pending.made(dependency, "subject_id", "parent subject")
        parent = subject_row(db, parent_id)
        if parent is None:
            raise ValidationError("The parent subject it goes under is no longer there.")
        exam_name, dimension_id = parent["exam_context"], parent["dimension_id"]
    node = db.create_subject_node(
        exam_context=exam_name, name=payload["name"], level_type=payload["level_type"],
        parent_id=parent_id, exam_weight_low=0, exam_weight_high=0, sort_order=1,
        dimension_id=dimension_id)
    return {"subject_id": node.id}


def _create_apply(db, payload, dependency):
    if payload.get("exam_context_id") is None:
        return _create_apply_pending(db, payload, dependency)
    added_level = None
    adding = _level_to_add(db, payload)
    if adding is not None:
        # The level first, through the list's one writer (#1159 Wave 0).
        ids = {level_key(lvl.level_name): lvl.id
               for lvl in db.get_hierarchy_levels(payload["exam_context_id"])}
        done = db.sync_hierarchy_levels(payload["exam_context_id"], [
            {"id": ids.get(level_key(n)), "name": n} for n in adding["order"]])
        added_level = {"id": done["added"][0]["id"], "name": done["added"][0]["name"]}
    node = db.create_subject_node(
        exam_context=_exam_name(db, payload["exam_context_id"]),
        name=payload["name"],
        level_type=payload["level_type"],
        parent_id=payload.get("parent_id"),
        exam_weight_low=0,
        exam_weight_high=0,
        sort_order=1,
        dimension_id=payload.get("dimension_id"),
    )
    if added_level is None:
        return {"subject_id": node.id}
    return {"subject_id": node.id, "added_level": added_level}


def _created_state(db, payload, result):
    return _node_state(db, result["subject_id"])


def _create_inverse(db, _before, result):
    db.delete_subject_subtree(result["subject_id"])
    notes = ["The subject it added is in the tree editor's Archived "
             "subjects panel, because WIMI never deletes a subject outright."]
    added = result.get("added_level")
    level = db.get_hierarchy_level_definition(added["id"]) if added else None
    if level is not None:
        # #1159 (owner's answer 1): the level it added goes too, but only
        # while no other subject uses it. The undone subject, archived now,
        # keeps the name.
        exam = db.fetchone("SELECT exam_name FROM exam_contexts WHERE id = ?",
                           (level.exam_context_id,))
        others = db.fetchone(
            "SELECT COUNT(*) AS n FROM subject_nodes WHERE exam_context = ?"
            " AND level_type = ? AND id != ?",
            (exam["exam_name"], level.level_name, result["subject_id"]))["n"]
        if others or len(db.get_hierarchy_levels(level.exam_context_id)) <= 1:
            notes.append(f"The level {level.level_name} it added stays in the list, "
                         f"because other subjects use it now.")
        else:
            db.remove_hierarchy_level(level.id, None,
                                      leave_subject_ids=[result["subject_id"]])
    return {"notes": notes}


def _create_marks(db, payload, result):
    marks = [("subject", result["subject_id"], None)]
    if result.get("added_level"):
        marks.append(("hierarchy_level", result["added_level"]["id"], None))
    return marks


# -- subject.rename -----------------------------------------------------------

def _rename_validate(db, payload):
    row = _require_subject(db, payload)
    name = (text_value(payload, "name", "A name", required=True, limit=200) or "").strip()
    if name == row["name"]:
        raise ValidationError("That is already the subject's name.")
    return {"subject_id": row["id"], "name": name}


def _rename_describe(db, payload):
    row = subject_row(db, payload["subject_id"], active=False)
    return {"sentence": f"Rename {row['name']}.", "fields": [
        field("now", "Name now", row["name"]),
        field("name", "New name", payload["name"], editable=True)]}


def _rename_fingerprint(db, payload):
    row = subject_row(db, payload["subject_id"], active=False)
    return digest("subject.name", payload["subject_id"],
                  (row["name"], row["status"]) if row else None)


def _rename_capture(db, payload):
    return {"name": subject_row(db, payload["subject_id"], active=False)["name"]}


def _rename_apply(db, payload, _dependency):
    db.rename_subject(payload["subject_id"], payload["name"])
    return {"subject_id": payload["subject_id"]}


def _rename_inverse(db, before, result):
    db.rename_subject(result["subject_id"], before["name"])


# -- subject.move -------------------------------------------------------------

def _move_validate(db, payload):
    row = _require_subject(db, payload)
    new_parent = _require_subject(db, payload, "new_parent_id", "parent")
    if new_parent["exam_context"] != row["exam_context"]:
        raise ValidationError("A subject can only move within its own exam.")
    if new_parent["dimension_id"] != row["dimension_id"]:
        raise ValidationError(
            "That parent is in another axis, and WIMI does not link subjects "
            "across axes.")
    edges = db.get_edges_for_child(row["id"])
    if any(e["parent_id"] == new_parent["id"] for e in edges):
        raise ValidationError(f"{row['name']} is already under {new_parent['name']}.")
    from_parent = int_value(payload, "from_parent_id", "from_parent_id", required=False)
    if from_parent is None and edges:
        from_parent = edges[0]["parent_id"]
    if from_parent is not None and not any(e["parent_id"] == from_parent for e in edges):
        raise ValidationError(f"{row['name']} is not under subject {from_parent}.")
    if db._would_create_cycle(new_parent["id"], row["id"]):
        raise ValidationError(
            f"{new_parent['name']} is inside {row['name']}, so it cannot be its parent.")
    return {"subject_id": row["id"], "new_parent_id": new_parent["id"],
            "from_parent_id": from_parent}


def _move_describe(db, payload):
    row = subject_row(db, payload["subject_id"], active=False)
    new = subject_row(db, payload["new_parent_id"], active=False)
    old = subject_row(db, payload["from_parent_id"], active=False) if payload.get("from_parent_id") else None
    pinned = 0
    if old:
        pinned = db.fetchone(
            "SELECT COUNT(*) AS n FROM entry_subject_mappings WHERE subject_node_id = ?"
            " AND primary_parent_id = ?", (row["id"], old["id"]))["n"]
    return {"sentence": f"Move {row['name']} to {new['name']}.", "fields": [
        field("from", "From", old["name"] if old else "the top of the tree"),
        field("to", "To", new["name"]),
        field("entries", "Entries filed under the old parent, moved with it",
              pinned, kind="number"),
    ]}


def _move_fingerprint(db, payload):
    return digest("subject.move", _node_state(db, payload["subject_id"]),
                  _node_state(db, payload["new_parent_id"]))


def _old_edge(db, payload):
    if payload.get("from_parent_id") is None:
        return None
    row = db.fetchone("SELECT * FROM subject_edges WHERE parent_id = ? AND child_id = ?",
                      (payload["from_parent_id"], payload["subject_id"]))
    return dict(row) if row else None


def _primary_parent(db, subject_id):
    row = db.fetchone("SELECT parent_id FROM subject_edges WHERE child_id = ?"
                      " AND is_primary = 1", (subject_id,))
    return row["parent_id"] if row else None


def _move_capture(db, payload):
    return {"old_edge": _old_edge(db, payload),
            "primary_parent_id": _primary_parent(db, payload["subject_id"])}


def _move_apply(db, payload, _dependency):
    # The new edge takes the old edge's place, primary or not: moving a
    # subject off a SECONDARY parent must not demote its primary one. A
    # subject with no old edge (a top-level one) gets a primary parent.
    old = _old_edge(db, payload)
    is_primary = True if old is None else bool(old["is_primary"])
    edge = db.add_edge(payload["new_parent_id"], payload["subject_id"],
                       is_primary=is_primary)
    if old is not None:
        db.remove_edge(old["id"], repin_to_parent_id=payload["new_parent_id"])
    return {"subject_id": payload["subject_id"], "new_edge_id": edge.id}


def _move_state(db, payload, result):
    return _node_state(db, result["subject_id"])


def _move_inverse(db, before, result):
    old = before.get("old_edge")
    if old is not None:
        from .proposal_ops_weights import restore_edge_weight
        restored = db.add_edge(old["parent_id"], old["child_id"],
                               is_primary=bool(old["is_primary"]))
        if old.get("relative_weight") is not None:
            restore_edge_weight(db, restored.id, old, "Undo of an assistant's move")
        db.remove_edge(result["new_edge_id"], repin_to_parent_id=old["parent_id"])
    else:
        db.remove_edge(result["new_edge_id"])
    primary = before.get("primary_parent_id")
    if primary is not None and db.fetchone(
            "SELECT 1 FROM subject_edges WHERE parent_id = ? AND child_id = ?",
            (primary, result["subject_id"])):
        db.set_primary_parent(result["subject_id"], primary)


# -- subject.add_parent (#1162) -------------------------------------------------

#: What a new parent link's weight is, said on the card and nowhere priced
#: in: NULL, which the allocator reads as 0% (#64's "0% as on import").
NO_WEIGHT_YET = "None yet (counts as 0%). Set one in the tree editor if you want one."


def _parent_names(db, subject_id):
    """The subject's active parents' names, primary first."""
    return [e["parent_name"] for e in db.get_edges_for_child(subject_id)]


def _add_parent_validate(db, payload):
    row = _require_subject(db, payload)
    parent = _require_subject(db, payload, "parent_id", "parent")
    if parent["exam_context"] != row["exam_context"]:
        raise ValidationError("A subject can only have parents in its own exam.")
    if parent["dimension_id"] != row["dimension_id"]:
        raise ValidationError(
            "That parent is in another axis, and WIMI does not link subjects "
            "across axes.")
    if parent["id"] == row["id"]:
        raise ValidationError("A subject cannot be its own parent.")
    if db.fetchone("SELECT 1 FROM subject_edges WHERE parent_id = ? AND child_id = ?",
                   (parent["id"], row["id"])):
        raise ValidationError(f"{row['name']} is already under {parent['name']}.")
    if db._would_create_cycle(parent["id"], row["id"]):
        raise ValidationError(
            f"{parent['name']} is inside {row['name']}, so it cannot be its parent.")
    return {"subject_id": row["id"], "parent_id": parent["id"]}


def _unfiled_entries(db, subject_id):
    """Entries whose PRIMARY subject this is, with no parent chosen: they
    roll up through every parent (``_base.py``'s NULL branch), so a new
    parent gains them (#1162, the owner's "Leave them, say how many").
    Primary tags only (owner, on PR #1172): counting is primary-only
    (#13), so a secondary tag shifts no total and is not counted here."""
    return db.fetchone(
        "SELECT COUNT(DISTINCT question_entry_id) AS n FROM entry_subject_mappings"
        " WHERE subject_node_id = ? AND mapping_type = 'primary'"
        " AND primary_parent_id IS NULL",
        (subject_id,))["n"]


def _add_parent_describe(db, payload):
    row = subject_row(db, payload["subject_id"], active=False)
    parent = subject_row(db, payload["parent_id"], active=False)
    stays = _parent_names(db, row["id"])
    return {"sentence": f"Also put {row['name']} under {parent['name']}.", "fields": [
        field("stays", "Stays under", ", ".join(stays) or "the top of the tree"),
        field("also", "Also under", parent["name"]),
        field("weight", "Weight under the new parent", NO_WEIGHT_YET),
        field("entries", f"Entries that will also count under {parent['name']}",
              _unfiled_entries(db, row["id"]), kind="number"),
    ]}


def _add_parent_fingerprint(db, payload):
    return digest("subject.add_parent", _node_state(db, payload["subject_id"]),
                  _node_state(db, payload["parent_id"]))


def _add_parent_capture(db, payload):
    return {"had_primary": _primary_parent(db, payload["subject_id"]) is not None}


def _add_parent_apply(db, payload, _dependency):
    # The primary edge is never touched when there is one (#1162 decision
    # 4); a top-level subject's first parent becomes its primary, as in
    # _move_apply. No weight is written: NULL, 'derived', not anchored.
    sid = payload["subject_id"]
    had_primary = _primary_parent(db, sid) is not None
    edge = db.add_edge(payload["parent_id"], sid, is_primary=not had_primary)
    return {"subject_id": sid, "new_edge_id": edge.id, "made_primary": not had_primary}


def _filed_under(db, subject_id, parent_id):
    # Explicit columns: ``fetchall`` returns dicts, and ``tuple(dict)`` is
    # the key names, not the values.
    return [(r["question_entry_id"], r["primary_parent_id"]) for r in db.fetchall(
        "SELECT question_entry_id, primary_parent_id FROM entry_subject_mappings"
        " WHERE subject_node_id = ? AND primary_parent_id = ? ORDER BY question_entry_id",
        (subject_id, parent_id))]


def _add_parent_state(db, payload, result):
    sid = result["subject_id"]
    return digest("subject.add_parent.applied", _node_state(db, sid),
                  _filed_under(db, sid, payload["parent_id"]))


def _add_parent_inverse(db, _before, result):
    # Entries filed under the new parent since go to the primary, through
    # remove_edge's own default (#738).
    db.remove_edge(result["new_edge_id"])


# -- subject.remove_parent (#1162) ----------------------------------------------

def _edge_between(db, parent_id, child_id):
    row = db.fetchone("SELECT * FROM subject_edges WHERE parent_id = ? AND child_id = ?",
                      (parent_id, child_id))
    return dict(row) if row else None


def _remove_parent_validate(db, payload):
    row = _require_subject(db, payload)
    parent_id = int_value(payload, "parent_id", "parent_id")
    edges = db.get_edges_for_child(row["id"])
    edge = next((e for e in edges if e["parent_id"] == parent_id), None)
    if edge is None:
        raise ValidationError(f"{row['name']} is not under subject {parent_id}.")
    if edge["is_primary"]:
        raise ValidationError(
            f"That is {row['name']}'s main parent. Make another parent the main "
            f"one in the tree editor first, or use propose_subject_move.")
    remaining = [e["parent_id"] for e in edges if e["edge_id"] != edge["edge_id"]]
    if not remaining:
        raise ValidationError(
            f"That is {row['name']}'s only parent; use propose_subject_move to move it.")
    target = int_value(payload, "entries_to_parent_id", "entries_to_parent_id",
                       required=False)
    if target is None:
        target = remaining[0]  # primary first: get_edges_for_child's order
    elif target not in remaining:
        raise ValidationError(
            f"Its entries can only move to one of {row['name']}'s other parents.")
    return {"subject_id": row["id"], "parent_id": parent_id,
            "entries_to_parent_id": target}


def _remove_parent_impact(db, payload):
    edge = _edge_between(db, payload["parent_id"], payload["subject_id"])
    return db.get_remove_parent_impact(edge["id"]) if edge else None


def _remove_parent_describe(db, payload):
    row = subject_row(db, payload["subject_id"], active=False)
    parent = subject_row(db, payload["parent_id"], active=False)
    target = subject_row(db, payload["entries_to_parent_id"], active=False)
    edge = _edge_between(db, payload["parent_id"], payload["subject_id"])
    if edge is None:
        raise ValidationError("That parent link is no longer there.")
    impact = db.get_remove_parent_impact(edge["id"])
    stays = [r["parent_name"] for r in impact["remaining_parents"]]
    weight = edge["relative_weight"]
    return {"sentence": f"Take {row['name']} out from under {parent['name']}.", "fields": [
        field("from", "From", parent["name"]),
        field("stays", "Stays under", ", ".join(stays)),
        field("entries", f"Entries filed under {parent['name']}, moved to {target['name']}",
              impact["pinned_entries"], kind="number"),
        field("weight", f"Its weight under {parent['name']}",
              f"{weight:g}%" if weight is not None else "None (counted as 0%)"),
    ]}


def _remove_parent_fingerprint(db, payload):
    sid = payload["subject_id"]
    return digest("subject.remove_parent", _node_state(db, sid),
                  _remove_parent_impact(db, payload))


def _remove_parent_capture(db, payload):
    return {"old_edge": _edge_between(db, payload["parent_id"], payload["subject_id"]),
            "moved_entries": [eid for eid, _ in _filed_under(
                db, payload["subject_id"], payload["parent_id"])]}


def _remove_parent_apply(db, payload, _dependency):
    sid, target = payload["subject_id"], payload["entries_to_parent_id"]
    edge = _edge_between(db, payload["parent_id"], sid)
    if edge is None:
        raise ValidationError("That parent link is no longer there.")
    moved_ids = [eid for eid, _ in _filed_under(db, sid, payload["parent_id"])]
    moved = db.remove_edge(edge["id"], repin_to_parent_id=target)
    return {"subject_id": sid, "removed_parent_id": payload["parent_id"],
            "target_parent_id": target, "moved": moved, "moved_entry_ids": moved_ids}


def _contexts_of(db, subject_id, entry_ids):
    out = []
    for eid in entry_ids:
        found = db.fetchone("SELECT primary_parent_id FROM entry_subject_mappings"
                            " WHERE subject_node_id = ? AND question_entry_id = ?",
                            (subject_id, eid))
        out.append((eid, found["primary_parent_id"] if found else None))
    return out


def _remove_parent_state(db, payload, result):
    sid = result["subject_id"]
    return digest("subject.remove_parent.applied", _node_state(db, sid),
                  _contexts_of(db, sid, result["moved_entry_ids"]))


def _remove_parent_inverse(db, before, result):
    from .proposal_ops_weights import restore_edge_weight
    old = before["old_edge"]
    sid = result["subject_id"]
    # Never primary: a removal of the primary edge is refused at filing.
    restored = db.add_edge(old["parent_id"], sid, is_primary=False)
    reason = "Undo of an assistant's parent removal"
    if old.get("relative_weight") is not None:
        restore_edge_weight(db, restored.id, old, reason)
    else:
        if old.get("is_anchor"):
            db.set_edge_anchor(restored.id, True, reason)
        if old.get("weight_source") and old["weight_source"] != restored.weight_source:
            db.set_edge_weight_source(restored.id, old["weight_source"])
    # Only the entries this removal moved, and only while they are still
    # where it put them.
    for eid, ctx in _contexts_of(db, sid, before.get("moved_entries") or []):
        if ctx == result["target_parent_id"]:
            db.set_entry_primary_parent(eid, sid, old["parent_id"])
    if (old.get("display_order") or 0) != (restored.display_order or 0):
        return {"notes": ["The parent link is back, but its place among that "
                          "parent's children could not be put back; reorder it "
                          "in the tree editor if you want."]}
    return None


# -- subject.archive ----------------------------------------------------------

def _archive_plan(db, payload):
    return db.plan_subject_delete(payload["subject_id"],
                                  promote_children=bool(payload.get("promote_children")))


def _archive_validate(db, payload):
    row = _require_subject(db, payload)
    out = {"subject_id": row["id"],
           "promote_children": bool(payload.get("promote_children"))}
    out["plan_digest"] = payload.get("plan_digest") or digest(_archive_plan(db, out))
    return out


def _archive_describe(db, payload):
    plan = _archive_plan(db, payload)
    row = subject_row(db, payload["subject_id"], active=False)
    archived = [n.get("name") for n in plan.get("archived", [])]
    return {"sentence": f"Archive {row['name']}.", "fields": [
        field("archived", "Subjects archived",
              ", ".join(str(a) for a in archived) or row["name"]),
        field("count", "How many", len(archived) or 1, kind="number"),
        field("entries", "Entry contexts cleared", plan.get("entries_unscoped", 0),
              kind="number"),
        field("undo", "Can it be undone",
              "Yes: from the tree editor's Archived subjects panel, or by undoing this batch."),
    ]}


def _archive_fingerprint(db, payload):
    return digest(_archive_plan(db, payload))


def _archive_apply(db, payload, _dependency):
    # Re-plan inside this transaction and compare: a plan that moved since
    # the student read the card is not the plan they accepted.
    if digest(_archive_plan(db, payload)) != payload["plan_digest"]:
        raise ValidationError(
            "What archiving would do has changed since this was proposed, so "
            "nothing was archived. Ask for it again.")
    result = db.delete_subject_subtree(payload["subject_id"],
                                       promote_children=bool(payload.get("promote_children")))
    return {"batch_id": result["batch_id"],
            "archived": [a["id"] for a in result["archived"]]}


def _archive_state(db, payload, result):
    rows = [dict(subject_row(db, i, active=False) or {}) for i in result["archived"]]
    return digest("archived", rows)


def _archive_inverse(db, _before, result):
    db.restore_subject_delete_batch(result["batch_id"])


# -- subject.restore ----------------------------------------------------------

def _restore_plan(db, payload):
    if payload["kind"] == "dimension":
        return db.plan_dimension_batch_restore(payload["batch_id"])
    return db.plan_batch_restore(payload["batch_id"])


def _restore_validate(db, payload):
    batch_id = text_value(payload, "batch_id", "batch_id", required=True, limit=100)
    kind = payload.get("kind") or "subject"
    if kind not in ("subject", "dimension"):
        raise ValidationError("kind is 'subject' or 'dimension'.")
    out = {"batch_id": batch_id, "kind": kind}
    plan = _restore_plan(db, out)
    if not plan.get("exists", True) or plan.get("blocked"):
        reasons = [b.get("message") for b in plan.get("blocked") or []]
        raise ValidationError(" ".join(r for r in reasons if r)
                              or "That archive cannot be restored.")
    out["plan_digest"] = payload.get("plan_digest") or digest(plan)
    return out


def _restore_describe(db, payload):
    plan = _restore_plan(db, payload)
    if payload["kind"] == "dimension":
        what = f"the axis {plan.get('name') or plan.get('dimension_name') or ''}".strip()
    else:
        what = plan.get("root_node_name") or "an archived subject"
    notes = "; ".join(str(n.get("message", n)) if isinstance(n, dict) else str(n)
                      for n in plan.get("notes") or []) or None
    return {"sentence": f"Restore {what}.", "fields": [
        field("what", "Restores", what),
        field("notes", "WIMI says", notes),
    ]}


def _restore_fingerprint(db, payload):
    return digest(_restore_plan(db, payload))


def _restore_apply(db, payload, _dependency):
    plan = _restore_plan(db, payload)
    if digest(plan) != payload["plan_digest"]:
        raise ValidationError(
            "What restoring would do has changed since this was proposed, so "
            "nothing was restored. Ask for it again.")
    if payload["kind"] == "dimension":
        db.restore_dimension_delete_batch(payload["batch_id"])
        return {"kind": "dimension", "dimension_id": plan.get("dimension_id")}
    db.restore_subject_delete_batch(payload["batch_id"])
    return {"kind": "subject", "root_node_id": plan.get("root_node_id"),
            "promote_children": plan.get("promote_children", False)}


def _restore_state(db, payload, result):
    if result["kind"] == "dimension":
        row = db.fetchone("SELECT status FROM exam_dimensions WHERE id = ?",
                          (result["dimension_id"],))
        return digest("dimension", dict(row) if row else None)
    return _node_state(db, result["root_node_id"])


def _restore_inverse(db, _before, result):
    if result["kind"] == "dimension":
        db.archive_dimension(result["dimension_id"])
    else:
        db.delete_subject_subtree(result["root_node_id"],
                                  promote_children=bool(result.get("promote_children")))


# -- alias.create -------------------------------------------------------------

ALIAS_TYPES = ("alternate_name", "eponym", "acronym", "colloquial")


def _alias_validate(db, payload):
    on_proposal = _given(payload, "subject_proposal_id")
    if on_proposal == _given(payload, "subject_id"):
        raise ValidationError(
            "Name the subject with exactly one of subject_id, for one that "
            "exists, or subject_proposal_id, for one proposed in this batch.")
    name = (text_value(payload, "alias_name", "The alias", required=True, limit=200) or "").strip()
    kind = payload.get("alias_type") or "alternate_name"
    if kind not in ALIAS_TYPES:
        raise ValidationError("alias_type is one of " + ", ".join(ALIAS_TYPES) + ".")
    if on_proposal:
        pid = int_value(payload, "subject_proposal_id", "subject_proposal_id")
        pending.require(db, pid, pending.SUBJECT_CREATE_OP, "a proposed subject")
        return {"subject_proposal_id": pid, "alias_name": name, "alias_type": kind}
    row = _require_subject(db, payload)
    return {"subject_id": row["id"], "alias_name": name, "alias_type": kind}


def _alias_subject_name(db, payload):
    if payload.get("subject_id") is None:
        frame = pending.subject_frame(db, pending.proposal(db, payload["subject_proposal_id"]))
        return f"{frame['name']}, which this batch also proposes"
    return subject_row(db, payload["subject_id"], active=False)["name"]


def _alias_describe(db, payload):
    return {"sentence": f"Add another name for {_alias_subject_name(db, payload)}.", "fields": [
        field("alias_name", "Also called", payload["alias_name"], editable=True),
        field("alias_type", "Kind of name", payload["alias_type"])]}


def _alias_fingerprint(db, payload):
    if payload.get("subject_id") is None:
        return digest("alias.pending", payload["subject_proposal_id"], payload["alias_name"])
    row = subject_row(db, payload["subject_id"], active=False)
    clash = db.fetchone("SELECT COUNT(*) AS n FROM subject_aliases WHERE alias_name = ?"
                        " AND exam_context = ?", (payload["alias_name"],
                                                  row["exam_context"] if row else None))
    return digest("alias", row["status"] if row else None, clash["n"] if clash else 0)


def _alias_apply(db, payload, dependency):
    subject_id = payload.get("subject_id")
    if subject_id is None:
        subject_id = pending.made(dependency, "subject_id", "subject")
    row = subject_row(db, subject_id)
    if row is None:
        raise ValidationError("The subject this names is no longer there.")
    alias = db.create_subject_alias(subject_id, row["exam_context"],
                                    payload["alias_name"], alias_type=payload["alias_type"])
    return {"alias_id": alias.id}


def _alias_state(db, payload, result):
    row = db.fetchone("SELECT * FROM subject_aliases WHERE id = ?", (result["alias_id"],))
    return digest("alias", {k: row[k] for k in row.keys() if k not in ("updated_at", "usage_count")}
                  if row else None)


def _alias_inverse(db, _before, result):
    db.delete_subject_alias(result["alias_id"])


# -- relation.create ----------------------------------------------------------

NEVER_RELATED_REFUSAL = (
    "The student marked {a} and {b} as never related{how}, so WIMI does not "
    "propose this pair again. Check list_relation_rejections before "
    "proposing a relation.")


def _never_related(db, payload) -> bool:
    """Whether the student marked this pair, with this type, *Never
    related*. ``source_entry_id=None``: only the global ``not_related``
    rows apply, never another entry's ``misread``."""
    return db.is_relation_rejected(
        payload["from_subject_id"], payload["to_subject_id"],
        relation_type_id=payload.get("relation_type_id"), source_entry_id=None)


def _never_related_sentence(db, payload) -> str:
    a = subject_row(db, payload["from_subject_id"], active=False)
    b = subject_row(db, payload["to_subject_id"], active=False)
    how = ""
    if payload.get("relation_type_id") is not None:
        how = f" (as {_type_label(db, payload)})"
    return NEVER_RELATED_REFUSAL.format(
        a=a["name"] if a else payload["from_subject_id"],
        b=b["name"] if b else payload["to_subject_id"], how=how)


def _relation_validate(db, payload):
    src = _require_subject(db, payload, "from_subject_id")
    dst = _require_subject(db, payload, "to_subject_id")
    if src["id"] == dst["id"]:
        raise ValidationError("A subject cannot be related to itself.")
    reason = (text_value(payload, "reason", "The reason", limit=2000) or "").strip()
    if not reason:
        raise ValidationError(
            "A relation needs a reason in the student's words; WIMI never "
            "keeps one without it.")
    type_id = int_value(payload, "relation_type_id", "relation_type_id", required=False)
    if type_id is not None:
        types = {t["id"] for t in db.get_relation_types(subject_id=src["id"])}
        if type_id not in types:
            raise ValidationError(f"Relation type {type_id} is not one of this exam's.")
    normalised = {"from_subject_id": src["id"], "to_subject_id": dst["id"],
                  "reason": reason, "relation_type_id": type_id}
    if _never_related(db, normalised):
        raise ValidationError(_never_related_sentence(db, normalised))
    return normalised


def _type_label(db, payload) -> Optional[str]:
    if payload.get("relation_type_id") is None:
        return "No type"
    for t in db.get_relation_types(subject_id=payload["from_subject_id"], include_retired=True):
        if t["id"] == payload["relation_type_id"]:
            return t.get("label") or t.get("forward_label") or str(t["id"])
    return str(payload["relation_type_id"])


def _relation_describe(db, payload):
    a = subject_row(db, payload["from_subject_id"], active=False)
    b = subject_row(db, payload["to_subject_id"], active=False)
    fields = [field("type", "How", _type_label(db, payload)),
              field("reason", "Why, in your words", payload["reason"], editable=True)]
    if _never_related(db, payload):
        # Marked never related after it was filed: it can only be rejected
        # now. The fingerprint refuses an apply regardless of the card.
        return {"sentence": f"Relate {a['name']} to {b['name']}. You have since "
                            f"marked this pair as never related, so it can only "
                            f"be rejected.", "fields": fields, "target_gone": True}
    # The review list's Reject offers the scope on this card (#1007 Wave 1):
    # a plain reject, or Never related, which records m027's not_related.
    return {"sentence": f"Relate {a['name']} to {b['name']}.", "fields": fields,
            "reject_scopes": ["not_related"]}


def _relation_fingerprint(db, payload):
    existing = db.fetchone(
        "SELECT id, origin, confirmed_at FROM subject_relations WHERE from_subject_id = ?"
        " AND to_subject_id = ? AND relation_type_id IS ?"
        " /* includes-unconfirmed: an unconfirmed extraction on this pair is"
        " adopted by the write, so it is part of the state */",
        (payload["from_subject_id"], payload["to_subject_id"], payload["relation_type_id"]))
    parts = [dict(existing) if existing else None,
             _node_state(db, payload["from_subject_id"]),
             _node_state(db, payload["to_subject_id"])]
    if _never_related(db, payload):
        # Appended only when present, so a proposal filed before #1007
        # keeps its fingerprint; a later Never related moves it, and the
        # apply marks the proposal out of date rather than writing it.
        parts.append("never_related")
    return digest("relation", *parts)


def _relation_apply(db, payload, _dependency):
    made = db.create_subject_relation(
        payload["from_subject_id"], payload["to_subject_id"], payload["reason"],
        origin="user", relation_type_id=payload.get("relation_type_id"))
    return {"relation_id": made["id"], "adopted": bool(made.get("adopted_proposal"))}


def _relation_state(db, payload, result):
    row = db.get_subject_relation(result["relation_id"])
    return digest("relation", {k: row.get(k) for k in ("reason", "relation_type_id",
                                                        "strength", "confirmed_at")}
                  if row else None)


def _relation_inverse(db, _before, result):
    if result.get("adopted"):
        # The row existed before the assistant acted: an unconfirmed
        # extraction from one of the student's entries, which the write
        # adopted (#382). Deleting it would destroy that extraction and the
        # suppression it holds elsewhere (#390), and WIMI has no method that
        # returns a relation to unconfirmed -- so undo leaves it, and says so.
        row = db.get_subject_relation(result["relation_id"])
        names = ""
        if row:
            a = subject_row(db, row["from_subject_id"], active=False)
            b = subject_row(db, row["to_subject_id"], active=False)
            if a and b:
                names = f" between {a['name']} and {b['name']}"
        return {"notes": [
            f"The relation{names} was already proposed from one of your "
            f"entries before the assistant asked, so undo left it in place, "
            f"confirmed with the reason you accepted. Remove it from the "
            f"subject's Related Topics if you do not want it."]}
    db.delete_subject_relation(result["relation_id"])
    return None


# -- marks (#1117) -------------------------------------------------------------

def _restore_marks(db, payload, result):
    if result.get("kind") == "dimension":
        return [("dimension", result["dimension_id"], None)] if result.get("dimension_id") else []
    return [("subject", result["root_node_id"], None)] if result.get("root_node_id") else []


def _alias_marks(db, payload, result):
    out = [("subject_alias", result["alias_id"], None)]
    row = db.fetchone("SELECT subject_node_id FROM subject_aliases WHERE id = ?",
                      (result["alias_id"],))
    if row is not None:
        out.append(("subject", row["subject_node_id"], "aliases"))
    return out


OPERATIONS = (
    Op(name="subject.create", target_kind="subject", title="New subject",
       validate=_create_validate, describe=_create_describe,
       fingerprint=_create_fingerprint, capture=lambda db, p: None,
       apply=_create_apply, applied_state=_created_state, inverse=_create_inverse,
       marks=_create_marks),
    Op(name="subject.rename", target_kind="subject", title="Rename a subject",
       validate=_rename_validate, describe=_rename_describe,
       fingerprint=_rename_fingerprint, capture=_rename_capture,
       apply=_rename_apply,
       applied_state=lambda db, p, r: _rename_fingerprint(db, p),
       inverse=_rename_inverse, target_key="subject_id",
       marks=lambda db, p, r: [("subject", r["subject_id"], "name")]),
    Op(name="subject.move", target_kind="subject", title="Move a subject",
       validate=_move_validate, describe=_move_describe,
       fingerprint=_move_fingerprint, capture=_move_capture,
       apply=_move_apply, applied_state=_move_state, inverse=_move_inverse,
       target_key="subject_id",
       # A move removes the old edge (#1117 decision 6), so it asks first.
       marks=lambda db, p, r: [("subject", r["subject_id"], "parent"),
                               ("subject_edge", r["new_edge_id"], None)],
       asks_first=True),
    Op(name="subject.add_parent", target_kind="subject", title="Another parent for a subject",
       validate=_add_parent_validate, describe=_add_parent_describe,
       fingerprint=_add_parent_fingerprint, capture=_add_parent_capture,
       apply=_add_parent_apply, applied_state=_add_parent_state,
       inverse=_add_parent_inverse, target_key="subject_id",
       # Nothing is removed, so it is made at once (#1162 decision 1).
       marks=lambda db, p, r: [("subject", r["subject_id"], "parent"),
                               ("subject_edge", r["new_edge_id"], None)]),
    Op(name="subject.remove_parent", target_kind="subject",
       title="Take a subject out from under a parent",
       validate=_remove_parent_validate, describe=_remove_parent_describe,
       fingerprint=_remove_parent_fingerprint, capture=_remove_parent_capture,
       apply=_remove_parent_apply, applied_state=_remove_parent_state,
       inverse=_remove_parent_inverse, target_key="subject_id",
       # It removes a link, so it asks first (#1162 decision 3, #1117 decision 6).
       marks=lambda db, p, r: [("subject", r["subject_id"], "parent")],
       asks_first=True),
    Op(name="subject.archive", target_kind="subject", title="Archive a subject",
       validate=_archive_validate, describe=_archive_describe,
       fingerprint=_archive_fingerprint, capture=lambda db, p: None,
       apply=_archive_apply, applied_state=_archive_state,
       inverse=_archive_inverse, target_key="subject_id",
       marks=lambda db, p, r: [("subject", p["subject_id"], None)],
       asks_first=True),
    Op(name="subject.restore", target_kind="subject", title="Restore an archive",
       validate=_restore_validate, describe=_restore_describe,
       fingerprint=_restore_fingerprint, capture=lambda db, p: None,
       apply=_restore_apply, applied_state=_restore_state,
       inverse=_restore_inverse, marks=_restore_marks),
    Op(name="alias.create", target_kind="subject", title="Another name for a subject",
       validate=_alias_validate, describe=_alias_describe,
       fingerprint=_alias_fingerprint, capture=lambda db, p: None,
       apply=_alias_apply, applied_state=_alias_state, inverse=_alias_inverse,
       target_key="subject_id", marks=_alias_marks),
    Op(name="relation.create", target_kind="relation", title="Related topics",
       validate=_relation_validate, describe=_relation_describe,
       fingerprint=_relation_fingerprint, capture=lambda db, p: None,
       apply=_relation_apply, applied_state=_relation_state,
       inverse=_relation_inverse,
       marks=lambda db, p, r: [("relation", r["relation_id"], None)]),
)
