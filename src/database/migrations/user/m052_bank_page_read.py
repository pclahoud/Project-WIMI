"""User DB migration v52 -- whether the assistant may read the question bank page, per computer (#1078).

52 was reserved for #1078 on 2026-11-21, with 51 taken by #1077 on a parallel
branch, so until the two merge this branch's registry has a gap at 51.

Owner, 2026-11-21: the assistant panel gets a tool that reads the page open
in the question bank pane, "behind its own switch, off until you turn it
on". This is the switch.

* ``bank_page_read_enabled`` -- ``0`` (the default) refuses every read;
  ``1`` lets the in-app assistant read the current tab of the pane when it
  decides to. Device-local, on ``mcp_write_enabled``'s reasoning: it governs
  what a process on THIS computer may do with THIS computer's pane, whose
  logins and pages are this machine's (``app_data/browser_pane/`` does not
  travel). A profile carried to another computer arrives with reading off
  there.

No CHECK constraint, on m021's reasoning. ``BEGIN`` opens the transaction
itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

VERSION = 52
NAME = "bank_page_read"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(device_settings)")}
    if "bank_page_read_enabled" not in columns:
        conn.execute("ALTER TABLE device_settings ADD COLUMN "
                     "bank_page_read_enabled INTEGER NOT NULL DEFAULT 0")
