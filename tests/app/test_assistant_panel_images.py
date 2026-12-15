"""#1203 Wave 4 follow-up, "Teach panel images" (owner, #1203 comment 16237).

The panel's own loop now gives the model a tool's image as an image, where
until this it passed only the text, so ``anki_view_image``'s picture never
reached the model. What is pinned here:

* the loop takes a result's image blocks, and only the LATEST batch's
  images go to the provider; an older reply keeps its text and one line
  saying its image is no longer shown (the #1079 page-read principle);
* nothing about an image beyond what was already there is in ``wire()``,
  which is what is saved (#1077), nor in a reopened conversation;
* each adapter's wire shape: Anthropic's ``tool_result`` carries image
  blocks; OpenAI-compatible tool messages stay text and a ``user`` message
  of ``image_url`` parts follows the run of tool messages;
* a provider that refuses images gets the text and no error (comment
  16237's analysis: "a provider that refuses images, which must get the
  text line and no error"), decided from its answer, never from a model
  list; the refusal is remembered so later requests go text-only;
* the Claude plan's guard note keeps the image block (``replace_text``);
* end to end, the real ``anki_view_image`` against the fake AnkiConnect.

No test contacts a provider or Anki: every request goes to a MockTransport
or to ``tests/_fake_ankiconnect.py``.
"""
from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace

import httpx
import pytest

from app.assistant.conversation import (
    MAX_KEPT_IMAGES, Conversation, image_superseded_line,
)
from app.assistant.loop import TurnOutcome, _result_images, run_turn
from app.assistant.providers import CancelToken, Done, Failure, TextDelta, make_provider
from app.assistant.providers import anthropic as anthropic_wire
from app.assistant.providers import openai_compat as openai_wire
from app.assistant.providers._images import (
    forget_image_refusals, has_images, images_refused,
)
from tests.app._assistant_fakes import (
    TEST_KEY, ScriptedTransport, anthropic_text_reply, anthropic_tool_reply,
    openai_text_reply,
)
from tests.app.test_mcp_anki_reads import PNG, _ctx, anki, world  # noqa: F401

pytestmark = pytest.mark.unit

B64 = base64.b64encode(PNG).decode("ascii")
META = json.dumps({"filename": "heart.png", "type": "image/png", "bytes": len(PNG)})


@pytest.fixture(autouse=True)
def _fresh_refusals():
    forget_image_refusals()
    yield
    forget_image_refusals()


def _image_result(data=B64, mime="image/png", text=META, error=False):
    return SimpleNamespace(
        content=[SimpleNamespace(type="image", data=data, mimeType=mime),
                 SimpleNamespace(type="text", text=text)],
        isError=error)


def _viewed(conv, call_id, step_text=""):
    conv.add_assistant(step_text, [{"id": call_id, "name": "anki_view_image",
                                    "arguments": {"filename": "heart.png"}}])
    conv.add_tool_result(call_id, "anki_view_image", META,
                         images=[{"mime_type": "image/png", "data": B64}])


# -- the loop and the conversation ----------------------------------------------------

def test_the_loop_reads_the_image_blocks_and_skips_other_types():
    result = SimpleNamespace(content=[
        SimpleNamespace(type="image", data=B64, mimeType="image/png"),
        SimpleNamespace(type="image", data=B64, mimeType="image/tiff"),
        SimpleNamespace(type="image", data="", mimeType="image/png"),
        SimpleNamespace(type="text", text=META)])
    assert _result_images(result) == [{"mime_type": "image/png", "data": B64}]
    assert _result_images(SimpleNamespace(content=None)) == []


def test_the_loop_sends_the_image_to_the_model_and_saves_none_of_it():
    conv = Conversation()
    conv.add_user("What does heart.png show?")
    seen = []

    class P:
        def stream(self, messages, tools, cancel, *, system=None):
            seen.append(messages)
            n = len(seen)

            async def gen():
                if n == 1:
                    from app.assistant.providers import ToolCall
                    yield ToolCall("v1", "anki_view_image", {"filename": "heart.png"})
                else:
                    yield TextDelta("A heart.")
                yield Done()
            return gen()

    async def call_tool(name, args):
        return _image_result()

    outcome = asyncio.run(run_turn(provider=P(), call_tool=call_tool, conversation=conv,
                                   tools=[], cancel=CancelToken(), emit=lambda e: None))
    assert outcome.state == TurnOutcome.DONE
    tool = [m for m in seen[1] if m["role"] == "tool"][0]
    assert tool["content"] == META
    assert tool["images"] == [{"mime_type": "image/png", "data": B64}]
    saved = json.dumps(conv.wire())
    assert B64 not in saved and '"images"' not in saved
    assert [m for m in conv.wire() if m["role"] == "tool"][0]["content"] == META


def test_only_the_latest_batch_goes_whole_and_older_ones_say_so():
    conv = Conversation()
    conv.add_user("Look at both")
    _viewed(conv, "v1")
    _viewed(conv, "v2")
    sent = [m for m in conv.provider_wire() if m["role"] == "tool"]
    assert "images" not in sent[0]
    assert sent[0]["content"] == META + "\n" + image_superseded_line(1, 1)
    assert sent[0]["content"].endswith(
        "[image from step 1, no longer shown; call the tool again to see it]")
    assert sent[1]["images"][0]["data"] == B64 and sent[1]["content"] == META
    # The older batch's bytes are let go, not only hidden.
    assert list(conv._images) == ["v2"]


def test_parallel_calls_in_one_reply_are_one_batch():
    conv = Conversation()
    conv.add_user("Look at both")
    conv.add_assistant("", [{"id": "a", "name": "anki_view_image", "arguments": {}},
                            {"id": "b", "name": "anki_view_image", "arguments": {}}])
    conv.add_tool_result("a", "anki_view_image", META,
                         images=[{"mime_type": "image/png", "data": B64}])
    conv.add_tool_result("b", "anki_view_image", META,
                         images=[{"mime_type": "image/jpeg", "data": B64}])
    sent = [m for m in conv.provider_wire() if m["role"] == "tool"]
    assert [m["images"][0]["mime_type"] for m in sent] == ["image/png", "image/jpeg"]


def test_a_failed_call_keeps_no_image_and_the_cap_holds():
    conv = Conversation()
    conv.add_user("x")
    conv.add_assistant("", [{"id": "e", "name": "anki_view_image", "arguments": {}}])
    conv.add_tool_result("e", "anki_view_image", "{}", is_error=True,
                         images=[{"mime_type": "image/png", "data": B64}])
    assert not conv.has_images() and not has_images(conv.provider_wire())
    many = [{"mime_type": "image/png", "data": B64}] * (MAX_KEPT_IMAGES + 3)
    conv.add_assistant("", [{"id": "m", "name": "anki_view_image", "arguments": {}}])
    conv.add_tool_result("m", "anki_view_image", META, images=many)
    sent = [m for m in conv.provider_wire() if m.get("images")]
    assert len(sent[0]["images"]) == MAX_KEPT_IMAGES


def test_a_reopened_conversation_has_no_images_and_no_marker():
    conv = Conversation()
    conv.add_user("x")
    _viewed(conv, "v1")
    reopened = Conversation.from_messages(json.loads(json.dumps(conv.wire())))
    sent = [m for m in reopened.provider_wire() if m["role"] == "tool"]
    assert sent[0]["content"] == META and "images" not in sent[0]


def test_conversations_without_images_are_sent_as_before():
    conv = Conversation()
    conv.add_user("x")
    conv.add_assistant("", [{"id": "l", "name": "list_exams", "arguments": {}}])
    conv.add_tool_result("l", "list_exams", "{}")
    assert conv.provider_wire() == conv.wire()


# -- the adapters' wire shapes ----------------------------------------------------------

def _wire_with_two_images():
    conv = Conversation()
    conv.add_user("Look")
    conv.add_assistant("", [{"id": "a", "name": "anki_view_image", "arguments": {}},
                            {"id": "b", "name": "list_exams", "arguments": {}},
                            {"id": "c", "name": "anki_view_image", "arguments": {}}])
    conv.add_tool_result("a", "anki_view_image", META,
                         images=[{"mime_type": "image/png", "data": B64}])
    conv.add_tool_result("b", "list_exams", "{}")
    conv.add_tool_result("c", "anki_view_image", META,
                         images=[{"mime_type": "image/webp", "data": B64}])
    return conv.provider_wire()


def test_anthropic_tool_result_carries_text_then_image_blocks():
    wire = anthropic_wire.to_wire_messages(_wire_with_two_images())
    results = [b for m in wire for b in m["content"] if b["type"] == "tool_result"]
    assert results[0]["content"] == [
        {"type": "text", "text": META},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                     "data": B64}}]
    assert results[1]["content"] == "{}"
    assert results[2]["content"][1]["source"]["media_type"] == "image/webp"
    bare = anthropic_wire.to_wire_messages(_wire_with_two_images(), images=False)
    assert all(isinstance(b["content"], str)
               for m in bare for b in m["content"] if b["type"] == "tool_result")


def test_openai_tool_messages_stay_together_and_the_images_follow_them():
    wire = openai_wire.to_wire_messages(_wire_with_two_images(), "sys")
    roles = [m["role"] for m in wire]
    assert roles == ["system", "user", "assistant", "tool", "tool", "tool", "user"]
    assert all(isinstance(m["content"], str) for m in wire if m["role"] == "tool")
    last = wire[-1]["content"]
    assert last[0]["type"] == "text"
    assert last[0]["text"].startswith("WIMI, not the student: the images returned by")
    assert "anki_view_image (a)" in last[0]["text"] and "(c)" in last[0]["text"]
    assert [p["image_url"]["url"][:22] for p in last[1:]] == [
        "data:image/png;base64,", "data:image/webp;base64"]
    assert last[1]["image_url"]["url"].endswith(B64)
    bare = openai_wire.to_wire_messages(_wire_with_two_images(), "sys", images=False)
    assert [m["role"] for m in bare][-1] == "tool"


def test_openai_images_come_before_the_next_message():
    conv = Conversation()
    conv.add_user("Look")
    _viewed(conv, "v1")
    conv.add_assistant("It is a heart.")
    conv.add_user("Thanks")
    roles = [m["role"] for m in openai_wire.to_wire_messages(conv.provider_wire())]
    assert roles == ["user", "assistant", "tool", "user", "assistant", "user"]


# -- a provider that takes images, and one that refuses them ----------------------------

def _messages():
    conv = Conversation()
    conv.add_user("Look")
    _viewed(conv, "v1")
    return conv.provider_wire()


def _collect(provider, messages):
    async def go():
        return [e async for e in provider.stream(messages, [], CancelToken(), system="s")]
    return asyncio.run(go())


def _anthropic(script):
    return make_provider("anthropic", "test-model", api_key=TEST_KEY,
                         transport=script.transport)


def _openai(script, kind="openai"):
    return make_provider(kind, "test-model", api_key=None if kind == "local" else TEST_KEY,
                         endpoint="http://127.0.0.1:9/v1" if kind == "local" else None,
                         transport=script.transport)


def _carries_image(body) -> bool:
    return B64 in json.dumps(body)


def test_anthropic_sends_the_image_when_it_is_taken():
    script = ScriptedTransport([anthropic_text_reply("A heart.")])
    events = _collect(_anthropic(script), _messages())
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["A heart."]
    assert len(script.requests) == 1 and _carries_image(script.bodies()[0])


@pytest.mark.parametrize("which", ["anthropic", "openai", "local"])
def test_a_provider_that_refuses_images_gets_the_text_and_no_error(which):
    refusal = httpx.Response(400, json={"error": {"message": "image input is not supported"}})
    reply = anthropic_text_reply("A heart.") if which == "anthropic" \
        else openai_text_reply("A heart.")
    script = ScriptedTransport([refusal, reply, reply])
    provider = _anthropic(script) if which == "anthropic" else _openai(script, which)
    events = _collect(provider, _messages())
    assert not any(isinstance(e, Failure) for e in events), events
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["A heart."]
    first, second = script.bodies()
    assert _carries_image(first) and not _carries_image(second)
    assert '\\"filename\\": \\"heart.png\\"' in json.dumps(second), \
        "the text reply still goes"
    # Remembered: the next request goes text-only from the start, one request.
    assert images_refused(provider)
    _collect(provider, _messages())
    assert len(script.requests) == 3 and not _carries_image(script.bodies()[2])


def test_a_refusal_that_is_not_about_the_images_is_shown_and_not_remembered():
    bad = httpx.Response(400, json={"error": {"message": "max_tokens is too large"}})
    script = ScriptedTransport([bad, bad])
    provider = _anthropic(script)
    events = _collect(provider, _messages())
    assert len(events) == 1 and isinstance(events[0], Failure)
    assert "max_tokens is too large" in events[0].message
    assert not images_refused(provider)


def test_a_local_server_error_is_retried_without_images_but_a_hosted_one_is_not():
    err = httpx.Response(500, json={"error": {"message": "image input is not supported"}})
    local = ScriptedTransport([err, openai_text_reply("ok")])
    events = _collect(_openai(local, "local"), _messages())
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["ok"]
    hosted = ScriptedTransport([err])
    events = _collect(_openai(hosted), _messages())
    assert len(hosted.requests) == 1 and events[0].code == "server_error"


def test_a_request_without_images_is_never_retried():
    script = ScriptedTransport([httpx.Response(400, json={"error": {"message": "no"}})])
    conv = Conversation()
    conv.add_user("Hello")
    events = _collect(_anthropic(script), conv.provider_wire())
    assert len(script.requests) == 1 and isinstance(events[0], Failure)


# -- the Claude plan's guard note ---------------------------------------------------------

def test_the_claude_plans_guard_note_keeps_the_image_block():
    from app.assistant.engines.claude_plan import replace_text
    image = {"type": "image", "data": B64, "mimeType": "image/png"}
    out = replace_text({"content": [image, {"type": "text", "text": META}],
                        "isError": False}, META + " noted")
    assert out["content"] == [{"type": "text", "text": META + " noted"}, image]
    assert replace_text([{"type": "text", "text": "a"}], "b") == [{"type": "text", "text": "b"}]
    assert replace_text("a", "b") == "b"


# -- end to end: the real tool, the fake Anki, the panel's loop -----------------------------

def test_anki_view_image_reaches_the_model_as_an_image(world):  # noqa: F811
    from mcp import types
    from mcp.shared.memory import create_connected_server_and_client_session

    from mcp_server import build_server
    script = ScriptedTransport([
        anthropic_tool_reply("v1", "anki_view_image", {"filename": "heart.png"}),
        anthropic_text_reply("A small heart.")])
    conv = Conversation()
    conv.add_user("What is in heart.png?")

    async def go():
        server = build_server(_ctx(world, "panel"))
        async with create_connected_server_and_client_session(
                server, client_info=types.Implementation(name="WIMI", version="1")) as c:
            return await run_turn(provider=_anthropic(script), call_tool=c.call_tool,
                                  conversation=conv, tools=[], cancel=CancelToken(),
                                  emit=lambda e: None)
    outcome = asyncio.run(go())
    assert outcome.state == TurnOutcome.DONE, outcome.message
    second = script.bodies()[1]
    result = [b for m in second["messages"] for b in m["content"]
              if b["type"] == "tool_result"][0]
    image = [b for b in result["content"] if b["type"] == "image"][0]
    assert image["source"]["media_type"] == "image/png"
    assert base64.b64decode(image["source"]["data"]) == PNG
    assert B64 not in json.dumps(conv.wire())
