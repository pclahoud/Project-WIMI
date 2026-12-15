"""OpenAI-compatible chat completions, streamed, on httpx (no vendor SDK).

One adapter for hosted OpenAI-style services and for every local model
server that speaks the same API (Ollama, LM Studio, ``llama-server``):
``POST {base}/chat/completions`` with ``stream: true`` and, when there is
a key, ``Authorization: Bearer``. The reply is server-sent ``data:``
lines, each a JSON chunk whose ``choices[0].delta`` carries ``content``
and/or ``tool_calls`` fragments, ended by ``data: [DONE]``.

A tool call arrives in pieces keyed by ``index``: the first piece usually
carries ``id`` and ``function.name``, later ones append to
``function.arguments`` (a JSON string). They are assembled per index and
emitted, in index order, when the reply finishes. Some local servers send
no ``id``; one is made up from the index so the result can be matched, and
some end without ``[DONE]`` after a ``finish_reason``, which is accepted.

A ``tool`` message's ``content`` can hold only text in this API, so a tool
result carrying images (#1203 Wave 4 follow-up, :mod:`._images`) keeps its
text there, and the images follow the run of tool messages as one ``user``
message of ``image_url`` parts (data URLs), introduced by a line saying they
come from WIMI and which call returned them, not from the student. A request
whose images are refused is sent again with the text alone.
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

__all__ = ["DEFAULT_HOSTED_BASE_URL", "DEFAULT_LOCAL_BASE_URL",
           "OpenAICompatibleProvider", "to_wire_messages", "to_wire_tools"]

DEFAULT_HOSTED_BASE_URL = "https://api.openai.com/v1"
#: Ollama's OpenAI-compatible address; LM Studio and llama-server use other
#: ports, which the student types in Settings.
DEFAULT_LOCAL_BASE_URL = "http://127.0.0.1:11434/v1"


def image_message(pictures: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The ``user`` message that carries tool results' images:
    ``pictures`` is ``[(call_id, name, image)]``."""
    calls = ", ".join(dict.fromkeys(f"{name} ({call_id})" for call_id, name, _ in pictures))
    parts: List[Dict[str, Any]] = [{"type": "text", "text": (
        f"WIMI, not the student: the image{'s' if len(pictures) > 1 else ''} "
        f"returned by {calls}.")}]
    for _call_id, _name, image in pictures:
        parts.append({"type": "image_url", "image_url": {
            "url": f"data:{image['mime_type']};base64,{image['data']}"}})
    return {"role": "user", "content": parts}


def to_wire_messages(messages: List[Dict[str, Any]],
                     system: Optional[str] = None,
                     images: bool = True) -> List[Dict[str, Any]]:
    """The chat completions ``messages``. ``images=False`` leaves every tool
    result's images out, keeping its text."""
    out: List[Dict[str, Any]] = []
    if system:
        out.append({"role": "system", "content": system})
    waiting: List[Any] = []
    for m in messages:
        role = m["role"]
        if role != "tool" and waiting:
            # Every tool message answering a reply must come straight after
            # it, so the images wait until that run of tool messages ends.
            out.append(image_message(waiting))
            waiting = []
        if role == "user":
            out.append({"role": "user", "content": m["text"]})
        elif role == "assistant":
            calls = m.get("tool_calls") or []
            if not m.get("text") and not calls:
                continue
            wire: Dict[str, Any] = {"role": "assistant",
                                    "content": m.get("text") or None}
            if calls:
                wire["tool_calls"] = [{
                    "id": c["id"], "type": "function",
                    "function": {"name": c["name"],
                                 "arguments": json.dumps(c.get("arguments") or {})},
                } for c in calls]
            out.append(wire)
        elif role == "tool":
            out.append({"role": "tool", "tool_call_id": m["tool_call_id"],
                        "content": m.get("content") or ""})
            if images:
                waiting.extend((m["tool_call_id"], m.get("name") or "tool", p)
                               for p in tool_images(m))
        else:
            raise ValueError(f"unknown role {role!r}")
    if waiting:
        out.append(image_message(waiting))
    return out


def to_wire_tools(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"type": "function", "function": {
        "name": t["name"], "description": t.get("description") or "",
        "parameters": t.get("input_schema") or {"type": "object"},
    }} for t in tools]


def _assembled(calls: Dict[int, Dict[str, Any]]):
    out = []
    for index in sorted(calls):
        c = calls[index]
        raw = "".join(c["args"]).strip() or "{}"
        arguments = json.loads(raw)
        if not isinstance(arguments, dict) or not c["name"]:
            return None
        out.append(ToolCall(c["id"] or f"call_{index}", c["name"], arguments))
    return out


async def parse_stream(lines: AsyncIterator[str]) -> AsyncIterator[Event]:
    calls: Dict[int, Dict[str, Any]] = {}
    finish: Optional[str] = None
    finished = False
    async for _name, data in iter_sse(lines):
        if data.strip() == "[DONE]":
            finished = True
            break
        obj = json.loads(data)
        if isinstance(obj, dict) and obj.get("error"):
            err = obj["error"]
            message = err.get("message") if isinstance(err, dict) else str(err)
            yield failure_for_status(500, kind="openai", endpoint=None,
                                     model="", detail=message)
            return
        for choice in obj.get("choices") or []:
            delta = choice.get("delta") or {}
            if delta.get("content"):
                yield TextDelta(delta["content"])
            for piece in delta.get("tool_calls") or []:
                index = piece.get("index", 0)
                entry = calls.setdefault(index, {"id": None, "name": None, "args": []})
                if piece.get("id"):
                    entry["id"] = piece["id"]
                fn = piece.get("function") or {}
                if fn.get("name"):
                    entry["name"] = fn["name"]
                if fn.get("arguments"):
                    entry["args"].append(fn["arguments"])
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
    if not finished and finish is None:
        yield malformed()
        return
    assembled = _assembled(calls)
    if assembled is None:
        yield malformed()
        return
    for call in assembled:
        yield call
    yield Done(finish)


class OpenAICompatibleProvider:
    def __init__(self, model: str, *, base_url: str, api_key: Optional[str] = None,
                 local: bool = False,
                 transport: Optional[httpx.AsyncBaseTransport] = None,
                 reasoning_effort: Optional[str] = None):
        self.kind = "local" if local else "openai"
        #: Sent as ``reasoning_effort`` when set (#1020); None sends nothing,
        #: because a server that does not know the field may refuse it.
        self.reasoning_effort = reasoning_effort or None
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key or None
        self._transport = transport

    def __repr__(self) -> str:  # never the key
        return f"OpenAICompatibleProvider(kind={self.kind!r}, model={self.model!r})"

    def stream(self, messages, tools, cancel: CancelToken, *,
               system: Optional[str] = None) -> AsyncIterator[Event]:
        return stream_with_image_fallback(
            self, messages,
            lambda images: self._stream(messages, tools, cancel, system, images))

    def _stream(self, messages, tools, cancel: CancelToken,
                system: Optional[str], images: bool) -> AsyncIterator[Event]:
        body: Dict[str, Any] = {
            "model": self.model, "stream": True,
            "messages": to_wire_messages(messages, system, images),
        }
        if tools:
            body["tools"] = to_wire_tools(tools)
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        headers = {"content-type": "application/json"}
        if self._api_key:
            headers["authorization"] = f"Bearer {self._api_key}"
        return stream_post(
            url=f"{self.base_url}/chat/completions", headers=headers, body=body,
            transport=self._transport, kind=self.kind, endpoint=self.base_url,
            model=self.model, cancel=cancel, parse=parse_stream,
            reasoning=self.reasoning_effort)
