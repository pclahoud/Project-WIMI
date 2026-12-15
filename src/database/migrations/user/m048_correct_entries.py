"""User DB migration v48 -- correct entries and counted session totals (#831).

Announced on #831 (comment 14274) before it was written. The owner's design
is ``docs/planning/ACCURACY_AND_CORRECT_ENTRIES_PLAN.md``; this is its one
user migration (three added columns and one new table, **no rebuild**).

* ``question_entries.is_correct`` -- INTEGER NOT NULL DEFAULT 0, CHECK 0/1.
  Every existing entry is a mistake, which is what WIMI recorded until now,
  so the default is the truth for every existing row.
* ``review_sessions.totals_source`` -- TEXT NOT NULL DEFAULT ``'typed'``,
  CHECK ``('typed', 'logged')``. ``'typed'`` is every session before this
  migration: its totals are what the student typed and it stays mistake-only.
  A ``'logged'`` session counts its totals from its entries when they are
  read (``SessionsMixin.session_totals_select``); its stored
  ``total_questions``/``total_incorrect`` are the placeholder ``(1, 0)``,
  because ``total_questions`` is ``CHECK (> 0)`` and relaxing that would
  rebuild a table every entry cascades from.
* ``user_preferences.include_correct_by_view`` -- TEXT NOT NULL DEFAULT
  ``'{}'``, a JSON object of view key -> boolean. **No CHECK**, on m028's and
  m031's reasoning: a CHECK on ``user_preferences`` can only be widened by a
  rebuild. It is kept off the ``UserPreferences`` dataclass like
  ``tour_seen_steps`` (m031), so a Settings save cannot overwrite it.
* ``bank_category_subjects`` -- a bank's remembered category -> subject
  mappings (Wave 4's block results). Keyed by (bank, exam) with no
  ``user_id``, on ``anki_question_matches``' precedent (m034); profile data,
  so it travels in a ``.wimi``. Only the table lands here; its domain
  methods are Wave 4's.

SQLite allows a CHECK on an added column, and #593's fingerprint reads it
from the stored ``CREATE TABLE`` text on fresh and migrated databases alike,
so nothing goes into ``LEGACY_MISSING_CHECKS``. ``BEGIN`` opens the
transaction itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

from .._helpers import add_column_if_missing

VERSION = 48
NAME = "correct_entries"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    add_column_if_missing(
        conn, "question_entries", "is_correct",
        "INTEGER NOT NULL DEFAULT 0 CHECK (is_correct IN (0, 1))")
    add_column_if_missing(
        conn, "review_sessions", "totals_source",
        "TEXT NOT NULL DEFAULT 'typed' CHECK (totals_source IN ('typed', 'logged'))")
    add_column_if_missing(
        conn, "user_preferences", "include_correct_by_view",
        "TEXT NOT NULL DEFAULT '{}'")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bank_category_subjects (
            id INTEGER PRIMARY KEY,
            question_source_id INTEGER NOT NULL REFERENCES question_sources(id) ON DELETE CASCADE,
            exam_context_id    INTEGER NOT NULL REFERENCES exam_contexts(id)    ON DELETE CASCADE,
            category_key   TEXT NOT NULL CHECK (length(category_key) BETWEEN 1 AND 500),
            category_label TEXT NOT NULL,
            subject_node_id INTEGER NOT NULL REFERENCES subject_nodes(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (question_source_id, exam_context_id, category_key)
        )
        """
    )
