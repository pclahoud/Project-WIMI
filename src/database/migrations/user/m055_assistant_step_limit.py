"""User DB migration v55 -- how many steps WIMI may take in one turn, and when
it stops for repeated steps (#1095).

Announced on #1095 (comment 14725) before it was written.

* ``user_preferences.assistant_step_limit`` -- INTEGER, NULL by default.
  How many model replies the assistant panel's agent loop may take in one
  turn before it stops and offers Continue. NULL means the default of 50
  (``app.assistant.loop.DEFAULT_STEP_CAP``). **No CHECK**, on m028's, m031's,
  m048's and m049's reasoning: a CHECK on ``user_preferences`` can only be
  widened by a rebuild, so the owner's range (5 to 500) is checked in
  ``PreferencesMixin.set_assistant_step_limit``. Kept off the
  ``UserPreferences`` dataclass like ``weight_card_view``, so Settings' flat
  save cannot overwrite it; Settings, Assistant saves it through its own slot.

* ``user_preferences.assistant_repeat_stop`` -- INTEGER, NULL by default
  (#1095 scope addition, owner 2026-11-22: "Stop at N (whatever number user
  wants) or have no stop at all"). When the repetition guard
  (``app.assistant.guard``) ends a turn: NULL is the default of 5
  (``guard.STOP_AT``), 0 is never, otherwise a whole number of 2 or more with
  no upper limit (the step limit already bounds a turn). No CHECK, for the
  same reason; ``PreferencesMixin.set_assistant_repeat_stop`` checks it.

Both are stated preferences, not a fact about this computer (#126/#129's
test), so they live in ``user_preferences`` and travel with the profile.
``BEGIN`` opens the transaction itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

from .._helpers import add_column_if_missing

VERSION = 55
NAME = "assistant_step_limit"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    add_column_if_missing(conn, "user_preferences", "assistant_step_limit", "INTEGER")
    add_column_if_missing(conn, "user_preferences", "assistant_repeat_stop", "INTEGER")
