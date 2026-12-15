"""#1193 Wave 11 (owner, #1199): the exam wizard in edit mode says when an
assistant changes the exam it has open, and keeps the student's typing.

The wizard is a form being filled in, so it is never redrawn (the entry
form's rule, #984 Wave 5). An outside client calls the REAL
``propose_exam_change`` on the in-app server for the exam being edited:

* the description is written to the database but NOT drawn;
* the name the student is typing stays as typed, and keeps focus;
* the wizard's live region says the assistant changed the exam and that
  their changes here are kept.

The control: a change to ANOTHER exam says nothing here.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.screen_driving import call_tool, enable_writes, in_app_server
from _helpers.w114_form_ready import centre_of, poll, real_click, real_type

READY = ("typeof examWizard !== 'undefined' && !!examWizard && examWizard.isEditMode"
         " && document.getElementById('exam-name').value === 'W11 wizard'")
NOTICE = "document.querySelector('[data-testid=wizard-assistant-notice]').textContent.trim()"


@pytest.mark.slow
@pytest.mark.regression
def test_a_change_to_the_open_exam_is_said_not_drawn(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W11 wizard", exam_description="mine",
                                  hierarchy_levels=["System"])
    other = db.create_exam_context(exam_name="W11 other", exam_description="",
                                   hierarchy_levels=["System"])

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    wimi_page.goto("exam-wizard", query={"edit": exam.id})
    assert poll(wimi_page, READY, timeout_ms=30000)

    real_click(wimi_page, centre_of(wimi_page, "#exam-name"))
    wimi_page.eval_js("(() => { const f = document.getElementById('exam-name');"
                      " f.setSelectionRange(f.value.length, f.value.length); return true; })()")
    real_type(wimi_page, " edited")

    with in_app_server(wimi_page) as url:
        reply = call_tool(url, "propose_exam_change", {
            "exam_context_id": other.id, "changes": {"exam_description": "elsewhere"}})
        assert reply.get("status") == "applied", reply
        wimi_page.wait_for_timeout(1500)
        assert wimi_page.eval_js(NOTICE) == "", "a change to another exam said something"

        reply = call_tool(url, "propose_exam_change", {
            "exam_context_id": exam.id, "changes": {"exam_description": "From the assistant"}})
        assert reply.get("status") == "applied", reply
        assert poll(wimi_page, f"{NOTICE}.includes('Your changes here are kept')",
                    timeout_ms=15000)

    row = db.fetchone("SELECT exam_description FROM exam_contexts WHERE id = ?", (exam.id,))
    assert row["exam_description"] == "From the assistant"
    kept = wimi_page.eval_js("""(() => ({
        name: document.getElementById('exam-name').value,
        description: document.getElementById('exam-description').value,
        focused: document.activeElement && document.activeElement.id }))()""")
    assert kept == {"name": "W11 wizard edited", "description": "mine",
                    "focused": "exam-name"}, kept
