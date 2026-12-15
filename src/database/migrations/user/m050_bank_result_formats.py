"""User DB migration v50 -- a question bank's remembered results format, per exam (#831 Wave 4).

Reserved on #831 (comment 14459) before it was written. Owner, 2026-11-19:
"Make it such that the first run of the assistant searches for itself, and
then confirms with the user." On a bank's first block of results on an exam
the assistant works out which column says right or wrong and which columns
name the bank's categories; the student confirms that reading on the
proposal card, and accepting it remembers it here, so later blocks from the
same bank on the same exam use it and the card does not ask again.

* ``bank_result_formats`` -- one row per (bank, exam):
  ``question_source_id`` and ``exam_context_id`` (UNIQUE together, each
  ``ON DELETE CASCADE``), ``result_column`` (the column the result is read
  from), ``category_columns`` (a JSON list of column names, at most four)
  and ``question_id_column`` (the column holding the bank's own question id,
  or NULL). **Per exam, not per bank** (owner, #831 comment 14474): one
  bank's results can read differently on two exams. A format confirmed on
  another exam is offered for import when the bank is linked to a new one,
  and can be copied in Settings; the category -> subject mappings, m048's
  ``bank_category_subjects``, are never copied.

No ``user_id``, on ``anki_question_matches``' and ``bank_category_subjects``'
precedent. Profile data, so it travels in a ``.wimi``. Deleting a bank in
WIMI is a soft delete (``delete_question_source``), which keeps the rows; a
permanent exam delete removes that exam's by cascade.

This module was changed in place before it merged (keyed per bank in its
first draft); no released database has applied it. Additive, no rebuild.
``BEGIN`` opens the transaction itself (m036's rule); a rerun changes
nothing.
"""
import sqlite3

VERSION = 50
NAME = "bank_result_formats"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bank_result_formats (
            id INTEGER PRIMARY KEY,
            question_source_id INTEGER NOT NULL
                REFERENCES question_sources(id) ON DELETE CASCADE,
            exam_context_id INTEGER NOT NULL
                REFERENCES exam_contexts(id) ON DELETE CASCADE,
            result_column TEXT NOT NULL
                CHECK (length(result_column) BETWEEN 1 AND 60),
            category_columns TEXT NOT NULL DEFAULT '[]',
            question_id_column TEXT
                CHECK (question_id_column IS NULL
                       OR length(question_id_column) BETWEEN 1 AND 60),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (question_source_id, exam_context_id)
        )
        """
    )
