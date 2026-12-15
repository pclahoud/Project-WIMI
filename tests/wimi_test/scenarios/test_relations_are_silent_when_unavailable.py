"""Regression: the entry form says NOTHING about relation suggestions it cannot
make (#60, owner's decision #5179/#5183; #1007 decision 1).

    **The entry form shows nothing.** No disabled button, no "unavailable"
    notice, no tooltip, no placeholder where the proposals would have been.
    Manual creation (#14) is how relations are made otherwise.

Since #1007 Wave 2 "cannot make" means one thing: **no assistant is set up**
(Settings -> Assistant has no provider, no model, or a hosted provider with no
key for this profile). There is no local-model fallback, so there are two
states, and this is the second. A fresh test profile has no assistant, which
is the fixture.

The trap this is written around
-------------------------------
Asserting an absence is easy to do vacuously. So this asserts the **positive
controls first**: the module is loaded and attached, the entry is saved and
HAS an explanation (so nothing but the assistant is missing), and the bridge
says the assistant is not set up. And after the silence is asserted, the
assistant is set up and the same page draws the button, so the silence was
the decision rather than a page that could never have drawn anything.

That is #121's lesson applied to a feature rather than to a gate.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from _helpers.page_gate import wait_for_release
from _helpers.w114_form_ready import poll
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

STATE = """
(() => {
  const mount = document.querySelector('[data-testid="entry-form-relations-mount"]');
  return JSON.stringify({
    mount_present: !!mount,
    mount_text: mount ? mount.textContent.trim() : null,
    buttons: mount ? mount.querySelectorAll('button').length : -1,
    controls: mount ? mount.querySelectorAll('button, select, textarea, input').length : -1,
    module_loaded: typeof window.attachRelationProposals === 'function',
    // `const EntryState` is a SCRIPT-SCOPE binding, so `window.EntryState`
    // is undefined and the bare name is what resolves -- already written
    // down in test_entry_form_flat_layout.py. Reading it the other way
    // made this control report a false negative about a feature that was
    // working, which is the right direction for a control to fail in.
    controller_attached: typeof EntryState !== 'undefined'
      && !!EntryState.relationProposals,
  });
})()
"""


def _seed(db):
    """A saved entry WITH an explanation, in an exam with two subjects, so
    everything a press needs is present except the assistant.

    Through ``create_review_session`` and keyed as ``session_id``, which is
    what every other entry-form scenario does.
    """
    exam = db.create_exam_context(
        exam_name='Silence Exam',
        exam_description='#60 — the entry form says nothing it cannot deliver',
    )
    for name in ('SI Hypertension', 'SI Stroke'):
        db.create_subject_node(
            exam_context=exam.exam_name, name=name, level_type='Topic')
    session = db.create_review_session(
        exam_context_id=exam.id,
        total_questions=3,
        total_incorrect=1,
        session_name='Silence session',
        date_encountered=date.today(),
    )
    entry = db.create_question_entry(
        session.id, 'A', 'B',
        explanation='<p>SI Hypertension is a risk factor for SI Stroke.</p>')
    db.conn.commit()
    return session.id, entry.id


@pytest.mark.slow
@pytest.mark.regression
def test_the_entry_form_shows_nothing_when_no_assistant_is_set_up(
    wimi_session: WimiTestSession, wimi_page: WimiPage
) -> None:
    session_id, entry_id = _seed(wimi_session.user.db)

    wimi_page.goto('entry-form', query={'session_id': session_id,
                                        'entry': entry_id})
    wait_for_release(wimi_page)

    status = wimi_page.eval_js(
        "(async () => await api.getRelationExtractionStatus())()",
        await_promise=True)
    assert status['ready'] is False and status['assistant']['ready'] is False, (
        f'this profile was meant to have no assistant set up: {status}')

    state = json.loads(wimi_page.eval_js(STATE))

    # --- the positive control, first. Without it the assertions below pass
    # --- against a page that never loaded the module at all.
    assert state['module_loaded'], (
        'relation_proposals.js did not load, so the silence below would be '
        'the absence of the feature rather than the decision being kept')
    assert state['mount_present'], (
        'the mount is missing, so nothing could have rendered there whatever '
        'the availability was')
    assert state['controller_attached'], (
        'attachRelationProposals never ran, so this asserts nothing about '
        'what it decides to draw')

    # --- and now the decision itself.
    assert state['controls'] == 0, (
        f"the entry form offers {state['controls']} relation control(s) on a "
        f"machine that cannot extract. The owner's decision is silence here: "
        f"no disabled button, no notice, no placeholder. Settings carries the "
        f"one line that says why (#5179)")
    assert not state['mount_text'], (
        f'the entry form says {state["mount_text"]!r} about a feature it '
        f'cannot offer. Degrade to absent, not to an empty card (#14 '
        f'decision 11)')

    # --- the control the other way: set an assistant up and the SAME page
    # --- draws the button, so the silence above was the decision. The
    # --- endpoint is never contacted; nothing is pressed.
    wimi_page.eval_js(
        "(async () => { await api.saveAssistantSettings(" + json.dumps(
            {'provider': 'local', 'model': 'fake-model',
             'endpoint': 'http://127.0.0.1:9/v1'})
        + "); await EntryState.relationProposals.refresh(); return true; })()",
        await_promise=True)
    assert poll(wimi_page, "!!document.querySelector("
                           "'[data-testid=\"entry-form-relations-find\"]')"), (
        'with an assistant set up the Find button never appeared, so the '
        'silence above may not have been the decision being tested')


@pytest.mark.slow
@pytest.mark.regression
def test_the_rest_of_the_form_is_unaffected(
    wimi_session: WimiTestSession, wimi_page: WimiPage
) -> None:
    """The other half of "degrade to absent": nothing else may degrade with it.

    A module that threw during attach could leave the page silent about
    relations *and* half-initialised — and the first test would still pass.
    So this checks the things that come after `initRelationProposals()` in the
    init chain are there: the editors mounted, and the footer buttons bound.
    """
    session_id, _entry_id = _seed(wimi_session.user.db)

    wimi_page.goto('entry-form', query={'session_id': session_id})
    wait_for_release(wimi_page)

    state = json.loads(wimi_page.eval_js("""
    (() => JSON.stringify({
      explanation_editor: !!EntryState.explanationEditor,
      reflection_editor: !!EntryState.reflectionEditor,
      dictation: (EntryState.dictation || []).length,
      save_next: !!document.querySelector('#btn-save-next'),
      loading: !!EntryState.isLoading,
    }))()
    """))

    assert state['explanation_editor'] and state['reflection_editor'], (
        'an editor is missing, so initRichTextEditors did not finish -- '
        'which is where attachRelationProposals is called from')
    assert state['save_next'], 'the footer never bound'
    assert state['loading'] is False, (
        'the form is still loading, so the init chain did not complete')
