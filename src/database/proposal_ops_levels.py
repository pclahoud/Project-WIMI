"""An assistant's changes to an exam's level list and its subjects' levels
(#1159 Wave 4, owner's decision 5: "Re-level, add level, and remove level").

Three operations, each through a writer the student's own pages use
(#15, #67: never a second write path):

* ``subject.set_level`` -- ``set_subject_levels``, the one write path for
  ``level_type`` (Wave 0; the tree editor's Level field and Tidy levels use
  it). Made at once. Undo puts each subject's old level back, even one the
  list does not have (``require_listed=False``).
* ``levels.add`` -- ``sync_hierarchy_levels`` with the new names inserted
  where the assistant says (after or before a listed level, or at the end).
  Existing levels never move (decision 4). Made at once: nothing is
  removed and no subject's level changes. Undo removes the added levels
  through ``remove_hierarchy_level``, and is not offered once a subject
  uses one of them (its ``applied_state`` counts them).
* ``levels.remove`` -- ``remove_hierarchy_level``. A removal, so it asks
  first (#1117 decision 6). When subjects use the level the STUDENT chooses
  where they move (decision 6): the card's ``move_to`` choice ships empty,
  even when the assistant suggests one (``suggest_move_to``, shown beside
  it), and ``ready`` refuses Accept until it is answered. Undo re-inserts
  the level at its old place with its flags, then puts back exactly the
  subjects the removal moved (archived ones included), by id -- never by
  name, which would also catch subjects moved there later.

None of them works on a proposed exam: ``exam_context_id`` names one that
exists. Every name is compared case aside, and stored in the list's own
spelling, as everywhere else in #1159.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .domains._level_order import LEVEL_NAME_MAX_LENGTH, level_key, next_level
from .exceptions import ValidationError
from .proposal_ops import Op, digest
from .proposal_ops_content import field, int_value, subject_row, text_value

__all__ = ["OPERATIONS", "MOVE_TO_FIRST", "list_state", "subject_path"]

#: How many subjects one ``subject.set_level`` may change.
MAX_CHANGES = 100
#: How many levels one ``levels.add`` may add.
MAX_NEW_LEVELS = 20

#: ``levels.remove``'s ``ready`` refusal: the student has not chosen.
MOVE_TO_FIRST = "Choose which level its {count} subject{s} move{v} to."


# -- shared --------------------------------------------------------------------

def _exam(db, payload):
    exam_id = int_value(payload, "exam_context_id", "exam_context_id")
    config = db.get_exam_context_config(exam_id)
    if config is None:
        raise ValidationError(f"There is no exam {exam_id}.")
    return exam_id, config.exam_name


def _exam_name(db, exam_id):
    config = db.get_exam_context_config(exam_id)
    return config.exam_name if config else f"exam {exam_id}"


def _levels(db, exam_id):
    return db.get_hierarchy_levels(exam_id)


def list_state(db, exam_id):
    """The exam's list as ``[(id, name, order)]``: what every level
    fingerprint reads."""
    return [(lvl.id, lvl.level_name, lvl.level_order) for lvl in _levels(db, exam_id)]


def _listed(db, exam_id, name) -> Optional[str]:
    """``name`` in the list's spelling, or None when the list lacks it."""
    key = level_key(name)
    return next((lvl.level_name for lvl in _levels(db, exam_id)
                 if level_key(lvl.level_name) == key), None)


def _exam_id_of_name(db, exam_name):
    row = db.fetchone("SELECT id FROM exam_contexts WHERE exam_name = ? AND user_id = ?",
                      (exam_name, db.user_id))
    return row["id"] if row else None


def subject_path(db, subject_id, limit=12) -> str:
    """``Root > ... > Subject`` by primary parents, for a card row."""
    names: List[str] = []
    current, seen = subject_id, set()
    while current is not None and current not in seen and len(names) < limit:
        seen.add(current)
        row = subject_row(db, current, active=False)
        if row is None:
            break
        names.append(row["name"])
        # An archived parent is not an ancestor (#301): the path stops there.
        parent = db.fetchone(
            "SELECT e.parent_id FROM subject_edges e JOIN subject_nodes p"
            " ON p.id = e.parent_id WHERE e.child_id = ? AND e.is_primary = 1"
            " AND p.status = 'active'", (current,))
        current = parent["parent_id"] if parent else None
    return " > ".join(reversed(names))


def _plural(count, one, many):
    return one if count == 1 else many


def _deeper_line(names: List[str], changed: List[str]) -> Optional[str]:
    """``"Category: Subcategory"`` for each level in ``changed``: what one
    level deeper under it is in ``names``."""
    parts = []
    for name in changed:
        below = next_level(names, name)
        if below is None or level_key(below) == level_key(name):
            parts.append(f"{name}: {name} again (the bottom of the list)")
        else:
            parts.append(f"{name}: {below}")
    return "; ".join(parts) if parts else None


# -- subject.set_level ---------------------------------------------------------

def _set_validate(db, payload):
    changes = payload.get("changes")
    if not isinstance(changes, list) or not changes:
        raise ValidationError(
            "Give changes as a list of {subject_id, level_type}, at least one.")
    if len(changes) > MAX_CHANGES:
        raise ValidationError(
            f"At most {MAX_CHANGES} subjects can change level in one change; "
            f"this has {len(changes)}. Send the rest as another change.")
    out: List[Dict[str, Any]] = []
    exam_name = None
    seen = set()
    for item in changes:
        if not isinstance(item, dict):
            raise ValidationError("Each change is {subject_id, level_type}.")
        sid = int_value(item, "subject_id", "subject_id")
        if sid in seen:
            raise ValidationError(f"Subject {sid} is named twice.")
        seen.add(sid)
        row = subject_row(db, sid)
        if row is None:
            raise ValidationError(f"There is no active subject {sid}.")
        if exam_name is None:
            exam_name = row["exam_context"]
        elif row["exam_context"] != exam_name:
            raise ValidationError(
                "Every subject in one level change must be in the same exam.")
        level = (text_value(item, "level_type", "The level", required=True,
                            limit=200) or "").strip()
        exam_id = _exam_id_of_name(db, exam_name)
        listed = _listed(db, exam_id, level) if exam_id is not None else None
        if listed is None:
            raise ValidationError(
                f'"{level}" is not a level in the list of {exam_name}, so '
                f'{row["name"]} keeps "{row["level_type"]}". Add the level first '
                f'with propose_levels_add.')
        if listed == row["level_type"]:
            raise ValidationError(f'{row["name"]} is already at "{listed}".')
        out.append({"subject_id": sid, "level_type": listed})
    return {"exam_context_id": _exam_id_of_name(db, exam_name), "changes": out}


def _set_describe(db, payload):
    count = len(payload["changes"])
    fields = []
    for i, change in enumerate(payload["changes"]):
        row = subject_row(db, change["subject_id"], active=False)
        now = row["level_type"] if row else None
        fields.append(field(f"change_{i}", subject_path(db, change["subject_id"]),
                            f"{now or '(no level)'} → {change['level_type']}"))
    return {"sentence": f"Change the level of {count} "
                        f"{_plural(count, 'subject', 'subjects')}.",
            "fields": fields}


def _subjects_state(db, ids):
    out = []
    for sid in ids:
        row = subject_row(db, sid, active=False)
        out.append([sid, row["level_type"], row["status"]] if row else [sid, None, None])
    return out


def _set_ids(payload):
    return [c["subject_id"] for c in payload["changes"]]


def _set_fingerprint(db, payload):
    return digest("subject.set_level", _subjects_state(db, _set_ids(payload)),
                  [name for _, name, _ in list_state(db, payload["exam_context_id"])])


def _set_capture(db, payload):
    return {str(sid): (subject_row(db, sid, active=False) or {"level_type": None})["level_type"]
            for sid in _set_ids(payload)}


def _set_apply(db, payload, _dependency):
    done = db.set_subject_levels(payload["changes"])
    return {"exam_context_id": payload["exam_context_id"],
            "subject_ids": _set_ids(payload), "changed": done["changed"]}


def _set_state(db, payload, result):
    return digest("subject.set_level.applied", _subjects_state(db, result["subject_ids"]))


def _set_inverse(db, before, result):
    back = [{"subject_id": int(sid), "level_type": level}
            for sid, level in (before or {}).items() if level]
    db.set_subject_levels(back, require_listed=False)


def _set_marks(db, payload, result):
    return [("subject", sid, "level_type") for sid in result["subject_ids"]]


# -- levels.add ----------------------------------------------------------------

def _add_validate(db, payload):
    exam_id, exam_name = _exam(db, payload)
    items = payload.get("levels")
    if not isinstance(items, list) or not items:
        raise ValidationError(
            "Give levels as a list of {name, after?, before?}, at least one.")
    if len(items) > MAX_NEW_LEVELS:
        raise ValidationError(f"At most {MAX_NEW_LEVELS} levels can be added in one change.")
    listed = [lvl.level_name for lvl in _levels(db, exam_id)]
    known = {level_key(n): n for n in listed}
    out = []
    for position, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise ValidationError("Each level is {name, after?, before?}.")
        raw = item.get("name")
        name = raw.strip() if isinstance(raw, str) else ""
        if not name:
            raise ValidationError(f"New level {position} needs a name.")
        if len(name) > LEVEL_NAME_MAX_LENGTH:
            raise ValidationError(
                f'"{name}" is {len(name)} characters long; a level name can be at '
                f'most {LEVEL_NAME_MAX_LENGTH}.')
        if level_key(name) in known:
            raise ValidationError(
                f'{exam_name} already has a level called "{known[level_key(name)]}".')
        after = item.get("after")
        before = item.get("before")
        if after not in (None, "") and before not in (None, ""):
            raise ValidationError(
                f'Give "{name}" either after or before, not both.')
        anchor = after if after not in (None, "") else before
        side = "after" if after not in (None, "") else ("before" if anchor else None)
        if anchor is not None:
            if not isinstance(anchor, str) or level_key(anchor) not in known:
                raise ValidationError(
                    f'"{anchor}" is not a level of {exam_name}, or one added earlier '
                    f'in this change, so "{name}" has nowhere to go.')
            anchor = known[level_key(anchor)]
        out.append({"name": name, "after": anchor if side == "after" else None,
                    "before": anchor if side == "before" else None})
        known[level_key(name)] = name
    return {"exam_context_id": exam_id, "levels": out}


def _add_wanted(db, payload):
    """The list as it will read: ``[{"id" | None, "name"}]``."""
    wanted = [{"id": lvl.id, "name": lvl.level_name}
              for lvl in _levels(db, payload["exam_context_id"])]
    for item in payload["levels"]:
        keys = [level_key(w["name"]) for w in wanted]
        new = {"id": None, "name": item["name"]}
        if item.get("after"):
            wanted.insert(keys.index(level_key(item["after"])) + 1, new)
        elif item.get("before"):
            wanted.insert(keys.index(level_key(item["before"])), new)
        else:
            wanted.append(new)
    return wanted


def _add_describe(db, payload):
    exam_id = payload["exam_context_id"]
    wanted = _add_wanted(db, payload)
    names = [w["name"] for w in wanted]
    new_keys = {level_key(i["name"]) for i in payload["levels"]}
    shown = [f"{n} (new)" if level_key(n) in new_keys else n for n in names]
    above = [names[i - 1] for i, n in enumerate(names)
             if level_key(n) in new_keys and i > 0
             and level_key(names[i - 1]) not in new_keys]
    count = len(payload["levels"])
    return {"sentence": f"Add {count} {_plural(count, 'level', 'levels')} to "
                        f"{_exam_name(db, exam_id)}'s list.",
            "fields": [
                field("list", "The list will read", " → ".join(shown)),
                field("subjects", "Subjects affected",
                      "None: no subject's level changes."),
                field("deeper", '"One level deeper" changes for',
                      _deeper_line(names, above) or "no level"),
            ]}


def _add_fingerprint(db, payload):
    return digest("levels.add", list_state(db, payload["exam_context_id"]))


def _add_apply(db, payload, _dependency):
    done = db.sync_hierarchy_levels(payload["exam_context_id"], _add_wanted(db, payload))
    return {"exam_context_id": payload["exam_context_id"],
            "added": [{"id": a["id"], "name": a["name"]} for a in done["added"]]}


def _subjects_at(db, exam_id, name) -> int:
    return db.fetchone(
        "SELECT COUNT(*) AS n FROM subject_nodes WHERE exam_context = ?"
        " AND level_type = ?", (_exam_name(db, exam_id), name))["n"]


def _add_state(db, payload, result):
    exam_id = result["exam_context_id"]
    return digest("levels.add.applied", list_state(db, exam_id),
                  {a["name"]: _subjects_at(db, exam_id, a["name"]) for a in result["added"]})


def _add_inverse(db, _before, result):
    for added in reversed(result["added"]):
        db.remove_hierarchy_level(added["id"], None)


def _add_marks(db, payload, result):
    return ([("hierarchy_level", a["id"], None) for a in result["added"]]
            + [("exam", result["exam_context_id"], "levels")])


# -- levels.remove -------------------------------------------------------------

def _level_row(db, exam_id, name):
    key = level_key(name)
    return next((lvl for lvl in _levels(db, exam_id) if level_key(lvl.level_name) == key),
                None)


def _remove_validate(db, payload):
    exam_id, exam_name = _exam(db, payload)
    wanted = text_value(payload, "level", "The level", required=True, limit=200).strip()
    level = _level_row(db, exam_id, wanted)
    if level is None:
        raise ValidationError(f'{exam_name} has no level called "{wanted}".')
    if len(_levels(db, exam_id)) <= 1:
        raise ValidationError(
            f'"{level.level_name}" is {exam_name}\'s only level, and an exam needs at '
            f'least one, so it can\'t be removed.')
    out = {"exam_context_id": exam_id, "level": level.level_name}
    for key, label in (("suggest_move_to", "suggest_move_to"), ("move_to", "move_to")):
        value = payload.get(key)
        if value in (None, ""):
            continue
        if not isinstance(value, str):
            raise ValidationError(f"{label} must be the name of a level.")
        target = _level_row(db, exam_id, value)
        if target is None or target.id == level.id:
            raise ValidationError(
                f'"{value.strip()}" is not another level of {exam_name}. Its '
                f'subjects can only move to one of its other levels.')
        out[key] = target.level_name
    return out


def _ids_at(db, exam_id, name):
    return [(r["id"], r["status"]) for r in db.fetchall(
        "SELECT id, status FROM subject_nodes WHERE exam_context = ? AND level_type = ?"
        " ORDER BY id", (_exam_name(db, exam_id), name))]


def _remove_describe(db, payload):
    exam_id = payload["exam_context_id"]
    name = payload["level"]
    at = _ids_at(db, exam_id, name)
    active = sum(1 for _, status in at if status == "active")
    archived = len(at) - active
    names = [lvl.level_name for lvl in _levels(db, exam_id)]
    keys = [level_key(n) for n in names]
    index = keys.index(level_key(name)) if level_key(name) in keys else None
    count_text = f"{active} {_plural(active, 'subject', 'subjects')}"
    if archived:
        count_text += f", and {archived} archived"
    fields = [field("subjects", "Subjects at this level", count_text)]
    if at:
        options = [{"value": "", "label": "Choose..."}] + [
            {"value": n, "label": n} for n in names if level_key(n) != level_key(name)]
        fields.append(field("move_to", "Which level do these subjects move to?",
                            payload.get("move_to") or "", kind="choice",
                            editable=True, options=options))
        if payload.get("suggest_move_to"):
            fields.append(field("suggest_move_to", "The assistant suggests",
                                payload["suggest_move_to"]))
    if index:
        remaining = [n for n in names if level_key(n) != level_key(name)]
        fields.append(field("deeper", '"One level deeper" changes for',
                            _deeper_line(remaining, [names[index - 1]])))
    return {"sentence": f"Remove the level {name} from {_exam_name(db, exam_id)}'s list.",
            "fields": fields}


def _remove_ready(db, payload):
    count = len(_ids_at(db, payload["exam_context_id"], payload["level"]))
    if count and not payload.get("move_to"):
        raise ValidationError(MOVE_TO_FIRST.format(
            count=count, s=_plural(count, "", "s"), v=_plural(count, "s", "")))


def _remove_fingerprint(db, payload):
    exam_id = payload["exam_context_id"]
    return digest("levels.remove", list_state(db, exam_id),
                  [i for i, _ in _ids_at(db, exam_id, payload["level"])])


def _remove_capture(db, payload):
    exam_id = payload["exam_context_id"]
    level = _level_row(db, exam_id, payload["level"])
    ids = [lvl.id for lvl in _levels(db, exam_id)]
    return {"level": {"name": level.level_name, "level_order": level.level_order,
                      "is_required": bool(level.is_required),
                      "is_custom_level": bool(level.is_custom_level),
                      "display_name_template": level.display_name_template},
            "position": ids.index(level.id) + 1,
            "moved_ids": [i for i, _ in _ids_at(db, exam_id, level.level_name)]}


def _remove_apply(db, payload, _dependency):
    exam_id = payload["exam_context_id"]
    level = _level_row(db, exam_id, payload["level"])
    if level is None:
        raise ValidationError(f'The level "{payload["level"]}" is no longer in the list.')
    done = db.remove_hierarchy_level(level.id, payload.get("move_to") or None)
    return {"exam_context_id": exam_id, "removed": done["level"],
            "position": done["position"], "moved_ids": done["moved_ids"],
            "move_to": done["move_to"]}


def _remove_state(db, payload, result):
    exam_id = result["exam_context_id"]
    return digest("levels.remove.applied", list_state(db, exam_id),
                  [[sid, (subject_row(db, sid, active=False) or {"level_type": None})[
                      "level_type"]] for sid in result["moved_ids"]])


def _remove_inverse(db, before, result):
    exam_id = result["exam_context_id"]
    removed = result["removed"]
    wanted = [{"id": lvl.id, "name": lvl.level_name} for lvl in _levels(db, exam_id)]
    at = min(max(int(result["position"]) - 1, 0), len(wanted))
    wanted.insert(at, {
        "id": None, "name": removed["name"],
        "is_required": bool(removed.get("is_required")),
        "is_custom_level": bool(removed.get("is_custom_level", True)),
        "display_name_template": removed.get("display_name_template")})
    db.sync_hierarchy_levels(exam_id, wanted)
    if result["moved_ids"]:
        db.set_subject_levels(
            [{"subject_id": sid, "level_type": removed["name"]}
             for sid in result["moved_ids"]],
            require_listed=False, include_archived=True)


def _remove_marks(db, payload, result):
    marks = [("exam", result["exam_context_id"], "levels")]
    for sid in result["moved_ids"]:
        if subject_row(db, sid) is not None:
            marks.append(("subject", sid, "level_type"))
    return marks


OPERATIONS = (
    Op(name="subject.set_level", target_kind="subject", title="A subject's level",
       validate=_set_validate, describe=_set_describe,
       fingerprint=_set_fingerprint, capture=_set_capture, apply=_set_apply,
       applied_state=_set_state, inverse=_set_inverse, marks=_set_marks),
    Op(name="levels.add", target_kind="exam", title="New levels",
       validate=_add_validate, describe=_add_describe,
       fingerprint=_add_fingerprint, capture=lambda db, p: list_state(db, p["exam_context_id"]),
       apply=_add_apply, applied_state=_add_state, inverse=_add_inverse,
       target_key="exam_context_id", marks=_add_marks),
    Op(name="levels.remove", target_kind="exam", title="Remove a level",
       validate=_remove_validate, describe=_remove_describe,
       fingerprint=_remove_fingerprint, capture=_remove_capture,
       apply=_remove_apply, applied_state=_remove_state, inverse=_remove_inverse,
       target_key="exam_context_id", marks=_remove_marks, ready=_remove_ready,
       # It removes a level, and may re-level subjects (#1117 decision 6,
       # #1159 decision 6: asks first, and the student chooses where they go).
       asks_first=True),
)
