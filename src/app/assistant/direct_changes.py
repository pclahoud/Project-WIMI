"""An assistant's change applies the moment it arrives; a removal asks first
(#1117 Wave 2, owner decisions 1 and 6).

``mcp_tools.proposals.propose`` records the change as an
``assistant_proposals`` row on the proposal-writer connection, as it always
has, and then calls the server's ``ServerContext.apply`` hop with the new
row's id. The two hops (the assistant panel's, and the in-app server's for
outside clients) both come here, to :func:`apply_now`:

1. On the GUI thread, through the window's own ``UserDatabase``,
   ``apply_direct(proposal_id)`` applies the change through the same
   ``apply_proposals`` the review list's Accept calls: the fingerprint check,
   the ``ready`` hooks and the marks all run. A stale change writes nothing.
2. A removal (``Op.asks_first``) is not applied. The proposals dialog opens
   by itself over the page, showing that card, and the tool waits for the
   student's Accept or Reject **with no time limit** (the rule the owner gave
   for memory prompts, decision 7). :class:`ProposalWaits` holds the waits.
   Stop, a new conversation, reopening one, a profile switch and closing the
   window end the wait; the change then stays pending in the review list and
   the reply says so.

The proposal writer's authorizer is not widened: this module never writes
from the server's thread. It imports neither Qt nor ``database``; the hops
hand it ``on_gui``, which runs a ``work(db)`` on the GUI thread against the
pinned profile and returns its dict, or ``{"ok": False, "code", "message"}``.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional

__all__ = ["ANKI_WAIT_S", "APPLY_TIMEOUT_S", "POLL_S", "ProposalWaits", "apply_now"]

#: How often a waiting removal re-reads its proposal. The bridge also wakes
#: the waits whenever the student accepts or rejects anything, so this is
#: only the ceiling for a decision made some other way.
POLL_S = 0.5

#: How long the first hop waits for the GUI thread to apply a change. Long,
#: because an import's apply is real work; a hop that gives up leaves the
#: change pending (work reached after the wait gave up is never run).
APPLY_TIMEOUT_S = 60.0

#: How long each re-read of a waiting removal waits for the GUI thread.
CHECK_TIMEOUT_S = 10.0

#: How long a tool waits for a change in Anki to be made (#1203 Design 2).
#: Past it the reply says WIMI is still waiting for Anki, and
#: ``get_proposal_status`` later says how it ended. (A change in Anki that
#: asks first announces itself from the job, so it is not announced again.)
ANKI_WAIT_S = 60.0

#: Codes from ``on_gui`` that end a wait: the profile it is about has gone.
_ENDING_CODES = ("profile_changed", "closing", "no_open_profile")

OnGui = Callable[[Callable[[Any], Dict[str, Any]]], Dict[str, Any]]


class _Wait:
    __slots__ = ("owner", "event", "ended")

    def __init__(self, owner: Any):
        self.owner = owner
        self.event = threading.Event()
        self.ended: Optional[str] = None


class ProposalWaits:
    """Every tool call waiting for the student's answer on a removal.
    Thread-safe: :meth:`wait` blocks on a worker thread; :meth:`wake` and
    :meth:`release` are called on the GUI thread.

    ``owner`` says whose wait it is: ``"panel"`` for the assistant panel, an
    outside client's name otherwise, so the panel's Stop ends the panel's
    waits and leaves another client's alone."""

    def __init__(self, poll_s: float = POLL_S):
        self.poll_s = poll_s
        self._lock = threading.Lock()
        self._waits: Dict[int, List[_Wait]] = {}

    def wait(self, proposal_id: int, *, owner: Any,
             check: Callable[[], Dict[str, Any]],
             stopped: Optional[Callable[[], bool]] = None) -> Dict[str, Any]:
        """Block until ``check()`` says the proposal is no longer pending, and
        return what it said; or until the wait is ended, and return
        ``{"ended": reason}``. ``stopped()`` (an outside client's Stop on the
        pane's bar) ends it too, once it turns true. There is no timeout."""
        item = _Wait(owner)
        with self._lock:
            self._waits.setdefault(int(proposal_id), []).append(item)
        was_stopped = bool(stopped()) if stopped is not None else False
        try:
            while True:
                if item.ended:
                    return {"ended": item.ended}
                if stopped is not None:
                    now = bool(stopped())
                    if now and not was_stopped:
                        return {"ended": "stopped"}
                    was_stopped = now
                out = check()
                if out.get("ok") is False:
                    if out.get("code") in _ENDING_CODES:
                        return {"ended": out.get("code")}
                elif out.get("status") != "pending":
                    return out
                item.event.wait(self.poll_s)
                item.event.clear()
        finally:
            with self._lock:
                left = [w for w in self._waits.get(int(proposal_id), []) if w is not item]
                if left:
                    self._waits[int(proposal_id)] = left
                else:
                    self._waits.pop(int(proposal_id), None)

    def wake(self) -> None:
        """Something was decided: every wait re-reads its proposal now."""
        with self._lock:
            items = [w for ws in self._waits.values() for w in ws]
        for item in items:
            item.event.set()

    def release(self, reason: str = "stopped", owner: Any = None) -> int:
        """End every wait (or ``owner``'s), unanswered. The changes stay
        pending in the review list. Returns how many it ended."""
        with self._lock:
            items = [w for ws in self._waits.values() for w in ws
                     if owner is None or w.owner == owner]
        for item in items:
            item.ended = reason
            item.event.set()
        return len(items)

    def waiting(self) -> List[int]:
        """The proposal ids being waited on, for a test."""
        with self._lock:
            return sorted(self._waits)


def _wait_for_anki(pid: int, check: Callable[[], Dict[str, Any]],
                   deadline_s: float, poll_s: float) -> Dict[str, Any]:
    """Poll a started Anki change until it is no longer in flight, for at
    most ``deadline_s``. Still in flight then: ``pending`` with
    ``anki_waiting``, and ``get_proposal_status`` says how it ended."""
    end = time.monotonic() + deadline_s
    while True:
        out = check()
        if out.get("ok") is False:
            return {"status": "pending", "result": None, "marks": [],
                    "error": out.get("message"), "code": out.get("code")}
        if out.get("status") != "pending" or not out.get("in_flight"):
            return out
        if time.monotonic() >= end:
            return {"status": "pending", "result": None, "marks": [], "error": None,
                    "anki_waiting": True}
        time.sleep(poll_s)


def apply_now(proposal_id: int, *, on_gui: OnGui, waits: ProposalWaits, owner: Any,
              open_dialog: Callable[[int], Any], announce: Callable[[Any, Dict[str, Any]], Any],
              stopped: Optional[Callable[[], bool]] = None,
              start_remote: Optional[Callable[[Any, int], Any]] = None,
              settle: Optional[Callable[[], None]] = None,
              anki_wait_s: float = ANKI_WAIT_S) -> Dict[str, Any]:
    """Apply one recorded change now, or for a removal ask and wait.

    Called on a worker thread. ``on_gui(work, timeout)`` runs ``work(db)``
    on the GUI thread against the pinned profile; ``open_dialog(proposal_id)``
    and ``announce(db, outcome)`` run there too, inside it. Returns
    ``{"status", "result", "marks", "error", ...}`` with status ``applied``,
    ``stale``, ``failed``, ``rejected`` or ``pending`` (``asked: True`` when it
    was a removal, ``ended`` when its wait was ended unanswered).

    **A change in Anki (#1203 Wave 1)** never reaches ``apply_direct``:
    ``start_remote(db, proposal_id)`` starts its ``assistant_apply`` job
    (the bridge's ``start_assistant_anki_apply``) and this waits up to
    ``anki_wait_s`` for the job to be recorded (``anki_waiting`` past that).
    One that asks first opens the dialog and waits as a removal does; the
    student's Accept there starts the job. ``settle()`` runs on the GUI
    thread before every re-read, so a finished job is recorded. A server
    with no ``start_remote`` leaves an Anki change pending."""
    pid = int(proposal_id)

    def first(db) -> Dict[str, Any]:
        if db.proposal_is_remote(pid):
            if db.proposal_asks_first(pid):
                open_dialog(pid)
                return {"status": "asks_first", "result": None, "marks": [], "error": None}
            if start_remote is None:
                return {"status": "pending", "result": None, "marks": [], "error": (
                    "WIMI cannot make a change in Anki from here.")}
            try:
                start_remote(db, pid)
            except Exception as exc:  # noqa: BLE001 - a ProposalError's sentence
                return {"status": "pending", "result": None, "marks": [],
                        "error": str(exc)}
            return {"status": "anki_started", "result": None, "marks": [], "error": None}
        out = db.apply_direct(pid)
        if out.get("status") == "asks_first":
            open_dialog(pid)
        elif out.get("status") == "applied":
            announce(db, dict(out, proposal_id=pid))
        return out

    def check() -> Dict[str, Any]:
        def read(db):
            if settle is not None:
                settle()
            return db.proposal_outcome(pid)
        return on_gui(read, CHECK_TIMEOUT_S)

    out = on_gui(first, APPLY_TIMEOUT_S)
    if out.get("ok") is False:
        return {"status": "pending", "result": None, "marks": [],
                "error": out.get("message"), "code": out.get("code")}
    if out.get("status") == "anki_started":
        # The job's finish announces the change to the pages itself.
        return _wait_for_anki(pid, check, anki_wait_s, waits.poll_s)
    if out.get("status") != "asks_first":
        return out

    final = waits.wait(pid, owner=owner, check=check, stopped=stopped)
    if "ended" in final:
        return {"status": "pending", "result": None, "marks": [], "error": None,
                "asked": True, "ended": final["ended"]}
    if final.get("status") == "applied" and "in_flight" not in final:
        on_gui(lambda db: announce(db, dict(final, proposal_id=pid)) or {},
               CHECK_TIMEOUT_S)
    return dict(final, asked=True)
