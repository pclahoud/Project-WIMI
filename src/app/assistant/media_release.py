"""Remove the image files an assistant's change no longer needs (#1153).

An assistant's image becomes a normal media file BEFORE its ``media.add``
change (or, #1203 Wave 4, its ``anki.add_image_to_note`` change) is recorded (``docs/planning/ASSISTANT_IMAGES_PLAN.md`` section 4),
because the bytes have to be checked and stored somewhere the change can
point at. Database transactions never touch files: a file deleted inside a
transaction that then rolls back cannot be put back. So when a change is
rejected, goes stale, fails or is undone, its file stays on disk until this
module removes it, after the transaction has committed.

:func:`release_assistant_media_files` looks at ``media.add`` rows that are

* rejected, stale, failed or undone, or
* applied, but whose image row is gone (its entry was deleted, and the
  ``question_entry_id ... ON DELETE CASCADE`` took the image with it),

and deletes each such row's file **only when no ``entry_media`` row names
that file**, and no pending or applied ``media.add`` still names it. A
pending change (a stdio client's, waiting for the student) keeps its file.
``MediaManager.cleanup_orphaned_media`` is deliberately not used: it would
delete every unreferenced file, the student's own legacy ones included.

It runs after the transaction in the bridge's undo and reject slots, for the
proposals involved; in the add tools, after an outcome that is neither
applied nor pending (Wave 3); and once whenever a profile is opened, for
everything, to catch a crash between a commit and the delete.

Qt-free, and it imports nothing from ``database``: it takes the profile's
``UserDatabase`` and ``MediaManager`` as arguments.
"""
from __future__ import annotations

import json
import logging
from typing import Iterable, List, Optional

logger = logging.getLogger(__name__)

MEDIA_ADD_OP = "media.add"

#: #1203 Wave 4: an image an assistant sends into Anki is saved as a WIMI
#: media file first, like ``media.add``'s, and needs it only until Anki holds
#: its copy, so an APPLIED Anki change releases it too.
ANKI_IMAGE_OP = "anki.add_image_to_note"

#: Every operation whose payload's ``file_uuid`` names an assistant's file.
IMAGE_FILE_OPS = (MEDIA_ADD_OP, ANKI_IMAGE_OP)

def files_to_release(db, proposal_ids: Optional[Iterable[int]] = None) -> List[str]:
    """The ``file_uuid`` of each ``media.add`` file that may be deleted now:
    its change is finished (or applied with its image gone) and nothing
    references the file. ``proposal_ids`` limits the look to those rows;
    None looks at every ``media.add`` row."""
    params: list = list(IMAGE_FILE_OPS)
    where = f"op IN ({','.join('?' * len(IMAGE_FILE_OPS))})"
    if proposal_ids is not None:
        ids = sorted({int(i) for i in proposal_ids})
        if not ids:
            return []
        where += f" AND id IN ({','.join('?' * len(ids))})"
        params.extend(ids)
    rows = db.fetchall(
        f"SELECT id, status, payload_json FROM assistant_proposals WHERE {where}",
        tuple(params))
    out: List[str] = []
    for row in rows:
        try:
            file_uuid = (json.loads(row["payload_json"] or "{}") or {}).get("file_uuid")
        except (TypeError, ValueError):
            continue
        if not isinstance(file_uuid, str) or not file_uuid or file_uuid in out:
            continue
        if db.fetchone("SELECT 1 FROM entry_media WHERE file_uuid = ?", (file_uuid,)):
            continue  # an image row still uses it (an applied add, or anything else)
        if _still_wanted(db, file_uuid):
            continue  # a pending add (this row or another) still needs it
        out.append(file_uuid)
    return out


def _still_wanted(db, file_uuid: str) -> bool:
    """Whether a PENDING ``media.add`` names ``file_uuid``: the student has
    not answered it yet, so its file must stay. (An applied one is protected
    by its image row; one whose image row is gone needs the file no more.)"""
    for row in db.fetchall(
            "SELECT status, payload_json FROM assistant_proposals"
            f" WHERE op IN ({','.join('?' * len(IMAGE_FILE_OPS))}) AND status = 'pending'",
            IMAGE_FILE_OPS):
        try:
            if (json.loads(row["payload_json"] or "{}") or {}).get("file_uuid") == file_uuid:
                return True
        except (TypeError, ValueError):
            continue
    return False


def release_assistant_media_files(db, media_manager,
                                  proposal_ids: Optional[Iterable[int]] = None) -> List[str]:
    """Delete the files :func:`files_to_release` names, through
    ``media_manager.delete_media``. Never raises: a file that cannot be
    deleted is logged and left for the next sweep. Returns the ``file_uuid``
    of each file deleted."""
    if db is None or media_manager is None:
        return []
    try:
        candidates = files_to_release(db, proposal_ids)
    except Exception as exc:  # noqa: BLE001 - a sweep must never break its caller
        logger.warning("Could not look for assistant image files to remove: %s", exc)
        return []
    deleted: List[str] = []
    for file_uuid in candidates:
        try:
            if media_manager.delete_media(0, file_uuid):
                deleted.append(file_uuid)
        except OSError as exc:
            logger.warning("Could not remove the assistant's image file %s: %s",
                           file_uuid, exc)
    if deleted:
        logger.info("Removed %d image file(s) no assistant change needs any more.",
                    len(deleted))
    return deleted


def proposal_ids_of_batch(db, batch_id: int) -> List[int]:
    """Every proposal in ``batch_id``: what a batch's undo touched."""
    return [r["id"] for r in db.fetchall(
        "SELECT id FROM assistant_proposals WHERE batch_id = ?", (int(batch_id),))]


# =============================================================================
# The media hop's work (#1153 Wave 3)
# =============================================================================
#
# ``mcp_tools.images`` saves an assistant's image, and removes one it no
# longer needs, through ``ServerContext.media``: a callable ``media(action,
# args)``. The panel and the in-app server run it on WIMI's GUI thread with
# the window's own ``UserDatabase`` and ``MediaManager``
# (``AssistantPanelBridge._media_hop``,
# ``McpServerBridgeMixin._outside_media_hop``); stdio, which has no window,
# runs it in its own process with a ``MediaManager`` for the served profile.
# Either way the work is this one function, so the two cannot drift.

#: The actions ``media(action, args)`` takes.
MEDIA_ACTIONS = ("save", "release", "discard")


def media_op(db, media_manager, action: str, args: dict) -> dict:
    """One media hop action, on ``db``'s profile.

    * ``save`` -- ``{data: bytes, name, mime_type}``: write the bytes as a
      new media file through ``MediaManager.save_media_from_bytes`` (the
      upload path: UUID name, thumbnail), passing the type
      ``app.image_intake`` sniffed, so the name never decides it. Answers
      ``{ok, file_uuid}``.
    * ``release`` -- ``{proposal_ids}``: :func:`release_assistant_media_files`
      for those changes. Answers ``{ok, deleted}``.
    * ``discard`` -- ``{file_uuid}``: delete a file just saved for a change
      that was never recorded (the call was refused after the save). Only
      when no ``entry_media`` row names it and no pending ``media.add``
      does. Answers ``{ok, deleted}``.
    """
    if media_manager is None:
        return {"ok": False, "code": "no_media_folder",
                "message": "WIMI has no image folder for this profile open."}
    if action == "save":
        info = media_manager.save_media_from_bytes(
            0, bytes(args["data"]), str(args.get("name") or "image"),
            mime_type=args.get("mime_type"))
        return {"ok": True, "file_uuid": info.file_uuid}
    if action == "release":
        return {"ok": True, "deleted": release_assistant_media_files(
            db, media_manager, args.get("proposal_ids") or [])}
    if action == "discard":
        file_uuid = str(args.get("file_uuid") or "")
        if (not file_uuid
                or db.fetchone("SELECT 1 FROM entry_media WHERE file_uuid = ?", (file_uuid,))
                or _still_wanted(db, file_uuid)):
            return {"ok": True, "deleted": []}
        try:
            gone = media_manager.delete_media(0, file_uuid)
        except OSError as exc:
            logger.warning("Could not remove the assistant's image file %s: %s",
                           file_uuid, exc)
            gone = False
        return {"ok": True, "deleted": [file_uuid] if gone else []}
    return {"ok": False, "code": "bad_action",
            "message": f"Unknown media action {action!r}."}
