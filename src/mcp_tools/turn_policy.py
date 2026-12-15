"""The turn policy, applied by the server around each tool call (#1193 Wave 1).

An engine that runs the turn itself and cannot be hooked from Python (the
ChatGPT plan's Codex, Wave 4) still gets WIMI's step limit and repetition
guard, because the server applies them: ``ServerContext.turn_policy`` (see
:func:`mcp_tools.context.turn_policy_of`) is asked before every call and
handed every result, exactly as :func:`app.assistant.loop.run_turn` does
with its own policy.

* A refusal (past the cap, or after the guard ended the turn) comes back as
  an error result carrying the policy's sentence, and the tool does not run.
* A result goes through ``after_tool``: at the warning the guard's note is
  added (inside the JSON reply as ``wimi_note``), and once the guard says
  the turn is stuck every later call is refused.

Nothing changes while the context carries no policy, which is every context
until Wave 4: :func:`install` registers nothing then, and the wrapper passes
a call straight through whenever the policy callable answers ``None``.

The policy is duck-typed (``before_tool``, ``after_tool``), so this module
does not import ``app.assistant``.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

from mcp import types

from .context import turn_policy_of

__all__ = ["install"]


def _text_of(content) -> str:
    """The reply's text as WIMI's own loop reads it
    (``app.assistant.loop._result_text``): text blocks, newline-joined."""
    parts: List[str] = []
    for item in content or []:
        text = getattr(item, "text", None)
        if text is not None:
            parts.append(text)
    return "\n".join(parts)


def _normalise(results) -> types.CallToolResult:
    """FastMCP's return, in the shapes the low-level server accepts, as one
    ``CallToolResult``."""
    if isinstance(results, types.CallToolResult):
        return results
    if isinstance(results, tuple) and len(results) == 2:
        unstructured, structured = results
        return types.CallToolResult(content=list(unstructured),
                                    structuredContent=structured, isError=False)
    if isinstance(results, dict):
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(results, indent=2))],
            structuredContent=results, isError=False)
    return types.CallToolResult(content=list(results), isError=False)


def _restructured(original, text: str, content: str):
    """The structured reply for ``content``, the text with the guard's note,
    in the SAME shape as ``original`` (#1193 Wave 4). FastMCP wraps a tool's
    reply as ``{"result": ...}`` when its output schema needs it, and a client
    that validates the reply against the schema (the MCP SDK's does) refuses
    the unwrapped form: Wave 1 put the unwrapped note there, which the first
    real HTTP client, Wave 4's, rejected on the guard's third repeat."""
    if original is None:
        return None
    wrapped = isinstance(original, dict) and set(original) == {"result"}
    if wrapped and original["result"] == text:
        return {"result": content}  # a tool returning text (``-> str``): most of WIMI's
    try:
        before = json.loads(text)
        after = json.loads(content)
    except ValueError:
        return original  # a note added to plain text: the structure stands
    if before == original and isinstance(after, dict):
        return after
    if wrapped and original["result"] == before:
        return {"result": after}
    return original


def _error(text: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)],
                                isError=True)


def install(mcp, ctx) -> None:
    """Wrap ``mcp``'s tool calls with the context's turn policy, if it has
    one. Call after every tool is registered."""
    if getattr(ctx, "turn_policy", None) is None:
        return
    call_tool = mcp.call_tool

    async def guarded(name: str, arguments: Dict[str, Any]):
        policy = turn_policy_of(ctx)
        if policy is None:
            return await call_tool(name, arguments)
        refusal = policy.before_tool(name, arguments)
        if refusal is not None:
            return _error(refusal)
        try:
            result = _normalise(await call_tool(name, arguments))
        except Exception as exc:  # noqa: BLE001 - as the low-level server would
            result = _error(str(exc))
        text = _text_of(result.content)
        content, _stuck = policy.after_tool(name, arguments, text)
        if content == text:
            return result
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=content)],
            structuredContent=_restructured(result.structuredContent, text, content),
            isError=result.isError)

    # FastMCP registers its own call_tool with the low-level server when it
    # is built; this registers the wrapper in its place, the same way.
    mcp._mcp_server.call_tool(validate_input=False)(guarded)
