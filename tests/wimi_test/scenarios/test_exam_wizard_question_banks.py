"""The exam wizard and Edit Exam list an exam's question banks (#831 Wave 4,
owner 2026-11-20).

The Exam Information step has a *Question banks* section: banks from the
library, or a new one by name and address, in order (the first is the exam's
default in the browser pane). A library bank with a confirmed results format
on another exam offers to copy it -- opt-in, the format only, never which
subjects its categories go to. A new exam's banks are saved right after the
exam is made; Edit Exam saves them in its one transaction, and removing a
bank takes it off this exam only.

Driven with real input: hit-tested clicks, typed text, and the library
select set from the page with its change event (as other select-driven
scenarios here do). Measured at 1130x689, machine B's clamped viewport.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import pytest

from _helpers.w114_form_ready import poll
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

FORMAT = {"result_column": "Result", "category_columns": ["Subject"]}
OFFER = "!!document.querySelector('[data-testid=\"bank-format-offer\"]')"


def _next(page: WimiPage, expected: str) -> None:
    page.locator(css="#btn-next").click()
    assert poll(page, f"examWizard.getCurrentStepType() === '{expected}'",
                timeout_ms=10000), (
        f"Next did not reach {expected!r}: {page.eval_js('examWizard.getCurrentStepType()')}")


def _seed(db):
    step1 = db.create_exam_context(exam_name="QB Step 1", exam_description="")
    cardio = db.create_subject_node("QB Step 1", "QB Cardio", "System")
    uworld = db.create_question_source("QB UWorld", exam_ids=[step1.id])
    amboss = db.create_question_source("QB Amboss", exam_ids=[step1.id])
    db.set_bank_result_format(uworld.id, step1.id, FORMAT)
    db.set_bank_category_subjects(uworld.id, step1.id,
                                  [{"category": "Cardiology", "subject_id": cardio.id}])
    db.conn.commit()
    return step1, uworld, amboss


def _pick(page: WimiPage, bank_id: int) -> None:
    page.eval_js(f"""(() => {{ const s = document.getElementById('exam-banks-pick');
        s.value = '{bank_id}'; s.dispatchEvent(new Event('change', {{bubbles: true}})); }})()""")
    page.locator(testid="wizard-exam-banks-add").click()


def _banks_loaded(page: WimiPage) -> bool:
    return poll(page, "!!examWizard.banks && examWizard.banks.loaded"
                      " && !document.getElementById('btn-exam-banks-new').disabled",
                timeout_ms=15000)


def _fits(page: WimiPage, testid: str) -> dict:
    return page.eval_js(f"""(() => {{
        const e = document.querySelector('[data-testid="{testid}"]');
        e.scrollIntoView({{block: 'center'}});
        const r = e.getBoundingClientRect();
        return {{w: r.width, inside: r.left >= 0 && r.right <= innerWidth
                 && r.top >= 0 && r.bottom <= innerHeight, vw: innerWidth, vh: innerHeight}};
    }})()""")


@pytest.mark.slow
@pytest.mark.regression
def test_a_new_exam_lists_its_banks_and_copies_a_format(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    step1, uworld, amboss = _seed(db)
    page = wimi_page
    page.goto("exam-wizard")
    page.tab._tab.Emulation.setDeviceMetricsOverride(
        width=1130, height=689, deviceScaleFactor=0, mobile=False)
    try:
        assert poll(page, "typeof examWizard !== 'undefined' && !!examWizard"
                          " && examWizard.getCurrentStepType() === 'type'", timeout_ms=20000)
        _next(page, "template")
        page.locator(testid="wizard-step1-template-scratch").click()
        _next(page, "info")
        page.locator(testid="wizard-exam-name-input").click()
        page.tab.Input.insertText(text="QB New Exam")
        assert _banks_loaded(page), "the question banks never loaded"
        fit = _fits(page, "wizard-exam-banks-add")
        assert fit["w"] > 0 and fit["inside"] and [fit["vw"], fit["vh"]] == [1130, 689], fit

        # UWorld has a confirmed format on QB Step 1: offered, and copied.
        _pick(page, uworld.id)
        assert poll(page, OFFER, timeout_ms=8000), "no offer to copy the format"
        text = page.eval_js("document.querySelector('[data-testid=\"bank-format-offer\"]')"
                            ".textContent")
        assert "is not copied" in text and "From QB Step 1" in text, text
        page.locator(testid=f"bank-format-offer-{step1.id}").click()
        page.locator(testid="bank-format-offer-done").click()
        assert poll(page, f"!{OFFER}", timeout_ms=4000)
        # Amboss has none: no offer (the dialog above is the positive control).
        _pick(page, amboss.id)
        page.wait_for_timeout(600)
        assert page.eval_js(OFFER) is False
        # And a new bank, typed.
        page.locator(testid="wizard-exam-banks-new-name").click()
        page.tab.Input.insertText(text="QB Kaplan")
        page.locator(testid="wizard-exam-banks-new-url").click()
        page.tab.Input.insertText(text="kaplan.example")
        page.locator(testid="wizard-exam-banks-new-add").click()
        rows = page.eval_js("[...document.querySelectorAll('#exam-banks-list li')]"
                            ".map(li => li.querySelector('.exam-banks-name').textContent)")
        assert rows == ["QB UWorld", "QB Amboss", "QB Kaplan"], rows

        _next(page, "hierarchy")
        _next(page, "length")
        _next(page, "weights")
        _next(page, "review")
        assert page.eval_js("document.getElementById('summary-banks').textContent") == (
            "QB UWorld, QB Amboss, QB Kaplan")
        page.locator(testid="wizard-create-button").click()
        assert poll(page, "!document.getElementById('success-modal').classList.contains('hidden')",
                    timeout_ms=15000), page.eval_js(
            "document.getElementById('error-message').textContent")
    finally:
        page.tab._tab.Emulation.clearDeviceMetricsOverride()

    exam = db.get_exam_context_by_name("QB New Exam")
    ids = db.get_exam_question_source_ids(exam.id)
    assert ids[:2] == [uworld.id, amboss.id] and len(ids) == 3, ids
    kaplan = db.get_question_source(ids[2])
    assert kaplan.source_name == "QB Kaplan" and kaplan.url == "https://kaplan.example"
    assert db.get_bank_result_format(uworld.id, exam.id)["result_column"] == "Result"
    assert db.get_bank_category_subjects(uworld.id, exam.id) == []
    assert db.get_bank_result_format(amboss.id, exam.id) is None


@pytest.mark.slow
@pytest.mark.regression
def test_edit_exam_adds_removes_and_copies_in_its_one_save(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    step1, uworld, amboss = _seed(db)
    step2 = db.create_exam_context(exam_name="QB Step 2", exam_description="")
    db.add_question_source_to_exam(amboss.id, step2.id)
    db.conn.commit()
    page = wimi_page
    page.goto("exam-wizard", query={"edit": step2.id})
    assert poll(page, "typeof examWizard !== 'undefined' && !!examWizard"
                      " && examWizard.isEditMode && examWizard.getCurrentStepType() === 'info'",
                timeout_ms=20000)
    assert _banks_loaded(page)
    assert page.eval_js("[...document.querySelectorAll('#exam-banks-list li .exam-banks-name')]"
                        ".map(e => e.textContent)") == ["QB Amboss"]

    page.locator(testid=f"wizard-exam-bank-remove-{amboss.id}").click()
    _pick(page, uworld.id)
    assert poll(page, OFFER, timeout_ms=8000), "no offer to copy the format"
    page.locator(testid=f"bank-format-offer-{step1.id}").click()
    page.locator(testid="bank-format-offer-done").click()
    assert poll(page, f"!{OFFER}", timeout_ms=4000)
    note = page.eval_js(f"document.querySelector('[data-testid=\"wizard-exam-bank-{uworld.id}\"]')"
                        ".textContent")
    assert "results format copied from QB Step 1" in note, note

    mark = page.mark_bridge_calls()
    _next(page, "hierarchy")
    _next(page, "length")
    _next(page, "weights")
    _next(page, "review")
    page.locator(testid="wizard-create-button").click()
    record = page.wait_for_bridge_call("saveExamEdit", since_ts=mark, timeout_ms=15000)
    assert not record.get("error"), record
    assert poll(page, "!document.getElementById('success-modal').classList.contains('hidden')",
                timeout_ms=15000)

    assert db.get_exam_question_source_ids(step2.id) == [uworld.id]
    assert db.get_question_source(amboss.id) is not None
    assert step1.id in db.get_question_source(amboss.id).exam_ids  # only unlisted here
    assert db.get_bank_result_format(uworld.id, step2.id)["result_column"] == "Result"
    assert db.get_bank_category_subjects(uworld.id, step2.id) == []
