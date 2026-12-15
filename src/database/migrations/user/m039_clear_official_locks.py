"""User DB migration v39 -- clear the locks the old Official path wrote (#968).

The decision (owner, 2026-11-11, #968 comment 13177)
----------------------------------------------------
*"Clear them."* A migration clears the lock on every Official-sourced subject.
The options not chosen were an Unlock control, or both.

What the old path wrote
-----------------------
Before #966 (#448), the tree editor's Add Child modal saved a range weight
with *Official (Locked)* by sending ``weight_locked: true`` alongside
``weight_source: 'official'`` to ``createSubjectNodeWithWeight``. That slot
writes both onto the **``subject_nodes``** row and nothing else:
``create_subject_node_with_weight`` inserts the primary ``subject_edges`` row
with only ``parent_id``, ``child_id``, ``is_primary`` and ``display_order``,
so the edge kept its defaults (``is_anchor`` FALSE, no ``weight_source``).
``subject_edges`` has no ``weight_locked`` column at all. So the lock lives
in one column of one table, and that is all this clears.

The owner's ruling on #448 was *"Remove the lock; it was never meant to"*, and
after #966 no page writes ``weight_locked`` and none offers to unset it, so a
subject locked that way kept the lock icon and *"This weight range is locked
and cannot be edited"* forever.

Scope, and what is left alone
-----------------------------
``weight_locked = 1 AND weight_source = 'official'`` on every row whatever its
``status``: an archived subject restored later would otherwise come back
locked. A lock on any other ``weight_source`` was not written by the Official
path, so it is not this decision's business and stays. **An edge's
``is_anchor`` is not touched**: anchoring is the student's own *Anchor this
weight* action, recorded on the edge, and #448 did not say it was a mistake.

Idempotent by construction, so no guard. ``weight_source`` and
``weight_locked`` are created by m001, so both columns exist here.
"""
from __future__ import annotations

import sqlite3

VERSION = 39
NAME = "clear_official_locks"


def upgrade(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        UPDATE subject_nodes
           SET weight_locked = 0
         WHERE weight_locked = 1
           AND weight_source = 'official'
        """
    )
