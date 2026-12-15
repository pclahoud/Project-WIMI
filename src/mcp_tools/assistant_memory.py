"""The in-app assistant's memory tools (#1089).

Owner, 2026-11-21: the assistant remembers things per question bank, per
exam and in general ("as it goes through each question bank, it remembers
what to do to get certain extractions so that it can take less tokens"),
stored in the profile's SQLite file so it travels in a ``.wimi``. Default
taken for what the owner left open, recorded on #1089: the assistant saves
a memory on its own (no proposal), every memory is listed in Settings,
Assistant, where the student edits or deletes it, and a memory never holds
a key, password or token.

Three tools, registered on every transport with a window
(``mcp_tools.pane_access.PANE_TRANSPORTS``: the panel and, since #1104, the
in-app SSE / Streamable HTTP server; never stdio), **and only when the
context carries a memory hop** (``ServerContext.memory``). Owner,
2026-11-23 (#1104): *"Memory: shared"*, so an outside client writes the
same memories as the panel:

* ``remember(scope, text, bank_id?, exam_id?)``: a bank or exam memory
  without an id is about the bank open in the pane, or the exam the entry
  form is on, as the panel read them at Send;
* ``update_memory(memory_id, text)``;
* ``forget_memory(memory_id)``.

They do not write here. Each hands ``(op, args)`` to ``ctx.memory``, which
the panel (``AssistantPanelBridge``) runs on WIMI's GUI thread through the
window's own connection, into the profile the conversation began in; for an
outside client the in-app server's hop (``McpServerBridgeMixin._outside_memory_hop``)
does the same into the profile that was open when the call arrived. So no
write happens on the server's (or the jobs) thread, the read-only reader stays
read-only and the proposal writer's authorizer stays two tables wide. The
rules -- scopes, the 500-character and 20-per-scope caps, the refusal of
anything that looks like a secret -- are the database mixin's
(``database.domains.assistant_memories``), so Settings and the tools meet
the same ones. Reading the memories needs no tool: the panel puts them in
the system prompt at Send (``app.assistant.memory.memory_note``).

The panel's action row ("Remembered for AMBOSS") is drawn from each
reply. A memory saved or edited after the assistant read or controlled the
question bank page since the student's last message waits for the
student's Allow in the panel (owner, 2026-11-21: "Ask me for those"); the
reply then says ``saved: true``, or ``saved: false`` with why
(``not_allowed``, or ``waiting_for_student`` when the wait ended unanswered:
since #1117 the prompt has no time limit and an unanswered memory is kept,
waiting, and asked again in the panel and Settings). An outside client has no
messages WIMI can see, so for it the rule reads "since this connection
first read or controlled the page", and the Allow is on the pane's activity
bar (``app.outside_activity``).

Reading them is ``list_memories``, on EVERY transport (owner, 2026-11-21:
"yes" to "outside apps can read memories"): an outside client such as
Claude Desktop sees what WIMI's assistant has learnt, through the server's
read-only reader, in the usual paged envelope. Writing was the panel's
alone until #1104.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

import anyio
from mcp.server.fastmcp import FastMCP

from mcp_tools._common import BadArgument, call
from mcp_tools._paging import page_of
from mcp_tools.context import ServerContext
from mcp_tools.pane_access import PANE_TRANSPORTS, client_name, is_outside, session_key

__all__ = ["READ_TOOL", "TOOL_NAMES", "memory_item", "register"]

#: The writes: the panel's and, since #1104, the in-app server's; never
#: stdio's. Not reads of the profile, so the stdio read sweep never sees them.
TOOL_NAMES = ("remember", "update_memory", "forget_memory")

#: The read, on every transport.
READ_TOOL = "list_memories"


def memory_item(row) -> Dict[str, Any]:
    """One memory as ``list_memories`` gives it."""
    out = {"id": row["id"], "scope": row["scope"], "text": row["text"],
           "created_at": row["created_at"], "updated_at": row["updated_at"],
           "last_used_at": row["last_used_at"]}
    if row["scope"] == "bank":
        out["question_source_id"] = row["question_source_id"]
        out["bank_name"] = row["bank_name"]
    elif row["scope"] == "exam":
        out["exam_context_id"] = row["exam_context_id"]
        out["exam_name"] = row["exam_name"]
    return out

_TIMEOUT_S = 10.0

_COMMON = (
    " A memory is your own short note (at most 500 characters), never the "
    "student's words; never save a key, password, token or anything private "
    "about the student's accounts. The student can edit or delete every "
    "memory in Settings, Assistant.")


def _error(code: str, message: str) -> str:
    return json.dumps({"error": message, "code": code}, indent=2)


def _reply(result: Dict[str, Any]) -> str:
    if not result.get("ok"):
        out = {"error": result.get("message") or "WIMI did not change that memory.",
               "code": result.get("code") or "refused"}
        if "saved" in result:
            out["saved"] = bool(result["saved"])
        if result.get("asked_again"):
            out["asked_again"] = True  # #1117: kept, waiting, asked again
        return json.dumps(out, indent=2)
    out = {k: v for k, v in result.items() if k != "ok"}
    out["ok"] = True
    return json.dumps(out, indent=2, ensure_ascii=False)


def _optional_int(value: Any) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def register(mcp: FastMCP, ctx: ServerContext) -> None:
    """Add ``list_memories`` everywhere, and the three writes on every
    transport with a window and a memory hop (#1104)."""

    @mcp.tool(name=READ_TOOL)
    def list_memories(scope: Optional[str] = None,
                      question_source_id: Optional[int] = None,
                      exam_context_id: Optional[int] = None,
                      limit: Optional[int] = None,
                      offset: Optional[int] = None) -> str:
        """What WIMI's own assistant remembers: short notes it saved for
        itself, each kept for one question bank (scope 'bank',
        question_source_id), one exam (scope 'exam', exam_context_id) or in
        general (scope 'general'). Leave the filters out for every memory.
        Read only. Saving, editing and forgetting are remember,
        update_memory and forget_memory, in WIMI's panel and for an app
        connected to the server WIMI runs while it is open; the student
        edits them in Settings, Assistant. A memory is the assistant's
        note, never the student's words."""
        def read(db):
            if scope not in (None, "", "bank", "exam", "general"):
                raise BadArgument(f"scope is 'bank', 'exam' or 'general', not {scope!r}.")
            return page_of([
                memory_item(r) for r in db.list_assistant_memories(
                    scope or None, bank_id=question_source_id, exam_id=exam_context_id)
            ], limit, offset)
        return call(ctx, read)

    if ctx.transport not in PANE_TRANSPORTS or ctx.memory is None:
        return

    async def run(op: str, args: Dict[str, Any]) -> str:
        memory = ctx.memory
        if is_outside(ctx):
            # Who is asking, for the outside hop's bar prompt and its
            # "has this connection touched the pane" rule. Display and
            # bookkeeping only: the name decides nothing.
            args = dict(args, _who={"client": client_name(mcp),
                                    "session": session_key(mcp)})
        try:
            result = await anyio.to_thread.run_sync(lambda: memory(op, args))
        except Exception:  # noqa: BLE001 - a tool must answer
            return _error("memory_failed",
                          "WIMI could not reach its memory just now. Try again in a moment.")
        return _reply(result if isinstance(result, dict) else {})

    @mcp.tool(name="remember", description=(
        "Save something to remember in later conversations, so you need not "
        "work it out again: how a question bank's pages or results tables "
        "read, what the student asked you to do or not do, a fact about an "
        "exam. scope is 'bank' (one question bank; bank_id, or the bank open "
        "in the pane when left out), 'exam' (one exam; exam_id, or the exam "
        "the entry form is on when left out) or 'general'. Your memories are "
        "in your instructions with their ids at the start of each "
        "conversation; update or forget one rather than saving a second "
        "that says the same. At most 20 per bank, per exam and in general. "
        "After you have read or controlled the question bank page (since the "
        "student's last message in WIMI's panel, or at all on this connection "
        "for an app outside WIMI), the student is asked to allow the memory "
        "first, and WIMI waits for the answer however long it takes; the "
        "reply says saved true or false. If they decline, do not save it "
        "another way. If the wait ended with no answer (code "
        "waiting_for_student), WIMI keeps the memory and asks them again "
        "itself: do not save it again." + _COMMON))
    async def remember(scope: str, text: str, bank_id: Optional[int] = None,
                       exam_id: Optional[int] = None) -> str:
        return await run("remember", {"scope": scope, "text": text,
                                      "bank_id": _optional_int(bank_id),
                                      "exam_id": _optional_int(exam_id)})

    @mcp.tool(name="update_memory", description=(
        "Replace the text of one of your memories, by the id shown in your "
        "instructions ([memory N]). Its scope stays the same." + _COMMON))
    async def update_memory(memory_id: int, text: str) -> str:
        return await run("update", {"memory_id": _optional_int(memory_id), "text": text})

    @mcp.tool(name="forget_memory", description=(
        "Delete one of your memories for good, by the id shown in your "
        "instructions ([memory N]), when it is wrong or no longer useful."
        + _COMMON))
    async def forget_memory(memory_id: int) -> str:
        return await run("forget", {"memory_id": _optional_int(memory_id)})
