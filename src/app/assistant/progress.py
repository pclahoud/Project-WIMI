"""The steps of a long job, and how far along each is (#1193 Wave 9, idea 3
of the five the owner took from MyTripPlanner: "a plan-and-progress tool").

The panel's model calls ``set_progress_steps`` (``mcp_tools.progress``) with
the steps of a job that will take several of them, then
``mark_progress_step`` as it starts and finishes each. The panel draws the
list above the message box, each step with its state in words (*To do*,
*Started*, *Done*), and says each change in a polite live region.

**The list is the Conversation's.** :class:`app.assistant.conversation.Conversation`
holds it and changes it under its own lock; every tool reply carries the
whole list, so a saved conversation (m051, which stores
``Conversation.wire()``) is rebuilt with it by :func:`progress_from_messages`
and a reopened conversation shows it with no new column and no migration.
New makes a new Conversation, so New clears it. A second
``set_progress_steps`` replaces the list.

**Panel only, and not in a run over a session.** The list is drawn in the
panel, so the tools are registered on the ``panel`` transport alone, the
scope ``ask_user`` has (owner's Q11 on #1193 for that tool; an outside client
over ``in-app`` has its own chat and its own way of listing steps), and they
are not registered at all on a server answering one question of a run
(``ServerContext.loop_run`` set): nobody watches a run's per-question
conversations, and whether a run shows its questions this way is a later
choice in the plan. ``report_loop_question`` (#1198) is scoped the same way
in the other direction.

This module imports neither Qt nor ``database``.
"""
from __future__ import annotations

import copy
import json
from typing import Any, Dict, Iterable, Optional

__all__ = [
    "MARK_STATES", "MARK_TOOL", "MAX_STEPS", "MAX_STEP_CHARS", "MAX_TITLE_CHARS",
    "PROGRESS_TOOLS", "SET_TOOL", "STATES", "mark_step", "normalise_steps",
    "progress_from_messages", "reply_for",
]

SET_TOOL = "set_progress_steps"
MARK_TOOL = "mark_progress_step"
PROGRESS_TOOLS = (SET_TOOL, MARK_TOOL)

#: A step's states, in order. A new step is ``to_do``.
STATES = ("to_do", "started", "done")
#: What ``mark_progress_step`` may set.
MARK_STATES = ("started", "done")

MAX_STEPS = 20
MAX_STEP_CHARS = 200
MAX_TITLE_CHARS = 120

NO_STEPS_MESSAGE = (
    "There is no list of steps yet. Set one with set_progress_steps first.")


def _text(value: Any, what: str, most: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{what} must be text.")
    clean = " ".join(value.split())
    if not clean:
        raise ValueError(f"{what} is empty.")
    if len(clean) > most:
        raise ValueError(f"{what} is longer than {most} characters; shorten it.")
    return clean


def normalise_steps(title: Any, steps: Any) -> Dict[str, Any]:
    """A new list: ``{"title", "steps": [{"text", "state": "to_do"}]}``, or
    ``ValueError`` with a sentence the model can act on. ``title`` may be
    empty."""
    clean_title = ""
    if title is not None and not (isinstance(title, str) and not title.strip()):
        clean_title = _text(title, "The title", MAX_TITLE_CHARS)
    if not isinstance(steps, list) or not steps:
        raise ValueError(f"Give steps as a list of 1 to {MAX_STEPS} short lines.")
    if len(steps) > MAX_STEPS:
        raise ValueError(f"List at most {MAX_STEPS} steps; you gave {len(steps)}. "
                         "Group smaller ones together.")
    out = [{"text": _text(s, f"Step {n}", MAX_STEP_CHARS), "state": "to_do"}
           for n, s in enumerate(steps, start=1)]
    return {"title": clean_title, "steps": out}


def mark_step(plan: Optional[Dict[str, Any]], step: Any, state: Any) -> Dict[str, Any]:
    """``plan`` with step ``step`` (counted from 1) set to ``state``, as a
    new dict, or ``ValueError`` with a sentence. ``plan`` is not changed."""
    if not plan or not plan.get("steps"):
        raise ValueError(NO_STEPS_MESSAGE)
    count = len(plan["steps"])
    if isinstance(step, bool) or not isinstance(step, int) or not 1 <= step <= count:
        raise ValueError(f"step is a number from 1 to {count}, the step's place "
                         "in the list.")
    kind = str(state or "").strip().lower()
    if kind not in MARK_STATES:
        raise ValueError("state is started (you are beginning the step) or done "
                         "(you have finished it).")
    out = copy.deepcopy(plan)
    out["steps"][step - 1]["state"] = kind
    return out


def reply_for(plan: Dict[str, Any], changed: Optional[int] = None) -> Dict[str, Any]:
    """What either tool replies on success: the whole list, which is also
    what :func:`progress_from_messages` reads back from a saved
    conversation."""
    done = sum(1 for s in plan["steps"] if s["state"] == "done")
    total = len(plan["steps"])
    if changed is None:
        message = (f"The student now sees these {total} steps in the panel. Mark "
                   "each started when you begin it and done when it is finished.")
    else:
        state = plan["steps"][changed - 1]["state"]
        message = f"Step {changed} is {state.replace('_', ' ')}. {done} of {total} done."
    reply: Dict[str, Any] = {"ok": True, "plan": copy.deepcopy(plan), "message": message}
    if changed is not None:
        reply["changed"] = changed
    return reply


def _loaded(value: Any) -> Optional[Dict[str, Any]]:
    """A list read back from a saved reply, checked again: anything that does
    not fit the shape is dropped, never drawn."""
    if not isinstance(value, dict) or not isinstance(value.get("steps"), list):
        return None
    steps = []
    for s in value["steps"][:MAX_STEPS]:
        if not isinstance(s, dict) or not isinstance(s.get("text"), str) \
                or s.get("state") not in STATES:
            return None
        steps.append({"text": s["text"][:MAX_STEP_CHARS], "state": s["state"]})
    if not steps:
        return None
    title = value.get("title")
    return {"title": title[:MAX_TITLE_CHARS] if isinstance(title, str) else "",
            "steps": steps}


def progress_from_messages(messages: Iterable[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The list as the last successful progress tool reply left it, or
    ``None``. A refused call (``is_error``, or a reply with no ``plan``)
    changes nothing, as it changed nothing live."""
    plan: Optional[Dict[str, Any]] = None
    for m in messages or []:
        if not isinstance(m, dict) or m.get("role") != "tool" \
                or m.get("name") not in PROGRESS_TOOLS or m.get("is_error"):
            continue
        try:
            reply = json.loads(m.get("content") or "")
        except (TypeError, ValueError):
            continue
        if isinstance(reply, dict) and reply.get("ok") is True:
            loaded = _loaded(reply.get("plan"))
            if loaded is not None:
                plan = loaded
    return plan
