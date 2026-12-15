"""The Claude plan engine (#1193 Wave 3), end to end with a scripted SDK.

Nothing here starts a ``claude`` program or contacts Anthropic: the SDK is
:class:`app.assistant.engines.claude_scripted.ScriptedSdk`, which plays a
script and calls the tools on **WIMI's real panel server** through the hooks
the engine registers, as the measured engine does (Wave 0 item 2). The
panel, its server context, the jobs thread, the GUI-thread hops and the
database are all real (``tests.app.test_assistant_panel.World``).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

import pytest

from app.assistant.conversation import TRIMMED_READS_NOTE, Conversation
from app.assistant.engine_signin import EngineLaunch
from app.assistant.engines.claude_plan import (
    CARRY_NOTE, CONTINUE_PROMPT, LATEST_PART_NOTE, TOOL_PREFIX, ClaudeOneShot,
    ClaudePlanEngine, engine_prompt, options_kwargs, recall_session, remember_session,
)
from app.assistant.engines.claude_scripted import ScriptedSdk
from app.assistant.loop_runs import LoopRunDriver
from app.assistant.providers.base import CancelToken
from app.bridge_domains.assistant_engines import scripted_claude_engine
from tests.app._engine_fakes import FAKE_TOKEN
from tests.app.test_assistant_panel import NOTE, World

pytestmark = pytest.mark.unit


def _with_token(world):
    """The scripted launch, carrying a token-shaped fake in its env so the
    sweep below has something to look for."""
    real = world.bridge._claude_engine_test["launch"]

    def launch(model=None):
        out = real(model)
        out.env["CLAUDE_CODE_OAUTH_TOKEN"] = FAKE_TOKEN
        return out
    world.bridge._claude_engine_test["launch"] = launch


def claude_world(tmp_path, script, **kwargs):
    w = World(tmp_path, **kwargs)
    w.bridge._claude_engine_test = scripted_claude_engine(script, w.data)
    _with_token(w)
    chosen = json.loads(w.bridge.chooseAssistantPlan("claude_plan", ""))
    assert chosen["success"], chosen
    w.sdk = w.bridge._claude_engine_test["sdk"]
    w.dialogs = []
    w.bridge._open_removal_dialog = w.dialogs.append
    return w


@pytest.fixture
def make(tmp_path):
    made = []

    def build(script, **kwargs):
        w = claude_world(tmp_path / f"w{len(made)}", script, **kwargs)
        made.append(w)
        return w
    yield build
    for w in made:
        w.close()


def say(w, text):
    """Send, and hand the turn's end to the panel as Qt's queued signal
    would (no Qt event loop runs here), so it is saved and Continue known."""
    end = w.send(text)
    w.panel._deliver(json.dumps(end))
    return end


def tools_of(wire):
    return [c["name"] for m in wire if m["role"] == "assistant" for c in m["tool_calls"]]


# -- the options -----------------------------------------------------------------

def _launch(**env):
    return EngineLaunch("claude", "/x/claude", {"CLAUDE_CONFIG_DIR": "/cfg", **env}, "/cfg",
                        "/work", "claude-sonnet-5-5", "profile",
                        {"cli_path": "/x/claude", "cwd": "/work", "tools": [],
                         "setting_sources": [], "strict_mcp_config": True,
                         "model": "claude-sonnet-5-5"})


def test_the_options_keep_everything_but_wimis_tools_out():
    """Q4 and Wave 0 item 11: no built-in tool (so no WebSearch or WebFetch),
    none of the student's own settings or servers, only WIMI's server, only
    its tools allowed, nothing asked in a terminal, the step limit as
    max_turns, and the sign-in in the child's environment only."""
    server = object()
    kw = options_kwargs(_launch(CLAUDE_CODE_OAUTH_TOKEN=FAKE_TOKEN), server=server,
                        system="sys", step_cap=7, reasoning_effort="medium")
    assert kw["tools"] == [] and kw["setting_sources"] == []
    assert kw["strict_mcp_config"] is True
    assert kw["mcp_servers"] == {"wimi": {"type": "sdk", "name": "wimi", "instance": server}}
    assert kw["allowed_tools"] == ["mcp__wimi"]
    assert not any("Web" in t for t in kw["allowed_tools"] + kw["tools"])
    assert kw["permission_mode"] == "dontAsk"
    assert kw["max_turns"] == 7 and kw["system_prompt"] == "sys"
    assert kw["include_partial_messages"] is True
    assert kw["cli_path"] == "/x/claude" and kw["cwd"] == "/work"
    assert kw["model"] == "claude-sonnet-5-5" and kw["effort"] == "medium"
    assert kw["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == FAKE_TOKEN
    # The SDK merges env over WIMI's own: a key there must not reach the engine.
    assert kw["env"]["ANTHROPIC_API_KEY"] == "" and kw["env"]["ANTHROPIC_AUTH_TOKEN"] == ""
    assert FAKE_TOKEN not in json.dumps({k: v for k, v in kw.items()
                                         if k not in ("env", "mcp_servers")})
    off = options_kwargs(_launch(), server=server, system="", step_cap=3,
                         reasoning_effort="none")
    assert off["thinking"] == {"type": "disabled"} and "effort" not in off
    assert off["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == ""  # the student's own file decides
    assert "effort" not in options_kwargs(_launch(), server=server, system="", step_cap=3)


def test_the_options_are_the_real_sdks_when_it_is_installed():
    sdk = pytest.importorskip("claude_agent_sdk")
    kw = options_kwargs(_launch(), server=object(), system="s", step_cap=2,
                        reasoning_effort="high", resume="abc")
    options = sdk.ClaudeAgentOptions(**kw)
    assert options.tools == [] and options.max_turns == 2 and options.resume == "abc"


def test_the_engine_is_not_told_that_page_reads_are_trimmed():
    """R6, Q8: the plan engine keeps its own context, so the sentence about
    older page reads coming back as one line is not said to it."""
    from app.assistant.client import panel_system_prompt
    full = panel_system_prompt(instructions="INSTRUCTIONS")
    assert TRIMMED_READS_NOTE in full
    told = engine_prompt(full)
    assert TRIMMED_READS_NOTE not in told
    assert told.replace(" ", "") == full.replace(TRIMMED_READS_NOTE, "").replace(" ", "")


# -- a turn through the panel ---------------------------------------------------

def test_a_change_is_made_through_the_engine_and_recorded_in_wimis_conversation(make, caplog):
    caplog.set_level(logging.DEBUG)
    w = make([[{"text": "Adding it.", "tools": [["propose_note", {"content_html": NOTE}]]},
               {"text": "I added the note; you can undo it."}]])
    assert json.loads(w.panel.getPanelState())["data"]["ready"] is True
    end = w.send("Make a note that preload is the stretch before it contracts.")
    assert end["state"] == "done", end
    assert [(p["op"], p["status"]) for p in w.proposals()] == [("note.create", "applied")]
    assert w.batches()[0]["origin_kind"] == "panel"
    # WIMI's own record: names without the prefix, every call answered.
    wire = w.panel.jobs.conversation.wire()
    assert [m["role"] for m in wire] == ["user", "assistant", "tool", "assistant"]
    assert tools_of(wire) == ["propose_note"]
    assert wire[2]["name"] == "propose_note" and '"applied"' in wire[2]["content"]
    assert wire[3]["text"] == "I added the note; you can undo it."
    kinds = [e["kind"] for e in w.events]
    assert "tool_started" in kinds and "tool_finished" in kinds
    started = [e for e in w.events if e["kind"] == "tool_started"][0]
    assert started["name"] == "propose_note" and not started["name"].startswith(TOOL_PREFIX)
    finished = [e for e in w.events if e["kind"] == "tool_finished"][0]
    assert finished["status"] == "applied"
    text = "".join(e["text"] for e in w.events if e["kind"] == "text")
    assert text == "Adding it.I added the note; you can undo it."  # streamed once, not twice
    # The engine was handed WIMI's real server, and the prompt WIMI typed.
    seen = w.sdk.options_seen[0]
    assert seen["mcp_servers"]["wimi"]["instance"].name == "wimi-db"
    assert w.sdk.queries[0]["prompt"].startswith("Make a note")
    # The token: in the child's environment, and nowhere WIMI shows or logs.
    assert seen["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == FAKE_TOKEN
    assert FAKE_TOKEN not in json.dumps(w.events) + caplog.text + json.dumps(wire)
    assert FAKE_TOKEN not in json.dumps([dict(r) for r in w.user_db.fetchall(
        "SELECT messages_json FROM assistant_conversations")])


def test_one_client_serves_the_whole_conversation_and_new_closes_it(make):
    w = make([[{"text": "One."}], [{"text": "Two."}]])
    w.send("First.")
    w.send("Second.")
    assert len(w.sdk.clients) == 1
    assert [q["prompt"] for q in w.sdk.queries] == ["First.", "Second."]
    client = w.sdk.clients[0]
    assert not client.closed
    w.panel.clearConversation()
    assert w.pump(lambda: client.closed, 10), "New did not close the client"


def test_an_explanation_the_student_never_typed_is_refused(make):
    w = make([[{"tools": [["propose_entry", {
        "review_session_id": None, "user_answer": "A", "correct_answer": "B",
        "explanation": "Words the model made up."}]]}, {"text": "Refused."}]])
    w.sdk.script[0][0]["tools"][0][1]["review_session_id"] = w.profile.session_id
    w.send("Add an entry for question 12, I picked A and it was B.")
    finished = [e for e in w.events if e["kind"] == "tool_finished"][0]
    assert finished["ok"] is False and finished["code"] == "not_the_students_words"
    assert w.proposals() == []


def test_a_memory_is_saved_on_the_gui_thread(make):
    w = make([[{"tools": [["remember", {"scope": "general",
                                        "text": "The student wants short answers."}]]},
               {"text": "I will keep it short."}]])
    end = w.send("Keep your answers short from now on.")
    assert end["state"] == "done", end
    rows = w.user_db.list_assistant_memories()
    assert [(r["scope"], r["text"]) for r in rows] == [
        ("general", "The student wants short answers.")]


@pytest.fixture
def test_ops():
    from database.proposal_test_ops import register_test_ops, unregister_test_ops
    register_test_ops()
    yield
    unregister_test_ops()


def _node(w):
    return w.user_db.fetchone("SELECT id FROM subject_nodes ORDER BY id LIMIT 1")["id"]


def test_a_removal_asks_first_and_waits_for_the_answer(make, test_ops):
    w = make([[{"tools": [["propose_test_operation",
                           {"op": "test.archive_subject", "payload": {"node_id": 0}}]]},
               {"text": "You accepted it."}]])
    node = _node(w)
    w.sdk.script[0][0]["tools"][0][1]["payload"]["node_id"] = node
    assert json.loads(w.panel.send("Archive it."))["success"]
    waits = w.bridge._proposal_waits()
    assert w.pump(lambda: bool(waits.waiting()), 20), w.panel.jobs.conversation.wire()
    assert w.dialogs and w.panel.jobs.busy
    [row] = w.proposals()
    accepted = json.loads(w.bridge.acceptProposals(json.dumps(
        {"ids": [row["id"]], "surface": "asked"})))
    assert accepted["success"], accepted
    assert w.pump(lambda: w.panel.jobs.wait(0), 20)
    assert w.turn_end()["state"] == "done"
    assert w.proposals()[0]["status"] == "applied"
    finished = [e for e in w.events if e["kind"] == "tool_finished"][0]
    assert finished["asked_first"] is True and finished["status"] == "applied"


def test_stop_during_a_waiting_removal_interrupts_the_engine(make, test_ops):
    w = make([[{"tools": [["propose_test_operation",
                           {"op": "test.archive_subject", "payload": {"node_id": 0}}]]},
               {"text": "Stopped."}],
              [{"text": "Fresh answer."}]])
    node = _node(w)
    w.sdk.script[0][0]["tools"][0][1]["payload"]["node_id"] = node
    assert json.loads(w.panel.send("Archive it."))["success"]
    waits = w.bridge._proposal_waits()
    assert w.pump(lambda: bool(waits.waiting()), 20)
    assert json.loads(w.panel.cancel())["data"]["stopped"] is True
    assert w.pump(lambda: w.panel.jobs.wait(0), 20)
    assert w.turn_end()["state"] == "cancelled"
    assert waits.waiting() == []
    assert [p["status"] for p in w.proposals()] == ["pending"]
    assert w.user_db.fetchone("SELECT status FROM subject_nodes WHERE id = ?",
                              (node,))["status"] == "active"
    wire = w.panel.jobs.conversation.wire()
    calls = [c["id"] for m in wire if m["role"] == "assistant" for c in m["tool_calls"]]
    assert calls == [m["tool_call_id"] for m in wire if m["role"] == "tool"]
    # The next message goes to the engine cleanly, not to the stopped turn's tail.
    end = w.send("Something else.")
    assert end["state"] == "done", end
    assert w.panel.jobs.conversation.wire()[-1]["text"] == "Fresh answer."


def test_the_step_limit_ends_the_turn_and_continue_carries_on(make):
    replies = [{"tools": [["get_current_profile", {}]]}] * 3
    w = make([replies, [{"text": "Done now."}]], step_cap=2)
    end = say(w, "Keep looking.")
    assert end["state"] == "step_cap", end
    assert "2 steps" in end["message"]
    assert w.sdk.options_seen[0]["max_turns"] == 2
    assert json.loads(w.panel.getPanelState())["data"]["can_continue"] is True
    before = w.panel.jobs.conversation.student_messages()
    assert json.loads(w.panel.continueTurn())["success"]
    assert w.pump(lambda: w.panel.jobs.wait(0), 20)
    assert w.turn_end()["state"] == "done"
    assert w.sdk.queries[-1]["prompt"] == CONTINUE_PROMPT
    assert len(w.sdk.clients) == 1  # the same engine session
    assert w.panel.jobs.conversation.student_messages() == before  # decision 14


def test_a_repeated_step_is_noted_then_ends_the_turn_stuck(make):
    w = make([[{"tools": [["get_current_profile", {}]]}] * 8])
    end = w.send("Look it up.")
    assert end["state"] == "stuck", end
    results = [m["content"] for m in w.panel.jobs.conversation.wire() if m["role"] == "tool"]
    assert len(results) == 5
    assert "wimi_note" in results[2] and "wimi_note" not in results[1]
    assert len(w.sdk.tool_calls) == 5  # the hook ended it; nothing more ran


def test_a_usage_limit_is_a_sentence_and_takes_the_message_back(make):
    w = make([[{"rate_limit": {"status": "rejected"},
                "result": {"is_error": True, "api_error_status": 429}}]])
    end = w.send("Hello.")
    assert end["state"] == "failed" and end["code"] == "usage_limit", end
    assert "usage limit" in end["message"]
    assert end.get("unsent") == "Hello."


def test_a_signed_out_sign_in_names_the_control(make):
    w = make([[{"text": "", "error": "authentication_failed",
                "result": {"is_error": True, "api_error_status": 401,
                           "result": "Not logged in · Please run /login"}}]])
    end = w.send("Hello.")
    assert end["code"] == "not_signed_in" and "Settings" in end["message"], end


def test_a_model_the_plan_refuses_shows_claudes_own_words(make):
    words = "There's an issue with the selected model (nope). It may not exist."
    w = make([[{"result": {"is_error": True, "api_error_status": 404, "result": words}}]])
    end = w.send("Hello.")
    assert end["code"] == "model_refused"
    assert end["message"].startswith(words) and "Settings" in end["message"]


# -- reopening (Q7, N3) -------------------------------------------------------------

def _saved(w, messages):
    stored = w.user_db.save_assistant_conversation(None, messages=messages,
                                                   provider="claude_plan", model=None)
    return stored


HISTORY = [{"role": "user", "text": "What is preload?"},
           {"role": "assistant", "text": "The stretch before contraction.", "tool_calls": []}]


def test_a_reopened_conversation_with_no_engine_session_carries_on_with_the_transcript(make):
    w = make([[{"text": "Afterload is the pressure."}]])
    stored = _saved(w, HISTORY)
    assert json.loads(w.panel.openConversation(stored))["success"]
    end = w.send("And afterload?")
    assert end["state"] == "done", end
    prompt = w.sdk.queries[0]["prompt"]
    assert prompt.startswith(CARRY_NOTE)
    assert "Student: What is preload?" in prompt and "WIMI: The stretch" in prompt
    assert prompt.endswith("And afterload?")
    assert "resume" not in w.sdk.options_seen[0]
    # The student's words are still only what they typed.
    assert w.panel.jobs.conversation.student_messages() == ["What is preload?", "And afterload?"]


def test_a_reopened_conversation_resumes_its_engine_session_when_it_is_here(make):
    w = make([[{"text": "First answer."}], [{"text": "Resumed."}]])
    say(w, "Start.")
    stored = w.panel.jobs.conversation.stored_id
    session = w.panel.jobs.conversation.engine_session["session"]
    folder = w.panel._engine_folder(w.user_db)
    assert recall_session(folder, stored)["session"] == session
    # The engine keeps its transcript in its config folder.
    config = Path(w.sdk.options_seen[0]["env"]["CLAUDE_CONFIG_DIR"])
    (config / "projects" / "work").mkdir(parents=True)
    (config / "projects" / "work" / f"{session}.jsonl").write_text("{}")
    w.panel.clearConversation()
    assert json.loads(w.panel.openConversation(stored))["success"]
    w.send("Carry on.")
    assert w.sdk.options_seen[-1]["resume"] == session
    assert w.sdk.queries[-1]["prompt"] == "Carry on."


def test_a_too_long_reopened_conversation_asks_before_anything_is_sent(make, monkeypatch):
    from app.assistant.engines import claude_plan
    monkeypatch.setattr(claude_plan, "TRANSCRIPT_LIMIT_CHARS", 200)
    messages = []
    for n in range(10):
        messages += [{"role": "user", "text": f"Question {n} " + "x" * 30},
                     {"role": "assistant", "text": f"Answer {n}", "tool_calls": []}]
    w = make([[{"text": "Latest part answered."}], [{"text": "Fresh."}]])
    stored = _saved(w, messages)
    assert json.loads(w.panel.openConversation(stored))["success"]
    reply = json.loads(w.panel.send("Go on."))
    assert reply["success"] is False and reply["data"]["code"] == "long_conversation"
    assert "Send the latest part" in reply["error"] and "start fresh" in reply["error"]
    assert w.sdk.queries == []  # nothing sent
    # Send the latest part: the newest turns, under the note.
    assert json.loads(w.panel.chooseLongConversation("latest"))["success"]
    say(w, "Go on.")
    prompt = w.sdk.queries[0]["prompt"]
    assert prompt.startswith(LATEST_PART_NOTE)
    assert "Question 9" in prompt and "Question 0 " not in prompt
    assert prompt.endswith("Go on.")
    # Start fresh: a new conversation; the old one stays saved.
    stored_again = w.panel.jobs.conversation.stored_id
    w.panel.clearConversation()
    assert json.loads(w.panel.openConversation(stored_again))["success"]
    reply = json.loads(w.panel.send("Again."))
    assert reply["data"]["code"] == "long_conversation"
    assert json.loads(w.panel.chooseLongConversation("fresh"))["success"]
    assert len(w.panel.jobs.conversation) == 0
    w.send("Again.")
    assert w.sdk.queries[-1]["prompt"] == "Again."
    assert w.user_db.get_assistant_conversation(stored_again) is not None


# -- loop runs (#1102) --------------------------------------------------------------

class _Profile:
    def __init__(self, tmp_path):
        from app.assistant.loop_runs import RunStore
        from database import MasterDatabase, UserDatabase
        from tests.app._mcp_seed import seed_profile
        self.master = MasterDatabase(data_dir=tmp_path / "data", error_logger=None)
        seeded = seed_profile(self.master, "wren")
        self.db = UserDatabase(seeded.db_path, seeded.user_id, "wren",
                               device_id=self.master.get_device_id())
        self.db.update_device_settings(browser_control_enabled=True)
        self.store = RunStore(lambda work, _timeout: work(self.db))
        self.run_id = self.db.create_loop_run(
            "Log each question.", session_id=seeded.session_id, collect_mode="metadata",
            question_cap=3, pause_seconds=1, started_by="panel")["id"]

    def items(self):
        return [(i["ordinal"], i["status"], i["reason"])
                for i in self.db.list_loop_items(self.run_id)]

    def close(self):
        self.db.close()
        self.master.close()


def _drive(profile, sdk):
    from mcp.server.lowlevel import Server

    async def sleep(_seconds):
        pass
    engine = ClaudePlanEngine(_launch(), server_for=lambda _c: Server("wimi"), sdk=sdk)
    events = []
    driver = LoopRunDriver(profile.run_id, store=profile.store, engine=engine,
                           open_session=None, emit=events.append, system="sys",
                           step_cap=5, sleep=sleep)
    return asyncio.run(driver.run(CancelToken())), events


def test_a_loop_run_of_three_questions_uses_a_fresh_client_each(tmp_path):
    p = _Profile(tmp_path)
    try:
        sdk = ScriptedSdk([[{"text": "Logged.\nLOOP: next"}]] * 3)
        end, _events = _drive(p, sdk)
        assert end["status"] == "finished", end
        assert p.items() == [(1, "done", None), (2, "done", None), (3, "done", None)]
        assert len(sdk.clients) == 3 and all(c.closed for c in sdk.clients)
        assert all("question" in q["prompt"] for q in sdk.queries)
    finally:
        p.close()


def test_a_usage_limit_in_question_two_pauses_the_run_at_once(tmp_path):
    """Q6: paused with usage_limit, the question left pending for Resume, and
    the failure streak untouched."""
    p = _Profile(tmp_path)
    try:
        sdk = ScriptedSdk([[{"text": "LOOP: next"}],
                           [{"result": {"is_error": True, "api_error_status": 429}}],
                           [{"text": "never"}]])
        end, _events = _drive(p, sdk)
        assert end["status"] == "paused" and end["reason"] == "usage_limit", end
        assert "usage limit" in end["message"]
        assert p.items() == [(1, "done", None), (2, "pending", None)]
        run = p.db.get_loop_run(p.run_id)
        assert run["status"] == "paused" and run["pause_reason"] == "usage_limit"
        assert p.db.consecutive_loop_failures(p.run_id) == 0
        assert len(sdk.queries) == 2
    finally:
        p.close()


# -- Find related topics (owner, #1193 comment 16166) --------------------------------

def test_the_one_shot_job_returns_the_report_tools_calls():
    from app.assistant.relations import REPORT_TOOL, TOOL_NAME
    args = {"relations": [{"from_subject_id": 1, "to_subject_id": 2,
                           "relation_type_id": None, "reason": "A leads to B."}]}
    sdk = ScriptedSdk([[{"tools": [[TOOL_NAME, args]]}, {"text": "never reached"}]])
    shot = ClaudeOneShot(_launch(), sdk=sdk)

    async def collect():
        return [e async for e in shot.stream([{"role": "user", "text": "explain"}],
                                             [REPORT_TOOL], CancelToken(), system="sys")]
    events = asyncio.run(collect())
    assert [type(e).__name__ for e in events] == ["ToolCall", "Done"]
    assert events[0].name == TOOL_NAME and events[0].arguments == args
    seen = sdk.options_seen[0]
    assert seen["tools"] == [] and seen["max_turns"] == 2
    assert seen["mcp_servers"]["wimi"]["instance"].name == "wimi"  # its own, not WIMI's
    assert sdk.clients[0].closed


def test_the_one_shot_job_turns_a_usage_limit_into_a_failure():
    from app.assistant.relations import REPORT_TOOL, failure_payload
    sdk = ScriptedSdk([[{"result": {"is_error": True, "api_error_status": 429}}]])
    shot = ClaudeOneShot(_launch(), sdk=sdk)

    async def collect():
        return [e async for e in shot.stream([{"role": "user", "text": "x"}],
                                             [REPORT_TOOL], CancelToken(), system="s")]
    [failure] = asyncio.run(collect())
    assert failure.code == "usage_limit"
    payload = failure_payload(failure, hosted=True)
    assert "usage limit" in payload["message"] and "Find related topics" in payload["message"]


def test_find_related_topics_is_ready_on_the_claude_plan_and_discloses_first(make):
    w = make([])
    state = w.bridge._relations_assistant_state()
    assert state["ready"] is True and state["hosted"] is True
    assert state["provider_name"] == "Anthropic" and state["under"] == "on your Claude plan"
    assert state["disclosure_needed"] is True
    w.user_db.update_device_settings(relations_disclosure_seen=1)
    assert w.bridge._relations_assistant_state()["disclosure_needed"] is False
    # Not ready when the plan cannot run.
    w.bridge._claude_engine_test = None
    assert w.bridge._relations_assistant_state()["ready"] is False


def test_find_related_topics_on_the_claude_plan_writes_cards(make):
    from app.assistant.relations import TOOL_NAME
    w = make([])
    w.user_db.update_device_settings(relations_disclosure_seen=1)
    entry = w.user_db.fetchone("SELECT id FROM question_entries ORDER BY id LIMIT 1")
    if entry is None:
        pytest.skip("the seeded profile has no entry")
    source = w.user_db.get_extraction_source(entry["id"])
    w.user_db.create_subject_node(exam_context=source["exam_context"], name="renal",
                                  level_type="Topic")
    subjects = w.user_db.get_extraction_vocabulary(source["exam_context"])
    assert len(subjects) >= 2
    w.user_db.execute("UPDATE question_entries SET explanation = ? WHERE id = ?",
                      ("<p>The first causes the second.</p>", entry["id"]))
    w.user_db.conn.commit()
    w.sdk.script.append([{"tools": [[TOOL_NAME, {"relations": [{
        "from_subject_id": subjects[0]["id"], "to_subject_id": subjects[1]["id"],
        "relation_type_id": None, "reason": "The first causes the second."}]}]]}])
    started = json.loads(w.bridge.proposeRelationsForEntry(json.dumps({"entry_id": entry["id"]})))
    assert started["success"] and started["data"]["started"], started
    deadline = time.monotonic() + 30
    while True:
        polled = json.loads(w.bridge.pollRelationProposals(started["data"]["job_id"]))["data"]
        if polled["state"] != "running" or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert polled["state"] == "done", polled
    rows = w.user_db.fetchall("SELECT from_subject_id, to_subject_id, origin, confirmed_at"
                              " FROM subject_relations")
    assert [(r["from_subject_id"], r["to_subject_id"], r["origin"], r["confirmed_at"])
            for r in rows] == [(subjects[0]["id"], subjects[1]["id"], "extracted", None)]


# -- test mode only --------------------------------------------------------------

def test_the_scripted_engine_slot_is_refused_outside_test_mode(make):
    w = make([])
    reply = json.loads(w.bridge.setClaudeEngineForTest(json.dumps({"script": []})))
    assert reply["success"] is False and "test mode" in reply["error"]


def test_remembered_sessions_are_per_conversation_and_device_local(tmp_path):
    folder = tmp_path / "profiles" / "u" / "claude"
    remember_session(folder, 4, {"session": "abc", "config_dir": "/cfg"})
    remember_session(folder, 5, {"session": "def", "config_dir": None})
    assert recall_session(folder, 4) == {"session": "abc", "config_dir": "/cfg"}
    assert recall_session(folder, 6) is None
    assert recall_session(tmp_path / "missing", 4) is None
    conversation = Conversation()
    conversation.engine_resume = {"session": "abc", "config_dir": "/other"}
    engine = ClaudePlanEngine(_launch(), server_for=lambda c: None, sdk=ScriptedSdk())
    assert engine.resumable(conversation) is None  # another config folder
