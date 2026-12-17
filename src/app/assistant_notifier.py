"""Tell the open pages when an assistant files a proposal (#984 Wave 1).

The MCP server inserts proposal rows on its OWN connection -- a second
thread in-app, a second process on stdio -- so nothing in the GUI hears
about them. This polls ``PRAGMA data_version`` on the GUI's connection
every :data:`AssistantNotifier.INTERVAL_MS`. SQLite changes that number
only when ANOTHER connection commits, so it covers both server routes and
never fires for the GUI's own writes. When it moves, the proposal store's
signature is read; if that changed too, ``bridge.assistantEvent`` is
emitted with ``{"kind": "proposals_changed", "pending": N}``.

Runs on the main thread (a ``QTimer``), and reads ``bridge.user_db`` at
call time, never captured: a profile switch swaps the database, and the
first poll on a new one only takes its baseline -- taken at once on
``userDatabaseLoaded``, so nothing filed after the switch is missed.
"""
from __future__ import annotations

import json
from typing import Optional

from PyQt6.QtCore import QObject, QTimer

__all__ = ["AssistantNotifier", "announce_accepted", "announce_applied", "announce_undone"]


class AssistantNotifier(QObject):
    #: Poll period. The plan's figure: a proposal appears within two seconds.
    INTERVAL_MS = 2000

    def __init__(self, bridge, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._bridge = bridge
        self._db_key = None
        self._version = None
        self._signature = None
        self._timer = QTimer(self)
        self._timer.setInterval(self.INTERVAL_MS)
        self._timer.timeout.connect(self.poll)
        # Take a new profile's baseline the moment it is attached, not up to
        # two seconds later: a proposal filed in that gap would otherwise be
        # folded into the baseline and never announced (measured: the first
        # scenario's proposal arrived before the first tick).
        loaded = getattr(bridge, 'userDatabaseLoaded', None)
        if loaded is not None:
            loaded.connect(self._on_profile_loaded)

    def _on_profile_loaded(self, _user_id) -> None:
        self.poll()

    def start(self) -> None:
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    @staticmethod
    def _store_signature(db):
        row = db.fetchone(
            "SELECT COUNT(*) AS n, MAX(id) AS last,"
            " SUM(status = 'pending') AS pending FROM assistant_proposals")
        return (row['n'], row['last'], row['pending'] or 0)

    def poll(self) -> bool:
        """One check; returns whether ``assistantEvent`` was emitted."""
        db = getattr(self._bridge, 'user_db', None)
        conn = getattr(db, 'conn', None)
        if db is None or conn is None:
            self._db_key = None
            return False
        try:
            version = conn.execute("PRAGMA data_version").fetchone()[0]
            if self._db_key is not db:
                # A new profile: take its baseline, announce nothing.
                self._db_key, self._version = db, version
                self._signature = self._store_signature(db)
                return False
            if version == self._version:
                return False
            self._version = version
            signature = self._store_signature(db)
        except Exception:  # noqa: BLE001 - a poll must never break the GUI
            return False
        if signature == self._signature:
            return False  # another connection committed something else
        self._signature = signature
        self._bridge.assistantEvent.emit(json.dumps(
            {"kind": "proposals_changed", "pending": signature[2]}))
        return True


def announce_applied(bridge, db, outcome) -> None:
    """On the GUI thread, after WIMI made an assistant's change (#1117
    Wave 2): tell every open page, on the main bridge's ``assistantEvent``.

    ``{"kind": "applied", "proposal_id": N, "marks": [{target_kind,
    target_id, field}, ...]}`` is what a page listens to so it redraws
    what changed and draws its "Entered by the AI assistant" bubbles (Waves
    3 and 4). ``proposals_changed`` follows with the number still waiting,
    because :class:`AssistantNotifier` never hears this write: it was made
    on the GUI's own connection, which ``PRAGMA data_version`` does not
    count."""
    signal = getattr(bridge, 'assistantEvent', None)
    if signal is None:
        return
    try:
        signal.emit(json.dumps({
            "kind": "applied",
            "proposal_id": int(outcome.get("proposal_id")),
            "marks": list(outcome.get("marks") or []),
        }))
        signal.emit(json.dumps({"kind": "proposals_changed",
                                "pending": db.count_pending_proposals()}))
    except Exception:  # noqa: BLE001 - an announcement never fails the change
        pass


def announce_accepted(bridge, db, applied_ids) -> None:
    """On the GUI thread, after the student accepted waiting changes on the
    Assistant changes page or in its dialog (#1290): one ``applied`` event
    per change, with the marks it left (read after the apply wrote them),
    then one ``proposals_changed``, as :func:`announce_applied` sends for a
    change made at once."""
    signal = getattr(bridge, 'assistantEvent', None)
    if signal is None:
        return
    try:
        ids = [int(i) for i in applied_ids or []]
        marks = db.assistant_marks_of(ids)
        for pid in ids:
            signal.emit(json.dumps({
                "kind": "applied",
                "proposal_id": pid,
                "marks": list(marks.get(pid) or []),
            }))
        signal.emit(json.dumps({"kind": "proposals_changed",
                                "pending": db.count_pending_proposals()}))
    except Exception:  # noqa: BLE001 - an announcement never fails the accept
        pass


def announce_undone(bridge, db, undone_ids, marks_by_id) -> None:
    """On the GUI thread, after the student undid changes from the
    assistant panel (#1193 Wave 10): tell every open page through the SAME
    event an applied change sends, ``{"kind": "applied", "proposal_id",
    "marks", "undone": true}``, one per undone change, with the marks it had
    (read before the undo deleted them, ``ProposalsMixin.assistant_marks_of``).
    A page listening for the assistant's changes (#1117 Wave 2, #1193 Wave
    11) reads its data again and finds the change gone, and its bubble with
    it; ``undone`` is there for a page that wants to word it differently.
    ``proposals_changed`` follows, as after an applied change."""
    signal = getattr(bridge, 'assistantEvent', None)
    if signal is None:
        return
    try:
        for pid in undone_ids or []:
            signal.emit(json.dumps({
                "kind": "applied",
                "proposal_id": int(pid),
                "marks": list((marks_by_id or {}).get(pid) or []),
                "undone": True,
            }))
        signal.emit(json.dumps({"kind": "proposals_changed",
                                "pending": db.count_pending_proposals()}))
    except Exception:  # noqa: BLE001 - an announcement never fails the undo
        pass
