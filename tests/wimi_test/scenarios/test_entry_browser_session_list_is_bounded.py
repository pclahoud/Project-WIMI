"""Regression: the entry browser's session filter draws a bounded list (#980).

Forgejo issue #980, item 3:

    The entry browser's session dropdown is unbounded. ``renderSessionList``
    in ``src/web/js/entry_browser.js`` builds an option for every session
    into a dropdown that is ``display: none`` until opened.

What it actually did was worse in one direction and better in another: the
``getSessionsForFilter`` slot capped the list at the 50 most recent sessions
with nothing saying so, so a student's oldest sessions could not be chosen
at all, and every one of those 50 was drawn.

What the fix changes: the slot returns every session; ``renderSessionList``
draws at most ``EntryBrowser.SESSION_LIST_RENDER_LIMIT`` (20) rows, most
recently active first, says under the list how many it did not draw, and
the search field re-renders over EVERY session, so the oldest one is
reachable by name. The checked session is always drawn, so typing into the
search never discards a choice the student has made but not applied.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

SESSION_COUNT = 25
RENDER_LIMIT = 20

ROWS = (
    "JSON.stringify([...document.querySelectorAll('#sessionList .session-item')]"
    ".map(i => ({name: i.querySelector('.session-name').textContent,"
    " checked: i.querySelector('input').checked})))"
)
MORE = (
    "(() => { const m = document.querySelector('[data-testid=\"browser-session-more\"]');"
    " return m ? m.textContent : null; })()"
)


def _name(i: int) -> str:
    return f'Session block {i:02d}'


def _seed(db) -> int:
    """SESSION_COUNT sessions; block 00 is the least recently active."""
    exam = db.create_exam_context(exam_name='Bounded Sessions Exam', exam_description='')
    base = datetime(2026, 1, 1, 9, 0, 0)
    for i in range(SESSION_COUNT):
        sid = db.create_review_session(
            exam_context_id=exam.id, session_name=_name(i),
            date_encountered=date(2026, 1, 1), total_questions=10, total_incorrect=1,
        ).id
        stamp = (base + timedelta(hours=i)).isoformat(sep=' ')
        # updated_at moves too, or the updated_at trigger rewrites
        # last_activity_at to CURRENT_TIMESTAMP and the order is a tie.
        db.execute(
            "UPDATE review_sessions SET last_activity_at = ?, updated_at = ? WHERE id = ?",
            (stamp, stamp, sid),
        )
    db.conn.commit()
    return exam.id


def _poll(wimi_page: WimiPage, js: str, ok, *, timeout_ms: int = 10000):
    elapsed, last = 0, None
    while elapsed < timeout_ms:
        try:
            last = wimi_page.eval_js(js)
        except Exception:  # context torn down mid-navigation
            last = None
        if ok(last):
            return last
        wimi_page.wait_for_timeout(100)
        elapsed += 100
    return last


def _rows(wimi_page: WimiPage) -> list[dict]:
    return json.loads(wimi_page.eval_js(ROWS))


def _open(wimi_page: WimiPage, exam_id: int) -> None:
    wimi_page.goto('entry-browser', query={'exam': exam_id})
    count = _poll(
        wimi_page,
        "document.querySelectorAll('#sessionList .session-item').length",
        lambda n: n == RENDER_LIMIT,
    )
    assert count == RENDER_LIMIT, (
        f'Expected the session list to draw {RENDER_LIMIT} of {SESSION_COUNT} '
        f'sessions, got {count!r}.'
    )
    wimi_page.locator(testid='browser-filter-session').click()


@pytest.mark.slow
@pytest.mark.regression
def test_the_list_is_bounded_and_search_reaches_the_rest(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    # ---- Arrange -----------------------------------------------------
    exam_id = _seed(wimi_session.user.db)

    # ---- Act ---------------------------------------------------------
    _open(wimi_page, exam_id)
    rows = _rows(wimi_page)
    more = wimi_page.eval_js(MORE)

    # ---- Assert: the most recent 20, and the rest are announced -------
    assert [r['name'] for r in rows] == [
        _name(i) for i in range(SESSION_COUNT - 1, SESSION_COUNT - 1 - RENDER_LIMIT, -1)
    ]
    hidden = SESSION_COUNT - RENDER_LIMIT
    assert more is not None and more.startswith(f'{hidden} older sessions'), more

    # ---- Act: search for the oldest, which is not drawn ---------------
    wimi_page.locator(testid='browser-session-search').fill('block 00')
    rows = _poll(wimi_page, ROWS, lambda v: v is not None and len(json.loads(v)) == 1)

    # ---- Assert: the search reached a session outside the window ------
    # Before #980 the slot never sent sessions past the 50 most recent, and
    # the search only hid rows already drawn, so a session outside the drawn
    # set could not be found by name.
    assert [r['name'] for r in json.loads(rows)] == [_name(0)], rows
    assert wimi_page.eval_js(MORE) is None


@pytest.mark.slow
@pytest.mark.regression
def test_a_checked_session_survives_a_search_that_does_not_match_it(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    # ---- Arrange -----------------------------------------------------
    exam_id = _seed(wimi_session.user.db)
    _open(wimi_page, exam_id)
    newest = _name(SESSION_COUNT - 1)

    # ---- Act: check the newest, then search for the oldest ------------
    radio_id = wimi_page.eval_js(
        "[...document.querySelectorAll('#sessionList .session-item')]"
        f".find(i => i.querySelector('.session-name').textContent === {json.dumps(newest)})"
        ".querySelector('input').value"
    )
    wimi_page.locator(testid=f'browser-session-radio-{radio_id}').click()
    wimi_page.locator(testid='browser-session-search').fill('block 00')
    rows = _poll(wimi_page, ROWS, lambda v: v is not None and len(json.loads(v)) == 2)

    # ---- Assert -------------------------------------------------------
    # The list re-renders on every keystroke now; the checked-but-unapplied
    # radio must be carried across, or Apply would apply nothing.
    rows = json.loads(rows)
    assert {r['name']: r['checked'] for r in rows} == {newest: True, _name(0): False}, rows
