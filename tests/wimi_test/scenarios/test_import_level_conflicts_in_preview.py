"""Regression: a re-import asks about levels the file only implies (#1159 Wave 2).

Owner, #1159 decision 3, on re-importing a file with no ``level_type``:
*"Bring it up as a conflict for users/agents to address."* A subject the exam
already has, whose level the file gives only by position and which differs
from its level now, used to be re-levelled silently. The preview now lists it
under **Level conflicts**, Import stays disabled until every row is answered,
and the answers travel beside the file through
``importSubjectHierarchyWithAnswers``.

Driven on the **dimensioned** path (the common case; the tree loads through
``loadDimensionHierarchy``), with a real re-import of the file the subjects
came from: the preview opens through ``handleImportFileEnhanced``, as the file
input does, and every answer and the Import press are hit-tested clicks. The
outcome is read from the database.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.axis_mode import open_tree, poll

SECTION = "#import-level-conflicts"
CONFIRM = "#import-confirm-btn"
TREE = {"root_nodes": [{"name": "Cardio", "id": "c", "children": [
    {"name": "Heart", "id": "h"}, {"name": "Lungs", "id": "l"}]}]}


@pytest.fixture
def exam(wimi_session: WimiTestSession):
    db = wimi_session.user.db
    made = db.create_exam_context(exam_name="Issue 1159 W2", exam_description="conflicts",
                                  hierarchy_levels=["System", "Topic"])
    axis = db.create_dimension(exam_id=made.id, name="System", display_order=1)
    db.apply_subject_import(made.id, TREE["root_nodes"], dimension_id=axis)
    ids = {}
    for name in ("Heart", "Lungs"):
        ids[name] = db.fetchone("SELECT id FROM subject_nodes WHERE name = ?", (name,))["id"]
        with db.transaction():
            db.execute("UPDATE subject_nodes SET level_type = 'Organ' WHERE id = ?",
                       (ids[name],))
    db.conn.commit()
    return made.id, ids


def _level(db, node_id):
    return db.fetchone("SELECT level_type FROM subject_nodes WHERE id = ?",
                       (node_id,))["level_type"]


def _open_preview(page: WimiPage, file_obj: dict) -> None:
    text = json.dumps(json.dumps(file_obj))
    page.eval_js(f"""
        (async () => {{
            const f = new File([{text}], 'w1159.json', {{type: 'application/json'}});
            await window.handleImportFileEnhanced({{target: {{files: [f], value: 'w1159.json'}}}});
            return true;
        }})()
    """, await_promise=True)


def _plan_drawn(page: WimiPage) -> bool:
    return poll(page, lambda: page.eval_js(
        "!!document.querySelector('#import-merge-plan .import-plan-stats')"), bool) is True


def _rows(page: WimiPage) -> list[dict]:
    return page.eval_js("""
        Array.from(document.querySelectorAll('[data-testid="level-conflict-row"]'))
            .map(r => ({id: Number(r.dataset.subjectId),
                        text: r.textContent.replace(/\\s+/g, ' ').trim()}))
    """)


def _disabled(page: WimiPage) -> bool:
    return page.eval_js(f"document.querySelector({json.dumps(CONFIRM)}).disabled")


@pytest.mark.slow
@pytest.mark.regression
def test_a_reimport_asks_each_level_and_imports_the_answers(
        wimi_session: WimiTestSession, wimi_page: WimiPage, exam):
    exam_id, ids = exam
    db = wimi_session.user.db
    open_tree(wimi_page, exam_id)
    assert wimi_page.eval_js("window.TreeState.usesDimensions") is True

    _open_preview(wimi_page, TREE)
    shown = poll(wimi_page, lambda: wimi_page.eval_js(
        f"!!document.querySelector({json.dumps(SECTION)})"), bool)
    assert shown is True, "the preview never listed the level conflicts"

    rows = _rows(wimi_page)
    assert sorted(r["id"] for r in rows) == sorted(ids.values())
    heart = next(r for r in rows if r["id"] == ids["Heart"])
    assert 'Keep "Organ"' in heart["text"] and 'Take "Topic"' in heart["text"]
    assert _disabled(wimi_page), "Import was offered with conflicts unanswered"

    wimi_page.locator(css=f'[data-testid="level-conflict-file-{ids["Heart"]}"]').click()
    assert _disabled(wimi_page), "Import was offered with one conflict unanswered"
    wimi_page.locator(css=f'[data-testid="level-conflict-keep-{ids["Lungs"]}"]').click()
    enabled = poll(wimi_page, lambda: _disabled(wimi_page), lambda v: v is False)
    assert enabled is False, "Import stayed disabled with every conflict answered"

    since = wimi_page.mark_bridge_calls()
    wimi_page.locator(css=CONFIRM).click()
    done = poll(wimi_page, lambda: _level(db, ids["Heart"]), lambda v: v == "Topic")
    assert done == "Topic", "the answer to take the file's level was not applied"
    assert _level(db, ids["Lungs"]) == "Organ", "a kept level was changed"
    assert "importSubjectHierarchyWithAnswers" in [
        c.get("method") for c in wimi_page.get_bridge_calls(since_ts=since)]


@pytest.mark.slow
@pytest.mark.regression
def test_keep_all_answers_every_row(
        wimi_session: WimiTestSession, wimi_page: WimiPage, exam):
    exam_id, ids = exam
    db = wimi_session.user.db
    open_tree(wimi_page, exam_id)
    _open_preview(wimi_page, TREE)
    assert poll(wimi_page, lambda: wimi_page.eval_js(
        f"!!document.querySelector({json.dumps(SECTION)})"), bool) is True

    wimi_page.locator(css='[data-testid="level-conflicts-keep-all"]').click()
    assert poll(wimi_page, lambda: _disabled(wimi_page), lambda v: v is False) is False
    status = wimi_page.eval_js(
        "document.getElementById('import-level-conflicts-status').textContent")
    assert status == "All 2 answered."

    wimi_page.locator(css=CONFIRM).click()
    closed = poll(wimi_page, lambda: wimi_page.eval_js(
        "!document.getElementById('import-preview-modal').classList.contains('active')"),
        bool)
    assert closed is True, "the import never finished"
    assert (_level(db, ids["Heart"]), _level(db, ids["Lungs"])) == ("Organ", "Organ")


@pytest.mark.slow
@pytest.mark.regression
def test_a_file_that_writes_its_levels_asks_nothing(
        wimi_session: WimiTestSession, wimi_page: WimiPage, exam):
    """Negative control: a level the file writes out is not a conflict, so
    the section is absent and Import is offered."""
    exam_id, _ = exam
    open_tree(wimi_page, exam_id)
    written = json.loads(json.dumps(TREE))
    for child in written["root_nodes"][0]["children"]:
        child["level_type"] = "Organ"
    _open_preview(wimi_page, written)
    assert _plan_drawn(wimi_page), "the preview's plan never drew"

    assert wimi_page.eval_js(f"document.querySelector({json.dumps(SECTION)})") is None
    assert _disabled(wimi_page) is False
