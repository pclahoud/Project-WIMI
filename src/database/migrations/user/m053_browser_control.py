"""User DB migration v53 -- whether the assistant may control the question bank pane, per computer (#1079).

Owner, 2026-11-21 (#1079 comment 14555): "Yes, full control". The in-app
assistant may navigate, scroll, find, click, type and press keys in the
question bank pane on its own, behind its own switch, off by default and
separate from #1078's reading switch (``bank_page_read_enabled``, m052).

* ``browser_control_enabled`` -- ``0`` (the default) refuses every action;
  ``1`` lets the in-app assistant act in the pane's current tab. Device-local
  on m052's reasoning: it governs what a process on THIS computer may do with
  THIS computer's pane, whose logins are this machine's
  (``app_data/browser_pane/`` does not travel). A profile carried to another
  computer arrives with control off there.

No CHECK constraint, on m021's reasoning. ``BEGIN`` opens the transaction
itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

VERSION = 53
NAME = "browser_control"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(device_settings)")}
    if "browser_control_enabled" not in columns:
        conn.execute("ALTER TABLE device_settings ADD COLUMN "
                     "browser_control_enabled INTEGER NOT NULL DEFAULT 0")
