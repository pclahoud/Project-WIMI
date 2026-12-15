"""Regression: Find related topics asks the student's assistant (#1007 Wave 2).

Through the real entry form, the real bridge and the real provider code, with
the "model" played by :class:`FakeModelServer`: an OpenAI-compatible server on
127.0.0.1 in this test process. No request leaves the machine and no real
provider is involved. Each request takes the next scripted reply, a
``report_relations`` tool call naming subject ids the test seeded.

Two scenarios:

* **The loop.** Press Find, see the cards, confirm one, reject one as Never
  related, press Find again with the model proposing both pairs again, and
  see neither come back. This replaces the GLiNER-only
  ``test_relation_proposals_press_and_confirm.py``, which needed the 845 MB
  model and skipped everywhere else.
* **The disclosure** (decision 4). A hosted kind (``openai``, pointed at the
  fake server, with a stub key in the credential store) asks once before
  anything is sent: Cancel sends nothing, Continue sends, and the next press
  does not ask again.

Presses are hit-tested clicks (#114), never ``el.click()``.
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
DISCLOSURE = '[data-testid="entry-form-relations-disclosure"]'
CONTINUE = '[data-testid="entry-form-relations-disclosure-continue"]'
CANCEL = '[data-testid="entry-form-relations-disclosure-cancel"]'
NOTE = '[data-testid="entry-form-relations-note"]'

EXPLANATION = ('<p>Hypertension is a risk factor for stroke. '
               'Metformin treats diabetes mellitus.</p>')

STUB_KEY = 'stub-key-not-real'

CARDS = """
(() => JSON.stringify(Array.from(document.querySelectorAll('%s')).map(card => ({
  relation_id: Number(card.getAttribute('data-relation-id')),
  pair: card.querySelector('.relprop-pair').textContent,
  reason: card.querySelector('[data-testid="entry-form-relation-reason"]').value,
}))))()
""" % CARD

SETTLED = ("(() => { const b = document.querySelector('%s');"
           " return !!b && b.textContent === 'Find related topics'"
           " && !b.hasAttribute('aria-disabled'); })()" % FIND)


def _seed(db) -> dict:
    exam = db.create_exam_context(exam_name='Assistant Relations Exam',
                                  exam_description='#1007 Wave 2')
    ids = {}
    for name in ('Hypertension', 'Stroke', 'Metformin', 'Diabetes mellitus'):
        ids[name] = db.create_subject_node(
            exam_context=exam.exam_name, name=name, level_type='Topic').id
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=1, total_incorrect=1,
        session_name='Assistant session', date_encountered=date.today())
    entry = db.create_question_entry(session.id, 'A', 'B', explanation=EXPLANATION)
    db.conn.commit()
    types = {t['label']: t['id'] for t in db.get_relation_types(exam.id)}
    return {'session_id': session.id, 'entry_id': entry.id, 'subjects': ids,
            'types': types}


def _reply(world) -> bytes:
    s, t = world['subjects'], world['types']
    return tool_call_reply('call_1', 'report_relations', {'relations': [
        {'from_subject_id': s['Hypertension'], 'to_subject_id': s['Stroke'],
         'relation_type_id': t['risk factor for'],
         'reason': 'High blood pressure makes a stroke more likely.'},
        {'from_subject_id': s['Metformin'], 'to_subject_id': s['Diabetes mellitus'],
         'relation_type_id': t['treats'],
         'reason': 'Metformin is a treatment for diabetes.'},
    ]})


def _open(page: WimiPage, world: dict, settings: dict) -> None:
    page.goto('entry-form', query={'session_id': world['session_id'],
                                   'entry': world['entry_id']})
    wait_for_release(page)
    assert poll(page, "(() => typeof EntryState !== 'undefined'"
                      " && !!EntryState.relationProposals"
                      " && !!EntryState.currentEntry"
                      " && EntryState.currentEntry.id === %d)()"
                % world['entry_id']), 'the entry form never opened the seeded entry'
    saved = call(page, "await api.saveAssistantSettings(" + json.dumps(settings) + ")")
    assert saved['provider'] == settings['provider'], saved


def _refresh(page: WimiPage) -> None:
    page.eval_js("window.__relRefreshed = false;"
                 " EntryState.relationProposals.refresh()"
                 "  .then(() => { window.__relRefreshed = true; })")
    assert poll(page, 'window.__relRefreshed === true')
    assert poll(page, "(() => { const b = document.querySelector('%s');"
                      " return !!b && !b.disabled; })()" % FIND), (
        'the assistant is set up, but no pressable Find button was drawn')


def _press(page: WimiPage, selector: str = FIND) -> None:
    real_click(page, centre_of(page, selector))


def _cards(page: WimiPage) -> list:
    return json.loads(page.eval_js(CARDS))


@pytest.mark.slow
@pytest.mark.regression
def test_find_confirm_reject_and_the_rejected_pair_stays_gone(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    world = _seed(db)
    with FakeModelServer([_reply(world), _reply(world)]) as model:
        _open(wimi_page, world, {'provider': 'local', 'model': 'fake-model',
                                 'endpoint': model.endpoint})
        _refresh(wimi_page)

        _press(wimi_page)
        assert poll(wimi_page, "document.querySelectorAll('%s').length === 2"
                    % CARD, timeout_ms=30000), 'the assistant pass drew no cards'
        cards = {c['pair']: c for c in _cards(wimi_page)}
        assert set(cards) == {'Hypertension risk factor for Stroke',
                              'Metformin treats Diabetes mellitus'}, cards
        assert cards['Hypertension risk factor for Stroke']['reason'] == (
            'High blood pressure makes a stroke more likely.'), (
            "each card's reason is the model's sentence, editable")

        keep = cards['Hypertension risk factor for Stroke']['relation_id']
        drop = cards['Metformin treats Diabetes mellitus']['relation_id']
        _press(wimi_page, '[data-relation-id="%d"] '
               '[data-testid="entry-form-relation-confirm"]' % keep)
        assert poll(wimi_page, "document.querySelectorAll('%s').length === 1"
                    % CARD, timeout_ms=10000), 'the confirmed card never left'
        _press(wimi_page, '[data-relation-id="%d"] '
               '[data-testid="entry-form-relation-not-related"]' % drop)
        assert poll(wimi_page, "document.querySelectorAll('%s').length === 0"
                    % CARD, timeout_ms=10000), 'the rejected card never left'

        # Again: the model proposes both pairs a second time.
        assert poll(wimi_page, SETTLED)
        _press(wimi_page)
        assert poll(wimi_page, "!!document.querySelector('%s')" % NOTE,
                    timeout_ms=30000), 'the second pass drew nothing at all'
        assert _cards(wimi_page) == [], (
            'a confirmed pair and a Never related pair came back as proposals')
        assert 'did not find' in wimi_page.eval_js(
            "document.querySelector('%s').textContent" % NOTE)

        assert len(model.requests) == 2, model.requests
        body = model.requests[0]['body']
        assert model.requests[0]['path'] == '/v1/chat/completions'
        assert [t['function']['name'] for t in body['tools']] == ['report_relations']
        sent = json.dumps(body['messages'])
        assert f"{world['subjects']['Stroke']}: Stroke" in sent
        assert model.requests[0]['auth'] is None, 'a local model got a key'

    confirmed = db.get_subject_relation(keep)
    assert confirmed is not None and confirmed['confirmed_at'] is not None
    assert confirmed['reason'] == 'High blood pressure makes a stroke more likely.'
    assert db.get_subject_relation(drop) is None
    rejections = db.fetchall(
        "SELECT from_subject_id, to_subject_id, kind FROM subject_relation_rejections")
    assert [(r['from_subject_id'], r['to_subject_id'], r['kind']) for r in rejections] == [
        (world['subjects']['Metformin'], world['subjects']['Diabetes mellitus'],
         'not_related')]
    assert db.fetchall("SELECT id FROM subject_relations WHERE origin = 'extracted'"
                       " AND confirmed_at IS NULL") == [], 'a stray proposal was written'


@pytest.mark.slow
@pytest.mark.regression
def test_a_hosted_provider_is_disclosed_once_before_anything_is_sent(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    world = _seed(db)
    with FakeModelServer([_reply(world), _reply(world)]) as model:
        _open(wimi_page, world, {'provider': 'openai', 'model': 'fake-model',
                                 'endpoint': model.endpoint})
        settings = call(wimi_page, "await api.getAssistantSettings()")
        if not settings['credential_store']:
            pytest.skip('this machine has no credential store for a hosted key')
        call(wimi_page, "await api.setAssistantKey('openai', %s)" % json.dumps(STUB_KEY))
        try:
            _refresh(wimi_page)

            _press(wimi_page)
            assert poll(wimi_page, "!!document.querySelector('%s')" % DISCLOSURE,
                        timeout_ms=10000), 'a hosted provider was not disclosed'
            text = wimi_page.eval_js("document.querySelector('%s').textContent"
                                     % DISCLOSURE)
            assert ("Find related topics sends this entry’s explanation and your "
                    "exam’s subject names to the service at 127.0.0.1 under your "
                    "key") in text, text
            assert model.requests == [], 'something was sent before Continue'

            _press(wimi_page, CANCEL)
            assert poll(wimi_page, "!document.querySelector('%s')" % DISCLOSURE)
            assert model.requests == [], 'Cancel sent the explanation anyway'

            _press(wimi_page)
            assert poll(wimi_page, "!!document.querySelector('%s')" % DISCLOSURE,
                        timeout_ms=10000), 'Cancel must not count as agreeing'
            _press(wimi_page, CONTINUE)
            assert poll(wimi_page, "document.querySelectorAll('%s').length === 2"
                        % CARD, timeout_ms=30000), 'Continue did not send'
            assert len(model.requests) == 1
            assert model.requests[0]['auth'] == f'Bearer {STUB_KEY}'

            # A third press: remembered on this computer, so it just sends.
            assert poll(wimi_page, SETTLED)
            _press(wimi_page)
            waited = 0
            while len(model.requests) < 2 and waited < 30000:
                wimi_page.wait_for_timeout(50)
                waited += 50
            assert len(model.requests) == 2, (
                'the press after Continue did not send; the disclosure is drawn: '
                + str(wimi_page.eval_js("!!document.querySelector('%s')" % DISCLOSURE)))
            assert poll(wimi_page, SETTLED, timeout_ms=30000)
            assert poll(wimi_page, "document.querySelectorAll('%s').length === 2"
                        % CARD, timeout_ms=10000)
            assert wimi_page.eval_js("!document.querySelector('%s')" % DISCLOSURE), (
                'the disclosure was asked a second time on this computer')
        finally:
            call(wimi_page, "await api.removeAssistantKey('openai')")


@pytest.mark.slow
@pytest.mark.regression
def test_an_untyped_suggestion_is_added_untyped_and_no_type_can_be_chosen(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    """The assistant may propose a relation with no type (#1007). The card's
    select must show **No type** for it, so **Add this relation** keeps it
    untyped; before the fix no option was selected, the browser selected the
    exam's FIRST type, and the relation was saved as a type the student never
    chose. The other half: choosing **No type** on a typed suggestion saves it
    untyped."""
    db = wimi_session.user.db
    world = _seed(db)
    s, t = world['subjects'], world['types']
    reply = tool_call_reply('call_1', 'report_relations', {'relations': [
        {'from_subject_id': s['Hypertension'], 'to_subject_id': s['Stroke'],
         'relation_type_id': None,
         'reason': 'Hypertension and stroke go together.'},
        {'from_subject_id': s['Metformin'], 'to_subject_id': s['Diabetes mellitus'],
         'relation_type_id': t['treats'],
         'reason': 'Metformin is a treatment for diabetes.'},
    ]})
    with FakeModelServer([reply]) as model:
        _open(wimi_page, world, {'provider': 'local', 'model': 'fake-model',
                                 'endpoint': model.endpoint})
        _refresh(wimi_page)
        _press(wimi_page)
        assert poll(wimi_page, "document.querySelectorAll('%s').length === 2"
                    % CARD, timeout_ms=30000), 'the assistant pass drew no cards'
        by_reason = {c['reason']: c['relation_id'] for c in _cards(wimi_page)}
        untyped = by_reason['Hypertension and stroke go together.']
        typed = by_reason['Metformin is a treatment for diabetes.']

        shown = wimi_page.eval_js(
            "(() => { const s = document.querySelector('[data-relation-id=\"%d\"] "
            "[data-testid=\"entry-form-relation-type\"]');"
            " return s.options[s.selectedIndex].textContent; })()" % untyped)
        assert shown == 'No type', f'an untyped suggestion showed {shown!r} as its type'

        _press(wimi_page, '[data-relation-id="%d"] '
               '[data-testid="entry-form-relation-confirm"]' % untyped)
        assert poll(wimi_page, "!document.querySelector('[data-relation-id=\"%d\"]')"
                    % untyped, timeout_ms=10000), 'the untyped card never left'

        # Choosing No type on the typed card. A closed <select> is set by
        # value here (arrow keys do not step it on macOS, #995); the press
        # that saves is a real hit-tested click.
        wimi_page.eval_js(
            "(() => { const s = document.querySelector('[data-relation-id=\"%d\"] "
            "[data-testid=\"entry-form-relation-type\"]'); s.value = '';"
            " s.dispatchEvent(new Event('change', {bubbles: true})); })()" % typed)
        _press(wimi_page, '[data-relation-id="%d"] '
               '[data-testid="entry-form-relation-confirm"]' % typed)
        assert poll(wimi_page, "document.querySelectorAll('%s').length === 0"
                    % CARD, timeout_ms=10000), 'the typed card never left'

    for rid, what in ((untyped, 'an untyped suggestion'), (typed, 'No type')):
        row = db.fetchone("SELECT relation_type_id, confirmed_at FROM subject_relations"
                          " WHERE id = ?", (rid,))
        assert row is not None and row['confirmed_at'] is not None, (what, row)
        assert row['relation_type_id'] is None, (
            f'{what} was saved with type {row["relation_type_id"]}')
