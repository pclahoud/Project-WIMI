"""The ChatGPT plan engine (#1193 Wave 4), end to end with a scripted app-server.

Nothing here runs a signed-in ``codex`` or contacts OpenAI: the app-server is
:class:`app.assistant.engines.codex_scripted.ScriptedAppServer`, which plays a
script, speaks the app-server's JSON-RPC, and calls the tools on **WIMI's real
panel endpoint** over Streamable HTTP with the bearer WIMI handed it, as the
measured program does (Wave 0 item 4). The panel, its server context, the
endpoint, the server-side turn policy, the jobs thread, the GUI-thread hops
and the database are all real (``tests.app.test_assistant_panel.World``).

One test runs the pinned ``codex`` itself, ``features list`` only, with no
sign-in; it is skipped, saying so, where the program is not on this computer.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.assistant.conversation import TRIMMED_READS_NOTE
from app.assistant.engine_signin import EngineLaunch
from app.assistant.engines.chatgpt_plan import (
    CARRY_NOTE, CONTINUE_PROMPT, DISABLED_FEATURES, LATEST_PART_NOTE, OWN_TOOL_MESSAGE,
    TOOL_TIMEOUT_SEC, ChatGptOneShot, ChatGptPlanEngine, appserver_argv, process_adapter,
)
from app.assistant.engines.codex_scripted import ScriptedAppServer
from app.assistant.engines.panel_endpoint import BEARER_ENV, PanelEndpoint
from app.assistant.engines.policy import STEP_CAP_REFUSAL
from app.assistant.loop_runs import LoopRunDriver
from app.assistant.providers.base import CancelToken
from app.bridge_domains.assistant_engines import scripted_codex_engine
from tests.app.test_assistant_panel import NOTE, World

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]

#: A made-up sign-in, recognisable in a sweep. Never a real one.
FAKE_AUTH = "codex-auth-FAKE-wimi-test-only-0123456789"


def _with_secret(world):
    """The scripted launch, carrying a secret-shaped fake in its env so the
    sweep below has something to look for."""
    real = world.bridge._codex_engine_test["launch"]

    def launch(model=None):
        out = real(model)
        out.env["OPENAI_FAKE_SECRET"] = FAKE_AUTH
        return out
    world.bridge._codex_engine_test["launch"] = launch


def codex_world(tmp_path, script, **kwargs):
    w = World(tmp_path, **kwargs)
    w.bridge._codex_engine_test = scripted_codex_engine(script, w.data)
    _with_secret(w)
    chosen = json.loads(w.bridge.chooseAssistantPlan("chatgpt_plan", ""))
    assert chosen["success"], chosen
    w.app = w.bridge._codex_engine_test["adapter"]
    w.dialogs = []
    w.bridge._open_removal_dialog = w.dialogs.append
    return w


@pytest.fixture
def make(tmp_path):
    made = []

    def build(script, **kwargs):
        w = codex_world(tmp_path / f"w{len(made)}", script, **kwargs)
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


def _override(argv, key):
    for i, arg in enumerate(argv[:-1]):
        if arg == "-c" and argv[i + 1].startswith(key + "="):
            return argv[i + 1][len(key) + 1:]
    return None


def _launch(**env):
    return EngineLaunch("codex", "/x/codex", {"CODEX_HOME": "/home/codex", **env},
                        "/home/codex", "/work", "gpt-6-luna", "profile",
                        {"args": ["--ignore-user-config", "--ignore-rules",
                                  "-c", 'cli_auth_credentials_store="file"',
                                  "-m", "gpt-6-luna"]})


# -- the command line ----------------------------------------------------------------

def test_the_command_line_keeps_everything_but_wimis_tools_out():
    """Wave 0 items 4, 9, 11 and macOS item 4: the store on every call, every
    built-in tool feature off, no web search (Q4), no project instruction
    files, WIMI's server approved with a long tool timeout, and none of
    ``exec``'s flags, which the app-server refuses."""
    argv = appserver_argv(_launch(), url="http://127.0.0.1:5/wimi/x")
    assert argv[:2] == ["/x/codex", "app-server"]
    assert _override(argv, "cli_auth_credentials_store") == '"file"'
    assert _override(argv, "web_search") == '"disabled"'
    assert _override(argv, "project_doc_max_bytes") == "0"
    assert _override(argv, "mcp_servers.wimi.url") == '"http://127.0.0.1:5/wimi/x"'
    assert _override(argv, "mcp_servers.wimi.bearer_token_env_var") == f'"{BEARER_ENV}"'
    assert _override(argv, "mcp_servers.wimi.default_tools_approval_mode") == '"approve"'
    assert int(_override(argv, "mcp_servers.wimi.tool_timeout_sec")) == TOOL_TIMEOUT_SEC
    assert TOOL_TIMEOUT_SEC >= 900  # Wave 0 measured a 600 s removal wait under 900
    disabled = [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "--disable"]
    assert disabled == list(DISABLED_FEATURES)
    assert "code_mode_host" not in disabled  # Codex 0.174 runs MCP calls through it
    for flag in ("--ignore-user-config", "--ignore-rules", "-m", "--model"):
        assert flag not in argv, flag
    # The store is added even when a launch carries none.
    bare = EngineLaunch("codex", "/x/codex", {}, None, "/w", None, "profile", {"args": []})
    assert _override(appserver_argv(bare, url=None), "cli_auth_credentials_store") == '"file"'
    assert _override(appserver_argv(bare, url=None), "mcp_servers.wimi.url") is None


def test_the_engine_is_not_told_that_page_reads_are_trimmed(make):
    w = make([[{"text": "Hello."}]])
    w.send("Hi.")
    start = [p for m, p in w.app.requests if m == "thread/start"][0]
    assert TRIMMED_READS_NOTE not in start["developerInstructions"]
    assert start["sandbox"] == "read-only" and start["approvalPolicy"] == "never"
    assert "model" not in start  # the engine's default: nothing passed


# -- the endpoint --------------------------------------------------------------------

def test_the_endpoint_refuses_a_request_without_the_bearer():
    import httpx
    from mcp.server.lowlevel import Server
    with PanelEndpoint(Server("wimi")) as endpoint:
        assert endpoint.url.startswith("http://127.0.0.1:")
        assert httpx.post(endpoint.url, json={}).status_code == 401
        wrong = {"Authorization": "Bearer nope"}
        assert httpx.post(endpoint.url, json={}, headers=wrong).status_code == 401
        other = endpoint.url.rsplit("/", 1)[0] + "/elsewhere"
        right = {"Authorization": f"Bearer {endpoint.token}"}
        assert httpx.post(other, json={}, headers=right).status_code == 404
        assert endpoint.token not in repr(endpoint) and endpoint.path not in repr(endpoint)
        assert endpoint.env == {BEARER_ENV: endpoint.token}
    assert not endpoint.running


def test_the_endpoint_serves_the_panels_own_context(make):
    """Not the in-app server's: its transport is the panel's, so a risky
    click asks in the panel, not on the activity bar (#1104)."""
    from mcp_tools.pane_access import is_outside
    w = make([[{"tools": [["get_current_profile", {}]]}, {"text": "Done."}]])
    seen = []
    real = w.panel._panel_context_for

    def spy(conversation):
        ctx = real(conversation)
        seen.append(ctx)
        return ctx
    w.panel._panel_context_for = spy
    end = w.send("Who am I?")
    assert end["state"] == "done", end
    [ctx] = seen
    assert ctx.transport == "panel" and not is_outside(ctx)
    assert ctx.turn_policy is not None  # the server applies the turn's policy
    assert w.bridge._mcp_running is not True  # Settings -> MCP Server is off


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
    wire = w.panel.jobs.conversation.wire()
    assert [m["role"] for m in wire] == ["user", "assistant", "tool", "assistant"]
    assert tools_of(wire) == ["propose_note"]
    assert wire[2]["name"] == "propose_note" and '"applied"' in wire[2]["content"]
    assert wire[3]["text"] == "I added the note; you can undo it."
    started = [e for e in w.events if e["kind"] == "tool_started"][0]
    assert started["name"] == "propose_note" and started["step"] == 1
    finished = [e for e in w.events if e["kind"] == "tool_finished"][0]
    assert finished["status"] == "applied"
    text = "".join(e["text"] for e in w.events if e["kind"] == "text")
    assert text == "Adding it.I added the note; you can undo it."  # streamed once
    [started_app] = w.app.started
    assert w.app.turns[0]["prompt"].startswith("Make a note")
    # The secret and the bearer: in the child's environment, nowhere else.
    env = started_app["env"]
    assert env["OPENAI_FAKE_SECRET"] == FAKE_AUTH and env[BEARER_ENV]
    shown = json.dumps(w.events) + caplog.text + json.dumps(wire) + json.dumps(
        started_app["argv"])
    for secret in (FAKE_AUTH, env[BEARER_ENV]):
        assert secret not in shown
    assert FAKE_AUTH not in json.dumps([dict(r) for r in w.user_db.fetchall(
        "SELECT messages_json FROM assistant_conversations")])


def test_one_app_server_serves_the_whole_conversation_and_new_closes_it(make):
    w = make([[{"text": "One."}], [{"text": "Two."}]])
    w.send("First.")
    w.send("Second.")
    assert len(w.app.started) == 1
    assert [t["prompt"] for t in w.app.turns] == ["First.", "Second."]
    starts = [m for m, _p in w.app.requests if m in ("thread/start", "thread/resume")]
    assert starts == ["thread/start"]
    channel = w.app.channels[0]
    session = w.panel.jobs.conversation.engine_state
    endpoint = session.endpoint
    assert not channel.closed and endpoint.running
    w.panel.clearConversation()
    assert w.pump(lambda: channel.closed and not endpoint.running, 15), \
        "New did not close the app-server and its endpoint"


def test_an_explanation_the_student_never_typed_is_refused(make):
    w = make([[{"tools": [["propose_entry", {
        "review_session_id": None, "user_answer": "A", "correct_answer": "B",
        "explanation": "Words the model made up."}]]}, {"text": "Refused."}]])
    w.app.script[0][0]["tools"][0][1]["review_session_id"] = w.profile.session_id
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
    w.app.script[0][0]["tools"][0][1]["payload"]["node_id"] = node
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


def test_stop_during_a_waiting_removal_interrupts_the_turn(make, test_ops):
    w = make([[{"tools": [["propose_test_operation",
                           {"op": "test.archive_subject", "payload": {"node_id": 0}}]]},
               {"text": "Stopped."}],
              [{"text": "Fresh answer."}]])
    node = _node(w)
    w.app.script[0][0]["tools"][0][1]["payload"]["node_id"] = node
    assert json.loads(w.panel.send("Archive it."))["success"]
    waits = w.bridge._proposal_waits()
    assert w.pump(lambda: bool(waits.waiting()), 20)
    assert json.loads(w.panel.cancel())["data"]["stopped"] is True
    assert w.pump(lambda: w.panel.jobs.wait(0), 20)
    assert w.turn_end()["state"] == "cancelled"
    assert w.app.interrupts >= 1
    assert waits.waiting() == []
    assert [p["status"] for p in w.proposals()] == ["pending"]
    assert w.user_db.fetchone("SELECT status FROM subject_nodes WHERE id = ?",
                              (node,))["status"] == "active"
    wire = w.panel.jobs.conversation.wire()
    calls = [c["id"] for m in wire if m["role"] == "assistant" for c in m["tool_calls"]]
    assert calls == [m["tool_call_id"] for m in wire if m["role"] == "tool"]
    end = w.send("Something else.")
    assert end["state"] == "done", end
    assert w.panel.jobs.conversation.wire()[-1]["text"] == "Fresh answer."


def test_the_step_limit_counts_tool_calls_through_the_server(make):
    """Q9: on this engine a step is one tool call, counted by the server.
    The call past the cap is refused with the sentence, WIMI interrupts the
    turn, and Continue carries on on the same thread with no student message."""
    w = make([[{"tools": [["get_current_profile", {}], ["list_exams", {}],
                          ["get_preferences", {}]]},
               {"text": "never"}],
              [{"text": "Done now."}]], step_cap=2)
    end = say(w, "Keep looking.")
    assert end["state"] == "step_cap", end
    assert "2 steps" in end["message"]
    names = [c[0] for c in w.app.tool_calls]
    assert names[:2] == ["get_current_profile", "list_exams"]
    refused = w.app.tool_calls[2]
    assert refused[0] == "get_preferences" and refused[3] is True
    assert refused[2] == STEP_CAP_REFUSAL.format(cap=2)
    assert w.app.interrupts >= 1
    assert json.loads(w.panel.getPanelState())["data"]["can_continue"] is True
    before = w.panel.jobs.conversation.student_messages()
    assert json.loads(w.panel.continueTurn())["success"]
    assert w.pump(lambda: w.panel.jobs.wait(0), 20)
    assert w.turn_end()["state"] == "done"
    assert w.app.turns[-1]["prompt"] == CONTINUE_PROMPT
    assert len(w.app.started) == 1  # the same app-server and thread
    assert w.panel.jobs.conversation.student_messages() == before  # decision 14


def test_a_repeated_step_is_noted_then_ends_the_turn_stuck(make):
    w = make([[{"tools": [["get_current_profile", {}]] * 8}]])
    end = w.send("Look it up.")
    assert end["state"] == "stuck", end
    results = [m["content"] for m in w.panel.jobs.conversation.wire() if m["role"] == "tool"]
    assert "wimi_note" in results[2] and "wimi_note" not in results[1]
    assert len(results) >= 5
    ran = [c for c in w.app.tool_calls if not c[3]]
    assert len(ran) == 5  # the server refused every call after the guard ended it


def test_a_usage_limit_is_a_sentence_and_takes_the_message_back(make):
    w = make([[{"rate_limit": {"rateLimitReachedType": "rate_limit_reached",
                               "primary": {"usedPercent": 100, "resetsAt": 1900000000}},
                "error": {"message": "You've hit your usage limit.",
                          "codexErrorInfo": "usageLimitExceeded"}}]])
    end = w.send("Hello.")
    assert end["state"] == "failed" and end["code"] == "usage_limit", end
    assert "usage limit" in end["message"] and "ChatGPT" in end["message"]
    assert "resets at" in end["message"]
    assert end.get("unsent") == "Hello."


def test_a_revoked_sign_in_names_the_control(make):
    words = ("Your access token could not be refreshed because your refresh token "
             "was revoked. Please log out and sign in again.")
    w = make([[{"error": {"message": words, "codexErrorInfo": "unauthorized"}}]])
    end = w.send("Hello.")
    assert end["code"] == "not_signed_in" and "Settings" in end["message"], end


def test_a_revoked_computer_sign_in_says_so(make):
    w = make([[{"error": {"message": "401 Unauthorized", "codexErrorInfo": "unauthorized"}}]])
    real = w.bridge._codex_engine_test["launch"]

    def computer(model=None):
        out = real(model)
        out.source = "wimi"
        return out
    w.bridge._codex_engine_test["launch"] = computer
    end = w.send("Hello.")
    assert end["code"] == "computer_signed_out", end


def test_a_model_the_plan_refuses_shows_chatgpts_own_words(make):
    words = "The 'nope' model is not supported when using Codex with a ChatGPT account."
    w = make([[{"error": {"message": words, "codexErrorInfo": "badRequest"}}]])
    end = w.send("Hello.")
    assert end["code"] == "model_refused", end
    assert end["message"].startswith(words) and "Settings" in end["message"]


def test_a_tool_of_codexs_own_ends_the_turn(make):
    """Defence in depth: every built-in tool is switched off, and should one
    start anyway WIMI stops the turn rather than let it run."""
    w = make([[{"text": "Let me look.", "own_tool": "commandExecution"}]])
    end = w.send("Run whoami.")
    assert end["state"] == "failed" and end["code"] == "engine_own_tool", end
    assert end["message"] == OWN_TOOL_MESSAGE
    assert w.app.interrupts >= 1


def test_codexs_requests_are_declined(make):
    w = make([[{"approval": True, "text": "Asked."}]])
    end = w.send("Hi.")
    assert end["state"] == "done", end
    assert w.app.approvals == [{"id": "srv-1", "result": {"decision": "decline"}}]


def test_a_model_from_the_list_or_typed_reaches_the_thread_as_given(make):
    w = make([[{"text": "Hi."}]])
    assert json.loads(w.bridge.chooseAssistantPlan("chatgpt_plan", "gpt-5.6-Luna"))["success"]
    w.send("Hello.")
    start = [p for m, p in w.app.requests if m == "thread/start"][0]
    assert start["model"] == "gpt-5.6-Luna"  # N2: as typed, case and all
    assert "-m" not in w.app.started[0]["argv"]


# -- reopening (Q7, N3) -------------------------------------------------------------

def _saved(w, messages):
    return w.user_db.save_assistant_conversation(None, messages=messages,
                                                 provider="chatgpt_plan", model=None)


HISTORY = [{"role": "user", "text": "What is preload?"},
           {"role": "assistant", "text": "The stretch before contraction.", "tool_calls": []}]


def test_a_reopened_conversation_with_no_thread_carries_on_with_the_transcript(make):
    w = make([[{"text": "Afterload is the pressure."}]])
    stored = _saved(w, HISTORY)
    assert json.loads(w.panel.openConversation(stored))["success"]
    end = w.send("And afterload?")
    assert end["state"] == "done", end
    prompt = w.app.turns[0]["prompt"]
    assert prompt.startswith(CARRY_NOTE)
    assert "Student: What is preload?" in prompt and "WIMI: The stretch" in prompt
    assert prompt.endswith("And afterload?")
    assert [m for m, _p in w.app.requests if m.startswith("thread/")] == ["thread/start"]
    assert w.panel.jobs.conversation.student_messages() == ["What is preload?", "And afterload?"]


def test_a_reopened_conversation_resumes_its_thread_when_it_is_here(make):
    w = make([[{"text": "First answer."}], [{"text": "Resumed."}]])
    say(w, "Start.")
    stored = w.panel.jobs.conversation.stored_id
    thread = w.panel.jobs.conversation.engine_session["session"]
    from app.assistant.engines.claude_plan import recall_session
    folder = w.panel._engine_folder(w.user_db, "codex")
    assert recall_session(folder, stored)["session"] == thread
    assert "claude" not in str(folder)
    w.panel.clearConversation()
    assert json.loads(w.panel.openConversation(stored))["success"]
    w.send("Carry on.")
    assert w.app.resumed == [thread]
    assert w.app.turns[-1]["prompt"] == "Carry on."


def test_a_thread_codex_no_longer_has_carries_on_with_the_transcript(make):
    w = make([[{"text": "First answer."}], [{"text": "Carried."}]])
    say(w, "Start.")
    stored = w.panel.jobs.conversation.stored_id
    w.panel.clearConversation()
    home = Path(w.app.started[0]["env"]["CODEX_HOME"])
    shutil.rmtree(home / "sessions")
    assert json.loads(w.panel.openConversation(stored))["success"]
    w.send("Carry on.")
    assert w.app.resumed == []
    assert w.app.turns[-1]["prompt"].startswith(CARRY_NOTE)


def test_a_too_long_reopened_conversation_asks_before_anything_is_sent(make, monkeypatch):
    from app.assistant.engines import chatgpt_plan
    monkeypatch.setattr(chatgpt_plan, "TRANSCRIPT_LIMIT_CHARS", 200)
    messages = []
    for n in range(10):
        messages += [{"role": "user", "text": f"Question {n} " + "x" * 30},
                     {"role": "assistant", "text": f"Answer {n}", "tool_calls": []}]
    w = make([[{"text": "Latest part answered."}], [{"text": "Fresh."}]])
    stored = _saved(w, messages)
    assert json.loads(w.panel.openConversation(stored))["success"]
    reply = json.loads(w.panel.send("Go on."))
    assert reply["success"] is False and reply["data"]["code"] == "long_conversation"
    assert "give ChatGPT in full" in reply["error"] and "Send the latest part" in reply["error"]
    assert w.app.started == []  # nothing sent, nothing started
    assert json.loads(w.panel.chooseLongConversation("latest"))["success"]
    say(w, "Go on.")
    prompt = w.app.turns[0]["prompt"]
    assert prompt.startswith(LATEST_PART_NOTE)
    assert "Question 9" in prompt and "Question 0 " not in prompt
    assert prompt.endswith("Go on.")
    stored_again = w.panel.jobs.conversation.stored_id
    w.panel.clearConversation()
    # Its thread is still here, so a reopen resumes it and asks nothing...
    assert json.loads(w.panel.openConversation(stored_again))["success"]
    assert not w.panel._engine().needs_carry_question(w.panel.jobs.conversation)
    # ...until Codex no longer has it.
    shutil.rmtree(Path(w.app.started[0]["env"]["CODEX_HOME"]) / "sessions")
    w.panel.clearConversation()
    assert json.loads(w.panel.openConversation(stored_again))["success"]
    assert json.loads(w.panel.send("Again."))["data"]["code"] == "long_conversation"
    assert json.loads(w.panel.chooseLongConversation("fresh"))["success"]
    assert len(w.panel.jobs.conversation) == 0
    w.send("Again.")
    assert w.app.turns[-1]["prompt"] == "Again."
    assert w.user_db.get_assistant_conversation(stored_again) is not None


def test_an_input_codex_refuses_as_too_long_is_a_sentence(make, monkeypatch):
    from app.assistant.engines import codex_scripted
    monkeypatch.setattr(codex_scripted, "INPUT_LIMIT_CHARS", 10)
    w = make([[{"text": "never"}]])
    end = w.send("This message is longer than ten characters.")
    assert end["state"] == "failed" and end["code"] == "prompt_too_long", end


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


def _drive(profile, tmp_path, adapter):
    from mcp.server.lowlevel import Server

    async def sleep(_seconds):
        pass
    home = tmp_path / "codexhome"
    home.mkdir(exist_ok=True)
    launch = EngineLaunch("codex", "scripted-codex", {"CODEX_HOME": str(home)}, str(home),
                          str(tmp_path), None, "profile", {"args": []})
    engine = ChatGptPlanEngine(launch, server_for=lambda _c, _p: Server("wimi"),
                               adapter=adapter)
    events = []
    driver = LoopRunDriver(profile.run_id, store=profile.store, engine=engine,
                           open_session=None, emit=events.append, system="sys",
                           step_cap=5, sleep=sleep)
    return asyncio.run(driver.run(CancelToken())), events


def test_a_loop_run_of_three_questions_uses_a_fresh_app_server_each(tmp_path):
    p = _Profile(tmp_path)
    try:
        app = ScriptedAppServer([[{"text": "Logged.\nLOOP: next"}]] * 3)
        end, _events = _drive(p, tmp_path, app)
        assert end["status"] == "finished", end
        assert p.items() == [(1, "done", None), (2, "done", None), (3, "done", None)]
        assert len(app.started) == 3 and all(c.closed for c in app.channels)
        assert all("question" in t["prompt"] for t in app.turns)
    finally:
        p.close()


def test_a_usage_limit_in_question_two_pauses_the_run_at_once(tmp_path):
    p = _Profile(tmp_path)
    try:
        app = ScriptedAppServer([[{"text": "LOOP: next"}],
                                 [{"error": {"message": "usage limit",
                                             "codexErrorInfo": "usageLimitExceeded"}}],
                                 [{"text": "never"}]])
        end, _events = _drive(p, tmp_path, app)
        assert end["status"] == "paused" and end["reason"] == "usage_limit", end
        assert "usage limit" in end["message"]
        assert p.items() == [(1, "done", None), (2, "pending", None)]
        run = p.db.get_loop_run(p.run_id)
        assert run["status"] == "paused" and run["pause_reason"] == "usage_limit"
        assert p.db.consecutive_loop_failures(p.run_id) == 0
        assert len(app.turns) == 2
    finally:
        p.close()


# -- Find related topics (owner, #1193 comment 16166) --------------------------------

def _one_shot_launch(tmp_path):
    home = tmp_path / "codexhome"
    home.mkdir(exist_ok=True)
    return EngineLaunch("codex", "scripted-codex", {"CODEX_HOME": str(home)}, str(home),
                        str(tmp_path), None, "profile", {"args": []})


def test_the_one_shot_job_returns_the_report_tools_calls(tmp_path):
    from app.assistant.relations import REPORT_TOOL, TOOL_NAME
    args = {"relations": [{"from_subject_id": 1, "to_subject_id": 2,
                           "relation_type_id": None, "reason": "A leads to B."}]}
    app = ScriptedAppServer([[{"tools": [[TOOL_NAME, args]]}, {"hold": True}]])
    shot = ChatGptOneShot(_one_shot_launch(tmp_path), adapter=app)

    async def collect():
        return [e async for e in shot.stream([{"role": "user", "text": "explain"}],
                                             [REPORT_TOOL], CancelToken(), system="sys")]
    events = asyncio.run(collect())
    assert [type(e).__name__ for e in events] == ["ToolCall", "Done"]
    assert events[0].name == TOOL_NAME and events[0].arguments == args
    start = [p for m, p in app.requests if m == "thread/start"][0]
    assert start["ephemeral"] is True and start["developerInstructions"] == "sys"
    assert app.tool_calls[0][2] == "Recorded."  # its own server, never WIMI's
    assert app.interrupts == 1 and app.channels[0].closed


def test_the_one_shot_job_turns_a_usage_limit_into_a_failure(tmp_path):
    from app.assistant.relations import REPORT_TOOL, failure_payload
    app = ScriptedAppServer([[{"error": {"message": "limit",
                                         "codexErrorInfo": "usageLimitExceeded"}}]])
    shot = ChatGptOneShot(_one_shot_launch(tmp_path), adapter=app)

    async def collect():
        return [e async for e in shot.stream([{"role": "user", "text": "x"}],
                                             [REPORT_TOOL], CancelToken(), system="s")]
    [failure] = asyncio.run(collect())
    assert failure.code == "usage_limit"
    payload = failure_payload(failure, hosted=True)
    assert "usage limit" in payload["message"] and "Find related topics" in payload["message"]
    assert "Claude" not in payload["message"]


def test_find_related_topics_is_ready_on_the_chatgpt_plan_and_discloses_first(make):
    w = make([])
    state = w.bridge._relations_assistant_state()
    assert state["ready"] is True and state["hosted"] is True
    assert state["provider_name"] == "OpenAI" and state["under"] == "on your ChatGPT plan"
    assert state["disclosure_needed"] is True
    w.bridge._codex_engine_test = None
    assert w.bridge._relations_assistant_state()["ready"] is False


def test_find_related_topics_on_the_chatgpt_plan_writes_cards(make):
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
    w.app.script.append([{"tools": [[TOOL_NAME, {"relations": [{
        "from_subject_id": subjects[0]["id"], "to_subject_id": subjects[1]["id"],
        "relation_type_id": None, "reason": "The first causes the second."}]}]]},
        {"hold": True}])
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


# -- the placeholder is gone ---------------------------------------------------------

def test_both_plans_answer_and_no_placeholder_is_left(make):
    from app.bridge_domains import assistant_panel
    assert "plan_engine_not_built" not in assistant_panel.SETUP_MESSAGES
    assert "plan_engine_not_built" not in assistant_panel.PLAN_SETUP_CODES
    w = make([])
    assert w.panel._setup_problem() is None
    w.bridge._codex_engine_test = None  # no program here: the real check speaks
    code, message = w.panel._setup_problem()
    assert code in assistant_panel.PLAN_SETUP_CODES and "Settings" in message


def test_the_scripted_engine_slot_is_refused_outside_test_mode(make):
    w = make([])
    reply = json.loads(w.bridge.setCodexEngineForTest(json.dumps({"script": []})))
    assert reply["success"] is False and "test mode" in reply["error"]


# -- the real process adapter, with the scripted app-server as the program -------------

@pytest.mark.skipif(sys.platform.startswith("win"), reason="the stand-in is a shell script")
def test_the_process_adapter_drives_an_app_server_program(make, tmp_path):
    """The real pipes, line by line: the scripted app-server run as a
    program (``python -m``), reaching WIMI's endpoint over HTTP."""
    w = make([])
    script = tmp_path / "script.json"
    script.write_text(json.dumps([[{"text": "Over the pipe.",
                                    "tools": [["get_current_profile", {}]]},
                                   {"text": "Done."}]]))
    program = tmp_path / "codex"
    program.write_text("#!/bin/sh\n"
                       f"PYTHONPATH='{REPO / 'src'}' exec '{sys.executable}' "
                       f"-m app.assistant.engines.codex_scripted '{script}' \"$@\"\n")
    program.chmod(0o755)
    real = w.bridge._codex_engine_test["launch"]

    def launch(model=None):
        out = real(model)
        out.program = str(program)
        return out
    w.bridge._codex_engine_test = {"launch": launch, "adapter": process_adapter()}
    end = w.send("Hello over the pipe.")
    assert end["state"] == "done", end
    wire = w.panel.jobs.conversation.wire()
    assert tools_of(wire) == ["get_current_profile"]
    assert wire[-1]["text"] == "Done."
    session = w.panel.jobs.conversation.engine_state
    proc = session.channel.proc
    w.panel.clearConversation()
    assert w.pump(lambda: session.channel is None and proc.returncode is not None, 15), \
        "New did not end the program"


# -- the pinned program's own feature list (R3, R4) -----------------------------------

#: Features WIMI switches off that the pinned 0.174 does not report off:
#: ``unified_exec`` stays on whatever ``--disable`` or ``-c features.…`` says
#: (measured on Linux, 2026-12-11). Wave 0's Windows turn with the same flags
#: found no shell (``shell_tool`` off); the owner's Exit run checks it again.
#: Each entry must still be on, so a later version that honours it fails here.
NOT_HONOURED = {"unified_exec": "measured on, 0.174.0 Linux; shell_tool is off"}


def _pinned_codex():
    from app.assistant.engine_install import PINS
    version = next((p.version for p in PINS.values() if p.engine == "codex"), "0.174.0")
    for candidate in (os.environ.get("WIMI_TEST_CODEX"), shutil.which("codex")):
        if not candidate or not Path(candidate).is_file():
            continue
        try:
            out = subprocess.run([candidate, "--version"], capture_output=True, text=True,
                                 timeout=30, env=_offline_env(Path(candidate).parent))
        except (OSError, subprocess.TimeoutExpired):
            continue
        if version in (out.stdout or ""):
            return candidate
    return None


def _offline_env(home):
    env = {k: v for k, v in os.environ.items()
           if k not in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_HOME")}
    # Codex is never signed in here, and a dead proxy keeps it off the network.
    env.update(HTTPS_PROXY="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9",
               ALL_PROXY="http://127.0.0.1:9", NO_PROXY="", CODEX_HOME=str(home))
    return env


def test_the_pinned_codex_reports_every_disabled_feature_off(tmp_path):
    program = _pinned_codex()
    if program is None:
        pytest.skip("the pinned codex (0.174.0) is not on this computer: set "
                    "WIMI_TEST_CODEX to it to run this check")
    home = tmp_path / "codexhome"
    home.mkdir()
    launch = EngineLaunch("codex", program, {}, str(home), str(tmp_path), None, "profile",
                          {"args": []})
    argv = appserver_argv(launch, url=None)
    flags = argv[2:]  # the overrides and --disable flags WIMI starts it with
    out = subprocess.run([program, *flags, "features", "list"], capture_output=True,
                         text=True, timeout=60, env=_offline_env(home))
    assert out.returncode == 0, out.stderr[-500:]
    state = {}
    for line in out.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[-1] in ("true", "false"):
            state[parts[0]] = parts[-1] == "true"
    assert len(state) > 50, out.stdout[:500]
    still_on = sorted(f for f in DISABLED_FEATURES if state.get(f) and f not in NOT_HONOURED)
    assert not still_on, f"switched off by WIMI but on: {still_on}"
    web = sorted(f for f, on in state.items() if "web_search" in f and on)
    assert not web, f"a web search feature is on: {web}"
    for feature in NOT_HONOURED:
        assert state.get(feature) is True, (
            f"{feature} is now off: take it out of NOT_HONOURED")
    assert state.get("shell_tool") is False
    assert state.get("code_mode_host") is True  # MCP calls run through it
