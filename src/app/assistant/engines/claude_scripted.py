"""A scripted stand-in for the Claude Agent SDK (#1193 Wave 3).

The rule of this wave: no test contacts Anthropic or runs a real ``claude``.
:class:`ScriptedSdk` is an :class:`~app.assistant.engines.claude_plan.SdkAdapter`
whose client plays a script instead of starting a program, and behaves like
the measured engine where WIMI depends on it (Wave 0 item 2):

* it serves the tools it is given: each scripted call goes through the
  ``PreToolUse`` hook, then **WIMI's real server** (the ``sdk`` server in the
  options, over the MCP SDK's in-memory streams, one session per client
  connection, as the real bridge holds one per ``Query``), then the
  ``PostToolUse`` hook, whose ``updatedMCPToolOutput`` replaces the reply and
  whose ``continue_=False`` ends the turn (``hook_stopped``);
* text comes as stream events, then as an ``AssistantMessage``; a call's
  result as a ``UserMessage`` holding a ``ToolResultBlock``; the turn ends
  with a ``ResultMessage``;
* ``max_turns`` counts model replies (``error_max_turns``);
* ``interrupt()`` ends the turn ``aborted_streaming`` or ``aborted_tools``,
  and a tool already running is not cancelled.

The message classes carry the SDK's names and the attributes the engine
reads, which is all it reads. Imported by tests and by the test-mode slot
``setClaudeEngineForTest``; it never starts a program and reads no token.

A script is a list of turns, one per ``query``; a turn is a list of
replies, each a dict:

``text``        the reply's text;
``tools``       ``[[name, arguments], ...]``, WIMI's names (the prefix is added);
``error``       an ``AssistantMessage.error`` (``rate_limit``, ``authentication_failed``...);
``rate_limit``  a ``RateLimitEvent``'s info, e.g. ``{"status": "rejected"}``;
``result``      fields of the turn's ``ResultMessage`` (``is_error``, ``api_error_status``...);
``hold``        wait after the text until the turn is interrupted.

No Qt and no database.
"""
from __future__ import annotations

import asyncio
import itertools
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .claude_plan import SERVER_NAME, TOOL_PREFIX, SdkAdapter, text_of

__all__ = ["ScriptedSdk"]


@dataclass
class TextBlock:
    text: str


@dataclass
class ToolUseBlock:
    id: str
    name: str
    input: Dict[str, Any]


@dataclass
class ToolResultBlock:
    tool_use_id: str
    content: Any = None
    is_error: Optional[bool] = None


@dataclass
class AssistantMessage:
    content: List[Any]
    model: str = "scripted"
    parent_tool_use_id: Optional[str] = None
    error: Optional[str] = None
    message_id: Optional[str] = None
    session_id: Optional[str] = None


@dataclass
class UserMessage:
    content: Any
    parent_tool_use_id: Optional[str] = None


@dataclass
class SystemMessage:
    subtype: str
    data: Dict[str, Any]


@dataclass
class StreamEvent:
    uuid: str
    session_id: str
    event: Dict[str, Any]
    parent_tool_use_id: Optional[str] = None


@dataclass
class RateLimitInfo:
    status: str
    resets_at: Optional[int] = None


@dataclass
class RateLimitEvent:
    rate_limit_info: RateLimitInfo
    uuid: str = "rate"
    session_id: str = ""


@dataclass
class ResultMessage:
    subtype: str
    duration_ms: int
    duration_api_ms: int
    is_error: bool
    num_turns: int
    session_id: str
    result: Optional[str] = None
    errors: Optional[List[str]] = None
    api_error_status: Optional[int] = None
    terminal_reason: Optional[str] = None


@dataclass
class ScriptedOptions:
    kwargs: Dict[str, Any] = field(default_factory=dict)

    def __getattr__(self, name):
        try:
            return self.__dict__["kwargs"][name]
        except KeyError:
            raise AttributeError(name) from None


@dataclass
class ScriptedMatcher:
    matcher: Optional[str] = None
    hooks: List[Any] = field(default_factory=list)
    timeout: Optional[float] = None


class ScriptedClient:
    """One connection: ``async with``, ``query``, ``receive_response``,
    ``interrupt``. Every query takes the next turn of the shared script."""

    def __init__(self, sdk: "ScriptedSdk", options: ScriptedOptions):
        self.sdk = sdk
        self.options = options
        self.index = len(sdk.clients)
        sdk.clients.append(self)
        self.session_id = options.kwargs.get("resume") or f"scripted-{self.index + 1}"
        self._queue: "asyncio.Queue[Any]" = asyncio.Queue()
        self._interrupted = asyncio.Event()
        self._producer: Optional[asyncio.Task] = None
        self._mcp = None
        self._mcp_cm = None
        self.connected = False
        self.closed = False
        self.interrupts = 0

    async def __aenter__(self):
        if self.sdk.fail_connect:
            raise RuntimeError("scripted connect failure")
        server = (self.options.kwargs.get("mcp_servers") or {}).get(SERVER_NAME, {}).get("instance")
        if server is not None:
            from mcp.shared.memory import create_connected_server_and_client_session  # noqa: PLC0415
            self._mcp_cm = create_connected_server_and_client_session(server)
            self._mcp = await self._mcp_cm.__aenter__()
        self.connected = True
        return self

    async def __aexit__(self, *exc):
        self.closed = True
        if self._producer is not None and not self._producer.done():
            self._producer.cancel()
        if self._mcp_cm is not None:
            await self._mcp_cm.__aexit__(None, None, None)
        return False

    async def query(self, prompt: str, session_id: str = "default") -> None:
        self.sdk.queries.append({"client": self.index, "prompt": prompt})
        turn = self.sdk.script.pop(0) if self.sdk.script else [{"text": "(nothing scripted)"}]
        self._interrupted = asyncio.Event()
        self._producer = asyncio.ensure_future(self._play(turn))

    async def interrupt(self) -> None:
        self.interrupts += 1
        self._interrupted.set()

    async def receive_response(self):
        while True:
            message = await self._queue.get()
            yield message
            if type(message).__name__ == "ResultMessage":
                return

    # -- the script ------------------------------------------------------------

    def _put(self, message) -> None:
        self._queue.put_nowait(message)

    def _result(self, replies: int, *, reason="completed", subtype="success",
                **fields) -> ResultMessage:
        values = dict(subtype=subtype, duration_ms=1, duration_api_ms=1,
                      is_error=False, num_turns=replies, session_id=self.session_id,
                      terminal_reason=reason)
        values.update(fields)
        return ResultMessage(**values)

    async def _hook(self, event: str, data: Dict[str, Any], call_id: str) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for matcher in (self.options.kwargs.get("hooks") or {}).get(event, []):
            for hook in matcher.hooks:
                answer = await hook(dict(data, hook_event_name=event), call_id, {"signal": None})
                out.update(answer or {})
        return out

    async def _play(self, turn: List[Dict[str, Any]]) -> None:
        self._put(SystemMessage("init", {"session_id": self.session_id,
                                         "mcp_servers": [{"name": SERVER_NAME,
                                                          "status": "connected"}]}))
        max_turns = self.options.kwargs.get("max_turns")
        replies = 0
        try:
            for reply in turn:
                if max_turns and replies >= max_turns:
                    self._put(self._result(replies, reason="max_turns",
                                           subtype="error_max_turns", is_error=True))
                    return
                replies += 1
                message_id = f"msg-{self.index}-{len(self.sdk.queries)}-{replies}"
                if reply.get("rate_limit"):
                    self._put(RateLimitEvent(RateLimitInfo(**reply["rate_limit"]),
                                             session_id=self.session_id))
                text = reply.get("text") or ""
                if text:
                    self._put(StreamEvent("s", self.session_id, {
                        "type": "message_start", "message": {"id": message_id}}))
                    for piece in (text[:len(text) // 2], text[len(text) // 2:]):
                        if piece:
                            self._put(StreamEvent("s", self.session_id, {
                                "type": "content_block_delta", "index": 0,
                                "delta": {"type": "text_delta", "text": piece}}))
                    self._put(AssistantMessage([TextBlock(text)], message_id=message_id,
                                               error=reply.get("error")))
                elif reply.get("error"):
                    self._put(AssistantMessage([TextBlock("")], message_id=message_id,
                                               error=reply.get("error")))
                if reply.get("hold"):
                    await self._interrupted.wait()
                if self._interrupted.is_set():
                    self._put(self._result(replies, reason="aborted_streaming",
                                           subtype="error_during_execution", is_error=True))
                    return
                if reply.get("result"):
                    self._put(self._result(replies, **reply["result"]))
                    return
                calls = []
                for n, (name, arguments) in enumerate(reply.get("tools") or []):
                    call_id = f"toolu_{self.index}_{len(self.sdk.queries)}_{replies}_{n}"
                    calls.append((call_id, TOOL_PREFIX + name, dict(arguments or {})))
                if not calls:
                    continue
                self._put(AssistantMessage([ToolUseBlock(c, n, a) for c, n, a in calls],
                                           message_id=message_id))
                stop = False
                for call_id, name, arguments in calls:
                    text, is_error, stop = await self._call(call_id, name, arguments)
                    self._put(UserMessage([ToolResultBlock(call_id, text, is_error)]))
                    if self._interrupted.is_set():
                        self._put(self._result(replies, reason="aborted_tools",
                                               subtype="error_during_execution", is_error=True))
                        return
                    if stop:
                        break
                if stop:
                    self._put(self._result(replies, reason="hook_stopped"))
                    return
            self._put(self._result(replies))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a scripted engine never raises into WIMI
            self._put(self._result(replies, subtype="error_during_execution", is_error=True,
                                   result=f"scripted failure: {type(exc).__name__}"))

    async def _call(self, call_id: str, name: str, arguments: Dict[str, Any]):
        data = {"tool_name": name, "tool_input": arguments, "tool_use_id": call_id}
        pre = await self._hook("PreToolUse", data, call_id)
        decision = (pre.get("hookSpecificOutput") or {}).get("permissionDecision")
        if decision == "deny":
            return (pre["hookSpecificOutput"].get("permissionDecisionReason") or "Denied.",
                    True, False)
        short = name[len(TOOL_PREFIX):]
        self.sdk.tool_calls.append((short, arguments))
        try:
            result = await self._mcp.call_tool(short, arguments)
        except Exception as exc:  # noqa: BLE001
            post = await self._hook("PostToolUseFailure", dict(data, error=str(exc)), call_id)
            return str(exc), True, post.get("continue_") is False
        response = {"content": [{"type": "text", "text": text_of(
            [getattr(c, "text", "") for c in result.content])}],
            "isError": bool(result.isError)}
        post = await self._hook("PostToolUse", dict(data, tool_response=response), call_id)
        updated = (post.get("hookSpecificOutput") or {}).get("updatedMCPToolOutput")
        text = text_of(updated if updated is not None else response)
        return text, bool(result.isError), post.get("continue_") is False


class ScriptedSdk(SdkAdapter):
    """The stand-in. ``script`` is consumed one turn per ``query``;
    ``options_seen`` and ``queries`` record what WIMI handed it."""

    def __init__(self, script: Optional[List[List[Dict[str, Any]]]] = None, *,
                 fail_connect: bool = False):
        self.script: List[List[Dict[str, Any]]] = list(script or [])
        self.fail_connect = fail_connect
        self.clients: List[ScriptedClient] = []
        self.queries: List[Dict[str, Any]] = []
        self.options_seen: List[Dict[str, Any]] = []
        self.tool_calls: List[Any] = []
        self._ids = itertools.count(1)
        super().__init__(self._make_options, ScriptedMatcher, self._make_client)

    def _make_options(self, **kwargs) -> ScriptedOptions:
        self.options_seen.append(kwargs)
        return ScriptedOptions(kwargs)

    def _make_client(self, options: ScriptedOptions) -> ScriptedClient:
        return ScriptedClient(self, options)
