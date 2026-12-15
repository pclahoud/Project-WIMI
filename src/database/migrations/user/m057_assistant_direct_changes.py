"""User DB migration v57 -- the assistant changes things directly (#1117 Wave 1).

Announced on #1117 (comment 14874) before it was written. **v56 is Wave 0's**
(``assistant_memories.status``), built on another branch at the same time;
this one is numbered 57 so the two never collide, and whichever merges
second moves the registry snapshot test.

* ``question_entries.assistant_review`` -- INTEGER NOT NULL DEFAULT 0,
  CHECK 0/1. 1 on an entry an assistant made (``entry.create``,
  ``entry.block_results``, ``import.session``) that the student has not yet
  gone through. An entry is a draft while it is missing a required field
  OR while this is 1 (owner's decision 4 on #1117: a batch the assistant
  logs is saved as drafts for the student to go through). The student's own
  Save clears it (``EntriesMixin.finish_assistant_review``). Every existing
  entry reads 0, so no existing entry changes its draft state.

* ``assistant_marks`` -- what an applied assistant change touched, so a page
  can draw "Entered by the AI assistant" over it (decisions 2 and 3):
  - ``proposal_id``: the change, ``ON DELETE CASCADE``.
  - ``target_kind`` / ``target_id``: what it touched (an entry, a weight
    edge, a subject, a plan, the preferences ...). The preferences are one
    per profile and name no row, so their marks carry ``target_id`` 0. A
    kind is free text checked in code (m049's reasoning: a CHECK only
    widens by a rebuild).
  - ``field``: the field on it, NULL for the whole object.
  - ``created_at`` / ``cleared_at``: when it was made, and when the student
    edited that field (the mark stays until then, decision 3).
  Indexed on ``(target_kind, target_id)``, which is how every page reads it.

Profile data, so it travels in a ``.wimi``. Additive, no rebuild. ``BEGIN``
opens the transaction itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

from .._helpers import add_column_if_missing

VERSION = 57
NAME = "assistant_direct_changes"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    add_column_if_missing(
        conn, "question_entries", "assistant_review",
        "INTEGER NOT NULL DEFAULT 0 CHECK (assistant_review IN (0, 1))")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS assistant_marks (
            id INTEGER PRIMARY KEY,
            proposal_id INTEGER NOT NULL
                REFERENCES assistant_proposals(id) ON DELETE CASCADE,
            target_kind TEXT NOT NULL,
            target_id INTEGER NOT NULL,
            field TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            cleared_at TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_assistant_marks_target"
        " ON assistant_marks (target_kind, target_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_assistant_marks_proposal"
        " ON assistant_marks (proposal_id)"
    )
