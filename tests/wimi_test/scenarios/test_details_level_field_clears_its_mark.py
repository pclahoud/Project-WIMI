"""#1159 Wave 3: the details panel's Level field saves a subject's level and
clears the assistant's mark on it, ON THE DIMENSIONED PATH.

The field lists the exam's levels, plus the subject's own when the list
does not have it, labelled so. Changing it with the keyboard saves through
``updateSubjectNode``, which accepts only a listed level (Wave 0's
``set_subject_levels``), and the student's own edit clears the
*Entered by the AI assistant* bubble beside it (#1117: an edit clears a
mark; looking does not).

Wave 4's ``subject.set_level`` op does not exist yet, so the mark is a
``("subject", id, "level_type")`` row added to an applied assistant
rename, which is the shape that op will write. The rename's own ``name``
mark must survive: only the level was edited.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import apply_now
from _helpers.w114_form_ready import centre_of, poll, real_click

BUBBLE = '.assistant-mark[data-mark-key="tree-detail-level_type"]'


def _key(page: WimiPage, key: str, code: str, vk: int) -> None:
    for kind in ("rawKeyDown", "keyUp"):
        page.tab.Input.dispatchKeyEvent(type=kind, key=key, code=code,
                                        windowsVirtualKeyCode=vk,
                                        nativeVirtualKeyCode=vk)
    page.wait_for_timeout(80)


@pytest.mark.slow
@pytest.mark.regression
def test_the_level_field_saves_and_clears_its_bubble(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W1159 level field", exam_description="",
                                  hierarchy_levels=["System", "Topic", "Detail"])
    axis = db.create_dimension(exam.id, "System", 1)
    subject = db.create_subject_node(exam_context=exam.exam_name, name="Valves",
                                     level_type="Topic", dimension_id=axis).id
    applied = apply_now(db, "subject.rename", {"subject_id": subject, "name": "Heart valves"})
    db.execute("INSERT INTO assistant_marks (proposal_id, target_kind, target_id, field)"
               " VALUES (?, 'subject', ?, 'level_type')", (applied["proposal_id"], subject))
    db.conn.commit()

    page = wimi_page
    page.goto("tree-editor", query={"exam_id": exam.id})
    assert poll(page, "document.querySelectorAll('[data-page-gated][inert]').length === 0"
                      " && TreeState.usesDimensions === true"
                      f" && !!document.getElementById('name-{subject}')")
    real_click(page, centre_of(page, f"#name-{subject}"))
    assert poll(page, f"!!document.querySelector('{BUBBLE}')"), \
        "no bubble beside the Level field for the assistant's level mark"
    options = page.eval_js("[...document.getElementById('edit-level').options].map(o => o.value)")
    assert options == ["System", "Topic", "Detail"], options
    assert page.eval_js("document.getElementById('edit-level').value") == "Topic"

    # Keyboard: focus the field, one step down the list -> Detail.
    page.eval_js("document.getElementById('edit-level').focus(); true")
    _key(page, "ArrowDown", "ArrowDown", 40)
    waited = 0
    while db.fetchone("SELECT level_type FROM subject_nodes WHERE id = ?",
                      (subject,))["level_type"] != "Detail" and waited < 10000:
        page.wait_for_timeout(200)
        waited += 200
    assert db.fetchone("SELECT level_type FROM subject_nodes WHERE id = ?",
                       (subject,))["level_type"] == "Detail"
    assert poll(page, f"!document.querySelector('{BUBBLE}')"), \
        "the student's own level change left the assistant's bubble up"
    fields = sorted(m["field"] for m in db.get_assistant_marks("subject", [subject]))
    assert fields == ["name"], fields
    assert page.eval_js("document.getElementById('detail-level').textContent") == "Detail"


@pytest.mark.slow
@pytest.mark.regression
def test_an_unlisted_level_is_shown_and_labelled(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W1159 unlisted", exam_description="",
                                  hierarchy_levels=["System", "Topic"])
    subject = db.create_subject_node(exam_context=exam.exam_name, name="Odd",
                                     level_type="Subtopic").id
    db.conn.commit()

    page = wimi_page
    page.goto("tree-editor", query={"exam_id": exam.id})
    assert poll(page, "document.querySelectorAll('[data-page-gated][inert]').length === 0"
                      f" && !!document.getElementById('name-{subject}')")
    real_click(page, centre_of(page, f"#name-{subject}"))
    assert poll(page, "document.getElementById('edit-level').options.length === 3")
    labels = page.eval_js("[...document.getElementById('edit-level').options].map(o => o.textContent)")
    assert labels == ["Subtopic (not in the list)", "System", "Topic"], labels
    assert page.eval_js("document.getElementById('edit-level').value") == "Subtopic"
