"""User DB migration v41 -- the order a bank was set on an exam (#991).

Announced on #991 and #984 before it was written. The owner's decisions
(2026-11-12): the browser pane shows the open session's exam's banks, opens
the session's own bank when it launches, and *"default bank is set to the
first set qbank"* -- the first bank set on that exam.

``question_source_exams`` (m040) recorded which exams a bank is on and not in
what order, so "first set" had nothing to read. This adds
``link_order INTEGER``, the bank's position on that exam: 1 is the first bank
set. New links take one more than the exam's highest.

The backfill ranks each exam's existing links by bank id. m040 created every
link at once, so its own rows carry no order to recover; bank id is the order
the banks were created, which is the nearest record of the order they were
set.

``ALTER TABLE ... ADD COLUMN`` is allowed on a ``WITHOUT ROWID`` table. The
column is nullable because ADD COLUMN cannot take a computed default; every
writer sets it, and readers sort a NULL last. ``BEGIN`` opens the transaction
itself (m036's rule), and a rerun changes nothing.
"""
import sqlite3

VERSION = 41
NAME = "bank_link_order"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    columns = {r[1] for r in conn.execute(
        "PRAGMA table_info(question_source_exams)")}
    if "link_order" not in columns:
        conn.execute(
            "ALTER TABLE question_source_exams ADD COLUMN link_order INTEGER")
    conn.execute(
        """
        UPDATE question_source_exams
        SET link_order = (
            SELECT COUNT(*) FROM question_source_exams q2
            WHERE q2.exam_context_id = question_source_exams.exam_context_id
              AND q2.question_source_id <= question_source_exams.question_source_id
        )
        WHERE link_order IS NULL
        """
    )
