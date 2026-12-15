"""The questions carousel's markup and code (#1193 Wave 8, ``ask_user``).

Its behaviour with real key presses is the scenario
``tests/wimi_test/scenarios/test_assistant_asks_questions_as_choices.py``;
this file pins what a sweep could undo without a running app: the page loads
the module and its stylesheet, the module draws the model's words only as
text, only a trusted press answers, the controls are native ones grouped and
labelled for assistive tech, and the slot the page answers through exists on
the panel's own object and nowhere else.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "src" / "web"
PANEL = (WEB / "html" / "assistant.html").read_text(encoding="utf-8")
JS = (WEB / "js" / "assistant_questions.js").read_text(encoding="utf-8")
CSS = (WEB / "css" / "assistant_questions.css").read_text(encoding="utf-8")
PANEL_JS = (WEB / "js" / "assistant.js").read_text(encoding="utf-8")


def test_the_panel_loads_the_module_before_the_page_script_and_its_stylesheet():
    scripts = [s.rsplit("/", 1)[-1] for s in re.findall(r'<script\s+src="([^"]+)"', PANEL)]
    assert scripts.index("assistant_questions.js") < scripts.index("assistant.js")
    assert '<link rel="stylesheet" href="../css/assistant_questions.css">' in PANEL


def test_the_models_words_are_drawn_only_as_text():
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert sink not in JS, sink


def test_only_a_trusted_press_answers():
    """Both ways back to the bridge (Send answers and Don't answer) return
    before calling it on a press the browser did not mark as the student's."""
    calls = [m.start() for m in re.finditer(r"host\.channel\.answerQuestions\(", JS)]
    assert len(calls) == 2
    for at in calls:
        handler = JS[JS.rindex("addEventListener('click'", 0, at):at]
        assert "if (!event.isTrusted) return;" in handler


def test_the_controls_are_native_grouped_and_labelled():
    assert "document.createElement('input')" in JS and "'textarea'" in JS
    assert "el('fieldset'" in JS and "el('legend'" in JS
    assert "'radiogroup'" in JS, "a single choice is a radio group"
    assert "setAttribute('aria-live', 'polite')" in JS, "the counter is announced"
    assert "setAttribute('aria-current', 'step')" in JS
    assert "setAttribute('role', 'alert')" in JS, "a missing answer is announced"
    assert "aria-label', 'Other, in your words'" in JS
    # Next and Back move focus to the question they show.
    assert re.search(r"back\.addEventListener\('click', \(\) => show\(current - 1, true\)\)", JS)
    assert re.search(r"next\.addEventListener\('click', \(\) => show\(current \+ 1, true\)\)", JS)


def test_hidden_parts_stay_hidden_against_their_class_rules():
    """`hidden` loses to a class rule that sets display (the calendar's
    dialogs, #778), so each part the module hides has its own [hidden] rule."""
    for selector in (".assistant-question[hidden]", ".assistant-questions-error[hidden]",
                     ".assistant-questions-nav .btn[hidden]"):
        assert selector in CSS, selector


def test_the_panel_page_hands_the_events_to_the_module():
    assert "case 'ask_user':" in PANEL_JS and "case 'ask_user_closed':" in PANEL_JS
    assert "AssistantQuestions.attach(" in PANEL_JS
    assert "drawPendingQuestions(data.questions)" in PANEL_JS
    assert "item.role === 'answers'" in PANEL_JS


def test_the_answer_slot_is_the_panels_own():
    from app.bridge import DatabaseBridge
    from app.bridge_domains.assistant_panel import AssistantPanelBridge
    assert callable(getattr(AssistantPanelBridge, "answerQuestions", None))
    assert not hasattr(DatabaseBridge, "answerQuestions"), "no main-bridge page can answer"
