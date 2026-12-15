"""The model is told that an older page read will be trimmed, and what
survives it (#1098, option (a)).

#1079's fix 4 sends only the latest page read and page map whole. In the
owner's run on machine B the model read a modal, read the page again before
proposing anything, then said the earlier reading "has been replaced and I
can't see the code anymore" and had to reopen the modal. Nothing had told it
the trimming happens, or that its own replies are never trimmed. Option (a)
keeps the whole of fix 4's saving and tells it both, once, in the panel's
system prompt (the panel is the only client that trims). The marker itself
is left as short as it was, because it repeats for every older read.
"""
from __future__ import annotations

import json

import pytest

from app.assistant.client import PANEL_SYSTEM_NOTE, panel_system_prompt
from app.assistant.conversation import (
    TRIMMED_READS_NOTE, Conversation, superseded_line,
)

pytestmark = pytest.mark.unit


def _read(text):
    return json.dumps({"kind": "bank_page", "host": "next.amboss.com",
                       "title": "T", "text": text, "cut": False})


def test_the_panel_prompt_says_older_reads_are_trimmed_and_to_note_values_first():
    prompt = panel_system_prompt(instructions="(server instructions)")
    assert TRIMMED_READS_NOTE in PANEL_SYSTEM_NOTE
    assert TRIMMED_READS_NOTE in prompt
    note = TRIMMED_READS_NOTE.lower()
    # What happens, and what to do about it before the next read.
    assert "latest page read" in note and "page map" in note
    assert "before you read the page again" in note
    assert "your own replies" in note


def test_the_prompt_names_the_marker_and_the_marker_stays_short():
    """The explanation is said once, in the prompt, and the marker it names
    is not lengthened: the marker repeats per read, and a longer one broke
    #1079's pinned saving (``test_tokens_saved_on_a_forty_read_conversation``)."""
    line = superseded_line("read_bank_page", _read("x"), 3)
    assert line == "[page read of next.amboss.com at step 3, superseded]"
    assert line.endswith('superseded]') and '"superseded]"' in TRIMMED_READS_NOTE
    assert "no longer shown" in TRIMMED_READS_NOTE


def test_a_value_the_model_wrote_in_its_reply_survives_the_trim():
    """What the prompt promises: the reply quoting the code is sent whole
    after the read it came from has been trimmed."""
    conv = Conversation()
    conv.add_user("Log this question")
    conv.add_assistant("", [{"id": "r1", "name": "read_bank_page", "arguments": {}}])
    conv.add_tool_result("r1", "read_bank_page", _read("Question ID: 4471-B " + "x" * 5000))
    conv.add_assistant("The question ID is 4471-B.",
                       [{"id": "r2", "name": "read_bank_page", "arguments": {}}])
    conv.add_tool_result("r2", "read_bank_page", _read("The explanation page."))
    sent = conv.provider_wire()
    tools = [m for m in sent if m["role"] == "tool"]
    assert "4471-B" not in tools[0]["content"], "the older read is still trimmed"
    assert any(m["role"] == "assistant" and "4471-B" in m["text"] for m in sent)
