"""#1268: ``get_current_profile`` said ``"read_only": true`` on every
connection, because it reported the reader connection's policy, and Codex
took it to mean changes were off. It now reports ``changes``, read with the
same methods ``propose()`` reads, so a model is told what the student
allows and the reply can never contradict what a change would do.
"""
from __future__ import annotations

import pytest

from database import MasterDatabase, UserDatabase
from mcp_server import build_server
from mcp_tools.context import stdio_context

from tests.app._mcp_seed import call, seed_profile

pytestmark = pytest.mark.unit


@pytest.fixture
def folder(tmp_path):
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    alice = seed_profile(master, "alice")
    device_id = master.get_device_id()
    master.close()
    return data, alice, device_id


def _set(folder, **switches):
    data, alice, device_id = folder
    db = UserDatabase(alice.db_path, alice.user_id, "alice", device_id=device_id)
    try:
        db.update_device_settings(**switches)
    finally:
        db.close()


def _profile(folder):
    return call(build_server(stdio_context(folder[0], None)), "get_current_profile")


def test_the_reply_no_longer_claims_read_only(folder):
    _set(folder, mcp_write_enabled=True)
    assert "read_only" not in _profile(folder)


@pytest.mark.parametrize("on", [False, True])
def test_wimi_changes_follow_the_write_switch(folder, on):
    _set(folder, mcp_write_enabled=on)
    assert _profile(folder)["changes"]["wimi"] is on


def test_an_anki_change_needs_both_anki_switches(folder):
    _set(folder, assistant_anki_change_enabled=True, assistant_anki_read_enabled=False)
    assert _profile(folder)["changes"] == {"wimi": False, "anki": False,
                                           "anki_reading": False}
    _set(folder, assistant_anki_read_enabled=True)
    assert _profile(folder)["changes"] == {"wimi": False, "anki": True,
                                           "anki_reading": True}


def test_the_write_switch_does_not_open_anki(folder):
    # #1203 Q8: "Let assistants make changes" does not gate Anki.
    _set(folder, mcp_write_enabled=True)
    assert _profile(folder)["changes"] == {"wimi": True, "anki": False,
                                           "anki_reading": False}


def test_a_change_with_the_switch_on_is_filed_not_refused(folder):
    # The reply and propose() read the same switch: with "wimi" true, a change
    # is filed (stdio keeps it pending), never refused as writes_off.
    _set(folder, mcp_write_enabled=True)
    server = build_server(stdio_context(folder[0], None))
    assert call(server, "get_current_profile")["changes"]["wimi"] is True
    reply = call(server, "propose_exam", {"exam_name": "Release check"})
    assert reply.get("code") != "writes_off", reply
    assert reply.get("proposal_id") is not None, reply
