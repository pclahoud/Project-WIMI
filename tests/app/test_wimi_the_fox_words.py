"""#1090: the assistant is WIMI the Fox. The kind map, the playful words and
the persona.

Owner, 2026-11-21: while an action runs the row reads playful words ("Sniffing
out the results table…", "Following the trail to page 2…", "Jotting it
down…"), and "the plain result line stays, so nothing is hidden". The words
come from a fixed list per kind in ``app.assistant.actions``, never from the
model; the panel draws the fox's pose from the row's ``kind``.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.assistant.actions import (
    ACTION_TOOLS, TOOL_KINDS, action_kind, describe_call, finished_action,
    playful_words, running_action,
)
from app.assistant.client import PANEL_PERSONA, PANEL_SYSTEM_NOTE, panel_system_prompt

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
FOX_JS = ROOT / "src" / "web" / "js" / "wimi_fox.js"


def test_every_action_tool_has_a_kind_of_its_own():
    for name in ACTION_TOOLS:
        assert action_kind(name) != "tool", name


def test_the_memory_tools_have_kinds_for_1089():
    # #1089's tool is named forget_memory; its kind (and the fox's pose) is "forget".
    assert {action_kind(n) for n in ("remember", "update_memory", "forget_memory")} == \
        {"remember", "update_memory", "forget"}
    assert playful_words("remember", {"text": "secret fact"}) == "Jotting it down"
    assert playful_words("forget_memory", {}) == "Crossing out a note"
    assert playful_words("update_memory", {}) == "Tidying a note"


def test_a_tool_with_no_kind_thinks_and_keeps_its_name():
    assert action_kind("list_entries") == "tool"
    assert action_kind(None) == "tool"
    assert playful_words("list_entries", {}) == ""
    assert describe_call("list_entries", {}) == "Using list entries"


@pytest.mark.parametrize("name, args, words", [
    ("bank_find", {"text": "next page"}, "Sniffing out “next page”"),
    ("bank_find", {}, "Sniffing around the page"),
    ("read_bank_page", {}, "Magnifying glass out on the bank page"),
    ("bank_click", {"label": "Go to next page"}, "Pawing at “Go to next page”"),
    ("bank_click", {"match": 2}, "Pawing at match 2"),
    ("bank_press_key", {"key": "Enter"}, "Tapping Enter"),
    ("bank_type", {"text": "beta blockers", "label": "Search"}, "Jotting into “Search”"),
    ("bank_navigate", {"url": "https://next.amboss.com/us/q?token=SECRET"},
     "Following the trail to next.amboss.com"),
    ("bank_back", {}, "Doubling back a page"),
    ("bank_reload", {}, "Taking a fresh look at the page"),
    ("bank_scroll", {"where": "down"}, "Combing the page"),
    ("bank_scroll", {"where": "bottom"}, "Combing to the bottom"),
    ("bank_scroll", {"label": "Explanation"}, "Combing down to “Explanation”"),
])
def test_the_words_for_each_kind(name, args, words):
    assert playful_words(name, args) == words
    # The step line reads the same words.
    assert describe_call(name, args) == words


def test_the_words_carry_the_host_only_and_never_typed_text():
    words = playful_words("bank_navigate", {"url": "https://next.amboss.com/a/b?token=SECRET"})
    assert "SECRET" not in words and "https://" not in words and "/a/b" not in words
    typed = "hunter2 my password"
    for name in ("bank_type", "remember"):
        assert "hunter2" not in playful_words(name, {"text": typed, "label": "Password"})


def test_a_long_label_is_cut_to_forty_characters():
    label = "A" * 80
    words = playful_words("bank_click", {"label": label})
    quoted = re.search(r"“(.*)”", words).group(1)
    assert len(quoted) <= 40 and quoted != label


def test_a_running_row_carries_its_kind_and_words_and_a_finished_one_the_plain_fact():
    running = running_action("bank_find", {"text": "next page"})["action"]
    assert running["kind"] == "find" and running["state"] == "running"
    assert running["playful"] == "Sniffing out “next page”"
    assert running["verb"] == "Find" and running["target"] == "“next page”"
    done = finished_action("bank_find", {"text": "next page"},
                           json.dumps({"total": 1, "matches": [{}]}), False)["action"]
    assert "playful" not in done, "a finished row says the plain fact"
    assert (done["kind"], done["verb"], done["target"], done["result"]) == (
        "find", "Find", "“next page”", "1 match")
    refused = finished_action("bank_find", {"text": "x"},
                              json.dumps({"error": "no", "code": "pane_blank"}), False)["action"]
    assert refused["kind"] == "find" and refused["state"] == "error"


def test_the_panel_has_a_pose_for_every_kind():
    """The JS pose map names every kind the Python map gives, so no kind
    falls through to the thinking pose by accident."""
    source = FOX_JS.read_text(encoding="utf-8")
    block = re.search(r"const KIND_POSE = \{(.*?)\};", source, re.S).group(1)
    js_kinds = set(re.findall(r"(\w+):\s*'", block))
    assert set(TOOL_KINDS.values()) <= js_kinds, set(TOOL_KINDS.values()) - js_kinds
    poses = set(re.findall(r":\s*'(\w+)'", block))
    for pose in poses:
        assert re.search(r"\n\s+" + pose + r": \[", source), pose


def test_the_fox_is_built_from_nodes_not_markup():
    source = FOX_JS.read_text(encoding="utf-8")
    assert "createElementNS" in source
    assert "innerHTML" not in source and "insertAdjacentHTML" not in source


# -- the persona --------------------------------------------------------------------

def test_the_persona_follows_the_note_and_precedes_the_instructions():
    prompt = panel_system_prompt("SERVER INSTRUCTIONS")
    assert prompt.startswith(PANEL_SYSTEM_NOTE + "\n\n" + PANEL_PERSONA + "\n\n")
    assert prompt.index(PANEL_PERSONA) < prompt.index("SERVER INSTRUCTIONS")


def test_the_persona_is_wimi_light_not_jokey_and_keeps_the_rules():
    assert PANEL_PERSONA.startswith("You are WIMI, a friendly young fox detective")
    assert "why they missed questions" in PANEL_PERSONA
    assert "Do not make jokes" in PANEL_PERSONA
    assert "writing rules below still apply" in PANEL_PERSONA
    # It obeys the rules it points to: no em or en dash, no colon.
    assert "—" not in PANEL_PERSONA and "–" not in PANEL_PERSONA
    assert ":" not in PANEL_PERSONA
    assert len(PANEL_PERSONA) < 600


# -- the owner's 2026-11-21 answers: bank_snapshot, the endings, "all say WIMI" --

def test_mapping_the_page_is_the_magnifying_glass():
    assert action_kind("bank_snapshot") == "snapshot"
    assert playful_words("bank_snapshot", {}) == "Mapping the page"
    assert describe_call("bank_snapshot", {}) == "Mapping the page"
    block = re.search(r"const KIND_POSE = \{(.*?)\};", FOX_JS.read_text(encoding="utf-8"), re.S).group(1)
    assert "snapshot: 'magnify'" in block


def test_a_ref_target_is_named_in_the_words():
    assert playful_words("bank_click", {"ref": "e12"}) == "Pawing at ref e12"


def test_the_endings_are_in_wimis_voice():
    from app.assistant.guard import STUCK_MESSAGE
    from app.assistant.loop import STEP_CAP_MESSAGE
    assert STUCK_MESSAGE.startswith("I was going round in circles on this page")
    assert STEP_CAP_MESSAGE.format(cap=50).startswith("I used my 50 steps")
    for text in (STUCK_MESSAGE, STEP_CAP_MESSAGE):
        assert "The assistant" not in text and "—" not in text


def _src(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def test_the_menu_the_switcher_and_settings_say_wimi():
    assert "QAction('&WIMI', self)" in _src("src/app/main_window.py")
    assert "slot.add_page('assistant', self.view, 'WIMI'," in _src("src/app/assistant_view.py")
    settings = _src("src/web/html/settings.html")
    # The panel key and test id stay, so links and tests keep working.
    assert re.search(r'data-panel="assistant" data-testid="settings-nav-assistant" '
                     r'aria-label="WIMI, your assistant">', settings)
    assert '<h2 class="panel-title">WIMI, your assistant</h2>' in settings
    assert ">Open WIMI</button>" in settings
    assert "<span>Let WIMI read the question bank page</span>" in settings
    assert "<span>Let WIMI control the question bank page</span>" in settings
    for stale in (">Assistant<", "Let the assistant", "Open the assistant"):
        assert stale not in settings, stale


def test_the_page_title_still_leaves_wimi_out_and_says_why():
    html = _src("src/web/html/assistant.html")
    assert "<title>Assistant panel</title>" in html
    assert "stays\n      \"Assistant panel\" although everything a student reads" in html
    assert 'aria-label="WIMI, your assistant">WIMI</h1>' in html
