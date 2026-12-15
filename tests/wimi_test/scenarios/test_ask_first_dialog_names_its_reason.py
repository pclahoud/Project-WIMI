"""#1240: the dialog over the page names why a change asks first.

It read *The assistant asks to remove this* for every change that asks
first, and since #1203 some Anki changes ask first that remove nothing. Here
two pending changes are filed straight into the store (no Anki is
contacted): suspending 51 cards, which asks because it is large, and
archiving a subject, a real removal. The dialog is opened over the dashboard
the way the bridge opens it (``AiScreen.receive`` with a ``review_dialog``
event), once for each and once for both, and its title and intro are read.
"""
from __future__ import annotations

import pytest

from database import proposal_ops
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.w114_form_ready import poll

DIALOG = "[data-testid=proposals-dialog]"


@pytest.fixture(autouse=True)
def _ops():
    # This process files the proposals, so it needs the operations too.
    proposal_ops.register_builtin_ops()


def _open(page: WimiPage, ids) -> dict:
    page.eval_js("(() => { if (window.ProposalsDialog) ProposalsDialog.close(); return true; })()")
    page.eval_js("AiScreen.receive({kind: 'review_dialog', request_id: 'w1240', "
                 f"proposal_ids: {list(ids)!r}}}); true")
    want = len(ids)
    assert poll(page, f"document.querySelectorAll('{DIALOG} .proposal-card').length === {want}",
                timeout_ms=20000), f"the dialog did not show {want} card(s)"
    return page.eval_js("""(() => ({
        title: document.getElementById('proposals-dialog-title').textContent,
        intro: document.querySelector('[data-testid=proposals-dialog-intro-text]').textContent,
    }))()""")


@pytest.mark.slow
@pytest.mark.regression
def test_the_dialog_says_a_large_anki_change_is_not_a_removal(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W1240", exam_description="",
                                  hierarchy_levels=["System"])
    renal = db.create_subject_node(exam_context=exam.exam_name, name="Renal",
                                   level_type="System")
    cards = list(range(5001, 5052))
    suspend = db.create_proposal("anki.suspend_cards", {
        "card_ids": cards,
        "observed": {str(c): {"suspended": False, "note": c} for c in cards},
    })["proposal_id"]
    archive = db.create_proposal("subject.archive", {"subject_id": renal.id})["proposal_id"]
    assert {r["status"] for r in db.fetchall("SELECT status FROM assistant_proposals")} \
        == {"pending"}

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                " && typeof AiScreen === 'object'"
                " && !document.querySelector('[data-page-gated][inert]')")

    large = _open(wimi_page, [suspend])
    assert large["title"] == "The assistant asks to make a large change", large
    assert "remove" not in (large["title"] + large["intro"]).lower(), large

    removal = _open(wimi_page, [archive])
    assert removal == {"title": "The assistant asks to remove this",
                       "intro": "Nothing is removed unless you accept it."
                                " The assistant waits for your answer."}, removal

    both = _open(wimi_page, [suspend, archive])
    assert both["title"] == "The assistant asks before making these changes", both
    assert "remove" not in both["intro"].lower(), both

    # Nothing was answered by opening it.
    assert {r["status"] for r in db.fetchall("SELECT status FROM assistant_proposals")} \
        == {"pending"}
