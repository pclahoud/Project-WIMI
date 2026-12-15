"""#1264: on a Claude or ChatGPT plan the panel's action rows contradicted
the tool results (a failed click read "done", a find with one match read
"no matches", a map of 16 controls read "0 elements").

A WIMI tool returns its reply as JSON text, and FastMCP also sends it as
``structuredContent = {"result": "<the text>"}``. When a plan engine handed
that wrapper over, ``finished_action`` found none of the reply's keys. These
tests take the wrapper from a real FastMCP call, so they follow FastMCP if
its shape changes, and put it through each engine's reply reader.
"""
from __future__ import annotations

import asyncio
import json

from mcp.server.fastmcp import FastMCP

from app.assistant.actions import finished_action
from app.assistant.engines.base import unwrap_result
from app.assistant.engines.chatgpt_plan import _text_of_result
from app.assistant.engines.claude_plan import text_of
from mcp_tools.bank_browser import _error

FIND_ONE = json.dumps({"ok": True, "action": "find", "host": "bank.example",
                       "total": 1, "matches": [{"text": "Next"}]})
SNAPSHOT_16 = json.dumps({"ok": True, "action": "snapshot", "host": "bank.example",
                          "total": 16, "items": [{"ref": f"s1-{i}"} for i in range(16)]})
CLICK_FAILED = _error("no_match", "No matching button.")


def _structured(reply: str):
    """The (content, structuredContent) FastMCP sends for a ``-> str`` tool."""
    mcp = FastMCP("probe")

    @mcp.tool()
    def probe() -> str:
        return reply

    content, structured = asyncio.run(mcp.call_tool("probe", {}))
    assert structured == {"result": reply}, "FastMCP's wrapper changed shape"
    return [c.model_dump() for c in content], structured


def _row(name, text, args=None):
    return finished_action(name, args or {}, text, False)["action"]


def _readers(reply: str):
    """Every way a plan engine can be handed ``reply``, read back as text."""
    content, structured = _structured(reply)
    yield "claude: structured dict", text_of(structured)
    yield "claude: structured as JSON text", text_of(json.dumps(structured))
    yield "claude: result with content", text_of({"content": content,
                                                  "structuredContent": structured})
    yield "codex: structured only", _text_of_result(
        {"result": {"content": [], "structuredContent": structured}})[0]
    yield "codex: content blocks", _text_of_result(
        {"result": {"content": content, "structuredContent": structured}})[0]


def test_a_find_with_one_match_reads_one_match_on_every_path():
    for path, text in _readers(FIND_ONE):
        assert _row("bank_find", text, {"text": "Next"})["result"] == "1 match", path


def test_a_map_of_sixteen_controls_reads_sixteen_on_every_path():
    for path, text in _readers(SNAPSHOT_16):
        assert _row("bank_snapshot", text)["result"].startswith("16 elements"), path


def test_a_failed_click_reads_as_an_error_on_every_path():
    for path, text in _readers(CLICK_FAILED):
        row = _row("bank_click", text, {"name": "Next"})
        assert row["state"] == "error", (path, row)
        assert row["result"] != "done", path


def test_the_unwrapped_text_is_the_tools_own_reply():
    for path, text in _readers(FIND_ONE):
        assert json.loads(text) == json.loads(FIND_ONE), path


def test_a_real_reply_is_never_taken_apart():
    # A reply with other keys beside "result" (a proposal's), a non-string
    # "result", plain text and broken JSON all pass through unchanged.
    applied = json.dumps({"status": "applied", "result": "ok", "proposal_id": 3})
    for text in (applied, json.dumps({"result": {"a": 1}}), "plain words", "{not json"):
        assert unwrap_result(text) == text
