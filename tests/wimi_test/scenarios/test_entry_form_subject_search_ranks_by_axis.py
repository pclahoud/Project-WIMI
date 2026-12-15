"""The Primary subject search puts the axes the entry still needs first (#1131).

Students reported that once a primary subject from one axis was on an entry,
finding the other axis's subject was hard: the list was cut to ten straight
from the fuzzy index, which knows nothing of axes, so a large axis filled
every row, and the subject just picked was still among them.

Owner 2026-11-26 (#1131): in the PRIMARY box an axis that has its one subject
(``allow_multiple`` off) is sunk, never hidden, below the axes still needed;
the Secondary box keeps the index's order; subjects already on the entry are
left out of both; each row names its axis.

The seed makes the old behaviour fail by construction: fourteen short
"Cardiac N" names in System outrank one long "Cardiac ..." name in Task for
the query "Cardiac", so with no axis ordering Task's subject is not among the
ten rows at all.
"""
from __future__ import annotations

import pytest

from _helpers.subject_search import (
    open_entry_form, poll, seed_exam, selected, subject, type_query)
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

SYSTEM_COUNT = 14
TASK_NAME = "Cardiac findings on examination of the precordium"


def _rows(wimi_page, box: str) -> list:
    return wimi_page.eval_js(
        "(() => Array.from(document.querySelectorAll("
        f"  '#{box}-subject-dropdown .subject-option:not(.subject-create-option)'))"
        "  .map(o => ({id: Number(o.dataset.id),"
        "    axis: (o.querySelector('[data-testid=\"entry-form-subject-dimension\"]') || {}).textContent || null})))()")


def _seed(db):
    exam = "Axis Exam 1131"
    exam_id, system_axis, session_id = seed_exam(db, exam, dimensioned=True)
    task_axis = db.create_dimension(exam_id=exam_id, name="Task", display_order=2)
    system_ids = [subject(db, exam, f"Cardiac {i}", level="System", dimension_id=system_axis)
                  for i in range(1, SYSTEM_COUNT + 1)]
    task_id = subject(db, exam, TASK_NAME, level="System", dimension_id=task_axis)
    return session_id, system_ids, task_id


@pytest.mark.slow
@pytest.mark.regression
def test_the_needed_axis_comes_first_and_the_full_one_is_sunk(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    session_id, system_ids, task_id = _seed(db)
    open_entry_form(wimi_page, session_id)
    assert wimi_page.eval_js("EntryState.examUsesDimensions") is True

    picked = system_ids[0]
    type_query(wimi_page, "primary", "Cardiac 1")
    wimi_page.locator(css=f'#primary-subject-dropdown .subject-option[data-id="{picked}"]').click()
    poll(wimi_page, lambda: selected(wimi_page)["primary"], lambda v: v == ["Cardiac 1"])
    assert selected(wimi_page)["primary"] == ["Cardiac 1"]

    type_query(wimi_page, "primary", "Cardiac")
    rows = poll(wimi_page, lambda: _rows(wimi_page, "primary"), lambda r: bool(r))
    ids = [r["id"] for r in rows]
    assert picked not in ids, f"the subject already on the entry is still offered: {ids}"
    assert task_id in ids, (
        f"Task's subject is not among the {len(ids)} rows; System filled the list: {ids}")
    assert ids[0] == task_id, (
        f"the axis the entry still needs must come before the full one: {ids}")
    # Sunk, not hidden: System's other subjects are still listed below it.
    assert set(ids[1:]) <= set(system_ids) and len(ids) == 10, ids
    axes = {r["id"]: r["axis"] for r in rows}
    assert axes[task_id] == "Task" and axes[ids[1]] == "System", axes


@pytest.mark.slow
@pytest.mark.regression
def test_the_secondary_box_keeps_the_index_order(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    session_id, system_ids, task_id = _seed(db)
    open_entry_form(wimi_page, session_id)
    picked = system_ids[0]
    type_query(wimi_page, "primary", "Cardiac 1")
    wimi_page.locator(css=f'#primary-subject-dropdown .subject-option[data-id="{picked}"]').click()
    poll(wimi_page, lambda: selected(wimi_page)["primary"], lambda v: v == ["Cardiac 1"])

    type_query(wimi_page, "secondary", "Cardiac")
    rows = poll(wimi_page, lambda: _rows(wimi_page, "secondary"), lambda r: bool(r))
    ids = [r["id"] for r in rows]
    assert picked not in ids, f"a subject on the entry is offered in Secondary: {ids}"
    assert task_id not in ids and set(ids) <= set(system_ids), (
        f"Secondary must keep the index's plain order: {ids}")


@pytest.mark.slow
@pytest.mark.regression
def test_the_ranking_rule(wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    """The pure step, in the page's own engine, case by case."""
    db = wimi_session.user.db
    session_id, _system_ids, _task_id = _seed(db)
    open_entry_form(wimi_page, session_id)
    out = wimi_page.eval_js("""(() => {
        const rank = window.WimiSubjectRanking.rank;
        const r = (id, d) => ({id, dimension_id: d});
        const input = [r(1, 10), r(2, 10), r(3, 20), r(4, null), r(5, 30), r(6, 20)];
        const ids = xs => xs.map(x => x.id);
        return {
          plain: ids(rank(input, {excludeIds: [2]})),
          need: ids(rank(input, {orderByNeed: true, primaryDimensionIds: [10],
                                 allowsMultiple: {10: false}})),
          allows: ids(rank(input, {orderByNeed: true, primaryDimensionIds: [10, 30],
                                   allowsMultiple: {10: false, 30: true}})),
          limit: ids(rank(input, {orderByNeed: true, primaryDimensionIds: [10], limit: 3})),
        };
    })()""")
    assert out["plain"] == [1, 3, 4, 5, 6], out          # order kept, exclusion applied
    assert out["need"] == [3, 4, 5, 6, 1, 2], out        # full axis 10 sunk, order kept within groups
    assert out["allows"] == [3, 4, 6, 5, 1, 2], out      # 30 takes more: between needed and full
    assert out["limit"] == [3, 4, 5], out
