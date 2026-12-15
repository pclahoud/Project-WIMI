"""The turn's-changes block's markup and code (#1193 Wave 10).

What it draws in a running panel is the scenario
``tests/wimi_test/scenarios/test_assistant_lists_a_turns_changes.py``; this
file pins what a sweep could undo without a running app: the panel loads the
module and its stylesheet before the page script; every word is drawn as
text; the before and after are words a screen reader reads ("Before:",
"After:"), not colour; each Undo is a native button that runs only on the
student's own press; a refusal or a result is said in a polite live region
that takes focus; and the page draws the block at ``turn_end`` and from a
transcript's ``changes`` row.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "src" / "web"
PANEL = (WEB / "html" / "assistant.html").read_text(encoding="utf-8")
JS = (WEB / "js" / "assistant_turn_changes.js").read_text(encoding="utf-8")
CSS = (WEB / "css" / "assistant_turn_changes.css").read_text(encoding="utf-8")
PANEL_JS = (WEB / "js" / "assistant.js").read_text(encoding="utf-8")


def test_the_panel_loads_the_module_before_the_page_script_and_its_stylesheet():
    scripts = [s.rsplit("/", 1)[-1] for s in re.findall(r'<script\s+src="([^"]+)"', PANEL)]
    assert scripts.index("assistant_turn_changes.js") < scripts.index("assistant.js")
    assert '<link rel="stylesheet" href="../css/assistant_turn_changes.css">' in PANEL


def test_every_word_is_drawn_as_text():
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert sink not in JS, sink
    assert "textContent" in JS


def test_before_and_after_are_words_in_a_description_list():
    assert "el('dl', 'assistant-turn-change-fields')" in JS
    assert "el('dt', 'assistant-turn-change-field'" in JS
    assert "'Before: '" in JS and "'After: '" in JS
    # A change's status is said in words too.
    assert "change.status_text" in JS


def test_each_undo_is_a_native_button_run_only_on_a_trusted_press():
    assert JS.count("el('button',") == 2
    assert JS.count("if (!event.isTrusted) return;") == 2
    assert "'Undo this change'" in JS and "'Undo all of this turn'" in JS
    assert "host.channel.undoTurnChange(Number(turn), Number(change.id))" in JS
    assert "host.channel.undoWholeTurn(Number(turn))" in JS
    # Undo all is drawn only while something is left to undo.
    assert "if ((data.undoable || []).length)" in JS
    assert "if (change.can_undo)" in JS


def test_the_outcome_is_said_in_a_polite_live_region_that_takes_focus():
    assert "said.setAttribute('role', 'status')" in JS
    assert "said.setAttribute('aria-live', 'polite')" in JS
    assert "said.tabIndex = -1" in JS
    assert "said.focus({ preventScroll: true })" in JS


def test_the_panel_page_draws_at_turn_end_and_from_the_transcript():
    assert "AssistantTurnChanges.showLatest()" in PANEL_JS
    assert "item.role === 'changes'" in PANEL_JS
    assert "AssistantTurnChanges.placeholder(item.turn)" in PANEL_JS
    assert "AssistantTurnChanges.attach(" in PANEL_JS


def test_the_stylesheet_paints_with_theme_tokens_only():
    rules = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", rules), "no literal colours"
    assert not re.search(r"\b(rgb|hsl)a?\(", rules)
    for value in re.findall(r"\b(?:color|background)\s*:\s*([^;]+);", rules):
        assert value.strip().startswith("var(--") or value.strip() == "transparent", value
    assert ":empty" not in rules and "uppercase" not in rules
