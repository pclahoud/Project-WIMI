"""#1193 Wave 11: the entry browser redraws when an assistant's change lands,
and leaves what the student is doing alone.

Until this wave the page had no listener: a change an assistant made to an
entry in the grid showed only after the student left and came back. Here
an outside client calls the REAL ``propose_entry_change`` on the in-app
server, which applies it and announces ``assistantEvent`` ``applied``:

* the card shows the new answer, with the short highlight on it;
* the search the student typed is still in the box and the box still has
  focus (a redraw never moves focus and never discards an edit);
* the grid keeps the student's filter: it is still the one matching card.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import seed_exam
from _helpers.screen_driving import call_tool, enable_writes, in_app_server
from _helpers.w114_form_ready import centre_of, poll, real_click, real_type

CARD_IDS = ("[...document.querySelectorAll('#entryGrid [data-entry-id]')]"
            ".map(c => Number(c.dataset.entryId))")


@pytest.mark.slow
@pytest.mark.regression
def test_a_change_redraws_the_card_and_keeps_the_search(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W11 browser")
    own = db.create_question_entry(
        review_session_id=seeded["session"].id, question_id="OWN", user_answer="A",
        correct_answer="C", reflection="kidney stones again", explanation="e",
        primary_subject_ids=[seeded["subject"].id])
    db.create_question_entry(
        review_session_id=seeded["session"].id, question_id="OTHER", user_answer="A",
        correct_answer="C", reflection="something else", explanation="e",
        primary_subject_ids=[seeded["subject"].id])

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    wimi_page.goto("entry-browser", query={"exam": seeded["exam"].id})
    assert poll(wimi_page, "!document.querySelector('[data-page-gated]').hasAttribute('inert')"
                f" && {CARD_IDS}.length === 2", timeout_ms=30000)

    real_click(wimi_page, centre_of(wimi_page, "#searchInput"))
    real_type(wimi_page, "kidney")
    assert poll(wimi_page, f"JSON.stringify({CARD_IDS}) === '[{own.id}]'", timeout_ms=15000)
    card = f"#entryGrid [data-entry-id='{own.id}']"
    assert wimi_page.eval_js(f"document.querySelector(\"{card} .your-answer\").textContent") == "A"

    with in_app_server(wimi_page) as url:
        reply = call_tool(url, "propose_entry_change",
                          {"entry_id": own.id, "user_answer": "B"})
        assert reply.get("status") == "applied", reply
        assert poll(wimi_page,
                    f"(document.querySelector(\"{card} .your-answer\") || {{}}).textContent === 'B'",
                    timeout_ms=15000)
        assert poll(wimi_page, f"document.querySelector(\"{card}\").classList"
                               ".contains('assistant-redrawn')", timeout_ms=1500)

    kept = wimi_page.eval_js("""(() => ({
        focused: document.activeElement && document.activeElement.id,
        value: document.getElementById('searchInput').value }))()""")
    assert kept == {"focused": "searchInput", "value": "kidney"}, kept
    assert wimi_page.eval_js(CARD_IDS) == [own.id]
    assert wimi_page.eval_js("AssistantRedraw.counts()['entry-browser']") >= 1
    assert poll(wimi_page, "document.querySelector('[data-testid=assistant-redraw-announcer]')"
                           ".textContent.includes('assistant changed an entry')")
