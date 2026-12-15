"""#1153 Wave 1: the bridge removes an assistant's image file after the
student's decision has committed (plan section 5).

``rejectProposal``, ``undoAssistantProposal`` and ``undoAssistantBatch`` each
release the image files the proposals they touched no longer need, through
the bridge's own ``media_manager``; a pending change keeps its file.

Run with: pytest tests/app/test_assistant_media_release_bridge.py --no-cov -v
"""
from __future__ import annotations

import hashlib
import io
import json

import pytest

from app.bridge import DatabaseBridge
from app.media_manager import MediaManager
from database import UserDatabase, proposal_ops
from database.proposal_ops_media import (
    media_dir_for, media_dir_resolver, set_media_dir_resolver,
)
from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit


@pytest.fixture
def setup(tmp_path):
    proposal_ops.register_builtin_ops()
    app_data = tmp_path / "app_data"
    app_data.mkdir()
    previous = media_dir_resolver()
    set_media_dir_resolver(media_dir_for(app_data))
    db = UserDatabase(tmp_path / "b.db", 1, "bea")
    s = seed(db)
    entry = db.create_question_entry(s["session"].id, "A", "B", question_id="Q1").id
    mm = MediaManager(base_path=app_data, user_id=1, username="bea")
    bridge = DatabaseBridge(master_db=None, user_db=db)
    bridge.media_manager = mm
    yield {"db": db, "mm": mm, "bridge": bridge, "entry": entry}
    db.close()
    set_media_dir_resolver(previous)


def _file(setup):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), (9, 9, 9)).save(buf, "PNG")
    data = buf.getvalue()
    info = setup["mm"].save_media_from_bytes(0, data, "x.png", mime_type="image/png")
    filed = setup["db"].create_proposal("media.add", {
        "entry_id": setup["entry"], "file_uuid": info.file_uuid,
        "original_filename": "x.png", "mime_type": "image/png",
        "file_size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        "source": {"kind": "client"}})
    return info, filed


def _ok(reply):
    out = json.loads(reply)
    assert out["success"], out
    return out.get("data")


def test_reject_removes_the_file(setup):
    info, filed = _file(setup)
    _ok(setup["bridge"].rejectProposal(json.dumps({"id": filed["proposal_id"]})))
    assert not info.file_path.exists()


def test_undo_of_one_change_removes_the_file(setup):
    info, filed = _file(setup)
    assert setup["db"].apply_direct(filed["proposal_id"])["status"] == "applied"
    assert info.file_path.exists()
    _ok(setup["bridge"].undoAssistantProposal(filed["proposal_id"]))
    assert not info.file_path.exists()


def test_undo_of_a_batch_removes_the_file(setup):
    info, filed = _file(setup)
    setup["db"].apply_direct(filed["proposal_id"])
    _ok(setup["bridge"].undoAssistantBatch(filed["batch_id"]))
    assert not info.file_path.exists()


def test_a_refused_undo_removes_nothing(setup):
    info, filed = _file(setup)
    out = setup["db"].apply_direct(filed["proposal_id"])
    setup["db"].update_media_caption(out["result"]["media_id"], "mine")
    reply = json.loads(setup["bridge"].undoAssistantProposal(filed["proposal_id"]))
    assert reply["success"] is False
    assert info.file_path.exists()


def test_accepting_an_applied_image_keeps_its_file(setup):
    info, filed = _file(setup)
    _ok(setup["bridge"].acceptProposals(json.dumps({"ids": [filed["proposal_id"]]})))
    assert info.file_path.exists()


def test_without_a_media_manager_nothing_breaks(setup):
    info, filed = _file(setup)
    setup["bridge"].media_manager = None
    _ok(setup["bridge"].rejectProposal(json.dumps({"id": filed["proposal_id"]})))
    assert info.file_path.exists()  # left for the next profile-open sweep
