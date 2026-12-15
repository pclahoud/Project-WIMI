"""#1193 Wave 1: the engine seam and the turn policy.

* ``app.assistant.engines`` imports neither Qt nor ``database`` (read
  statically, as ``test_assistant_jobs`` does for the jobs module).
* :class:`TurnPolicy` counts steps and holds the repetition guard.
* :class:`ApiEngine` is WIMI's own loop, unchanged.
* A server whose context carries a turn policy refuses a call past the cap
  and notes a repeat, identically to :func:`app.assistant.loop.run_turn`.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Dict  # noqa: F401 - evaluated by FastMCP in a test below

import pytest

from app.assistant.conversation import Conversation
from app.assistant.engines import (
    COUNT_TOOL_CALLS, STEP_CAP_REFUSAL, STUCK_RESULT, ApiEngine, Engine, TurnPolicy,
    as_engine,
)
from app.assistant.guard import NEVER_STOP, STOP_AT, WARN_AT, RepetitionGuard, is_noted
from app.assistant.loop import TurnOutcome, run_turn, tools_for_provider
from app.assistant.providers.base import CancelToken, Done, TextDelta, ToolCall
from tests.app.test_assistant_jobs import FORBIDDEN, PKG, REPO, _closure

pytestmark = pytest.mark.unit

MISS = json.dumps({"error": "Nothing on the page matches that.", "code": "not_found"})


# -- imports --------------------------------------------------------------------

@pytest.mark.parametrize("module", ["__init__.py", "base.py", "api.py", "policy.py",
                                    "chatgpt_plan.py", "codex_scripted.py",
                                    "panel_endpoint.py"])
def test_the_engines_import_neither_qt_nor_database(module):
    modules, absolute = _closure(PKG / "engines" / module)
    bad = {name: str(where.relative_to(REPO)) for name, where in absolute.items()
           if name.split(".")[0] in FORBIDDEN}
    assert not bad, bad


def test_the_jobs_module_reaches_the_engines_and_still_no_qt():
    """Control for the sweep above: jobs now reaches the engine package, and
    the closure is still free of Qt and database."""
    modules, absolute = _closure(PKG / "jobs.py")
    assert PKG / "engines" / "__init__.py" in modules
    assert PKG / "engines" / "policy.py" in modules
    assert not [n for n in absolute if n.split(".")[0] in FORBIDDEN]


def test_the_server_wrapper_does_not_import_the_assistant():
    """The server applies a policy by duck type; mcp_tools stays out of
    app.assistant."""
    import ast
    tree = ast.parse((REPO / "src/mcp_tools/turn_policy.py").read_text(encoding="utf-8"))
    names = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    names += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    assert not [n for n in names if n.startswith("app")], names


# -- TurnPolicy -----------------------------------------------------------------

def test_reply_counting_stops_at_the_cap_and_never_past_it():
    policy = TurnPolicy(3)
    assert [policy.next_reply() for _ in range(5)] == [True, True, True, False, False]
    assert policy.steps == 3
    # Reply counting never refuses a tool call for the cap.
    assert policy.before_tool("x", {}) is None and policy.steps == 3


def test_tool_call_counting_refuses_past_the_cap():
    policy = TurnPolicy(2, counts=COUNT_TOOL_CALLS)
    assert policy.next_reply() is True  # a reply counts nothing here
    assert policy.before_tool("a", {}) is None
    assert policy.before_tool("b", {}) is None
    refusal = policy.before_tool("c", {})
    assert refusal == STEP_CAP_REFUSAL.format(cap=2) and "2 steps" in refusal
    assert "Continue" in refusal
    assert policy.capped and policy.steps == 2
    assert policy.next_reply() is False


def test_after_tool_is_the_repetition_guard():
    policy, guard = TurnPolicy(50), RepetitionGuard()
    for i in range(STOP_AT):
        assert policy.after_tool("bank_click", {"label": i}, MISS) == \
            guard.check("bank_click", {"label": i}, MISS)
    assert policy.stuck


def test_a_stuck_turn_refuses_every_later_call():
    policy = TurnPolicy(50, repeat_stop=2)
    policy.after_tool("bank_click", {}, MISS)
    assert policy.after_tool("bank_click", {}, MISS)[1] is True
    assert policy.before_tool("read_bank_page", {}) == STUCK_RESULT


def test_never_stop_never_ends_the_turn():
    policy = TurnPolicy(50, repeat_stop=NEVER_STOP)
    out = [policy.after_tool("bank_click", {}, MISS) for _ in range(12)]
    assert not any(stuck for _, stuck in out) and not policy.stuck
    assert is_noted(out[WARN_AT - 1][0])


def test_an_unknown_count_is_refused():
    with pytest.raises(ValueError):
        TurnPolicy(5, counts="minutes")


# -- the engine -----------------------------------------------------------------

class _Scripted:
    """A provider replying with each list in ``replies`` in turn."""
    kind, model = "local", "fake"

    def __init__(self, replies):
        self.replies = list(replies)

    def stream(self, messages, tools, cancel, *, system=None):
        reply = self.replies.pop(0) if self.replies else [TextDelta("done")]

        async def gen():
            for event in reply:
                yield event
            yield Done()
        return gen()


def _call(i, name="bank_find", args=None):
    return ToolCall(f"c{i}", name, args if args is not None else {"text": "next"})


def test_as_engine_wraps_a_provider_and_keeps_an_engine():
    provider = _Scripted([])
    engine = as_engine(provider)
    assert isinstance(engine, ApiEngine) and engine.provider is provider
    assert engine.kind == "local" and engine.model == "fake"
    assert as_engine(engine) is engine
    assert isinstance(engine, Engine)


def test_from_settings_builds_the_same_provider_make_provider_does():
    engine = ApiEngine.from_settings("local", "m", endpoint="http://127.0.0.1:1/v1")
    assert engine.kind == "local" and engine.model == "m"


def test_the_api_engine_runs_the_same_turn_run_turn_does():
    def replies():
        return [[_call(1, "t", {"a": 1})], [TextDelta("ok")]]

    async def call_tool(name, arguments):
        return SimpleNamespace(content=[SimpleNamespace(text='{"ok": true}')], isError=False)

    def run(direct):
        conversation, events = Conversation(), []
        conversation.add_user("hi")
        if direct:
            outcome = asyncio.run(run_turn(
                provider=_Scripted(replies()), call_tool=call_tool,
                conversation=conversation, tools=[], cancel=CancelToken(),
                emit=events.append, step_cap=5))
        else:
            async def open_tools():
                return call_tool, []
            outcome = asyncio.run(ApiEngine(_Scripted(replies())).run_turn(
                conversation, open_tools=open_tools, cancel=CancelToken(),
                emit=events.append, step_cap=5))
        return (outcome.state, outcome.steps), conversation.wire(), events

    assert run(direct=False) == run(direct=True)


# -- the server applies a policy, identically to run_turn -------------------------

def _server(turn_policy, calls):
    """A small server with the two kinds of tool the guard reads."""
    from mcp.server.fastmcp import FastMCP
    from mcp_tools import turn_policy as install_policy
    mcp = FastMCP("policy-test")

    @mcp.tool()
    def bank_find(text: str) -> dict:
        calls.append(("bank_find", text))
        return {"ok": True, "total": 0, "matches": []}

    @mcp.tool()
    def get_thing(n: int) -> str:
        calls.append(("get_thing", n))
        return json.dumps({"n": n})

    install_policy.install(mcp, SimpleNamespace(turn_policy=turn_policy))
    return mcp


@asynccontextmanager
async def _session(mcp):
    from mcp.shared.memory import create_connected_server_and_client_session
    async with create_connected_server_and_client_session(mcp._mcp_server) as session:
        yield session


def _text(result):
    return "\n".join(getattr(c, "text", "") for c in result.content)


def _through_run_turn(replies, *, step_cap=50, repeat_stop=None):
    """run_turn over the same server with no policy of its own: what the
    conversation records for each call, and what the server ran."""
    calls = []
    conversation = Conversation()
    conversation.add_user("go")

    async def go():
        async with _session(_server(None, calls)) as session:
            return await run_turn(
                provider=_Scripted(replies), call_tool=session.call_tool,
                conversation=conversation, tools=[], cancel=CancelToken(),
                emit=lambda e: None, step_cap=step_cap, repeat_stop=repeat_stop)

    outcome = asyncio.run(go())
    results = [(m["content"], m["is_error"]) for m in conversation.wire()
               if m.get("role") == "tool"]
    return outcome, results, calls


def _through_the_server(sequence, policy):
    calls = []

    async def go():
        async with _session(_server(policy, calls)) as session:
            out = []
            for name, args in sequence:
                result = await session.call_tool(name, args)
                out.append((_text(result), bool(result.isError)))
            return out

    return asyncio.run(go()), calls


@pytest.mark.parametrize("shape", ["text", "wrapped_dict", "plain_dict"])
def test_a_noted_reply_still_matches_the_tools_output_schema(shape):
    """#1193 Wave 4: the guard's note at the third repeat used to replace the
    structured reply with the unwrapped JSON, so a tool whose output FastMCP
    wraps as ``{"result": ...}`` (every ``-> str`` tool, most of WIMI's)
    answered with content its own schema refuses, and the MCP SDK's client,
    which validates, raised. Found by Wave 4's first real HTTP client."""
    from mcp.server.fastmcp import FastMCP
    from mcp_tools import turn_policy as install_policy
    mcp = FastMCP("shape-test")
    if shape == "text":
        @mcp.tool()
        def look() -> str:
            return json.dumps({"same": True})
    elif shape == "wrapped_dict":
        @mcp.tool()
        def look() -> Dict[str, Any]:
            return {"same": True}
    else:
        @mcp.tool()
        def look() -> dict:
            return {"same": True}
    install_policy.install(mcp, SimpleNamespace(
        turn_policy=TurnPolicy(50, counts=COUNT_TOOL_CALLS)))

    async def go():
        async with _session(mcp) as session:
            await session.list_tools()  # the client now knows the output schema
            return [await session.call_tool("look", {}) for _ in range(WARN_AT)]

    results = asyncio.run(go())  # raised "Invalid structured content" before
    noted = results[WARN_AT - 1]
    assert is_noted(_text(noted)) and not noted.isError
    structured = noted.structuredContent
    if shape == "text":
        assert structured == {"result": _text(noted)}
    elif shape == "wrapped_dict":
        assert structured["result"] == json.loads(_text(noted))
    else:
        assert structured is None  # a bare dict has no output schema: none either way


def test_the_wire_shape_the_comparison_reads():
    """Control: the conversation's tool rows carry content and is_error, so
    the comparisons below compare real text, not two empty lists."""
    outcome, results, calls = _through_run_turn([[_call(1)], [TextDelta("ok")]])
    assert outcome.state == TurnOutcome.DONE and len(results) == 1 and calls
    assert json.loads(results[0][0])["total"] == 0


def test_a_server_with_a_policy_notes_a_repeat_and_stops_like_run_turn():
    seven = [_call(i) for i in range(1, 8)]
    outcome, by_loop, loop_calls = _through_run_turn([seven])
    assert outcome.state == TurnOutcome.STUCK

    by_server, server_calls = _through_the_server(
        [("bank_find", {"text": "next"})] * 7, TurnPolicy(50, counts=COUNT_TOOL_CALLS))

    assert by_server == by_loop
    assert server_calls == loop_calls and len(server_calls) == STOP_AT
    assert is_noted(by_server[WARN_AT - 1][0]) and not is_noted(by_server[0][0])
    assert by_server[STOP_AT] == (STUCK_RESULT, True)


def test_the_repeat_stop_is_the_students_on_the_server_too():
    outcome, by_loop, _ = _through_run_turn([[_call(i) for i in range(1, 6)]],
                                            repeat_stop=3)
    by_server, calls = _through_the_server(
        [("bank_find", {"text": "next"})] * 5,
        TurnPolicy(50, repeat_stop=3, counts=COUNT_TOOL_CALLS))
    assert by_server == by_loop and len(calls) == 3


def test_a_server_with_a_policy_refuses_past_the_cap_like_run_turn():
    """One call per reply, so run_turn's step (a reply) and the server's (a
    call) are the same count: both let exactly the cap's calls run."""
    replies = [[_call(i, "get_thing", {"n": i})] for i in range(1, 6)]
    outcome, by_loop, loop_calls = _through_run_turn(replies, step_cap=3)
    assert outcome.state == TurnOutcome.STEP_CAP and len(loop_calls) == 3

    policy = TurnPolicy(3, counts=COUNT_TOOL_CALLS)
    by_server, server_calls = _through_the_server(
        [("get_thing", {"n": i}) for i in range(1, 6)], policy)
    assert server_calls == loop_calls
    assert by_server[:3] == by_loop
    refused = STEP_CAP_REFUSAL.format(cap=3)
    assert by_server[3:] == [(refused, True), (refused, True)]
    assert policy.capped


def test_no_policy_changes_nothing():
    """A context whose policy callable answers None, and one with no policy
    at all, serve the same replies (the wrapper is only installed when set)."""
    sequence = [("bank_find", {"text": "next"})] * 6
    plain, _ = _through_the_server(sequence, None)
    off, _ = _through_the_server(sequence, lambda: None)
    assert plain == off and not any(is_noted(text) for text, _ in plain)


def test_a_policy_callable_is_read_on_every_call():
    current = {"policy": None}
    sequence = [("get_thing", {"n": 1})] * 3
    current["policy"] = TurnPolicy(1, counts=COUNT_TOOL_CALLS)
    out, calls = _through_the_server(sequence, lambda: current["policy"])
    assert len(calls) == 1 and out[1][1] and out[2][1]


def test_the_real_server_carries_no_policy_by_default():
    from mcp_tools.context import ServerContext, turn_policy_of
    ctx = ServerContext(app_data_dir=REPO, profile_resolver=lambda: None, dev_tools=False)
    assert ctx.turn_policy is None and turn_policy_of(ctx) is None
    policy = TurnPolicy(1)
    ctx.turn_policy = policy
    assert turn_policy_of(ctx) is policy
    ctx.turn_policy = lambda: policy
    assert turn_policy_of(ctx) is policy


def test_tools_listed_through_a_policy_server_are_unchanged():
    async def go(policy):
        async with _session(_server(policy, [])) as session:
            return tools_for_provider(await session.list_tools())
    assert asyncio.run(go(TurnPolicy(1))) == asyncio.run(go(None))
