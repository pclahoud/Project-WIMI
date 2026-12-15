"""User DB migration v47 -- a review session records its kind (#998).

Owner's decision on #998 (2026-11-17): a session is *Practice* or a
*Practice exam*, shown and filterable, and nothing analyses the two
differently by default.

* ``review_sessions.session_kind`` -- nullable TEXT, CHECK
  ``('practice', 'practice_exam')``. ``NULL`` means *unspecified*, which is
  every session before this migration: the owner chose 3(b), so nothing is
  guessed from the bank's ``question_sources.source_type`` (a bank describes
  where questions come from, not how the student sat them). A guess written
  here could never later be told apart from a real choice.

SQLite allows a CHECK on an added column; every existing row is NULL, which
the CHECK passes. ``BEGIN`` opens the transaction itself (m036's rule); a
rerun changes nothing.
"""
import sqlite3

VERSION = 47
NAME = "session_kind"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(review_sessions)")}
    if "session_kind" not in columns:
        conn.execute(
            "ALTER TABLE review_sessions ADD COLUMN session_kind TEXT"
            " CHECK (session_kind IN ('practice', 'practice_exam'))")
