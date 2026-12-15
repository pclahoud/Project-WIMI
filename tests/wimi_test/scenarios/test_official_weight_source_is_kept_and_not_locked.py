"""Official means "from the blueprint", and the source picked is the one stored (#448, #454).

Three defects in one save path and one payload, measured in a running WIMI:

* **#454** -- ``getSubjectHierarchy``'s ``node_to_dict`` was a key whitelist
  without ``weight_source``, ``relative_weight`` or ``weight_locked``. On an
  exam **without dimensions** the Add Child modal reads
  ``parentNode.weight_source`` to choose between **Weight** and **Relative
  Weight**, so it never offered Relative Weight under an official parent.
  The dimensioned path loads ``SELECT *`` and always did.
* **#448, the relabel** -- once that branch is reachable, ``saveNewNode``'s
  relative branch wrote ``weight_source = 'derived'`` whatever the student
  chose. ``derived`` claims WIMI computed a number the student typed.
* **#448, the lock** -- the range branch set ``weight_locked`` for
  ``official`` and the other two branches did not. The owner's decision
  (2026-11-11): *"Remove the lock; it was never meant to."* Official records
  provenance and locks nothing, on any branch, and the label stops saying
  "(Locked)".

The scenario runs on a plain exam on purpose: that is the load path #454 was
about, and the one on which the relabel was unreachable before.

The text inputs are filled and the Save, Add Root and range-toggle controls
pressed through the harness (hit-tested ``Input.dispatchMouseEvent``). The
Weight Source ``<select>`` is set by value with a ``change`` event, because a
native dropdown's popup is not reachable through CDP; ``saveNewNode`` reads the
select's value.
"""
from __future__ import annotations

from typing import Any

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession


def _poll(page: WimiPage, expression: str, *, timeout_ms: int = 15_000) -> Any:
    elapsed, last = 0, None
    while elapsed < timeout_ms:
        last = page.eval_js(expression)
        if last:
            return last
        page.wait_for_timeout(100)
        elapsed += 100
    return last


def _choose_source(page: WimiPage, value: str) -> None:
    page.eval_js(
        f"""
        (() => {{
            const s = document.getElementById('modal-weight-source');
            s.value = {value!r};
            s.dispatchEvent(new Event('change', {{ bubbles: true }}));
        }})()
        """
    )


def _wait_for_row(page: WimiPage, db, name: str) -> dict:
    row = None
    for _ in range(60):
        row = db.fetchone(
            'SELECT id, weight_source, weight_locked, relative_weight, '
            'exam_weight_low, exam_weight_high FROM subject_nodes '
            "WHERE name = ? AND status = 'active'", (name,))
        if row:
            return dict(row)
        page.wait_for_timeout(250)
    raise AssertionError(f'{name!r} was never created, so nothing is measured')


def _modal_open(page: WimiPage) -> Any:
    return _poll(
        page,
        "(() => { const m = document.getElementById('node-modal');"
        " return !!(m && m.classList.contains('active')); })()",
    )


def _open_tree(page: WimiPage, exam_id: int, node_id: int) -> None:
    page.goto('tree-editor', query={'exam_id': exam_id})
    # `TreeState` is a top-level `const`, not a property of `window`.
    loaded = _poll(
        page,
        f'(() => typeof TreeState !== "undefined" && TreeState.flatNodes '
        f'&& TreeState.flatNodes.has({node_id}))()',
    )
    assert loaded, 'the tree editor never loaded the seeded subject'
    assert not page.eval_js('!!TreeState.usesDimensions'), (
        'this scenario is about the plain load path (#454); the exam it '
        'seeded turned out to use dimensions')


@pytest.mark.slow
@pytest.mark.regression
def test_a_child_of_an_official_parent_keeps_the_source_picked(
    wimi_session: WimiTestSession,
    wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    db._ensure_phase2_schema()
    exam = db.create_exam_context(
        exam_name='W448 Child Source',
        exam_description='#448/#454: a typed share keeps its source',
    )
    parent = db.create_subject_node_with_weight(
        exam_context=exam.exam_name, name='W448 Official Parent',
        level_type='System', exam_weight_low=20, exam_weight_high=20,
        weight_source='official',
    )

    _open_tree(wimi_page, exam.id, parent.id)

    # #454: the plain payload now carries the three fields.
    loaded = wimi_page.eval_js(
        f"""
        (() => {{
            const n = TreeState.flatNodes.get({parent.id});
            return {{
                source: n.weight_source === undefined ? '<absent>' : n.weight_source,
                has_rel: 'relative_weight' in n,
                locked: n.weight_locked === undefined ? '<absent>' : n.weight_locked,
            }};
        }})()
        """
    )
    assert loaded['source'] == 'official', (
        f'the plain hierarchy payload carries weight_source='
        f'{loaded["source"]!r}; the dimensioned path carries the column, and '
        f'the Add Child modal reads it (#454)')
    assert loaded['has_rel'], 'the plain payload omits relative_weight (#454)'
    assert loaded['locked'] is False, (
        f'weight_locked reached the page as {loaded["locked"]!r} (#454)')

    wimi_page.eval_js(f'window.addChild({parent.id})')
    assert _modal_open(wimi_page), 'the Add Child modal did not open'
    label = wimi_page.eval_js(
        "document.getElementById('modal-weight-mode-label').textContent.trim()")
    assert label == 'Relative Weight', (
        f'Add Child under an official parent reads {label!r}; on a plain exam '
        f'it must offer the parent share, as a dimensioned exam does (#454)')

    wimi_page.locator(css='#modal-node-name').fill('W448 Typed Share')
    wimi_page.locator(css='#modal-node-weight').fill('30')
    _choose_source(wimi_page, 'user_estimate')
    wimi_page.locator(css='#node-modal-save').click()

    row = _wait_for_row(wimi_page, db, 'W448 Typed Share')
    assert row['weight_source'] == 'user_estimate', (
        f'the student chose User Estimate and WIMI stored '
        f'{row["weight_source"]!r}. "derived" says WIMI computed a number the '
        f'student typed (#448)')
    assert (row['relative_weight'] is not None
            and float(row['relative_weight']) == 30.0), (
        f'the typed share was stored as {row["relative_weight"]!r}, so the '
        f'relative branch was not the one taken')
    assert not row['weight_locked'], row


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.parametrize('use_range', [True, False], ids=['range', 'single'])
def test_official_records_the_source_and_locks_nothing(
    wimi_session: WimiTestSession,
    wimi_page: WimiPage,
    use_range: bool,
) -> None:
    db = wimi_session.user.db
    db._ensure_phase2_schema()
    kind = 'Band' if use_range else 'Figure'
    exam = db.create_exam_context(
        exam_name=f'W448 Official {kind}',
        exam_description='#448: Official does not lock',
    )
    existing = db.create_subject_node_with_weight(
        exam_context=exam.exam_name, name='W448 Existing Root',
        level_type='System', exam_weight_low=10, exam_weight_high=10,
        weight_source='user_defined',
    )

    _open_tree(wimi_page, exam.id, existing.id)
    wimi_page.locator(css='#btn-add-root').click()
    assert _modal_open(wimi_page), 'the Add Subject modal did not open'

    option = wimi_page.eval_js(
        "document.querySelector('#modal-weight-source option[value=official]')"
        ".textContent.trim()")
    hint = wimi_page.eval_js(
        "document.querySelector('#weight-source-help .source-hint.official')"
        ".textContent.trim()")
    assert 'lock' not in option.lower(), (
        f'the option still reads {option!r}; Official does not lock (#448)')
    assert 'lock' not in hint.lower(), (
        f'the hint still reads {hint!r}; Official does not lock (#448)')

    name = f'W448 Official {kind} Subject'
    wimi_page.locator(css='#modal-node-name').fill(name)
    if use_range:
        wimi_page.locator(css='#modal-weight-range-toggle').click()
        wimi_page.locator(css='#modal-weight-low').fill('15')
        wimi_page.locator(css='#modal-weight-high').fill('20')
    else:
        wimi_page.locator(css='#modal-node-weight').fill('15')
    _choose_source(wimi_page, 'official')
    wimi_page.locator(css='#node-modal-save').click()

    row = _wait_for_row(wimi_page, db, name)
    assert row['weight_source'] == 'official', row
    assert float(row['exam_weight_low']) == 15.0, row
    assert not row['weight_locked'], (
        f'Official locked the weight on the {kind.lower()} path; the owner '
        f'decided it records provenance and locks nothing (#448)')
