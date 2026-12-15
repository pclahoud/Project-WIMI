"""Anthropic's Messages API, streamed, on httpx (no vendor SDK).

``POST {base}/v1/messages`` with ``x-api-key`` and ``anthropic-version``,
``stream: true``. The reply is server-sent events:

* ``message_start``, ``ping`` -- nothing to show;
* ``content_block_start`` -- a ``text`` block, or a ``tool_use`` block
  carrying the call's ``id`` and ``name``;
* ``content_block_delta`` -- ``text_delta`` (shown at once) or
  ``input_json_delta`` (a fragment of the tool call's JSON arguments,
  gathered until the block stops);
* ``content_block_stop`` -- a ``tool_use`` block's arguments are complete;
* ``message_delta`` -- carries ``stop_reason``;
* ``message_stop`` -- the reply is finished;
* ``error`` -- an error part way through (``overloaded_error`` and friends).

Consecutive messages of one role are merged into one, because a cancelled
or failed turn can leave two user messages in a row.

A tool result carrying images (#1203 Wave 4 follow-up, :mod:`._images`)
becomes a ``tool_result`` whose ``content`` is the text block and then one
``image`` block per image (``source.type: base64``); a request whose images
are refused is sent again with the text alone.
"""
from __future__ import annotations

import json
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx

from ._http import stream_post
from ._sse import iter_sse
from ._images import stream_with_image_fallback, tool_images
from .base import CancelToken, Done, Event, TextDelta, ToolCall
from .errors import failure_for_status, malformed

__all__ = ["AnthropicProvider", "DEFAULT_BASE_URL", "to_wire_messages",
           "to_wire_tools"]

DEFAULT_BASE_URL = "https://api.anthropic.com"
API_VERSION = "2023-06-01"
MAX_TOKENS = 4096

#: The reasoning levels this adapter sends as ``output_config.effort`` (#1020).
ANTHROPIC_EFFORTS = ("low", "medium", "high")

#: A mid-stream ``error`` event's type, as the status it stands for.
_ERROR_STATUS = {
    "authentication_error": 401,
    "permission_error": 403,
    "not_found_error": 404,
    "rate_limit_error": 429,
    "overloaded_error": 529,
    "api_error": 500,
    "invalid_request_error": 400,
}


def to_wire_messages(messages: List[Dict[str, Any]],
                     images: bool = True) -> List[Dict[str, Any]]:
    """The Messages API's ``messages``. ``images=False`` leaves every tool
    result's images out, keeping its text."""
    out: List[Dict[str, Any]] = []
    for m in messages:
        role = m["role"]
        if role == "user":
            wire_role, blocks = "user", [{"type": "text", "text": m["text"]}]
        elif role == "assistant":
            wire_role, blocks = "assistant", []
            if m.get("text"):
                blocks.append({"type": "text", "text": m["text"]})
            for call in m.get("tool_calls") or []:
                blocks.append({"type": "tool_use", "id": call["id"],
                               "name": call["name"],
                               "input": call.get("arguments") or {}})
        elif role == "tool":
            content: Any = m.get("content") or ""
            pictures = tool_images(m) if images else []
            if pictures:
                content = ([{"type": "text", "text": content}] if content else []) + [
                    {"type": "image", "source": {"type": "base64",
                                                 "media_type": p["mime_type"],
                                                 "data": p["data"]}}
                    for p in pictures]
            wire_role, blocks = "user", [{
                "type": "tool_result", "tool_use_id": m["tool_call_id"],
                "content": content,
                "is_error": bool(m.get("is_error")),
            }]
        else:
            raise ValueError(f"unknown role {role!r}")
        if not blocks:
            continue
        if out and out[-1]["role"] == wire_role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": wire_role, "content": blocks})
    return out


def to_wire_tools(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"name": t["name"], "description": t.get("description") or "",
             "input_schema": t.get("input_schema") or {"type": "object"}}
            for t in tools]


async def parse_stream(lines: AsyncIterator[str], *, model: str,
                       endpoint: Optional[str]) -> AsyncIterator[Event]:
    blocks: Dict[int, Dict[str, Any]] = {}
    stop_reason: Optional[str] = None
    async for name, data in iter_sse(lines):
        obj = json.loads(data)
        kind = name or obj.get("type")
        if kind == "content_block_start":
            block = obj["content_block"]
            entry = {"type": block.get("type"), "id": block.get("id"),
                     "name": block.get("name"), "json": []}
            blocks[obj["index"]] = entry
            if block.get("type") == "text" and block.get("text"):
                yield TextDelta(block["text"])
        elif kind == "content_block_delta":
            delta = obj["delta"]
            if delta.get("type") == "text_delta":
                if delta.get("text"):
                    yield TextDelta(delta["text"])
            elif delta.get("type") == "input_json_delta":
                blocks[obj["index"]]["json"].append(delta.get("partial_json") or "")
        elif kind == "content_block_stop":
            entry = blocks.pop(obj["index"], None)
            if entry and entry["type"] == "tool_use":
                raw = "".join(entry["json"]).strip() or "{}"
                arguments = json.loads(raw)
                if not isinstance(arguments, dict) or not entry["id"] or not entry["name"]:
                    yield malformed()
                    return
                yield ToolCall(entry["id"], entry["name"], arguments)
        elif kind == "message_delta":
            stop_reason = (obj.get("delta") or {}).get("stop_reason") or stop_reason
        elif kind == "message_stop":
            yield Done(stop_reason)
            return
        elif kind == "error":
            err = obj.get("error") or {}
            status = _ERROR_STATUS.get(err.get("type"), 500)
            yield failure_for_status(status, kind="anthropic", endpoint=endpoint,
                                     model=model, detail=err.get("message"))
            return
        # message_start, ping and anything newer carry nothing to show.
    yield malformed()


class AnthropicProvider:
    kind = "anthropic"

    def __init__(self, api_key: str, model: str, *,
                 base_url: str = DEFAULT_BASE_URL,
                 transport: Optional[httpx.AsyncBaseTransport] = None,
                 reasoning_effort: Optional[str] = None):
        self._api_key = api_key
        #: Sent as ``output_config.effort`` when set (#1020). ``none`` has no
        #: Anthropic equivalent (current Claude models cannot stop thinking),
        #: so it is refused at save and never sent from here.
        self.reasoning_effort = (reasoning_effort
                                 if reasoning_effort in ANTHROPIC_EFFORTS else None)
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._transport = transport

    def __repr__(self) -> str:  # never the key
        return f"AnthropicProvider(model={self.model!r})"

    def stream(self, messages, tools, cancel: CancelToken, *,
               system: Optional[str] = None) -> AsyncIterator[Event]:
        return stream_with_image_fallback(
            self, messages,
            lambda images: self._stream(messages, tools, cancel, system, images))

    def _stream(self, messages, tools, cancel: CancelToken,
                system: Optional[str], images: bool) -> AsyncIterator[Event]:
        body: Dict[str, Any] = {
            "model": self.model, "max_tokens": MAX_TOKENS, "stream": True,
            "messages": to_wire_messages(messages, images),
        }
        if system:
            body["system"] = system
        if tools:
            body["tools"] = to_wire_tools(tools)
        if self.reasoning_effort:
            body["output_config"] = {"effort": self.reasoning_effort}
        headers = {"x-api-key": self._api_key, "anthropic-version": API_VERSION,
                   "content-type": "application/json"}
        return stream_post(
            url=f"{self.base_url}/v1/messages", headers=headers, body=body,
            transport=self._transport, kind=self.kind, endpoint=self.base_url,
            model=self.model, cancel=cancel,
            parse=lambda lines: parse_stream(lines, model=self.model,
                                             endpoint=self.base_url),
            reasoning=self.reasoning_effort)
