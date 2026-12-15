"""User DB migration v62 -- whether the assistant may read and change Anki, per computer (#1203).

Owner, 2026-12-11 (#1203, Q8: "Option A and C", confirmed as "No existing
switch"): the assistant's Anki tools have two switches of their own, both
off by default, and no existing switch gates them -- not
``anki_integration_enabled`` (the entry page's Anki panel) and not
``mcp_write_enabled`` (the assistant's changes in WIMI).

* ``assistant_anki_read_enabled`` -- ``0`` (the default) refuses every Anki
  read tool; ``1`` lets an assistant read the student's Anki collection.
* ``assistant_anki_change_enabled`` -- ``0`` (the default) refuses every
  Anki change; ``1`` lets an assistant change Anki, together with the read
  switch (a change starts with a read).

Device-local on m052's and m053's reasoning: AnkiConnect is a process on
THIS computer (``127.0.0.1``, the ``ankiconnect_host`` case), so a profile
carried to another computer arrives with both off there.

No CHECK constraint, on m021's reasoning. ``BEGIN`` opens the transaction
itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

VERSION = 62
NAME = "assistant_anki_switches"

COLUMNS = ("assistant_anki_read_enabled", "assistant_anki_change_enabled")


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(device_settings)")}
    for column in COLUMNS:
        if column not in columns:
            conn.execute(f"ALTER TABLE device_settings ADD COLUMN "
                         f"{column} INTEGER NOT NULL DEFAULT 0")
