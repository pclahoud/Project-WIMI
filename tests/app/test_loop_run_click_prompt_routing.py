"""Where a loop run's risky click asks for Allow (#1102 Wave 3).

Owner, #1102 comment 15625: for a loop run an OUTSIDE MCP client started,
the Allow / Don't prompt for a click that looks irreversible appears on the
question bank pane's activity bar; a run started from the panel keeps its
prompt in the panel. #1079's rules hold either way: only the student's
answer lets the click through, no answer in time is Don't (and the question
fails, owner after Wave 1), and Stop on the bar ends the wait.

Every question of a run reaches the server on the PANEL's transport,
because WIMI's own assistant drives every run; so these build the real
server on that transport with the run's scope, as ``app.assistant.client``
does, and the stand-in window of ``test_outside_client_parity``.
"""
from __future__ import annotations

import threading

import pytest

from mcp_tools.context import LoopRunScope, ServerContext
from mcp_tools.pane_access import access_for
from tests.app.test_outside_client_parity import (  # noqa: F401 (fixture)
    CLIENT, FakeDriver, _call, _wait_for, profile,
)

pytestmark = pytest.mark.unit


def _scope(started_by):
    return LoopRunScope(run_id=1, batch_id=1, session_id=1, started_by=started_by)


def _run_server(profile, driver, started_by):
    from mcp_server import build_server
    return build_server(ServerContext(
        app_data_dir=profile["data"], profile_resolver=lambda: profile["served"],
        transport="panel", screen=lambda: driver, dev_tools=False,
        loop_run=_scope(started_by)))


def test_the_scope_carries_who_started_the_run():
    assert LoopRunScope.from_dict({"run_id": 1, "batch_id": 2, "session_id": 3,
                                   "started_by": CLIENT}).outside_client == CLIENT
    assert LoopRunScope.from_dict({"run_id": 1, "batch_id": 2, "session_id": 3,
                                   "started_by": "panel"}).outside_client is None
    # A scope from before Wave 3 named no one: the panel's.
    assert LoopRunScope.from_dict({"run_id": 1, "batch_id": 2,
                                   "session_id": 3}).outside_client is None


def test_the_driver_puts_who_started_it_in_each_questions_scope():
    from app.assistant.loop_runs import LoopRunDriver
    driver = LoopRunDriver(1, store=None, provider=None, open_session=None, emit=print)
    run = {"id": 1, "batch_id": 2, "session_id": 3, "collect_mode": "metadata",
           "started_by": CLIENT}
    assert driver._scope(run)["started_by"] == CLIENT


@pytest.mark.parametrize("ctx, where", [
    (ServerContext(app_data_dir=".", profile_resolver=None, transport="panel", loop_run=_scope(CLIENT)), "bar"),
    (ServerContext(app_data_dir=".", profile_resolver=None, transport="panel", loop_run=_scope("panel")), "panel"),
    (ServerContext(app_data_dir=".", profile_resolver=None, transport="panel"), "panel"),
])
def test_an_outside_run_is_asked_on_the_bar_and_a_panel_run_in_the_panel(ctx, where):
    driver = FakeDriver()
    access = access_for(ctx, None, driver)
    if where == "bar":
        assert access.is_outside and access.client == CLIENT
        assert access.confirmations is driver.outside.confirmations_for(CLIENT)
    else:
        assert not access.is_outside
        assert access.confirmations is driver.confirmations


def _click(profile, driver, started_by, answer):
    """``bank_click`` on "Submit answers" from a run's question, with the
    student answering ``answer`` wherever they are asked."""
    on_bar, in_panel = [], []
    driver.outside.listener = lambda e: on_bar.append(e) if e["kind"] == "browser_confirm" else None
    driver.confirmations.notify = lambda e: in_panel.append(e) if e["kind"] == "browser_confirm" else None

    def student():
        if not _wait_for(lambda: on_bar or in_panel):
            return
        if answer == "allow" and on_bar:
            driver.outside.answer(on_bar[0]["client"], on_bar[0]["id"], True)
        elif answer == "allow" and in_panel:
            driver.confirmations.answer(in_panel[0]["id"], True)
        elif answer == "stop":
            driver.outside.stop(on_bar[0]["client"])
    threading.Thread(target=student, daemon=True).start()
    body = _call(_run_server(profile, driver, started_by), "bank_click",
                 {"label": "Submit answers"})
    return body, on_bar, in_panel


def test_an_outside_runs_click_is_allowed_on_the_bar_and_never_asked_in_the_panel(profile):
    driver = FakeDriver(label="Submit answers")
    body, on_bar, in_panel = _click(profile, driver, CLIENT, "allow")
    assert body["ok"], body
    assert on_bar and on_bar[0]["client"] == CLIENT and in_panel == []
    assert driver.actions() == ["resolve", "click"]
    assert any(l["client"] == CLIENT for l in driver.outside.lines()), "a line on the bar"


def test_a_panel_runs_click_is_still_asked_in_the_panel(profile):
    driver = FakeDriver(label="Submit answers")
    body, on_bar, in_panel = _click(profile, driver, "panel", "allow")
    assert body["ok"], body
    assert in_panel and on_bar == []


@pytest.mark.parametrize("answer, code", [("timeout", "not_answered"), ("stop", "stopped")])
def test_no_answer_or_stop_on_the_bar_clicks_nothing(profile, answer, code):
    driver = FakeDriver(label="Submit answers", timeout=0.3)
    body, on_bar, _in_panel = _click(profile, driver, CLIENT, answer)
    assert on_bar, "the student was never asked on the bar"
    assert body["code"] == code, body
    assert "click" not in driver.actions()


def test_the_panel_cannot_answer_an_outside_runs_prompt(profile):
    driver = FakeDriver(label="Submit answers", timeout=0.4)
    on_bar = []
    driver.outside.listener = lambda e: on_bar.append(e) if e["kind"] == "browser_confirm" else None

    def panel_tries():
        if _wait_for(lambda: on_bar):
            driver.confirmations.answer(on_bar[0]["id"], True)
    threading.Thread(target=panel_tries, daemon=True).start()
    body = _call(_run_server(profile, driver, CLIENT), "bank_click", {"label": "Submit answers"})
    assert body["code"] == "not_answered", body
    assert "click" not in driver.actions()
