"""User DB migration v56 -- a memory waiting for the student's answer (#1117
Wave 0, owner decision 7: "A memory prompt waits until answered ... If the
student switches profiles or closes WIMI while it waits, it comes back the
next time that profile opens").

Announced on #1117 (comment 14874) before it was written.

* ``assistant_memories.status`` -- TEXT NOT NULL, DEFAULT ``'active'``,
  CHECK ``('active', 'pending')``. ``'pending'`` is a memory the assistant
  asked to remember that the student has not allowed yet. Every existing row
  is ``'active'``. A pending memory is never put in front of the model and
  never listed to it; Allow makes it ``'active'``, Don't deletes it.
* ``assistant_memories.pending_text`` -- TEXT, NULL by default, CHECK the
  same 1..2,000 characters as ``text``. The text an ``update_memory`` is
  waiting to give an ACTIVE memory: the memory keeps its old text (and keeps
  being used) until the student allows the change, which copies
  ``pending_text`` into ``text``; Don't clears it. A second column rather
  than a second row, so an edit waiting for an answer never hides the memory
  it would change and never counts against the per-scope cap.

The CHECKs are on a new column of a table nothing has ever rebuilt, and both
ranges are the ones code already applies, so neither will need widening
(m049's reason for leaving CHECKs off ``user_preferences`` does not arise).
``BEGIN`` opens the transaction itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

from .._helpers import add_column_if_missing

VERSION = 56
NAME = "assistant_memory_status"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    add_column_if_missing(
        conn, "assistant_memories", "status",
        "TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'pending'))")
    add_column_if_missing(
        conn, "assistant_memories", "pending_text",
        "TEXT CHECK (pending_text IS NULL OR length(trim(pending_text)) BETWEEN 1 AND 2000)")
