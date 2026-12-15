"""The bounded agent loop (#984 Wave 6, design item 2).

One turn: stream the model's reply; if it asked for tools, call each one
on the MCP session, add the results, and stream again -- at most
``step_cap`` model replies per turn. A model that keeps calling tools
past the cap is stopped with a sentence, because a loop with no bound is
one a small local model can fall into and never leave.

Every tool call goes through the session, so every write is a proposal
the server files (the panel has no other route to the database).

Imports neither Qt nor ``database``.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Awaitable, Callable, Dict, List, Optional

from .actions import describe_call, finished_action, running_action
from .conversation import Conversation, bank_read_notice
from .engines.policy import STUCK_RESULT, TurnPolicy
from .guard import STUCK_MESSAGE
from .providers._images import IMAGE_MIME_TYPES
from .providers.base import CancelToken, Done, Failure, TextDelta, ToolCall

__all__ = ["DEFAULT_STEP_CAP", "STEP_CAP_MESSAGE", "STUCK_RESULT", "TurnOutcome",
           "run_turn", "summarise_tool_result", "tools_for_provider"]

#: Model replies allowed in one turn. Owner, #1079 (comment 14585, after
#: testing on machine B): "change the steps 50 with a continue button". It was
#: 8 (#984 Wave 6), which a find, a click and a read three times over used up
#: in the question bank pane. A turn that reaches the cap ends ``step_cap``,
#: and the panel offers Continue, which runs another turn of up to this many
#: on the same conversation with no new message
#: (:meth:`app.assistant.jobs.AssistantJobs.continue_turn`).
DEFAULT_STEP_CAP = 50

STEP_CAP_MESSAGE = (
    "I used my {cap} steps for this message. Press Continue and I'll carry on, "
    "or send a new message. Anything I changed can be undone in Assistant "
    "changes."
)

CANCELLED_RESULT = "The student stopped the assistant before this tool ran."

#: The result recorded when the student stops a tool call that had already
#: been sent to the server and did not answer in time. It may have run: a
#: sync tool runs to the end on the server whatever the client does, so
#: claiming it never ran would tell the model a filed proposal does not
#: exist, and it might file the same change again.
STOPPED_WHILE_RUNNING_RESULT = (
    "This tool call was interrupted (the student pressed Stop, or the "
    "connection ended) before its answer arrived. It may have finished: check "
    "get_proposal_status before making the same change again.")

# STUCK_RESULT, the result recorded for the calls left in a reply when the
# repetition guard ends the turn (#1079), lives in engines.policy since #1193
# Wave 1 and is re-exported from here.

#: How long a stopped turn waits for a tool call already in flight to
#: answer, so a proposal it filed is recorded and shown rather than lost.
TOOL_SETTLE_SECONDS = 5.0

Emit = Callable[[Dict[str, Any]], None]


class TurnOutcome:
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    STEP_CAP = "step_cap"
    #: The repetition guard ended the turn (#1079). No Continue: carrying on
    #: would repeat the same step; the student asks again instead.
    STUCK = "stuck"

    def __init__(self, state: str, message: Optional[str] = None,
                 code: Optional[str] = None, steps: int = 0):
        self.state, self.message, self.code, self.steps = state, message, code, steps


def tools_for_provider(list_tools_result) -> List[Dict[str, Any]]:
    """An MCP ``list_tools`` reply as provider-neutral tool dicts."""
    return [{"name": t.name, "description": t.description or "",
             "input_schema": t.inputSchema or {"type": "object"}}
            for t in list_tools_result.tools]


def _result_text(result) -> str:
    parts = []
    for item in getattr(result, "content", None) or []:
        text = getattr(item, "text", None)
        if text is not None:
            parts.append(text)
    return "\n".join(parts)


def _result_images(result) -> List[Dict[str, str]]:
    """The image blocks an MCP tool result carries (#1203 Wave 4 follow-up,
    owner on #1203 comment 16237: "Teach panel images"), as
    ``{"mime_type", "data"}`` with ``data`` still base64, for the types a
    provider takes. Until this the panel passed only the text, so the model
    never saw what ``anki_view_image`` returned."""
    out = []
    for item in getattr(result, "content", None) or []:
        if getattr(item, "type", None) != "image":
            continue
        data, mime = getattr(item, "data", None), getattr(item, "mimeType", None)
        if isinstance(data, str) and data and mime in IMAGE_MIME_TYPES:
            out.append({"mime_type": mime, "data": data})
    return out


def summarise_tool_result(name: str, text: str, is_error: bool) -> Dict[str, Any]:
    """What the panel shows about one tool call: never the raw reply, only
    whether it filed a proposal or was refused, and the server's own
    sentence when it was."""
    out: Dict[str, Any] = {"name": name, "ok": not is_error}
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        obj = None
    if isinstance(obj, dict):
        if obj.get("proposal_id") is not None:
            out["proposal_id"] = obj["proposal_id"]
            out["batch_id"] = obj.get("batch_id")
            # #1117 Wave 2: what became of it (applied, pending, rejected,
            # stale, failed), and whether it was a removal that asked first.
            if obj.get("status"):
                out["status"] = str(obj["status"])
            if obj.get("asked_first"):
                out["asked_first"] = True
        if obj.get("error"):
            out["ok"] = False
            out["message"] = str(obj["error"])
            out["code"] = obj.get("code")
    # #1078: each read of the question bank page is shown, by host.
    notice = bank_read_notice(name, text, is_error)
    if notice:
        out["notice"] = notice
    return out


def _record(conversation: Conversation, emit: Emit, call: ToolCall, result,
            policy: Optional[TurnPolicy] = None) -> bool:
    """Record one tool result; ``True`` when the repetition guard says the
    turn is stuck (#1079)."""
    content, is_error = _result_text(result), bool(getattr(result, "isError", False))
    stuck = False
    if policy is not None:
        content, stuck = policy.after_tool(call.name, call.arguments, content)
    conversation.add_tool_result(call.id, call.name, content, is_error,
                                 images=_result_images(result))
    emit({"kind": "tool_finished",
          **summarise_tool_result(call.name, content, is_error),
          **finished_action(call.name, call.arguments, content, is_error)})
    return stuck


async def _settle(pending: "asyncio.Future"):
    """The in-flight call's result if it answers within
    :data:`TOOL_SETTLE_SECONDS`, else ``None`` (and the call is cancelled)."""
    try:
        await asyncio.wait({pending}, timeout=TOOL_SETTLE_SECONDS)
    except BaseException:  # noqa: BLE001 - cancelled again (shutdown): give up
        pass
    if pending.done() and not pending.cancelled() and pending.exception() is None:
        return pending.result()
    if not pending.done():
        pending.cancel()
    return None


async def run_turn(*, provider, call_tool: Callable[[str, Dict[str, Any]], Awaitable[Any]],
                   conversation: Conversation, tools: List[Dict[str, Any]],
                   cancel: CancelToken, emit: Emit, system: Optional[str] = None,
                   step_cap: int = DEFAULT_STEP_CAP,
                   repeat_stop: Optional[int] = None,
                   policy: Optional[TurnPolicy] = None) -> TurnOutcome:
    """Run one turn to completion, cancellation, failure or the step cap.

    The conversation is left valid for the next turn whatever happens: a
    reply cut short keeps the text it had and drops its unfinished tool
    calls, and tool calls the student stopped before they ran are answered
    with :data:`CANCELLED_RESULT`, because both wire formats require every
    tool call to have a result. A call already sent when the student stops
    is given :data:`TOOL_SETTLE_SECONDS` to answer; its real result is kept
    (and shown) if it does, and :data:`STOPPED_WHILE_RUNNING_RESULT`, which
    does not claim it never ran, if it does not.

    ``repeat_stop`` is when the repetition guard ends the turn (#1095):
    ``None`` for its default, ``0`` for never (``guard.NEVER_STOP``).

    ``policy`` (#1193 Wave 1) is the turn's :class:`TurnPolicy`, holding the
    step count and the repetition guard; by default one is made from
    ``step_cap`` and ``repeat_stop`` (a given policy's own cap wins). It
    counts model replies.
    """
    # #1079: counts within this turn only; #1095: stops where the student chose.
    if policy is None:
        policy = TurnPolicy(step_cap, repeat_stop)
    step_cap = policy.step_cap
    while policy.next_reply():
        step = policy.steps
        if cancel.is_set():
            return TurnOutcome(TurnOutcome.CANCELLED, steps=step - 1)
        text_parts: List[str] = []
        calls: List[ToolCall] = []
        failure: Optional[Failure] = None
        # #1079: older page reads go to the model as one line each; the
        # conversation (and what is saved) keeps them whole. #1203: only the
        # latest batch's images go, and never into what is saved.
        async for event in provider.stream(conversation.provider_wire(), tools, cancel,
                                           system=system):
            if isinstance(event, TextDelta):
                text_parts.append(event.text)
                emit({"kind": "text", "text": event.text})
            elif isinstance(event, ToolCall):
                calls.append(event)
            elif isinstance(event, Failure):
                failure = event
            elif isinstance(event, Done):
                pass
        text = "".join(text_parts)
        if failure is not None or cancel.is_set():
            conversation.add_assistant(text)
            if failure is not None:
                return TurnOutcome(TurnOutcome.FAILED, failure.message,
                                   failure.code, steps=step)
            return TurnOutcome(TurnOutcome.CANCELLED, steps=step)
        conversation.add_assistant(text, [c.as_dict() for c in calls])
        if not calls:
            return TurnOutcome(TurnOutcome.DONE, steps=step)
        for index, call in enumerate(calls):
            if cancel.is_set():
                for left in calls[index:]:
                    conversation.add_tool_result(left.id, left.name,
                                                 CANCELLED_RESULT, True)
                return TurnOutcome(TurnOutcome.CANCELLED, steps=step)
            # Reply counting never refuses here, and a stuck turn has already
            # returned below; this answers a policy counting tool calls.
            refusal = policy.before_tool(call.name, call.arguments)
            if refusal is not None:
                for left in calls[index:]:
                    conversation.add_tool_result(left.id, left.name, refusal, True)
                if policy.capped:
                    return TurnOutcome(TurnOutcome.STEP_CAP,
                                       STEP_CAP_MESSAGE.format(cap=step_cap),
                                       "step_cap", steps=step)
                return TurnOutcome(TurnOutcome.STUCK, STUCK_MESSAGE, "stuck", steps=step)
            emit({"kind": "tool_started", "name": call.name, "step": step,
                  "step_cap": step_cap, "doing": describe_call(call.name, call.arguments),
                  **running_action(call.name, call.arguments)})
            pending = asyncio.ensure_future(call_tool(call.name, call.arguments))
            try:
                # Shielded: cancelling the turn must not throw away the answer
                # of a call the server may already have carried out.
                result = await asyncio.shield(pending)
            except BaseException:
                result = await _settle(pending)
                if result is not None:
                    _record(conversation, emit, call, result)
                else:
                    conversation.add_tool_result(call.id, call.name,
                                                 STOPPED_WHILE_RUNNING_RESULT, True)
                for left in calls[index + 1:]:
                    conversation.add_tool_result(left.id, left.name,
                                                 CANCELLED_RESULT, True)
                raise
            if _record(conversation, emit, call, result, policy):
                for left in calls[index + 1:]:
                    conversation.add_tool_result(left.id, left.name, STUCK_RESULT, True)
                return TurnOutcome(TurnOutcome.STUCK, STUCK_MESSAGE, "stuck", steps=step)
    return TurnOutcome(TurnOutcome.STEP_CAP, STEP_CAP_MESSAGE.format(cap=step_cap),
                       "step_cap", steps=step_cap)
