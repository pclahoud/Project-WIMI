"""#1258: the "Changing things is off" notice names Anki while an assistant
can change it.

Owner, #1258 comment 17055 ("Name the exception"): "Let assistants make
changes" (``mcp_write_enabled``) does not gate Anki (#1203 Q8), so while the
Anki change switch is on the notice reads "... Anki is separate: assistants
can still change your Anki cards." and with it off the sentence is unchanged.
A change needs the read switch too, so "on" here is both of m062's switches.

The bridge half: both payloads carry ``anki_changes_on``, and an Anki switch
saved in Settings tells the panel at once (``switches_changed``). The pages
are driven in ``test_writes_off_notice_names_anki`` (scenarios).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.app.test_assistant_panel import World

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src"
ANKI_SENTENCE = "Anki is separate: assistants can still change your Anki cards."


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path, writes=False)
    yield w
    w.close()


def _panel(world):
    return json.loads(world.panel.getPanelState())["data"]


def _settings(world):
    return json.loads(world.bridge.getAssistantSettings())["data"]


def test_off_until_both_anki_switches_are_on(world):
    assert _panel(world)["anki_changes_on"] is False
    assert _settings(world)["anki_changes_on"] is False
    world.bridge.setAssistantAnkiReadEnabled(True)
    assert _panel(world)["anki_changes_on"] is False, "reading alone changes nothing"
    world.bridge.setAssistantAnkiChangeEnabled(True)
    assert _panel(world)["anki_changes_on"] is True
    assert _settings(world)["anki_changes_on"] is True
    # Reading off keeps the change switch's own value, and stops changes.
    world.bridge.setAssistantAnkiReadEnabled(False)
    assert world.user_db.is_assistant_anki_change_enabled() is True
    assert _panel(world)["anki_changes_on"] is False
    assert _settings(world)["anki_changes_on"] is False


def test_it_does_not_follow_the_write_switch(world):
    world.bridge.setAssistantAnkiReadEnabled(True)
    world.bridge.setAssistantAnkiChangeEnabled(True)
    assert _panel(world)["write_enabled"] is False
    reply = json.loads(world.panel.setWriteEnabled(True))["data"]
    assert reply == {"write_enabled": True, "anki_changes_on": True}
    reply = json.loads(world.panel.setWriteEnabled(False))["data"]
    assert reply == {"write_enabled": False, "anki_changes_on": True}


def test_an_anki_switch_saved_in_settings_tells_the_panel(world):
    told = []

    class Panel:
        def switches_changed(self):
            told.append(True)

    class Controller:
        bridge = Panel()

    world.bridge._assistant_panel_controller = Controller()
    world.bridge.setAssistantAnkiReadEnabled(True)
    world.bridge.setAssistantAnkiChangeEnabled(True)
    world.bridge.setAssistantAnkiChangeEnabled(False)
    assert len(told) == 3
    # Reading off stops changes too, so it tells the panel as well.
    world.bridge.setAssistantAnkiReadEnabled(False)
    assert len(told) == 4


def test_the_panel_event_asks_the_page_to_reread(world):
    events = []
    world.panel.assistantPanelEvent.connect(events.append)
    world.panel.switches_changed()
    assert [json.loads(e) for e in events] == [{"kind": "switches_changed"}]


def test_both_pages_carry_the_owners_sentence():
    panel = (SRC / "web" / "js" / "assistant.js").read_text(encoding="utf-8")
    settings = (SRC / "web" / "js" / "settings_assistant.js").read_text(encoding="utf-8")
    assert ANKI_SENTENCE in panel and ANKI_SENTENCE in settings
    assert "case 'switches_changed':" in panel
