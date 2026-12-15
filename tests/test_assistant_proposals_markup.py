"""#984 Wave 1: the review page's static guarantees.

* The assistant's words never reach an HTML sink: the three page scripts
  build nodes, and the card renders the assistant's reason (and any rich
  field) only through rich_html.js (#589).
* A card has separate Accept and Reject; Reject carries an optional note.
* Decision 13: the MCP panel says there is a write switch and that it is
  off by default. Until Wave 3 shipped the first operation it said the
  server was read-only; since then it says writes exist only as proposals
  the student accepts (and a calendar proposal is accepted in the Calendar).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "src/web/js"
SCRIPTS = ("proposal_cards.js", "assistant_proposals.js", "assistant_badge.js",
           "calendar_proposals.js",
           # #831 Wave 4: the bank's own text (categories, ids, column names)
           # is drawn here, so it is held to the same rule.
           "proposal_cards_block_results.js")
SINKS = re.compile(r"\.(innerHTML|outerHTML)\s*=|insertAdjacentHTML|document\.write")


@pytest.mark.parametrize("name", SCRIPTS)
def test_the_page_scripts_have_no_html_sink(name):
    source = (JS / name).read_text(encoding="utf-8")
    assert not SINKS.search(source), name


def test_the_sink_pattern_can_fire():
    assert SINKS.search("card.innerHTML = proposal.rationale;")
    assert SINKS.search("el.insertAdjacentHTML('beforeend', x)")


def test_the_assistants_words_go_through_the_sanitiser():
    source = (JS / "proposal_cards.js").read_text(encoding="utf-8")
    assert "global.WimiRichHtml.sanitize(" in source
    assert "richNode(proposal.rationale)" in source
    assert "if (field.kind === 'rich') return richNode(field.value);" in source


def test_a_card_has_separate_accept_and_reject_with_a_note():
    source = (JS / "proposal_cards.js").read_text(encoding="utf-8")
    for action in ("action: 'accept'", "action: 'reject'", "action: 'confirm-reject'",
                   "action: 'accept-rest'", "action: 'undo-batch'",
                   # #1117 Wave 5: each applied change has its own Undo.
                   "action: 'undo-change'"):
        assert action in source, action
    assert "A note for the assistant (optional)" in source


def test_the_page_has_a_route_and_the_dashboard_links_it():
    from wimi_test.routes import ROUTES
    assert ROUTES["assistant-proposals"] == "assistant_proposals.html"
    assert (ROOT / "src/web/html/assistant_proposals.html").exists()
    index = (ROOT / "src/web/html/index.html").read_text(encoding="utf-8")
    assert 'href="assistant_proposals.html"' in index
    assert '<script src="../js/assistant_badge.js"></script>' in index


def _mcp_panel():
    html = (ROOT / "src/web/html/settings.html").read_text(encoding="utf-8")
    start = html.index('<div class="settings-panel" data-panel="mcp_server">')
    return html[start:html.index('class="settings-panel"', start + 40)]


def test_the_panel_says_writes_are_proposals_behind_a_switch_off_by_default():
    """Decision 13. Wave 3 shipped the first student-facing operation, so the
    panel stopped saying "the server is read-only" in the same PR; this pins
    what replaced it. Mutation check: restore the old sentence and the first
    assertion fails. Comments are dropped: what a student reads is tested."""
    panel = " ".join(re.sub(r"<!--.*?-->", " ", _mcp_panel(), flags=re.S).split())
    assert "the server is read-only" not in panel
    assert "offers assistants no changes to propose yet" not in panel
    # #1117 Wave 2 moved these: with WIMI open a change is made at once,
    # marked and undoable, and a removal asks first, so the panel no longer
    # says a change waits for the student to accept it, and the switch is
    # renamed for what it now allows.
    assert "it can only propose a change" not in panel
    assert "Nothing changes until you accept it" not in panel
    assert "which is off by default" in panel
    assert "Let assistants make changes" in panel
    assert "Let assistants propose changes" not in panel
    assert "each change is made at once" in panel
    assert "Removing or archiving something asks you first" in panel
    assert "off unless you turn it on" in panel


def test_a_calendar_card_links_to_the_calendar_and_is_not_accepted_here():
    """Decision 10: the review list shows a calendar proposal with a link to
    the Calendar in place of Accept, and Accept the rest leaves it out."""
    source = (JS / "proposal_cards.js").read_text(encoding="utf-8")
    assert "action: 'review-elsewhere'" in source
    # One predicate decides Accept on a card and in Accept the rest, and it
    # keys on the operation's review_surface, not on describe()'s review_in,
    # which a proposal whose plan is gone lacks (#984 review of PR #1002;
    # the behaviour is driven in test_calendar_accepts_a_proposal.py).
    # #1117 Wave 2: except a removal (asks_first), which asks wherever its
    # card is shown and is accepted with surface 'asked'.
    assert re.search(r"return !!\(proposal\.review_surface && !proposal\.asks_first &&\s*"
                     r"!\(handlers && handlers\.reviewHere\)\);", source)
    assert re.search(r"function acceptableHere\(proposal, handlers\) \{\s*return proposal\.known !== false"
                     r" && !proposal\.target_gone &&\s*!reviewedElsewhere\(proposal, handlers\);", source)
    assert "} else if (acceptableHere(proposal, handlers)) {" in source
    assert "acceptableHere(p, handlers));" in source


def test_the_card_heading_cannot_take_a_fields_id():
    """A field's input is ``proposal-N-<key>``; with the heading at
    ``proposal-N-title`` a plan's ``title`` field lost its id to the h3, so
    filling it typed into nothing and Accept sent no edit (#984 Wave 3)."""
    source = (JS / "proposal_cards.js").read_text(encoding="utf-8")
    assert "'proposal-' + proposal.id + '-heading'" in source
    assert "'proposal-' + proposal.id + '-title'" not in source


def test_the_page_loads_the_block_results_kinds_after_the_cards():
    """#831 Wave 4: the block-results table and the format check are field
    kinds; proposal_cards.js looks them up when it draws a card, so the
    module must load after it and before the page script."""
    html = (ROOT / "src/web/html/assistant_proposals.html").read_text(encoding="utf-8")
    order = [html.index(f'src="../js/{name}"') for name in (
        "proposal_cards.js", "proposal_cards_block_results.js", "assistant_proposals.js")]
    assert order == sorted(order)
    kinds = (JS / "proposal_cards_block_results.js").read_text(encoding="utf-8")
    assert "block_results: { block: true" in kinds and "block_format: { block: true" in kinds
