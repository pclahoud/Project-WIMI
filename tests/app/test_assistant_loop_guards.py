"""#1079, owner's loop fixes (comment 14666): the repetition guard, refs from
the page map, and trimming old page reads from what the model is sent.

The guard and the trim run without a window; refs are driven in the real
pane by ``test_browser_pane_control.py`` and their tool logic here, against
the stand-in window of ``test_browser_control.py``.
"""
from __future__ import annotations

import asyncio
import json
import threading

import pytest

from app.assistant.conversation import Conversation, superseded_line
from app.assistant.guard import STOP_AT, STUCK_MESSAGE, WARN_AT, WARN_NOTE, RepetitionGuard
from app.assistant.loop import STUCK_RESULT, TurnOutcome, run_turn
from app.assistant.providers.base import CancelToken, Done, ToolCall
from tests.app.test_browser_control import FakeDriver, _call, _wait_for, profile  # noqa: F401

pytestmark = pytest.mark.unit

MISS = json.dumps({"error": "Nothing on the page matches that.", "code": "not_found"})


# -- the guard, on its own ------------------------------------------------------------

def test_the_same_miss_warns_at_three_and_stops_at_five():
    guard = RepetitionGuard()
    results = [guard.check("bank_click", {"label": f"try {i}"}, MISS) for i in range(STOP_AT)]
    noted = [WARN_NOTE in content for content, _ in results]
    stuck = [s for _, s in results]
    assert WARN_AT == 3 and STOP_AT == 5
    assert noted == [False, False, True, False, False]
    assert stuck == [False, False, False, False, True]
    # The note goes inside the JSON, so the panel still draws the row.
    reply = json.loads(results[2][0])
    assert reply["code"] == "not_found" and reply["wimi_note"] == WARN_NOTE
    assert "read_bank_page" in WARN_NOTE and "ask the student" in WARN_NOTE


def test_a_find_that_finds_nothing_counts_as_a_miss_whatever_the_words():
    guard = RepetitionGuard()
    none = json.dumps({"ok": True, "total": 0, "matches": []})
    outcomes = [guard.check("bank_find", {"text": w}, none)[1]
                for w in ("next", "Next page", "continue", "forward", "go on")]
    assert outcomes == [False, False, False, False, True]


def test_the_same_call_with_the_same_answer_is_a_loop():
    guard = RepetitionGuard()
    same = json.dumps({"ok": True, "total": 1, "matches": [{"n": 1}]})
    assert [guard.check("bank_find", {"text": "x"}, same)[1] for _ in range(5)] == \
        [False] * 4 + [True]


def test_progress_is_not_a_loop():
    """Reading after every click, and clicking Next on a page whose title
    never changes but whose content does, are how a real task goes."""
    guard = RepetitionGuard()
    for i in range(20):
        click = json.dumps({"ok": True, "label": "Next", "title": "AMBOSS", "n": i})
        read = json.dumps({"kind": "bank_page", "host": "h", "text": f"Question {i}"})
        for name, args, content in (("bank_click", {"label": "Next"}, click),
                                    ("read_bank_page", {}, read)):
            content_out, stuck = guard.check(name, args, content)
            assert not stuck and WARN_NOTE not in content_out
    # Refusals of a different code do not add up either.
    for code in ("covered", "frame", "disabled", "gone", "stale_ref"):
        body = json.dumps({"error": "x", "code": code})
        assert guard.check("bank_click", {"label": code}, body) == (body, False)


def test_a_different_tool_keeps_its_own_count():
    guard = RepetitionGuard()
    for _ in range(4):
        guard.check("bank_click", {"label": "a"}, MISS)
    assert guard.check("bank_type", {"text": "x", "label": "a"}, MISS)[1] is False


# -- the guard in a turn ------------------------------------------------------------

class _Result:
    def __init__(self, text):
        self.content = [type("T", (), {"text": text})()]
        self.isError = False


class _Provider:
    """Asks for the same missing button every reply, two calls a reply."""

    def __init__(self):
        self.replies = 0

    def stream(self, messages, tools, cancel, *, system=None):
        self.replies += 1
        n = self.replies

        async def gen():
            yield ToolCall(f"a{n}", "bank_click", {"label": f"Next {n}"})
            yield ToolCall(f"b{n}", "list_exams", {})
            yield Done()
        return gen()


def _turn(guard_calls):
    conversation = Conversation()
    conversation.add_user("Go to the next question")
    events = []

    async def call_tool(name, args):
        guard_calls.append(name)
        return _Result(MISS if name == "bank_click" else json.dumps({"items": []}))

    outcome = asyncio.run(run_turn(
        provider=_Provider(), call_tool=call_tool, conversation=conversation,
        tools=[], cancel=CancelToken(), emit=events.append, step_cap=50))
    return outcome, conversation, events


def test_a_stuck_turn_ends_with_a_sentence_and_a_valid_conversation():
    calls = []
    outcome, conversation, _events = _turn(calls)
    assert outcome.state == TurnOutcome.STUCK == "stuck"
    assert outcome.message == STUCK_MESSAGE
    assert "stronger model" in STUCK_MESSAGE and "more detail" in STUCK_MESSAGE
    assert outcome.steps == STOP_AT, "five misses, one a reply"
    wire = conversation.wire()
    results = [m for m in wire if m["role"] == "tool"]
    asked = [c["id"] for m in wire if m["role"] == "assistant" for c in m["tool_calls"]]
    assert asked == [m["tool_call_id"] for m in results], "every call has a result"
    assert results[-1]["content"] == STUCK_RESULT, "the call after the fifth miss never ran"
    assert calls.count("bank_click") == STOP_AT and calls[-1] == "bank_click"
    clicks = [m["content"] for m in results if m["name"] == "bank_click"]
    assert [WARN_NOTE in c for c in clicks] == [False, False, True, False, False]


# -- trimming page reads from what the model is sent --------------------------------

def _read(host, text):
    return json.dumps({"kind": "bank_page", "host": host, "title": "T", "text": text,
                       "cut": False})


def _reading_conversation(reads, size=12000):
    conv = Conversation()
    conv.add_user("Work through the block")
    for i in range(reads):
        conv.add_assistant("", [{"id": f"r{i}", "name": "read_bank_page", "arguments": {}}])
        conv.add_tool_result(f"r{i}", "read_bank_page",
                             _read("next.amboss.com", f"Question {i}. " + "x" * size))
    conv.add_assistant("", [{"id": "m1", "name": "bank_snapshot", "arguments": {}}])
    conv.add_tool_result("m1", "bank_snapshot", json.dumps(
        {"ok": True, "host": "next.amboss.com", "items": [{"ref": "s1-1"}] * 50}))
    conv.add_assistant("", [{"id": "m2", "name": "bank_snapshot", "arguments": {}}])
    conv.add_tool_result("m2", "bank_snapshot", json.dumps(
        {"ok": True, "host": "next.amboss.com", "items": [{"ref": "s2-1"}] * 50}))
    return conv


def test_only_the_latest_read_and_map_go_whole_to_the_model():
    conv = _reading_conversation(4)
    sent = [m for m in conv.provider_wire() if m["role"] == "tool"]
    assert [m["content"] for m in sent[:3]] == [
        "[page read of next.amboss.com at step 1, superseded]",
        "[page read of next.amboss.com at step 2, superseded]",
        "[page read of next.amboss.com at step 3, superseded]"]
    assert json.loads(sent[3]["content"])["text"].startswith("Question 3.")
    assert sent[4]["content"] == "[page map of next.amboss.com at step 5, superseded]"
    assert "s2-1" in sent[5]["content"]


def test_what_is_kept_and_saved_is_not_trimmed():
    conv = _reading_conversation(4)
    conv.provider_wire()
    stored = [m["content"] for m in conv.wire() if m["role"] == "tool"]
    assert all("superseded" not in c for c in stored)
    assert json.loads(stored[0])["text"].startswith("Question 0.")
    reopened = Conversation.from_messages(conv.wire())
    assert reopened.wire() == conv.wire()


def test_a_refused_read_is_not_the_latest_read():
    conv = _reading_conversation(2)
    conv.add_assistant("", [{"id": "x", "name": "read_bank_page", "arguments": {}}])
    conv.add_tool_result("x", "read_bank_page", json.dumps({"error": "off"}), True)
    sent = [m for m in conv.provider_wire() if m["role"] == "tool"
            and m["name"] == "read_bank_page"]
    assert "superseded" in sent[0]["content"] and "Question 1." in sent[1]["content"]


def test_the_loop_sends_the_trimmed_copy():
    conv = _reading_conversation(3)
    seen = []

    class P:
        def stream(self, messages, tools, cancel, *, system=None):
            seen.append(messages)

            async def gen():
                yield Done()
            return gen()
    asyncio.run(run_turn(provider=P(), call_tool=None, conversation=conv, tools=[],
                         cancel=CancelToken(), emit=lambda e: None))
    tools = [m["content"] for m in seen[0] if m["role"] == "tool"]
    assert tools[0].startswith("[page read of") and "Question 2." in tools[2]


def test_tokens_saved_on_a_forty_read_conversation():
    """The figure the report quotes: 40 reads of a 12,000-character page,
    measured as characters / 4, the usual rough token count."""
    conv = _reading_conversation(40)
    whole = sum(len(json.dumps(m)) for m in conv.wire())
    sent = sum(len(json.dumps(m)) for m in conv.provider_wire())
    print(f"40 reads: {whole // 4:,} tokens whole, {sent // 4:,} sent, "
          f"{(whole - sent) // 4:,} saved ({100 * (whole - sent) / whole:.1f}%)")
    assert sent < whole * 0.05


def test_the_superseded_line_without_a_host():
    assert superseded_line("read_bank_page", "not json", 7) == "[page read at step 7, superseded]"


# -- refs, through the tools ----------------------------------------------------------

class RefDriver(FakeDriver):
    """Resolves a ref the way the pane does: good, stale or unknown."""

    def __init__(self, label="Next", **found):
        super().__init__(label=label, **found)

    def browser_action(self, action, args, timeout=None):
        if action == "resolve" and "ref" in (args.get("target") or {}):
            self.calls.append((action, args))
            ref = args["target"]["ref"]
            if ref.startswith("s1-"):
                return {"ok": False, "code": "stale_ref",
                        "message": "That ref is from an earlier map of the page. "
                                   "Map the page again with bank_snapshot."}
            if ref == "s2-99":
                return {"ok": False, "code": "bad_ref", "message": "There is no such ref."}
            return {"ok": True, "host": "bank.example", "title": "Block 3",
                    "label": self.label, "kind": "button", "editable": False,
                    "password": False, "dialog_text": "", "disabled": False, "count": 1,
                    **self.found}
        if action == "snapshot":
            self.calls.append((action, args))
            return {"ok": True, "host": "bank.example", "title": "Block 3", "snap": 2,
                    "total": 400, "items": [{"ref": f"s2-{i}", "kind": "button",
                                             "name": "B" * 200, "in_view": True}
                                            for i in range(1, 151)]}
        return super().browser_action(action, args, timeout)


def test_a_click_by_ref_is_rechecked_like_any_click(profile):  # noqa: F811
    driver = RefDriver(label="Go to next page")
    body = _call(profile, driver, "bank_click", {"ref": "s2-4"})
    assert body["ok"] and body["label"] == "Go to next page", body
    assert driver.calls == [("resolve", {"target": {"ref": "s2-4"}}),
                            ("click", {"expect_label": "Go to next page"})]


def test_a_stale_ref_is_refused_and_says_to_map_again(profile):  # noqa: F811
    driver = RefDriver()
    body = _call(profile, driver, "bank_click", {"ref": "s1-3"})
    assert body["code"] == "stale_ref" and "bank_snapshot" in body["error"], body
    assert "click" not in driver.actions()
    assert _call(profile, driver, "bank_click", {"ref": "s2-99"})["code"] == "bad_ref"


def test_an_irreversible_ref_still_asks(profile):  # noqa: F811
    driver = RefDriver(label="Submit answers", timeout=0.3)
    asked = []
    driver.confirmations.notify = asked.append
    body = _call(profile, driver, "bank_click", {"ref": "s2-7"})
    assert asked and asked[0]["label"] == "Submit answers"
    assert body["code"] == "not_answered" and "click" not in driver.actions()


def test_a_ref_and_a_label_together_are_refused(profile):  # noqa: F811
    driver = RefDriver()
    assert _call(profile, driver, "bank_click", {"ref": "s2-1", "label": "x"})["code"] == \
        "one_target"
    assert driver.calls == []


def test_typing_by_ref(profile):  # noqa: F811
    driver = RefDriver(label="Search", editable=True)
    body = _call(profile, driver, "bank_type", {"text": "beta", "ref": "s2-2"})
    assert body["ok"], body
    assert driver.actions()[:2] == ["resolve", "click"]


def test_the_map_is_capped_and_fits_the_reply(profile):  # noqa: F811
    from mcp_tools._paging import MAX_REPLY_BYTES
    from mcp_tools.bank_browser import SNAPSHOT_LIMIT
    driver = RefDriver()
    from tests.app._mcp_seed import call_text_in_memory
    from tests.app.test_browser_control import _server
    raw = asyncio.run(call_text_in_memory(_server(profile, driver), "bank_snapshot", {}))
    body = json.loads(raw)
    assert driver.calls == [("snapshot", {"limit": SNAPSHOT_LIMIT})] and SNAPSHOT_LIMIT == 150
    assert body["total"] == 400 and body["cut"] is True
    assert len(body["items"]) <= 150 and len(raw.encode("utf-8")) <= MAX_REPLY_BYTES
    assert all(len(i["name"]) <= 80 for i in body["items"])
    assert body["notice"] == "The assistant mapped the page on bank.example"


def test_the_tools_say_to_prefer_refs():
    from mcp.shared.memory import create_connected_server_and_client_session
    from app.assistant.client import panel_context
    from mcp_server import build_server
    server = build_server(panel_context(app_data_dir=".", profile_resolver=lambda: None,
                                        student_messages=[]))

    async def listed():
        async with create_connected_server_and_client_session(server) as client:
            return {t.name: t for t in (await client.list_tools()).tools}
    tools = asyncio.run(listed())
    assert "bank_snapshot" in tools
    for name in ("bank_click", "bank_type", "bank_scroll"):
        assert "ref" in tools[name].inputSchema["properties"], name
    assert "prefer" in tools["bank_click"].description.lower()
    assert "bank_snapshot" in tools["bank_click"].description
