"""#1095: the student chooses how many steps WIMI may take in one turn.

Owner, 2026-11-22 (#1095 comment 14725): one limit for every step in a turn,
5 to 500, 50 by default, and a pop-up when a turn reaches it saying the
number can be changed. The value is ``user_preferences.assistant_step_limit``
(m055, NULL meaning 50), checked in ``PreferencesMixin``; Settings, Assistant
saves it through ``setAssistantStepLimit``; the panel bridge reads it on the
GUI thread when each turn starts and hands it to ``AssistantJobs`` with the
turn, because the jobs thread imports no database.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.assistant.loop import DEFAULT_STEP_CAP, STEP_CAP_MESSAGE
from database.domains.preferences import PREFERENCE_REFUSALS, PreferencesMixin
from database.exceptions import ValidationError
from tests.app._assistant_fakes import openai_tool_reply
from tests.app.test_assistant_panel import World

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)  # no step_cap override: the profile's value decides
    yield w
    w.close()


# -- the value ----------------------------------------------------------------

def test_the_default_is_fifty_in_both_places():
    assert DEFAULT_STEP_CAP == PreferencesMixin.ASSISTANT_STEP_LIMIT_DEFAULT == 50
    assert PreferencesMixin.ASSISTANT_STEP_LIMIT_RANGE == (5, 500)


def test_an_unset_limit_reads_fifty_and_the_ends_of_the_range_are_kept(world):
    db = world.user_db
    assert db.get_assistant_step_limit() == 50
    assert db.set_assistant_step_limit(5) == 5
    assert db.get_assistant_step_limit() == 5
    assert db.set_assistant_step_limit(500) == 500
    assert db.set_assistant_step_limit(None) == 50
    assert db.fetchone("SELECT assistant_step_limit FROM user_preferences "
                       "WHERE user_id = ?", (db.user_id,))["assistant_step_limit"] is None


@pytest.mark.parametrize("bad", [4, 501, 0, -5, True, 7.5, "7", "abc"])
def test_a_value_outside_the_range_is_refused_not_clamped(world, bad):
    db = world.user_db
    db.set_assistant_step_limit(12)
    with pytest.raises(ValidationError) as exc:
        db.set_assistant_step_limit(bad)
    assert "5" in str(exc.value) and "500" in str(exc.value)
    assert db.get_assistant_step_limit() == 12, "a refusal changed the stored value"


def test_a_stored_value_no_wimi_wrote_reads_as_the_default(world):
    db = world.user_db
    db.get_preferences()
    with db.transaction():
        db.execute("UPDATE user_preferences SET assistant_step_limit = 9999 "
                   "WHERE user_id = ?", (db.user_id,))
    assert db.get_assistant_step_limit() == 50


def test_the_flat_save_refuses_it_and_no_assistant_may_propose_it(world):
    with pytest.raises(ValidationError):
        world.user_db.update_preferences(assistant_step_limit=10)
    assert "assistant_step_limit" in PREFERENCE_REFUSALS


# -- the Settings slot ----------------------------------------------------------

@pytest.mark.parametrize("typed", ["600", "4", "", "  ", "abc", "7.5", "-7"])
def test_the_slot_refuses_with_a_sentence(world, typed):
    reply = json.loads(world.bridge.setAssistantStepLimit(typed))
    assert reply["success"] is False
    error = reply["error"]
    assert error.endswith(".") and "5" in error and "500" in error, error
    assert world.user_db.get_assistant_step_limit() == 50


def test_the_slot_saves_and_the_settings_payload_reports_it(world):
    reply = json.loads(world.bridge.setAssistantStepLimit(" 120 "))
    assert reply["success"], reply
    assert reply["data"]["step_limit"] == 120
    data = json.loads(world.bridge.getAssistantSettings())["data"]
    assert (data["step_limit"], data["step_limit_default"], data["step_limit_range"]) == (
        120, 50, [5, 500])


# -- the limit reaches run_turn --------------------------------------------------

def _always_a_tool(w, count):
    # Different arguments each time, so the repetition guard (#1079) never
    # mistakes the run for a loop and ends it first.
    w.script.replies += [
        (lambda _req, i=i: openai_tool_reply(f"c{i}", "list_exams", {"limit": i + 1}))
        for i in range(count)]


@pytest.mark.parametrize("limit", [5, 7])
def test_a_model_that_always_calls_a_tool_stops_after_exactly_the_limit(world, limit):
    world.use_local()
    assert json.loads(world.bridge.setAssistantStepLimit(str(limit)))["success"]
    _always_a_tool(world, 40)
    end = world.send("Keep looking.")
    assert end["state"] == "step_cap", end
    assert len(world.script.requests) == limit
    assert end["steps"] == limit and end["step_cap"] == limit
    assert f"used my {limit} steps" in end["message"]
    started = [e for e in world.events if e["kind"] == "tool_started"]
    assert len(started) == limit and {e["step_cap"] for e in started} == {limit}


def test_a_change_applies_from_the_next_turn_and_continue_grants_that_many(world):
    world.use_local()
    world.bridge.setAssistantStepLimit("5")
    _always_a_tool(world, 40)
    world.send("Keep looking.")
    assert len(world.script.requests) == 5
    world.panel._deliver(json.dumps(world.turn_end()))  # the GUI thread's hand-off
    assert json.loads(world.panel.getPanelState())["data"]["step_limit"] == 5
    world.bridge.setAssistantStepLimit("7")
    assert json.loads(world.panel.continueTurn())["success"]
    assert world.panel.jobs.wait(30)
    end = world.turn_end()
    assert end["state"] == "step_cap" and end["step_cap"] == 7, end
    assert len(world.script.requests) == 5 + 7


def test_the_cap_message_names_the_number_it_was_given():
    for n in (5, 7, 500):
        assert STEP_CAP_MESSAGE.format(cap=n).startswith(f"I used my {n} steps")
    assert "50" not in STEP_CAP_MESSAGE, "the message must not hardcode the default"


def test_the_jobs_thread_still_imports_no_database():
    source = (ROOT / "src" / "app" / "assistant" / "jobs.py").read_text(encoding="utf-8")
    assert not re.search(r"^\s*(from|import)\s+database", source, re.M)


# -- the markup -------------------------------------------------------------------

def test_the_settings_field_is_labelled_bounded_and_carries_no_data_field():
    html = (ROOT / "src" / "web" / "html" / "settings.html").read_text(encoding="utf-8")
    field = re.search(r'<input[^>]*id="assistant_step_limit"[^>]*>', html, re.S).group(0)
    assert 'type="number"' in field and 'min="5"' in field and 'max="500"' in field
    assert "data-field" not in field, "it saves through its own slot, not the flat save"
    assert ('<label for="assistant_step_limit">Steps WIMI may take before it stops '
            'and asks you</label>') in html
    help_text = re.search(r'id="assistant-step-limit-help">([^<]*)<', html).group(1)
    assert "one answer from the model" in help_text
    assert "—" not in help_text


def test_the_dialog_ships_hidden_and_its_hidden_rule_exists():
    html = (ROOT / "src" / "web" / "html" / "assistant.html").read_text(encoding="utf-8")
    opening = re.search(r'<div class="assistant-modal-backdrop"[^>]*>', html, re.S).group(0)
    assert " hidden" in opening
    assert "../js/modal_dialog.js" in html
    css = (ROOT / "src" / "web" / "css" / "assistant.css").read_text(encoding="utf-8")
    assert re.search(r"\.assistant-modal-backdrop\[hidden\]\s*\{\s*display:\s*none;", css)
