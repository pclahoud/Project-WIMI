"""The panel's two wire adapters, against httpx.MockTransport (#984 Wave 6).

No test here contacts a provider. Each one feeds a recorded-shape stream
through a MockTransport and checks what the adapter makes of it: SSE
framing, tool calls assembled across deltas, the request it sent, and every
failure mapped to a sentence that points at something real (#174).
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.assistant.providers import (
    CancelToken, Done, Failure, TextDelta, ToolCall, make_provider,
)
from app.assistant.providers._sse import iter_sse
from app.assistant.providers.errors import SETTINGS_PLACE
from tests.app._assistant_fakes import (
    TEST_KEY, ChunkStream, ScriptedTransport, anthropic_text_reply,
    anthropic_tool_reply, openai_text_reply, openai_tool_reply, sse,
)

pytestmark = pytest.mark.unit

TOOLS = [{"name": "propose_note", "description": "PROPOSE a note.",
          "input_schema": {"type": "object",
                           "properties": {"content_html": {"type": "string"}}}}]
HISTORY = [{"role": "user", "text": "Hello"}]


def collect(provider, messages=HISTORY, tools=TOOLS, cancel=None, system="sys"):
    async def go():
        out = []
        async for ev in provider.stream(messages, tools, cancel or CancelToken(),
                                        system=system):
            out.append(ev)
        return out
    return asyncio.run(go())


def anthropic(script, **kw):
    return make_provider("anthropic", "test-model", api_key=TEST_KEY,
                         transport=script.transport, **kw)


def openai(script, local=False):
    return make_provider("local" if local else "openai", "test-model",
                         api_key=None if local else TEST_KEY,
                         endpoint="http://127.0.0.1:9/v1" if local else None,
                         transport=script.transport)


# -- SSE framing --------------------------------------------------------------

def test_sse_framing_joins_data_lines_skips_comments_and_flushes_the_tail():
    async def lines():
        for line in [": keep-alive", "event: a", "data: one", "data: two", "",
                     "data:{\"x\":1}", "", "event: tail", "data: last"]:
            yield line
    async def go():
        return [ev async for ev in iter_sse(lines())]
    assert asyncio.run(go()) == [("a", "one\ntwo"), (None, '{"x":1}'), ("tail", "last")]


# -- Anthropic ----------------------------------------------------------------

def test_anthropic_streams_text_in_order_and_sends_the_documented_request():
    script = ScriptedTransport([anthropic_text_reply("Hel", "lo ", "there")])
    events = collect(anthropic(script))
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Hel", "lo ", "there"]
    assert isinstance(events[-1], Done) and events[-1].stop_reason == "end_turn"
    request = script.requests[0]
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == TEST_KEY
    assert request.headers["anthropic-version"] == "2023-06-01"
    body = script.bodies()[0]
    assert body["stream"] is True and body["model"] == "test-model"
    assert body["system"] == "sys"
    assert body["tools"][0]["input_schema"]["properties"]["content_html"]
    assert body["messages"] == [{"role": "user",
                                 "content": [{"type": "text", "text": "Hello"}]}]


def test_anthropic_assembles_a_tool_call_split_across_deltas():
    args = {"content_html": "<p>Preload is the stretch.</p>"}
    script = ScriptedTransport([anthropic_tool_reply("toolu_1", "propose_note",
                                                     args, text="Filing it.")])
    events = collect(anthropic(script))
    calls = [e for e in events if isinstance(e, ToolCall)]
    assert calls == [ToolCall("toolu_1", "propose_note", args)]
    assert isinstance(events[-1], Done) and events[-1].stop_reason == "tool_use"


def test_anthropic_wire_carries_tool_results_and_merges_user_turns():
    script = ScriptedTransport([anthropic_text_reply("ok")])
    history = [
        {"role": "user", "text": "first"},
        {"role": "assistant", "text": "", "tool_calls": [
            {"id": "t1", "name": "propose_note", "arguments": {"content_html": "x"}}]},
        {"role": "tool", "tool_call_id": "t1", "name": "propose_note",
         "content": "{\"status\": \"pending\"}", "is_error": False},
        {"role": "user", "text": "second"},
    ]
    collect(anthropic(script), messages=history)
    wire = script.bodies()[0]["messages"]
    assert [m["role"] for m in wire] == ["user", "assistant", "user"]
    assert wire[1]["content"] == [{"type": "tool_use", "id": "t1",
                                   "name": "propose_note",
                                   "input": {"content_html": "x"}}]
    assert wire[2]["content"][0]["type"] == "tool_result"
    assert wire[2]["content"][0]["tool_use_id"] == "t1"
    assert wire[2]["content"][1] == {"type": "text", "text": "second"}


def test_anthropic_mid_stream_overload_is_a_provider_side_sentence():
    script = ScriptedTransport([sse([
        ("message_start", {"type": "message_start", "message": {}}),
        ("error", {"type": "error", "error": {"type": "overloaded_error",
                                              "message": "Overloaded"}})])])
    events = collect(anthropic(script))
    assert isinstance(events[-1], Failure) and events[-1].code == "server_error"
    assert "again in a little while" in events[-1].message


# -- OpenAI-compatible --------------------------------------------------------

def test_openai_streams_text_and_sends_the_documented_request():
    script = ScriptedTransport([openai_text_reply("A", "B")])
    events = collect(openai(script))
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["A", "B"]
    assert isinstance(events[-1], Done) and events[-1].stop_reason == "stop"
    request = script.requests[0]
    assert str(request.url) == "https://api.openai.com/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {TEST_KEY}"
    body = script.bodies()[0]
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert body["tools"][0]["function"]["name"] == "propose_note"
    assert body["tools"][0]["function"]["parameters"]["type"] == "object"


def test_openai_assembles_tool_call_fragments_by_index():
    args = {"content_html": "<p>Afterload is the resistance.</p>"}
    script = ScriptedTransport([openai_tool_reply("call_9", "propose_note", args)])
    events = collect(openai(script))
    assert [e for e in events if isinstance(e, ToolCall)] == [
        ToolCall("call_9", "propose_note", args)]


def test_a_local_server_with_no_key_sends_no_authorization_and_no_id_is_tolerated():
    script = ScriptedTransport([sse([
        (None, {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"name": "list_exams", "arguments": "{}"}}]},
            "finish_reason": "tool_calls"}]})])])  # no [DONE], no id
    events = collect(openai(script, local=True))
    assert "authorization" not in script.requests[0].headers
    assert str(script.requests[0].url) == "http://127.0.0.1:9/v1/chat/completions"
    assert [e for e in events if isinstance(e, ToolCall)] == [
        ToolCall("call_0", "list_exams", {})]


def test_openai_wire_round_trips_tool_calls_and_results():
    script = ScriptedTransport([openai_text_reply("ok")])
    history = [
        {"role": "user", "text": "q"},
        {"role": "assistant", "text": "", "tool_calls": [
            {"id": "c1", "name": "list_exams", "arguments": {}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "list_exams",
         "content": "[]", "is_error": False},
    ]
    collect(openai(script), messages=history)
    wire = script.bodies()[0]["messages"][1:]
    assert wire[1]["tool_calls"][0]["function"] == {"name": "list_exams",
                                                    "arguments": "{}"}
    assert wire[2] == {"role": "tool", "tool_call_id": "c1", "content": "[]"}


# -- errors -------------------------------------------------------------------

@pytest.mark.parametrize("status,code,needle", [
    (401, "auth", SETTINGS_PLACE),
    (403, "forbidden", SETTINGS_PLACE),
    (404, "not_found", SETTINGS_PLACE),
    (429, "rate_limited", "send your message again"),
    (500, "server_error", "send your message again"),
    (529, "server_error", "send your message again"),
    (400, "bad_request", "max_tokens is too large"),
])
@pytest.mark.parametrize("which", ["anthropic", "openai"])
def test_an_error_status_becomes_a_sentence(which, status, code, needle):
    body = {"error": {"type": "x", "message": "max_tokens is too large"}}
    script = ScriptedTransport([httpx.Response(status, json=body)])
    provider = anthropic(script) if which == "anthropic" else openai(script)
    events = collect(provider)
    assert len(events) == 1 and isinstance(events[0], Failure), events
    failure = events[0]
    assert failure.code == code and failure.status == status
    assert needle.lower() in failure.message.lower(), failure.message
    assert TEST_KEY not in failure.message


def test_a_refused_key_never_says_try_again():
    """#174: retrying a refused key cannot work, so the sentence names the
    place the key is changed instead."""
    for which in ("anthropic", "openai"):
        script = ScriptedTransport([httpx.Response(401, json={})])
        provider = anthropic(script) if which == "anthropic" else openai(script)
        message = collect(provider)[0].message.lower()
        assert "again" not in message and "settings, then wimi" in message


@pytest.mark.parametrize("which", ["anthropic", "openai", "local"])
def test_a_network_error_names_what_to_check(which):
    script = ScriptedTransport([httpx.ConnectError("refused")])
    if which == "anthropic":
        provider = anthropic(script)
    else:
        provider = openai(script, local=(which == "local"))
    failure = collect(provider)[0]
    assert isinstance(failure, Failure) and failure.code == "unreachable"
    if which == "local":
        assert "start your model server" in failure.message.lower()
        assert "127.0.0.1:9" in failure.message
    else:
        assert "internet connection" in failure.message


@pytest.mark.parametrize("which,chunks", [
    ("anthropic", [b"event: content_block_delta\ndata: {not json\n\n"]),
    ("anthropic", anthropic_text_reply("cut")[:3]),  # ends with no message_stop
    ("openai", [b"data: {\"choices\": [{\"delta\": {\"content\": \"x\"}}]}\n\n"]),
    ("openai", sse([(None, {"choices": [{"index": 0, "delta": {"tool_calls": [
        {"index": 0, "id": "c", "function": {"name": "x", "arguments": "{\"a\": "}}]},
        "finish_reason": "tool_calls"}]}), (None, "[DONE]")])),
])
def test_a_malformed_stream_stops_with_a_sentence(which, chunks):
    script = ScriptedTransport([chunks])
    provider = anthropic(script) if which == "anthropic" else openai(script)
    events = collect(provider)
    assert isinstance(events[-1], Failure) and events[-1].code == "malformed"
    assert "Nothing was changed" in events[-1].message
    assert not any(isinstance(e, ToolCall) for e in events)


# -- cancel -------------------------------------------------------------------

@pytest.mark.parametrize("which", ["anthropic", "openai"])
def test_cancel_stops_the_stream_at_the_next_chunk_and_closes_it(which):
    pieces = [f"w{i} " for i in range(30)]
    chunks = (anthropic_text_reply(*pieces) if which == "anthropic"
              else openai_text_reply(*pieces))
    body = ChunkStream(chunks, pause=0.01)
    script = ScriptedTransport([body])
    provider = anthropic(script) if which == "anthropic" else openai(script)
    cancel = CancelToken()

    async def go():
        seen = []
        async for ev in provider.stream(HISTORY, TOOLS, cancel):
            seen.append(ev)
            if isinstance(ev, TextDelta) and len(seen) == 2:
                cancel.set()
        return seen
    seen = asyncio.run(go())
    texts = [e for e in seen if isinstance(e, TextDelta)]
    assert len(texts) == 2, seen
    assert not any(isinstance(e, (Done, Failure)) for e in seen)
    assert body.sent < len(chunks), "the whole stream was read after cancel"
    assert body.closed


def test_the_provider_repr_never_carries_the_key():
    script = ScriptedTransport([])
    for provider in (anthropic(script), openai(script)):
        assert TEST_KEY not in repr(provider)
