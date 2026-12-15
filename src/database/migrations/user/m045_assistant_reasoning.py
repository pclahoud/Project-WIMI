"""User DB migration v45 -- the assistant's reasoning level, per computer (#1020).

Announced on #1020 before it was written.

A reasoning model decides for itself how long to think unless the request
says otherwise, and WIMI said nothing: measured on the owner's own
OpenAI-compatible server, one *Find related topics* press thought for 26,442
tokens (580 s) to produce one tool call, and every press on an exam of ~3,500
subjects ran past the 150 s ceiling. ``reasoning_effort: "medium"`` on the
same entry answered in 21.5 s.

* ``assistant_reasoning_effort`` -- ``NULL`` means *Model's default*: WIMI
  sends no reasoning field at all, which is exactly what it sent before this
  migration. Otherwise ``'none'``, ``'low'``, ``'medium'`` or ``'high'``, sent
  as ``reasoning_effort`` to an OpenAI-compatible server and as
  ``output_config.effort`` to Anthropic (``'none'`` is refused for Anthropic).
  Device-local for m043's reason: it is a property of the model chosen on
  THIS computer, and a level one model takes another may refuse with a 400.

No CHECK constraint, on m021's reasoning: the settings code refuses a bad
value. ``BEGIN`` opens the transaction itself (m036's rule); a rerun changes
nothing.
"""
import sqlite3

VERSION = 45
NAME = "assistant_reasoning"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(device_settings)")}
    if "assistant_reasoning_effort" not in columns:
        conn.execute("ALTER TABLE device_settings ADD COLUMN "
                     "assistant_reasoning_effort TEXT")
