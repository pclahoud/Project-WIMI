"""#1095 scope addition: the student chooses when the repetition guard ends a turn.

Owner, 2026-11-22: "Stop at N (whatever number user wants) or have no stop
at all." ``user_preferences.assistant_repeat_stop`` (m055): NULL is the
default of 5 (``guard.STOP_AT``), 0 is never, otherwise a whole number of 2
or more with no upper limit. The warning comes at ``max(2, N - 2)``, and at
3 when the turn never stops; its words say the real count. The value reaches
``RepetitionGuard`` per turn, as the step limit does.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

from app.assistant.conversation import Conversation
from app.assistant.guard import (
    NEVER_STOP, STOP_AT, WARN_AT, WARN_NOTE, RepetitionGuard, is_noted, warn_at_for,
    warn_note,
)
from app.assistant.loop import TurnOutcome, run_turn
from app.assistant.providers.base import CancelToken, Done, ToolCall
from database.domains.preferences import PREFERENCE_REFUSALS, PreferencesMixin
from database.exceptions import ValidationError
from tests.app._assistant_fakes import openai_tool_reply
from tests.app.test_assistant_panel import World

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
MISS = json.dumps({"error": "Nothing on the page matches that.", "code": "not_found"})


# -- the rule ---------------------------------------------------------------------

def test_the_default_is_unchanged():
    assert PreferencesMixin.ASSISTANT_REPEAT_STOP_DEFAULT == STOP_AT == 5
    assert warn_at_for(None) == WARN_AT == 3
    assert warn_note() == WARN_NOTE
    assert "for the third time" in WARN_NOTE and "Two more and WIMI ends the turn." in WARN_NOTE


@pytest.mark.parametrize("stop,warn", [
    (2, 2), (3, 2), (4, 2), (5, 3), (6, 4), (8, 6), (12, 10), (100, 98),
    (NEVER_STOP, 3), (None, 3)])
def test_the_warning_comes_at_max_2_n_minus_2_and_at_3_when_never(stop, warn):
    assert warn_at_for(stop) == warn


@pytest.mark.parametrize("stop,ordinal,after", [
    (2, "second", "WIMI ends the turn now."),
    (3, "second", "One more and WIMI ends the turn."),
    (8, "sixth", "Two more and WIMI ends the turn."),
    (23, "21st", "Two more and WIMI ends the turn."),
    (NEVER_STOP, "third", "WIMI will not end the turn for this"),
])
def test_the_note_says_the_real_count(stop, ordinal, after):
    note = warn_note(stop)
    assert f"for the {ordinal} time in this turn" in note and after in note, note
    assert is_noted(note)


def _run_guard(stop, times):
    guard = RepetitionGuard(stop_at=stop)
    return [guard.check("bank_click", {"label": f"try {i}"}, MISS) for i in range(times)]


@pytest.mark.parametrize("stop", [2, 8])
def test_the_guard_stops_at_n_and_warns_where_the_rule_says(stop):
    results = _run_guard(stop, stop)
    stuck = [s for _, s in results]
    assert stuck == [False] * (stop - 1) + [True]
    noted = [is_noted(c) for c, _ in results]
    warn = warn_at_for(stop)
    assert noted == [i + 1 == warn for i in range(stop)], noted
    assert warn_note(stop) in results[warn - 1][0]


def test_never_stop_never_stops_and_still_warns_once_at_three():
    results = _run_guard(NEVER_STOP, 40)
    assert not any(s for _, s in results)
    assert [i for i, (c, _) in enumerate(results) if is_noted(c)] == [2]
    assert warn_note(NEVER_STOP) in results[2][0]


# -- in a turn ----------------------------------------------------------------------

class _Result:
    def __init__(self, text):
        self.content = [type("T", (), {"text": text})()]
        self.isError = False


class _Misser:
    """Asks for a button that is not there, with new words every reply."""

    def __init__(self):
        self.replies = 0

    def stream(self, messages, tools, cancel, *, system=None):
        self.replies += 1
        n = self.replies

        async def gen():
            yield ToolCall(f"a{n}", "bank_click", {"label": f"Next {n}"})
            yield Done()
        return gen()


def _turn(repeat_stop, step_cap=50):
    conversation = Conversation()
    conversation.add_user("Go to the next question")
    provider = _Misser()

    async def call_tool(name, args):
        return _Result(MISS)

    outcome = asyncio.run(run_turn(
        provider=provider, call_tool=call_tool, conversation=conversation,
        tools=[], cancel=CancelToken(), emit=lambda e: None, step_cap=step_cap,
        repeat_stop=repeat_stop))
    clicks = [m["content"] for m in conversation.wire() if m["role"] == "tool"]
    return outcome, provider.replies, clicks


@pytest.mark.parametrize("stop", [2, 8])
def test_a_turn_ends_stuck_at_n(stop):
    outcome, replies, clicks = _turn(stop)
    assert outcome.state == TurnOutcome.STUCK and outcome.steps == stop == replies
    assert [is_noted(c) for c in clicks] == [i + 1 == warn_at_for(stop) for i in range(stop)]


def test_with_never_only_the_step_limit_ends_the_turn():
    outcome, replies, clicks = _turn(NEVER_STOP, step_cap=12)
    assert outcome.state == TurnOutcome.STEP_CAP and replies == 12
    assert [is_noted(c) for c in clicks] == [i == 2 for i in range(12)]


# -- the value ----------------------------------------------------------------------

@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.close()


def test_the_values_kept_and_refused(world):
    db = world.user_db
    assert db.get_assistant_repeat_stop() == 5
    for good in (0, 2, 8, 10000):
        assert db.set_assistant_repeat_stop(good) == good
    for bad in (1, -1, True, 2.5, "8"):
        with pytest.raises(ValidationError):
            db.set_assistant_repeat_stop(bad)
        assert db.get_assistant_repeat_stop() == 10000
    assert db.set_assistant_repeat_stop(None) == 5
    with pytest.raises(ValidationError):
        db.update_preferences(assistant_repeat_stop=3)
    assert "assistant_repeat_stop" in PREFERENCE_REFUSALS


@pytest.mark.parametrize("typed", ["1", "", "abc", "-3", "2.5"])
def test_the_slot_refuses_with_a_sentence(world, typed):
    reply = json.loads(world.bridge.setAssistantRepeatStop(typed))
    assert reply["success"] is False and reply["error"].endswith("."), reply
    assert "2" in reply["error"]
    assert world.user_db.get_assistant_repeat_stop() == 5


def test_the_slot_saves_never_and_a_number(world):
    assert json.loads(world.bridge.setAssistantRepeatStop("0"))["data"]["repeat_stop"] == 0
    data = json.loads(world.bridge.setAssistantRepeatStop("8"))["data"]
    assert (data["repeat_stop"], data["repeat_stop_default"], data["repeat_stop_min"]) == (8, 5, 2)


def test_the_profile_value_reaches_the_guard_in_a_real_turn(world):
    """The same call with the same answer every reply ends at the chosen 2."""
    world.use_local()
    world.bridge.setAssistantRepeatStop("2")
    world.script.replies += [
        (lambda _req, i=i: openai_tool_reply(f"c{i}", "list_exams", {}))
        for i in range(10)]
    end = world.send("Keep looking.")
    assert end["state"] == "stuck", end
    assert len(world.script.requests) == 2


# -- the markup ---------------------------------------------------------------------

def test_the_settings_control_is_a_number_and_a_never_box():
    html = (ROOT / "src" / "web" / "html" / "settings.html").read_text(encoding="utf-8")
    field = re.search(r'<input[^>]*id="assistant_repeat_stop"[^>]*>', html, re.S).group(0)
    assert 'type="number"' in field and 'min="2"' in field and "max=" not in field
    assert "data-field" not in field
    assert ('<label for="assistant_repeat_stop">End the turn when the same step repeats '
            'this many times</label>') in html
    assert 'id="assistant_repeat_never"' in html
    assert "<span>Never stop for repeated steps</span>" in html
    help_text = re.search(r'id="assistant-repeat-stop-help">([^<]*)<', html).group(1)
    assert "Reading the page after a click does not count" in help_text
    assert "—" not in help_text
