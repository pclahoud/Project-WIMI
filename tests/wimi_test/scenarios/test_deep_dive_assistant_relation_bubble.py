"""#1117 Wave 4: a relation an assistant made carries "Entered by the AI
assistant" on the subject deep dive -- in the Related Topics list, as a
bubble with Undo, and on its line in the subject map, whose handle says so
in its name -- with real presses and real typing.

* **An edit clears it:** the student opens the relation's Edit dialog,
  types a reason of their own and saves; the bubble goes from the row, the
  map's handle loses its mark, and the store's mark is cleared.
* **Undo works:** a second relation the assistant made asks once in its
  bubble (Undo removes the whole relation: "Remove the relation", with
  "Keep it"); the second press removes it from the database and the list.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import apply_now
from _helpers.screen_driving import press
from _helpers.w114_form_ready import centre_of, poll, real_click, real_type

MINE = " My own words about the pressure."


def _bubble(relation_id: int) -> str:
    return f'.assistant-mark[data-mark-key="relation-mark-{relation_id}"]'


def _relation(db, relation_id: int):
    return db.fetchone("SELECT reason FROM subject_relations WHERE id = ?", (relation_id,))


@pytest.mark.slow
@pytest.mark.regression
def test_a_relation_bubble_clears_on_edit_and_undoes(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W1117 relations", exam_description="")
    htn = db.create_subject_node(exam_context=exam.exam_name, name="W4 Hypertension",
                                 level_type="Topic")
    neph = db.create_subject_node(exam_context=exam.exam_name, name="W4 Nephrosclerosis",
                                  level_type="Topic")
    stroke = db.create_subject_node(exam_context=exam.exam_name, name="W4 Stroke",
                                    level_type="Topic")
    first = apply_now(db, "relation.create", {
        "from_subject_id": htn.id, "to_subject_id": neph.id,
        "reason": "Pressure scars the arterioles."})["result"]["relation_id"]
    second = apply_now(db, "relation.create", {
        "from_subject_id": htn.id, "to_subject_id": stroke.id,
        "reason": "Pressure weakens the vessel wall."})["result"]["relation_id"]

    wimi_page.goto("subject-deep-dive", query={"subject": htn.id, "exam": exam.id})
    assert poll(wimi_page, f"!!document.querySelector('{_bubble(first)}')"
                           f" && !!document.querySelector('{_bubble(second)}')"), \
        "the Related Topics rows carry no bubble"
    assert wimi_page.eval_js(
        f"document.querySelector('{_bubble(first)} .assistant-mark-text').textContent"
    ) == "Entered by the AI assistant"
    handle = f"[data-testid=deep-dive-map-line-handle-{first}]"
    assert poll(wimi_page, f"(document.querySelector('{handle}') || {{}}).dataset"
                           f" && document.querySelector('{handle}').dataset.assistant === 'true'"
                           f" && document.querySelector('{handle}').getAttribute('aria-label')"
                           f".endsWith('Entered by the AI assistant')"), \
        "the subject map's line handle does not say the assistant made it"

    # The student edits the reason in the Edit dialog: real press, real typing.
    press(wimi_page, f"[data-testid=deep-dive-relation-edit-{first}]")
    reason = "[data-testid=relation-edit-reason]"
    assert poll(wimi_page, f"!!document.querySelector('{reason}')")
    real_click(wimi_page, centre_of(wimi_page, reason))
    wimi_page.eval_js(f"(() => {{ const t = document.querySelector('{reason}');"
                      " t.setSelectionRange(t.value.length, t.value.length); })()")
    real_type(wimi_page, MINE)
    press(wimi_page, "[data-testid=relation-edit-save]")
    waited = 0
    while not _relation(db, first)["reason"].endswith(MINE) and waited < 10000:
        wimi_page.wait_for_timeout(200)
        waited += 200
    assert _relation(db, first)["reason"].endswith(MINE)
    assert poll(wimi_page, f"!document.querySelector('{_bubble(first)}')"
                           f" && !!document.querySelector('{_bubble(second)}')"), \
        "the student's edit left the bubble up, or took the other relation's too"
    assert poll(wimi_page, f"!!document.querySelector('{handle}')"
                           f" && document.querySelector('{handle}').dataset.assistant !== 'true'")
    assert db.get_assistant_marks("relation", [first]) == []

    # Undo on the other relation: it removes the relation, so it asks once.
    undo = f"{_bubble(second)} [data-testid=assistant-mark-undo]"
    press(wimi_page, undo)
    asked = wimi_page.eval_js(
        f"(() => {{ const b = document.querySelector('{_bubble(second)}');"
        " return [b.querySelector('[data-testid=assistant-mark-undo]').textContent,"
        " !b.querySelector('[data-testid=assistant-mark-keep]').hidden]; })()")
    assert asked == ["Remove the relation", True], asked
    wimi_page.wait_for_timeout(400)
    assert _relation(db, second) is not None, "the first press removed it"
    press(wimi_page, undo)
    waited = 0
    while _relation(db, second) is not None and waited < 10000:
        wimi_page.wait_for_timeout(200)
        waited += 200
    assert _relation(db, second) is None, "Undo did not remove the relation"
    assert poll(wimi_page, f"!document.querySelector('[data-testid=deep-dive-relation-{second}]')")
