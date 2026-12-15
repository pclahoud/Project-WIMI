"""User DB migration v60 -- a memory waiting to be forgotten (#1102).

Owner, on #1102 (after Wave 1): forgetting a memory during a loop run is
"Queue it too". Inside a run ``forget_memory`` is neither refused nor
applied: it waits for the student's answer after the run, like a save.
Option 1 of the two laid out on #1102 (a migration), approved; announced on
#1102 and #1153 before it was written (#1153 moved to m061 so the numbers
stay in order).

* ``assistant_memories.pending_forget`` -- INTEGER NOT NULL, DEFAULT 0,
  CHECK ``(0, 1)``. 1 is an ACTIVE memory the assistant asked to forget:
  it stays in use, with its text, until the student answers. Allow deletes
  it; Don't clears the flag. Every existing row is 0.

Why an additive column and not a third ``status`` value: m056 put
``CHECK (status IN ('active', 'pending'))`` on the column itself, and SQLite
can only widen a column's CHECK by rebuilding the table. A rebuild of a table
holding the student's memories for one flag is the expensive choice; a new
column with its own CHECK is not. ``status = 'pending'`` also already means
"a new memory not allowed yet", while a memory waiting to be forgotten is in
use, so it is a different state rather than another value of the same one.

``BEGIN`` opens the transaction itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

from .._helpers import add_column_if_missing

VERSION = 60
NAME = "assistant_memory_queued_forget"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    add_column_if_missing(
        conn, "assistant_memories", "pending_forget",
        "INTEGER NOT NULL DEFAULT 0 CHECK (pending_forget IN (0, 1))")
