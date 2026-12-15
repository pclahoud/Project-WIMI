"""Shared helpers for the scenarios of an assistant's changes in Anki
(#1203 Wave 6).

A change is filed the way a stdio MCP server files it (owner's Q9): from
THIS process, through ``mcp_tools.anki_access.propose_remote`` on a stdio
``ServerContext``, which reads Anki (the fake) and writes one pending
``assistant_proposals`` row through the proposal writer. So it waits in
WIMI, as every stdio change does, and WIMI's own Anki worker makes it when
the student presses Accept. Never a real Anki: ``tests/_fake_ankiconnect.py``
only.

The assistant's two Anki switches (m062) are device-local and written
through the scenario's own connection, which carries the app's device id
(``wimi_test.db.test_user``), so the app and the filing read the same row.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from wimi_test.page import WimiPage

from _helpers.anki_entry import enable_anki
from _helpers.anki_settings import poll, poll_true

GATE = ("!document.querySelector('[data-page-gated]').hasAttribute('inert')"
        " && !!document.querySelector('.proposal-card')")


def card_css(pid: int) -> str:
    return f'#proposals-list [data-proposal-id="{pid}"]'


def switch_on(wimi_session, wimi_page: WimiPage, port: int) -> None:
    """Anki on this computer at the fake's port, and both assistant switches on."""
    enable_anki(wimi_page, port)
    wimi_session.user.db.update_device_settings(
        ankiconnect_port=port, assistant_anki_read_enabled=1,
        assistant_anki_change_enabled=1)


def file_stdio(wimi_session, op: str, payload: dict) -> int:
    """File one Anki change as a stdio server does; returns its id."""
    from database import proposal_ops
    from mcp_tools.anki_access import propose_remote
    from mcp_tools.context import ServedProfile, ServerContext

    proposal_ops.register_builtin_ops()
    user = wimi_session.user
    db = user.db
    served = ServedProfile(db.user_id, db.username, Path(db.db_path),
                           user.master.get_device_id(), 'test')
    ctx = ServerContext(app_data_dir=Path(tempfile.mkdtemp(prefix='w1203-stdio-')),
                        profile_resolver=lambda: served, transport='stdio')
    reply = json.loads(propose_remote(ctx, op, payload))
    assert reply.get('status') == 'pending', reply
    return int(reply['proposal_id'])


def status_of(db, pid: int) -> str:
    row = db.fetchone('SELECT status FROM assistant_proposals WHERE id = ?', (pid,))
    return row['status']


def accept_through_the_app(wimi_page: WimiPage, wimi_session, pid: int) -> None:
    """Accept from whatever page is open, as the page's Accept does, and wait
    until WIMI's Anki worker has made it."""
    out = wimi_page.eval_js(
        f"(async () => {{ const r = await api.acceptProposals([{pid}]);"
        " return JSON.stringify(r); })()", await_promise=True)
    assert pid in json.loads(out)['anki']['started'], out
    db = wimi_session.user.db
    for _ in range(200):
        if status_of(db, pid) == 'applied':
            return
        wimi_page.wait_for_timeout(100)
    raise AssertionError(f'proposal {pid} was never made: {status_of(db, pid)}')


def open_changes(wimi_page: WimiPage) -> None:
    wimi_page.eval_js("window.__wimiPrevDoc = true")
    wimi_page.goto('assistant-proposals')
    assert poll(wimi_page, "typeof window.__wimiPrevDoc === 'undefined'", True) is True
    assert poll_true(wimi_page, GATE, timeout_ms=60000), 'the Assistant changes page did not open'


def actions_of(wimi_page: WimiPage, pid: int) -> list:
    return wimi_page.eval_js(
        f"[...document.querySelectorAll('{card_css(pid)} [data-action]')]"
        ".map(b => b.dataset.action).filter(a => !a.endsWith('-reject'))")
