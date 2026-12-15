"""Session setup's list shows each session's kind, filters by it, and Edit
Session sets a kind on a session that has none (#998, owner 2026-11-17).

Seeded: one session of each kind, the third with none, as every session
made before m047 is. The badge reads Practice, Practice exam and
Unspecified (never a guess). The Kind filter narrows the list. Then the
unspecified session is edited with real input: Edit is a hit-tested click,
the Kind select is chosen by typing its label on the focused select
(type-ahead, #995's reasoning), and Save Changes is a click; the row in the
database is what is asserted.

Before #998 there is no badge, no Kind filter and no Kind select, so each
step fails at its first query.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from _helpers.plan_start import SETUP_READY, choose_by_typing
from _helpers.w114_form_ready import centre_of, poll, real_click
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

READY = SETUP_READY.replace(
    "; }", " && document.querySelectorAll('.prev-session-card').length === 3; }")

BADGES = ("JSON.stringify(Object.fromEntries([...document.querySelectorAll("
          "'.prev-session-card')].map(c => [c.querySelector('.prev-session-name').textContent,"
          " (c.querySelector('.session-kind-badge') || {}).textContent || null])))")


@pytest.mark.slow
@pytest.mark.regression
def test_the_list_shows_and_filters_the_kind_and_edit_sets_it(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Kind List Exam")
    ids = {}
    for name, kind in (("Block one", "practice"), ("Mock one", "practice_exam"),
                       ("Old block", None)):
        ids[name] = db.create_review_session(
            exam_context_id=exam.id, total_questions=40, total_incorrect=4,
            session_name=name, date_encountered=date.today(), session_kind=kind).id

    wimi_page.goto("session-setup", query={"exam_id": exam.id})
    assert poll(wimi_page, READY, timeout_ms=30000), "the session list never drew"

    assert json.loads(wimi_page.eval_js(BADGES)) == {
        "Block one": "Practice", "Mock one": "Practice exam", "Old block": "Unspecified"}
    # #733: no badge is painted in capitals.
    assert wimi_page.eval_js(
        "[...document.querySelectorAll('.session-kind-badge')]"
        ".every(b => getComputedStyle(b).textTransform === 'none')")

    choose_by_typing(wimi_page, '[data-testid="sessions-kind-filter"]', "Unspecified")
    assert poll(wimi_page, "document.querySelectorAll('.prev-session-card').length === 1",
                timeout_ms=5000), "the Kind filter did not narrow the list"
    assert json.loads(wimi_page.eval_js(BADGES)) == {"Old block": "Unspecified"}

    real_click(wimi_page, centre_of(
        wimi_page, f'[data-session-id="{ids["Old block"]}"] .prev-session-actions button:nth-child(2)'))
    assert poll(wimi_page, "document.getElementById('edit-session-modal').classList.contains('active')",
                timeout_ms=5000), "Edit Session did not open"
    # Positive control: an unspecified session opens on Unspecified, not on a
    # guessed kind.
    assert wimi_page.eval_js("document.getElementById('edit-session-kind').value") == "unspecified"
    choose_by_typing(wimi_page, '[data-testid="session-edit-kind"]', "Practice exam")
    assert wimi_page.eval_js("document.getElementById('edit-session-kind').value") == "practice_exam"
    real_click(wimi_page, centre_of(wimi_page, "#edit-session-save"))

    assert poll(wimi_page, "document.querySelectorAll('.prev-session-card').length === 0",
                timeout_ms=10000), "the edited session should leave the Unspecified view"
    row = db.fetchone("SELECT session_kind FROM review_sessions WHERE id = ?",
                      (ids["Old block"],))
    assert row["session_kind"] == "practice_exam"
