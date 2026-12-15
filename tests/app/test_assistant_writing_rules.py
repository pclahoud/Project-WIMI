"""#1077 change 4: the writing rules are in the panel's prompt, verbatim.

Owner, 2026-11-21: "Add the unslop rules verbatim in WIMI." The text is
pinned by digest, so any edit to it fails here; and the prompt is checked
to carry it whole, after the server's instructions.
"""
from __future__ import annotations

import hashlib

import pytest

from app.assistant import writing_rules
from app.assistant.client import PANEL_SYSTEM_NOTE, panel_system_prompt

pytestmark = pytest.mark.unit

#: The digest of the skill body as copied on 2026-11-21. Written here as a
#: literal, not read from the module, so changing the module's text and its
#: constant together still fails.
PINNED_SHA256 = "f51305e20767d34b0d28e1279916a3d704144a508a5229b1f9b950193ae60a71"


def test_the_rules_are_the_pinned_text():
    digest = hashlib.sha256(writing_rules.WRITING_RULES.encode("utf-8")).hexdigest()
    assert digest == PINNED_SHA256
    assert writing_rules.WRITING_RULES_SHA256 == PINNED_SHA256


def test_the_frontmatter_is_gone_and_the_body_is_whole():
    text = writing_rules.WRITING_RULES
    assert not text.lstrip().startswith("---")
    assert "disable-model-invocation" not in text
    assert text.startswith("\n# Unslop\n")
    assert "33. **Over-compression.**" in text
    assert text.endswith("spell out arrows and abbreviations.\n")


def test_the_prompt_carries_the_rules_after_the_instructions():
    prompt = panel_system_prompt("SERVER INSTRUCTIONS")
    assert prompt.startswith(PANEL_SYSTEM_NOTE)
    header = writing_rules.WRITING_RULES_HEADER
    assert prompt.index("SERVER INSTRUCTIONS") < prompt.index(header)
    assert prompt.endswith(header + "\n" + writing_rules.WRITING_RULES)


def test_the_real_prompt_size_is_what_was_measured():
    """8,335 characters (about 2,083 tokens at four characters a token) on
    2026-11-21, from 2,330 (about 582) before the rules; 8,830 (about 2,208)
    with WIMI's persona (#1090, 493 characters) the same day. Small local
    models have little context, so a large jump here should be a decision.

    2026-12-11 (#1193, owner: "Both", trim and raise): Waves 8-10 took it
    to 12,058 against this 12,000 ceiling. The panel note was tightened
    (11,678 after the trim, measured with Waves 8-10 in) and the ceiling
    raised to 13,000 for headroom."""
    size = len(panel_system_prompt())
    assert size < 13_000, size
