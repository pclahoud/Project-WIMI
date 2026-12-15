"""The assistant's proposals, end to end in the running app (#984 Wave 1).

A proposal is filed from a SECOND connection -- the scenario's own
``wimi_session.user.db``, which is how the MCP server reaches the file --
and the app has to notice on its own: the notifier's ``PRAGMA
data_version`` poll, the bridge signal ``assistantEvent``, and a page that
connected to it in its own JS world. That makes the first scenario the
project's first test that a bridge SIGNAL reaches a page (plan,
reconciliation note 6): no page connected to one before.

The second drives the review page with real clicks: the card shows every
field with separate Accept and Reject, an edited field is what gets
applied, and Undo this batch reverses it. Every operation is a test one,
registered in this process and in the --test-mode app.
"""
from __future__ import annotations

import pytest

from database.proposal_test_ops import register_test_ops
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

GATE_MS = 60000
EVENT_MS = 15000  # the notifier polls every 2 s


def _wait(page: WimiPage, expression: str, ms: int, what: str):
    for _ in range(ms // 100):
        value = page.eval_js(expression)
        if value:
            return value
        page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


def _source(db, name):
    return db.fetchone("SELECT * FROM question_sources WHERE source_name = ?", (name,))


@pytest.fixture(autouse=True)
def _ops():
    register_test_ops()


@pytest.mark.slow
@pytest.mark.regression
def test_a_proposal_from_another_connection_reaches_the_dashboard(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    wimi_page.goto("dashboard")
    _wait(wimi_page, "typeof api !== 'undefined' && api.isReady", GATE_MS, "the API")
    wimi_page.eval_js(
        "window.__assistantEvents = [];"
        " api.onAssistantEvent(e => window.__assistantEvents.push(e)); true")
    wimi_page.wait_for_timeout(300)
    assert wimi_page.eval_js("document.getElementById('proposalsLink').hidden") is True

    db.create_proposal("test.create_source", {"name": "UWorld"})

    events = _wait(wimi_page,
                   "window.__assistantEvents.length ? window.__assistantEvents : null",
                   EVENT_MS, "assistantEvent to reach the page")
    assert events == [{"kind": "proposals_changed", "pending": 1}], events
    # The dashboard's own listener repainted the link without a reload.
    badge = _wait(wimi_page,
                  "(() => { const l = document.getElementById('proposalsLink');"
                  " const b = document.getElementById('proposalsBadge');"
                  " return !l.hidden && !b.hidden ? b.textContent : null; })()",
                  EVENT_MS, "the proposals badge")
    assert badge == "1"
    assert wimi_page.eval_js(
        "document.getElementById('proposalsLink').getAttribute('aria-label')"
    ) == "Assistant changes, 1 waiting"  # renamed in #1117 Wave 5


@pytest.mark.slow
@pytest.mark.regression
def test_review_accept_an_edited_proposal_then_undo_the_batch(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    filed = db.create_proposal(
        "test.create_source", {"name": "UWorld", "url": "https://u.example"},
        rationale='You use it daily.<img src=x onerror="window.__pwned=1">')
    pid = filed["proposal_id"]
    wimi_page.goto("assistant-proposals")
    _wait(wimi_page, "!document.querySelector('[data-page-gated]').hasAttribute('inert')"
          " && !!document.querySelector('.proposal-card')", GATE_MS, "the review page")

    card = f'[data-proposal-id="{pid}"]'
    shape = wimi_page.eval_js(
        "(() => { const c = document.querySelector('" + card.replace("'", "\\'") + "');"
        " return { accept: c.querySelectorAll('[data-action=accept]').length,"
        "          reject: c.querySelectorAll('[data-action=reject]').length,"
        "          inputs: [...c.querySelectorAll('[data-field-key]')].map(i => i.dataset.fieldKey),"
        "          reason: c.querySelector('.proposal-rationale').textContent,"
        "          imgs: c.querySelectorAll('img').length }; })()")
    # Never one press accepting hidden content (#60): every field is on the
    # card and Accept and Reject are two buttons.
    assert shape["accept"] == 1 and shape["reject"] == 1, shape
    assert shape["inputs"] == ["name", "url"], shape
    assert "You use it daily." in shape["reason"]
    assert shape["imgs"] == 0 and wimi_page.eval_js("window.__pwned === undefined")

    wimi_page.locator(css=f"#proposal-{pid}-name").fill("UWorld Step 1")
    wimi_page.locator(css=f'{card} [data-action="accept"]').click()
    _wait(wimi_page, "document.querySelector('" + card.replace("'", "\\'")
          + "').dataset.status === 'applied'", EVENT_MS, "the card to show accepted")
    assert _source(db, "UWorld Step 1") is not None
    assert _source(db, "UWorld") is None

    wimi_page.locator(css='[data-action="undo-batch"]').click()
    status = _wait(wimi_page,
                   "(() => { const t = document.getElementById('proposals-status').textContent;"
                   " return t.startsWith('Undid') ? t : null; })()",
                   EVENT_MS, "the undo message")
    assert status == "Undid 1 change."
    assert not _source(db, "UWorld Step 1")["is_active"]


@pytest.mark.slow
@pytest.mark.regression
def test_reject_with_a_note_goes_back_to_the_assistant(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    filed = db.create_proposal("test.create_source", {"name": "Amboss"})
    pid = filed["proposal_id"]
    wimi_page.goto("assistant-proposals")
    _wait(wimi_page, "!!document.querySelector('.proposal-card')", GATE_MS, "the review page")
    card = f'[data-proposal-id="{pid}"]'
    wimi_page.locator(css=f'{card} [data-action="reject"]').click()
    wimi_page.locator(css=f"#proposal-{pid}-reject-note").fill("I have it already")
    wimi_page.locator(css=f'{card} [data-action="confirm-reject"]').click()
    _wait(wimi_page, "(() => { const c = document.querySelector('[data-proposal-id=\""
          + str(pid) + "\"]'); return c && c.dataset.status === 'rejected'; })()",
          EVENT_MS, "the card to show rejected")
    status = db.get_proposal_status(filed["batch_id"])["proposals"][0]
    assert status["status"] == "rejected"
    assert status["reject_note"] == "I have it already"
    assert _source(db, "Amboss") is None


@pytest.mark.slow
@pytest.mark.regression
def test_a_new_proposal_keeps_an_edit_in_progress_and_the_wait_line_follows(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    """#1000 review. A redraw keeps a card whose status has not changed, so a
    field the student is part way through is not wiped when an assistant
    files something else (#60's update() rule). Mutation check: make
    reuseCard return null and the typed name is gone. The dependent's line
    names the change it waits for, never an id no card shows (#174), and
    goes once that change is accepted -- on the kept card, not a rebuilt one.
    """
    db = wimi_session.user.db
    first = db.create_proposal("test.create_source", {"name": "UWorld"})
    a = first["proposal_id"]
    wimi_page.goto("assistant-proposals")
    _wait(wimi_page, "!document.querySelector('[data-page-gated]').hasAttribute('inert')"
          " && !!document.querySelector('.proposal-card')", GATE_MS, "the review page")
    wimi_page.locator(css=f"#proposal-{a}-name").fill("UWorld typed")
    wimi_page.eval_js(f"document.querySelector('[data-proposal-id=\"{a}\"]')"
                      ".__marker = 'kept'; true")

    second = db.create_proposal("test.create_source", {"name": "Amboss"},
                                batch_id=first["batch_id"], depends_on_proposal_id=a)
    b = second["proposal_id"]
    _wait(wimi_page, f"!!document.querySelector('[data-proposal-id=\"{b}\"]')",
          EVENT_MS, "the second proposal's card")
    kept = wimi_page.eval_js(
        f"(() => {{ const c = document.querySelector('[data-proposal-id=\"{a}\"]');"
        f" return {{ marker: c.__marker || null,"
        f"   value: document.getElementById('proposal-{a}-name').value }}; }})()")
    assert kept == {"marker": "kept", "value": "UWorld typed"}, kept
    line = wimi_page.eval_js(
        f"document.querySelector('[data-proposal-id=\"{b}\"] .proposal-state').textContent")
    assert "Add a question bank called UWorld." in line, line
    assert f"proposal {a}" not in line

    wimi_page.eval_js(f"document.querySelector('[data-proposal-id=\"{b}\"]')"
                      ".__marker = 'kept'; true")
    wimi_page.locator(css=f'[data-proposal-id="{a}"] [data-action="accept"]').click()
    _wait(wimi_page, f"document.querySelector('[data-proposal-id=\"{a}\"]')"
          ".dataset.status === 'applied'", EVENT_MS, "the first card to show accepted")
    after = wimi_page.eval_js(
        f"(() => {{ const c = document.querySelector('[data-proposal-id=\"{b}\"]');"
        f" return {{ marker: c.__marker || null,"
        f"   line: !!c.querySelector('.proposal-state') }}; }})()")
    assert after == {"marker": "kept", "line": False}, after
    assert _source(db, "UWorld typed") is not None
