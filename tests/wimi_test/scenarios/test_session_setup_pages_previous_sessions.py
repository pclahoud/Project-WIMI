"""Session setup: two columns, previous sessions paged ten at a time (#202).

The owner's decisions (2026-11-11, on #202): the setup form on the left and
previous sessions in a column on the right; the page scrolls at the window
edge and the column does NOT scroll on its own; ten sessions a page, dots to
pick a page and arrow keys to move between them; the column's header shows how
many sessions there are.

Everything here is driven by real input: hit-tested mouse events on the dots
and CDP key events on the focused dot, never ``el.click()`` (which passes
against an ``inert`` page, #114). The arrow keys are bound on the dots' group
only, and the last test proves it the way a student would notice: ArrowLeft
in a text field still moves the caret, and the page does not move.

Measured at 1130x689, the project's reference viewport (#313).
"""
from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from _helpers.w114_form_ready import centre_of, poll, real_click, real_type
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

VIEWPORT_W = 1130
VIEWPORT_H = 689
SESSIONS = 25

READY = ("(() => { try { return SessionState.isPageReady === true"
         " && document.querySelectorAll('#previous-sessions-container .prev-session-card').length > 0; }"
         " catch (e) { return false; } })()")

STATE = """
(() => {
  const cards = [...document.querySelectorAll('#previous-sessions-container .prev-session-card')];
  const all = SessionState.previousSessions.map(s => s.id);
  const page = SessionState.sessionsPage;
  const col = document.querySelector('.previous-sessions-section');
  const list = document.getElementById('previous-sessions-container');
  const form = document.querySelector('.new-session-section');
  const cs = (el) => getComputedStyle(el);
  const count = document.querySelector('[data-testid="previous-sessions-count"]');
  const label = document.querySelector('[data-testid="sessions-pager-label"]');
  const dots = [...document.querySelectorAll('[data-testid^="sessions-pager-dot-"]')];
  return JSON.stringify({
    ids: cards.map(c => Number(c.dataset.sessionId)),
    expected: all.slice(page * 10, page * 10 + 10),
    total: all.length,
    page,
    count: count && !count.hidden ? count.textContent.trim() : null,
    label: label ? label.textContent.trim() : null,
    dots: dots.length,
    current: dots.findIndex(d => d.getAttribute('aria-current') === 'page'),
    tabbable: dots.filter(d => d.tabIndex === 0).length,
    focusedDot: dots.indexOf(document.activeElement),
    colScroll: [col.scrollHeight, col.clientHeight, cs(col).overflowY],
    listScroll: [list.scrollHeight, list.clientHeight, cs(list).overflowY],
    pageScrolls: document.scrollingElement.scrollHeight > window.innerHeight,
    formLeft: form.getBoundingClientRect().left,
    colLeft: col.getBoundingClientRect().left,
    formTop: Math.round(form.getBoundingClientRect().top),
    colTop: Math.round(col.getBoundingClientRect().top),
  });
})()
"""


def _set_viewport(page: WimiPage, width: int, height: int) -> None:
    page.tab._tab.Emulation.setDeviceMetricsOverride(
        width=width, height=height, deviceScaleFactor=0, mobile=False)
    got = json.loads(page.eval_js(
        "JSON.stringify({w: window.innerWidth, h: window.innerHeight})"))
    assert (got['w'], got['h']) == (width, height), (
        f'the viewport override did not apply: {got!r}')


def _state(page: WimiPage) -> dict:
    return json.loads(page.eval_js(STATE))


def _key(page: WimiPage, key: str, code: int) -> None:
    for kind in ('keyDown', 'keyUp'):
        page.tab.Input.dispatchKeyEvent(type=kind, key=key, code=key,
                                        windowsVirtualKeyCode=code)
    page.wait_for_timeout(150)


def _open(wimi_session: WimiTestSession, page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name='Paging Exam', exam_description='#202')
    for i in range(SESSIONS):
        db.create_review_session(
            exam_context_id=exam.id, total_questions=20, total_incorrect=4,
            session_name=f'Block {i + 1:02d}',
            date_encountered=date.today() - timedelta(days=i))
    db.conn.commit()
    page.goto('session-setup', query={'exam_id': exam.id})
    _set_viewport(page, VIEWPORT_W, VIEWPORT_H)
    assert poll(page, READY, timeout_ms=30000), 'session setup never drew its cards'
    assert poll(page, "!document.querySelector('[data-page-gated][inert]')",
                timeout_ms=20000), 'the page gate never released'


@pytest.mark.slow
@pytest.mark.regression
def test_previous_sessions_are_a_paged_column_beside_the_form(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    _open(wimi_session, wimi_page)
    s = _state(wimi_page)

    assert s['total'] == SESSIONS, f'the full list is not in SessionState: {s!r}'
    assert s['count'] == str(SESSIONS), f"the header does not count the sessions: {s!r}"
    assert len(s['ids']) == 10 and s['ids'] == s['expected'], (
        f'page 1 should draw the first ten sessions and only those: {s!r}')
    assert s['dots'] == 3 and s['current'] == 0 and s['tabbable'] == 1, (
        f'three dots, the first current and the only one in the tab order: {s!r}')
    assert s['label'] == 'Page 1 of 3', s

    # Two columns at the reference viewport: the column is to the RIGHT of
    # the form, level with it, not underneath.
    assert s['colLeft'] > s['formLeft'] + 200, f'the sessions are not a right column: {s!r}'
    assert abs(s['colTop'] - s['formTop']) < 40, f'the column does not sit beside the form: {s!r}'

    # Decision 2: the column never scrolls on its own; the page does.
    for name in ('colScroll', 'listScroll'):
        scroll_h, client_h, overflow = s[name]
        assert overflow not in ('auto', 'scroll') and scroll_h <= client_h, (
            f'{name} is its own scroll area: {s!r}')
    assert s['pageScrolls'], f'ten cards should make the PAGE scroll at 1130x689: {s!r}'

    # #313: Start New Session first in source order, so first in tab order.
    order = wimi_page.eval_js(
        "(() => { const f = document.querySelector('.new-session-section');"
        " const c = document.querySelector('.previous-sessions-section');"
        " return !!(f.compareDocumentPosition(c) & Node.DOCUMENT_POSITION_FOLLOWING)"
        " && getComputedStyle(f).order === '0' && getComputedStyle(c).order === '0'; })()")
    assert order is True, 'Start New Session no longer precedes the sessions column in source order'

    # A hit-tested click on the third dot shows the last five.
    real_click(wimi_page, centre_of(wimi_page, '[data-testid="sessions-pager-dot-3"]'))
    s = _state(wimi_page)
    assert s['page'] == 2 and len(s['ids']) == 5 and s['ids'] == s['expected'], (
        f'page 3 should hold sessions 21-25: {s!r}')
    assert s['current'] == 2 and s['focusedDot'] == 2 and s['label'] == 'Page 3 of 3', s

    # Arrow keys on the focused dot: Left twice to page 1, and Left again
    # stays there; Right moves forward; End jumps to the last page.
    _key(wimi_page, 'ArrowLeft', 37)
    s = _state(wimi_page)
    assert s['page'] == 1 and len(s['ids']) == 10 and s['ids'] == s['expected'], s
    assert s['focusedDot'] == 1, f'focus did not follow the page: {s!r}'
    _key(wimi_page, 'ArrowLeft', 37)
    _key(wimi_page, 'ArrowLeft', 37)
    s = _state(wimi_page)
    assert s['page'] == 0 and s['focusedDot'] == 0, s
    _key(wimi_page, 'ArrowRight', 39)
    assert _state(wimi_page)['page'] == 1
    _key(wimi_page, 'End', 35)
    s = _state(wimi_page)
    assert s['page'] == 2 and len(s['ids']) == 5, s

    # The cards on a later page still act: Edit finds its session, which is
    # previousSessions.find working on the full list.
    first_on_page = s['ids'][0]
    wimi_page.eval_js(f"editSession({first_on_page})")
    assert poll(wimi_page, "document.getElementById('edit-session-id').value === '%d'"
                % first_on_page, timeout_ms=5000), 'editSession did not find a page-3 session'


@pytest.mark.slow
@pytest.mark.regression
def test_arrow_keys_in_a_text_field_still_move_the_caret(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    _open(wimi_session, wimi_page)
    real_click(wimi_page, centre_of(wimi_page, '#session-name'))
    assert wimi_page.eval_js("document.activeElement.id") == 'session-name'
    real_type(wimi_page, 'Block')
    assert wimi_page.eval_js("document.getElementById('session-name').selectionStart") == 5
    _key(wimi_page, 'ArrowLeft', 37)
    _key(wimi_page, 'ArrowLeft', 37)
    caret = wimi_page.eval_js("document.getElementById('session-name').selectionStart")
    assert caret == 3, f'ArrowLeft did not move the caret in the text field (at {caret})'
    s = _state(wimi_page)
    assert s['page'] == 0, f'an arrow key in a text field moved the sessions page: {s!r}'
    _key(wimi_page, 'ArrowRight', 39)
    assert wimi_page.eval_js("document.getElementById('session-name').selectionStart") == 4
    assert _state(wimi_page)['page'] == 0


@pytest.mark.slow
@pytest.mark.regression
def test_an_edited_session_is_still_on_screen_after_saving(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    """Saving an edit moves the session to the top of the list (#202 review).

    ``updateReviewSession`` stamps ``last_activity_at`` and the list is newest
    activity first, so a session edited from page 3 lands on page 1. Keeping
    page 3 would leave it off screen with no sign of where it went; the page
    follows the edited session instead.
    """
    _open(wimi_session, wimi_page)
    db = wimi_session.user.db
    # Every seeded session was stamped in the same second, so backdate them:
    # the edit must visibly move the session or this test proves nothing.
    # Changing updated_at as well keeps the stamping trigger from firing.
    db.conn.execute(
        "UPDATE review_sessions SET last_activity_at = datetime('now', '-1 day', '-' || id || ' minutes'),"
        " updated_at = datetime('now', '-1 day')")
    db.conn.commit()
    wimi_page.eval_js("loadPreviousSessions()")
    assert poll(wimi_page, "SessionState.previousSessions.length === %d" % SESSIONS,
                timeout_ms=10000)

    real_click(wimi_page, centre_of(wimi_page, '[data-testid="sessions-pager-dot-3"]'))
    s = _state(wimi_page)
    assert s['page'] == 2, s
    edited = s['ids'][-1]

    wimi_page.eval_js(f"editSession({edited})")
    assert poll(wimi_page, "document.getElementById('edit-session-id').value === '%d'"
                % edited, timeout_ms=5000), 'the edit dialog did not open'
    # The id is set before the dialog has faded in: the backdrop's visibility
    # transition leaves it `hidden`, so a click aimed at the name field lands
    # on whatever is underneath. At machine B's 1130x689 that was Import
    # Session, which opened the Import wizard over the dialog (#831). Wait
    # until the field is what a click at its centre would hit.
    assert poll(wimi_page,
                "(() => { const m = document.getElementById('edit-session-modal');"
                " const f = document.getElementById('edit-session-name');"
                " if (!m || !f || getComputedStyle(m).visibility !== 'visible') return false;"
                " f.scrollIntoView({block: 'center'});"
                " const r = f.getBoundingClientRect();"
                " return document.elementFromPoint(r.left + r.width / 2,"
                " r.top + Math.min(r.height / 2, 20)) === f; })()",
                timeout_ms=5000), 'the edit dialog never settled under the pointer'
    real_click(wimi_page, centre_of(wimi_page, '#edit-session-name'))
    wimi_page.tab.Input.dispatchKeyEvent(type='keyDown', key='End', code='End',
                                         windowsVirtualKeyCode=35)
    wimi_page.tab.Input.dispatchKeyEvent(type='keyUp', key='End', code='End',
                                         windowsVirtualKeyCode=35)
    real_type(wimi_page, ' renamed')
    real_click(wimi_page, centre_of(wimi_page, '#edit-session-save'))

    moved = poll(wimi_page, "SessionState.previousSessions[0] && SessionState.previousSessions[0].id === %d"
                 % edited, timeout_ms=10000)
    assert moved, 'the precondition failed: the edited session did not move to the top'
    s = _state(wimi_page)
    assert edited in s['ids'], (
        f'the session just edited is no longer on screen: page {s["page"] + 1}, ids {s["ids"]!r}')
    assert s['page'] == 0 and s['ids'] == s['expected'], s
