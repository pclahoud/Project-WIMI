"""Session setup: sort and filter the previous sessions (#978).

The owner (2026-11-11, on #978): *"is there no ability to change the
ordering? what about filters? if not, add those"*. So the column gains a
Sort select, Status and Source filters and a name search, all working in the
page over the full list; paging applies after them, any change goes back to
page 1, the header count reads "N of M" while a filter narrows the list, and a
filter matching nothing says so with a Clear filters button.

Real input throughout. Clicks are hit-tested mouse events. Text goes in with
``Input.insertText`` into a field focused by a hit-tested click. A select is
chosen BY KEYBOARD: it is focused with ``el.focus()`` (a mouse press on a
native select opens its popup) and the option reached by TYPING ITS LABEL as
real key events, type-ahead, which changes a closed select on every platform
without opening it and fires its ``change`` event. ``el.value = x`` would fire
no event at all.

Type-ahead, not ``Home`` / ``ArrowDown`` (#995): on macOS an arrow key on a
closed select OPENS its popup and leaves the value alone (Chromium's
``PopsMenuByArrowKeys``; measured in WIMI on Qt 6.9 and 6.11, native and
offscreen), so stepping by arrows only worked on Linux and Windows. A typed
label behaves the same on all three, so the test asks the same thing of each.

The expected orders are computed here, in Python, from what was seeded; the
page is never asked for its own oracle.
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

# Varied names: case differences (sorting ignores case, ties go by id), a
# shared word for the search to find, and nothing whose order depends on how
# a collation treats punctuation.
WORDS = ['cardio', 'Renal', 'Neuro', 'Cardio', 'gi']

READY = ("(() => { try { return SessionState.isPageReady === true"
         " && document.querySelectorAll('#previous-sessions-container .prev-session-card').length > 0"
         " && document.getElementById('sessions-source-filter').options.length > 1; }"
         " catch (e) { return false; } })()")

STATE = """
(() => {
  const cards = [...document.querySelectorAll('#previous-sessions-container .prev-session-card')];
  const count = document.querySelector('[data-testid="previous-sessions-count"]');
  const label = document.querySelector('[data-testid="sessions-pager-label"]');
  const pager = document.querySelector('[data-testid="sessions-pager"]');
  const noMatch = document.querySelector('[data-testid="sessions-no-match"]');
  const empty = document.getElementById('sessions-empty');
  const shown = (el) => !!el && !el.hidden && getComputedStyle(el).display !== 'none';
  const col = document.querySelector('.previous-sessions-section');
  const list = document.getElementById('previous-sessions-container');
  return JSON.stringify({
    ids: cards.map(c => Number(c.dataset.sessionId)),
    full: SessionState.previousSessions.length,
    page: SessionState.sessionsPage,
    count: count && !count.hidden ? count.textContent.trim() : null,
    label: shown(pager) && label ? label.textContent.trim() : null,
    noMatch: shown(noMatch),
    emptyShown: shown(empty),
    status: document.querySelector('[data-testid="sessions-filter-status"]').textContent.trim(),
    sources: [...document.getElementById('sessions-source-filter').options].map(o => o.textContent),
    colScroll: [col.scrollHeight, col.clientHeight, getComputedStyle(col).overflowY],
    listOverflow: getComputedStyle(list).overflowY,
    filtersTop: Math.round(document.querySelector('[data-testid="sessions-filters"]').getBoundingClientRect().top),
    headingBottom: Math.round(document.getElementById('previous-sessions-title').getBoundingClientRect().bottom),
    firstCardTop: cards.length ? Math.round(cards[0].getBoundingClientRect().top) : null,
  });
})()
"""


def _state(page: WimiPage) -> dict:
    return json.loads(page.eval_js(STATE))


def _key(page: WimiPage, key: str, code: int) -> None:
    for kind in ('keyDown', 'keyUp'):
        page.tab.Input.dispatchKeyEvent(type=kind, key=key, code=key,
                                        windowsVirtualKeyCode=code)
    page.wait_for_timeout(60)


def _choose(page: WimiPage, testid: str, text: str) -> None:
    """Pick the option labelled ``text`` by typing it on the focused select.

    Type-ahead matches the typed prefix only while the keys come less than a
    second apart, so the label goes in quickly, and the wait first lets any
    earlier search on the same select lapse instead of being extended.
    """
    options = json.loads(page.eval_js(
        "JSON.stringify([...document.querySelector('[data-testid=\"%s\"]').options]"
        ".map(o => o.textContent))" % testid))
    assert text in options, f'{testid} offers no {text!r}: {options!r}'
    page.wait_for_timeout(1100)
    page.eval_js("document.querySelector('[data-testid=\"%s\"]').focus()" % testid)
    assert page.eval_js("document.activeElement.dataset.testid") == testid
    for ch in text:
        key = dict(key=ch, code='Space' if ch == ' ' else '',
                   windowsVirtualKeyCode=ord(ch.upper()) if ch.isalnum() else (32 if ch == ' ' else 0))
        page.tab.Input.dispatchKeyEvent(type='keyDown', text=ch, **key)
        page.tab.Input.dispatchKeyEvent(type='keyUp', **key)
    page.wait_for_timeout(150)
    got = page.eval_js("(() => { const s = document.querySelector('[data-testid=\"%s\"]');"
                       " return s.options[s.selectedIndex].textContent; })()" % testid)
    assert got == text, f'typing {text!r} left {testid} on {got!r}'
    assert not page.eval_js("document.querySelector('[data-testid=\"%s\"]').matches(':open')"
                            % testid), f'typing {text!r} opened {testid}\'s popup'


def _search(page: WimiPage, text: str) -> None:
    """Replace the search field's text by real keys: End, Backspace, insertText."""
    real_click(page, centre_of(page, '[data-testid="sessions-search"]'))
    assert page.eval_js("document.activeElement.dataset.testid") == 'sessions-search'
    _key(page, 'End', 35)
    for _ in range(len(page.eval_js("document.activeElement.value"))):
        _key(page, 'Backspace', 8)
    assert page.eval_js("document.activeElement.value") == ''
    if text:
        real_type(page, text)
    page.wait_for_timeout(400)  # the search is debounced (150 ms)


def _seed(wimi_session: WimiTestSession) -> tuple[int, list[dict]]:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name='Sorting Exam', exam_description='#978')
    alpha = db.create_question_source(source_name='Alpha Bank', exam_context='Sorting Exam')
    beta = db.create_question_source(source_name='Beta Bank', exam_context='Sorting Exam')
    rows = []
    today = date.today()
    for i in range(SESSIONS):
        source = [alpha.id, alpha.id, beta.id, beta.id, None][i % 5]
        s = db.create_review_session(
            exam_context_id=exam.id, total_questions=40,
            # 7 is coprime with 25, so every session has a different count.
            total_incorrect=(i * 7) % SESSIONS + 1,
            question_source_id=source,
            session_name=f'{WORDS[i % len(WORDS)]} {i:02d}',
            # Pairs share a date, so the id tie-break is exercised.
            date_encountered=today - timedelta(days=(i * 3) % 13))
        if i % 3 == 0:
            db.update_review_session(s.id, session_status='completed')
        rows.append({'id': s.id, 'name': f'{WORDS[i % len(WORDS)]} {i:02d}',
                     'date': (today - timedelta(days=(i * 3) % 13)).isoformat(),
                     'incorrect': (i * 7) % SESSIONS + 1, 'source': source,
                     'completed': i % 3 == 0,
                     # Recent activity: a permutation of the seeding order, so
                     # it agrees with neither the ids nor the dates.
                     'minutes_ago': (i * 11) % SESSIONS})
    # Every session was stamped in the same second; spread them out so Recent
    # activity has one answer. Moving updated_at too keeps the stamping
    # trigger from overwriting last_activity_at.
    for r in rows:
        db.conn.execute(
            "UPDATE review_sessions SET last_activity_at = datetime('now', '-1 day', ? ),"
            " updated_at = datetime('now', '-1 day') WHERE id = ?",
            (f"-{r['minutes_ago']} minutes", r['id']))
    db.conn.commit()
    return exam.id, rows


def _open(wimi_session: WimiTestSession, page: WimiPage) -> list[dict]:
    exam_id, rows = _seed(wimi_session)
    page.goto('session-setup', query={'exam_id': exam_id})
    page.tab._tab.Emulation.setDeviceMetricsOverride(
        width=VIEWPORT_W, height=VIEWPORT_H, deviceScaleFactor=0, mobile=False)
    assert poll(page, READY, timeout_ms=30000), 'session setup never drew its cards and filters'
    assert poll(page, "!document.querySelector('[data-page-gated][inert]')",
                timeout_ms=20000), 'the page gate never released'
    return rows


def _ids(rows: list[dict]) -> list[int]:
    return [r['id'] for r in rows]


@pytest.mark.slow
@pytest.mark.regression
def test_each_sort_order_and_each_filter(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    rows = _open(wimi_session, wimi_page)
    recent = sorted(rows, key=lambda r: r['minutes_ago'])
    s = _state(wimi_page)
    assert s['full'] == SESSIONS and s['count'] == str(SESSIONS), s
    assert s['ids'] == _ids(recent)[:10], f'the default is not Recent activity: {s!r}'
    # The controls sit under the heading and above the cards.
    assert s['headingBottom'] <= s['filtersTop'] < s['firstCardTop'], s
    assert s['sources'] == ['All', 'Alpha Bank', 'Beta Bank', 'No source'], s

    orders = {
        'Date, newest first': sorted(rows, key=lambda r: (r['date'], r['id']), reverse=True),
        'Date, oldest first': sorted(rows, key=lambda r: (r['date'], r['id'])),
        'Name, A to Z': sorted(rows, key=lambda r: (r['name'].casefold(), r['id'])),
        'Most mistakes': sorted(rows, key=lambda r: -r['incorrect']),
        'Recent activity': recent,
    }
    for label, expected in orders.items():
        # Start each order from page 3, so the reset to page 1 is proven.
        real_click(wimi_page, centre_of(wimi_page, '[data-testid="sessions-pager-dot-3"]'))
        assert _state(wimi_page)['page'] == 2
        _choose(wimi_page, 'sessions-sort', label)
        s = _state(wimi_page)
        assert s['page'] == 0 and s['label'] == 'Page 1 of 3', f'{label}: not back on page 1: {s!r}'
        assert s['ids'] == _ids(expected)[:10], f'{label}: page 1 is {s["ids"]!r}'
        assert s['count'] == str(SESSIONS), f'a sort is not a filter: {s!r}'
        real_click(wimi_page, centre_of(wimi_page, '[data-testid="sessions-pager-dot-3"]'))
        assert _state(wimi_page)['ids'] == _ids(expected)[20:], f'{label}: page 3 is wrong'

    # Status, under Recent activity.
    _choose(wimi_page, 'sessions-status-filter', 'Complete')
    done = [r for r in recent if r['completed']]
    s = _state(wimi_page)
    assert s['ids'] == _ids(done)[:10] and s['count'] == f'{len(done)} of {SESSIONS}', s
    assert s['status'] == f'{len(done)} of {SESSIONS} sessions match', s
    _choose(wimi_page, 'sessions-status-filter', 'In progress')
    going = [r for r in recent if not r['completed']]
    s = _state(wimi_page)
    assert s['ids'] == _ids(going)[:10] and s['count'] == f'{len(going)} of {SESSIONS}', s
    _choose(wimi_page, 'sessions-status-filter', 'All')
    assert _state(wimi_page)['count'] == str(SESSIONS)

    # Source, including the sessions with none.
    for label, source in (('Beta Bank', 'beta'), ('No source', None)):
        _choose(wimi_page, 'sessions-source-filter', label)
        want = [r for r in recent if (r['source'] is None) == (source is None)
                and (source is None or r['source'] == rows[2]['source'])]
        s = _state(wimi_page)
        assert s['ids'] == _ids(want)[:10], f'{label}: {s!r}'
        assert s['count'] == f'{len(want)} of {SESSIONS}', s
    _choose(wimi_page, 'sessions-source-filter', 'All')

    # The search: case-insensitive, trimmed.
    _search(wimi_page, '  CARDIO ')
    want = [r for r in recent if 'cardio' in r['name'].casefold()]
    s = _state(wimi_page)
    assert s['ids'] == _ids(want)[:10] and s['count'] == f'{len(want)} of {SESSIONS}', s
    _search(wimi_page, '')
    assert _state(wimi_page)['count'] == str(SESSIONS)


@pytest.mark.slow
@pytest.mark.regression
def test_filters_combine_page_and_clear(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    rows = _open(wimi_session, wimi_page)
    recent = sorted(rows, key=lambda r: r['minutes_ago'])

    # Combined: In progress AND a search, sorted by name, paged after both.
    _choose(wimi_page, 'sessions-sort', 'Name, A to Z')
    _choose(wimi_page, 'sessions-status-filter', 'In progress')
    _search(wimi_page, 'R')  # every word but gi: 20 names, 13 of them in progress
    want = sorted([r for r in rows if not r['completed'] and 'r' in r['name'].casefold()],
                  key=lambda r: (r['name'].casefold(), r['id']))
    assert 10 < len(want) <= 20, f'the fixture no longer pages this filter: {len(want)}'
    s = _state(wimi_page)
    assert s['ids'] == _ids(want)[:10] and s['label'] == 'Page 1 of 2', s
    assert s['count'] == f'{len(want)} of {SESSIONS}', s
    real_click(wimi_page, centre_of(wimi_page, '[data-testid="sessions-pager-dot-2"]'))
    s = _state(wimi_page)
    assert s['page'] == 1 and s['ids'] == _ids(want)[10:], s
    # A further change, from page 2, returns to page 1.
    _choose(wimi_page, 'sessions-source-filter', 'Alpha Bank')
    want = [r for r in want if r['source'] == rows[0]['source']]
    s = _state(wimi_page)
    assert s['page'] == 0 and s['ids'] == _ids(want)[:10], s

    # Nothing matches: say so, never the "no sessions yet" message.
    _search(wimi_page, 'no session is called this')
    s = _state(wimi_page)
    assert s['ids'] == [] and s['noMatch'] and not s['emptyShown'], s
    assert s['count'] == f'0 of {SESSIONS}' and s['label'] is None, s
    assert s['status'] == f'0 of {SESSIONS} sessions match', s

    real_click(wimi_page, centre_of(wimi_page, '[data-testid="sessions-clear-filters"]'))
    wimi_page.wait_for_timeout(200)
    s = _state(wimi_page)
    assert not s['noMatch'] and s['count'] == str(SESSIONS), s
    by_name = sorted(rows, key=lambda r: (r['name'].casefold(), r['id']))
    assert s['ids'] == _ids(by_name)[:10], f'Clear filters should keep the sort: {s!r}'
    assert wimi_page.eval_js("document.activeElement.dataset.testid") == 'sessions-search'
    assert wimi_page.eval_js(
        "[document.getElementById('sessions-search').value,"
        " document.getElementById('sessions-status-filter').value,"
        " document.getElementById('sessions-source-filter').value].join('|')") == '|all|all'
    assert s['full'] == SESSIONS, 'SessionState.previousSessions must stay the whole list'
    assert len(recent) == SESSIONS

    # #202's rule survives the extra controls: the column never scrolls.
    scroll_h, client_h, overflow = s['colScroll']
    assert overflow not in ('auto', 'scroll') and scroll_h <= client_h, s
    assert s['listOverflow'] not in ('auto', 'scroll'), s


@pytest.mark.slow
@pytest.mark.regression
def test_an_edited_session_keeps_its_place_under_name_order(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    rows = _open(wimi_session, wimi_page)
    _choose(wimi_page, 'sessions-sort', 'Name, A to Z')
    by_name = sorted(rows, key=lambda r: (r['name'].casefold(), r['id']))
    real_click(wimi_page, centre_of(wimi_page, '[data-testid="sessions-pager-dot-2"]'))
    s = _state(wimi_page)
    assert s['page'] == 1 and s['ids'] == _ids(by_name)[10:20], s
    edited = s['ids'][4]
    assert edited != wimi_page.eval_js("SessionState.previousSessions[0].id"), (
        'the precondition failed: the session chosen is already first by activity')

    real_click(wimi_page, centre_of(
        wimi_page, f'[data-testid="session-card-{edited}"] button[onclick^="editSession"]'))
    assert poll(wimi_page, "document.getElementById('edit-session-id').value === '%d'"
                % edited, timeout_ms=5000), 'the edit dialog did not open'
    real_click(wimi_page, centre_of(wimi_page, '#edit-session-save'))

    # The save stamped last_activity_at, so by Recent activity it is now first:
    # that is what would have sent it to page 1.
    assert poll(wimi_page, "SessionState.previousSessions[0] && SessionState.previousSessions[0].id === %d"
                % edited, timeout_ms=10000), 'the precondition failed: the save did not move its activity'
    s = _state(wimi_page)
    assert s['page'] == 1 and edited in s['ids'], (
        f'the edited session left its page under Name, A to Z: page {s["page"] + 1}, ids {s["ids"]!r}')
    assert s['ids'] == _ids(by_name)[10:20], s


@pytest.mark.slow
@pytest.mark.regression
def test_numbers_sort_as_numbers_and_a_removed_source_keeps_its_name(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    """#979 review: "Block 2" before "Block 10"; a source deactivated since
    is still offered under its own name; the Source filter does not depend
    on the sources list, which loads in parallel and can fail."""
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name='Numbered Exam', exam_description='#979')
    kept = db.create_question_source(source_name='Kept Bank', exam_context='Numbered Exam')
    gone = db.create_question_source(source_name='Gone Bank', exam_context='Numbered Exam')
    names = ['Block 10', 'Block 2', 'Block 1', 'Block 11']
    made = {}
    for i, name in enumerate(names):
        s = db.create_review_session(
            exam_context_id=exam.id, total_questions=10, total_incorrect=2,
            question_source_id=gone.id if name == 'Block 11' else kept.id,
            session_name=name, date_encountered=date.today())
        made[name] = s.id
    db.delete_question_source(gone.id)
    db.conn.commit()
    assert db.fetchone('SELECT is_active FROM question_sources WHERE id = ?',
                       (gone.id,))['is_active'] in (0, False)

    wimi_page.goto('session-setup', query={'exam_id': exam.id})
    wimi_page.tab._tab.Emulation.setDeviceMetricsOverride(
        width=VIEWPORT_W, height=VIEWPORT_H, deviceScaleFactor=0, mobile=False)
    assert poll(wimi_page, READY, timeout_ms=30000), 'session setup never drew its cards and filters'
    assert poll(wimi_page, "!document.querySelector('[data-page-gated][inert]')",
                timeout_ms=20000), 'the page gate never released'

    s = _state(wimi_page)
    assert s['sources'] == ['All', 'Gone Bank', 'Kept Bank'], (
        f'a deactivated source should be offered under its own name: {s!r}')

    _choose(wimi_page, 'sessions-sort', 'Name, A to Z')
    want = [made[n] for n in ('Block 1', 'Block 2', 'Block 10', 'Block 11')]
    assert _state(wimi_page)['ids'] == want, 'names with numbers did not sort as numbers'

    # The sources list failing (or not yet loaded) must not empty the filter.
    wimi_page.eval_js("SessionState.sources = []; renderSessionsFilterOptions()")
    assert _state(wimi_page)['sources'] == ['All', 'Gone Bank', 'Kept Bank']
    _choose(wimi_page, 'sessions-source-filter', 'Gone Bank')
    s = _state(wimi_page)
    assert s['ids'] == [made['Block 11']] and s['count'] == '1 of 4', s
