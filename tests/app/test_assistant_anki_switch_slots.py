"""Settings, WIMI's two Anki switches, at the bridge (#1203 Wave 2).

The student's own control: ``setAssistantAnkiReadEnabled`` and
``setAssistantAnkiChangeEnabled`` write m062's columns for this computer,
the change switch is refused while reading is off (a change starts with a
read), and no MCP or screen tool reaches either slot.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.bridge import DatabaseBridge
from database.user_db import UserDatabase

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src"


@pytest.fixture
def bridge(tmp_path):
    db = UserDatabase(tmp_path / "s.db", user_id=1, username="s")
    yield DatabaseBridge(master_db=None, user_db=db)
    db.close()


def _reply(raw):
    return json.loads(raw)


def test_both_are_off_and_in_the_settings_payload(bridge):
    data = _reply(bridge.getAssistantSettings())["data"]
    assert data["anki_read_enabled"] is False and data["anki_change_enabled"] is False


def test_change_is_refused_while_reading_is_off(bridge):
    reply = _reply(bridge.setAssistantAnkiChangeEnabled(True))
    assert reply["success"] is False and "read your Anki cards" in reply["error"]
    assert bridge.user_db.is_assistant_anki_change_enabled() is False


def test_the_slots_write_this_computers_switches_and_nothing_else(bridge):
    data = _reply(bridge.setAssistantAnkiReadEnabled(True))["data"]
    assert data["anki_read_enabled"] is True and data["anki_change_enabled"] is False
    data = _reply(bridge.setAssistantAnkiChangeEnabled(True))["data"]
    assert data["anki_change_enabled"] is True
    db = bridge.user_db
    assert db.is_assistant_anki_read_enabled() and db.is_assistant_anki_change_enabled()
    assert not db.is_mcp_write_enabled()
    assert not db.get_device_settings().anki_integration_enabled
    # Turning reading off keeps the change switch's own value; a change
    # needs both, so it is stopped anyway (the tools ask both).
    data = _reply(bridge.setAssistantAnkiReadEnabled(False))["data"]
    assert data["anki_read_enabled"] is False and data["anki_change_enabled"] is True
    assert _reply(bridge.setAssistantAnkiChangeEnabled(False))["data"][
        "anki_change_enabled"] is False


def test_no_profile_is_a_sentence():
    b = DatabaseBridge(master_db=None, user_db=None)
    assert _reply(b.setAssistantAnkiReadEnabled(True))["success"] is False
    assert _reply(b.setAssistantAnkiChangeEnabled(True))["success"] is False


def test_no_tool_writes_either_switch():
    """Only the student's own slots write them: nothing under mcp_tools or
    app/assistant names a write of either column."""
    for root in (SRC / "mcp_tools", SRC / "app" / "assistant"):
        for path in root.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for column in ("assistant_anki_read_enabled=", "assistant_anki_change_enabled="):
                assert column not in text, f"{path} writes {column}"
