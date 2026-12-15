"""Regression: a suggested relation shows its direction and can be corrected.

The card used to be one bold line, ``A causes B``, a type select and the
reason. A student shown *asthma causes viral infections*, which is backwards,
could change the type and the words and nothing else, so the only way out was
to reject a pair that is real.

The card now draws the relation as an arrow from one subject to the other with
the relation on it, and lets the student swap the direction and change either
subject before Add this relation. These scenarios drive that through real
input (#114: hit-tested clicks, ``Input.insertText``, a real Escape key) and
read the result from the database row, never from the page alone:

* **Swap, retype, rewrite.** Swap reverses the arrow and the read-back
  sentence, and the confirmed row runs the other way with the new type and
  the student's own reason.
* **Change a subject.** Change searches the exam's subjects, Escape puts the
  end back untouched, and a chosen result is what the row is saved with.
* **A symmetric type has no direction**, so choosing one removes Swap and
  draws a head at each end of the arrow.

The proposals come from the real producer with the model played by
``FakeModelServer``, as in ``test_relations_through_the_assistant.py``, so
each card carries the subject ids a real one does.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from _helpers.assistant_panel import FakeModelServer, call, tool_call_reply
from _helpers.page_gate import wait_for_release
from _helpers.w114_form_ready import centre_of, poll, real_click
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

FIND = '[data-testid="entry-form-relations-find"]'
CARD = '[data-testid="entry-form-relation-proposal"]'
SWAP = '[data-testid="entry-form-relation-swap"]'
TYPE = '[data-testid="entry-form-relation-type"]'
REASON = '[data-testid="entry-form-relation-reason"]'
CONFIRM = '[data-testid="entry-form-relation-confirm"]'
CHANGE_TO = '[data-testid="entry-form-relation-change-to"]'
SEARCH_TO = '[data-testid="entry-form-relation-search-to"]'

PASSAGE = 'Allergens trigger asthma by activating mast cells.'

READ = """
(() => {
  const card = document.querySelector('%s');
  if (!card) return null;
  const line = card.querySelector('.relprop-line');
  return JSON.stringify({
    from: card.querySelector('[data-testid="entry-form-relation-from"] .relprop-end-name')?.textContent ?? null,
    to: card.querySelector('[data-testid="entry-form-relation-to"] .relprop-end-name')?.textContent ?? null,
    pair: card.querySelector('.relprop-pair').textContent,
    swap: !!card.querySelector('%s'),
    both: line.classList.contains('relprop-line-both'),
    head: getComputedStyle(line, '::after').borderTopWidth,
    tail: getComputedStyle(line, '::before').borderBottomWidth,
  });
})()
""" % (CARD, SWAP)


def _seed(db) -> dict:
    exam = db.create_exam_context(exam_name='Direction Exam',
                                  exam_description='relation card direction')
    ids = {}
    for name in ('Asthma', 'Viral infections', 'Allergens', 'Atopic dermatitis'):
        ids[name] = db.create_subject_node(
            exam_context=exam.exam_name, name=name, level_type='Topic').id
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=1, total_incorrect=1,
        session_name='Direction session', date_encountered=date.today())
    entry = db.create_question_entry(session.id, 'A', 'B',
                                     explanation='<p>' + PASSAGE + '</p>')
    db.conn.commit()
    types = {t['label']: t for t in db.get_relation_types(exam.id)}
    return {'session_id': session.id, 'entry_id': entry.id, 'subjects': ids,
            'types': types}


def _reply(world) -> bytes:
    """The backwards suggestion from the report: asthma causes viral infections."""
    s, t = world['subjects'], world['types']
    return tool_call_reply('call_1', 'report_relations', {'relations': [
        {'from_subject_id': s['Asthma'], 'to_subject_id': s['Viral infections'],
         'relation_type_id': t['causes']['id'], 'reason': PASSAGE},
    ]})


def _card(page: WimiPage, world: dict, model) -> None:
    page.goto('entry-form', query={'session_id': world['session_id'],
                                   'entry': world['entry_id']})
    wait_for_release(page)
    assert poll(page, "(() => typeof EntryState !== 'undefined'"
                      " && !!EntryState.relationProposals"
                      " && !!EntryState.currentEntry"
                      " && EntryState.currentEntry.id === %d)()"
                % world['entry_id']), 'the entry form never opened the seeded entry'
    call(page, "await api.saveAssistantSettings(" + json.dumps(
        {'provider': 'local', 'model': 'fake-model',
         'endpoint': model.endpoint}) + ")")
    page.eval_js("window.__relRefreshed = false;"
                 " EntryState.relationProposals.refresh()"
                 "  .then(() => { window.__relRefreshed = true; })")
    assert poll(page, 'window.__relRefreshed === true')
    assert poll(page, "(() => { const b = document.querySelector('%s');"
                      " return !!b && !b.disabled; })()" % FIND)
    real_click(page, centre_of(page, FIND))
    assert poll(page, "document.querySelectorAll('%s').length === 1" % CARD,
                timeout_ms=30000), 'the assistant pass drew no card'


def _read(page: WimiPage) -> dict:
    return json.loads(page.eval_js(READ))


def _press(page: WimiPage, selector: str) -> None:
    page.eval_js("document.querySelector('%s').scrollIntoView({block: 'center'})"
                 % selector)
    real_click(page, centre_of(page, selector))


def _type(page: WimiPage, text: str) -> None:
    page.tab.Input.insertText(text=text)


def _key(page: WimiPage, key: str, code: int) -> None:
    for kind in ('keyDown', 'keyUp'):
        page.tab.Input.dispatchKeyEvent(type=kind, key=key, code=key,
                                        windowsVirtualKeyCode=code)


def _row(db, relation_id: int) -> dict:
    return dict(db.fetchone(
        "SELECT from_subject_id, to_subject_id, relation_type_id, reason, "
        "confirmed_at FROM subject_relations WHERE id = ?", (relation_id,)))


def _relation_id(page: WimiPage) -> int:
    return int(page.eval_js(
        "document.querySelector('%s').getAttribute('data-relation-id')" % CARD))


@pytest.mark.slow
@pytest.mark.regression
def test_swap_retype_and_rewrite_then_add(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    world = _seed(db)
    s, t = world['subjects'], world['types']
    with FakeModelServer([_reply(world)]) as model:
        _card(wimi_page, world, model)
        before = _read(wimi_page)
        assert (before['from'], before['to']) == ('Asthma', 'Viral infections'), before
        assert before['pair'] == 'Asthma causes Viral infections', before
        # Positive control for the arrow: one head, pointing at the to end.
        assert before['head'] == '8px' and not before['both'], before
        relation_id = _relation_id(wimi_page)

        _press(wimi_page, SWAP)
        swapped = _read(wimi_page)
        assert (swapped['from'], swapped['to']) == ('Viral infections', 'Asthma'), swapped
        assert swapped['pair'] == 'Viral infections causes Asthma', swapped

        wimi_page.eval_js(
            "(() => { const s = document.querySelector('%s');"
            " s.value = '%d'; s.dispatchEvent(new Event('change')); })()"
            % (TYPE, t['risk factor for']['id']))
        assert _read(wimi_page)['pair'] == 'Viral infections risk factor for Asthma'

        _press(wimi_page, REASON)
        wimi_page.eval_js("document.querySelector('%s').select()" % REASON)
        _type(wimi_page, 'Colds set off asthma attacks.')

        # Nothing is written before the press.
        assert _row(db, relation_id)['confirmed_at'] is None
        _press(wimi_page, CONFIRM)
        assert poll(wimi_page, "document.querySelectorAll('%s').length === 0"
                    % CARD), 'the card stayed after Add this relation'

    row = _row(db, relation_id)
    assert (row['from_subject_id'], row['to_subject_id']) == (
        s['Viral infections'], s['Asthma']), f'the row was not reversed: {row}'
    assert row['relation_type_id'] == t['risk factor for']['id'], row
    assert row['reason'] == 'Colds set off asthma attacks.', row
    assert row['confirmed_at'] is not None, row


@pytest.mark.slow
@pytest.mark.regression
def test_change_a_subject_escape_restores_and_a_choice_is_saved(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    world = _seed(db)
    s = world['subjects']
    with FakeModelServer([_reply(world)]) as model:
        _card(wimi_page, world, model)
        relation_id = _relation_id(wimi_page)

        # Escape puts the end back as it was.
        _press(wimi_page, CHANGE_TO)
        assert poll(wimi_page, "document.activeElement === "
                               "document.querySelector('%s')" % SEARCH_TO), (
            'Change did not put the cursor in the search box')
        _type(wimi_page, 'Aller')
        _key(wimi_page, 'Escape', 27)
        assert poll(wimi_page, "!document.querySelector('%s')" % SEARCH_TO)
        assert _read(wimi_page)['to'] == 'Viral infections'

        # A chosen result replaces the end, and the sentence follows.
        _press(wimi_page, CHANGE_TO)
        _type(wimi_page, 'Atopic')
        result = '[data-testid="entry-form-relation-result-%d"]' % s['Atopic dermatitis']
        assert poll(wimi_page, "!!document.querySelector('%s')" % result), (
            'the subject search offered no result for a seeded subject')
        _press(wimi_page, result)
        after = _read(wimi_page)
        assert after['to'] == 'Atopic dermatitis', after
        assert after['pair'] == 'Asthma causes Atopic dermatitis', after

        _press(wimi_page, CONFIRM)
        assert poll(wimi_page, "document.querySelectorAll('%s').length === 0"
                    % CARD), 'the card stayed after Add this relation'

    row = _row(db, relation_id)
    assert (row['from_subject_id'], row['to_subject_id']) == (
        s['Asthma'], s['Atopic dermatitis']), row
    assert row['confirmed_at'] is not None, row


@pytest.mark.slow
@pytest.mark.regression
def test_a_symmetric_type_has_no_direction_to_swap(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    world = _seed(db)
    symmetric = [t for t in world['types'].values() if t['is_symmetric']]
    assert symmetric, 'the seeded list has no symmetric type to choose'
    with FakeModelServer([_reply(world)]) as model:
        _card(wimi_page, world, model)
        assert _read(wimi_page)['swap'], 'sanity: Swap is offered for causes'
        wimi_page.eval_js(
            "(() => { const s = document.querySelector('%s');"
            " s.value = '%d'; s.dispatchEvent(new Event('change')); })()"
            % (TYPE, symmetric[0]['id']))
        read = _read(wimi_page)
        assert not read['swap'], f'Swap is still offered for a symmetric type: {read}'
        assert read['both'] and read['tail'] == '8px' and read['head'] == '8px', read
