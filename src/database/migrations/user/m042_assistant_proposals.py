"""User DB migration v42 -- the assistant's proposal store and write switch (#984 Wave 1).

Announced on #984 (comment #13415) before it was written.

Every change an AI assistant asks for is a PROPOSAL the student accepts in
WIMI (owner's decision 3 on #984). This adds the store those proposals live
in, and the per-computer switch that allows them at all (decision 9):

* ``assistant_batches`` -- one per MCP session (or panel conversation).
  ``origin_client`` is what the client SAID it was (MCP ``clientInfo``); it
  is self-reported and labelled so wherever it is shown.
* ``assistant_proposals`` -- one row per proposed operation. ``payload_json``
  is what the assistant asked for, ``fingerprint`` the state it was asked
  against, ``before_json`` / ``result_json`` / ``applied_fingerprint`` what
  accepting it did, which is what a batch undo reads back.
  ``depends_on_proposal_id`` names another proposal in the same batch that
  must be applied first (decision 17).
* ``device_settings.mcp_write_enabled`` -- off by default. Device-local
  (#126): the clients it governs are processes on THIS computer.

Both tables are profile data and travel in a ``.wimi``. No AUTOINCREMENT:
the MCP server inserts into these tables through a connection whose
authorizer allows INSERT on exactly these two tables, and an AUTOINCREMENT
key would also write ``sqlite_sequence``.

``BEGIN`` opens the transaction itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

VERSION = 42
NAME = "assistant_proposals"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS assistant_batches (
            id INTEGER PRIMARY KEY,
            uid TEXT NOT NULL UNIQUE,
            origin_kind TEXT NOT NULL
                CHECK (origin_kind IN ('panel', 'mcp')),
            origin_client TEXT,
            title TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            undone_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS assistant_proposals (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL
                REFERENCES assistant_batches(id) ON DELETE CASCADE,
            op TEXT NOT NULL,
            target_kind TEXT,
            target_id INTEGER,
            payload_json TEXT NOT NULL,
            rationale TEXT,
            fingerprint TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'applied', 'rejected', 'stale',
                                  'failed', 'undone')),
            reject_note TEXT,
            before_json TEXT,
            result_json TEXT,
            applied_fingerprint TEXT,
            error TEXT,
            depends_on_proposal_id INTEGER
                REFERENCES assistant_proposals(id) ON DELETE SET NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            decided_at TEXT,
            applied_at TEXT,
            undone_at TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_assistant_proposals_batch"
        " ON assistant_proposals (batch_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_assistant_proposals_status"
        " ON assistant_proposals (status)")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(device_settings)")}
    if "mcp_write_enabled" not in columns:
        conn.execute(
            "ALTER TABLE device_settings ADD COLUMN"
            " mcp_write_enabled INTEGER NOT NULL DEFAULT 0")
