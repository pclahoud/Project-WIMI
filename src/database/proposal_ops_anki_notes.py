"""The assistant's changes to notes, text, images and media in Anki (#1203 Wave 4).

Plan: ``docs/planning/ASSISTANT_ANKI_PLAN.md``, *Design 2 to 6* and *Wave 4*.
Every operation here is REMOTE (``Op.remote``), like Wave 3's
(``proposal_ops_anki``): made in the student's Anki through AnkiConnect, on
the ``wimi-anki`` worker, never inside a SQLite transaction.

* ``anki.add_notes`` -- one ``addNote`` per note, sent in chunks, so a part-
  made change says which notes it made (owner's Q13: no cap). Every note is
  created with ``WIMI::assistant`` (Q7), and with ``WIMI::copied-from-bank``
  too when its text is the question bank's (a run that copies text, R2-Q2).
  Undo deletes the notes **only while none of their cards has been
  reviewed** (a review is work the student did) and their fields still read
  as added (the #1117 compare).
* ``anki.update_note`` -- fields and/or the student's own tags of one note
  (``updateNote``). WIMI's own tags stay as they are; the note is then tagged
  ``WIMI::assistant``. Undo puts the fields and tags back while the note
  still reads as the assistant left it.
* ``anki.delete_notes`` -- asks first every time and cannot be undone from
  WIMI (owner's Q1): the notes go with every card and its review history.
* ``anki.add_image_to_note`` -- one image, checked by ``app.image_intake``
  in the tool, stored in Anki's media folder as
  ``wimi-<16 hex of its sha256>.<ext>`` (``storeMediaFile`` with ``data``
  only, ``deleteExisting: false``) and appended to one field as
  ``<img src=... alt=...>``. A file of that name already holding the same
  bytes is reused; one holding other bytes gets Anki's own new name. Undo
  puts the field back, and deletes the file only when WIMI stored it and no
  note names it any more.
* ``anki.delete_media_file`` -- asks first and cannot be undone (owner's
  Q16); the card says how many notes still name the file.

**Card text is the student's words (owner's Q17, R2-Q1, R2-Q2).** The tool
checks it (``mcp_tools.propose_anki_notes``) and files ``words``:
``checked`` (it is in what the student wrote here), ``unverified`` (an app
whose conversation WIMI cannot see: such a change **asks first**, and the
student's Accept is the check) or ``copied`` (a run that copies text: no
check, and the note is tagged ``WIMI::copied-from-bank``). The field HTML
was cleaned by ``app.anki.field_html`` in the tool, before anything read or
described it; ``validate`` here re-checks the sizes and that every image or
sound the fields name is in Anki (``observed``), but cannot import the app
package to clean again.

**The image's bytes are never in the payload.** The tool saves sources 1 to
3 as a WIMI media file (``file_uuid``, released by
``app.assistant.media_release`` once Anki holds its copy) and names source 4
by its ``media_id``. The bridge reads the file on the GUI thread when the
change is made and hands the bytes to the worker as ``_wimi_image``, never
stored (``AnkiBridgeMixin._anki_image_bytes``).

The ``RemoteSpec`` callables take an ``AnkiConnectClient`` and plain data
and never touch the database; nothing here imports the app package.
"""
from __future__ import annotations

import base64
import hashlib
import re
from typing import Any, Dict, Iterable, List, Optional

from . import proposal_ops
from .exceptions import ValidationError
from .proposal_ops import Op, RemoteSpec, remote_digest
from .proposal_ops_anki import (
    ASK_FIRST_ABOVE, ASSISTANT_TAG, _ask_note, _deck_name, _held, _id_text, _ids,
    _items_done, _keep_read, _plural, _tag_list, _tagged_now, tag_notes_as_assistant,
    untag_owned,
)
from .proposal_ops_content import (
    COPIED_WORDS_LABEL, WORDS_CHECKED, WORDS_COPIED, WORDS_UNVERIFIED,
)

__all__ = [
    "COPIED_TAG", "FIELD_MAX_BYTES", "NOTE_MAX_BYTES", "NOTE_OPERATIONS",
    "UNCHECKED_TEXT_LABEL", "REVIEWED_REFUSAL", "register_all", "unregister_all",
]

#: The tag on a note whose text the assistant copied from the question bank
#: (owner, R2-Q2), and on a note holding an image copied off the bank page.
COPIED_TAG = "WIMI::copied-from-bank"

#: ``app.anki.field_html``'s caps, repeated here because a database module
#: does not import the app package; a test keeps the two equal.
FIELD_MAX_BYTES = 64 * 1024
NOTE_MAX_BYTES = 256 * 1024

#: What the card says beside card text WIMI could not check (owner, R2-Q1):
#: the student's Accept is the check.
UNCHECKED_TEXT_LABEL = ("Card text from an app whose conversation WIMI cannot "
                        "see. Read it before you accept: accepting it is the "
                        "check that these are your words.")

#: Undo of an added note whose cards the student has reviewed since.
REVIEWED_REFUSAL = ("you have reviewed a card of note {notes} since, so WIMI "
                    "does not delete it: a review is your work. Delete it in "
                    "Anki yourself if you want it gone.")

_IMAGE_NAME = re.compile(r"^wimi-[0-9a-f]{16}\.[a-z0-9]+$")
_SHOWN_NOTES = 10


# -- shared ---------------------------------------------------------------------

def _words(payload) -> str:
    value = (payload or {}).get("words")
    return value if value in (WORDS_CHECKED, WORDS_COPIED) else WORDS_UNVERIFIED


def _fields(value: Any, what: str = "the note", *, required: bool = True) -> Dict[str, str]:
    if value in (None, {}) and not required:
        return {}
    if not isinstance(value, dict) or not value:
        raise ValidationError(f"Give {what}'s fields as an object of field name to text.")
    out: Dict[str, str] = {}
    total = 0
    for name, text in value.items():
        name = str(name or "").strip()
        if not name:
            raise ValidationError("A field name is empty.")
        if text is None:
            text = ""
        if not isinstance(text, str):
            raise ValidationError(f"The field {name} is text.")
        size = len(text.encode("utf-8"))
        if size > FIELD_MAX_BYTES:
            raise ValidationError(f"The field {name} is {size:,} bytes; WIMI writes at "
                                  f"most {FIELD_MAX_BYTES:,} into one field.")
        total += size
        out[name] = text
    if total > NOTE_MAX_BYTES:
        raise ValidationError(f"{what[:1].upper()}{what[1:]} is {total:,} bytes; WIMI "
                              f"writes at most {NOTE_MAX_BYTES:,} into one note.")
    return out


def _has_text(fields: Dict[str, str]) -> bool:
    return any(str(v or "").strip() for v in (fields or {}).values())


def _media_check(payload: Dict[str, Any]) -> None:
    """Every image and sound the fields name must be in Anki's media folder
    (*Design, 6*), as the tool read it."""
    observed = payload.get("observed")
    if not isinstance(observed, dict):
        return
    present = observed.get("media") or {}
    missing = [n for n in payload.get("media") or [] if not present.get(n)]
    if missing:
        raise ValidationError(
            f"Anki's media folder has no file called {missing[0]}, which a field "
            "names. Add an image with anki_add_image_to_note, or name a file "
            "anki_list_media lists.")


def _media_present(client, names: Iterable[str]) -> Dict[str, bool]:
    out: Dict[str, bool] = {}
    for name in names or []:
        if name in out:
            continue
        try:
            out[name] = name in client.media_file_names(name)
        except ValueError:
            out[name] = False
    return out


def _owned(payload_or_result, key: str) -> set:
    tags = payload_or_result.get("_wimi_tags") if isinstance(payload_or_result, dict) else None
    if not isinstance(tags, dict):
        return set()
    return {int(n) for n in tags.get(key) or [] if isinstance(n, int)}


def tag_copied(client, note_ids: Iterable[int], owned_elsewhere: Iterable[int] = ()
               ) -> Dict[str, List[int]]:
    """``WIMI::copied-from-bank`` on ``note_ids``, by the ``WIMI::assistant``
    rule (*Design, 4*): ``{"copied_tagged", "copied_tag_owned"}``."""
    ids = list(dict.fromkeys(int(n) for n in note_ids))
    if not ids:
        return {"copied_tagged": [], "copied_tag_owned": []}
    notes = client.notes_info(ids)
    present = [i for i, note in zip(ids, notes) if note]
    if not present:
        return {"copied_tagged": [], "copied_tag_owned": []}
    had = {int(note.get("noteId")) for note in notes
           if note and COPIED_TAG in (note.get("tags") or [])}
    elsewhere = {int(n) for n in owned_elsewhere}
    client.add_tags(present, [COPIED_TAG])
    return {"copied_tagged": present,
            "copied_tag_owned": [n for n in present if n not in had or n in elsewhere]}


def untag_copied(client, result: Dict[str, Any]) -> List[int]:
    """Undo's half of the copied tag's rule: off each note this change owns
    it on that no other applied change lists in its ``copied_tagged``."""
    others = _owned(result, "copied_tagged")
    drop = [int(n) for n in result.get("copied_tag_owned") or [] if int(n) not in others]
    if not drop:
        return []
    notes = client.notes_info(drop)
    drop = [n for n, note in zip(drop, notes) if note]
    if drop:
        client.remove_tags(drop, [COPIED_TAG])
    return drop


def _words_field(payload) -> Optional[Dict[str, Any]]:
    """The card's line saying whose words these are, when it is not the
    student's checked words."""
    words = _words(payload)
    if words == WORDS_COPIED:
        return {"key": "words", "label": "Card text", "value": COPIED_WORDS_LABEL,
                "kind": "text", "editable": False}
    if words == WORDS_UNVERIFIED:
        return {"key": "words", "label": "Card text", "value": UNCHECKED_TEXT_LABEL,
                "kind": "text", "editable": False}
    return None


def _note_text_fields(fields: Dict[str, str], prefix: str, label: str) -> List[Dict[str, Any]]:
    return [{"key": f"{prefix}{name}", "label": f"{label}{name}", "value": value,
             "kind": "rich", "editable": False} for name, value in fields.items()]


# -- adding notes -------------------------------------------------------------------

def _note_spec(value: Any, index: int) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise ValidationError(f"Note {index} is not an object.")
    return {"deck": _deck_name(value.get("deck")),
            "model": _model_name(value.get("model")),
            "fields": _fields(value.get("fields"), f"note {index}"),
            "tags": _tag_list(value.get("tags"), "add")}


def _model_name(value: Any) -> str:
    name = str(value or "").strip()
    if not name:
        raise ValidationError("Give the note type's name (anki_list_note_types lists them).")
    if len(name) > 200:
        raise ValidationError("The note type's name is longer than 200 characters.")
    return name


def _add_validate(_db, payload):
    notes = payload.get("notes")
    if not isinstance(notes, list) or not notes:
        raise ValidationError("Give at least one note to add.")
    specs = [_note_spec(n, i) for i, n in enumerate(notes, start=1)]
    if not any(_has_text(s["fields"]) for s in specs):
        raise ValidationError("Every note is empty: give each note's text.")
    out: Dict[str, Any] = {"notes": specs, "words": _words(payload),
                           "media": [str(n) for n in payload.get("media") or []]}
    observed = payload.get("observed")
    if isinstance(observed, dict):
        models = observed.get("models") or {}
        decks = observed.get("decks") or {}
        for i, spec in enumerate(specs, start=1):
            names = models.get(spec["model"])
            if names is None:
                raise ValidationError(
                    f"Anki has no note type called {spec['model']}. "
                    "anki_list_note_types lists them.")
            unknown = [f for f in spec["fields"] if f not in names]
            if unknown:
                raise ValidationError(
                    f"The note type {spec['model']} has no field {unknown[0]}; its "
                    f"fields are {', '.join(names)}.")
            if not decks.get(spec["deck"]):
                raise ValidationError(
                    f"Anki has no deck called {spec['deck']}. Create it first with "
                    "anki_create_deck, or use a deck anki_list_decks lists.")
        for i, check in enumerate(observed.get("can_add") or [], start=1):
            if isinstance(check, dict) and check.get("canAdd") is False:
                reason = check.get("error") or "Anki will not add it"
                raise ValidationError(f"Anki will not add note {i}: {reason}.")
        _media_check(out | {"observed": observed})
    return _keep_read(out, payload)


def _add_unchecked(payload) -> bool:
    # Owner, R2-Q1: card text WIMI could not check waits for the student.
    notes = payload.get("notes") or []
    return _words(payload) == WORDS_UNVERIFIED and any(
        _has_text((n or {}).get("fields") or {}) for n in notes if isinstance(n, dict))


def _add_asks(_db, payload) -> bool:
    return len(payload.get("notes") or []) > ASK_FIRST_ABOVE or _add_unchecked(payload)


def _add_asks_why(_db, payload) -> str:
    # #1240: unchecked text is the stronger reason to read the card, so it
    # names the dialog even when the change is also large.
    if _add_unchecked(payload):
        return proposal_ops.ASK_UNCHECKED_TEXT
    return proposal_ops.ASK_LARGE


def _add_describe(_db, payload):
    notes = payload["notes"]
    decks = sorted({n["deck"] for n in notes})
    models = sorted({n["model"] for n in notes})
    sentence = (f"Add {_plural(len(notes), 'note')} to "
                f"{'the deck ' + decks[0] if len(decks) == 1 else _plural(len(decks), 'deck')}"
                f" in Anki ({'note type ' + models[0] if len(models) == 1 else 'several note types'})"
                f", tagged {ASSISTANT_TAG}.") + _ask_note(len(notes), "notes")
    fields: List[Dict[str, Any]] = []
    words = _words_field(payload)
    if words:
        fields.append(words)
    for i, note in enumerate(notes[:_SHOWN_NOTES], start=1):
        head = f"Note {i}, " if len(notes) > 1 else ""
        fields.extend(_note_text_fields(note["fields"], f"note{i}.", head))
    if len(notes) > _SHOWN_NOTES:
        fields.append({"key": "more", "label": "More notes",
                       "value": f"and {len(notes) - _SHOWN_NOTES:,} more",
                       "kind": "text", "editable": False})
    return {"sentence": sentence, "fields": fields}


def _anki_note(spec: Dict[str, Any], tags: List[str]) -> Dict[str, Any]:
    return {"deckName": spec["deck"], "modelName": spec["model"],
            "fields": dict(spec["fields"]), "tags": list(spec["tags"]) + tags}


def _add_read(client, payload):
    notes = [_note_spec(n, i) for i, n in enumerate(payload.get("notes") or [], start=1)]
    model_names = set(client.model_names())
    models = {}
    for name in sorted({n["model"] for n in notes}):
        models[name] = client.model_field_names(name) if name in model_names else None
    deck_names = set(client.deck_names())
    decks = {n["deck"]: n["deck"] in deck_names for n in notes}
    checkable = [n for n in notes if models.get(n["model"]) is not None
                 and decks.get(n["deck"])]
    can_add: List[Any] = []
    if len(checkable) == len(notes):
        can_add = client.can_add_notes([_anki_note(n, []) for n in notes])
    return {"models": models, "decks": decks, "can_add": can_add,
            "media": _media_present(client, payload.get("media") or [])}


def _add_apply(client, payload, _state):
    extra = [ASSISTANT_TAG] + ([COPIED_TAG] if _words(payload) == WORDS_COPIED else [])
    items = _items_done(client, [{"action": "addNote",
                                  "params": {"note": _anki_note(n, extra)}}
                                 for n in payload["notes"]])
    made: List[Optional[int]] = []
    failed = []
    for i, item in enumerate(items, start=1):
        if item.ok and isinstance(item.result, int) and not isinstance(item.result, bool):
            made.append(item.result)
        else:
            made.append(None)
            failed.append({"note": i, "error": item.error or "Anki did not add it"})
    ids = [n for n in made if n is not None]
    result: Dict[str, Any] = {"notes": made, "failed": failed, "partial": bool(failed),
                              "tagged": ids, "tag_owned": ids}
    if COPIED_TAG in extra:
        result.update(copied_tagged=ids, copied_tag_owned=ids)
    return result


def _added_ids(result) -> List[int]:
    return [int(n) for n in (result or {}).get("notes") or [] if isinstance(n, int)]


def _note_fields(client, note_ids: List[int]) -> Dict[str, Any]:
    """Each note's note type and field values; ``None`` for one that is gone."""
    if not note_ids:
        return {}
    out: Dict[str, Any] = {}
    for n, note in zip(note_ids, client.notes_info(note_ids)):
        if not note:
            out[str(n)] = None
            continue
        out[str(n)] = {"model": note.get("modelName"),
                       "fields": {k: (v or {}).get("value", "")
                                  for k, v in (note.get("fields") or {}).items()}}
    return out


def _add_inverse(client, _before, result):
    ids = _added_ids(result)
    notes = [(n, note) for n, note in zip(ids, client.notes_info(ids)) if note]
    if not notes:
        return
    cards = [c for _n, note in notes for c in note.get("cards") or []]
    reviewed_cards = {int(info.get("cardId")) for info in client.cards_info(cards)
                      if info and int(info.get("reps") or 0) > 0}
    reviewed = [n for n, note in notes
                if any(int(c) in reviewed_cards for c in note.get("cards") or [])]
    if reviewed:
        raise ValueError(REVIEWED_REFUSAL.format(notes=_id_text(reviewed)))
    client.delete_notes([n for n, _note in notes])


ADD_NOTES = Op(
    name="anki.add_notes", target_kind="anki_note", title="Add notes to Anki",
    validate=_add_validate, describe=_add_describe,
    marks=lambda db, p, r: [("anki_note", n, f)
                            for n, spec in zip((r or {}).get("notes") or [], p["notes"])
                            if isinstance(n, int) for f in spec["fields"]],
    asks_first=_add_asks, asks_why=_add_asks_why,
    remote=RemoteSpec(read=_add_read, apply=_add_apply,
                      read_back=lambda client, p, r: _note_fields(client, _added_ids(r)),
                      inverse=_add_inverse))


# -- updating one note ----------------------------------------------------------------

def _wimi_tags_of(tags: Iterable[str]) -> List[str]:
    return [t for t in tags or [] if t in proposal_ops.WIMI_ANKI_TAGS]


def _own_tags_of(tags: Iterable[str]) -> List[str]:
    return [t for t in tags or [] if t not in proposal_ops.WIMI_ANKI_TAGS]


def _update_validate(_db, payload):
    note_id = _ids(payload, "note_id", "note")[0]
    fields = _fields(payload.get("fields"), "the note", required=False)
    tags = payload.get("tags")
    out: Dict[str, Any] = {"note_id": note_id, "fields": fields,
                           "words": _words(payload),
                           "media": [str(n) for n in payload.get("media") or []]}
    if tags is not None:
        out["tags"] = _tag_list(tags, "add")
    if not fields and "tags" not in out:
        raise ValidationError("Give the fields to change, the note's tags, or both.")
    observed = payload.get("observed")
    if isinstance(observed, dict):
        note = observed.get("note")
        if not note:
            raise ValidationError(f"Anki has no note {note_id}. Read it again with "
                                  "anki_find_notes and name one that exists.")
        unknown = [f for f in fields if f not in (note.get("fields") or {})]
        if unknown:
            raise ValidationError(
                f"The note has no field {unknown[0]}; its fields are "
                f"{', '.join(note.get('fields') or {})}.")
        same_fields = all(note["fields"].get(k) == v for k, v in fields.items())
        same_tags = ("tags" not in out
                     or sorted(_own_tags_of(note.get("tags"))) == sorted(out["tags"]))
        if same_fields and same_tags:
            raise ValidationError("Nothing was changed: the note reads that way already.")
        _media_check(out | {"observed": observed})
    return _keep_read(out, payload)


def _update_asks(_db, payload) -> bool:
    return (_words(payload) == WORDS_UNVERIFIED
            and _has_text(payload.get("fields") or {}))


def _update_describe(_db, payload):
    parts = []
    if payload["fields"]:
        parts.append(f"change {_plural(len(payload['fields']), 'field')}")
    if "tags" in payload:
        parts.append("set its tags")
    text = " and ".join(parts)
    sentence = (f"{text[:1].upper()}{text[1:]} of note {payload['note_id']} in Anki, "
                f"tagged {ASSISTANT_TAG}.")
    fields: List[Dict[str, Any]] = []
    words = _words_field(payload)
    if words and payload["fields"]:
        fields.append(words)
    fields.extend(_note_text_fields(payload["fields"], "field.", ""))
    if "tags" in payload:
        fields.append({"key": "tags", "label": "Tags", "value": " ".join(payload["tags"]),
                       "kind": "text", "editable": False})
    return {"sentence": sentence, "fields": fields}


def _one_note(client, note_id: int) -> Dict[str, Any]:
    note = (client.notes_info([note_id]) or [{}])[0]
    if not note:
        return {"note": None}
    return {"note": {"model": note.get("modelName"),
                     "fields": {k: (v or {}).get("value", "")
                                for k, v in (note.get("fields") or {}).items()},
                     "tags": list(note.get("tags") or [])}}


def _update_read(client, payload):
    out = _one_note(client, int(payload["note_id"]))
    out["media"] = _media_present(client, payload.get("media") or [])
    return out


def _note_digest(state) -> str:
    """The note only: a file arriving in Anki's media folder since does not
    make the change stale."""
    return remote_digest((state or {}).get("note") if isinstance(state, dict) else state)


def _update_apply(client, payload, state):
    note_id = int(payload["note_id"])
    now = state.get("note") or {}
    kwargs: Dict[str, Any] = {}
    if payload["fields"]:
        kwargs["fields"] = payload["fields"]
    if "tags" in payload:
        kwargs["tags"] = list(payload["tags"]) + _wimi_tags_of(now.get("tags"))
    client.update_note(note_id, **kwargs)
    result: Dict[str, Any] = {"note_id": note_id, "fields": sorted(payload["fields"]),
                              **tag_notes_as_assistant(client, [note_id],
                                                       _held(payload, "owned"))}
    if _words(payload) == WORDS_COPIED and payload["fields"]:
        result.update(tag_copied(client, [note_id], _owned(payload, "copied_owned")))
    return result


def _update_inverse(client, before, result):
    note_id = int(result["note_id"])
    then = (before or {}).get("note") or {}
    now = _one_note(client, note_id).get("note")
    if now is None:
        raise ValueError(f"note {note_id} is not in Anki any more.")
    kwargs: Dict[str, Any] = {}
    changed = result.get("fields") or []
    if changed:
        kwargs["fields"] = {f: (then.get("fields") or {}).get(f, "") for f in changed}
    if sorted(_own_tags_of(now.get("tags"))) != sorted(_own_tags_of(then.get("tags"))):
        kwargs["tags"] = _own_tags_of(then.get("tags")) + _wimi_tags_of(now.get("tags"))
    if kwargs:
        client.update_note(note_id, **kwargs)
    untag_owned(client, result)
    untag_copied(client, result)


def _update_reconcile(client, payload):
    note_id = int(payload["note_id"])
    now = _one_note(client, note_id).get("note")
    then = ((payload.get("observed") or {}).get("note")) or {}
    if not now:
        return None
    fields = payload.get("fields") or {}
    made = all(now["fields"].get(k) == v for k, v in fields.items())
    if "tags" in payload:
        made = made and sorted(_own_tags_of(now["tags"])) == sorted(payload["tags"])
    unchanged_before = (all(then.get("fields", {}).get(k) == v for k, v in fields.items())
                        and ("tags" not in payload or sorted(_own_tags_of(then.get("tags")))
                             == sorted(payload["tags"])))
    if not made or unchanged_before:
        return None
    return {"note_id": note_id, "fields": sorted(fields),
            "tagged": _tagged_now(client, [note_id]), "tag_owned": []}


UPDATE_NOTE = Op(
    name="anki.update_note", target_kind="anki_note", title="Change a note in Anki",
    target_key="note_id",
    validate=_update_validate, describe=_update_describe,
    marks=lambda db, p, r: ([("anki_note", p["note_id"], f) for f in p["fields"]]
                            + ([("anki_note", p["note_id"], "tags")] if "tags" in p else [])),
    asks_first=_update_asks, asks_why=proposal_ops.ASK_UNCHECKED_TEXT,
    remote=RemoteSpec(read=_update_read, apply=_update_apply,
                      read_back=lambda client, p, r: _update_read(client, p),
                      inverse=_update_inverse, reconcile=_update_reconcile,
                      digest=_note_digest))


# -- deleting notes --------------------------------------------------------------------

def _delete_validate(_db, payload):
    ids = _ids(payload, "note_ids", "note")
    observed = payload.get("observed")
    if isinstance(observed, dict):
        missing = [n for n in ids if not observed.get(str(n))]
        if missing:
            raise ValidationError(
                f"Anki has no note {_id_text(missing)}. Read the notes again with "
                "anki_find_notes and name ones that exist.")
    return _keep_read({"note_ids": ids}, payload)


def _delete_read(client, payload):
    ids = [int(n) for n in payload["note_ids"]]
    out: Dict[str, Any] = {}
    for n, note in zip(ids, client.notes_info(ids)):
        if not note:
            out[str(n)] = None
            continue
        fields = sorted((note.get("fields") or {}).items(),
                        key=lambda kv: (kv[1] or {}).get("order", 0))
        first = (fields[0][1] or {}).get("value", "") if fields else ""
        out[str(n)] = {"model": note.get("modelName"), "cards": len(note.get("cards") or []),
                       "first": first[:200]}
    return out


def _delete_describe(_db, payload):
    observed = payload.get("observed") or {}
    ids = payload["note_ids"]
    cards = sum(int((observed.get(str(n)) or {}).get("cards") or 0) for n in ids)
    sentence = (f"Delete {_plural(len(ids), 'note')} in Anki, with "
                f"{'their' if len(ids) > 1 else 'its'} {_plural(cards, 'card')} and every "
                "review of them.")
    fields = [{"key": "note_ids", "label": "Notes", "value": _id_text(ids), "kind": "text",
               "editable": False},
              {"key": "cards", "label": "Cards deleted with them", "value": f"{cards:,}",
               "kind": "number", "editable": False}]
    for n in ids[:_SHOWN_NOTES]:
        first = (observed.get(str(n)) or {}).get("first")
        if first:
            fields.append({"key": f"first.{n}", "label": f"Note {n}", "value": first,
                           "kind": "rich", "editable": False})
    return {"sentence": sentence, "fields": fields}


def _delete_apply(client, payload, state):
    ids = [int(n) for n in payload["note_ids"] if state.get(str(n))]
    if ids:
        client.delete_notes(ids)
    return {"note_ids": ids}


def _delete_reconcile(client, payload):
    ids = [int(n) for n in payload["note_ids"]]
    left = [n for n, note in zip(ids, client.notes_info(ids)) if note]
    if left:
        return None
    return {"note_ids": ids}


DELETE_NOTES = Op(
    name="anki.delete_notes", target_kind="anki_note", title="Delete notes in Anki",
    validate=_delete_validate, describe=_delete_describe,
    marks=lambda db, p, r: [], asks_first=True, asks_why=proposal_ops.ASK_REMOVAL,
    remote=RemoteSpec(read=_delete_read, apply=_delete_apply,
                      read_back=lambda client, p, r: {
                          str(n): bool(note) for n, note in zip(
                              p["note_ids"], client.notes_info([int(x) for x in p["note_ids"]]))},
                      reconcile=_delete_reconcile))


# -- an image onto a note ------------------------------------------------------------------

def _image_validate(_db, payload):
    note_id = _ids(payload, "note_id", "note")[0]
    field_name = str(payload.get("field") or "").strip()
    if not field_name:
        raise ValidationError("Name the field the image goes into.")
    filename = str(payload.get("filename") or "")
    if not _IMAGE_NAME.match(filename):
        raise ValidationError("The image's name in Anki is not one WIMI gave it.")
    sha = str(payload.get("sha256") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", sha) or not filename.startswith(f"wimi-{sha[:16]}."):
        raise ValidationError("The image's checksum does not match its name.")
    out: Dict[str, Any] = {"note_id": note_id, "field": field_name, "filename": filename,
                           "sha256": sha, "mime_type": str(payload.get("mime_type") or ""),
                           "bytes": int(payload.get("bytes") or 0)}
    if payload.get("file_uuid"):
        out["file_uuid"] = str(payload["file_uuid"])
    elif payload.get("media_id") not in (None, ""):
        out["media_id"] = int(payload["media_id"])
    else:
        raise ValidationError("WIMI has no copy of this image to send to Anki.")
    alt = payload.get("alt")
    if alt not in (None, ""):
        out["alt"] = " ".join(str(alt).split())[:500]
    source = payload.get("source")
    if isinstance(source, dict):
        out["source"] = {k: str(v)[:500] for k, v in source.items()
                         if k in ("kind", "host", "path", "client", "media_id")}
    observed = payload.get("observed")
    if isinstance(observed, dict):
        note = observed.get("note")
        if not note:
            raise ValidationError(f"Anki has no note {note_id}. Read it again with "
                                  "anki_find_notes and name one that exists.")
        if field_name not in (note.get("fields") or {}):
            raise ValidationError(
                f"The note has no field {field_name}; its fields are "
                f"{', '.join(note.get('all_fields') or [])}.")
        size = len((note["fields"][field_name] or "").encode("utf-8")) + 200
        if size > FIELD_MAX_BYTES:
            raise ValidationError(f"The field {field_name} is full: WIMI writes at most "
                                  f"{FIELD_MAX_BYTES:,} bytes into one field.")
    return _keep_read(out, payload)


def _from_bank(payload) -> bool:
    source = payload.get("source")
    return isinstance(source, dict) and source.get("kind") == "page"


_SOURCE_WORDS = {"page": "copied from the question bank page", "client": "sent by the app",
                 "disk": "a file on this computer", "wimi": "an image WIMI already has"}


def _image_describe(_db, payload):
    source = (payload.get("source") or {}).get("kind")
    label = "Image" + (f". {COPIED_WORDS_LABEL}" if _from_bank(payload) else "")
    fields = [
        {"key": "image", "label": label, "value": payload["filename"], "kind": "text",
         "editable": False},
        {"key": "field", "label": "Field", "value": payload["field"], "kind": "text",
         "editable": False}]
    if payload.get("alt"):
        fields.append({"key": "alt", "label": "Caption", "value": payload["alt"],
                       "kind": "text", "editable": False})
    where = _SOURCE_WORDS.get(source)
    return {"sentence": (f"Add an image{' (' + where + ')' if where else ''} to the field "
                         f"{payload['field']} of note {payload['note_id']} in Anki, tagged "
                         f"{ASSISTANT_TAG}."),
            "fields": fields}


def _image_read(client, payload):
    out = _one_note(client, int(payload["note_id"]))
    note = out.get("note")
    if note is not None:
        # Only the field it changes: an edit to another field since is not
        # what this change was made against.
        out["note"] = {"model": note["model"],
                       "fields": {payload["field"]: note["fields"].get(payload["field"])}
                       if payload["field"] in note["fields"] else {},
                       "all_fields": sorted(note["fields"])}
    name = payload["filename"]
    present = name in client.media_file_names(name)
    out["media"] = {"present": present}
    return out


def _image_digest(state) -> str:
    note = (state or {}).get("note") if isinstance(state, dict) else None
    return remote_digest(note.get("fields") if isinstance(note, dict) else note)


def _image_bytes(payload) -> bytes:
    raw = payload.get("_wimi_image")
    if isinstance(raw, str):
        raw = base64.b64decode(raw)
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise ValueError("WIMI could not read its copy of the image, so nothing was "
                         "changed. Reject it and add the image again.")
    raw = bytes(raw)
    if hashlib.sha256(raw).hexdigest() != payload["sha256"]:
        raise ValueError("WIMI's copy of the image is not the one checked when the "
                         "change was made, so nothing was changed.")
    return raw


def _image_apply(client, payload, state):
    from html import escape
    data = _image_bytes(payload)
    name = payload["filename"]
    stored = False
    if state.get("media", {}).get("present"):
        held = client.retrieve_media_file(name)
        if held is None or hashlib.sha256(held).hexdigest() != payload["sha256"]:
            name = client.store_media_file(name, data)
            stored = True
    else:
        name = client.store_media_file(name, data)
        stored = True
    tag = f'<img src="{escape(name, quote=True)}"'
    if payload.get("alt"):
        tag += f' alt="{escape(payload["alt"], quote=True)}"'
    tag += ">"
    old = ((state.get("note") or {}).get("fields") or {}).get(payload["field"]) or ""
    note_id = int(payload["note_id"])
    client.update_note_fields(note_id, {payload["field"]: old + tag})
    result: Dict[str, Any] = {"note_id": note_id, "field": payload["field"],
                              "filename": name, "stored": stored,
                              **tag_notes_as_assistant(client, [note_id],
                                                       _held(payload, "owned"))}
    if _from_bank(payload):
        result.update(tag_copied(client, [note_id], _owned(payload, "copied_owned")))
    return result


def _image_read_back(client, payload, _result):
    return _image_read(client, payload)


def notes_naming(client, filename: str) -> List[int]:
    """The notes whose fields name ``filename`` (an Anki search for the
    name, which Anki matches inside a field's HTML)."""
    return client.find_notes(f'"{filename}"')


def _image_inverse(client, before, result):
    note_id = int(result["note_id"])
    then = ((before or {}).get("note") or {}).get("fields") or {}
    client.update_note_fields(note_id, {result["field"]: then.get(result["field"]) or ""})
    if result.get("stored") and not notes_naming(client, result["filename"]):
        client.delete_media_file(result["filename"])
    untag_owned(client, result)
    untag_copied(client, result)


def _image_reconcile(client, payload):
    now = _one_note(client, int(payload["note_id"])).get("note")
    if not now:
        return None
    value = now["fields"].get(payload["field"]) or ""
    then = (((payload.get("observed") or {}).get("note") or {}).get("fields") or {}).get(
        payload["field"]) or ""
    if payload["filename"] not in value or payload["filename"] in then:
        return None
    # Whether WIMI stored the file cannot be known now: Undo leaves it.
    return {"note_id": int(payload["note_id"]), "field": payload["field"],
            "filename": payload["filename"], "stored": False,
            "tagged": _tagged_now(client, [int(payload["note_id"])]), "tag_owned": []}


ADD_IMAGE = Op(
    name="anki.add_image_to_note", target_kind="anki_note",
    title="Add an image to a note in Anki", target_key="note_id",
    validate=_image_validate, describe=_image_describe,
    marks=lambda db, p, r: [("anki_note", p["note_id"], p["field"])],
    remote=RemoteSpec(read=_image_read, apply=_image_apply, read_back=_image_read_back,
                      inverse=_image_inverse, reconcile=_image_reconcile,
                      digest=_image_digest))


# -- deleting a media file -----------------------------------------------------------------

def _media_validate(_db, payload):
    name = str(payload.get("filename") or "").strip()
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise ValidationError("Name one file in Anki's media folder (anki_list_media lists them).")
    observed = payload.get("observed")
    if isinstance(observed, dict) and not observed.get("present"):
        raise ValidationError(f"Anki's media folder has no file called {name}.")
    return _keep_read({"filename": name}, payload)


def _media_read(client, payload):
    name = payload["filename"]
    present = name in client.media_file_names(name)
    return {"present": present, "notes": notes_naming(client, name) if present else []}


def _media_describe(_db, payload):
    notes = (payload.get("observed") or {}).get("notes") or []
    sentence = f"Delete the file {payload['filename']} from Anki's media folder."
    if notes:
        sentence += (f" {_plural(len(notes), 'note')} still "
                     f"{'names' if len(notes) == 1 else 'name'} it; "
                     f"{'its' if len(notes) == 1 else 'their'} cards will show a missing "
                     "file.")
    else:
        sentence += " No note names it."
    return {"sentence": sentence, "fields": [
        {"key": "filename", "label": "File", "value": payload["filename"], "kind": "text",
         "editable": False},
        {"key": "notes", "label": "Notes that name it", "value": f"{len(notes):,}",
         "kind": "number", "editable": False}]}


def _media_apply(client, payload, _state):
    client.delete_media_file(payload["filename"])
    return {"filename": payload["filename"]}


def _media_reconcile(client, payload):
    if payload["filename"] in client.media_file_names(payload["filename"]):
        return None
    return {"filename": payload["filename"]}


DELETE_MEDIA = Op(
    name="anki.delete_media_file", target_kind="anki_media",
    title="Delete a file from Anki's media folder",
    validate=_media_validate, describe=_media_describe,
    marks=lambda db, p, r: [], asks_first=True, asks_why=proposal_ops.ASK_REMOVAL,
    remote=RemoteSpec(read=_media_read, apply=_media_apply,
                      read_back=lambda client, p, r: {
                          "present": p["filename"] in client.media_file_names(p["filename"])},
                      reconcile=_media_reconcile))


NOTE_OPERATIONS = (ADD_NOTES, UPDATE_NOTE, DELETE_NOTES, ADD_IMAGE, DELETE_MEDIA)

#: The operations that write card text, for a loop run's metadata-only rule.
TEXT_OPERATIONS = ("anki.add_notes", "anki.update_note")
#: The operation that adds an image. A metadata-only run allows it (owner,
#: #1203 comment 16444: "No, allow images").
IMAGE_OPERATION = "anki.add_image_to_note"


def card_text_given(op_name: str, payload: Dict[str, Any]) -> bool:
    """Whether ``payload`` of ``op_name`` writes any card text."""
    if op_name == "anki.add_notes":
        return any(_has_text((n or {}).get("fields") or {})
                   for n in payload.get("notes") or [] if isinstance(n, dict))
    if op_name == "anki.update_note":
        return _has_text(payload.get("fields") or {})
    return False


def register_all() -> None:
    """Register Wave 4's Anki operations. Idempotent."""
    for op in NOTE_OPERATIONS:
        proposal_ops.register(op)


def unregister_all() -> None:
    for op in NOTE_OPERATIONS:
        proposal_ops.unregister(op.name)
