"""#1024: *Send selection to WIMI* in the question-bank pane.

Owner, 2026-11-16. The student's selection goes into the assistant's message
box as a quote, unsent: they add their question and press Send. The panel
takes it once, whether it was already open or starts afterwards. The
menu item itself is tested through the real right-click handler in
``test_browser_pane_clipboard.py``.
"""
from __future__ import annotations

import json

import pytest

from app.bridge_domains.assistant_panel import (
    MAX_QUOTE_CHARS, AssistantPanelBridge, quote_selection,
)

pytestmark = pytest.mark.unit


class _Main:
    user_db = None


def test_a_selection_becomes_a_block_quote_with_room_for_the_question():
    assert quote_selection("A 54-year-old man\n\nWhich drug?") == (
        "> A 54-year-old man\n>\n> Which drug?\n\n")


def test_windows_and_paragraph_separators_become_lines():
    assert quote_selection("one\r\ntwo three") == "> one\n> two\n> three\n\n"


def test_whitespace_alone_is_nothing():
    assert quote_selection("  \n\t ") == ""
    assert quote_selection(None) == ""


def test_a_long_selection_is_cut_and_says_so():
    quote = quote_selection("x" * (MAX_QUOTE_CHARS + 500))
    assert quote.count("x") == MAX_QUOTE_CHARS
    assert "kept the first 20,000 characters" in quote


def test_the_panel_takes_the_quote_once_and_is_told():
    bridge = AssistantPanelBridge(_Main())
    events = []
    bridge.assistantPanelEvent.connect(events.append)
    assert bridge.offer_quote("Furosemide acts on the loop.") is True
    assert [json.loads(e)["kind"] for e in events] == ["quote"]
    first = json.loads(bridge.takeQuote())
    assert first["data"]["text"] == "> Furosemide acts on the loop.\n\n"
    assert json.loads(bridge.takeQuote())["data"]["text"] is None


def test_an_empty_selection_offers_nothing():
    bridge = AssistantPanelBridge(_Main())
    events = []
    bridge.assistantPanelEvent.connect(events.append)
    assert bridge.offer_quote("   ") is False
    assert events == []
    assert json.loads(bridge.takeQuote())["data"]["text"] is None


def test_nothing_is_sent_to_the_model():
    """The quote never starts a job: the conversation stays empty."""
    bridge = AssistantPanelBridge(_Main())
    bridge.offer_quote("Some question text")
    assert bridge._jobs is None
