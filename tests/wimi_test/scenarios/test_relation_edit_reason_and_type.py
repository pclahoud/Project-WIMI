"""Regression: a relation's reason and type are edited from its row (#1007 Wave 4b).

Owner's decision on #1007 (comment 13665): relations become editable, reason
and type only, through one dialog opened from an **Edit** action beside
Remove (and from the graph's relation lines, which Wave 4 wires to the same
``openEditModal``). Before this, the only way to change a relation was to
remove it and write it again, and #484's refusal text said so.

Driven through the real page with hit-tested clicks and real key events,
because each property here is one a DOM-level check passes against a broken
page: a dialog opened by ``el.click()`` proves nothing about whether the
button is reachable, and a value written into the textarea skips the input
handler that disables Save.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers import a11y


BEFORE = 'Afferent arteriolar sclerosis, first draft.'
AFTER = 'Hyaline arteriolosclerosis narrows the afferent arteriole.'


def _seed(db) -> dict:
    exam = db.create_exam_context(
        exam_name='Relation Edit Exam',
        exam_description='#1007 Wave 4b -- edit a relation in place',
    )
    htn = db.create_subject_node(
        exam_context=exam.exam_name, name='RE Hypertension', level_type='Topic')
    neph = db.create_subject_node(
        exam_context=exam.exam_name, name='RE Nephrosclerosis', level_type='Topic')
    db.conn.commit()
    types = {t['label']: t['id'] for t in db.get_relation_types(exam.id)}
    rel = db.create_subject_relation(
        htn.id, neph.id, BEFORE, relation_type_id=types['causes'])
    # A second relation on the same pair, so a retype onto "causes" collides.
    other = db.create_subject_relation(
        htn.id, neph.id, 'Long-standing pressure is a risk.',
        relation_type_id=types['risk factor for'])
    return {'exam': exam.id, 'htn': htn.id, 'neph': neph.id,
            'rel': rel['id'], 'other': other['id'], 'types': types}


def _wait_for(page: WimiPage, expression: str, *, tries: int = 100):
    value = None
    for _ in range(tries):
        value = page.eval_js(expression)
        if value:
            return value
        page.wait_for_timeout(100)
    return value


def _sel(testid: str) -> str:
    return f'[data-testid="{testid}"]'


def _exists(testid: str) -> str:
    return f"!!document.querySelector('{_sel(testid)}')"


def _open(page: WimiPage, seed: dict) -> None:
    page.goto('subject-deep-dive',
              query={'subject': seed['htn'], 'exam': seed['exam']})
    assert _wait_for(page, _exists(f"deep-dive-relation-edit-{seed['rel']}")), (
        'The relation row never offered Edit')


def _row(page: WimiPage, relation_id: int) -> dict:
    return json.loads(page.eval_js(f"""
        (() => {{
            const row = document.querySelector('{_sel(f"deep-dive-relation-{relation_id}")}');
            return JSON.stringify(row ? {{
                label: row.querySelector('.relation-direction').textContent.trim(),
                reason: row.querySelector('.relation-reason').textContent.trim(),
            }} : null);
        }})()
    """))


def _choose_type(page: WimiPage, label_fragment: str) -> str:
    """Set the Relation select to the option whose text contains the fragment.

    A value write plus a change event, as the create modal's scenarios do:
    how a closed <select> is driven by keys is platform-dependent (#995),
    and the select's keyboard is not what is under test here.
    """
    return page.eval_js(f"""
        (() => {{
            const select = document.querySelector('{_sel("relation-edit-type")}');
            const opt = Array.from(select.options)
                .find(o => o.textContent.includes({json.dumps(label_fragment)}));
            if (!opt) return null;
            select.value = opt.value;
            select.dispatchEvent(new Event('change'));
            return opt.textContent.trim();
        }})()
    """)


@pytest.mark.slow
@pytest.mark.regression
def test_editing_a_relation_changes_its_reason_and_type(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = _seed(wimi_session.user.db)
    _open(wimi_page, seed)
    a11y.enable(wimi_page)

    edit = a11y.ax_node(wimi_page, _sel(f"deep-dive-relation-edit-{seed['rel']}"))
    assert (edit['role'], edit['name']) == ('button', 'Edit'), a11y.describe(edit)

    # ---- open with a hit-tested click ------------------------------------
    wimi_page.locator(testid=f"deep-dive-relation-edit-{seed['rel']}").click()
    assert _wait_for(wimi_page, _exists('relation-edit-modal')), 'No edit dialog'
    dialog = a11y.ax_node(wimi_page, '[data-testid="relation-edit-modal"] [role="dialog"]')
    assert (dialog['role'], dialog['name']) == ('dialog', 'Edit relation'), (
        a11y.describe(dialog))
    focused = a11y.active_element(wimi_page)
    assert focused['testid'] == 'relation-edit-reason', (
        f'Focus should start in the reason, not {focused!r}')
    assert wimi_page.eval_js(
        f"document.querySelector('{_sel('relation-edit-reason')}').value") == BEFORE

    # ---- the reason stays mandatory ---------------------------------------
    wimi_page.eval_js(f"document.querySelector('{_sel('relation-edit-reason')}').select()")
    a11y.real_key(wimi_page, 'Backspace')
    assert wimi_page.eval_js(
        f"document.querySelector('{_sel('relation-edit-save')}').disabled") is True, (
        'Save must be disabled once the reason is blank')

    # ---- a new reason and a new type ---------------------------------------
    a11y.real_type(wimi_page, AFTER)
    chose = _choose_type(wimi_page, 'complication of')
    assert chose and chose.startswith('RE Hypertension complication of'), chose
    wimi_page.locator(testid='relation-edit-save').click()

    assert _wait_for(wimi_page, f"!{_exists('relation-edit-modal')}"), (
        'The dialog did not close after a successful save')
    assert _wait_for(wimi_page, f"""
        (() => {{
            const r = document.querySelector('{_sel(f"deep-dive-relation-reason-{seed['rel']}")}');
            return r && r.textContent.trim() === {json.dumps(AFTER)};
        }})()
    """), f"The row did not redraw with the new reason: {_row(wimi_page, seed['rel'])!r}"
    assert _row(wimi_page, seed['rel']) == {
        'label': 'Complication of', 'reason': AFTER}

    row = wimi_session.user.db.get_subject_relation(seed['rel'])
    assert row['reason'] == AFTER
    assert row['relation_type_id'] == seed['types']['complication of']
    assert (row['from_subject_id'], row['to_subject_id']) == (seed['htn'], seed['neph'])

    focused = a11y.active_element(wimi_page)
    assert focused['testid'] == f"deep-dive-relation-edit-{seed['rel']}", (
        f'Focus should return to the row\'s Edit, not {focused!r}')


@pytest.mark.slow
@pytest.mark.regression
def test_a_colliding_type_is_refused_in_the_dialog_and_nothing_changes(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = _seed(wimi_session.user.db)
    _open(wimi_page, seed)

    wimi_page.locator(testid=f"deep-dive-relation-edit-{seed['other']}").click()
    assert _wait_for(wimi_page, _exists('relation-edit-modal'))
    assert _choose_type(wimi_page, 'RE Hypertension causes')
    wimi_page.locator(testid='relation-edit-save').click()

    error = _wait_for(wimi_page, f"""
        (() => {{
            const e = document.querySelector('{_sel('relation-edit-error')}');
            return e && !e.hidden ? e.textContent.trim() : null;
        }})()
    """)
    assert error and '"causes"' in error and 'IntegrityError' not in error, error
    assert wimi_page.eval_js(_exists('relation-edit-modal')), (
        'A refused edit must leave the dialog open with the sentence')
    row = wimi_session.user.db.get_subject_relation(seed['other'])
    assert row['relation_type_id'] == seed['types']['risk factor for']


@pytest.mark.slow
@pytest.mark.regression
def test_escape_closes_the_edit_without_saving_and_returns_focus(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = _seed(wimi_session.user.db)
    _open(wimi_page, seed)

    wimi_page.locator(testid=f"deep-dive-relation-edit-{seed['rel']}").click()
    assert _wait_for(wimi_page, _exists('relation-edit-modal'))
    a11y.real_type(wimi_page, ' and more')
    a11y.real_key(wimi_page, 'Escape')

    assert _wait_for(wimi_page, f"!{_exists('relation-edit-modal')}"), (
        'Escape did not close the edit dialog')
    assert wimi_session.user.db.get_subject_relation(seed['rel'])['reason'] == BEFORE
    focused = a11y.active_element(wimi_page)
    assert focused['testid'] == f"deep-dive-relation-edit-{seed['rel']}", focused
