"""Note proposals (#984 Wave 4, design items 9 and 10; #848).

* ``note.create`` -- ``add_entry_note`` on an entry, or ``add_free_note``
  for a note on no entry (#848 decision 1). A subject tag is optional
  (decision 3).
* ``note.update`` -- ``update_entry_note``; the card shows the text now
  beside the text proposed, both through ``rich_html.js`` (decision 16).
* ``note.attach`` / ``note.detach`` -- ``attach_existing_note_to_entry`` /
  ``detach_note_from_entry``. A detach's card says when that is the note's
  last entry and it will become a note on its own (#848 decision 4).
* ``note.delete`` -- ``delete_entry_note`` (decision 15, the one hard
  delete an assistant may propose). ``before_json`` keeps the content, the
  JSON, ``linked_subject_ids``, the origin and EVERY attachment; undo
  recreates the note and re-attaches it to each of those entries that
  still exists, and names any that is gone. The note's id changes.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

from .exceptions import ValidationError
from .proposal_ops import Op, digest
from .proposal_ops_content import (
    field, int_list, int_value, names_line, rich_pair, subject_names, text_value,
)


def note_row(db, note_id):
    return db.fetchone("SELECT * FROM entry_notes WHERE id = ?", (note_id,))


def attachments(db, note_id) -> List[Dict[str, Any]]:
    return [{"entry_id": r["question_entry_id"], "sort_order": r["sort_order"]}
            for r in db.fetchall(
                "SELECT question_entry_id, sort_order FROM entry_note_attachments"
                " WHERE note_id = ? ORDER BY question_entry_id", (note_id,))]


def entry_exists(db, entry_id) -> bool:
    return db.fetchone(
        "SELECT 1 FROM question_entries qe JOIN review_sessions rs"
        " ON rs.id = qe.review_session_id WHERE qe.id = ? AND rs.user_id = ?",
        (entry_id, db.user_id)) is not None


def entry_name(db, entry_id) -> str:
    row = db.fetchone(
        "SELECT qe.question_id, rs.session_name, rs.date_encountered FROM"
        " question_entries qe JOIN review_sessions rs ON rs.id ="
        " qe.review_session_id WHERE qe.id = ?", (entry_id,))
    if row is None:
        return f"entry {entry_id} (gone)"
    label = row["question_id"] or f"entry {entry_id}"
    session = row["session_name"] or "Untitled session"
    return f"{label} in {session} ({row['date_encountered']})"


def _linked(row) -> List[int]:
    try:
        return json.loads(row["linked_subject_ids"] or "[]") or []
    except (TypeError, ValueError):
        return []


def note_state(db, note_id):
    row = note_row(db, note_id)
    if row is None:
        return digest("note", note_id, None)
    return digest("note", {k: row[k] for k in row.keys() if k != "updated_at"},
                  attachments(db, note_id))


def _require_note(db, payload) -> int:
    note_id = int_value(payload, "note_id", "note_id")
    if note_row(db, note_id) is None:
        raise ValidationError(f"There is no note {note_id}.")
    return note_id


def _require_entry(db, payload, key="entry_id", required=True):
    entry_id = int_value(payload, key, key, required=required)
    if entry_id is not None and not entry_exists(db, entry_id):
        raise ValidationError(f"There is no entry {entry_id}.")
    return entry_id


def _subjects(db, payload):
    ids = int_list(payload, "linked_subject_ids", "Subjects")
    for sid in ids or []:
        if db.fetchone("SELECT 1 FROM subject_nodes WHERE id = ? AND status = 'active'",
                       (sid,)) is None:
            raise ValidationError(f"There is no active subject {sid}.")
    return ids


def _content(payload, required):
    value = text_value(payload, "content_html", "The note")
    if required and not (value or "").strip():
        raise ValidationError("The note is empty.")
    return value


def _on_entries_line(db, note_id) -> str:
    atts = attachments(db, note_id)
    if not atts:
        return "On no entry: a note on its own, in Your notes."
    names = [entry_name(db, a["entry_id"]) for a in atts]
    return f"On {len(atts)} {'entry' if len(atts) == 1 else 'entries'}: " + "; ".join(names)


# -- note.create --------------------------------------------------------------

def _create_validate(db, payload):
    return {"content_html": _content(payload, True),
            "linked_subject_ids": _subjects(db, payload) or [],
            "entry_id": _require_entry(db, payload, required=False)}


def _create_describe(db, payload):
    where = (f"on {entry_name(db, payload['entry_id'])}" if payload.get("entry_id")
             else "on its own, in Your notes")
    return {"sentence": f"Write a note {where}.", "fields": [
        *rich_pair("content_html", "Note", payload["content_html"], "Note, as it will look"),
        field("subjects", "Tagged with",
              names_line(subject_names(db, payload.get("linked_subject_ids")))),
        field("where", "Where it lives", where),
    ]}


def _create_fingerprint(db, payload):
    entry = payload.get("entry_id")
    return digest("note.create", entry, entry_exists(db, entry) if entry else None)


def _create_apply(db, payload, _dependency):
    subjects = payload.get("linked_subject_ids") or None
    if payload.get("entry_id"):
        note = db.add_entry_note(payload["entry_id"], content_html=payload["content_html"],
                                 linked_subject_ids=subjects)
    else:
        note = db.add_free_note(content_html=payload["content_html"],
                                linked_subject_ids=subjects)
    return {"note_id": note.id}


def _created_state(db, payload, result):
    return note_state(db, result["note_id"])


def _create_inverse(db, _before, result):
    db.delete_entry_note(result["note_id"])


# -- note.update --------------------------------------------------------------

def _update_validate(db, payload):
    note_id = _require_note(db, payload)
    out = {"note_id": note_id}
    if "content_html" in payload:
        out["content_html"] = _content(payload, True)
    if "linked_subject_ids" in payload:
        out["linked_subject_ids"] = _subjects(db, payload) or []
    if len(out) == 1:
        raise ValidationError("The proposal changes nothing.")
    return out


def _replaced(db, payload):
    row = note_row(db, payload["note_id"])
    if row is None:
        return None
    state = {}
    if "content_html" in payload:
        state["content_html"] = row["content_html"]
        state["content_json"] = row["content_json"]
    if "linked_subject_ids" in payload:
        state["linked_subject_ids"] = _linked(row)
    return state


def _update_describe(db, payload):
    row = note_row(db, payload["note_id"])
    fields = []
    if "content_html" in payload:
        fields.append(field("now_content", "Note now", row["content_html"], kind="rich"))
        fields.extend(rich_pair("content_html", "Note proposed", payload["content_html"],
                                "Note proposed, as it will look"))
    if "linked_subject_ids" in payload:
        fields.append(field("now_subjects", "Tagged with now",
                            names_line(subject_names(db, _linked(row)))))
        fields.append(field("new_subjects", "Tagged with, proposed",
                            names_line(subject_names(db, payload["linked_subject_ids"]))))
    fields.append(field("where", "Where it lives", _on_entries_line(db, payload["note_id"])))
    return {"sentence": "Change a note.", "fields": fields}


def _update_fingerprint(db, payload):
    return digest("note.update", payload["note_id"], _replaced(db, payload))


def _update_apply(db, payload, _dependency):
    row = note_row(db, payload["note_id"])
    kwargs = {}
    if "content_html" in payload:
        kwargs["content_html"] = payload["content_html"]
        if row["content_json"]:
            # An editor's JSON would otherwise be read in front of the new
            # text; '' is falsy to every reader.
            kwargs["content_json"] = ""
    if "linked_subject_ids" in payload:
        kwargs["linked_subject_ids"] = payload["linked_subject_ids"]
    db.update_entry_note(payload["note_id"], **kwargs)
    return {"note_id": payload["note_id"]}


def _update_state(db, payload, result):
    return digest("note.update.after", payload["note_id"], _replaced(db, payload))


def _update_inverse(db, before, result):
    kwargs = {}
    if "content_html" in before:
        kwargs["content_html"] = before["content_html"]
        if before.get("content_json"):
            kwargs["content_json"] = before["content_json"]
    if "linked_subject_ids" in before:
        kwargs["linked_subject_ids"] = before["linked_subject_ids"]
    db.update_entry_note(result["note_id"], **kwargs)


# -- note.attach / note.detach ------------------------------------------------

def _pair(db, payload):
    return _require_note(db, payload), _require_entry(db, payload)


def _attached(db, note_id, entry_id) -> bool:
    return any(a["entry_id"] == entry_id for a in attachments(db, note_id))


def _attach_validate(db, payload):
    note_id, entry_id = _pair(db, payload)
    if _attached(db, note_id, entry_id):
        raise ValidationError(f"That note is already on {entry_name(db, entry_id)}.")
    return {"note_id": note_id, "entry_id": entry_id}


def _attach_describe(db, payload):
    row = note_row(db, payload["note_id"])
    return {"sentence": f"Add a note to {entry_name(db, payload['entry_id'])}.",
            "fields": [field("note", "Note", row["content_html"], kind="rich"),
                       field("where", "Where it is now",
                             _on_entries_line(db, payload["note_id"]))]}


def _pair_fingerprint(db, payload):
    return digest("note.pair", payload["note_id"], payload["entry_id"],
                  _attached(db, payload["note_id"], payload["entry_id"]),
                  note_row(db, payload["note_id"])["question_entry_id"]
                  if note_row(db, payload["note_id"]) else None)


def _attach_apply(db, payload, _dependency):
    db.attach_existing_note_to_entry(payload["note_id"], payload["entry_id"])
    return {"note_id": payload["note_id"], "entry_id": payload["entry_id"]}


def _pair_state(db, payload, result):
    return note_state(db, payload["note_id"])


def _attach_inverse(db, _before, result):
    db.detach_note_from_entry(result["note_id"], result["entry_id"])


def _detach_validate(db, payload):
    note_id, entry_id = _pair(db, payload)
    row = note_row(db, note_id)
    if not _attached(db, note_id, entry_id) and row["question_entry_id"] != entry_id:
        raise ValidationError(f"That note is not on {entry_name(db, entry_id)}.")
    return {"note_id": note_id, "entry_id": entry_id}


def _detach_describe(db, payload):
    note_id, entry_id = payload["note_id"], payload["entry_id"]
    row = note_row(db, note_id)
    others = [a for a in attachments(db, note_id) if a["entry_id"] != entry_id]
    if others:
        after = (f"It stays on {len(others)} other "
                 f"{'entry' if len(others) == 1 else 'entries'}.")
    else:
        after = ("This is the note's last entry, so it becomes a note on its "
                 "own: it stays in Your notes and on its subjects, on no entry.")
    return {"sentence": f"Take a note off {entry_name(db, entry_id)}.", "fields": [
        field("note", "Note", row["content_html"], kind="rich"),
        field("after", "Afterwards", after),
    ]}


def _detach_capture(db, payload):
    row = note_row(db, payload["note_id"])
    sort = next((a["sort_order"] for a in attachments(db, payload["note_id"])
                 if a["entry_id"] == payload["entry_id"]), None)
    return {"origin": row["question_entry_id"], "sort_order": sort}


def _detach_apply(db, payload, _dependency):
    db.detach_note_from_entry(payload["note_id"], payload["entry_id"])
    return {"note_id": payload["note_id"], "entry_id": payload["entry_id"]}


def _detach_inverse(db, before, result):
    db.attach_existing_note_to_entry(result["note_id"], result["entry_id"],
                                     sort_order=before.get("sort_order"))
    if before.get("origin") == result["entry_id"]:
        return {"notes": [
            f"The note is back on {entry_name(db, result['entry_id'])}, attached "
            f"rather than written there, so deleting that entry would now keep it."]}
    return None


# -- note.delete --------------------------------------------------------------

def _delete_validate(db, payload):
    return {"note_id": _require_note(db, payload)}


def _delete_describe(db, payload):
    row = note_row(db, payload["note_id"])
    atts = attachments(db, payload["note_id"])
    return {"sentence": "Delete a note.", "fields": [
        field("note", "Note", row["content_html"], kind="rich"),
        field("subjects", "Tagged with", names_line(subject_names(db, _linked(row)))),
        field("entries", "It is on", _on_entries_line(db, payload["note_id"])),
        field("count", "Entries that lose it", len(atts), kind="number"),
    ]}


def _delete_fingerprint(db, payload):
    return note_state(db, payload["note_id"])


def _delete_capture(db, payload):
    row = note_row(db, payload["note_id"])
    return {
        "note_id": row["id"],
        "content_html": row["content_html"],
        "content_json": row["content_json"],
        "linked_subject_ids": _linked(row),
        "origin": row["question_entry_id"],
        "attachments": attachments(db, row["id"]),
    }


def _delete_apply(db, payload, _dependency):
    db.delete_entry_note(payload["note_id"])
    return {"note_id": payload["note_id"]}


def _delete_state(db, payload, result):
    return digest("note.deleted", note_row(db, result["note_id"]) is None)


def _delete_inverse(db, before, _result):
    """Recreate the note and put it back on every entry that still exists.
    The new note has a new id; any entry that is gone is named."""
    subjects = before.get("linked_subject_ids") or None
    origin = before.get("origin")
    if origin is not None and entry_exists(db, origin):
        note = db.add_entry_note(origin, content_html=before.get("content_html"),
                                 content_json=before.get("content_json"),
                                 linked_subject_ids=subjects)
    else:
        note = db.add_free_note(content_html=before.get("content_html"),
                                content_json=before.get("content_json"),
                                linked_subject_ids=subjects)
    gone = []
    for att in before.get("attachments") or []:
        entry_id = att["entry_id"]
        if entry_id == origin and origin is not None and entry_exists(db, origin):
            continue
        if entry_exists(db, entry_id):
            db.attach_existing_note_to_entry(note.id, entry_id,
                                             sort_order=att.get("sort_order"))
        else:
            gone.append(entry_id)
    if origin is not None and not entry_exists(db, origin) and origin not in gone:
        gone.append(origin)
    if gone:
        return {"note_id": note.id, "notes": [
            "The note is back, but not on "
            + ", ".join(f"entry {g}" for g in gone)
            + (", which is" if len(gone) == 1 else ", which are")
            + " no longer there."]}
    return {"note_id": note.id}


# -- marks (#1117) -------------------------------------------------------------

def _update_marks(db, payload, result):
    return [("note", result["note_id"], f) for f in ("content_html", "linked_subject_ids")
            if f in payload]


def _pair_marks(db, payload, result):
    return [("note", result["note_id"], None), ("entry", result["entry_id"], "notes")]


OPERATIONS = (
    Op(name="note.create", target_kind="note", title="New note",
       validate=_create_validate, describe=_create_describe,
       fingerprint=_create_fingerprint, capture=lambda db, p: None,
       apply=_create_apply, applied_state=_created_state,
       inverse=_create_inverse,
       marks=lambda db, p, r: [("note", r["note_id"], None)]),
    Op(name="note.update", target_kind="note", title="Change a note",
       validate=_update_validate, describe=_update_describe,
       fingerprint=_update_fingerprint, capture=_replaced,
       apply=_update_apply, applied_state=_update_state,
       inverse=_update_inverse, target_key="note_id", marks=_update_marks),
    Op(name="note.attach", target_kind="note", title="Add a note to an entry",
       validate=_attach_validate, describe=_attach_describe,
       fingerprint=_pair_fingerprint, capture=lambda db, p: None,
       apply=_attach_apply, applied_state=_pair_state,
       inverse=_attach_inverse, target_key="note_id", marks=_pair_marks),
    Op(name="note.detach", target_kind="note", title="Take a note off an entry",
       validate=_detach_validate, describe=_detach_describe,
       fingerprint=_pair_fingerprint, capture=_detach_capture,
       apply=_detach_apply, applied_state=_pair_state,
       inverse=_detach_inverse, target_key="note_id",
       marks=lambda db, p, r: [("entry", r["entry_id"], "notes")],
       asks_first=True),
    Op(name="note.delete", target_kind="note", title="Delete a note",
       validate=_delete_validate, describe=_delete_describe,
       fingerprint=_delete_fingerprint, capture=_delete_capture,
       apply=_delete_apply, applied_state=_delete_state,
       inverse=_delete_inverse, target_key="note_id",
       marks=lambda db, p, r: [("note", r["note_id"], None)],
       asks_first=True),
)
