"""The assistant panel's past conversations (#1077, m051).

Owner, 2026-11-21: keep past conversations, stored in the profile so they
travel with a ``.wimi``; one runs at a time. This replaced the v1 rule
(owner's answer 13 on #984: conversations in memory only).

What is stored is what ``Conversation.wire()`` returns -- the student's
messages, the assistant's text and tool calls, and the tool results -- and
which provider and model the panel's settings named at the last send.
**Never a key**: a hosted provider's key lives in the OS credential store,
and nothing here takes one. The GUI's connection writes these rows, on the
main thread (``AssistantPanelBridge``); the panel's jobs thread never
touches a database.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from ..exceptions import ValidationError

__all__ = ["AssistantConversationsMixin", "TITLE_MAX", "conversation_title"]

#: Longest title kept; the CHECK in m051 allows 200.
TITLE_MAX = 80

#: How many conversations the panel's list shows, newest first.
LIST_LIMIT = 100


def conversation_title(first_message: str) -> str:
    """The student's first message on one line, cut to :data:`TITLE_MAX`.
    A message that opens with a quote sent from the question-bank pane
    (#1024, ``> ...`` lines) is named by the quote's text, not by ``>``."""
    text = re.sub(r"(?m)^>\s?", "", first_message or "")
    text = " ".join(text.split())
    if not text:
        return "Conversation"
    if len(text) > TITLE_MAX:
        text = text[:TITLE_MAX - 3].rstrip() + "..."
    return text


_STAMP = "%Y-%m-%d %H:%M:%S.%f"


class AssistantConversationsMixin:
    """List, read, save and delete the panel's conversations."""

    def list_assistant_conversations(self, limit: int = LIST_LIMIT) -> List[Dict[str, Any]]:
        rows = self.fetchall(
            "SELECT id, title, provider, model, created_at, updated_at,"
            " json_array_length(messages_json) AS message_count"
            " FROM assistant_conversations"
            " ORDER BY updated_at DESC, id DESC LIMIT ?",
            (int(limit),),
        )
        return rows

    def get_assistant_conversation(self, conversation_id: int) -> Optional[Dict[str, Any]]:
        row = self.fetchone(
            "SELECT id, title, provider, model, created_at, updated_at, messages_json"
            " FROM assistant_conversations WHERE id = ?",
            (int(conversation_id),),
        )
        if row is None:
            return None
        try:
            messages = json.loads(row.pop("messages_json") or "[]")
        except ValueError:
            messages = []
        row["messages"] = messages if isinstance(messages, list) else []
        return row

    def save_assistant_conversation(self, conversation_id: Optional[int], *,
                                    messages: List[Dict[str, Any]],
                                    provider: Optional[str] = None,
                                    model: Optional[str] = None,
                                    title: Optional[str] = None) -> int:
        """Insert a conversation (``conversation_id`` None) or replace an
        existing one's messages. Returns the row id. A conversation with no
        student message is not saved: there is nothing to name it by."""
        if not isinstance(messages, list):
            raise ValidationError("messages must be a list")
        firsts = [m.get("text") for m in messages
                  if isinstance(m, dict) and m.get("role") == "user" and m.get("text")]
        if not firsts:
            raise ValidationError("A conversation is saved once the student has sent a message.")
        name = conversation_title(title or firsts[0])
        body = json.dumps(messages, ensure_ascii=False)
        with self.transaction():
            stamp = self._next_conversation_stamp()
            if conversation_id is not None:
                cur = self.execute(
                    "UPDATE assistant_conversations SET messages_json = ?, provider = ?,"
                    " model = ?, updated_at = ? WHERE id = ?",
                    (body, provider, model, stamp, int(conversation_id)),
                )
                if cur.rowcount:
                    return int(conversation_id)
            cur = self.execute(
                "INSERT INTO assistant_conversations (title, provider, model, messages_json,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (name, provider, model, body, stamp, stamp),
            )
            return int(cur.lastrowid)

    def _next_conversation_stamp(self) -> str:
        """Now in UTC, to the microsecond, and always later than every
        stored ``updated_at``: the list is newest first, and two saves in
        the same instant must still keep the order they happened in."""
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        row = self.fetchone("SELECT MAX(updated_at) AS latest FROM assistant_conversations")
        latest = (row or {}).get("latest")
        if latest:
            try:
                previous = datetime.strptime(latest, _STAMP)
            except ValueError:
                previous = None
            if previous is not None and previous >= now:
                now = previous + timedelta(microseconds=1)
        return now.strftime(_STAMP)

    def delete_assistant_conversation(self, conversation_id: int) -> bool:
        with self.transaction():
            cur = self.execute("DELETE FROM assistant_conversations WHERE id = ?",
                               (int(conversation_id),))
            return cur.rowcount > 0
