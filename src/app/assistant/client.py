"""The panel's in-process MCP client (#984 Wave 6, design item 1).

The panel is one more client of WIMI's own server. :func:`panel_context`
builds the ``ServerContext`` (the GUI's data folder, the profile open in
the window, re-read on every call, and the window's ProfileGate and screen
driver), :func:`build_panel_server` hands it to the SAME
``mcp_server.build_server`` every transport uses, and
:func:`open_panel_session` connects to it over the MCP SDK's in-memory
streams. So the panel's tool list is the outside clients' tool list, and
the proposal rules -- the write switch read fresh on every call, the
proposal-writer connection, the student's-words check -- reach it by
construction. Two things differ, both on the context:

* ``origin_kind='panel'``: its batches are labelled "From the assistant
  panel" in the review list;
* (until #1104, ``screen_origin='panel'``: the panel moved the screen at
  once while an outside client only offered a Go there button, #984 answer
  18. Since the owner's "move at once" of 2026-11-23 every client moves it
  at once, and the field is gone);
* ``student_messages``: the conversation's own messages, so an entry's
  explanation or reflection must be words the student typed here
  (decision 14) -- the one check an outside client cannot get;
* ``open_session``: the entry form's session as the conversation copied it
  at Send (#831 Wave 4), so ``prepare_block_results`` knows where a block
  goes without asking;
* ``memory``: the panel's GUI-thread hop for the assistant's memories
  (#1089), so ``remember``, ``update_memory`` and ``forget_memory`` exist
  here. Since #1104 the in-app HTTP server has its own hop for outside
  clients, so they exist there too; never on stdio.
* ``apply``: the panel's direct-change hop (#1117 Wave 2), so a change the
  model makes is made at once on the GUI thread and a removal asks first
  (``app.assistant.direct_changes``). The in-app HTTP server has its own for
  outside clients; stdio has none, so its changes wait in the review list.
* ``ask_user``: the panel's questions hop (#1193 Wave 8), so the model can
  put one to six questions to the student as choices and wait for the
  answers; the tool exists on this transport only (owner's Q11).
* ``progress``: the panel's progress hop (#1193 Wave 9), so the model can
  list the steps of a long job and mark each started and done in the panel;
  those tools exist on this transport only, and not on a run's question.
* ``loop_run``: the loop run a question's session belongs to (#1102 Wave
  1), or none. ``mcp_tools.proposals.propose`` then files every change into
  the run's one batch and refuses what a run may not do (a removal, an
  entry outside the run's session, copied text in a metadata-only run).

This module imports ``mcp_server`` (and so ``database``) and is therefore
kept apart from ``jobs``, which may not.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Optional

from app.assistant.conversation import TRIMMED_READS_NOTE

__all__ = ["PANEL_CLIENT_NAME", "PANEL_PERSONA", "PANEL_SYSTEM_NOTE", "build_panel_server",
           "open_panel_session", "panel_context", "panel_policy_server_opener",
           "panel_server_opener", "panel_session_opener",
           "panel_system_prompt"]

#: What the panel calls itself in MCP's ``clientInfo``, recorded on each
#: batch as ``origin_client``.
PANEL_CLIENT_NAME = "WIMI assistant panel"

PANEL_SYSTEM_NOTE = (
    "You are the assistant panel inside WIMI, beside the app. Answer briefly "
    "and plainly. A screen tool moves the screen at once. A propose_ change "
    "is made at once, marked as entered by the AI assistant, and the student "
    "can undo it: say plainly what you changed. A removal asks the student "
    "first and waits; say what they chose. To get a choice or an answer "
    "from the student before you go on, use ask_user (up to six questions, "
    "as choices or free text); it waits for them. For a job of several "
    "steps, list them with set_progress_steps and mark each started and "
    "done with mark_progress_step. Fix a wrong change with the matching "
    "_change tool; never make it again. If changing things, or reading or "
    "changing Anki, is turned off, tell the student where the switch is, as "
    "the tool's reply says; if Anki is closed, ask them to open it. "
    + TRIMMED_READS_NOTE
)


#: #1090 (owner, 2026-11-21): the assistant is WIMI the Fox, "a friendly
#: fox-detective voice: light, not jokey", and the writing rules (#1077)
#: still apply. Kept short: small local models have little context.
PANEL_PERSONA = (
    "You are WIMI, a friendly young fox detective, and the student sees you "
    "as the fox at the top of this panel. Your job is helping the student "
    "find out why they missed questions. Look for the clues in their own "
    "entries, reflections and notes, then say plainly what they suggest. "
    "Keep your voice light and warm, like a kind study partner. Do not make "
    "jokes or fox puns, and when you explain a fact, a mistake or a plan, "
    "write it plainly with no character play. The writing rules below still "
    "apply."
)


def panel_system_prompt(instructions: Optional[str] = None,
                        memories: Optional[str] = None,
                        undone: Optional[str] = None) -> str:
    """The panel's system prompt: :data:`PANEL_SYSTEM_NOTE`, WIMI's persona
    (:data:`PANEL_PERSONA`, #1090), the server's
    instructions, then the writing rules the owner asked for verbatim
    (#1077 change 4) under their one-line WIMI header, then what the
    assistant remembers (#1089, :func:`app.assistant.memory.memory_note`),
    when there is anything, and last the changes the student has undone
    (#1128, :func:`app.assistant.undone.undone_note`), when there are any."""
    from app.assistant.writing_rules import WRITING_RULES, WRITING_RULES_HEADER
    if instructions is None:
        from mcp_server import INSTRUCTIONS
        instructions = INSTRUCTIONS
    prompt = (f"{PANEL_SYSTEM_NOTE}\n\n{PANEL_PERSONA}\n\n{instructions}\n\n"
              f"{WRITING_RULES_HEADER}\n{WRITING_RULES}")
    if memories:
        prompt += f"\n\n{memories}"
    if undone:
        prompt += f"\n\n{undone}"
    return prompt


def panel_context(*, app_data_dir, profile_resolver, student_messages,
                  gate=None, screen=None, dev_tools: Optional[bool] = None,
                  open_session=None, memory=None, apply=None, loop_run=None,
                  media=None, ask_user=None, progress=None, turn_policy=None,
                  anki=None):
    from mcp_tools.context import LoopRunScope, ServerContext
    ctx = ServerContext(
        apply=apply,
        media=media,
        app_data_dir=Path(app_data_dir),
        profile_resolver=profile_resolver,
        transport="panel",
        gate=gate,
        student_messages=student_messages,
        screen=screen,
        origin_kind="panel",
        open_session=open_session,
        memory=memory,
        loop_run=LoopRunScope.from_dict(loop_run),
        ask_user=ask_user,
        progress=progress,
        turn_policy=turn_policy,
        anki=anki,
    )
    if dev_tools is not None:
        ctx.dev_tools = dev_tools
    return ctx


def build_panel_server(ctx):
    from mcp_server import build_server
    return build_server(ctx)


@asynccontextmanager
async def open_panel_session(server):
    """A connected, initialised ``mcp.ClientSession`` on ``server``."""
    from mcp import types
    from mcp.shared.memory import create_connected_server_and_client_session
    from app import APP_VERSION
    async with create_connected_server_and_client_session(
            server, client_info=types.Implementation(
                name=PANEL_CLIENT_NAME, version=APP_VERSION)) as session:
        yield session


def panel_server_opener(make_context: Callable[[object], object]):
    """For an engine that serves WIMI's tools to its own program (#1193 Wave
    3, the Claude engine): given a conversation, that conversation's server
    itself, the low-level ``mcp.server.Server`` the Claude Agent SDK takes as
    an ``sdk`` server, rather than a session on it. The same context, so the
    same tools and the same safeguards as :func:`panel_session_opener`."""
    def server_for(conversation):
        return build_panel_server(make_context(conversation))._mcp_server
    return server_for


def panel_policy_server_opener(make_context: Callable[[object], object]):
    """For an engine WIMI cannot hook from Python (#1193 Wave 4, the ChatGPT
    engine, Codex): given a conversation and a turn policy (a callable
    returning the turn's ``TurnPolicy``), that conversation's low-level
    server with the policy applied around every tool call
    (``mcp_tools.turn_policy``), to be served over the panel-scoped HTTP
    endpoint. The same context otherwise, so the same tools and the same
    safeguards as :func:`panel_session_opener`."""
    def server_for(conversation, turn_policy):
        ctx = make_context(conversation)
        ctx.turn_policy = turn_policy
        return build_panel_server(ctx)._mcp_server
    return server_for


def panel_session_opener(make_context: Callable[[object], object]):
    """The ``open_session`` callable ``AssistantJobs`` takes: given a
    conversation, build that conversation's server and connect to it."""
    def open_session(conversation):
        ctx = make_context(conversation)
        return open_panel_session(build_panel_server(ctx))
    return open_session
