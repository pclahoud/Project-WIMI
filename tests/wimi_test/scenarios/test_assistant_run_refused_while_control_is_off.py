"""#1102 Wave 3: the run dialog, and Start refused while browser control is off.

Owner's decisions on #1102: the warning naming the risk to the student's
question bank account is shown before every run (2), the collect choice
starts on metadata only every time (1), the question count and pause start
from the remembered values, 40 and 3 by default (5), and a run needs
"Control the bank page" on (2), so Start is refused with a sentence while
it is off. Real input: hit-tested clicks and ``Input.insertText``.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll
from _helpers.loop_runs import open_dialog, prepare, press, runs, seed_session, type_into

CONTROL_OFF = ('A run needs "Control the bank page" on. Turn it on beside Send, or '
               'in Settings, Assistant, then start the run again.')


@pytest.mark.slow
@pytest.mark.regression
def test_the_dialog_warns_and_start_is_refused_while_control_is_off(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    session = seed_session(wimi_session)
    with FakeModelServer([]) as model:
        prepare(wimi_page, session.id, model, control=False)
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                open_dialog(wimi_page, tab)
                shown = tab_eval(tab, """(() => {
                    const d = document.getElementById('assistant-run-dialog');
                    const w = document.getElementById('assistant-run-warning');
                    return {
                        warning: w.textContent.includes('could lock or close your account'),
                        warning_drawn: w.getClientRects().length > 0,
                        metadata: document.getElementById('assistant-run-collect-metadata').checked,
                        text: document.getElementById('assistant-run-collect-text').checked,
                        cap: document.getElementById('assistant-run-cap').value,
                        pause: document.getElementById('assistant-run-pause').value,
                        session: document.getElementById('assistant-run-session').textContent,
                        modal: d.querySelector('[role=dialog]').getAttribute('aria-modal'),
                    };
                })()""")
                assert shown == {"warning": True, "warning_drawn": True, "metadata": True,
                                 "text": False, "cap": "40", "pause": "3",
                                 "session": "review session Block 7, 2026-12-01",
                                 "modal": "true"}, shown
                type_into(tab, "#assistant-run-instruction", "Log whether I got it right.")
                press(tab, "#assistant-run-start")
                assert tab_poll(wimi_page, tab,
                                "!document.getElementById('assistant-run-error').hidden"), (
                    tab_eval(tab, """(() => {
                        const b = document.getElementById('assistant-run-start').getBoundingClientRect();
                        const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
                        return {dialog_hidden: document.getElementById('assistant-run-dialog').hidden,
                                rect: [b.top, b.bottom, innerHeight], hit: hit && (hit.id || hit.className)};
                    })()"""))
                error = tab_eval(tab, "document.getElementById('assistant-run-error').textContent")
                assert error == CONTROL_OFF, error
                assert tab_eval(tab, "!document.getElementById('assistant-run-dialog').hidden")
                assert runs(wimi_session) == [], "a refused Start files no run"
                assert model.requests == [], "nothing reached the model"
                press(tab, "#assistant-run-cancel")
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-run-dialog').hidden")
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
