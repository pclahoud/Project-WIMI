"""User DB migration v54 -- what the in-app assistant remembers (#1089).

Reserved for #1089 (54). Owner, 2026-11-21: "a form of general memory ...
this specific is assigned to the individual banks, but also for the agent
itself to have a form of memory for exams and other things as well within
the actual SQLite file rather than just as a document. So that way it is
able to be backed up to the profile for use."

* ``assistant_memories`` -- one row per memory, a short note the assistant
  wrote for itself:

  - ``scope``: ``bank``, ``exam`` or ``general``. **Checked in code, not by
    a CHECK** (``AssistantMemoriesMixin``), on m049's reasoning: a CHECK can
    only be widened by a rebuild, and a fourth scope (a subject, say) is the
    obvious next request. The same goes for which id a scope needs: a bank
    memory names ``question_source_id`` and no exam, an exam memory names
    ``exam_context_id`` and no bank, a general memory names neither.
  - ``question_source_id`` / ``exam_context_id``: the bank or exam it is
    about, each ``ON DELETE CASCADE``. Deleting a bank in WIMI is a soft
    delete (``delete_question_source``), which keeps its memories, as it
    keeps ``bank_result_formats``; a permanent exam delete removes the
    exam's by cascade.
  - ``text``: the note. The CHECK is only a ceiling (non-blank, at most
    2,000 characters), far above the 500 the code allows, so the code's cap
    can move either way without a rebuild.
  - ``created_at`` / ``updated_at`` / ``last_used_at``: when it was written,
    last edited, and last put in front of the model (updated at most once a
    day, so a busy conversation is not a write per Send).
  - ``source_conversation_id``: the saved conversation it came from, if
    any, ``ON DELETE SET NULL`` (deleting a conversation keeps what it
    taught the assistant).

**No key, password or token is ever stored here**: the code refuses text
that looks like one, with a sentence.

No ``user_id``, on ``bank_result_formats``' precedent: the file is the
profile, and a bank's or exam's ownership is checked through its own row.
Profile data, so it travels in a ``.wimi``. Additive, no rebuild. ``BEGIN``
opens the transaction itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

VERSION = 54
NAME = "assistant_memories"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS assistant_memories (
            id INTEGER PRIMARY KEY,
            scope TEXT NOT NULL,
            question_source_id INTEGER
                REFERENCES question_sources(id) ON DELETE CASCADE,
            exam_context_id INTEGER
                REFERENCES exam_contexts(id) ON DELETE CASCADE,
            text TEXT NOT NULL CHECK (length(trim(text)) BETWEEN 1 AND 2000),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_used_at TEXT,
            source_conversation_id INTEGER
                REFERENCES assistant_conversations(id) ON DELETE SET NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_assistant_memories_bank"
        " ON assistant_memories (question_source_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_assistant_memories_exam"
        " ON assistant_memories (exam_context_id)"
    )
