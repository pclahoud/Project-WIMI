"""The step list's markup and code (#1193 Wave 9, the steps of a long job).

What it draws in a running panel is the scenario
``tests/wimi_test/scenarios/test_assistant_shows_a_jobs_steps.py``; this file
pins what a sweep could undo without a running app: the page loads the
module and its stylesheet before the page script, the model's words are
drawn only as text, each step says its state in words (not by colour alone),
a change is said in a polite live region, the fold control is a native
button with ``aria-expanded``, and the panel page draws the list from the
event, the state and a reopen.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "src" / "web"
PANEL = (WEB / "html" / "assistant.html").read_text(encoding="utf-8")
JS = (WEB / "js" / "assistant_progress.js").read_text(encoding="utf-8")
CSS = (WEB / "css" / "assistant_progress.css").read_text(encoding="utf-8")
PANEL_JS = (WEB / "js" / "assistant.js").read_text(encoding="utf-8")


def _section():
    start = PANEL.index('<section class="assistant-progress"')
    return PANEL[start:PANEL.index("</section>", start)]


def test_the_panel_loads_the_module_before_the_page_script_and_its_stylesheet():
    scripts = [s.rsplit("/", 1)[-1] for s in re.findall(r'<script\s+src="([^"]+)"', PANEL)]
    assert scripts.index("assistant_progress.js") < scripts.index("assistant.js")
    assert '<link rel="stylesheet" href="../css/assistant_progress.css">' in PANEL


def test_the_models_words_are_drawn_only_as_text():
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert sink not in JS, sink
    assert "textContent" in JS


def test_the_section_ships_hidden_and_stays_hidden_against_its_class_rule():
    section = _section()
    assert section.split(">", 1)[0].rstrip().endswith("hidden")
    assert ".assistant-progress[hidden]" in CSS and ".assistant-progress-list[hidden]" in CSS


def test_it_is_a_named_ordered_list_with_a_polite_live_region():
    section = _section()
    assert 'aria-labelledby="assistant-progress-title"' in section
    assert re.search(r'<ol class="assistant-progress-list"[^>]*aria-labelledby="assistant-progress-title"'
                     r'[^>]*tabindex="0"', section), "the list scrolls, so the keyboard can reach it"
    assert re.search(r'role="status" aria-live="polite"', section)


def test_each_step_says_its_state_in_words():
    for state, words in (("to_do", "To do"), ("started", "Started"), ("done", "Done")):
        assert f"{state}: '{words}'" in JS, state
    assert "el('span', 'assistant-progress-state', STATE_TEXT[state])" in JS
    # The mark is a picture of the state and is hidden from assistive tech;
    # the words carry it.
    assert "mark.setAttribute('aria-hidden', 'true')" in JS
    assert "row.setAttribute('aria-current', 'step')" in JS
    assert "'Step ' + (index + 1) + ' of ' + total" in JS


def test_the_fold_is_a_native_button_with_aria_expanded():
    section = _section()
    assert re.search(r'<button type="button"[^>]*id="assistant-progress-toggle"[^>]*'
                     r'aria-expanded="true"[^>]*aria-controls="assistant-progress-list"', section)
    assert "toggle.setAttribute('aria-expanded', folded ? 'false' : 'true')" in JS


def test_a_redraw_says_nothing_and_a_change_is_announced():
    assert "if (options.announce) announce(" in JS
    assert "drawProgress(ev.plan, true, ev.changed)" in PANEL_JS
    # Every other draw is a redraw, with nothing said.
    calls = re.findall(r"drawProgress\(([^)]*)\)", PANEL_JS)
    assert len(calls) >= 4
    assert [c for c in calls if "true" in c] == ["ev.plan, true, ev.changed"]


def test_the_panel_page_draws_from_the_event_the_state_and_a_reopen():
    assert "case 'progress':" in PANEL_JS
    assert "AssistantProgress.attach($('assistant-progress'))" in PANEL_JS
    assert PANEL_JS.count("drawProgress(data.progress)") == 2, "first draw and every redraw"
    assert "drawProgress((reply.data || {}).progress)" in PANEL_JS, "a reopened conversation"


def test_the_stylesheet_paints_with_theme_tokens_only():
    rules = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)  # comments name issues: #1193
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", rules), "no literal colours"
    assert not re.search(r"\b(rgb|hsl)a?\(", rules)
    for value in re.findall(r"\b(?:color|background)\s*:\s*([^;]+);", rules):
        assert value.strip().startswith("var(--"), value
