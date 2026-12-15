"""Seed for the #1153 Wave 2 scenarios: an image an assistant added, made
the way WIMI makes it.

* The bytes are saved by ``MediaManager.save_media_from_bytes`` into the
  RUNNING app's media folder for the scenario's profile (the same rule
  ``MainWindow`` uses, ``media_dir_for``), so the grid's thumbnail and the
  card's picture are real files, and a real ``media.add`` /
  ``media.attach`` proposal is filed and applied at once through
  ``apply_direct``, which writes the image, its mapping and its marks in
  one transaction (#1117 Wave 2).
* ``announce`` then hands the open page the ``assistantEvent``
  ``{kind: 'applied', proposal_id, marks}`` that ``announce_applied``
  emits after an in-app apply, through QWebChannel's OWN dispatch
  (``signalEmitted``), so the page's real listener chain runs. That half
  is a stand-in: no MCP tool files an image change until #1153 Wave 3
  (``add_image_to_entry``), whose regression drives the whole path. The
  emission itself is #1117 Wave 2's and is covered there.
"""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Any, Dict

from app.media_manager import MediaManager
from database import proposal_ops
from database.proposal_ops_media import media_dir_for, set_media_dir_resolver
from wimi_test.page import WimiPage

from _helpers.assistant_entry_seed import apply_now


def png_bytes(color=(200, 30, 30), size=(48, 36)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def media_manager(session, db) -> MediaManager:
    """The scenario's own MediaManager over the running app's folder, and
    the media folder resolver ``media.add``'s ``ready`` reads in THIS
    process (``apply_direct`` runs here, on the scenario's connection)."""
    app_data = Path(session.config.app_data_dir).resolve()
    set_media_dir_resolver(media_dir_for(app_data))
    return MediaManager(base_path=app_data, user_id=db.user_id, username=db.username)


def add_image(session, db, entry_id: int, *, name: str = "ecg.png",
              color=(200, 30, 30), caption: str | None = None) -> Dict[str, Any]:
    """An assistant's ``media.add`` on ``entry_id``, applied. Returns
    ``apply_direct``'s answer plus ``proposal_id`` and ``path`` (the file)."""
    proposal_ops.register_builtin_ops()
    mm = media_manager(session, db)
    data = png_bytes(color)
    info = mm.save_media_from_bytes(0, data, name, mime_type="image/png")
    payload = {"entry_id": entry_id, "file_uuid": info.file_uuid,
               "original_filename": name, "mime_type": "image/png",
               "file_size": len(data), "width": 48, "height": 36,
               "sha256": hashlib.sha256(data).hexdigest(),
               "source": {"kind": "client", "client": "Claude Desktop"}}
    if caption:
        payload["caption"] = caption
    out = apply_now(db, "media.add", payload)
    out["path"] = mm.get_media_path(0, info.file_uuid)
    return out


def attach_image(db, media_id: int, entry_id: int) -> Dict[str, Any]:
    """An assistant's ``media.attach`` of an image WIMI has, applied."""
    return apply_now(db, "media.attach", {"media_id": media_id, "entry_id": entry_id})


#: Deliver one ``assistantEvent`` message to every listener on the page,
#: through qwebchannel.js's own dispatch: find the signal's index with a
#: probe connection, then ``signalEmitted`` it as Qt's message would.
_DELIVER_JS = """((message) => {
    const obj = api._bridge;
    const probe = function () {};
    obj.assistantEvent.connect(probe);
    let index = null;
    Object.keys(obj.__objectSignals__ || {}).forEach((k) => {
        if ((obj.__objectSignals__[k] || []).indexOf(probe) >= 0) index = k;
    });
    obj.assistantEvent.disconnect(probe);
    if (index === null) return false;
    obj.signalEmitted(index, [message]);
    return true;
})(%s)"""


def announce(page: WimiPage, outcome: Dict[str, Any]) -> None:
    message = json.dumps({"kind": "applied", "proposal_id": outcome["proposal_id"],
                          "marks": outcome["marks"]})
    assert page.eval_js(_DELIVER_JS % json.dumps(message)) is True, (
        "assistantEvent's signal index was not found on the bridge object")


def mark_key(mapping_id: int) -> str:
    return f".assistant-mark[data-mark-key=\"media-image-mark-{mapping_id}\"]"
