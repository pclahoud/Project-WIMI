"""#984 Wave 5: an assistant cannot move WIMI off a form with unsaved changes.

Every form is dirtied with REAL input (a hit-tested click, then
``Input.insertText``), never ``el.value`` (#114).

* An outside client's ``open_screen`` on a dirty entry form answers
  ``unsaved_changes`` and the page stays. Since #1104 an outside client's
  move is direct, like the panel's, so this is the case that would unload
  the page from outside WIMI.
* The same in DIRECT mode (Wave 6's panel; driven here through
  ``AiScreen.receive``, the page's own handler for ``assistantEvent``): the
  page refuses, the URL stays, and no ``beforeunload`` dialog opens. This
  is the case that would unload the page, so it is the one where the
  no-dialog check can fail.
* Session setup's new-session form has no dirty flag of its own; typing
  into it is unsaved work all the same.
* The positive control for the dialog check: a scripted unload of a dirty
  form DOES raise the dialog, the helper records it, and the run fails fast
  rather than hanging (the dialog cannot be dismissed through CDP).

Mutation checks (recorded in the PR): the entry form's isDirty returning
false fails the first test's reply code and the direct test's location
(the page leaves, raising the dialog); the generic isDirty returning false fails the
session-setup test.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.screen_driving import (
    call_tool, in_app_server, location, poll, press, real_type, wait_for_dialog,
    watch_dialogs,
)
from _helpers.w114_form_ready import seed_empty_session, wait_for_form_ready

SESSION_SETUP_READY = (
    "(() => { try { return typeof SessionState !== 'undefined'"
    " && SessionState.isPageReady === true; } catch (e) { return false; } })()"
)


def _dirty_entry_form(session: WimiTestSession, page: WimiPage, name: str) -> list:
    session_id = seed_empty_session(session.user.db, name=name)
    page.goto("entry-form", query={"session_id": session_id})
    wait_for_form_ready(page)
    dialogs = watch_dialogs(page, session)
    press(page, "#question-id")
    real_type(page, "Q-dirty")
    assert poll(page, "EntryState.isDirty === true"), "the real input did not dirty the form"
    return dialogs


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.timeout(240)
def test_a_dirty_entry_form_refuses_to_move(wimi_session: WimiTestSession,
                                            wimi_page: WimiPage) -> None:
    dialogs = _dirty_entry_form(wimi_session, wimi_page, "W5 dirty")
    before = location(wimi_page)
    with in_app_server(wimi_page) as url:
        reply = call_tool(url, "open_screen", {"screen": "dashboard"})
        try:
            assert reply.get("code") == "unsaved_changes", reply
            assert not wait_for_dialog(dialogs, timeout_s=0.8), dialogs
            assert location(wimi_page) == before
        finally:
            # Leave the tab unloadable for the next test: the harness's own
            # navigation would otherwise meet the beforeunload guard.
            if not dialogs:
                wimi_page.eval_js("EntryState.isDirty = false")


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.timeout(240)
def test_direct_mode_refuses_a_dirty_form_without_unloading_it(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    dialogs = _dirty_entry_form(wimi_session, wimi_page, "W5 direct")
    before = location(wimi_page)
    answer = wimi_page.eval_js(
        "AiScreen.receive({kind: 'screen', action: 'navigate', mode: 'direct',"
        " url: 'index.html', token: 'w5-direct', command_id: 'w5-direct'})")
    # If the page had left, the dialog opens and the helper stops WIMI.
    assert not wait_for_dialog(dialogs, timeout_s=1.5), (
        f"the page unloaded a dirty form and raised {dialogs!r}")
    assert answer and answer.get("code") == "unsaved_changes", answer
    assert location(wimi_page) == before
    wimi_page.eval_js("EntryState.isDirty = false")


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.timeout(240)
def test_typing_into_session_setup_counts_as_unsaved(wimi_session: WimiTestSession,
                                                     wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W5 setup", exam_description="")
    db.conn.commit()
    wimi_page.goto("session-setup", query={"exam_id": exam.id})
    assert poll(wimi_page, SESSION_SETUP_READY), "session setup never released its gate"
    before = location(wimi_page)
    with in_app_server(wimi_page) as url:
        clean = wimi_page.eval_js(
            "AiScreen.receive({kind: 'screen', action: 'status', command_id: 'w5-s'})")
        assert clean.get("dirty") is False, clean
        press(wimi_page, "#session-name")
        real_type(wimi_page, "Block 9")
        reply = call_tool(url, "open_screen", {"screen": "dashboard"})
        assert reply.get("code") == "unsaved_changes", reply
        assert location(wimi_page) == before


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.timeout(240)
def test_the_dialog_check_can_fail(wimi_session: WimiTestSession,
                                   wimi_page: WimiPage) -> None:
    """Positive control: unloading a dirty form by script raises the
    beforeunload dialog, the helper records it, and the next page call
    ends promptly instead of hanging on the wedged tab."""
    dialogs = _dirty_entry_form(wimi_session, wimi_page, "W5 control")
    wimi_page.eval_js("setTimeout(() => { window.location.href = 'index.html'; }, 50); true")
    assert wait_for_dialog(dialogs, timeout_s=10), "no dialog: the control measured nothing"
    assert dialogs[0].get("type") == "beforeunload", dialogs
    assert poll_until_dead(wimi_session), "WIMI was not stopped after the dialog"
    with pytest.raises(Exception):
        wimi_page.eval_js("1")


def poll_until_dead(session: WimiTestSession, timeout_s: float = 15.0) -> bool:
    import time
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if not session.process.is_alive():
                return True
        except Exception:  # noqa: BLE001 - the session may have dropped it
            return True
        time.sleep(0.1)
    return False
