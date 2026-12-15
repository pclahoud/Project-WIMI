"""The panel's long-conversation question (#1193 Wave 3, N3: "Ask the student").

When a reopened conversation is too long to hand the Claude plan whole,
``send`` answers ``long_conversation`` and the panel asks before anything is
sent. The bridge half is ``tests/app/test_assistant_claude_plan.py``; this
pins the page half: the question is a group named by its own sentence, its
two answers are native buttons with the plan's words, the sentence is drawn
as text, each answer goes through ``chooseLongConversation`` and then sends
the words still in the box, and New takes the question away.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "src" / "web"
PANEL = (WEB / "html" / "assistant.html").read_text(encoding="utf-8")
PANEL_JS = (WEB / "js" / "assistant.js").read_text(encoding="utf-8")
CSS = (WEB / "css" / "assistant.css").read_text(encoding="utf-8")


def _block(markup: str, element_id: str) -> str:
    match = re.search(r'<div[^>]*id="%s"[\s\S]*?</div>' % element_id, markup)
    assert match, element_id
    return match.group(0)


def test_the_question_is_a_named_group_hidden_until_asked():
    block = _block(PANEL, "assistant-long")
    assert 'role="group"' in block and 'aria-labelledby="assistant-long-text"' in block
    assert re.search(r'id="assistant-long"[^>]*\bhidden\b', block)
    for button, words in (("assistant-long-latest", "Send the latest part"),
                          ("assistant-long-fresh", "Start fresh")):
        assert re.search(r'<button type="button"[^>]*id="%s"[^>]*>%s</button>'
                         % (button, words), block), button


def test_the_page_asks_on_the_code_and_answers_through_the_slot():
    assert "'long_conversation'" in PANEL_JS
    shown = PANEL_JS[PANEL_JS.index("function showLongQuestion"):]
    shown = shown[:shown.index("\n    }\n")]
    assert "textContent" in shown and "innerHTML" not in shown
    answer = PANEL_JS[PANEL_JS.index("async function answerLong"):]
    answer = answer[:answer.index("\n    }\n")]
    assert "assistant.chooseLongConversation(choice)" in answer
    assert "await send()" in answer
    assert "answerLong('latest')" in PANEL_JS and "answerLong('fresh')" in PANEL_JS
    new = PANEL_JS[PANEL_JS.index("$('assistant-new').addEventListener"):]
    assert "showLongQuestion(null)" in new[:200]


def test_the_choices_use_the_themes_spacing():
    rule = CSS[CSS.index(".assistant-long-choices"):]
    rule = rule[:rule.index("}")]
    assert "var(--space-xs)" in rule and "#" not in rule
