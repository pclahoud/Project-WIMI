"""#1193 Wave 11: a burst of assistant changes is ONE redraw.

A block of results or an import applies many changes in a row, each its own
``assistantEvent`` ``applied``. A page that redrew on each would read the
grid again a dozen times and flicker. ``AssistantRedraw`` waits a moment
after the last event and redraws once with every mark collected.

The events are handed to the page through ``AssistantRedraw.receive``, the
same function the bridge signal calls, so the burst is exact: five events
in one task. The control is the single event after it, which must give
exactly one more redraw (a watcher that never redrew would pass the first
half alone).
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import seed_exam
from _helpers.w114_form_ready import poll

CARD_IDS = ("[...document.querySelectorAll('#entryGrid [data-entry-id]')]"
            ".map(c => Number(c.dataset.entryId))")
COUNT = "AssistantRedraw.counts()['entry-browser']"


def _burst(entry_id: int, times: int) -> str:
    event = ("{kind: 'applied', proposal_id: 1, marks: [{target_kind: 'entry', "
             f"target_id: {entry_id}, field: 'user_answer'}}]}}")
    return f"(() => {{ for (let i = 0; i < {times}; i++) AssistantRedraw.receive({event}); return true; }})()"


@pytest.mark.slow
@pytest.mark.regression
def test_five_changes_in_a_row_redraw_the_browser_once(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W11 burst")
    own = db.create_question_entry(
        review_session_id=seeded["session"].id, question_id="OWN", user_answer="A",
        correct_answer="C", reflection="r", explanation="e",
        primary_subject_ids=[seeded["subject"].id])

    wimi_page.goto("entry-browser", query={"exam": seeded["exam"].id})
    assert poll(wimi_page, "!document.querySelector('[data-page-gated]').hasAttribute('inert')"
                f" && {CARD_IDS}.length === 1 && typeof AssistantRedraw === 'object'"
                f" && {COUNT} === 0", timeout_ms=30000)

    assert wimi_page.eval_js(_burst(own.id, 5)) is True
    assert poll(wimi_page, f"{COUNT} === 1", timeout_ms=10000)
    wimi_page.wait_for_timeout(1500)
    assert wimi_page.eval_js(COUNT) == 1

    assert wimi_page.eval_js(_burst(own.id, 1)) is True
    assert poll(wimi_page, f"{COUNT} === 2", timeout_ms=10000)
    wimi_page.wait_for_timeout(1000)
    assert wimi_page.eval_js(COUNT) == 2

    # A mark of a kind the page does not show redraws nothing.
    other = ("{kind: 'applied', proposal_id: 2, marks: [{target_kind: 'preferences',"
             " target_id: 1, field: 'theme_name'}]}")
    wimi_page.eval_js(f"AssistantRedraw.receive({other}); true")
    wimi_page.wait_for_timeout(1000)
    assert wimi_page.eval_js(COUNT) == 2
