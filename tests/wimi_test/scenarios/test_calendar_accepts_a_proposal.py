"""An assistant's plan accepted in the Calendar, then undone as a batch
(#984 Wave 3, decision 10's exit criterion).

The proposal is filed from a SECOND connection (the scenario's own
``wimi_session.user.db``, which is how the MCP server reaches the file).
The Calendar, opened on the proposal's day through ``?date=`` (the review
list's "Review in Calendar" link), draws it as a ghost chip; a real click
on the chip, an edit on the card in the day panel and a real click on
Accept write the plan as edited. The Assistant proposals page then shows a
second calendar proposal with a link to the Calendar and no Accept, and
"Undo this batch" takes the accepted plan away again.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from database import proposal_ops
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

GATE_MS = 60000
STEP_MS = 15000


def _wait(page: WimiPage, expression: str, ms: int, what: str):
    for _ in range(ms // 100):
        value = page.eval_js(expression)
        if value:
            return value
        page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


def _plans(db, title):
    return db.fetchone("SELECT COUNT(*) AS n FROM planned_sessions WHERE title = ?",
                       (title,))["n"]


@pytest.fixture(autouse=True)
def _ops():
    proposal_ops.register_builtin_ops()


@pytest.mark.slow
@pytest.mark.regression
def test_accept_a_ghost_chip_in_the_calendar_then_undo_the_batch(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Proposal Exam")
    # 15 days out: never in the week the Calendar would open on by itself,
    # so the chip is drawn only if ?date= moved the anchor (#984 review of
    # PR #1002: today + 2 was in view Monday to Friday).
    day = (date.today() + timedelta(days=15)).isoformat()
    filed = db.create_proposal("plans.create_planned_session", {
        "planned_date": day, "exam_context_id": exam.id, "title": "Assistant block",
        "planned_questions": 40}, rationale="You have a free afternoon.")
    pid, batch = filed["proposal_id"], filed["batch_id"]

    wimi_page.goto("calendar", query={"date": day})
    _wait(wimi_page, "(() => { const g = document.querySelector('[data-page-gated]');"
          " return !!g && !g.hasAttribute('inert'); })()", GATE_MS, "the calendar gate")
    chip = f'.cal-ghost[data-proposal-id="{pid}"][data-date="{day}"]'
    _wait(wimi_page, f"!!document.querySelector('{chip}')", STEP_MS, "the ghost chip")
    assert _plans(db, "Assistant block") == 0
    # ?date= also opens the day panel on that day, with no click.
    panel = wimi_page.eval_js(
        f"(() => {{ const p = document.getElementById('cal-day-panel');"
        f" return {{ hidden: p.hidden, card: !!p.querySelector('[data-proposal-id=\"{pid}\"]') }};"
        f" }})()")
    assert panel == {"hidden": False, "card": True}, panel

    wimi_page.locator(css=chip).click()
    card = f'li.cal-day-proposal[data-proposal-id="{pid}"]'
    _wait(wimi_page, f"!!document.querySelector('{card} [data-action=accept]')",
          STEP_MS, "the proposal's card in the day panel")
    shape = wimi_page.eval_js(
        f"(() => {{ const c = document.querySelector('{card}');"
        f" return {{ reject: c.querySelectorAll('[data-action=reject]').length,"
        f"   elsewhere: c.querySelectorAll('[data-action=review-elsewhere]').length,"
        f"   reason: c.querySelector('.proposal-rationale').textContent }}; }})()")
    assert shape["reject"] == 1 and shape["elsewhere"] == 0, shape
    assert "You have a free afternoon." in shape["reason"]

    title = f"#proposal-{pid}-title"
    wimi_page.locator(css=title).fill("Edited")
    # A second proposal on the same day, from the other connection, redraws
    # the day panel while the student is typing. The edit, and the focus
    # that the next keystrokes need, survive it (#984 review of PR #1002).
    redraw = db.create_proposal("plans.create_planned_session", {
        "planned_date": day, "exam_context_id": exam.id, "title": "Redraw"},
        batch_id=batch)
    _wait(wimi_page, f"!!document.querySelector('li.cal-day-proposal"
          f"[data-proposal-id=\"{redraw['proposal_id']}\"]')", STEP_MS,
          "the redraw that the second proposal causes")
    kept = wimi_page.eval_js(
        f"(() => {{ const i = document.querySelector('{title}');"
        f" return {{ value: i.value, focused: document.activeElement === i }}; }})()")
    assert kept == {"value": "Edited", "focused": True}, kept
    wimi_page.tab.Input.insertText(text=" block")
    assert wimi_page.eval_js(f"document.querySelector('{title}').value") == "Edited block"
    wimi_page.locator(css=f'{card} [data-action="accept"]').click()
    _wait(wimi_page, f"!document.querySelector('{chip}')"
          f" && !!document.querySelector('td[data-date=\"{day}\"] [data-kind=planned]')",
          STEP_MS, "the ghost to become a planned chip")
    assert _plans(db, "Edited block") == 1
    assert _plans(db, "Assistant block") == 0

    # A second calendar proposal, in the same batch: the review list links
    # to the Calendar and does not accept it (decision 10).
    other = db.create_proposal("plans.create_planned_session", {
        "planned_date": day, "exam_context_id": exam.id, "title": "Second"},
        batch_id=batch)
    wimi_page.goto("assistant-proposals")
    _wait(wimi_page, f"!!document.querySelector('[data-proposal-id=\"{other['proposal_id']}\"]')",
          GATE_MS, "the review page")
    links = wimi_page.eval_js(
        f"(() => {{ const c = document.querySelector('[data-proposal-id=\"{other['proposal_id']}\"]');"
        f" const a = c.querySelector('[data-action=review-elsewhere]');"
        f" return {{ accept: c.querySelectorAll('[data-action=accept]').length,"
        f"   href: a ? a.getAttribute('href') : null }}; }})()")
    assert links == {"accept": 0, "href": f"calendar.html?date={day}"}, links

    wimi_page.locator(css=f'[data-batch-id="{batch}"] [data-action="undo-batch"]').click()
    status = _wait(wimi_page,
                   "(() => { const t = document.getElementById('proposals-status').textContent;"
                   " return t.startsWith('Undid') ? t : null; })()",
                   STEP_MS, "the undo message")
    assert status == "Undid 1 change."
    assert _plans(db, "Edited block") == 0


@pytest.mark.slow
@pytest.mark.regression
def test_a_calendar_proposal_whose_plan_is_gone_offers_reject_only(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    """The Calendar cannot draw a proposal whose plan was deleted, so the
    review list must not send the student there, nor offer Accept (#174,
    #984 review of PR #1002)."""
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Gone Exam")
    plan = db.create_planned_session(date.today() + timedelta(days=3), exam_context_id=exam.id)
    gone = db.create_proposal("plans.change_planned_session",
                              {"planned_id": plan["id"], "title": "Renamed"})
    db.create_proposal("plans.change_planned_session",
                       {"planned_id": plan["id"], "notes": "Also"}, batch_id=gone["batch_id"])
    db.delete_planned_session(plan["id"])

    wimi_page.goto("assistant-proposals")
    sel = f'[data-proposal-id="{gone["proposal_id"]}"]'
    _wait(wimi_page, f"!!document.querySelector('{sel}')", GATE_MS, "the review page")
    shape = wimi_page.eval_js(
        f"(() => {{ const c = document.querySelector('{sel}');"
        f" const b = document.querySelector('[data-batch-id=\"{gone['batch_id']}\"]');"
        f" return {{ accept: c.querySelectorAll('[data-action=accept]').length,"
        f"   elsewhere: c.querySelectorAll('[data-action=review-elsewhere]').length,"
        f"   reject: c.querySelectorAll('[data-action=reject]').length,"
        f"   rest: b.querySelectorAll('[data-action=accept-rest]').length,"
        f"   sentence: c.querySelector('.proposal-sentence').textContent }}; }})()")
    assert {k: shape[k] for k in ("accept", "elsewhere", "reject", "rest")} == {
        "accept": 0, "elsewhere": 0, "reject": 1, "rest": 0}, shape
    assert "only be rejected" in shape["sentence"]
