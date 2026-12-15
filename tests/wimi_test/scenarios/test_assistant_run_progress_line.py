"""#1102 Wave 3: a run started from the dialog, and its progress line.

The run strip above the message form reads "Question N of M" while the run
goes (the plan's "Question 14 of 40, 2 skipped"), and says where it ended
when it finishes. The numbers the student started with are remembered for
the next run (decision 5); the collect choice is not (decision 1). The
"model" is a local fake server; each question is its own request.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
)
from _helpers.loop_runs import open_dialog, prepare, press, runs, seed_session, set_number, type_into

ROW = "document.querySelector('[data-testid=\"assistant-run-progress\"]')"


@pytest.mark.slow
@pytest.mark.regression
def test_the_strip_shows_the_question_and_then_the_end(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    session = seed_session(wimi_session)
    with FakeModelServer([text_reply("Logged it.\nLOOP: next"),
                          text_reply("Logged it.\nLOOP: last")]) as model:
        prepare(wimi_page, session.id, model, control=True)
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                open_dialog(wimi_page, tab)
                type_into(tab, "#assistant-run-instruction", "Log whether I got it right.")
                set_number(tab, "#assistant-run-cap", 2)
                set_number(tab, "#assistant-run-pause", 4)
                press(tab, "#assistant-run-collect-text")
                press(tab, "#assistant-run-start")
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-run-dialog').hidden")
                # During the 4 s pause after question 1 the run is going.
                assert tab_poll(wimi_page, tab,
                                f"!!{ROW} && {ROW}.textContent.startsWith('Question 1 of 2.')"), (
                    tab_eval(tab, "document.getElementById('assistant-run-list').textContent"))
                assert tab_eval(tab, "!!document.querySelector('[data-testid=\"assistant-run-stop\"]')")
                assert tab_eval(tab, "document.getElementById('assistant-send').disabled"), (
                    "the panel is busy while the run goes")
                assert tab_poll(wimi_page, tab, "document.getElementById('assistant-status')"
                                ".textContent === 'Finished after 2 questions of up to 2.'",
                                timeout_ms=40000)
                assert tab_eval(tab, f"{ROW} === null"), "a finished run leaves the strip"
                assert len(model.requests) == 2
                [run] = runs(wimi_session)
                assert run["status"] == "finished" and run["items_done"] == 2
                assert run["collect_mode"] == "with_text"
                assert run["session_id"] == session.id

                # The next run's fields: the numbers remembered, metadata only.
                open_dialog(wimi_page, tab)
                again = tab_eval(tab, """({
                    cap: document.getElementById('assistant-run-cap').value,
                    pause: document.getElementById('assistant-run-pause').value,
                    metadata: document.getElementById('assistant-run-collect-metadata').checked,
                })""")
                assert again == {"cap": "2", "pause": "4", "metadata": True}, again
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
