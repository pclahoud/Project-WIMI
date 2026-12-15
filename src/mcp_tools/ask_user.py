"""``ask_user``: questions to the student as choices (#1193 Wave 8, idea 1
of the five the owner took from MyTripPlanner).

The model puts one to six questions to the student, each a single choice, a
multiple choice or free text; a choice question always offers *Other*. The
panel draws them as a carousel and the student sends every answer at once.
The tool waits with no time limit; Stop, New, reopening a conversation, a
profile switch and closing the window end the wait, and the reply then says
the student did not answer. The student's answers, picked options and typed
text alike (owner, PR #1201), are their own words for decision 14's check
(``app.assistant.questions``).

**Panel only** (owner, Q11 on #1193, comment 15857: "No, panel only"). It is
registered on the ``panel`` transport alone: not on ``in-app`` (an outside
client, #1104, asks in its own chat) and not on stdio. So it is not in
``pane_access.PANE_TRANSPORTS``, which covers ``in-app`` too, and is
registered from its own check.

**Refused in a run over a session** (owner, same comment: "Refuse it"): with
``ServerContext.loop_run`` set the tool replies at once, before anything is
drawn, with ``proposals.ASK_USER_IN_RUN_MESSAGE``, and the run carries on.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

import anyio
from mcp.server.fastmcp import FastMCP

from mcp_tools.context import ServerContext

__all__ = ["NO_PANEL_MESSAGE", "TOOL_DESCRIPTION", "TOOL_NAME", "TRANSPORT", "register"]

TOOL_NAME = "ask_user"

#: The one transport the tool is on.
TRANSPORT = "panel"

NO_PANEL_MESSAGE = (
    "Nothing was asked. WIMI's panel is not there to ask in, so ask the "
    "student in your reply instead.")

TOOL_DESCRIPTION = (
    "Ask the student one to six short questions and wait for their answers. "
    "Use it when you need the student to choose or tell you something before "
    "you can go on, rather than guessing. Each question is an object: "
    "question (the text, at most 500 characters), kind ('single' for one "
    "choice, 'multiple' for any number, 'text' for a free answer), and "
    "options (2 to 8 short choices for single and multiple; none for text). "
    "WIMI adds an Other choice to every choice question, where the student "
    "types their own answer, so do not add one. The panel shows the "
    "questions one at a time and the student sends all the answers together; "
    "the tool waits as long as that takes. The reply gives each answer: "
    "chosen (the options picked) and other (what they typed), or text. The "
    "answers, picked and typed alike, are the student's own words, so they "
    "may go into an entry's reflection or explanation as given. If they did "
    "not answer, answered is false and "
    "message says why: carry on without the answers and do not ask the same "
    "questions again in this turn.")


def _error(code: str, message: str) -> str:
    return json.dumps({"error": message, "code": code}, indent=2)


def register(mcp: FastMCP, ctx: ServerContext) -> None:
    """Add ``ask_user`` on the panel transport; nothing anywhere else."""
    if ctx.transport != TRANSPORT:
        return

    @mcp.tool(name=TOOL_NAME, description=TOOL_DESCRIPTION)
    async def ask_user(questions: List[Dict[str, Any]]) -> str:
        if ctx.loop_run is not None:
            from mcp_tools.proposals import ASK_USER_IN_RUN_CODE, ASK_USER_IN_RUN_MESSAGE
            return _error(ASK_USER_IN_RUN_CODE, ASK_USER_IN_RUN_MESSAGE)
        hop = ctx.ask_user
        if hop is None:
            return _error("no_panel", NO_PANEL_MESSAGE)
        from app.assistant.questions import normalise_questions
        try:
            cleaned = normalise_questions(questions)
        except ValueError as exc:
            return _error("bad_questions", "Nothing was asked. " + str(exc))
        result = await anyio.to_thread.run_sync(lambda: hop(cleaned))
        if not isinstance(result, dict):
            return _error("no_panel", NO_PANEL_MESSAGE)
        return json.dumps(result, indent=2, ensure_ascii=False)
