"""User DB migration v58 -- a default error type keeps its identity (#1142).

Owner 2026-11-27 (#1142): error types and groups can be renamed, and a
renamed default stays renamed. Until now ``seed_default_tags`` recognised
the 5 default groups and 16 default types by NAME, so renaming *Careless
Mistake* to *Slip* would have put a fresh *Careless Mistake* on the next new
exam beside it.

* ``tags.default_key`` -- TEXT, NULL for every type a student made. A
  default carries ``group:<default group name>`` or ``type:<default type
  name>``, the names it shipped with, which never change even when the row's
  ``tag_name`` does. Unique where not NULL, so one row per default.

Backfill: each default is claimed by the row that has its shipped name in
the shipped place (a group at the top level; a type directly under its
default group's row), active or not. A row the student renamed before this
migration cannot be recognised and is left unclaimed; the seeder then falls
back to the name, which is what happened before.

The names are written out here, not imported from ``tags.py``, because a
migration must keep doing what it did when it was first applied.

Additive, no rebuild. ``BEGIN`` opens the transaction itself (m036's rule);
a rerun changes nothing.
"""
import sqlite3

from .._helpers import add_column_if_missing

VERSION = 58
NAME = "error_type_default_keys"

_DEFAULTS = (
    ('Knowledge Issues',
     ('Knowledge Gap', 'Memory Failure', 'Misunderstanding')),
    ('Reading & Interpretation', ('Misread Question',)),
    ('Execution Errors',
     ('Calculation Error', 'Careless Mistake', 'Incomplete Solution',
      'Wrong Approach')),
    ('Test Strategy',
     ('Time Pressure', 'Second-Guessing', 'Elimination Error',
      'Poor Prioritization', 'Wrong Guess Strategy')),
    ('Mental & Physical State',
     ('Anxiety Related', 'Focus Problem', 'Fatigue Related')),
)


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    add_column_if_missing(conn, "tags", "default_key", "TEXT")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_tags_default_key"
        " ON tags (default_key) WHERE default_key IS NOT NULL"
    )
    for group_name, type_names in _DEFAULTS:
        group = conn.execute(
            "SELECT id FROM tags WHERE parent_id IS NULL AND is_group = 1"
            " AND tag_name = ?", (group_name,)).fetchone()
        if group is None:
            continue
        conn.execute(
            "UPDATE tags SET default_key = ? WHERE id = ? AND default_key IS NULL"
            " AND NOT EXISTS (SELECT 1 FROM tags WHERE default_key = ?)",
            (f"group:{group_name}", group[0], f"group:{group_name}"))
        for type_name in type_names:
            conn.execute(
                "UPDATE tags SET default_key = ?"
                " WHERE parent_id = ? AND IFNULL(is_group, 0) = 0 AND tag_name = ?"
                " AND default_key IS NULL"
                " AND NOT EXISTS (SELECT 1 FROM tags WHERE default_key = ?)",
                (f"type:{type_name}", group[0], type_name, f"type:{type_name}"))
