"""User DB migration v40 -- one question bank may serve many exams (#989).

Announced on #989 before it was written. The owner's decisions (2026-11-12):

1. *"let's change the relationship up, to allow for multiple exams to share the
   same link to avoid cluttering"*.
2. Existing duplicates merge automatically: rows with the same name (ignoring
   case) become one bank listed on each exam, and everything that pointed at a
   merged row points at the bank that is kept. Rows whose addresses or types
   differ stay separate.
3. A bank with no exam is listed on every exam that exists when this runs.

Until now ``question_sources.exam_context`` named at most one exam, by NAME,
and NULL meant every exam. So a bank used for two exams was two rows.

What this does
--------------
1. Creates ``question_source_exams(question_source_id, exam_context_id)``, both
   ``ON DELETE CASCADE``. Keyed by exam **id**, so a rename moves nothing and a
   permanent exam delete takes the exam's links and never a bank.
2. Fills it from every ACTIVE row: ``exam_context`` matched exactly (as every
   read compared it) to an exam of the same ``user_id``; NULL linked to every
   exam of that user; a name no exam holds linked to nothing. An inactive
   (deleted) row gets no links and is not merged.
3. Merges active rows grouped by ``(user_id, lower(trim(source_name)))`` when
   every row in the group has the same ``source_type`` and their non-empty
   trimmed URLs are all equal. An empty or NULL URL fits any. The lowest id
   survives; it takes the first URL found if it had none (and likewise a
   description, question count or rating it lacked), and the union of the
   group's exam links. A group that does not fit is left alone; Settings marks
   its rows as sharing a name.

How a merge re-points
---------------------
Every column that references ``question_sources(id)`` is found from
``PRAGMA foreign_key_list`` on the live schema rather than from a list:
``review_sessions``, ``session_templates``, ``planned_sessions``,
``anki_search_templates``, ``anki_question_matches``, ``device_source_settings``
and the new junction table, today. ``user_preferences.pane_default_source_id``
is deliberately not a foreign key (m016) and is re-pointed by name.

Where moving a loser's row would break a UNIQUE key (``device_source_settings``'
``(device_id, source_id)``, the Anki tables, the junction's primary key), the
survivor's row is kept and the loser's colliding row is deleted first, loser by
loser so two losers cannot collide with each other either. Every other row is
moved with a plain ``UPDATE``: never ``UPDATE OR REPLACE`` (which would delete
the survivor's row) and never ``UPDATE OR IGNORE`` (which would also skip a row
failing some other constraint, and the loser's delete would then cascade it
away). If anything unforeseen fails, the migration raises and rolls back whole.
Only then are the loser rows deleted.

``exam_context`` stays on the table and is no longer read by anything. Rebuilding
``question_sources`` to drop it is not worth the risk to real data.

m037 runs before this on an older profile and unfiles a debris source that is
still in use (``exam_context = NULL``). Before this release NULL offered the bank
to every exam, so linking it to every exam here keeps what the student saw.

Mechanics
---------
``BEGIN`` is the first statement (m036), because this mixes DDL and DML and the
runner opens no transaction. Everything is inside ``upgrade`` because the runner
checksums that function alone (m037's docstring). Idempotent: a profile that
already has ``question_source_exams`` is left alone.
"""
from __future__ import annotations

import sqlite3

VERSION = 40
NAME = "shared_question_banks"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")

    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    if ("question_sources" not in tables or "exam_contexts" not in tables
            or "question_source_exams" in tables):
        # A partial registry without the tables, or already applied.
        return

    conn.execute(
        """
        CREATE TABLE question_source_exams (
            question_source_id INTEGER NOT NULL
                REFERENCES question_sources(id) ON DELETE CASCADE,
            exam_context_id    INTEGER NOT NULL
                REFERENCES exam_contexts(id) ON DELETE CASCADE,
            PRIMARY KEY (question_source_id, exam_context_id)
        ) WITHOUT ROWID
        """
    )
    conn.execute(
        "CREATE INDEX idx_question_source_exams_exam"
        " ON question_source_exams (exam_context_id)")

    # ---- backfill (decision 3 for NULL) --------------------------------
    conn.execute(
        """
        INSERT OR IGNORE INTO question_source_exams
            (question_source_id, exam_context_id)
        SELECT qs.id, ec.id
          FROM question_sources qs
          JOIN exam_contexts ec
            ON ec.user_id = qs.user_id
           AND (qs.exam_context IS NULL OR ec.exam_name = qs.exam_context)
         WHERE qs.is_active = 1
        """
    )

    # ---- merge duplicates (decision 2) ---------------------------------
    rows = conn.execute(
        """
        SELECT id, user_id, lower(trim(source_name)) AS k, source_type,
               trim(COALESCE(url, '')) AS u
          FROM question_sources
         WHERE is_active = 1
         ORDER BY id
        """
    ).fetchall()
    groups = {}
    for r in rows:
        groups.setdefault((r[1], r[2]), []).append(r)

    merges = []
    for members in groups.values():
        if len(members) < 2:
            continue
        if len({m[3] for m in members}) != 1:
            continue
        if len({m[4] for m in members if m[4]}) > 1:
            continue
        merges.append((members[0][0], [m[0] for m in members[1:]]))
    if not merges:
        return

    # Every column that references question_sources(id), read off the schema.
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    refs = []
    for table in tables:
        for fk in conn.execute(f"PRAGMA foreign_key_list('{table}')"):
            if fk[2] == "question_sources" and fk[4] in (None, "id"):
                refs.append((table, fk[3]))

    def unique_partners(table, column):
        """For each full UNIQUE key containing ``column``, its other columns."""
        out = []
        for idx in conn.execute(f"PRAGMA index_list('{table}')"):
            if not idx[2] or idx[4]:      # not unique, or partial
                continue
            cols = [c[2] for c in conn.execute(
                f"PRAGMA index_info('{idx[1]}')")]
            if column in cols and None not in cols:
                out.append([c for c in cols if c != column])
        return out

    partners = {(t, c): unique_partners(t, c) for t, c in refs}
    prefs_cols = {r[1] for r in conn.execute(
        "PRAGMA table_info('user_preferences')")} \
        if "user_preferences" in tables else set()

    for survivor, losers in merges:
        ids = [survivor] + losers
        marks = ",".join("?" * len(ids))
        fill = conn.execute(
            f"""
            SELECT
              (SELECT url FROM question_sources WHERE id IN ({marks})
                 AND trim(COALESCE(url, '')) != '' ORDER BY id LIMIT 1),
              (SELECT description FROM question_sources WHERE id IN ({marks})
                 AND trim(COALESCE(description, '')) != '' ORDER BY id LIMIT 1),
              (SELECT total_questions FROM question_sources WHERE id IN ({marks})
                 AND total_questions IS NOT NULL ORDER BY id LIMIT 1),
              (SELECT user_rating FROM question_sources WHERE id IN ({marks})
                 AND user_rating IS NOT NULL ORDER BY id LIMIT 1)
            """, tuple(ids) * 4).fetchone()
        conn.execute(
            """
            UPDATE question_sources
               SET url = CASE WHEN trim(COALESCE(url, '')) = '' THEN ? ELSE url END,
                   description = CASE WHEN trim(COALESCE(description, '')) = ''
                                      THEN COALESCE(?, description)
                                      ELSE description END,
                   total_questions = COALESCE(total_questions, ?),
                   user_rating = COALESCE(user_rating, ?),
                   updated_at = CURRENT_TIMESTAMP
             WHERE id = ?
            """, (fill[0], fill[1], fill[2], fill[3], survivor))

        for loser in losers:
            for (table, column) in refs:
                for others in partners[(table, column)]:
                    same = "".join(f" AND t2.{o} = {table}.{o}" for o in others)
                    conn.execute(
                        f"DELETE FROM {table} WHERE {column} = ?"
                        f" AND EXISTS (SELECT 1 FROM {table} t2"
                        f" WHERE t2.{column} = ?{same})",
                        (loser, survivor))
                conn.execute(
                    f"UPDATE {table} SET {column} = ? WHERE {column} = ?",
                    (survivor, loser))
            if "pane_default_source_id" in prefs_cols:
                conn.execute(
                    "UPDATE user_preferences SET pane_default_source_id = ?"
                    " WHERE pane_default_source_id = ?", (survivor, loser))
            conn.execute("DELETE FROM question_sources WHERE id = ?", (loser,))
