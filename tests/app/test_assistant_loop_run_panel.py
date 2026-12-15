"""Starting, pausing and resuming a run over a session from the window
(#1102 Wave 3), end to end through the panel's own object.

The panel is a client of the REAL server and the model is the real provider
adapter on an ``httpx.MockTransport`` (``test_assistant_panel.World``); the
question bank pane is a stand-in carrying the entry form's session and Wave
2's touch watcher. No Qt event loop runs: the GUI thread is a queue drained
here (``World.pump``).

The owner's decisions these pin (#1102, comments 15064, 15264, 15336 and
the answers after Wave 1):

* Start is refused with a sentence while browser control is off (2), and
  with no review session open (6).
* The question count and the pause are remembered; the collect choice is
  asked every run and never remembered (1, 5).
* The student touching the pane pauses the run, and Resume redoes the
  question it was on (2, 4); a run a close left running comes back paused,
  with Resume, when its profile next opens (4).
* An outside client's run waits for the student's Start on the activity
  bar, with the collect choice made there (10, 2026-12-01).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.assistant.loop_runs import CONTROL_OFF_MESSAGE
from app.bridge_domains.assistant_panel import AssistantPanelBridge
from app.loop_run_panel import (
    ACCOUNT_WARNING, NO_SESSION_MESSAGE, TEXT_COPY_WARNING, progress_line,
)
from app.outside_activity import OutsideActivity
from tests.app._assistant_fakes import ChunkStream, openai_text_reply
from tests.app.test_assistant_panel import World

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


class FakeWatcher:
    """Wave 2's ``PaneTouchWatcher``'s API: ``arm(callback)``, ``disarm()``."""

    def __init__(self):
        self.armed = False
        self.callback = None
        self.arms = 0

    def arm(self, callback=None):
        self.armed, self.callback = True, callback
        self.arms += 1

    def disarm(self):
        self.armed, self.callback = False, None

    def touch(self, kind="mouse"):
        callback = self.callback
        self.disarm()  # the real watcher disarms before it tells anyone
        callback(kind)


class FakePane:
    def __init__(self, session_id):
        self.session_id = session_id
        self.touch_watcher = FakeWatcher()

    def get_status(self):
        return {"open": True, "url": ""}


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    w.use_local()
    w.pane = FakePane(w.profile.session_id)
    w.bridge._browser_pane_controller = w.pane
    w.user_db.update_device_settings(browser_control_enabled=1)
    # What reaches the page: the queued relay's ``_deliver`` is run by
    # :func:`_finish`, as Qt would on the GUI thread.
    w.page = []
    w.panel.assistantPanelEvent.connect(lambda text: w.page.append(json.loads(text)))
    w.delivered = 0
    yield w
    w.close()


def _reply(raw):
    return json.loads(raw)


def _start(world, **params):
    body = {"instruction": "Log whether I got it right.", "question_cap": 5,
            "pause_seconds": 1, "collect_mode": "metadata", **params}
    return _reply(world.panel.startLoopRun(json.dumps(body)))


def _deliver(world):
    """Hand the jobs' events to ``_deliver``, in order, as the queued
    connection does on the GUI thread (no Qt event loop runs here)."""
    while world.delivered < len(world.events):
        event = world.events[world.delivered]
        world.delivered += 1
        world.panel._deliver(json.dumps(event))


def _finish(world):
    """Run the GUI thread until the run ends, delivering each event as it
    arrives, so the page hears the run where it was at the time."""
    def done():
        _deliver(world)
        return world.panel.jobs.wait(0)
    assert world.pump(done), "the run never ended"
    _deliver(world)


def _runs(world):
    return world.user_db.list_loop_runs()


def _progress(world):
    return [e for e in world.page if e.get("kind") == "loop_run_progress"]


# -- refusals -----------------------------------------------------------------

def test_start_is_refused_with_a_sentence_while_browser_control_is_off(world):
    world.user_db.update_device_settings(browser_control_enabled=0)
    reply = _start(world)
    assert reply["success"] is False
    assert reply["error"] == CONTROL_OFF_MESSAGE
    assert reply["data"]["code"] == "control_off"
    assert _runs(world) == [], "a refused Start files no run"
    assert world.script.requests == [], "nothing reached the model"


def test_start_is_refused_with_no_session_open(world):
    world.pane.session_id = None
    reply = _start(world)
    assert reply["success"] is False and reply["error"] == NO_SESSION_MESSAGE
    assert _runs(world) == []


def test_an_empty_instruction_is_refused_and_files_nothing(world):
    reply = _start(world, instruction="   ")
    assert reply["success"] is False and "instruction" in reply["error"]
    assert _runs(world) == []


# -- a run from the dialog ------------------------------------------------------

def test_a_run_from_the_dialog_runs_and_remembers_only_the_numbers(world):
    world.script.replies = [openai_text_reply("Logged it.\nLOOP: last")]
    reply = _start(world, question_cap=7, pause_seconds=2, collect_mode="with_text")
    assert reply["success"], reply
    assert world.pane.touch_watcher.armed, "the pane watches for the student while it runs"
    _finish(world)
    [run] = _runs(world)
    assert run["status"] == "finished" and run["items_done"] == 1
    assert run["session_id"] == world.profile.session_id
    assert run["started_by"] == "panel" and run["collect_mode"] == "with_text"
    assert not world.pane.touch_watcher.armed, "disarmed once the run ended"
    # Decision 5: the numbers are remembered for the next run's fields.
    state = _reply(world.panel.getLoopRunState())["data"]
    assert state["defaults"] == {"question_cap": 7, "pause_seconds": 2}
    # Decision 1: nothing in the state carries a collect choice to start from.
    assert "collect_mode" not in state["defaults"]
    # The page heard where it got to, with its line.
    lines = [e["run"]["progress"] for e in _progress(world)]
    assert lines[-1] == "Finished after 1 question of up to 7.", lines
    assert any(l == "Question 1 of 7." for l in lines), lines


def test_a_finished_run_leaves_the_strip_and_the_dialog_reads_the_session(world):
    world.script.replies = [openai_text_reply("LOOP: last")]
    assert _start(world)["success"]
    _finish(world)
    state = _reply(world.panel.getLoopRunState())["data"]
    assert state["runs"] == []
    assert state["session_id"] == world.profile.session_id
    assert state["session_label"].startswith("nora session")
    assert state["browser_control_enabled"] is True


def test_the_runs_batch_carries_the_run_on_the_assistant_changes_page(world):
    world.script.replies = [openai_text_reply("LOOP: last")]
    assert _start(world)["success"]
    _finish(world)
    [run] = _runs(world)
    batches = _reply(world.bridge.getAssistantProposals())["data"]["batches"]
    [batch] = [b for b in batches if b["id"] == run["batch_id"]]
    assert batch["loop_run"]["questions"] == 1 and batch["loop_run"]["done"] == 1
    assert batch["loop_run"]["progress"].startswith("Finished after 1 question")


# -- the student's touch, and Resume -------------------------------------------

def test_touching_the_pane_pauses_the_run_and_resume_redoes_that_question(world):
    held = ChunkStream(openai_text_reply("Reading the page."), hold_after=0)
    world.script.replies = [held]
    assert _start(world)["success"]
    assert world.pump(lambda: len(world.script.requests) == 1), "the question never began"
    world.pane.touch_watcher.touch("mouse")
    _finish(world)
    [run] = _runs(world)
    assert run["status"] == "paused" and run["pause_reason"] == "pane_touched", run
    [item] = world.user_db.list_loop_items(run["id"])
    assert item["status"] == "pending", "the question it was on is redone on Resume"
    state = _reply(world.panel.getLoopRunState())["data"]
    [shown] = state["runs"]
    assert shown["progress"] == ("Paused at question 1 of 5. "
                                 "You touched the question bank pane.")

    world.script.replies = [openai_text_reply("LOOP: last")]
    resumed = _reply(world.panel.resumeLoopRun(run["id"]))
    assert resumed["success"], resumed
    _finish(world)
    run = world.user_db.get_loop_run(run["id"])
    assert run["status"] == "finished" and run["items_total"] == 1 and run["items_done"] == 1


def test_resume_is_refused_with_a_sentence_while_browser_control_is_off(world):
    held = ChunkStream(openai_text_reply("Reading."), hold_after=0)
    world.script.replies = [held]
    assert _start(world)["success"]
    assert world.pump(lambda: len(world.script.requests) == 1)
    assert _reply(world.panel.pauseLoopRun())["success"]
    _finish(world)
    [run] = _runs(world)
    assert run["status"] == "paused" and run["pause_reason"] == "stop_pressed"
    world.user_db.update_device_settings(browser_control_enabled=0)
    reply = _reply(world.panel.resumeLoopRun(run["id"]))
    assert reply["success"] is False and reply["error"] == CONTROL_OFF_MESSAGE
    assert world.user_db.get_loop_run(run["id"])["status"] == "paused"
    ended = _reply(world.panel.endLoopRun(run["id"]))
    assert ended["success"] and ended["data"]["run"]["status"] == "stopped"


# -- a close, and the next open ----------------------------------------------------

def test_a_run_a_close_left_running_comes_back_paused_with_resume(world):
    db = world.user_db
    run = db.create_loop_run("Log it", session_id=world.profile.session_id)
    batch = db.create_assistant_batch("panel", title="Run")
    db.set_loop_run_batch(run["id"], batch["id"])
    db.set_loop_run_status(run["id"], "running")
    waiting = db.create_loop_run("Log it", session_id=world.profile.session_id,
                                 started_by="Claude Desktop")
    # The window starting on that profile builds the panel's object.
    again = AssistantPanelBridge(world.bridge)
    try:
        assert db.get_loop_run(run["id"])["status"] == "paused"
        assert db.get_loop_run(run["id"])["pause_reason"] == "closed"
        assert db.get_loop_run(waiting["id"])["status"] == "stopped"
        state = _reply(again.getLoopRunState())["data"]
        assert [r["id"] for r in state["runs"]] == [run["id"]]
        assert state["runs"][0]["progress"].endswith(
            "WIMI closed, or the profile changed, while it ran.")
    finally:
        again.shutdown()


def test_a_profile_opening_settles_its_runs(world):
    db = world.user_db
    run = db.create_loop_run("Log it", session_id=world.profile.session_id)
    batch = db.create_assistant_batch("panel", title="Run")
    db.set_loop_run_batch(run["id"], batch["id"])
    db.set_loop_run_status(run["id"], "running")
    world.panel._on_profile_loaded(world.profile.user_id)
    assert db.get_loop_run(run["id"])["status"] == "paused"


# -- an outside client's run, started on the activity bar ---------------------------

def test_an_outside_run_waits_and_starts_with_the_bars_choice(world):
    outside = OutsideActivity()
    world.bridge._screen_driver = type("Driver", (), {
        "outside": outside, "confirmations": None})()
    world.panel._loops.attach()
    assert outside.loop_runs is world.panel._loops
    offers = []
    outside.listener = lambda e: offers.append(e) if e["kind"] == "loop_run_offer" else None
    filed = world.panel._loops.file_outside_run("Claude Desktop", {
        "instruction": "Log each question", "session_id": world.profile.session_id})
    assert filed["ok"] and filed["run"]["status"] == "waiting", filed
    run_id = filed["run"]["id"]
    assert [o["run_id"] for o in offers] == [run_id]
    assert world.script.requests == [], "nothing runs before the student's Start"

    world.user_db.update_device_settings(browser_control_enabled=0)
    refused = outside.start_loop_run(run_id, "with_text")
    assert refused["ok"] is False and refused["message"] == CONTROL_OFF_MESSAGE
    assert world.user_db.get_loop_run(run_id)["status"] == "waiting"
    assert world.user_db.get_loop_run(run_id)["collect_mode"] == "metadata"
    assert [o["run_id"] for o in outside.loop_run_offers()] == [run_id], "the offer stays"

    world.user_db.update_device_settings(browser_control_enabled=1)
    world.script.replies = [openai_text_reply("LOOP: last")]
    assert outside.start_loop_run(run_id, "with_text")["ok"]
    _finish(world)
    run = world.user_db.get_loop_run(run_id)
    assert run["status"] == "finished" and run["collect_mode"] == "with_text"
    batch = world.user_db.get_assistant_batch(run["batch_id"])
    assert batch["origin_kind"] == "mcp" and batch["origin_client"] == "Claude Desktop"
    assert outside.loop_run_offers() == []
    assert any(l["text"].startswith("Run: Finished") for l in outside.lines("Claude Desktop"))


def test_dont_on_the_bar_stops_the_run_unstarted(world):
    outside = OutsideActivity()
    world.bridge._screen_driver = type("Driver", (), {"outside": outside})()
    world.panel._loops.attach()
    filed = world.panel._loops.file_outside_run("Claude Desktop", {
        "instruction": "Log each question", "session_id": world.profile.session_id})
    assert outside.decline_loop_run(filed["run"]["id"])["ok"]
    run = world.user_db.get_loop_run(filed["run"]["id"])
    assert run["status"] == "stopped" and run["pause_reason"] == "declined"
    assert world.script.requests == []


def test_stop_on_the_bar_pauses_that_clients_run_only(world):
    outside = OutsideActivity()
    world.bridge._screen_driver = type("Driver", (), {"outside": outside})()
    world.panel._loops.attach()
    filed = world.panel._loops.file_outside_run("Claude Desktop", {
        "instruction": "Log each question", "session_id": world.profile.session_id})
    world.script.replies = [ChunkStream(openai_text_reply("Reading."), hold_after=0)]
    assert outside.start_loop_run(filed["run"]["id"], "metadata")["ok"]
    assert world.pump(lambda: len(world.script.requests) == 1)
    outside.stop("Another app")
    assert world.panel.jobs.busy, "another client's Stop does not pause this run"
    outside.stop("Claude Desktop")
    _finish(world)
    run = world.user_db.get_loop_run(filed["run"]["id"])
    assert run["status"] == "paused" and run["pause_reason"] == "bar_stop"


# -- the words ----------------------------------------------------------------------

def test_progress_lines():
    base = {"question_cap": 40, "items_failed": 0, "items_skipped": 0}
    assert progress_line({**base, "status": "running", "items_total": 14,
                          "items_skipped": 2}) == "Question 14 of 40, 2 skipped."
    assert progress_line({**base, "status": "running", "items_total": 3,
                          "items_failed": 1, "items_skipped": 2}) == (
        "Question 3 of 40, 1 failed, 2 skipped.")
    assert progress_line({**base, "status": "running", "items_total": 0}) == (
        "Starting the run, up to 40 questions.")
    assert progress_line({**base, "status": "paused", "items_total": 9,
                          "items_failed": 3, "pause_reason": "failures"}) == (
        "Paused at question 9 of 40, 3 failed. Three questions in a row failed.")


def _text(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).replace("&rsquo;", "’").split())


def test_the_dialog_and_the_bar_carry_the_same_warnings():
    """Decision 2's account warning and decision 1's text-copying warning
    read the same in the panel's dialog as on the activity bar."""
    html = (ROOT / "src/web/html/assistant.html").read_text(encoding="utf-8")
    for element_id, words in (("assistant-run-warning", ACCOUNT_WARNING),
                              ("assistant-run-text-warning", TEXT_COPY_WARNING)):
        found = re.search(r'id="%s"[^>]*>(.*?)</p>' % element_id, html, re.S)
        assert found, element_id
        assert _text(found.group(1)) == words, element_id
    # Metadata only is the one choice checked in the markup (decision 1).
    metadata = re.search(r'<input[^>]*id="assistant-run-collect-metadata"[^>]*>', html).group(0)
    text = re.search(r'<input[^>]*id="assistant-run-collect-text"[^>]*>', html).group(0)
    assert " checked" in metadata and " checked" not in text
