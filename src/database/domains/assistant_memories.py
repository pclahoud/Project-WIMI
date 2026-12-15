"""What the in-app assistant remembers (#1089, m054).

Owner, 2026-11-21: memories scoped to a question bank, to an exam, and
general, kept in the profile's SQLite file so they travel in a ``.wimi`` and
are backed up with the profile. Default taken for what the owner left open
(recorded on #1089): the assistant saves a memory on its own, every memory
is listed in Settings where the student can edit or delete it, and a memory
never holds a secret or a key.

A memory is the assistant's own note ("AMBOSS's results table puts Correct
in the third column"), never a student's explanation, and nothing copies one
into an entry (decision 14 on #984 is unaffected).

The rules live here, so the assistant's tools and Settings meet the same
ones:

* ``scope`` is one of :data:`SCOPES`, and names exactly the id it needs (a
  bank memory a bank, an exam memory an exam, a general memory neither).
  m054 leaves this to code so a later scope needs no rebuild.
* at most :data:`MAX_TEXT_CHARS` characters each, and at most
  :data:`MAX_PER_SCOPE` per bank, per exam and in general, so the system
  prompt cannot grow without bound;
* text that looks like a key, password or token is refused with a sentence
  (:func:`secret_reason`);
* the same text twice in one scope is one memory.

**A memory can wait for the student (#1117 Wave 0, m056).** A memory the
assistant asks to save after reading the question bank page is written
first as ``status = 'pending'``; an edit it asks for is written into the
memory's ``pending_text`` while the memory keeps its old text. Nothing
pending is ever put in front of the model or listed to it
(:meth:`list_assistant_memories` and :meth:`assistant_memories_for` read
active memories and their current text only). The student's Allow or Don't
(:meth:`resolve_assistant_memory`) settles it, in the panel or in Settings,
whenever that is: a pending memory stays in the profile, across a profile
switch and a restart, until it is answered (owner decision 7 on #1117).

**A memory can wait to be forgotten (#1102, m060).** Inside a loop run the
assistant's ``forget_memory`` is queued (owner: "Queue it too"):
:meth:`stage_assistant_memory_forget` sets ``pending_forget`` and the memory
stays in use, with its text, until the student answers. Allow deletes it,
Don't clears the flag. A memory waits for one change at a time: queueing a
forget drops a waiting edit, and queueing an edit drops a waiting forget.

Every write is ``self.transaction()`` on the GUI's connection, on the main
thread: the panel's tools reach these methods through the assistant panel's
GUI-thread hop (``AssistantPanelBridge``), never from the jobs thread and
never through the MCP server's read-only reader or its proposal writer.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

from ..exceptions import ValidationError

__all__ = ["AssistantMemoriesMixin", "MAX_PER_SCOPE", "MAX_TEXT_CHARS",
           "SCOPES", "STATUSES", "secret_reason"]

#: The scopes a memory may have, in the order Settings lists them.
SCOPES = ("general", "exam", "bank")

#: A memory's status (m056): in use, or waiting for the student's answer.
STATUSES = ("active", "pending")

#: Longest memory the assistant may keep. m054's CHECK allows 2,000.
MAX_TEXT_CHARS = 500

#: Most memories in one scope: per bank, per exam, and general.
MAX_PER_SCOPE = 20

_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}", re.I),
    # "password: hunter2", "api key = ...", "my token is abc123..."
    re.compile(r"\b(?:pass(?:word|wd|code|phrase)|api[ _-]?key|secret(?:[ _-]?key)?"
               r"|access[ _-]?(?:key|token)|auth[ _-]?token|private[ _-]?key|token"
               r"|credentials?)\b\s*(?:is|was|=|:)\s*\S{4,}", re.I),
)

#: A long unbroken run of letters AND digits (and the usual base64/url
#: symbols) reads as a key whatever it is called.
_LONG_RUN = re.compile(r"[A-Za-z0-9+/_=-]{32,}")

SECRET_MESSAGE = (
    "WIMI did not save that memory: it looks like it holds a key, password "
    "or token, and a memory is never a place for one. Save the instruction "
    "without the secret value.")


def secret_reason(text: str) -> Optional[str]:
    """A sentence saying why ``text`` may not be saved as a memory because
    it looks like a secret, or ``None``."""
    value = text or ""
    for pattern in _SECRET_PATTERNS:
        if pattern.search(value):
            return SECRET_MESSAGE
    for run in _LONG_RUN.findall(value):
        if "/" in run.strip("/"):
            continue  # a path, not a key
        if re.search(r"[A-Za-z]", run) and re.search(r"[0-9]", run):
            return SECRET_MESSAGE
    return None


def _clean(text: Any) -> str:
    if not isinstance(text, str):
        raise ValidationError("A memory is a short piece of text.")
    clean = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not clean:
        raise ValidationError("A memory needs some text.")
    if len(clean) > MAX_TEXT_CHARS:
        raise ValidationError(
            f"A memory is at most {MAX_TEXT_CHARS} characters; this one is "
            f"{len(clean):,}. Keep only what you will need next time.")
    reason = secret_reason(clean)
    if reason:
        raise ValidationError(reason)
    return clean


def _int_id(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


_SELECT = (
    "SELECT m.id, m.scope, m.question_source_id, qs.source_name AS bank_name,"
    " m.exam_context_id, ec.exam_name AS exam_name, m.text, m.created_at,"
    " m.updated_at, m.last_used_at, m.source_conversation_id, m.status,"
    " m.pending_text, m.pending_forget"
    " FROM assistant_memories m"
    " LEFT JOIN question_sources qs ON qs.id = m.question_source_id"
    " LEFT JOIN exam_contexts ec ON ec.id = m.exam_context_id"
)

_ORDER = (" ORDER BY CASE m.scope WHEN 'general' THEN 0 WHEN 'exam' THEN 1"
          " ELSE 2 END, COALESCE(ec.exam_name, qs.source_name, ''),"
          " m.updated_at DESC, m.id DESC")


class AssistantMemoriesMixin:
    """List, add, edit and delete the assistant's memories."""

    # -- reading ----------------------------------------------------------

    def list_assistant_memories(self, scope: Optional[str] = None, *,
                                bank_id: Optional[int] = None,
                                exam_id: Optional[int] = None,
                                include_pending: bool = False) -> List[Dict[str, Any]]:
        """Every memory, or those of one scope (and one bank or exam),
        general first, then by exam, then by bank, newest edit first.

        Active memories only, unless ``include_pending``: a memory still
        waiting for the student's answer is never in use (#1117), so only
        Settings, which shows it with Allow and Don't, asks for it."""
        where, params = [], []
        if not include_pending:
            where.append("m.status = 'active'")
        if scope is not None:
            if scope not in SCOPES:
                raise ValidationError(f"There is no memory scope {scope!r}.")
            where.append("m.scope = ?")
            params.append(scope)
        if bank_id is not None:
            where.append("m.question_source_id = ?")
            params.append(int(bank_id))
        if exam_id is not None:
            where.append("m.exam_context_id = ?")
            params.append(int(exam_id))
        sql = _SELECT + (" WHERE " + " AND ".join(where) if where else "") + _ORDER
        return self.fetchall(sql, tuple(params))

    def get_assistant_memory(self, memory_id: Any, *,
                             active_only: bool = False) -> Optional[Dict[str, Any]]:
        """One memory, whatever its status, or with ``active_only`` only an
        active one (what the assistant may update or forget)."""
        mid = _int_id(memory_id)
        if mid is None:
            return None
        sql = _SELECT + " WHERE m.id = ?" + (" AND m.status = 'active'" if active_only else "")
        return self.fetchone(sql, (mid,))

    def list_pending_assistant_memories(self) -> List[Dict[str, Any]]:
        """Every memory waiting for the student's answer: a new one
        (``status = 'pending'``), an edit of one in use (``pending_text``) or
        one in use waiting to be forgotten (``pending_forget``, #1102),
        oldest first, the order they were asked."""
        return self.fetchall(
            _SELECT + " WHERE m.status = 'pending' OR m.pending_text IS NOT NULL"
            " OR m.pending_forget = 1 ORDER BY m.updated_at, m.id")

    def assistant_memories_for(self, *, exam_id: Optional[int] = None,
                               bank_id: Optional[int] = None) -> Dict[str, List[Dict[str, Any]]]:
        """What the panel puts in front of the model at Send: the general
        memories, the open exam's and the open bank's, each newest edit
        first. A missing exam or bank gives an empty list."""
        out = {"general": self.list_assistant_memories("general"),
               "exam": [], "bank": []}
        if exam_id is not None:
            out["exam"] = self.list_assistant_memories("exam", exam_id=int(exam_id))
        if bank_id is not None:
            out["bank"] = self.list_assistant_memories("bank", bank_id=int(bank_id))
        return out

    # -- which bank and exam are open ---------------------------------------

    @staticmethod
    def _host_key(host: Any) -> str:
        host = str(host or "").strip().lower().rstrip(".")
        return host[4:] if host.startswith("www.") else host

    def assistant_bank_for_url(self, url: Any, *,
                               prefer_exam_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """The active bank whose address is on the same site as ``url`` (the
        question bank pane's page), as ``{id, name}``, or ``None``. The same
        host wins over a subdomain of it (``next.amboss.com`` under a bank
        saved as ``amboss.com``); between equals, a bank on
        ``prefer_exam_id`` wins, then the lowest id."""
        from urllib.parse import urlsplit
        try:
            host = self._host_key(urlsplit(str(url or "")).hostname)
        except ValueError:
            host = ""
        if not host:
            return None
        rows = self.fetchall(
            "SELECT id, source_name, url FROM question_sources"
            " WHERE user_id = ? AND is_active = 1 AND url IS NOT NULL AND url != ''"
            " ORDER BY id", (self.user_id,))
        on_exam = set()
        if prefer_exam_id is not None:
            on_exam = {r["question_source_id"] for r in self.fetchall(
                "SELECT question_source_id FROM question_source_exams"
                " WHERE exam_context_id = ?", (int(prefer_exam_id),))}
        best = None
        for row in rows:
            raw = row["url"].strip()
            try:
                bank_host = self._host_key(urlsplit(raw if "//" in raw else "//" + raw).hostname)
            except ValueError:
                continue
            if not bank_host:
                continue
            if bank_host == host:
                rank = 0
            elif host.endswith("." + bank_host) or bank_host.endswith("." + host):
                rank = 1
            else:
                continue
            key = (rank, 0 if row["id"] in on_exam else 1, row["id"])
            if best is None or key < best[0]:
                best = (key, row)
        if best is None:
            return None
        return {"id": best[1]["id"], "name": best[1]["source_name"]}

    # -- what a scope names -----------------------------------------------

    def _memory_target(self, scope: Any, bank_id: Any, exam_id: Any):
        """``(scope, bank_id, exam_id, label)`` checked against this
        profile, or a ValidationError with a sentence."""
        if scope not in SCOPES:
            raise ValidationError(
                "A memory's scope is 'bank' (one question bank), 'exam' (one "
                "exam) or 'general' (everything).")
        if scope == "general":
            if bank_id not in (None, "") or exam_id not in (None, ""):
                raise ValidationError(
                    "A general memory names no bank and no exam. Use scope "
                    "'bank' or 'exam' for one of those.")
            return "general", None, None, "everything"
        if scope == "bank":
            if exam_id not in (None, ""):
                raise ValidationError(
                    "A bank memory names a bank, not an exam. Use scope 'exam' "
                    "for something about an exam.")
            bid = _int_id(bank_id)
            row = None if bid is None else self.fetchone(
                "SELECT id, source_name FROM question_sources"
                " WHERE id = ? AND user_id = ? AND is_active = 1", (bid, self.user_id))
            if row is None:
                raise ValidationError(
                    f"There is no question bank {bank_id!r} in this profile.")
            return "bank", row["id"], None, row["source_name"]
        if bank_id not in (None, ""):
            raise ValidationError(
                "An exam memory names an exam, not a bank. Use scope 'bank' "
                "for something about a question bank.")
        eid = _int_id(exam_id)
        row = None if eid is None else self.fetchone(
            "SELECT id, exam_name FROM exam_contexts WHERE id = ? AND user_id = ?",
            (eid, self.user_id))
        if row is None:
            raise ValidationError(f"There is no exam {exam_id!r} in this profile.")
        return "exam", None, row["id"], row["exam_name"]

    # -- writing ----------------------------------------------------------

    def check_assistant_memory(self, scope: Any, text: Any, *, bank_id: Any = None,
                               exam_id: Any = None, new: bool = True) -> Dict[str, Any]:
        """Every rule :meth:`add_assistant_memory` applies, without writing:
        ``{scope, bank_id, exam_id, label, text, duplicate}`` (``label`` is
        the bank's or exam's name, or ``None`` in general), or a
        ValidationError with a sentence. The panel asks this before it asks
        the student about a memory (#1089), so the student is never asked
        about one that would be refused. ``new=False`` checks an edit of a
        memory already in the scope, which the per-scope cap does not
        refuse."""
        clean = _clean(text)
        scope, bid, eid, label = self._memory_target(scope, bank_id, exam_id)
        same = self.fetchall(
            "SELECT id, text, status FROM assistant_memories WHERE scope = ?"
            " AND question_source_id IS ? AND exam_context_id IS ?",
            (scope, bid, eid))
        wanted = " ".join(clean.split()).casefold()

        def match(status):
            return next((row["id"] for row in same if row["status"] == status
                         and " ".join(row["text"].split()).casefold() == wanted), None)
        duplicate = match("active")
        pending_duplicate = None if duplicate is not None else match("pending")
        # A pending memory counts against the cap: Allow would make it one
        # more in use, and the cap must hold then too.
        if (new and duplicate is None and pending_duplicate is None
                and len(same) >= MAX_PER_SCOPE):
            where = "in general" if scope == "general" else f"for {label}"
            raise ValidationError(
                f"There are already {MAX_PER_SCOPE} memories {where}, the "
                "most WIMI keeps. Update or forget one of them first.")
        return {"scope": scope, "bank_id": bid, "exam_id": eid,
                "label": None if scope == "general" else label, "text": clean,
                "duplicate": duplicate, "pending_duplicate": pending_duplicate}

    def add_assistant_memory(self, scope: Any, text: Any, *, bank_id: Any = None,
                             exam_id: Any = None, conversation_id: Any = None,
                             pending: bool = False) -> Dict[str, Any]:
        """Save a memory. Returns its row, with ``duplicate`` True when the
        scope already held the same text (nothing new is written).

        ``pending`` writes it as waiting for the student's answer (#1117);
        the same text already waiting is that memory, not a second one. An
        active save of text that is waiting (the student adding it by hand)
        makes the waiting memory active."""
        conv = _int_id(conversation_id)
        with self.transaction():
            checked = self.check_assistant_memory(scope, text, bank_id=bank_id,
                                                  exam_id=exam_id)
            if checked["duplicate"] is not None:
                found = self.get_assistant_memory(checked["duplicate"])
                found["duplicate"] = True
                return found
            if checked["pending_duplicate"] is not None:
                if not pending:
                    self.execute(
                        "UPDATE assistant_memories SET status = 'active',"
                        " updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (checked["pending_duplicate"],))
                found = self.get_assistant_memory(checked["pending_duplicate"])
                found["duplicate"] = False
                return found
            if conv is not None and not self.fetchone(
                    "SELECT 1 AS ok FROM assistant_conversations WHERE id = ?", (conv,)):
                conv = None
            cur = self.execute(
                "INSERT INTO assistant_memories (scope, question_source_id,"
                " exam_context_id, text, source_conversation_id, status)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (checked["scope"], checked["bank_id"], checked["exam_id"],
                 checked["text"], conv, "pending" if pending else "active"))
            new_id = int(cur.lastrowid)
        row = self.get_assistant_memory(new_id)
        row["duplicate"] = False
        return row

    def update_assistant_memory(self, memory_id: Any, text: Any) -> Dict[str, Any]:
        """Replace a memory's text. Its scope never changes: forget it and
        remember it again for another scope."""
        existing = self.get_assistant_memory(memory_id)
        if existing is None:
            raise ValidationError(f"There is no memory {memory_id!r}.")
        clean = _clean(text)
        with self.transaction():
            self.execute(
                "UPDATE assistant_memories SET text = ?, updated_at = CURRENT_TIMESTAMP"
                " WHERE id = ?", (clean, existing["id"]))
        return self.get_assistant_memory(existing["id"])

    def stage_assistant_memory_update(self, memory_id: Any, text: Any) -> Dict[str, Any]:
        """An edit of an active memory, waiting for the student's answer
        (#1117): the new text goes into ``pending_text`` and the memory keeps
        its old text, in use, until :meth:`resolve_assistant_memory`. A
        second edit asked before the first is answered replaces it."""
        existing = self.get_assistant_memory(memory_id, active_only=True)
        if existing is None:
            raise ValidationError(f"There is no memory {memory_id!r}.")
        clean = _clean(text)
        with self.transaction():
            self.execute(
                "UPDATE assistant_memories SET pending_text = ?, pending_forget = 0"
                " WHERE id = ?", (clean, existing["id"]))
        return self.get_assistant_memory(existing["id"])

    def stage_assistant_memory_forget(self, memory_id: Any) -> Dict[str, Any]:
        """Forgetting an active memory, waiting for the student's answer
        (#1102, owner: "Queue it too"): ``pending_forget`` is set and the
        memory stays in use until :meth:`resolve_assistant_memory`. A
        waiting edit of it is dropped: one change waits at a time."""
        existing = self.get_assistant_memory(memory_id, active_only=True)
        if existing is None:
            raise ValidationError(f"There is no memory {memory_id!r}.")
        with self.transaction():
            self.execute(
                "UPDATE assistant_memories SET pending_forget = 1, pending_text = NULL"
                " WHERE id = ?", (existing["id"],))
        return self.get_assistant_memory(existing["id"])

    def resolve_assistant_memory(self, memory_id: Any, allow: bool, *,
                                 expect_text: Optional[str] = None
                                 ) -> Optional[Dict[str, Any]]:
        """The student's Allow or Don't on a memory that is waiting (#1117).

        A new memory: Allow makes it active, Don't deletes it. An edit:
        Allow copies ``pending_text`` into ``text``, Don't clears it; the
        memory itself stays either way. Returns ``{"row", "outcome"}``
        (``outcome`` is ``saved``, ``changed``, ``discarded`` or
        ``kept_old``; for a memory waiting to be forgotten, #1102,
        ``forgotten`` or ``kept``), or ``None`` when nothing about it is waiting any more
        (answered elsewhere, or deleted). ``expect_text`` is the text the
        student was shown: if a newer edit has replaced it since, nothing is
        done and ``None`` is returned, so an answer never applies to text
        the student did not see."""
        row = self.get_assistant_memory(memory_id)
        if row is None:
            return None
        if row["status"] == "pending":
            if expect_text is not None and row["text"] != expect_text:
                return None
            with self.transaction():
                if allow:
                    self.execute(
                        "UPDATE assistant_memories SET status = 'active',"
                        " updated_at = CURRENT_TIMESTAMP WHERE id = ?", (row["id"],))
                else:
                    self.execute("DELETE FROM assistant_memories WHERE id = ?", (row["id"],))
            if allow:
                return {"row": self.get_assistant_memory(row["id"]), "outcome": "saved"}
            return {"row": row, "outcome": "discarded"}
        if row["pending_forget"]:
            # #1102: Allow deletes it; Don't keeps it, in use, as it was.
            if expect_text is not None and row["text"] != expect_text:
                return None
            with self.transaction():
                if allow:
                    self.execute("DELETE FROM assistant_memories WHERE id = ?", (row["id"],))
                else:
                    self.execute("UPDATE assistant_memories SET pending_forget = 0"
                                 " WHERE id = ?", (row["id"],))
            if allow:
                return {"row": row, "outcome": "forgotten"}
            return {"row": self.get_assistant_memory(row["id"]), "outcome": "kept"}
        if row["pending_text"] is None:
            return None
        if expect_text is not None and row["pending_text"] != expect_text:
            return None
        with self.transaction():
            if allow:
                self.execute(
                    "UPDATE assistant_memories SET text = pending_text, pending_text = NULL,"
                    " updated_at = CURRENT_TIMESTAMP WHERE id = ?", (row["id"],))
            else:
                self.execute("UPDATE assistant_memories SET pending_text = NULL"
                             " WHERE id = ?", (row["id"],))
        return {"row": self.get_assistant_memory(row["id"]),
                "outcome": "changed" if allow else "kept_old"}

    def delete_assistant_memory(self, memory_id: Any) -> Optional[Dict[str, Any]]:
        """Delete a memory for good; returns the row it was, or ``None``."""
        existing = self.get_assistant_memory(memory_id)
        if existing is None:
            return None
        with self.transaction():
            self.execute("DELETE FROM assistant_memories WHERE id = ?", (existing["id"],))
        return existing

    def touch_assistant_memories(self, memory_ids: Iterable[int]) -> int:
        """Record that these memories were put in front of the model, at most
        once a day each, so a busy conversation is not a write per Send."""
        ids = [i for i in (_int_id(m) for m in memory_ids or []) if i is not None]
        if not ids:
            return 0
        marks = ",".join("?" * len(ids))
        with self.transaction():
            cur = self.execute(
                f"UPDATE assistant_memories SET last_used_at = CURRENT_TIMESTAMP"
                f" WHERE id IN ({marks}) AND (last_used_at IS NULL"
                f" OR last_used_at < datetime('now', '-1 day'))", tuple(ids))
            return cur.rowcount
