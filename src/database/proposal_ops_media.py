"""Image proposals (#1031 decision 5).

* ``media.set_caption`` -- ``update_media_caption``, the same method the
  entry form's *Edit caption* dialog saves through (#15, #67: never a second
  write path). It adds, changes or clears one image's caption.

The caption is on the image, not on an entry (decision 1), so accepting
changes it on EVERY entry the image is on. The card therefore says how many
entries that is, and shows the caption now beside the caption proposed; the
proposed one is editable. Undo puts back the caption the image had before,
unless the caption has been changed again since (owner's answer 7 on #984).

The assistant reads captions through ``get_entry_detail``; it never writes
one. ``mcp_tools.propose_content.propose_image_caption`` files this.

#1153 Wave 1 adds the two operations an assistant adds an image with
(``docs/planning/ASSISTANT_IMAGES_PLAN.md`` section 2):

* ``media.add`` -- NEW bytes, already checked by ``app.image_intake`` and
  saved as a media file by ``MediaManager`` before the change is filed, put
  on one entry through ``add_entry_media`` (and ``update_media_caption``
  when a caption comes with it). ``ready`` refuses, leaving the change
  pending, while the file is not in this profile's media folder with the
  digest it was filed with. Undo is ``take_back_added_media``: the image
  leaves the entry, and its row goes too unless another entry has it.
  Files are never deleted here: ``app.assistant.media_release`` does that
  after the transaction, once nothing references the file.
* ``media.attach`` -- an image WIMI already has, put on one more entry
  through ``attach_existing_media_to_entry``. Undo is
  ``detach_media_from_entry``; the image and its file stay.

Both may name an entry that exists (``entry_id``) or an entry this batch
also adds (``entry_proposal_id``, an ``entry.create``), which the store
applies first and whose Undo undoes the image first.

Each marks ``("entry", id, "media")``, which wakes the entry form and is
never drawn as a field bubble (``note.attach``'s ``"notes"`` precedent),
and ``("entry_media", mapping_id, None)``: the bubble goes on the image's
place on THIS entry, because a mark on the image itself would show on every
entry the image is on.

#1153 Wave 5 (owner, #1153 comment 15782, "Bank label on bank images
only"): an image ``media.add`` took off the question bank page
(``source.kind == 'page'``) is labelled on its card and on its bubble with
``COPIED_WORDS_LABEL``, *Copied from the question bank by the assistant.
Check it.* (:func:`copied_from_bank`). An image from a file or an app keeps
only the usual *Entered by the AI assistant* mark.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from .exceptions import ValidationError
from .proposal_ops import Op, digest
from .proposal_ops_content import COPIED_WORDS_LABEL, field, int_value, text_value


def _media_row(db, media_id):
    return db.fetchone(
        "SELECT id, caption, user_filename, original_filename FROM entry_media"
        " WHERE id = ?", (media_id,))


def _require_media(db, payload) -> int:
    media_id = int_value(payload, "media_id", "media_id")
    if _media_row(db, media_id) is None:
        raise ValidationError(f"There is no image {media_id}.")
    return media_id


def _image_name(row) -> str:
    return row["user_filename"] or row["original_filename"] or f"image {row['id']}"


def _shows_on(db, media_id) -> str:
    n = db.count_media_entries(media_id)
    if n == 0:
        return "On no entry now: it is only in Browse Existing Images."
    if n == 1:
        return "1 entry."
    return f"{n} entries. The caption is the image's, so it changes on all of them."


def _validate(db, payload):
    from .domains.media import normalise_media_caption
    media_id = _require_media(db, payload)
    if "caption" not in payload:
        raise ValidationError("A caption proposal needs a caption (an empty one clears it).")
    caption = normalise_media_caption(text_value(payload, "caption", "The caption"))
    if caption == _media_row(db, media_id)["caption"]:
        raise ValidationError("The image already has that caption, so the proposal changes nothing.")
    return {"media_id": media_id, "caption": caption}


def _describe(db, payload):
    row = _media_row(db, payload["media_id"])
    now = row["caption"]
    if payload["caption"] is None:
        sentence = "Remove an image's caption."
    elif now:
        sentence = "Change an image's caption."
    else:
        sentence = "Add a caption to an image."
    return {"sentence": sentence, "fields": [
        field("image", "Image", _image_name(row)),
        field("now_caption", "Caption now", now or "No caption"),
        field("caption", "Caption proposed", payload["caption"] or "", editable=True),
        field("shows_on", "Shows on", _shows_on(db, payload["media_id"])),
    ]}


def _caption_now(db, media_id):
    row = _media_row(db, media_id)
    return None if row is None else {"caption": row["caption"]}


def _fingerprint(db, payload):
    return digest("media.set_caption", payload["media_id"],
                  _caption_now(db, payload["media_id"]))


def _capture(db, payload):
    return _caption_now(db, payload["media_id"])


def _apply(db, payload, _dependency):
    db.update_media_caption(payload["media_id"], payload["caption"])
    return {"media_id": payload["media_id"]}


def _applied_state(db, payload, result):
    return digest("media.set_caption.after", result["media_id"],
                  _caption_now(db, result["media_id"]))


def _inverse(db, before, result):
    db.update_media_caption(result["media_id"], (before or {}).get("caption"))


# =============================================================================
# #1153: media.add and media.attach
# =============================================================================

MEDIA_ADD_OP = "media.add"
MEDIA_ATTACH_OP = "media.attach"
ENTRY_CREATE_OP = "entry.create"

#: The types an assistant may add, and the extension each is stored under.
#: The database layer imports nothing from ``app``, so this is a copy of
#: ``app.image_intake.ASSISTANT_IMAGE_TYPES`` (itself a copy of
#: ``app.media_manager.SUPPORTED_MIME_TYPES``); a test ties all three.
ASSISTANT_IMAGE_TYPES: Dict[str, str] = {
    'image/png': '.png',
    'image/jpeg': '.jpg',
    'image/gif': '.gif',
    'image/webp': '.webp',
    'image/bmp': '.bmp',
    'image/svg+xml': '.svg',
}

#: Where an image came from (``app.image_intake.SOURCE_KINDS``).
SOURCE_KINDS = ('page', 'client', 'disk')

#: The longest stored name (``app.image_intake.MAX_NAME_CHARS``).
_MAX_NAME = 255
_SHA256 = re.compile(r'^[0-9a-f]{64}$')
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')

_media_dir_resolver: Optional[Callable[[Any], Path]] = None


def set_media_dir_resolver(fn: Optional[Callable[[Any], Path]]) -> None:
    """Register ``fn(db) -> Path``, the folder this process keeps ``db``'s
    profile's images in (``MasterDatabase.media_dir_for``'s rule,
    ``{app_data}/media/user_{id}_{username}``). ``MainWindow`` and
    ``mcp_server.build_server`` each register one with their own app data
    folder. ``None`` removes it; without one ``media.add`` is never ready."""
    global _media_dir_resolver
    _media_dir_resolver = fn


def media_dir_resolver() -> Optional[Callable[[Any], Path]]:
    return _media_dir_resolver


def media_dir_for(app_data_dir) -> Callable[[Any], Path]:
    """The resolver for a process whose app data folder is ``app_data_dir``."""
    base = Path(app_data_dir)
    return lambda db: base / "media" / f"user_{db.user_id}_{db.username}"


def _entry_row(db, entry_id):
    """The entry, when it exists and is this profile's."""
    return db.fetchone(
        "SELECT qe.id, qe.question_id, rs.session_name FROM question_entries qe"
        " JOIN review_sessions rs ON rs.id = qe.review_session_id"
        " WHERE qe.id = ? AND rs.user_id = ?", (entry_id, db.user_id))


def _entry_target(db, payload) -> Dict[str, Optional[int]]:
    """Exactly one of ``entry_id`` (an entry that exists) or
    ``entry_proposal_id`` (an ``entry.create`` in this batch)."""
    from .proposal_ops_pending import require
    entry_id = int_value(payload, "entry_id", "entry_id", required=False)
    entry_pid = int_value(payload, "entry_proposal_id", "entry_proposal_id",
                          required=False)
    if (entry_id is None) == (entry_pid is None):
        raise ValidationError(
            "Name the entry the image goes on: entry_id for an entry that "
            "exists, or entry_proposal_id for an entry this conversation "
            "also adds.")
    if entry_id is not None:
        if _entry_row(db, entry_id) is None:
            raise ValidationError(f"There is no entry {entry_id}.")
    else:
        require(db, entry_pid, ENTRY_CREATE_OP, "a proposed entry")
    return {"entry_id": entry_id, "entry_proposal_id": entry_pid}


def _target_entry_id(payload, dependency) -> int:
    from .proposal_ops_pending import made
    if payload.get("entry_id") is not None:
        return int(payload["entry_id"])
    return made(dependency, "entry_id", "entry")


def _entry_line(db, payload) -> str:
    if payload.get("entry_id") is not None:
        row = _entry_row(db, payload["entry_id"])
        if row is None:
            return "an entry that is no longer there"
        qid = f", question {row['question_id']}" if row["question_id"] else ""
        return f"Entry {row['id']} ({row['session_name'] or 'Untitled session'}{qid})"
    return "a new entry this batch also adds; it is made first"


def _entry_anchor(db, payload):
    """What the entry half of a fingerprint reads."""
    if payload.get("entry_id") is not None:
        return ("entry", payload["entry_id"], _entry_row(db, payload["entry_id"]) is not None)
    return ("proposal", payload.get("entry_proposal_id"))


def _mapping(db, entry_id, media_id):
    return db.fetchone(
        "SELECT id, is_active FROM entry_media_mapping"
        " WHERE question_entry_id = ? AND media_id = ?", (entry_id, media_id))


def _image_state(db, media_id):
    row = db.fetchone(
        "SELECT file_uuid, caption, user_filename, linked_subject_ids, dimension_id"
        " FROM entry_media WHERE id = ?", (media_id,))
    return None if row is None else dict(row)


def _source_line(source: Dict[str, Any]) -> str:
    kind = source.get("kind")
    if kind == "page":
        return f"the question bank page at {source.get('host') or 'an unknown site'}"
    if kind == "client":
        return f"{source.get('client') or 'An app'} sent it"
    return f"a file on this computer: {source.get('path') or 'unknown path'}"


def _size_line(payload) -> str:
    kind = (payload.get("mime_type") or "").split("/")[-1].split("+")[0].upper()
    size = payload.get("file_size") or 0
    amount = f"{size / 1024:.0f} KB" if size >= 1024 else f"{size} bytes"
    if payload.get("width") and payload.get("height"):
        return f"{kind}, {payload['width']} x {payload['height']}, {amount}"
    return f"{kind}, {amount}"


# -- media.add -----------------------------------------------------------------

def _add_validate(db, payload):
    from .domains.media import normalise_media_caption
    out: Dict[str, Any] = dict(_entry_target(db, payload))
    file_uuid = payload.get("file_uuid")
    try:
        canonical = str(uuid.UUID(str(file_uuid)))
    except (TypeError, ValueError):
        canonical = None
    if not isinstance(file_uuid, str) or canonical != file_uuid:
        raise ValidationError("file_uuid must be the id the saved image file was given.")
    if db.fetchone("SELECT 1 FROM entry_media WHERE file_uuid = ?", (file_uuid,)):
        raise ValidationError("That image file is already in WIMI; it cannot be added twice.")
    out["file_uuid"] = file_uuid
    name = text_value(payload, "original_filename", "The image's name", required=True,
                      limit=_MAX_NAME)
    if _CONTROL.search(name) or "/" in name or "\\" in name:
        raise ValidationError("The image's name must be a file name, not a path.")
    out["original_filename"] = name.strip()
    mime_type = payload.get("mime_type")
    if mime_type not in ASSISTANT_IMAGE_TYPES:
        raise ValidationError(
            "WIMI accepts PNG, JPEG, GIF, WebP, BMP and SVG images.")
    out["mime_type"] = mime_type
    out["file_size"] = int_value(payload, "file_size", "file_size", minimum=1)
    for key in ("width", "height"):
        out[key] = int_value(payload, key, key, required=False, minimum=1)
    sha = payload.get("sha256")
    if not isinstance(sha, str) or not _SHA256.match(sha):
        raise ValidationError("sha256 must be the image's SHA-256, in lower-case hex.")
    out["sha256"] = sha
    source = payload.get("source")
    if not isinstance(source, dict) or source.get("kind") not in SOURCE_KINDS:
        raise ValidationError(
            "source must say where the image came from: kind 'page', 'client' or 'disk'.")
    clean_source = {"kind": source["kind"]}
    for key in ("host", "client", "path"):
        if source.get(key) is not None:
            clean_source[key] = text_value(source, key, f"source {key}", limit=2000)
    out["source"] = clean_source
    out["caption"] = normalise_media_caption(text_value(payload, "caption", "The caption"))
    return out


def copied_from_bank(payload) -> bool:
    """Whether ``media.add``'s image was copied off the question bank page
    (#1153 comment 15782): only then does it carry ``COPIED_WORDS_LABEL``."""
    source = (payload or {}).get("source")
    return isinstance(source, dict) and source.get("kind") == "page"


def _add_describe(db, payload):
    label = f"Image. {COPIED_WORDS_LABEL}" if copied_from_bank(payload) else "Image"
    return {"sentence": "Add an image to an entry.", "fields": [
        field("image", label, payload["original_filename"], kind="image",
              file_uuid=payload["file_uuid"]),
        field("entry", "Entry", _entry_line(db, payload)),
        field("source", "From", _source_line(payload.get("source") or {})),
        field("size", "Size", _size_line(payload)),
        field("caption", "Caption", payload.get("caption") or "", editable=True),
    ]}


def _add_fingerprint(db, payload):
    used = bool(db.fetchone("SELECT 1 FROM entry_media WHERE file_uuid = ?",
                            (payload["file_uuid"],)))
    return digest(MEDIA_ADD_OP, _entry_anchor(db, payload), payload["file_uuid"], used)


def stored_file(db, payload) -> Optional[Path]:
    """Where ``media.add``'s file is in this profile's media folder, or None
    when no resolver is registered."""
    resolver = _media_dir_resolver
    if resolver is None:
        return None
    ext = ASSISTANT_IMAGE_TYPES.get(payload.get("mime_type"), "")
    return Path(resolver(db)) / f"{payload['file_uuid']}{ext}"


def _add_ready(db, payload):
    path = stored_file(db, payload)
    if path is None or not path.is_file():
        raise ValidationError(
            "The image file is not on this computer, so it cannot be added "
            "here. Reject it, or accept it where the image was saved.")
    digest_now = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest_now != payload["sha256"]:
        raise ValidationError(
            "The image file on this computer is not the one the assistant "
            "sent, so it cannot be added. Reject it.")


def _add_apply(db, payload, dependency):
    entry_id = _target_entry_id(payload, dependency)
    media = db.add_entry_media(entry_id, payload["file_uuid"],
                               original_filename=payload["original_filename"],
                               mime_type=payload["mime_type"],
                               file_size_bytes=payload["file_size"])
    if payload.get("caption"):
        db.update_media_caption(media.id, payload["caption"])
    mapping = _mapping(db, entry_id, media.id)
    return {"media_id": media.id, "entry_id": entry_id, "mapping_id": mapping["id"],
            "file_uuid": payload["file_uuid"]}


def _add_state(db, payload, result):
    mapping = _mapping(db, result["entry_id"], result["media_id"])
    return digest("media.add.after", _image_state(db, result["media_id"]),
                  bool(mapping and mapping["is_active"]))


def _add_inverse(db, _before, result):
    return db.take_back_added_media(result["media_id"], result["entry_id"])


def _add_marks(db, payload, result):
    marks = [("entry", result["entry_id"], "media"),
             ("entry_media", result["mapping_id"], None)]
    if payload.get("caption"):
        marks.append(("media", result["media_id"], "caption"))
    return marks


# -- media.attach --------------------------------------------------------------

def _owned_media(db, media_id):
    return db.fetchone(
        "SELECT id, user_filename, original_filename, user_id FROM entry_media"
        " WHERE id = ? AND user_id = ?", (media_id, db.user_id))


def _attach_validate(db, payload):
    media_id = int_value(payload, "media_id", "media_id")
    if _owned_media(db, media_id) is None:
        raise ValidationError(f"There is no image {media_id}.")
    out = {"media_id": media_id, **_entry_target(db, payload)}
    if out["entry_id"] is not None:
        mapping = _mapping(db, out["entry_id"], media_id)
        if mapping is not None and mapping["is_active"]:
            raise ValidationError("The image is already on that entry.")
    return out


def _attach_describe(db, payload):
    row = _owned_media(db, payload["media_id"])
    name = _image_name(row) if row else f"image {payload['media_id']}"
    return {"sentence": "Put an image WIMI already has on an entry.", "fields": [
        field("image", "Image", name, kind="image",
              file_uuid=_image_state(db, payload["media_id"])["file_uuid"]
              if row else None),
        field("entry", "Entry", _entry_line(db, payload)),
        field("shows_on", "Already on", _shows_on(db, payload["media_id"])),
    ]}


def _attach_fingerprint(db, payload):
    mapping = None
    if payload.get("entry_id") is not None:
        row = _mapping(db, payload["entry_id"], payload["media_id"])
        mapping = None if row is None else (row["id"], bool(row["is_active"]))
    return digest(MEDIA_ATTACH_OP, _entry_anchor(db, payload), payload["media_id"],
                  _owned_media(db, payload["media_id"]) is not None, mapping)


def _attach_capture(db, payload):
    """Whether an inactive (entry, image) row was there to re-activate. The
    apply records the same in its result, because with entry_proposal_id
    the entry is only known once the dependency has been applied."""
    if payload.get("entry_id") is None:
        return {"had_mapping": False}
    return {"had_mapping": _mapping(db, payload["entry_id"], payload["media_id"]) is not None}


def _attach_apply(db, payload, dependency):
    entry_id = _target_entry_id(payload, dependency)
    had_mapping = _mapping(db, entry_id, payload["media_id"]) is not None
    if not db.attach_existing_media_to_entry(payload["media_id"], entry_id):
        raise ValidationError("The image is already on that entry.")
    mapping = _mapping(db, entry_id, payload["media_id"])
    return {"media_id": payload["media_id"], "entry_id": entry_id,
            "mapping_id": mapping["id"], "mapping_was_new": not had_mapping}


def _attach_state(db, payload, result):
    mapping = _mapping(db, result["entry_id"], result["media_id"])
    return digest("media.attach.after", _image_state(db, result["media_id"]) is not None,
                  bool(mapping and mapping["is_active"]))


def _attach_inverse(db, _before, result):
    db.take_back_attached_media(result["media_id"], result["entry_id"],
                                mapping_was_new=bool(result.get("mapping_was_new")))


def _attach_marks(db, payload, result):
    return [("entry", result["entry_id"], "media"),
            ("entry_media", result["mapping_id"], None)]


OPERATIONS = (
    Op(name="media.set_caption", target_kind="media", title="An image's caption",
       validate=_validate, describe=_describe, fingerprint=_fingerprint,
       capture=_capture, apply=_apply, applied_state=_applied_state,
       inverse=_inverse, target_key="media_id",
       marks=lambda db, p, r: [("media", r["media_id"], "caption")]),
    Op(name=MEDIA_ADD_OP, target_kind="entry", title="An image added to an entry",
       validate=_add_validate, describe=_add_describe, fingerprint=_add_fingerprint,
       capture=lambda db, p: None, apply=_add_apply, applied_state=_add_state,
       inverse=_add_inverse, target_key="entry_id", ready=_add_ready,
       marks=_add_marks),
    Op(name=MEDIA_ATTACH_OP, target_kind="media",
       title="An image put on another entry",
       validate=_attach_validate, describe=_attach_describe,
       fingerprint=_attach_fingerprint, capture=_attach_capture,
       apply=_attach_apply, applied_state=_attach_state,
       inverse=_attach_inverse, target_key="media_id", marks=_attach_marks),
)
