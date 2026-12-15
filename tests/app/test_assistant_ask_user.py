"""``ask_user``: questions to the student as choices (#1193 Wave 8).

The plan's tests (``docs/planning/ASSISTANT_SUBSCRIPTION_ENGINES_PLAN.md``,
Wave 8): the tool waits and returns the answers; it is refused with no
window; the answers count as the student's words (decision 14); ``list_tools``
on the ``in-app`` and stdio servers does not list it (owner's Q11, "No, panel
only"); in a run over a session it is refused before anything is drawn and
the run carries on (Q11, "Refuse it"). The carousel's markup is checked in
``tests/test_assistant_questions_markup.py`` and its keyboard path in the
scenario ``test_assistant_asks_questions_as_choices.py``.

The panel tests use the REAL server through ``app.assistant.client`` and the
real provider adapter on an ``httpx.MockTransport`` (``test_assistant_panel.World``).
No Qt event loop runs: the GUI thread is a queue drained here, and the
student is a thread that answers once the questions are waiting.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest

from app.assistant.conversation import Conversation
from app.assistant.loop_runs import RUN_BRIEF
from app.assistant.questions import (
    MAX_QUESTIONS, NOT_ANSWERED, QuestionWaits, answer_lines, check_answers,
    answer_words, normalise_questions,
)
from mcp_tools.ask_user import NO_PANEL_MESSAGE, TOOL_NAME
from mcp_tools.pane_access import PANE_TRANSPORTS
from mcp_tools.proposals import ASK_USER_IN_RUN_CODE, ASK_USER_IN_RUN_MESSAGE
from tests.app._assistant_fakes import openai_text_reply, openai_tool_reply
from tests.app.test_assistant_panel import World

pytestmark = pytest.mark.unit

ONE_CHOICE = {"question": "Which part did you miss?", "kind": "single",
              "options": ["The stem", "The answer choices"]}
ANY_CHOICE = {"question": "What got in the way?", "kind": "multiple",
              "options": ["Time", "A word I did not know", "Tiredness"]}
FREE = {"question": "In your words, why did you miss it?", "kind": "text"}

REFLECTION = "I read past the word except in the stem."


# -- checking the questions --------------------------------------------------

def test_the_three_kinds_come_back_cleaned():
    out = normalise_questions([
        {"question": "  Which   part? ", "kind": "Single", "options": [" a ", "b"]},
        ANY_CHOICE, FREE])
    assert out[0] == {"question": "Which part?", "kind": "single", "options": ["a", "b"]}
    assert out[1]["kind"] == "multiple" and len(out[1]["options"]) == 3
    assert out[2] == {"question": FREE["question"], "kind": "text", "options": []}


@pytest.mark.parametrize("questions, words", [
    ([], "1 to 6"),
    ([FREE] * (MAX_QUESTIONS + 1), "at most 6"),
    (["not an object"], "object"),
    ([{"question": "", "kind": "text"}], "empty"),
    ([{"question": "x" * 501, "kind": "text"}], "500"),
    ([{"question": "Q", "kind": "dropdown", "options": ["a", "b"]}], "single, multiple or text"),
    ([{"question": "Q", "kind": "single", "options": ["only one"]}], "2 to 8"),
    ([{"question": "Q", "kind": "single", "options": list("abcdefghi")}], "2 to 8"),
    ([{"question": "Q", "kind": "single", "options": ["a", "A"]}], "same option twice"),
    ([{"question": "Q", "kind": "single", "options": ["a", "Other"]}], "adds Other itself"),
    ([{"question": "Q", "kind": "text", "options": ["a", "b"]}], "no options"),
])
def test_bad_questions_are_refused_with_a_sentence(questions, words):
    with pytest.raises(ValueError) as exc:
        normalise_questions(questions)
    assert words in str(exc.value)


# -- checking the answers ------------------------------------------------------

def _qs():
    return normalise_questions([ONE_CHOICE, ANY_CHOICE, FREE])


def test_answers_name_the_chosen_options_and_keep_what_was_typed():
    out = check_answers(_qs(), [
        {"choices": [1]},
        {"choices": [2, 0], "other": "  The lights  "},
        {"text": REFLECTION}])
    assert out[0] == {"question": ONE_CHOICE["question"], "kind": "single",
                      "chosen": ["The answer choices"], "other": None}
    assert out[1]["chosen"] == ["Time", "Tiredness"] and out[1]["other"] == "The lights"
    assert out[2] == {"question": FREE["question"], "kind": "text", "text": REFLECTION}
    assert answer_lines(out)[1] == {"question": ANY_CHOICE["question"],
                                    "answer": "Time, Tiredness, Other: The lights"}


@pytest.mark.parametrize("answers, words", [
    ([{"choices": [0]}, {"choices": [0]}], "every question"),
    ([{"choices": []}, {"choices": [0]}, {"text": "x"}], "no answer yet"),
    ([{"choices": [5]}, {"choices": [0]}, {"text": "x"}], "not one of its options"),
    ([{"choices": [True]}, {"choices": [0]}, {"text": "x"}], "not one of its options"),
    ([{"choices": [0, 1]}, {"choices": [0]}, {"text": "x"}], "takes one answer"),
    ([{"choices": [0], "other": "also"}, {"choices": [0]}, {"text": "x"}], "takes one answer"),
    ([{"choices": [0]}, {"choices": [0]}, {"text": "   "}], "no answer yet"),
    ([{"choices": [0]}, {"choices": [0]}, {"text": "x" * 4001}], "longer than"),
])
def test_answers_that_do_not_fit_the_questions_are_refused(answers, words):
    with pytest.raises(ValueError) as exc:
        check_answers(_qs(), answers)
    assert words in str(exc.value)


# -- the student's own words (decision 14) --------------------------------------

def _answered(answers):
    return json.dumps({"answered": True, "answers": answers})


def test_picked_options_and_typed_text_both_count_as_their_words():
    """Owner, PR #1201 (2026-12-11): a picked option counts as the student's
    own words, not only what they typed."""
    content = _answered(check_answers(_qs(), [
        {"choices": [0]}, {"choices": [1], "other": "The lights"}, {"text": REFLECTION}]))
    assert answer_words(content) == [
        "The stem", "A word I did not know", "The lights", REFLECTION]
    assert answer_words(json.dumps({"answered": False, "reason": "stopped"})) == []
    assert answer_words("not json") == []


def test_answers_join_the_conversations_student_messages_and_its_transcript():
    conv = Conversation()
    conv.add_user("Help me log this one.")
    conv.add_assistant("", [{"id": "a1", "name": TOOL_NAME, "arguments": {}}])
    conv.add_tool_result("a1", TOOL_NAME, _answered(check_answers(
        normalise_questions([ONE_CHOICE, FREE]), [{"choices": [0]}, {"text": REFLECTION}])))
    assert conv.student_messages() == ["Help me log this one.", "The stem", REFLECTION]
    rows = conv.transcript()
    assert rows[-1]["role"] == "answers"
    assert rows[-1]["items"] == [
        {"question": ONE_CHOICE["question"], "answer": "The stem"},
        {"question": FREE["question"], "answer": REFLECTION}]
    # A reopened conversation keeps both.
    again = Conversation.from_messages(conv.wire())
    assert again.student_messages() == conv.student_messages()
    assert again.transcript() == rows


def test_an_unanswered_or_refused_ask_adds_no_words_and_no_row():
    conv = Conversation()
    conv.add_user("hi")
    conv.add_tool_result("a1", TOOL_NAME, json.dumps(
        {"answered": False, "reason": "stopped", "message": NOT_ANSWERED["stopped"]}))
    conv.add_tool_result("a2", TOOL_NAME, json.dumps(
        {"error": ASK_USER_IN_RUN_MESSAGE, "code": ASK_USER_IN_RUN_CODE}))
    assert conv.student_messages() == ["hi"]
    assert [r["role"] for r in conv.transcript()] == ["student"]


# -- the waits ------------------------------------------------------------------

def _waiting(waits, events):
    box = {}
    t = threading.Thread(target=lambda: box.update(out=waits.request(_qs())), daemon=True)
    t.start()
    for _ in range(200):
        if waits.pending():
            break
        time.sleep(0.01)
    return t, box


def test_a_request_waits_with_no_time_limit_until_the_answers_come():
    events = []
    waits = QuestionWaits()
    waits.notify = events.append
    t, box = _waiting(waits, events)
    time.sleep(0.3)
    assert t.is_alive(), "still waiting"
    [pending] = waits.pending()
    assert events[0] == {"kind": "ask_user", "id": pending["id"], "questions": _qs()}
    bad = waits.answer(pending["id"], [{"choices": []}, {"choices": [0]}, {"text": "x"}])
    assert bad == (False, "Question 1 has no answer yet.")
    assert waits.pending(), "a refused answer leaves the questions waiting"
    ok = waits.answer(pending["id"], [{"choices": [0]}, {"choices": [1]}, {"text": REFLECTION}])
    assert ok == (True, None)
    t.join(2)
    assert box["out"]["answered"] is True and box["out"]["answers"][2]["text"] == REFLECTION
    assert events[-1]["kind"] == "ask_user_closed" and events[-1]["outcome"] == "answered"
    assert events[-1]["answers"][2] == {"question": FREE["question"], "answer": REFLECTION}
    assert waits.answer(pending["id"], [])[0] is False, "answered once only"


@pytest.mark.parametrize("end, reason", [
    (lambda w, _id: w.stop(), "stopped"),
    (lambda w, _id: w.stop("profile_changed"), "profile_changed"),
    (lambda w, _id: w.stop("closing"), "closing"),
    (lambda w, ask_id: w.decline(ask_id), "declined"),
])
def test_stop_and_dont_answer_end_the_wait_unanswered(end, reason):
    events = []
    waits = QuestionWaits()
    waits.notify = events.append
    t, box = _waiting(waits, events)
    end(waits, waits.pending()[0]["id"])
    t.join(2)
    assert box["out"] == {"answered": False, "reason": reason,
                          "message": NOT_ANSWERED[reason]}
    assert events[-1]["outcome"] == reason


def test_after_stop_nothing_is_asked_until_the_next_turn():
    events = []
    waits = QuestionWaits()
    waits.notify = events.append
    waits.stop()
    assert waits.request(_qs())["reason"] == "stopped"
    assert events == [], "nothing was drawn"
    waits.begin_turn()
    t, _box = _waiting(waits, events)
    assert waits.pending()
    waits.stop()
    t.join(2)


def test_a_second_ask_while_one_waits_is_refused():
    waits = QuestionWaits()
    waits.notify = lambda _e: None
    t, _box = _waiting(waits, [])
    assert waits.request(_qs())["code"] == "already_asking"
    waits.stop()
    t.join(2)


# -- the tool, on the real server ------------------------------------------------

def _server(world, transport, **extra):
    from mcp_server import build_server
    from mcp_tools.context import ServerContext
    return build_server(ServerContext(
        app_data_dir=world.data, profile_resolver=world.bridge._mcp_served_profile,
        transport=transport, dev_tools=False, **extra))


def _tools(server):
    from tests.app._mcp_seed import surface_in_memory
    return set(asyncio.run(surface_in_memory(server))["tools"])


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    w.use_local()
    yield w
    w.close()


def test_it_is_the_panels_alone(world):
    """Owner, Q11: "No, panel only". Not on in-app, not on stdio, and so not
    in PANE_TRANSPORTS, which covers in-app too."""
    assert TOOL_NAME in _tools(_server(world, "panel"))
    assert TOOL_NAME not in _tools(_server(world, "in-app"))
    assert TOOL_NAME not in _tools(_server(world, "stdio"))
    assert PANE_TRANSPORTS == ("panel", "in-app")


def test_with_no_window_to_ask_in_it_is_refused(world):
    from tests.app._mcp_seed import call
    reply = call(_server(world, "panel"), TOOL_NAME, {"questions": [FREE]})
    assert reply == {"error": NO_PANEL_MESSAGE, "code": "no_panel"}


def test_the_tool_hands_the_checked_questions_over_and_returns_the_answers(world):
    from tests.app._mcp_seed import call
    seen = []

    def hop(questions):
        seen.append(questions)
        return {"answered": True, "answers": check_answers(questions, [{"text": REFLECTION}])}
    reply = call(_server(world, "panel", ask_user=hop), TOOL_NAME,
                 {"questions": [{"question": " Why? ", "kind": "text"}]})
    assert seen == [[{"question": "Why?", "kind": "text", "options": []}]]
    assert reply["answered"] is True and reply["answers"][0]["text"] == REFLECTION


def test_bad_questions_are_refused_before_anything_is_drawn(world):
    from tests.app._mcp_seed import call
    seen = []
    reply = call(_server(world, "panel", ask_user=seen.append), TOOL_NAME,
                 {"questions": [FREE] * 7})
    assert reply["code"] == "bad_questions" and "at most 6" in reply["error"]
    assert seen == []


def test_in_a_run_it_is_refused_before_anything_is_drawn(world):
    from mcp_tools.context import LoopRunScope
    from tests.app._mcp_seed import call
    seen = []
    reply = call(_server(world, "panel", ask_user=seen.append,
                         loop_run=LoopRunScope(run_id=1, batch_id=1, session_id=1)),
                 TOOL_NAME, {"questions": [FREE]})
    assert reply == {"error": ASK_USER_IN_RUN_MESSAGE, "code": ASK_USER_IN_RUN_CODE}
    assert seen == []


def test_the_run_brief_tells_the_model_before_it_tries():
    assert "ask_user" in RUN_BRIEF and "Nobody is watching this run" in RUN_BRIEF


# -- the panel, end to end -------------------------------------------------------

def _student_answers(world, answer):
    """The student: wait for the questions, then ``answer(id)``."""
    seen = {}

    def watch():
        for _ in range(1000):
            pending = world.panel._questions.pending()
            if pending:
                seen.update(pending[0])
                seen["reply"] = json.loads(answer(pending[0]["id"]))
                return
            time.sleep(0.02)
    threading.Thread(target=watch, daemon=True).start()
    return seen


def _tool_reply(world, name):
    rows = [m for m in world.panel.jobs.conversation.wire()
            if m["role"] == "tool" and m["name"] == name]
    return json.loads(rows[-1]["content"])


def test_a_reflection_given_in_an_answer_goes_into_the_entry(world):
    """The answers are the student's own words: what they typed passes
    decision 14's check, and the entry is made with it."""
    world.script.replies = [
        openai_tool_reply("a1", TOOL_NAME, {"questions": [ONE_CHOICE, FREE]}),
        openai_tool_reply("e1", "propose_entry", {
            "review_session_id": world.profile.session_id, "user_answer": "A",
            "correct_answer": "C", "reflection": REFLECTION}),
        openai_text_reply("Logged it with your reflection."),
    ]
    seen = _student_answers(world, lambda ask_id: world.panel.answerQuestions(
        ask_id, json.dumps({"answers": [{"choices": [0]}, {"text": REFLECTION}]})))
    end = world.send("Log the question I just missed.")
    assert end["state"] == "done", end
    assert seen["reply"] == {"success": True, "data": {"outcome": "answered"}}
    assert [q["kind"] for q in seen["questions"]] == ["single", "text"]
    assert _tool_reply(world, TOOL_NAME)["answered"] is True
    entry = _tool_reply(world, "propose_entry")
    assert entry["status"] == "applied", entry
    asked = [e for e in world.events if e["kind"] == "ask_user"]
    closed = [e for e in world.events if e["kind"] == "ask_user_closed"]
    assert len(asked) == 1 and closed[-1]["outcome"] == "answered"
    reflections = [r["reflection"] for r in world.user_db.fetchall(
        "SELECT reflection FROM question_entries ORDER BY id")]
    assert REFLECTION in reflections


def test_without_the_answer_the_same_reflection_is_refused(world):
    """The control: the model writing those words itself is refused."""
    world.script.replies = [
        openai_tool_reply("e1", "propose_entry", {
            "review_session_id": world.profile.session_id, "user_answer": "A",
            "correct_answer": "C", "reflection": REFLECTION}),
        openai_text_reply("I could not."),
    ]
    world.send("Log the question I just missed.")
    reply = _tool_reply(world, "propose_entry")
    assert reply.get("error") and reply.get("proposal_id") is None, reply


def test_a_picked_option_is_the_students_reflection_too(world):
    """Owner, PR #1201: a picked option counts as the student's own words,
    so the entry is made with it as the reflection (this test pinned the
    opposite, stricter reading until then)."""
    world.script.replies = [
        openai_tool_reply("a1", TOOL_NAME, {"questions": [{
            "question": "Why?", "kind": "single",
            "options": [REFLECTION, "Something else"]}]}),
        openai_tool_reply("e1", "propose_entry", {
            "review_session_id": world.profile.session_id, "user_answer": "A",
            "correct_answer": "C", "reflection": REFLECTION}),
        openai_text_reply("Done."),
    ]
    _student_answers(world, lambda ask_id: world.panel.answerQuestions(
        ask_id, json.dumps({"answers": [{"choices": [0]}]})))
    world.send("Log it.")
    entry = _tool_reply(world, "propose_entry")
    assert entry["status"] == "applied", entry
    reflections = [r["reflection"] for r in world.user_db.fetchall(
        "SELECT reflection FROM question_entries ORDER BY id")]
    assert REFLECTION in reflections


def test_a_picked_option_counts_after_a_reopen():
    conv = Conversation()
    conv.add_user("Log it.")
    conv.add_tool_result("a1", TOOL_NAME, _answered(check_answers(
        normalise_questions([ONE_CHOICE]), [{"choices": [1]}])))
    again = Conversation.from_messages(conv.wire())
    assert again.student_messages() == ["Log it.", "The answer choices"]


def test_dont_answer_tells_the_model_and_the_turn_goes_on(world):
    world.script.replies = [
        openai_tool_reply("a1", TOOL_NAME, {"questions": [FREE]}),
        openai_text_reply("All right, I will leave it."),
    ]
    _student_answers(world, lambda ask_id: world.panel.answerQuestions(
        ask_id, json.dumps({"declined": True})))
    end = world.send("Log it.")
    assert end["state"] == "done"
    assert _tool_reply(world, TOOL_NAME) == {
        "answered": False, "reason": "declined", "message": NOT_ANSWERED["declined"]}


@pytest.mark.parametrize("how", ["cancel", "clearConversation"])
def test_stop_or_new_ends_the_wait_unanswered(world, how):
    world.script.replies = [
        openai_tool_reply("a1", TOOL_NAME, {"questions": [FREE]}),
        openai_text_reply("Never mind."),
    ]
    _student_answers(world, lambda _id: getattr(world.panel, how)())
    reply = json.loads(world.panel.send("Log it."))
    assert reply["success"]
    assert world.pump(lambda: world.panel.jobs.wait(0)), "the turn never ended"
    closed = [e for e in world.events if e["kind"] == "ask_user_closed"]
    assert [e["outcome"] for e in closed] == ["stopped"]
    assert world.panel._questions.pending() == []


def test_the_waiting_questions_are_in_the_panels_state_for_a_redraw(world):
    world.script.replies = [
        openai_tool_reply("a1", TOOL_NAME, {"questions": [FREE]}),
        openai_text_reply("Thanks."),
    ]
    state = {}

    def look(ask_id):
        state.update(json.loads(world.panel.getPanelState())["data"])
        return world.panel.answerQuestions(ask_id, json.dumps({"answers": [{"text": "ok"}]}))
    _student_answers(world, look)
    world.send("Log it.")
    [waiting] = state["questions"]
    assert waiting["questions"] == [{"question": FREE["question"], "kind": "text", "options": []}]


def test_answering_questions_that_are_gone_says_so(world):
    reply = json.loads(world.panel.answerQuestions("nope", json.dumps({"answers": []})))
    assert reply["success"] is False and "no longer waiting" in reply["error"]
    reply = json.loads(world.panel.answerQuestions("nope", "not json"))
    assert reply["success"] is False


# -- in a run over a session ----------------------------------------------------

class _Pane:
    def __init__(self, session_id):
        self.session_id = session_id
        self.touch_watcher = None

    def get_status(self):
        return {"open": True, "url": ""}


def test_in_a_run_ask_user_is_refused_and_the_run_carries_on(world):
    world.bridge._browser_pane_controller = _Pane(world.profile.session_id)
    world.user_db.update_device_settings(browser_control_enabled=1)
    world.script.replies = [
        openai_tool_reply("a1", TOOL_NAME, {"questions": [FREE]}),
        openai_text_reply("I carried on without asking.\nLOOP: last"),
    ]
    started = json.loads(world.panel.startLoopRun(json.dumps({
        "instruction": "Log whether I got it right.", "question_cap": 3,
        "pause_seconds": 1, "collect_mode": "metadata"})))
    assert started["success"], started
    assert world.pump(lambda: world.panel.jobs.wait(0)), "the run never ended"
    [run] = world.user_db.list_loop_runs()
    assert run["status"] == "finished" and run["items_done"] == 1, run
    assert not [e for e in world.events if e["kind"] == "ask_user"], "nothing was drawn"
    finished = [e for e in world.events if e.get("kind") == "tool_finished"
                and e.get("name") == TOOL_NAME]
    assert finished and finished[0]["code"] == ASK_USER_IN_RUN_CODE
    assert finished[0]["message"] == ASK_USER_IN_RUN_MESSAGE
