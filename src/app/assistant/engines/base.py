"""The engine seam (#1193 Wave 1).

A *provider* streams one model reply; an *engine* runs a whole turn. WIMI's
own loop over a provider is :class:`app.assistant.engines.api.ApiEngine`;
an engine that runs the turn itself (the student's Claude or ChatGPT plan,
Waves 3 and 4) implements the same :class:`Engine` protocol, so
:class:`app.assistant.jobs.AssistantJobs` and
:class:`app.assistant.loop_runs.LoopRunDriver` do not learn which one ran.

The contract every engine keeps (the plan's *An engine seam, not a fourth
provider*): it returns a :class:`app.assistant.loop.TurnOutcome`, it emits
the same event dicts the panel draws (``text``, ``tool_started``,
``tool_finished``), and it records the turn in WIMI's own
:class:`app.assistant.conversation.Conversation`.

No Qt and no database.
"""
from __future__ import annotations

import json
from typing import (
    Any, Awaitable, Callable, Dict, List, Optional, Protocol, Tuple, runtime_checkable,
)

__all__ = ["CallTool", "Emit", "Engine", "OpenTools", "USAGE_LIMIT", "as_engine",
           "release_engine_state", "unwrap_result"]

#: The failure code of a turn the student's plan refused because its usage
#: limit is reached (#1193 Q6). A loop run pauses on it at once, with this
#: as its ``pause_reason``, and does not count the question as failed.
USAGE_LIMIT = "usage_limit"

def unwrap_result(text: str) -> str:
    """The tool's own reply when ``text`` is FastMCP's structured wrapper of
    it (#1264). A WIMI tool returns its reply as JSON text (``-> str``), and
    FastMCP also sends that text as ``structuredContent`` =
    ``{"result": "<the text>"}``. A plan engine can hand that wrapper over
    instead of the text: Codex reads it when no text block came, and
    Claude Code's hook can pass the structured form. Every reader of a reply
    (the action rows, the proposal summary, the repetition guard) looked for
    the reply's own keys in the wrapper and found none, so a failed click
    read "done" and a find with one match read "no matches". No WIMI tool
    replies with ``result`` as its only key, so the unwrap cannot take a
    real reply apart."""
    if not isinstance(text, str) or not text.startswith("{"):
        return text
    try:
        obj = json.loads(text)
    except ValueError:
        return text
    if isinstance(obj, dict) and set(obj) == {"result"} and isinstance(obj["result"], str):
        return obj["result"]
    return text


Emit = Callable[[Dict[str, Any]], None]
CallTool = Callable[[str, Dict[str, Any]], Awaitable[Any]]
#: Opens (or reuses) the conversation's MCP session and returns the tool
#: caller and the tool list. Called by an engine that needs them; the
#: session's life (one per conversation) stays with its caller.
OpenTools = Callable[[], Awaitable[Tuple[CallTool, List[Dict[str, Any]]]]]


@runtime_checkable
class Engine(Protocol):
    """Runs one turn. ``kind`` names the provider setting it serves."""

    kind: str

    async def run_turn(self, conversation, *, open_tools: OpenTools, cancel,
                       emit: Emit, system: Optional[str] = None,
                       step_cap: int, repeat_stop: Optional[int] = None):
        ...


async def release_engine_state(conversation) -> None:
    """Close what an engine kept open for ``conversation`` (#1193 Wave 3:
    the Claude engine's client, ``conversation.engine_state``), on the loop
    it was opened on. Nothing to do for an engine that keeps nothing, and
    never raises: a conversation that is being dropped must not fail the
    caller dropping it."""
    state = getattr(conversation, "engine_state", None)
    if state is None:
        return
    conversation.engine_state = None
    try:
        await state.aclose()
    except BaseException:  # noqa: BLE001 - closing is best effort
        pass


def as_engine(engine_or_provider) -> Engine:
    """An engine as given, or a bare provider wrapped in
    :class:`~app.assistant.engines.api.ApiEngine` (callers and tests that
    still hand over a provider keep working)."""
    if callable(getattr(engine_or_provider, "run_turn", None)):
        return engine_or_provider
    from .api import ApiEngine
    return ApiEngine(engine_or_provider)
