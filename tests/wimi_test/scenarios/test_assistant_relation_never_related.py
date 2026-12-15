"""A relation card's Reject offers Never related, in the running app (#1007 Wave 1).

The review page draws a relation proposal's Reject as two equally weighted
choices sharing one class list, with the scope in the label and nothing in
a ``title`` (#398). Pressing *Never related* with real, hit-tested clicks
rejects the proposal AND records m027's ``not_related`` row for that pair
and type, so the same pair is refused the next time an assistant files it.
A pair marked never related after filing draws Reject only.

Mutation check: drop ``scope`` from ``api.rejectProposal``'s payload and
the m027 assertion fails with the card rejected.
"""
from __future__ import annotations

import pytest

from database.exceptions import ProposalError
from database.proposal_ops_content import register_all
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

GATE_MS = 60000
EVENT_MS = 15000


def _wait(page: WimiPage, expression: str, ms: int, what: str):
    for _ in range(ms // 100):
        value = page.eval_js(expression)
        if value:
            return value
        page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.fixture(autouse=True)
def _ops():
    register_all()


def _seed(db):
    exam = db.create_exam_context(exam_name="W1 relations", exam_description="",
                                  hierarchy_levels=["System"])
    a = db.create_subject_node(exam_context=exam.exam_name, name="Hypertension",
                               level_type="System")
    b = db.create_subject_node(exam_context=exam.exam_name, name="Gout",
                               level_type="System")
    causes = next(t for t in db.get_relation_types(exam.id) if not t["is_symmetric"])
    return {"from_subject_id": a.id, "to_subject_id": b.id,
            "relation_type_id": causes["id"], "reason": "Both are common"}


def _open(page: WimiPage, pid: int):
    page.goto("assistant-proposals")
    _wait(page, "!document.querySelector('[data-page-gated]').hasAttribute('inert')"
          f" && !!document.querySelector('[data-proposal-id=\"{pid}\"]')", GATE_MS,
          "the review page")


@pytest.mark.slow
@pytest.mark.regression
def test_never_related_rejects_and_records_the_pair(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    payload = _seed(db)
    filed = db.create_proposal("relation.create", payload)
    pid = filed["proposal_id"]
    _open(wimi_page, pid)
    card = f'[data-proposal-id="{pid}"]'

    wimi_page.locator(css=f'{card} [data-action="reject"]').click()
    choices = wimi_page.eval_js(
        "(() => [...document.querySelectorAll('" + card.replace("'", "\\'")
        + " .proposal-reject-choice')].map(b => ({ text: b.textContent,"
        " cls: b.className, title: b.getAttribute('title'),"
        " visible: b.getBoundingClientRect().height > 0 })))()")
    assert [c["text"] for c in choices] == ["Reject", "Never related"], choices
    assert choices[0]["cls"] == choices[1]["cls"], choices
    assert all(c["title"] is None and c["visible"] for c in choices), choices

    wimi_page.locator(css=f'{card} [data-action="reject-never-related"]').click()
    _wait(wimi_page, "(() => { const c = document.querySelector('[data-proposal-id=\""
          + str(pid) + "\"]'); return c && c.dataset.status === 'rejected'; })()",
          EVENT_MS, "the card to show rejected")
    rows = [dict(r) for r in db.fetchall(
        "SELECT from_subject_id, to_subject_id, relation_type_id, kind"
        " FROM subject_relation_rejections")]
    assert rows == [{"from_subject_id": payload["from_subject_id"],
                     "to_subject_id": payload["to_subject_id"],
                     "relation_type_id": payload["relation_type_id"],
                     "kind": "not_related"}], rows
    assert "never related" in wimi_page.eval_js(
        "document.getElementById('proposals-status').textContent")
    with pytest.raises(ProposalError, match="never related"):
        db.create_proposal("relation.create", payload)


@pytest.mark.slow
@pytest.mark.regression
def test_a_pair_marked_never_related_after_filing_offers_reject_only(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    payload = _seed(db)
    filed = db.create_proposal("relation.create", payload)
    pid = filed["proposal_id"]
    db.record_relation_rejection(payload["from_subject_id"], payload["to_subject_id"],
                                 kind="not_related",
                                 relation_type_id=payload["relation_type_id"])
    _open(wimi_page, pid)
    shape = wimi_page.eval_js(
        f"(() => {{ const c = document.querySelector('[data-proposal-id=\"{pid}\"]');"
        f" return {{ accept: c.querySelectorAll('[data-action=accept]').length,"
        f"   reject: c.querySelectorAll('[data-action=reject]').length,"
        f"   sentence: c.querySelector('.proposal-sentence').textContent }}; }})()")
    assert shape["accept"] == 0 and shape["reject"] == 1, shape
    assert "never related" in shape["sentence"], shape
