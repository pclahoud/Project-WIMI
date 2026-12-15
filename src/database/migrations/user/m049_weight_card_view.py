"""User DB migration v49 -- the weight card's remembered view (#831 Wave 3).

Announced on #831 (comment 14343) before it was written.

* ``user_preferences.weight_card_view`` -- TEXT, NULL by default. Which view
  the weight card opens on: ``'points_lost'`` or ``'by_mistakes'``. NULL
  means the student has not chosen, and the card follows the owner's rule:
  *By mistakes* until a new (logged) session exists on the exam, *Points
  lost* after that. **No CHECK**, on m028's, m031's and m048's reasoning: a
  CHECK on ``user_preferences`` can only be widened by a rebuild, so the
  value is checked in ``PreferencesMixin.set_weight_card_view``. Kept off
  the ``UserPreferences`` dataclass like ``include_correct_by_view``, so a
  Settings save cannot overwrite it.

Its own column rather than a key in ``include_correct_by_view``, which holds
booleans per view and means something else. ``BEGIN`` opens the transaction
itself (m036's rule); a rerun changes nothing.

If another migration reaches master first, this one is renumbered before it
merges (#831 coordination): the module name, ``VERSION`` and the registry
snapshot test move together.
"""
import sqlite3

from .._helpers import add_column_if_missing

VERSION = 49
NAME = "weight_card_view"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    add_column_if_missing(conn, "user_preferences", "weight_card_view", "TEXT")
