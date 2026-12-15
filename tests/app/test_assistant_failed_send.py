"""A message whose turn failed before WIMI answered is not kept (#1105).

On machine B the owner's first send failed (no key saved), the owner fixed
the key and sent the same message again, and the saved conversation held it
twice in a row with nothing between, so the model was asked twice. The rule
now: a turn that FAILS with no assistant output takes its own user message
back out of the conversation, and ``turn_end`` hands the text back
(``unsent``) so the panel can drop its bubble and refill the message box.
Anything else keeps the message: a failure after WIMI said or did something,
any Stop, and a Continue (which adds no message of its own).
"""
from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

from app.assistant.jobs import AssistantJobs
from app.assistant.providers.base import Failure, TextDelta

pytestmark = pytest.mark.unit


class _Replies:
    """A provider giving one scripted reply per stream, in order."""
    kind, model = "local", "x"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.seen = []

    def stream(self, messages, tools, cancel, *, system=None):
        self.seen.append(messages)
        events = self.replies.pop(0)

        async def gen():
            for event in events:
                yield event
        return gen()


class _Hang:
    kind, model = "local", "x"

    def stream(self, messages, tools, cancel, *, system=None):
        async def gen():
            import asyncio
            await asyncio.sleep(3600)
            yield None
        return gen()


class _Session:
    async def list_tools(self):
        return type("R", (), {"tools": []})()

    async def call_tool(self, name, arguments):  # pragma: no cover
        raise AssertionError("no tool should be called")


@asynccontextmanager
async def _open(_conversation):
    yield _Session()


def _ends(events):
    return [e for e in events if e["kind"] == "turn_end"]


NO_KEY = [Failure("auth", "WIMI could not sign in to the model.")]


def test_a_resend_after_a_failed_send_reaches_the_model_once():
    events = []
    jobs = AssistantJobs(_open, events.append)
    provider = _Replies(NO_KEY, [TextDelta("Here it is.")])
    try:
        assert jobs.send("Explain DVT", provider)["ok"]
        assert jobs.wait(5)
        first = _ends(events)[-1]
        assert first["state"] == "failed"
        assert first.get("unsent") == "Explain DVT"
        # Nothing is left of the failed send: not in what is saved, not in
        # what the panel redraws, not in the words decision 14 checks.
        assert jobs.conversation.wire() == []
        assert jobs.transcript() == []
        assert jobs.student_messages() == []

        assert jobs.send("Explain DVT", provider)["ok"]
        assert jobs.wait(5)
        assert _ends(events)[-1]["state"] == "done"
        sent = provider.seen[-1]
        assert [m for m in sent if m["role"] == "user"] == [
            {"role": "user", "text": "Explain DVT"}]
        assert [m["role"] for m in jobs.conversation.wire()] == ["user", "assistant"]
    finally:
        jobs.shutdown()


def test_a_failed_send_later_in_a_conversation_drops_only_its_own_message():
    events = []
    jobs = AssistantJobs(_open, events.append)
    provider = _Replies([TextDelta("Hello.")], NO_KEY)
    try:
        jobs.send("hi", provider)
        assert jobs.wait(5)
        jobs.send("and now?", provider)
        assert jobs.wait(5)
        assert _ends(events)[-1].get("unsent") == "and now?"
        assert jobs.conversation.wire() == [
            {"role": "user", "text": "hi"},
            {"role": "assistant", "text": "Hello.", "tool_calls": []}]
    finally:
        jobs.shutdown()


def test_a_failure_after_wimi_has_said_something_keeps_the_message():
    events = []
    jobs = AssistantJobs(_open, events.append)
    provider = _Replies([TextDelta("Part of an answer"),
                         Failure("network", "The connection dropped.")])
    try:
        jobs.send("hi", provider)
        assert jobs.wait(5)
        end = _ends(events)[-1]
        assert end["state"] == "failed" and "unsent" not in end
        assert [m["role"] for m in jobs.conversation.wire()] == ["user", "assistant"]
    finally:
        jobs.shutdown()


def test_a_failed_continue_takes_no_student_message_away():
    events = []
    jobs = AssistantJobs(_open, events.append)
    provider = _Replies([TextDelta("Hello.")], NO_KEY)
    try:
        jobs.send("hi", provider)
        assert jobs.wait(5)
        assert jobs.continue_turn(provider)["ok"]
        assert jobs.wait(5)
        end = _ends(events)[-1]
        assert end["state"] == "failed" and "unsent" not in end
        assert [m["role"] for m in jobs.conversation.wire()] == ["user", "assistant"]
    finally:
        jobs.shutdown()


def test_a_stop_before_any_reply_keeps_the_message():
    """Stop is the student's choice, not a failure: their message stays."""
    events = []
    jobs = AssistantJobs(_open, events.append)
    try:
        jobs.send("hi", _Hang())
        assert jobs.cancel()
        assert jobs.wait(5)
        end = _ends(events)[-1]
        assert end["state"] == "cancelled" and "unsent" not in end
        assert jobs.student_messages() == ["hi"]
    finally:
        jobs.shutdown()
