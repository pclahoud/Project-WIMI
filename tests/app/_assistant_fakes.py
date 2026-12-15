"""Shared fakes for the assistant panel tests (#984 Wave 6). No network:
every provider request goes to an ``httpx.MockTransport`` handler."""
from __future__ import annotations

import asyncio
import json
from typing import Iterable, List

import httpx

#: Never a real-looking secret (the task's rule): obviously a placeholder.
TEST_KEY = "test-key-not-real"


class ChunkStream(httpx.AsyncByteStream):
    """A response body delivered chunk by chunk, with an optional pause
    before each chunk after the first, so a test can act mid-stream."""

    def __init__(self, chunks: Iterable[bytes], pause: float = 0.0,
                 hold_after: int = -1):
        self.chunks = list(chunks)
        self.pause = pause
        self.hold_after = hold_after
        self.sent = 0
        self.closed = False

    async def __aiter__(self):
        for i, chunk in enumerate(self.chunks):
            if i and self.pause:
                await asyncio.sleep(self.pause)
            if i == self.hold_after:
                await asyncio.sleep(3600)
            self.sent += 1
            yield chunk

    async def aclose(self):
        self.closed = True


def sse(events: List[tuple]) -> List[bytes]:
    """``[(event_name_or_None, payload_obj_or_str), ...]`` as SSE chunks."""
    out = []
    for name, payload in events:
        data = payload if isinstance(payload, str) else json.dumps(payload)
        text = (f"event: {name}\n" if name else "") + f"data: {data}\n\n"
        out.append(text.encode())
    return out


def anthropic_text_reply(*pieces: str) -> List[bytes]:
    events = [("message_start", {"type": "message_start", "message": {}}),
              ("content_block_start", {"type": "content_block_start", "index": 0,
                                       "content_block": {"type": "text", "text": ""}})]
    for p in pieces:
        events.append(("content_block_delta", {
            "type": "content_block_delta", "index": 0,
            "delta": {"type": "text_delta", "text": p}}))
    events += [("content_block_stop", {"type": "content_block_stop", "index": 0}),
               ("message_delta", {"type": "message_delta",
                                  "delta": {"stop_reason": "end_turn"}}),
               ("message_stop", {"type": "message_stop"})]
    return sse(events)


def anthropic_tool_reply(call_id: str, name: str, arguments: dict,
                         text: str = "") -> List[bytes]:
    raw = json.dumps(arguments)
    half = len(raw) // 2
    events = [("message_start", {"type": "message_start", "message": {}})]
    index = 0
    if text:
        events += [("content_block_start", {"type": "content_block_start", "index": 0,
                                            "content_block": {"type": "text", "text": ""}}),
                   ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                            "delta": {"type": "text_delta", "text": text}}),
                   ("content_block_stop", {"type": "content_block_stop", "index": 0})]
        index = 1
    events += [
        ("content_block_start", {"type": "content_block_start", "index": index,
                                 "content_block": {"type": "tool_use", "id": call_id,
                                                   "name": name, "input": {}}}),
        ("content_block_delta", {"type": "content_block_delta", "index": index,
                                 "delta": {"type": "input_json_delta",
                                           "partial_json": raw[:half]}}),
        ("content_block_delta", {"type": "content_block_delta", "index": index,
                                 "delta": {"type": "input_json_delta",
                                           "partial_json": raw[half:]}}),
        ("content_block_stop", {"type": "content_block_stop", "index": index}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    return sse(events)


def openai_text_reply(*pieces: str) -> List[bytes]:
    events = [(None, {"choices": [{"index": 0, "delta": {"content": p}}]}) for p in pieces]
    events.append((None, {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}))
    events.append((None, "[DONE]"))
    return sse(events)


def openai_tool_reply(call_id: str, name: str, arguments: dict) -> List[bytes]:
    raw = json.dumps(arguments)
    half = len(raw) // 2
    return sse([
        (None, {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": call_id, "type": "function",
             "function": {"name": name, "arguments": ""}}]}}]}),
        (None, {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": raw[:half]}}]}}]}),
        (None, {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": raw[half:]}}]}}]}),
        (None, {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}),
        (None, "[DONE]"),
    ])


class ScriptedTransport:
    """A MockTransport whose replies are queued per request, recording each
    request's JSON body and headers."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if callable(reply):
            reply = reply(request)
        if isinstance(reply, httpx.Response):
            return reply
        if isinstance(reply, BaseException):
            raise reply
        stream = reply if isinstance(reply, ChunkStream) else ChunkStream(reply)
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=stream)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def bodies(self):
        return [json.loads(r.content) for r in self.requests]
