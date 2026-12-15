"""#1117 Wave 0, owner decision 7: a memory prompt left unanswered comes back.

Owner, 2026-11-24: *"A memory prompt waits until answered (no one-minute
timeout). If the student switches profiles or closes WIMI while it waits, it
comes back the next time that profile opens."*

The profile is seeded with what an earlier run left behind when WIMI closed
mid-prompt: one new memory still waiting (``status = 'pending'``, m056) and
one edit still waiting beside the text in use (``pending_text``). WIMI then
opens the profile, which is the "next time":

* the assistant panel lists both with Allow and Don't, and a real,
  hit-tested press on Allow puts the new memory in use;
* Settings, Assistant shows the edit as *Waiting for your answer*, and a
  real press on Don't drops the edit and keeps the memory's old text;
* a press that is not the student's (a script's ``click()``) answers
  nothing, in either place.

Every result is read from the database.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call, panel_tab, tab_click, tab_eval, tab_poll
from _helpers.w114_form_ready import poll

GATE_OPEN = "!document.querySelector('.assistant-page').hasAttribute('inert')"
ROWS = ("[...document.querySelectorAll('[data-testid=\"assistant-pending-memory\"]')]"
        ".map(li => li.dataset.pendingMemoryId)")


def _poll(page: WimiPage, read, want, *, timeout_ms: int = 10000):
    elapsed, last = 0, None
    while elapsed < timeout_ms:
        try:
            last = read()
        except Exception:  # context torn down mid-navigation
            last = None
        if last == want:
            return last
        page.wait_for_timeout(100)
        elapsed += 100
    return last


@pytest.mark.slow
@pytest.mark.regression
def test_a_waiting_memory_is_offered_again_when_the_profile_opens(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    waiting = db.add_assistant_memory("general", "AMBOSS hides the explanation behind a tab.",
                                      pending=True)
    kept = db.add_assistant_memory("general", "Answer in short bullets.")
    db.stage_assistant_memory_update(kept["id"], "Answer in one sentence.")
    assert db.list_assistant_memories() == [db.get_assistant_memory(kept["id"])]

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    try:
        assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
        with panel_tab(wimi_session) as tab:
            assert tab_poll(wimi_page, tab, GATE_OPEN)
            assert tab_poll(wimi_page, tab, f"{ROWS}.length === 2"), tab_eval(
                tab, "document.getElementById('assistant-transcript').innerText")
            text = tab_eval(tab, "document.getElementById('assistant-transcript').innerText")
            assert "AMBOSS hides the explanation behind a tab." in text
            assert "Answer in one sentence." in text and "Answer in short bullets." in text

            row = f'[data-pending-memory-id="{waiting["id"]}"]'
            # A script's click is not the student's press.
            tab_eval(tab, f"document.querySelector('{row} "
                          "[data-testid=\"assistant-pending-memory-allow\"]').click()")
            wimi_page.wait_for_timeout(300)
            assert db.get_assistant_memory(waiting["id"])["status"] == "pending"

            tab_click(tab, f'{row} [data-testid="assistant-pending-memory-allow"]')
            assert _poll(wimi_page, lambda: db.get_assistant_memory(waiting["id"])["status"],
                         "active") == "active"
            assert tab_poll(wimi_page, tab, f"!document.querySelector('{row} "
                                            ".assistant-confirm-actions')")
    finally:
        call(wimi_page, "await api.closeAssistantPanel()")

    # Settings, Assistant: the edit is still waiting, with the same buttons.
    wimi_page.eval_js("window.__wimiPrevDoc = true")
    wimi_page.goto("settings")
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        "typeof window.__wimiPrevDoc === 'undefined' && typeof window.api === 'object'"), True)
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        "!document.querySelector('[data-page-gated][inert]')"), True), "gate held"
    wimi_page.locator(testid="settings-nav-assistant").click()
    item = f'#assistant-memories [data-memory-id="{kept["id"]}"]'
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        f"(document.querySelector('{item}') || {{}}).dataset?.waiting || null"), "update")
    assert "Answer in one sentence." in wimi_page.eval_js(
        f"document.querySelector('{item} [data-testid=\"assistant-memory-waiting\"]').textContent")
    # The memory allowed in the panel is in use now, and not waiting.
    done = f'#assistant-memories [data-memory-id="{waiting["id"]}"]'
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        f"!!document.querySelector('{done}') && !document.querySelector('{done}').dataset.waiting"),
        True)

    wimi_page.eval_js(f"document.querySelector('{item} [data-testid=\"assistant-memory-deny\"]').click()")
    wimi_page.wait_for_timeout(300)
    assert db.get_assistant_memory(kept["id"])["pending_text"] == "Answer in one sentence."

    wimi_page.locator(css=f'{item} [data-testid="assistant-memory-deny"]').click()
    assert _poll(wimi_page, lambda: db.get_assistant_memory(kept["id"])["pending_text"],
                 None) is None
    row = db.get_assistant_memory(kept["id"])
    assert (row["text"], row["status"]) == ("Answer in short bullets.", "active")
    assert db.list_pending_assistant_memories() == []
