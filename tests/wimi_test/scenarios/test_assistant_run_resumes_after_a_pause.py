"""#1102 Wave 3: Stop pauses a run, and Resume carries it on.

Owner's decision 4 on #1102: progress is stored, so a run can be stopped and
resumed, also after a restart. The panel's Stop during the pause between
questions pauses the run; the strip says so and offers Resume and End; a
hit-tested Resume finishes it from where it stopped. A run a close left
running is listed the same way after a restart (the second test: the profile
opening pauses it, and the strip offers Resume).
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
)
from _helpers.loop_runs import (
    READY, open_dialog, prepare, press, runs, seed_session, set_number, type_into,
)

ROW = "document.querySelector('[data-testid=\"assistant-run-progress\"]')"
RESUME = "[data-testid=\"assistant-run-resume\"]"


@pytest.mark.slow
@pytest.mark.regression
def test_stop_pauses_the_run_and_resume_finishes_it(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    session = seed_session(wimi_session)
    with FakeModelServer([text_reply("LOOP: next"), text_reply("LOOP: last")]) as model:
        prepare(wimi_page, session.id, model, control=True)
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                open_dialog(wimi_page, tab)
                type_into(tab, "#assistant-run-instruction", "Log it.")
                set_number(tab, "#assistant-run-cap", 3)
                set_number(tab, "#assistant-run-pause", 20)
                press(tab, "#assistant-run-start")
                assert tab_poll(wimi_page, tab,
                                f"!!{ROW} && {ROW}.textContent.startsWith('Question 1 of 3.')")
                # Stop in the 20 s pause after question 1 has ended.
                for _ in range(300):
                    if runs(wimi_session)[0]["items_done"] == 1:
                        break
                    wimi_page.wait_for_timeout(50)
                assert runs(wimi_session)[0]["items_done"] == 1
                tab_click(tab, "[data-testid=\"assistant-run-stop\"]")
                assert tab_poll(wimi_page, tab, f"!!document.querySelector('{RESUME}')"), (
                    tab_eval(tab, "document.getElementById('assistant-run-list').textContent"))
                line = tab_eval(tab, f"{ROW}.textContent")
                assert line.startswith("Paused at question 1 of 3. You pressed Stop."), line
                [run] = runs(wimi_session)
                assert run["status"] == "paused" and run["pause_reason"] == "stop_pressed"
                assert run["items_done"] == 1

                tab_click(tab, RESUME)
                assert tab_poll(wimi_page, tab, "document.getElementById('assistant-status')"
                                ".textContent === 'Finished after 2 questions of up to 3.'",
                                timeout_ms=40000)
                run = wimi_session.user.db.get_loop_run(run["id"])
                assert run["status"] == "finished" and run["items_total"] == 2
                assert len(model.requests) == 2
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")


@pytest.mark.slow
@pytest.mark.regression
def test_a_run_a_close_left_running_is_offered_for_resume(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    session = seed_session(wimi_session)
    db = wimi_session.user.db
    run = db.create_loop_run("Log it.", session_id=session.id, question_cap=4)
    batch = db.create_assistant_batch("panel", title="Run over a session: Log it.")
    db.set_loop_run_batch(run["id"], batch["id"])
    db.set_loop_run_status(run["id"], "running")
    with FakeModelServer([text_reply("LOOP: last")]) as model:
        prepare(wimi_page, session.id, model, control=True)
        # The profile opening again, as after a restart.
        wimi_page.eval_js(f"window.api.loadTestUserDatabase({wimi_session.user.user_id})",
                          await_promise=True)
        assert db.get_loop_run(run["id"])["status"] == "paused"
        call(wimi_page, f"await api.setBrowserPaneSession({session.id})")
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab, READY)
                assert tab_poll(wimi_page, tab, f"!!document.querySelector('{RESUME}')")
                line = tab_eval(tab, f"{ROW}.textContent")
                assert "WIMI closed, or the profile changed, while it ran." in line, line
                tab_click(tab, RESUME)
                assert tab_poll(wimi_page, tab, "document.getElementById('assistant-status')"
                                ".textContent === 'Finished after 1 question of up to 4.'",
                                timeout_ms=40000)
                assert db.get_loop_run(run["id"])["status"] == "finished"
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
