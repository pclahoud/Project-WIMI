"""User DB migration v51 -- the assistant panel's past conversations (#1077).

Reserved for #1077 (51; #1078 takes 52). Owner, 2026-11-21: keep past
conversations, "a list of earlier conversations to reopen, stored in the
profile so it travels with a ``.wimi``; one runs at a time". This replaces
the AI assistant plan's v1 rule (owner's answer 13 on #984: conversations
in memory only).

* ``assistant_conversations`` -- one row per conversation the panel ran:
  ``title`` (the student's first message, trimmed), ``provider`` and
  ``model`` (which model produced it, as the panel's settings named them at
  the last send; either may be NULL for a conversation saved before a
  model was chosen, which the panel cannot do but a hand-built row can),
  ``created_at`` / ``updated_at``, and ``messages_json``: the
  conversation's messages as ``Conversation.wire()`` gives them (the
  student's messages, the assistant's text and tool calls, and the tool
  results), a JSON list.

**No key is ever stored here.** A hosted provider's key stays in the OS
credential store (``app.assistant.keystore``); nothing in a conversation's
messages carries it, and the panel writes only ``wire()``.

No ``user_id``, on ``bank_result_formats``' precedent: the file is the
profile. Profile data, so it travels in a ``.wimi``. Additive, no rebuild.
``BEGIN`` opens the transaction itself (m036's rule); a rerun changes
nothing.
"""
import sqlite3

VERSION = 51
NAME = "assistant_conversations"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS assistant_conversations (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
            provider TEXT,
            model TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            messages_json TEXT NOT NULL DEFAULT '[]'
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_assistant_conversations_updated"
        " ON assistant_conversations (updated_at)"
    )
