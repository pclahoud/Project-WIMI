"""``start_loop_run`` and ``loop_run_status`` (#1102 Wave 3, decision 10).

Owner, 2026-11-28: outside MCP clients may start a run too; 2026-12-01: the
warning and the collect choice are asked on the pane's activity bar. So the
tool files a run as WAITING and offers it on the bar, and the client cannot
choose what the run copies. Through the MCP SDK's in-memory client and the
real server, with a stand-in window whose run controller records what the
tool asked of it.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.outside_activity import OutsideActivity
from mcp_tools.loop_runs import CONTROL_OFF_MESSAGE, PANEL_MESSAGE, WAITING_MESSAGE
from mcp_tools.pane_access import OUTSIDE_STOPPED_MESSAGE

pytestmark = pytest.mark.unit

CLIENT = "Claude Desktop"


class FakeRuns:
    """The window's run controller (``app.loop_run_panel.LoopRunPanel``),
    filing into the real profile on the "GUI thread"."""

    def __init__(self, db_factory, outside):
        self.db_factory = db_factory
        self.outside = outside
        self.filed = []

    def file_outside_run(self, client, args):
        self.filed.append((client, dict(args)))
        db = self.db_factory()
        try:
            run = db.create_loop_run(args["instruction"], session_id=args["session_id"],
                                     question_cap=args.get("question_cap"),
                                     pause_seconds=args.get("pause_seconds"),
                                     started_by=client)
        finally:
            db.close()
        self.outside.offer_loop_run(client, {"run_id": run["id"], **run})
        return {"ok": True, "run": run}


class FakeChannel:
    """``ScreenChannel``: the GUI-thread hop lives on the driver's channel,
    as in the real window (``ScreenDriver.channel.call_on_gui``)."""

    def __init__(self):
        self.calls = 0

    def call_on_gui(self, work, timeout=None):
        self.calls += 1
        box = {}
        work(lambda result: box.update(result=result))
        return box["result"]


class FakeDriver:
    def __init__(self):
        self.outside = OutsideActivity()
        self.confirmations = None
        self.channel = FakeChannel()

    @property
    def gui_calls(self):
        return self.channel.calls


@pytest.fixture
def profile(tmp_path):
    from database import MasterDatabase, UserDatabase
    from mcp_tools.context import ServedProfile
    from tests.app._mcp_seed import seed_profile
    master = MasterDatabase(data_dir=tmp_path / "data", error_logger=None)
    seeded = seed_profile(master, "otto")
    device = master.get_device_id()

    def open_db():
        return UserDatabase(seeded.db_path, seeded.user_id, "otto", device_id=device)

    db = open_db()
    db.update_device_settings(browser_control_enabled=1)
    db.close()
    served = ServedProfile(seeded.user_id, "otto", seeded.db_path, device, "open_in_wimi")
    driver = FakeDriver()
    driver.outside.loop_runs = FakeRuns(open_db, driver.outside)
    yield {"served": served, "data": tmp_path / "data", "open_db": open_db,
           "seeded": seeded, "driver": driver}
    master.close()


def _server(profile, transport="in-app"):
    from mcp_server import build_server
    from mcp_tools.context import ServerContext
    return build_server(ServerContext(
        app_data_dir=profile["data"], profile_resolver=lambda: profile["served"],
        transport=transport, screen=lambda: profile["driver"], dev_tools=False))


def _call(server, name, args, client=CLIENT):
    from tests.app._mcp_seed import call
    return call(server, name, args, client_name=client)


def _tools(profile, transport):
    from tests.app._mcp_seed import surface_in_memory
    if transport == "stdio":
        from mcp_server import build_server
        from mcp_tools.context import ServerContext
        server = build_server(ServerContext(
            app_data_dir=profile["data"], profile_resolver=lambda: profile["served"],
            transport="stdio", dev_tools=False))
    else:
        server = _server(profile, transport)
    return set(asyncio.run(surface_in_memory(server))["tools"])


def test_the_panel_and_the_in_app_server_list_them_and_stdio_does_not(profile):
    names = {"start_loop_run", "loop_run_status"}
    assert names <= _tools(profile, "in-app")
    assert names <= _tools(profile, "panel")
    assert not names & _tools(profile, "stdio")


def test_an_outside_client_files_a_waiting_run_offered_on_the_bar(profile):
    offers = []
    profile["driver"].outside.listener = (
        lambda e: offers.append(e) if e["kind"] == "loop_run_offer" else None)
    body = _call(_server(profile), "start_loop_run", {
        "instruction": "Log each question", "session_id": profile["seeded"].session_id,
        "question_cap": 12})
    assert body["ok"] and body["status"] == "waiting", body
    assert body["message"] == WAITING_MESSAGE and body["question_cap"] == 12
    assert [(o["client"], o["run_id"]) for o in offers] == [(CLIENT, body["run_id"])]
    db = profile["open_db"]()
    try:
        run = db.get_loop_run(body["run_id"])
    finally:
        db.close()
    # The client cannot choose what the run copies: metadata only until the
    # student chooses on the bar.
    assert run["collect_mode"] == "metadata" and run["started_by"] == CLIENT


def test_the_client_cannot_pass_a_collect_choice(profile):
    body = _call(_server(profile), "start_loop_run", {
        "instruction": "Log each question", "session_id": profile["seeded"].session_id,
        "collect_mode": "with_text"})
    # The tool takes no such argument: whatever the client sends, the run is
    # filed metadata only, and only the bar's Start can change that.
    filed = profile["driver"].outside.loop_runs.filed
    assert all("collect_mode" not in args for _client, args in filed)
    if body.get("ok"):
        db = profile["open_db"]()
        try:
            assert db.get_loop_run(body["run_id"])["collect_mode"] == "metadata"
        finally:
            db.close()


def test_refused_while_browser_control_is_off(profile):
    db = profile["open_db"]()
    db.update_device_settings(browser_control_enabled=0)
    db.close()
    body = _call(_server(profile), "start_loop_run", {
        "instruction": "Log each question", "session_id": profile["seeded"].session_id})
    assert body["code"] == "browser_control_off" and body["error"] == CONTROL_OFF_MESSAGE
    assert profile["driver"].gui_calls == 0


def test_refused_after_stop_on_the_bar(profile):
    profile["driver"].outside.stop(CLIENT)
    body = _call(_server(profile), "start_loop_run", {
        "instruction": "Log each question", "session_id": profile["seeded"].session_id})
    assert body["code"] == "stopped" and body["error"] == OUTSIDE_STOPPED_MESSAGE


def test_the_panels_own_model_is_told_to_use_the_dialog(profile):
    body = _call(_server(profile, "panel"), "start_loop_run", {
        "instruction": "Log each question", "session_id": profile["seeded"].session_id})
    assert body["code"] == "use_the_panel" and body["error"] == PANEL_MESSAGE
    assert profile["driver"].gui_calls == 0


def test_status_reports_progress_and_questions(profile):
    db = profile["open_db"]()
    try:
        run = db.create_loop_run("Log it", session_id=profile["seeded"].session_id,
                                 question_cap=40, started_by=CLIENT)
        batch = db.create_assistant_batch("mcp", origin_client=CLIENT, title="Run")
        db.set_loop_run_batch(run["id"], batch["id"])
        db.set_loop_run_status(run["id"], "running")
        for status in ("done", "skipped", "failed"):
            item = db.add_loop_item(run["id"])
            db.update_loop_item(item["id"], status, reason="step_cap" if status == "failed" else None)
        db.add_loop_item(run["id"])
    finally:
        db.close()
    body = _call(_server(profile), "loop_run_status", {"run_id": run["id"]})
    assert body["status"] == "running" and body["questions"] == 4
    assert body["progress"] == "Question 4 of 40, 1 failed, 1 skipped."
    assert [i["status"] for i in body["items"]] == ["done", "skipped", "failed", "pending"]
    assert _call(_server(profile), "loop_run_status", {"run_id": 999})["code"] == "no_run"
