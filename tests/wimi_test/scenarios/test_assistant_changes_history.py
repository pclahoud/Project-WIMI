"""#1117 Wave 5: the Assistant changes page is a history, in the running app.

An assistant's changes are made at once (Wave 2), so the page that used to
be a queue of proposals now lists what the assistant DID. Seeded through the
scenario's own connection, as the MCP server reaches the file: two changes
applied in one batch (``apply_direct``, the call the GUI's hop makes) and,
in a second batch, a removal that asks first and so is still pending.

With real, hit-tested clicks:

* the pending removal sits at the top, under *Waiting for your answer*,
  with Accept and Reject; the applied changes sit under *What the assistant
  did*, each saying it was applied and when, each with its own **Undo this
  change** and neither with Accept or Reject;
* the dashboard's count is the waiting change only;
* Undo on one change undoes that change and leaves the other;
* Accept on the removal archives the subject, and the *Waiting* section
  goes once nothing waits.

Mutation checks, each turning this red: draw every card in one section
(drop the ``part()`` split in proposals_review.js); offer Accept on an
applied card; drop the per-change Undo from proposal_cards.js.
"""
from __future__ import annotations

import pytest

from database.proposal_test_ops import register_test_ops
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call
from _helpers.w114_form_ready import poll

GATE = ("!document.querySelector('[data-page-gated]').hasAttribute('inert')"
        " && !!document.querySelector('.proposal-card')")


@pytest.fixture(autouse=True)
def _ops():
    register_test_ops()


def _card(pid: int) -> str:
    return f'[data-proposal-id="{pid}"]'


def _source(db, name):
    return db.fetchone("SELECT * FROM question_sources WHERE source_name = ?", (name,))


@pytest.mark.slow
@pytest.mark.regression
def test_the_history_lists_applied_changes_with_undo_and_a_waiting_removal_on_top(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W5 history", exam_description="",
                                  hierarchy_levels=["System"])
    renal = db.create_subject_node(exam_context=exam.exam_name, name="Renal",
                                   level_type="System")

    first = db.create_proposal("test.create_source", {"name": "UWorld"})
    second = db.create_proposal("test.create_source", {"name": "Amboss"},
                                batch_id=first["batch_id"])
    for filed in (first, second):
        assert db.apply_direct(filed["proposal_id"])["status"] == "applied"
    removal = db.create_proposal("test.archive_subject", {"node_id": renal.id})
    a, b, r = first["proposal_id"], second["proposal_id"], removal["proposal_id"]
    assert db.apply_direct(r)["status"] == "asks_first"

    wimi_page.goto("assistant-proposals")
    assert poll(wimi_page, GATE, timeout_ms=60000), "the page did not open"

    shape = wimi_page.eval_js(f"""(() => {{
        const sections = [...document.querySelectorAll('#proposals-list > .proposals-section')];
        const card = (id) => document.querySelector('[data-proposal-id="' + id + '"]');
        const where = (id) => card(id).closest('.proposals-section').dataset.section;
        const actions = (id) => [...card(id).querySelectorAll('[data-action]')]
            .map(x => x.dataset.action).filter(x => !x.endsWith('-reject'));
        return {{
            title: document.querySelector('h1').textContent,
            sections: sections.map(s => [s.dataset.section,
                s.querySelector('.proposals-section-title').textContent,
                s.querySelector('.proposals-section-title').tagName]),
            where: [where({a}), where({b}), where({r})],
            actions: [actions({a}), actions({b}), actions({r})],
            state: card({a}).querySelector('.proposal-state').textContent,
            undoBatch: !!document.querySelector(
                '[data-section=history] [data-action=undo-batch]'),
            restInWaiting: !!document.querySelector(
                '[data-section=waiting] [data-action=accept-rest]'),
        }};
    }})()""")
    assert shape["title"] == "Assistant changes", shape
    assert shape["sections"] == [
        ["waiting", "Waiting for your answer", "H2"],
        ["history", "What the assistant did", "H2"]], shape
    assert shape["where"] == ["history", "history", "waiting"], shape
    # An applied change: its own Undo, and no Accept or Reject.
    assert shape["actions"][0] == ["undo-change"], shape
    assert shape["actions"][1] == ["undo-change"], shape
    assert shape["actions"][2] == ["accept", "reject"], shape
    assert shape["state"].startswith("Applied on "), shape
    assert shape["undoBatch"] is True and shape["restInWaiting"] is False, shape

    # The dashboard's link counts what waits, not what was done.
    assert call(wimi_page, "await api.getPendingProposalCount()")["pending"] == 1

    # Undo one change: that change only.
    wimi_page.locator(css=f'{_card(a)} [data-action="undo-change"]').click()
    assert poll(wimi_page, f"document.querySelector('{_card(a)}').dataset.status === 'undone'",
                timeout_ms=15000), "the change was not undone"
    assert not _source(db, "UWorld")["is_active"]
    assert _source(db, "Amboss")["is_active"]
    after = wimi_page.eval_js(f"""(() => {{
        const c = document.querySelector('{_card(a)}');
        return {{ undo: !!c.querySelector('[data-action=undo-change]'),
                  state: c.querySelector('.proposal-state').textContent,
                  status: document.getElementById('proposals-status').textContent }};
    }})()""")
    assert after["undo"] is False, after
    assert after["state"].startswith("Applied, then undone on "), after
    assert after["status"] == "Undid 1 change.", after

    # Accept the waiting removal.
    wimi_page.locator(css=f'{_card(r)} [data-action="accept"]').click()
    assert poll(wimi_page, f"document.querySelector('{_card(r)}').dataset.status === 'applied'",
                timeout_ms=15000), "the removal was not accepted"
    assert db.fetchone("SELECT status FROM subject_nodes WHERE id = ?",
                       (renal.id,))["status"] == "archived"
    assert poll(wimi_page, "!document.querySelector('[data-section=waiting]')"
                f" && document.querySelector('{_card(r)}').closest('.proposals-section')"
                ".dataset.section === 'history'", timeout_ms=15000)
    assert call(wimi_page, "await api.getPendingProposalCount()")["pending"] == 0
