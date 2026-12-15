"""User DB migration v59 -- the record of an assistant loop run (#1102 Wave 0).

Owner's decisions on #1102 (comments 15064 and 15264): a loop run takes one
question at a time, each its own short turn, with progress kept in the
database so a run can be paused and resumed, also after a restart; a run
belongs to a WIMI review session; its changes are one batch; a failed
question is logged and skipped. Plan: ``docs/planning/ASSISTANT_LOOP_TASKS_PLAN.md``.

* ``assistant_loop_runs`` -- one row per run:
  - ``instruction``: the student's (or outside client's) instruction.
  - ``collect_mode``: ``metadata`` or ``with_text`` (decision 1, asked on
    every run and never remembered).
  - ``question_cap`` / ``pause_seconds``: what this run was started with
    (decisions 3 and 5). Ranges are checked in code.
  - ``session_id``: the review session the run's entries go into (decision
    6), ``ON DELETE CASCADE`` from ``review_sessions``.
  - ``batch_id``: the run's one ``assistant_batches`` row, ``ON DELETE
    SET NULL`` (owner 2026-12-02: a hard-deleted batch leaves the run's
    history in place, unlinked). NULL until the run starts: an outside
    client's run waits on the activity bar for the student's Start, and
    nothing is filed before.
  - ``started_by``: ``panel``, or an outside client's cleaned label. Free
    text checked in code.
  - ``status``: ``waiting``, ``running``, ``paused``, ``finished``,
    ``stopped``, with ``pause_reason`` for a paused or stopped run.
  - ``created_at`` / ``updated_at``.

* ``assistant_loop_items`` -- one row per question the run reached:
  ``run_id`` (``ON DELETE CASCADE``), ``ordinal`` (1, 2, ... unique within
  the run), ``status`` ``pending``, ``done``, ``failed``, ``skipped``,
  ``reason``, ``started_at``, ``finished_at`` and a short ``note``.

* ``user_preferences.loop_question_cap`` and ``loop_pause_seconds`` --
  INTEGER, NULL meaning the default (40 and 3, decision 5). **No CHECK**, on
  m049's and m055's reasoning: a CHECK on ``user_preferences`` only widens
  by a rebuild, so the ranges (1 to 200, 1 to 30) are checked in
  ``PreferencesMixin``. Judgements about a run, not about this computer
  (#126/#129's test), so they travel with the profile.

The two new tables are closed vocabularies decided by the owner, so their
``collect_mode`` and ``status`` carry CHECKs; nothing else does. Profile
data, so all of it travels in a ``.wimi``; neither table has a ``user_id``
or an exam name. Additive, no rebuild. ``BEGIN`` opens the transaction
itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

from .._helpers import add_column_if_missing

VERSION = 59
NAME = "assistant_loop_runs"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS assistant_loop_runs (
            id INTEGER PRIMARY KEY,
            instruction TEXT NOT NULL,
            collect_mode TEXT NOT NULL DEFAULT 'metadata'
                CHECK (collect_mode IN ('metadata', 'with_text')),
            question_cap INTEGER NOT NULL,
            pause_seconds INTEGER NOT NULL,
            session_id INTEGER NOT NULL
                REFERENCES review_sessions(id) ON DELETE CASCADE,
            batch_id INTEGER
                REFERENCES assistant_batches(id) ON DELETE SET NULL,
            started_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'waiting'
                CHECK (status IN ('waiting', 'running', 'paused',
                                  'finished', 'stopped')),
            pause_reason TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_assistant_loop_runs_session"
        " ON assistant_loop_runs (session_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_assistant_loop_runs_status"
        " ON assistant_loop_runs (status)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS assistant_loop_items (
            id INTEGER PRIMARY KEY,
            run_id INTEGER NOT NULL
                REFERENCES assistant_loop_runs(id) ON DELETE CASCADE,
            ordinal INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'done', 'failed', 'skipped')),
            reason TEXT,
            started_at TEXT,
            finished_at TEXT,
            note TEXT,
            UNIQUE (run_id, ordinal)
        )
        """
    )
    add_column_if_missing(conn, "user_preferences", "loop_question_cap", "INTEGER")
    add_column_if_missing(conn, "user_preferences", "loop_pause_seconds", "INTEGER")
