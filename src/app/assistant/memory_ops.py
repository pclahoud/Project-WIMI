"""The memory tools' writes, on the GUI thread (#1089, shared by #1104).

The three memory tools (``mcp_tools.assistant_memory``) never write on the
server's thread. Their write is handed to WIMI's GUI thread and done there
through the window's own ``UserDatabase``, by one of two hops:

* the assistant panel's (``AssistantPanelBridge._memory_hop``), into the
  profile its conversation began in, with the exam and bank the panel read
  at Send;
* since #1104 (owner, 2026-11-23: *"Memory: shared"*), the in-app SSE /
  Streamable HTTP server's for an outside client
  (``McpServerBridgeMixin._outside_memory_hop``), into the profile that was
  open when the call arrived, with the exam and bank read at the write.

Both call :func:`apply_memory_op`, so the two cannot disagree about scopes,
the "which bank / which exam" defaults or the replies. The rules a memory
must meet are the database mixin's (``database.domains.assistant_memories``).

A memory the student is asked about (#1089's "Ask me for those") is
written FIRST, as waiting for the answer (#1117 Wave 0, owner decision 7):
``apply_memory_op(..., stage=True)`` writes it pending and gives its id, the
hop asks with no time limit, and :func:`resolve_memory` applies Allow or
Don't. A wait that ends with no answer (Stop, a new conversation, a profile
switch, closing WIMI) leaves it pending, and the reply is :func:`waiting`:
the panel and Settings offer it again until the student answers.

Runs on the GUI thread only; it is handed the database and never opens one.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

__all__ = ["apply_memory_op", "declined", "memory_reply", "pane_memory_context",
           "pending_item", "queued_in_run", "resolve_memory", "waiting"]


def memory_reply(row: Dict[str, Any], **extra) -> Dict[str, Any]:
    scope = row.get("scope")
    label = (row.get("bank_name") if scope == "bank"
             else row.get("exam_name") if scope == "exam" else None)
    memory = {"id": row.get("id"), "scope": scope, "text": row.get("text")}
    if scope == "bank":
        memory["bank_id"] = row.get("question_source_id")
    if scope == "exam":
        memory["exam_id"] = row.get("exam_context_id")
    if label:
        memory["for"] = label
    where = f"for {label}" if label else "in general"
    return {"ok": True, "memory": memory, **extra, "where": where}


def declined(outcome: str) -> Dict[str, Any]:
    """The reply for a memory the student did not allow (Don't). Any other
    outcome is a wait that ended unanswered, which keeps the memory waiting
    (:func:`waiting`)."""
    if outcome != "deny":
        return waiting()
    return {"ok": False, "code": "not_allowed", "saved": False, "message": (
        "The student chose Don't, so WIMI did not save that memory. Do not save "
        "it another way.")}


def waiting(op: str = "remember") -> Dict[str, Any]:
    """The reply when the wait for the student's answer ended with no answer
    (#1117, owner decision 7): nothing is in use yet, and WIMI keeps the
    request and asks the student again, in the panel and in Settings."""
    what = "change to that memory" if op == "update" else "memory"
    return {"ok": False, "code": "waiting_for_student", "saved": False,
            "asked_again": True, "message": (
                f"The student has not answered yet, so that {what} is not saved yet. "
                "WIMI keeps it and asks the student again; do not save it another "
                "way or ask for it a second time.")}


def queued_in_run(op: str = "remember") -> Dict[str, Any]:
    """The reply for a memory saved or edited inside a loop run (#1102,
    owner: "Queue them for later"): it is kept waiting, nobody is asked
    during the run, and the student allows or refuses it afterwards."""
    if op == "forget":
        return {"ok": False, "code": "queued_for_student", "forgotten": False,
                "queued": True, "message": (
                    "This is a run over a session, so WIMI has not forgotten that "
                    "memory: the student allows or refuses forgetting it after the "
                    "run, and until then it stays in use. Do not ask to forget it "
                    "again; carry on with the question.")}
    what = "change to that memory" if op == "update" else "memory"
    return {"ok": False, "code": "queued_for_student", "saved": False,
            "queued": True, "message": (
                f"This is a run over a session, so WIMI keeps that {what} "
                "waiting and the student allows or refuses it after the run. "
                "It is not in use yet. Do not save it again; carry on with the "
                "question.")}


def pending_item(row: Dict[str, Any]) -> Dict[str, Any]:
    """A waiting memory as the panel and Settings show it, with Allow and
    Don't: ``{memory_id, kind, text, where, old_text?}``. ``kind`` is
    ``remember`` (a new memory), ``update`` (an edit of one in use) or
    ``forget`` (one in use the assistant asked to forget inside a loop run,
    #1102; ``text`` is the memory's text)."""
    reply = memory_reply(row)
    if row.get("status") != "pending" and row.get("pending_forget"):
        return {"memory_id": row.get("id"), "kind": "forget", "text": row.get("text"),
                "where": reply["where"]}
    update = row.get("status") != "pending"
    item = {"memory_id": row.get("id"), "kind": "update" if update else "remember",
            "text": row.get("pending_text") if update else row.get("text"),
            "where": reply["where"]}
    if update:
        item["old_text"] = row.get("text")
    return item


def resolve_memory(db, memory_id: Any, allow: bool, *,
                   expect_text: Optional[str] = None) -> Dict[str, Any]:
    """The student's Allow or Don't on a waiting memory, on ``db``, as the
    tool's reply. ``expect_text`` is the text they were shown."""
    result = db.resolve_assistant_memory(memory_id, bool(allow), expect_text=expect_text)
    if result is None:
        # Answered already, the same way, somewhere else (Settings answers a
        # memory the panel is still asking about, then ends that prompt with
        # the same answer): say what happened rather than "not waiting".
        row = db.get_assistant_memory(memory_id)
        settled = row is None or (row.get("status") == "active"
                                  and row.get("pending_text") is None
                                  and not row.get("pending_forget"))
        if expect_text is not None and settled:
            if allow and row is not None and row.get("text") == expect_text:
                return memory_reply(row, saved=True)
            if not allow and (row is None or row.get("text") != expect_text):
                return declined("deny")
        return {"ok": False, "code": "not_waiting", "saved": False, "message": (
            "That memory is no longer waiting for an answer: it was answered "
            "already, changed again or deleted.")}
    if result["outcome"] in ("saved", "changed"):
        return memory_reply(result["row"], saved=True)
    if result["outcome"] == "forgotten":
        return memory_reply(result["row"], forgotten=True)
    if result["outcome"] == "kept":
        # The student chose Don't on forgetting it: it stays, in use.
        return {"ok": False, "code": "not_allowed", "forgotten": False,
                "memory": memory_reply(result["row"])["memory"], "message": (
                    "The student chose Don't, so WIMI kept that memory.")}
    return declined("deny")


def pane_memory_context(db, pane_url: str, session_id: Optional[int]
                        ) -> Tuple[Optional[tuple], Optional[tuple]]:
    """``(exam, bank)``, each ``(id, name)`` or ``None``: the exam the entry
    form's session is on, and the bank open in the pane (the active bank on
    the same site as the pane's page, else the session's bank)."""
    context = db.get_pane_session_context(session_id) if session_id is not None else None
    exam = None
    if context:
        row = db.fetchone("SELECT id, exam_name FROM exam_contexts"
                          " WHERE id = ? AND user_id = ?",
                          (context['exam_context_id'], db.user_id))
        exam = (row['id'], row['exam_name']) if row else None
    bank = None
    found = db.assistant_bank_for_url(pane_url, prefer_exam_id=exam[0] if exam else None)
    if found is not None:
        bank = (found['id'], found['name'])
    elif context and context.get('source_id') is not None:
        row = db.fetchone("SELECT id, source_name FROM question_sources"
                          " WHERE id = ? AND user_id = ? AND is_active = 1",
                          (context['source_id'], db.user_id))
        bank = (row['id'], row['source_name']) if row else None
    return exam, bank


def apply_memory_op(db, op: str, args: Dict[str, Any], *, context: Dict[str, Any],
                    conversation_id: Optional[int] = None,
                    check_only: bool = False, stage: bool = False) -> Dict[str, Any]:
    """One memory tool's write on ``db``, or with ``check_only`` its rules
    alone (``{ok, text, where, duplicate}``). ``context`` is
    ``{"exam": (id, name) | None, "bank": (id, name) | None}``, the defaults
    for a bank or exam memory given without an id.

    ``stage`` (``remember`` and ``update`` only) writes the memory as
    waiting for the student's answer and returns ``{ok, text, where,
    duplicate, memory_id}``; a ``duplicate`` of a memory in use writes
    nothing and needs no answer. The assistant may only update or forget a
    memory in use: one still waiting is not its to change."""
    from database.exceptions import ValidationError
    try:
        if op == "remember":
            scope = args.get("scope")
            bank_id, exam_id = args.get("bank_id"), args.get("exam_id")
            if scope == "bank" and bank_id is None:
                if not context.get("bank"):
                    return {"ok": False, "code": "no_bank", "message": (
                        "No question bank is open in the pane, so WIMI cannot tell "
                        "which bank this is about. Give bank_id (list_sources lists "
                        "the banks).")}
                bank_id = context["bank"][0]
            if scope == "exam" and exam_id is None:
                if not context.get("exam"):
                    return {"ok": False, "code": "no_exam", "message": (
                        "The entry form is not open on a session, so WIMI cannot "
                        "tell which exam this is about. Give exam_id (list_exams "
                        "lists the exams).")}
                exam_id = context["exam"][0]
            if check_only or stage:
                c = db.check_assistant_memory(scope, args.get("text"), bank_id=bank_id,
                                              exam_id=exam_id)
                checked = {"ok": True, "text": c["text"],
                           "duplicate": c["duplicate"] is not None,
                           "where": f"for {c['label']}" if c["label"] else "in general"}
                if stage and not checked["duplicate"]:
                    row = db.add_assistant_memory(scope, args.get("text"), bank_id=bank_id,
                                                  exam_id=exam_id,
                                                  conversation_id=conversation_id,
                                                  pending=True)
                    checked.update(memory_id=row["id"], text=row["text"])
                return checked
            row = db.add_assistant_memory(scope, args.get("text"), bank_id=bank_id,
                                          exam_id=exam_id, conversation_id=conversation_id)
            return memory_reply(row, saved=not row.get("duplicate"),
                                duplicate=bool(row.get("duplicate")))
        if op == "update":
            if args.get("memory_id") is None:
                return {"ok": False, "code": "no_memory", "message": "Give memory_id."}
            existing = db.get_assistant_memory(args["memory_id"], active_only=True)
            if existing is None:
                return {"ok": False, "code": "no_memory",
                        "message": f"There is no memory {args['memory_id']!r}."}
            if check_only or stage:
                c = db.check_assistant_memory(
                    existing["scope"], args.get("text"),
                    bank_id=existing["question_source_id"],
                    exam_id=existing["exam_context_id"], new=False)
                checked = {"ok": True, "text": c["text"], "duplicate": False,
                           "where": f"for {c['label']}" if c["label"] else "in general"}
                if stage:
                    row = db.stage_assistant_memory_update(existing["id"], args.get("text"))
                    checked.update(memory_id=row["id"], text=row["pending_text"])
                return checked
            row = db.update_assistant_memory(existing["id"], args.get("text"))
            return memory_reply(row, saved=True)
        if op == "forget":
            if args.get("memory_id") is None:
                return {"ok": False, "code": "no_memory", "message": "Give memory_id."}
            existing = db.get_assistant_memory(args["memory_id"], active_only=True)
            if stage:
                # #1102: inside a loop run the forget waits for the student.
                if existing is None:
                    return {"ok": False, "code": "no_memory",
                            "message": f"There is no memory {args['memory_id']!r}."}
                row = db.stage_assistant_memory_forget(existing["id"])
                return {"ok": True, "text": row["text"], "duplicate": False,
                        "where": memory_reply(row)["where"], "memory_id": row["id"]}
            row = None if existing is None else db.delete_assistant_memory(existing["id"])
            if row is None:
                return {"ok": False, "code": "no_memory",
                        "message": f"There is no memory {args['memory_id']!r}."}
            return memory_reply(row, forgotten=True)
    except ValidationError as exc:
        return {"ok": False, "code": "refused", "message": str(exc)}
    return {"ok": False, "code": "unknown_op", "message": "That is not a memory operation."}
