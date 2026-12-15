"""``set_progress_steps`` and ``mark_progress_step``: the steps of a long job
in the assistant panel (#1193 Wave 9, idea 3 of the five the owner took from
MyTripPlanner, "a plan-and-progress tool").

The model lists the steps of a job that will take several of them, then
marks each started and done; the panel draws the list above the message box
with each step's state in words. The list is held by the panel's
``Conversation`` (``app.assistant.progress``), so a reopened conversation
shows it and New clears it. The tools live on WIMI's MCP server, so every
engine the panel runs (an API provider, and the plan engines of Waves 3 and
4, which reach WIMI through the panel's own context) has them.

**Panel only.** Registered on the ``panel`` transport alone, as ``ask_user``
is (owner's Q11 on #1193, comment 15857, for that tool): the list is drawn in
WIMI's panel, and an outside client over ``in-app`` (#1104) has its own chat
to show its steps in, so the tools would draw nothing there. Not on stdio.
So they are not in ``pane_access.PANE_TRANSPORTS``, which covers ``in-app``
too, and the #1104 parity tests name them beside ``ask_user``.

**Absent in a run over a session.** On a server answering one question of a
run (``ServerContext.loop_run`` set, which only the run driver's own session
does) they are not registered at all: nobody watches a run's per-question
conversations, and whether a run shows its questions this way is a later
choice (the plan's Wave 9). ``report_loop_question`` (#1198) is registered by
the same test, the other way round. Should the context change under a
registered tool, the tool still refuses with :data:`IN_RUN_MESSAGE`.
"""
from __future__ import annotations

import json
from typing import Any, List, Optional

from mcp.server.fastmcp import FastMCP

from mcp_tools.context import ServerContext

__all__ = ["IN_RUN_MESSAGE", "NO_PANEL_MESSAGE", "TOOL_NAMES", "TRANSPORT", "register"]

SET_TOOL = "set_progress_steps"
MARK_TOOL = "mark_progress_step"
TOOL_NAMES = (SET_TOOL, MARK_TOOL)

#: The one transport the tools are on.
TRANSPORT = "panel"

NO_PANEL_MESSAGE = (
    "Nothing was listed. WIMI's panel is not there to show the steps in, so "
    "say them in your reply instead.")
IN_RUN_MESSAGE = (
    "Nothing was listed. This is a run over a session and nobody is watching "
    "it, so WIMI shows no list of steps during it. Carry on with the question.")

SET_DESCRIPTION = (
    "Show the student the steps of a job that will take you several of them "
    "(for example: log five questions, or tidy a subject tree), so they can "
    "follow along. steps is a list of 1 to 20 short lines, at most 200 "
    "characters each, in the order you will do them; title is optional, a "
    "few words naming the job. The panel shows the list above the message "
    "box, every step to do. Then call mark_progress_step as you begin each "
    "step (started) and as you finish it (done). Calling this again replaces "
    "the list. Do not use it for a one-step request.")
MARK_DESCRIPTION = (
    "Mark one step of the list set with set_progress_steps as started (you "
    "are beginning it) or done (you have finished it). step is the step's "
    "place in the list, counted from 1. The student sees the change at once. "
    "The reply gives the whole list.")


def _error(code: str, message: str) -> str:
    return json.dumps({"error": message, "code": code}, indent=2)


def register(mcp: FastMCP, ctx: ServerContext) -> None:
    """Add the two progress tools on the panel transport, outside a run;
    nothing anywhere else."""
    if ctx.transport != TRANSPORT or ctx.loop_run is not None:
        return

    def _call(action: str, args: dict) -> str:
        if ctx.loop_run is not None:
            return _error("unattended_run", IN_RUN_MESSAGE)
        hop = ctx.progress
        if hop is None:
            return _error("no_panel", NO_PANEL_MESSAGE)
        result = hop(action, args)
        if not isinstance(result, dict):
            return _error("no_panel", NO_PANEL_MESSAGE)
        return json.dumps(result, indent=2, ensure_ascii=False)

    @mcp.tool(name=SET_TOOL, description=SET_DESCRIPTION)
    async def set_progress_steps(steps: List[Any], title: Optional[str] = None) -> str:
        return _call("set", {"title": title, "steps": steps})

    @mcp.tool(name=MARK_TOOL, description=MARK_DESCRIPTION)
    async def mark_progress_step(step: int, state: str) -> str:
        return _call("mark", {"step": step, "state": state})
