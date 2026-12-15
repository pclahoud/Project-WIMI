"""The assistant's memories, as the panel uses them (#1089).

Owner, 2026-11-21: the assistant keeps memories per question bank, per exam
and general, in the profile's SQLite file (m054,
``database.domains.assistant_memories``). This module is the panel's half
and touches no database and no Qt object: it turns the rows the GUI thread
read at Send into the block the system prompt carries
(:func:`memory_note`), and a memory tool's reply into its action row
(:func:`memory_action`).

The block is capped at :data:`PROMPT_BUDGET_CHARS` of memory lines (the
small local models the owner runs have little room), filled bank first,
then exam, then general -- the bank's notes are what spare the assistant
working out a bank's pages again, which is the owner's reason for the
feature -- and drawn general, exam, bank. A memory that does not fit is
counted, not silently dropped.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

__all__ = ["MEMORY_HEADER", "MEMORY_TOOLS", "PROMPT_BUDGET_CHARS",
           "memory_action", "memory_note"]

#: The three tools, registered on the panel transport only.
MEMORY_TOOLS = ("remember", "update_memory", "forget_memory")

#: Most characters of memory lines in one system prompt.
PROMPT_BUDGET_CHARS = 4000

MEMORY_HEADER = (
    "What you remember (your own notes from earlier conversations, saved "
    "with remember; the student can read, edit and delete them in Settings, "
    "Assistant). Use them instead of working the same thing out again; fix "
    "a wrong one with update_memory or forget_memory. A memory is your note, "
    "never the student's words: never copy one into an entry.")


def _line(row: Dict[str, Any]) -> str:
    text = " ".join(str(row.get("text") or "").split())
    return f"- [memory {row.get('id')}] {text}"


def memory_note(memories: Dict[str, List[Dict[str, Any]]], *,
                exam: Optional[Tuple[int, str]] = None,
                bank: Optional[Tuple[int, str]] = None,
                budget: int = PROMPT_BUDGET_CHARS) -> Tuple[str, List[int]]:
    """``(block, ids shown)``. ``memories`` is
    ``{'general': [...], 'exam': [...], 'bank': [...]}`` as
    ``assistant_memories_for`` returns it; ``exam`` and ``bank`` are the
    open exam's and the pane's bank's ``(id, name)``, or ``None``. The block
    always names them (so ``remember`` knows what "this bank" is), and is
    empty only when there is no exam, no bank and no memory."""
    chosen: Dict[str, List[Dict[str, Any]]] = {"general": [], "exam": [], "bank": []}
    left = max(0, int(budget))
    omitted = 0
    for scope in ("bank", "exam", "general"):
        for row in memories.get(scope) or []:
            size = len(_line(row)) + 1
            if size <= left:
                chosen[scope].append(row)
                left -= size
            else:
                omitted += 1
    if not exam and not bank and not any(chosen.values()) and not omitted:
        return "", []
    parts = [MEMORY_HEADER]
    if exam:
        parts.append(f"The open exam is {exam[1]} (exam_id {exam[0]}).")
    if bank:
        parts.append(f"The question bank in the pane is {bank[1]} (bank_id {bank[0]}).")
    sections = (
        ("general", "General:"),
        ("exam", f"For the exam {exam[1]}:" if exam else "For the exam:"),
        ("bank", f"For the question bank {bank[1]}:" if bank else "For the bank:"),
    )
    shown: List[int] = []
    for scope, title in sections:
        rows = chosen[scope]
        if not rows:
            continue
        parts.append(title + "\n" + "\n".join(_line(r) for r in rows))
        shown.extend(int(r["id"]) for r in rows if r.get("id") is not None)
    if not shown:
        parts.append("Nothing is remembered here yet.")
    if omitted:
        parts.append(f"({omitted} more memor{'y' if omitted == 1 else 'ies'} did not "
                     "fit and are not shown; the student can see them all in Settings.)")
    return "\n".join(parts), shown


def _quoted(text: Any, limit: int = 80) -> str:
    value = " ".join(str(text or "").split())
    if len(value) > limit:
        value = value[:limit - 1].rstrip() + "…"
    return f"“{value}”" if value else ""


def _where(memory: Dict[str, Any]) -> str:
    scope = memory.get("scope")
    if scope == "bank":
        return f"for {memory.get('for') or 'a question bank'}"
    if scope == "exam":
        return f"for {memory.get('for') or 'an exam'}"
    return "in general"


#: A memory the student was asked about and did not allow (#1089), or has
#: not answered yet. Since #1117 (owner decision 7) a memory prompt has no
#: time limit, and one left unanswered is kept and asked again.
_DECLINED = {
    "not_allowed": "not saved: you answered Don’t",
    "waiting_for_student": "not saved yet: WIMI asks you again",
    "not_waiting": "not saved: already answered",
}

_RUNNING = {"remember": "Remember", "update_memory": "Update memory",
            "forget_memory": "Forget"}
_DONE = {"remember": "Remembered", "update_memory": "Updated memory",
         "forget_memory": "Forgot"}


def memory_action(name: str, args: Any, content: Optional[str], is_error: bool,
                  *, running: bool = False) -> Dict[str, Any]:
    """The pieces of a memory tool's action row (#1079's style): ``verb``,
    ``target``, ``state`` and ``result``. "Remembered for AMBOSS" over
    "⎿ “Results are in the third column”"."""
    row: Dict[str, Any] = {"tool": name, "verb": _RUNNING.get(name, name),
                           "target": "", "result": ""}
    if running:
        row["state"] = "running"
        return row
    try:
        reply = json.loads(content or "")
    except (TypeError, ValueError):
        reply = None
    if is_error or not isinstance(reply, dict):
        row.update(state="error", result="failed: the tool did not answer")
        return row
    if reply.get("error") and reply.get("code") in _DECLINED:
        row.update(state="error", result=_DECLINED[reply["code"]])
        return row
    if reply.get("error"):
        message = " ".join(str(reply["error"]).split())
        row.update(state="error", result="refused: " + (
            message if len(message) <= 90 else message[:89].rstrip() + "…"))
        return row
    memory = reply.get("memory") if isinstance(reply.get("memory"), dict) else {}
    row.update(state="done", verb=_DONE.get(name, name), target=_where(memory),
               result=_quoted(memory.get("text")))
    if reply.get("duplicate"):
        row["result"] = "already remembered " + row["result"]
    return row
