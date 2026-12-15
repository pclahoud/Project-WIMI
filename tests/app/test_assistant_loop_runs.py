"""The loop run driver (#1102 Wave 1), with a fake provider and a fake pane.

Each question is its own turn on a fresh conversation; the run's record
(Wave 0's ``AssistantLoopsMixin``) is a real profile database, reached the
way the panel reaches it: a ``work(db)`` hop (here run directly, since no
Qt event loop runs). The model moves the pane itself with ``bank_click``;
the fake pane counts the presses.
"""
from __future__ import annotations

import asyncio
import json
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.assistant import loop_runs
from app.assistant.jobs import AssistantJobs
from app.assistant.loop_runs import LoopRunDriver, RunStore, parse_report, run_brief
from app.assistant.providers.base import CancelToken, Done, TextDelta, ToolCall
from database import MasterDatabase, UserDatabase
from tests.app._mcp_seed import seed_profile
from tests.app.test_assistant_jobs import FORBIDDEN, PKG, REPO, _closure

pytestmark = pytest.mark.unit

INSTRUCTION = "Log each question I got wrong with its subject."


# -- the fakes ------------------------------------------------------------------

class FakePane:
    """The question bank pane: a block of questions, and its Next control."""

    def __init__(self, questions=10):
        self.position = 1
        self.questions = questions
        self.presses = []

    def reply(self, name, arguments):
        if name == "bank_click":
            self.presses.append(arguments.get("target"))
            if arguments.get("target") == "Next" and self.position < self.questions:
                self.position += 1
            return {"ok": True, "action": "click", "host": "bank.example"}
        if name == "read_bank_page":
            return {"kind": "page", "host": "bank.example",
                    "text": f"Question {self.position} of {self.questions}"}
        return {"ok": True}


class FakeSession:
    """An MCP session whose tools are the fake pane's, plus a removal the
    server refuses inside a run (``mcp_tools.proposals``' reply shape)."""

    def __init__(self, pane, conversations):
        self.pane = pane
        self.conversations = conversations

    async def list_tools(self):
        tools = [SimpleNamespace(name=n, description="", inputSchema={"type": "object"})
                 for n in ("read_bank_page", "bank_click", "propose_subject_archive")]
        return SimpleNamespace(tools=tools)

    async def call_tool(self, name, arguments):
        if name == "propose_subject_archive":
            body, error = {"error": "Nothing was removed.", "code": "removal_refused"}, True
        else:
            body, error = self.pane.reply(name, arguments), False
        return SimpleNamespace(content=[SimpleNamespace(text=json.dumps(body))],
                               isError=error)


def opener(pane, conversations):
    @asynccontextmanager
    async def open_session(conversation):
        conversations.append(conversation)
        yield FakeSession(pane, conversations)
    return open_session


def click_next():
    return [ToolCall(id="c1", name="bank_click", arguments={"target": "Next"}), Done()]


def say(text):
    return [TextDelta(text), Done()]


def removal():
    return [ToolCall(id="r1", name="propose_subject_archive", arguments={"subject_id": 1}),
            Done()]


class ScriptedProvider:
    """Plays one list of events per model reply, in order, recording what it
    was sent each time. ``hang_at`` holds a reply open until cancelled."""
    kind, model = "local", "fake"

    def __init__(self, replies, hang_at=None):
        self.replies = list(replies)
        self.sent = []
        self.hang_at = hang_at
        self.calls = 0
        self.hanging = threading.Event()

    def stream(self, messages, tools, cancel, *, system=None):
        self.calls += 1
        self.sent.append([dict(m) for m in messages])
        hang = self.hang_at is not None and self.calls == self.hang_at
        events = [] if hang else (self.replies.pop(0) if self.replies else say("LOOP: next"))

        async def gen():
            if hang:
                self.hanging.set()
                await asyncio.sleep(3600)
            for event in events:
                yield event
        return gen()


def question(*replies):
    """The replies of one question: press Next, then report."""
    return list(replies)


# -- the profile ------------------------------------------------------------------

class Profile:
    def __init__(self, tmp_path):
        self.master = MasterDatabase(data_dir=tmp_path / "data", error_logger=None)
        seeded = seed_profile(self.master, "wren")
        self.session_id = seeded.session_id
        self.db = UserDatabase(seeded.db_path, seeded.user_id, "wren",
                               device_id=self.master.get_device_id())
        self.db.update_device_settings(browser_control_enabled=True)
        self.store = RunStore(lambda work, _timeout: work(self.db))

    def run(self, cap=3, pause=2, mode="metadata", started_by="panel"):
        return self.db.create_loop_run(INSTRUCTION, session_id=self.session_id,
                                       collect_mode=mode, question_cap=cap,
                                       pause_seconds=pause, started_by=started_by)["id"]

    def items(self, run_id):
        return [(i["ordinal"], i["status"], i["reason"])
                for i in self.db.list_loop_items(run_id)]

    def close(self):
        self.db.close()
        self.master.close()


@pytest.fixture
def profile(tmp_path):
    p = Profile(tmp_path)
    yield p
    p.close()


def drive(profile, run_id, provider, pane=None, *, step_cap=None, events=None):
    pane = pane or FakePane()
    conversations, sleeps = [], []
    events = events if events is not None else []

    async def sleep(seconds):
        sleeps.append(seconds)

    driver = LoopRunDriver(run_id, store=profile.store, provider=provider,
                           open_session=opener(pane, conversations), emit=events.append,
                           system="sys", step_cap=step_cap, sleep=sleep)
    end = asyncio.run(driver.run(CancelToken()))
    return SimpleNamespace(end=end, pane=pane, conversations=conversations,
                           sleeps=sleeps, events=events)


# -- the run ----------------------------------------------------------------------

def test_each_question_is_a_fresh_turn_and_the_run_stops_at_the_cap(profile):
    run_id = profile.run(cap=3, pause=2)
    provider = ScriptedProvider([click_next(), say("Logged.\nLOOP: next")] * 3)
    out = drive(profile, run_id, provider)
    assert out.end["status"] == "finished", out.end
    assert profile.items(run_id) == [(1, "done", None), (2, "done", None), (3, "done", None)]
    assert profile.db.get_loop_run(run_id)["status"] == "finished"
    # WIMI never pressed anything: the model did, once per question.
    assert out.pane.presses == ["Next"] * 3 and out.pane.position == 4
    # A fresh conversation per question, each starting from the one brief.
    assert len(out.conversations) == 3
    assert len({id(c) for c in out.conversations}) == 3
    firsts = [sent for sent in provider.sent if len(sent) == 1]
    assert len(firsts) == 3
    for n, sent in enumerate(firsts, start=1):
        assert sent[0]["role"] == "user"
        assert f"question {n} of at most 3" in sent[0]["text"]
        assert INSTRUCTION in sent[0]["text"]
    # The pause between pages: after every question but the last.
    assert out.sleeps == [2, 2]
    # Every question's conversation carries the run's scope.
    scope = out.conversations[0].loop_scope
    run = profile.db.get_loop_run(run_id)
    assert scope["batch_id"] == run["batch_id"] and scope["session_id"] == profile.session_id
    assert scope["collect_mode"] == "metadata"
    assert out.conversations[0].open_session() == profile.session_id


def test_the_model_saying_last_ends_the_run_early(profile):
    run_id = profile.run(cap=40)
    out = drive(profile, run_id, ScriptedProvider([say("Logged.\nLOOP: last")]))
    assert out.end["status"] == "finished"
    assert profile.items(run_id) == [(1, "done", None)]
    assert out.sleeps == []


def test_three_failed_questions_in_a_row_pause_the_run(profile):
    """Decision 7. A reply with no LOOP line is a failure (no_report)."""
    run_id = profile.run(cap=10)
    out = drive(profile, run_id, ScriptedProvider([say("I could not tell.")] * 3))
    assert out.end["status"] == "paused" and out.end["reason"] == "failures"
    assert profile.items(run_id) == [(n, "failed", "no_report") for n in (1, 2, 3)]
    run = profile.db.get_loop_run(run_id)
    assert run["status"] == "paused" and run["pause_reason"] == "failures"


def test_a_done_question_breaks_the_streak(profile):
    run_id = profile.run(cap=5)
    replies = [say("x")] * 2 + [say("LOOP: next")] + [say("x")] * 2
    out = drive(profile, run_id, ScriptedProvider(replies))
    assert out.end["status"] == "finished"
    assert [s for _, s, _ in profile.items(run_id)] == [
        "failed", "failed", "done", "failed", "failed"]


def test_a_refused_removal_is_a_skip_that_neither_counts_nor_breaks_the_streak(profile):
    """Decision 8: logged with the reason, and the run goes on."""
    run_id = profile.run(cap=10)
    replies = [say("LOOP: failed no page")] * 2 + [removal(), say("LOOP: next")] + [
        say("LOOP: failed again")]
    out = drive(profile, run_id, ScriptedProvider(replies))
    assert out.end["status"] == "paused" and out.end["reason"] == "failures"
    assert profile.items(run_id) == [
        (1, "failed", "model_failed"), (2, "failed", "model_failed"),
        (3, "skipped", "removal_refused"), (4, "failed", "model_failed")]
    notes = [i["note"] for i in profile.db.list_loop_items(run_id)]
    assert notes[0] == "no page"
    ended = [e for e in out.events if e["kind"] == "loop_question_ended"]
    assert [e["status"] for e in ended] == ["failed", "failed", "skipped", "failed"]


def test_the_step_limit_applies_to_each_question(profile):
    """Decision 9: a question that uses its steps fails (no Continue) and the
    next question gets the whole limit again."""
    run_id = profile.run(cap=2)
    provider = ScriptedProvider([click_next()] * 4)
    out = drive(profile, run_id, provider, step_cap=2)
    assert profile.items(run_id) == [(1, "failed", "step_cap"), (2, "failed", "step_cap")]
    assert provider.calls == 4
    assert out.end["status"] == "finished"
    assert not [e for e in out.events if e.get("kind") == "turn_end"]


def test_a_stuck_question_fails_and_the_run_goes_on(profile):
    run_id = profile.run(cap=2)
    same = [ToolCall(id="s", name="read_bank_page", arguments={}), Done()]
    replies = [same] * 5 + [say("LOOP: next")]
    drive(profile, run_id, ScriptedProvider(replies))
    assert profile.items(run_id) == [(1, "failed", "stuck"), (2, "done", None)]


def test_a_provider_failure_fails_the_question(profile):
    from app.assistant.providers.base import Failure
    run_id = profile.run(cap=1)
    drive(profile, run_id, ScriptedProvider([[Failure("network", "No network.")]]))
    [(ordinal, status, reason)] = profile.items(run_id)
    assert (status, reason) == ("failed", "network")


def test_a_question_whose_session_will_not_open_fails_and_the_run_pauses(profile):
    """Never left running with no driver: three such failures pause it."""
    run_id = profile.run(cap=10)

    @asynccontextmanager
    async def broken(_conversation):
        raise RuntimeError("no server")
        yield  # pragma: no cover

    driver = LoopRunDriver(run_id, store=profile.store, provider=ScriptedProvider([]),
                           open_session=broken, emit=lambda e: None,
                           sleep=lambda s: asyncio.sleep(0))
    end = asyncio.run(driver.run(CancelToken()))
    assert end["status"] == "paused" and end["reason"] == "failures"
    assert profile.items(run_id) == [(n, "failed", "internal") for n in (1, 2, 3)]


# -- start, batch, defaults ---------------------------------------------------------

def test_starting_opens_one_titled_batch_and_remembers_the_numbers(profile):
    """Decision 5: the cap and the pause a run started with are what the next
    run's fields start with. Decision 4: one batch, titled after the run."""
    run_id = profile.run(cap=7, pause=5)
    assert profile.db.get_loop_question_cap() == 40
    drive(profile, run_id, ScriptedProvider([say("LOOP: last")]))
    run = profile.db.get_loop_run(run_id)
    batch = profile.db.get_assistant_batch(run["batch_id"])
    assert batch["title"] == "Run over a session: " + INSTRUCTION
    assert batch["origin_kind"] == "panel"
    assert profile.db.get_loop_question_cap() == 7
    assert profile.db.get_loop_pause_seconds() == 5


def test_an_outside_clients_run_is_labelled_with_the_client(profile):
    run_id = profile.run(started_by="Claude Desktop")
    drive(profile, run_id, ScriptedProvider([say("LOOP: last")]))
    batch = profile.db.get_assistant_batch(profile.db.get_loop_run(run_id)["batch_id"])
    assert (batch["origin_kind"], batch["origin_client"]) == ("mcp", "Claude Desktop")


def test_the_collect_choice_decides_what_the_brief_permits(profile):
    """Decision 1: per run, and metadata only says not to copy text."""
    meta = profile.db.get_loop_run(profile.run(mode="metadata"))
    text = profile.db.get_loop_run(profile.run(mode="with_text"))
    assert "Do not copy the question's text" in run_brief(meta, 1)
    assert "Do not copy" not in run_brief(text, 1)
    assert "question's text and its explanation" in run_brief(text, 1)
    assert f"review_session_id {profile.session_id}" in run_brief(meta, 1)


def test_a_run_will_not_start_with_browser_control_off(profile):
    run_id = profile.run()
    profile.db.update_device_settings(browser_control_enabled=False)
    provider = ScriptedProvider([])
    out = drive(profile, run_id, provider)
    assert out.end["status"] == "refused" and out.end["reason"] == "control_off"
    assert "Control the bank page" in out.end["message"]
    assert provider.calls == 0
    run = profile.db.get_loop_run(run_id)
    assert run["status"] == "waiting" and run["batch_id"] is None


def test_browser_control_turned_off_pauses_the_run_before_the_next_question(profile):
    run_id = profile.run(cap=5)
    db = profile.db

    class OffAfterOne(ScriptedProvider):
        def stream(self, messages, tools, cancel, *, system=None):
            db.update_device_settings(browser_control_enabled=False)
            return super().stream(messages, tools, cancel, system=system)

    out = drive(profile, run_id, OffAfterOne([say("LOOP: next")]))
    assert out.end["status"] == "paused" and out.end["reason"] == "control_off"
    assert profile.items(run_id) == [(1, "done", None)]


def test_undoing_the_runs_batch_pauses_it(profile):
    run_id = profile.run(cap=5)
    db = profile.db

    class UndoAfterOne(ScriptedProvider):
        def stream(self, messages, tools, cancel, *, system=None):
            run = db.get_loop_run(run_id)
            with db.transaction():
                db.execute("UPDATE assistant_batches SET undone_at = CURRENT_TIMESTAMP"
                           " WHERE id = ?", (run["batch_id"],))
            return super().stream(messages, tools, cancel, system=system)

    out = drive(profile, run_id, UndoAfterOne([say("LOOP: next")]))
    assert out.end["status"] == "paused" and out.end["reason"] == "undone"


def test_a_deleted_batch_pauses_the_run_and_resume_is_refused_plainly(profile):
    """m059: deleting the batch leaves the run with no batch (ON DELETE SET
    NULL). The run pauses, and Resume says why rather than crashing or
    carrying on into a second batch."""
    run_id = profile.run(cap=5)
    db = profile.db

    class DeleteAfterOne(ScriptedProvider):
        def stream(self, messages, tools, cancel, *, system=None):
            run = db.get_loop_run(run_id)
            if run["batch_id"] is not None:
                with db.transaction():
                    db.execute("DELETE FROM assistant_batches WHERE id = ?",
                               (run["batch_id"],))
            return super().stream(messages, tools, cancel, system=system)

    out = drive(profile, run_id, DeleteAfterOne([say("LOOP: next")]))
    assert out.end["status"] == "paused" and out.end["reason"] == "batch_deleted"
    run = db.get_loop_run(run_id)
    assert run["batch_id"] is None and run["status"] == "paused"
    again = drive(profile, run_id, ScriptedProvider([]))
    assert again.end["status"] == "refused" and again.end["reason"] == "batch_deleted"
    assert "Start a new run" in again.end["message"]
    assert db.count_assistant_batches() == 0


def test_a_finished_run_cannot_start_again(profile):
    run_id = profile.run(cap=1)
    drive(profile, run_id, ScriptedProvider([say("LOOP: next")]))
    out = drive(profile, run_id, ScriptedProvider([]))
    assert out.end["status"] == "refused" and out.end["reason"] == "not_startable"


# -- Stop and Resume, on the jobs thread ----------------------------------------------

def _driver(profile, run_id, provider, pane, events):
    return LoopRunDriver(run_id, store=profile.store, provider=provider,
                         open_session=opener(pane, []), emit=lambda e: None,
                         system="sys", sleep=lambda s: asyncio.sleep(0))


def test_stop_pauses_the_run_and_resume_redoes_the_question(profile):
    run_id = profile.run(cap=2)
    pane = FakePane()
    events = []
    jobs = AssistantJobs(lambda c: None, events.append)
    try:
        hanging = ScriptedProvider([], hang_at=1)
        assert jobs.run_loop(_driver(profile, run_id, hanging, pane, events))["ok"]
        assert hanging.hanging.wait(5)
        # The panel is busy while a run goes on.
        assert jobs.send("hello", ScriptedProvider([]))["code"] == "busy"
        assert jobs.cancel() is True
        assert jobs.wait(5)
        ended = [e for e in events if e["kind"] == "loop_run_ended"]
        assert ended and ended[-1]["status"] == "paused"
        assert ended[-1]["reason"] == "stop_pressed" and "job_id" in ended[-1]
        run = profile.db.get_loop_run(run_id)
        assert run["status"] == "paused" and run["pause_reason"] == "stop_pressed"
        # The question under way is left pending, to be redone.
        assert profile.items(run_id) == [(1, "pending", None)]

        good = ScriptedProvider([say("LOOP: next"), say("LOOP: next")])
        assert jobs.run_loop(_driver(profile, run_id, good, pane, events))["ok"]
        assert jobs.wait(5)
        assert profile.items(run_id) == [(1, "done", None), (2, "done", None)]
        assert profile.db.get_loop_run(run_id)["status"] == "finished"
        # Resume used the same batch.
        assert profile.db.count_assistant_batches() == 1
    finally:
        jobs.shutdown()


def test_a_run_paused_from_outside_keeps_its_reason(profile):
    """Wave 2's pane touch pauses the run on the GUI thread, then stops the
    jobs; the driver must not overwrite why."""
    run_id = profile.run(cap=3)
    events = []
    jobs = AssistantJobs(lambda c: None, events.append)
    try:
        hanging = ScriptedProvider([], hang_at=1)
        jobs.run_loop(_driver(profile, run_id, hanging, FakePane(), events))
        assert hanging.hanging.wait(5)
        profile.db.set_loop_run_status(run_id, "paused", pause_reason="pane_touched")
        jobs.cancel()
        assert jobs.wait(5)
        run = profile.db.get_loop_run(run_id)
        assert run["pause_reason"] == "pane_touched"
        assert [e for e in events if e["kind"] == "loop_run_ended"][-1]["reason"] == "pane_touched"
    finally:
        jobs.shutdown()


def test_stop_during_the_pause_between_pages_pauses_the_run(profile):
    run_id = profile.run(cap=3, pause=30)
    events = []
    slept = threading.Event()

    async def long_sleep(seconds):
        slept.set()
        await asyncio.sleep(3600)

    driver = LoopRunDriver(run_id, store=profile.store,
                           provider=ScriptedProvider([say("LOOP: next")]),
                           open_session=opener(FakePane(), []), emit=lambda e: None,
                           sleep=long_sleep)
    jobs = AssistantJobs(lambda c: None, events.append)
    try:
        jobs.run_loop(driver)
        assert slept.wait(5)
        jobs.cancel()
        assert jobs.wait(5)
        assert profile.db.get_loop_run(run_id)["status"] == "paused"
        assert profile.items(run_id) == [(1, "done", None)]
    finally:
        jobs.shutdown()


# -- the report line and the module's boundaries ----------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("Logged it.\nLOOP: next", ("next", "")),
    ("LOOP: last", ("last", "")),
    ("loop: Failed - the page did not load", ("failed", "the page did not load")),
    ("LOOP: next\nthen\nLOOP: failed no Next button", ("failed", "no Next button")),
    ("I am done.", (None, "")),
    ("The LOOP: next idea", (None, "")),
])
def test_the_report_line(text, expected):
    assert parse_report(text) == expected


def test_the_driver_imports_neither_qt_nor_database():
    modules, absolute = _closure(PKG / "loop_runs.py")
    assert PKG / "loop.py" in modules
    bad = {name: str(where.relative_to(REPO)) for name, where in absolute.items()
           if name.split(".")[0] in FORBIDDEN}
    assert not bad, bad


def test_the_drivers_numbers_match_the_server_and_the_record():
    from database.domains.assistant_loops import FAILURES_TO_PAUSE
    from mcp_tools.proposals import REMOVAL_REFUSED_CODE
    assert loop_runs.FAILURES_TO_PAUSE == FAILURES_TO_PAUSE
    assert loop_runs.REMOVAL_REFUSED == REMOVAL_REFUSED_CODE


# -- owner's answers after Wave 1 (#1102) ------------------------------------------

class UnansweredClickSession(FakeSession):
    """A click whose label looks irreversible waited its 60 s for Allow and
    got no answer: the reply ``mcp_tools.bank_browser._confirm`` gives."""

    async def call_tool(self, name, arguments):
        if name == "bank_click" and arguments.get("target") == "End Block":
            body = {"error": "The student did not answer within a minute, so WIMI "
                             "did not press it.", "code": "not_answered"}
            return SimpleNamespace(content=[SimpleNamespace(text=json.dumps(body))],
                                   isError=True)
        return await super().call_tool(name, arguments)


def _unanswered_opener(pane):
    @asynccontextmanager
    async def open_session(conversation):
        yield UnansweredClickSession(pane, [])
    return open_session


def end_block():
    return [ToolCall(id="e", name="bank_click", arguments={"target": "End Block"}), Done()]


def test_an_unanswered_click_clicks_nothing_and_fails_the_question(profile):
    """Owner: keep the 60 s Allow; with no answer nothing is clicked AND the
    question counts as failed, toward the three-in-a-row pause, even when
    the model then reports the question finished."""
    run_id = profile.run(cap=10)
    pane = FakePane()
    replies = [end_block(), say("Done anyway.\nLOOP: next")] * 3
    driver = LoopRunDriver(run_id, store=profile.store, provider=ScriptedProvider(replies),
                           open_session=_unanswered_opener(pane), emit=lambda e: None,
                           sleep=lambda s: asyncio.sleep(0))
    end = asyncio.run(driver.run(CancelToken()))
    assert pane.presses == [], "nothing was clicked"
    assert profile.items(run_id) == [(n, "failed", "click_not_answered") for n in (1, 2, 3)]
    assert end["status"] == "paused" and end["reason"] == "failures"


def test_the_unanswered_click_code_is_the_one_the_pane_tool_gives():
    from mcp_tools import bank_browser

    class NoAnswer:
        def request(self, **_kwargs):
            return "timeout"

    access = SimpleNamespace(confirmations=NoAnswer(), is_outside=False)
    with pytest.raises(bank_browser._Refused) as exc:
        asyncio.run(bank_browser._confirm(access, action="click", label="End Block",
                                          host="bank.example"))
    assert exc.value.code == loop_runs.CLICK_NOT_ANSWERED
