"""What an outside MCP client does in the question bank pane (#1104).

Owner, 2026-11-23: an app connected to WIMI's MCP server over SSE or
Streamable HTTP (Claude Desktop, Claude Code and so on) gets the same tools
as the assistant panel, *"a 1-1 experience"*, and the safeguard for the pane
is **an activity bar in WIMI**: a bar along the top of the pane names the
outside client, lists each read and action, has Stop, and shows the
Allow/Don't prompt for a click that looks irreversible.

This module is the part of that with no Qt, so it is tested without an
event loop. :class:`OutsideActivity` lives on the window's screen driver
(``ScreenDriver.outside``); the pane's :class:`app.browser_pane_activity.ActivityBar`
is its one listener and the only thing that answers it.

* **Who.** Each client is named by the ``clientInfo.name`` it sent in MCP's
  ``initialize`` (:func:`client_label`). That name is the CLIENT's claim and
  is used for one thing only, the text on the bar, drawn as plain text. It
  decides nothing: every client gets the same switches, the same refusals
  and the same prompts whatever it calls itself, and a client calling itself
  "WIMI assistant panel" is still an outside client, because what makes a
  call the panel's is the transport it arrived on, never its name.
* **Stop.** The panel's Stop is per turn; WIMI cannot see an outside
  client's turns. So Stop on the bar refuses every later pane action from
  that client (reads included) until the student presses **Resume** on the
  bar (owner's decision on #1104, from the analysis there). It also ends a
  prompt that client is waiting on, and the pane action under way if that
  client started it.
* **Allow / Don't.** Each client has its own
  :class:`app.browser_control.BrowserConfirmations`, so an outside client's
  prompt is answered on the bar and never in the panel, and the panel's own
  Stop and per-turn reset never touch it. No answer in 60 seconds is Don't
  for a click, as in the panel. With no bar listening there is nobody to
  ask, and the click does not happen. A memory prompt has no time limit
  (#1117): the memory is kept waiting in the profile, and an unanswered one
  (Stop on the bar, a profile switch) is asked again in the panel and in
  Settings.
* **Touched the pane.** :meth:`OutsideActivity.touched` says whether an MCP
  session has read or acted on the pane. A memory saved or edited after that
  asks on the bar first, the panel's rule (#1089) with "since the student's
  last message" read as "on this connection", because an outside client has
  no messages WIMI can see.
* **A run over a session (#1102 Wave 3, owner 2026-12-01: "on the pane's
  activity bar").** ``start_loop_run`` files a *waiting* run and offers it
  here (:meth:`OutsideActivity.offer_loop_run`). The bar shows the account
  warning and the collect choice, metadata only preselected, with Start and
  Don't; only the student's Start there runs it, and the client cannot
  choose text copying. ``loop_runs`` is the window's run controller
  (``app.loop_run_panel.LoopRunPanel``), which starts, declines and pauses
  runs on the GUI thread. The bar's Stop also pauses that client's run.
* **An image file on this computer (#1153 Wave 4).** A client asking to
  read one waits on the bar with no time limit, with a third button,
  *Allow, and trust this folder* (:meth:`OutsideActivity.answer_choice`).
  The folder is the one in the waiting prompt, and ``trust_folder`` (set by
  the window's screen driver) writes it on the GUI thread through the
  window's own connection. A profile switch ends the wait
  (:meth:`OutsideActivity.release_file_reads`).
"""
from __future__ import annotations

import threading
import unicodedata
from collections import deque
from contextlib import contextmanager
from typing import Any, Callable, Deque, Dict, List, Optional

from app.browser_control import CONFIRM_TIMEOUT_S, FILE_READ_ACTION, BrowserConfirmations

__all__ = ["MAX_CLIENT_LABEL", "MAX_LINES", "OutsideActivity", "UNKNOWN_CLIENT",
           "client_label"]

#: What the bar calls a client that sent no usable name.
UNKNOWN_CLIENT = "An outside app"

#: The longest client name the bar shows.
MAX_CLIENT_LABEL = 60

#: How many lines the bar keeps.
MAX_LINES = 50


def client_label(name: Any) -> str:
    """A client's ``clientInfo.name`` as the bar shows it: one line, no
    control or format characters, at most :data:`MAX_CLIENT_LABEL`
    characters, or :data:`UNKNOWN_CLIENT`. Display only; never compare it
    to decide anything."""
    if not isinstance(name, str):
        return UNKNOWN_CLIENT
    kept = []
    for ch in name:
        category = unicodedata.category(ch)
        if category.startswith("C") or category in ("Zl", "Zp"):
            kept.append(" ")  # control, format (bidi overrides), separators
        else:
            kept.append(ch)
    clean = " ".join("".join(kept).split())
    if not clean:
        return UNKNOWN_CLIENT
    if len(clean) > MAX_CLIENT_LABEL:
        clean = clean[: MAX_CLIENT_LABEL - 1].rstrip() + "…"
    return clean


class OutsideActivity:
    """Every outside client's lines, Stop state and prompts. Thread-safe.

    The tools call :meth:`record`, :meth:`acting`, :meth:`stopped` and
    :meth:`confirmations_for` on the server's worker threads; the bar calls
    :meth:`stop`, :meth:`resume` and :meth:`answer` on the GUI thread.
    ``listener`` (set by the bar) receives every event as a plain dict and
    must be safe to call from any thread: the bar queues it to the GUI.

    ``abort`` (the screen driver's) ends the pane action under way; it runs
    inside :meth:`stop`, on the GUI thread, and only when the stopped client
    is the one acting.
    """

    def __init__(self, *, abort: Optional[Callable[[], None]] = None,
                 timeout_s: float = CONFIRM_TIMEOUT_S):
        self._abort = abort
        self.timeout_s = timeout_s
        self._lock = threading.Lock()
        self._clients: Dict[str, BrowserConfirmations] = {}
        self._lines: Deque[Dict[str, str]] = deque(maxlen=MAX_LINES)
        self._acting: Dict[str, int] = {}
        self._touched: set = set()
        self.listener: Optional[Callable[[Dict[str, Any]], None]] = None
        #: The window's loop runs (#1102 Wave 3): ``start(run_id,
        #: collect_mode)`` and ``decline(run_id)`` return ``{"ok", "message"}``,
        #: and ``stop_client(client)`` pauses that client's run. GUI thread.
        self.loop_runs = None
        #: Runs offered on the bar and not answered yet, by run id.
        self._offers: Dict[int, Dict[str, Any]] = {}

    # -- the tools' side (worker threads) -----------------------------------

    def confirmations_for(self, client: str) -> BrowserConfirmations:
        """``client``'s own prompts: asked on the bar, never in the panel."""
        with self._lock:
            found = self._clients.get(client)
            if found is None:
                found = BrowserConfirmations(timeout_s=self.timeout_s)
                found.notify = lambda event, c=client: self._confirm_event(c, event)
                found.on_stop.append(lambda c=client: self._abort_if_acting(c))
                self._clients[client] = found
            return found

    def stopped(self, client: str) -> bool:
        with self._lock:
            found = self._clients.get(client)
        return bool(found is not None and found.stopped)

    def record(self, client: str, text: str, *, session: Optional[str] = None) -> None:
        """One line on the bar: ``text`` is the notice the panel would draw
        for the same call (``app.assistant.conversation.bank_read_notice``).
        ``session`` marks that MCP connection as having touched the pane."""
        line = {"client": client, "text": str(text)}
        with self._lock:
            self._lines.append(line)
            if session is not None:
                self._touched.add(session)
        self._emit({"kind": "activity", **line})

    def mark_touched(self, session: Optional[str]) -> None:
        """A pane tool got past its switch on this MCP connection: page text
        may reach the model from here on, answered or refused (the panel's
        own rule, ``Conversation.touched_bank_page``)."""
        if session is not None:
            with self._lock:
                self._touched.add(session)

    def touched(self, session: Optional[str]) -> bool:
        """Whether this MCP connection has read or acted on the pane."""
        if session is None:
            return False
        with self._lock:
            return session in self._touched

    @contextmanager
    def acting(self, client: str):
        """Mark ``client`` as the one with an action under way, so its Stop
        ends that action and another client's Stop does not. The bar is
        told first, so it is on screen before the action happens."""
        self._emit({"kind": "outside_acting", "client": client})
        with self._lock:
            self._acting[client] = self._acting.get(client, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                left = self._acting.get(client, 1) - 1
                if left > 0:
                    self._acting[client] = left
                else:
                    self._acting.pop(client, None)

    # -- the bar's side (GUI thread) -----------------------------------------

    def stop(self, client: str) -> None:
        """The bar's Stop: ``client`` may do nothing more in the pane until
        :meth:`resume`, and a run it started is paused (#1102 Wave 3)."""
        self.confirmations_for(client).stop()
        runs = self.loop_runs
        if runs is not None:
            try:
                runs.stop_client(client)
            except Exception:  # noqa: BLE001 - Stop must still stop the client
                pass
        self._emit({"kind": "outside_state", "client": client, "stopped": True})

    def resume(self, client: str) -> None:
        """The bar's Resume, the only thing that undoes :meth:`stop`."""
        self.confirmations_for(client).begin_turn()
        self._emit({"kind": "outside_state", "client": client, "stopped": False})

    def answer(self, client: str, pending_id: str, allow: bool) -> bool:
        """The student's Allow or Don't on the bar."""
        with self._lock:
            found = self._clients.get(client)
        return bool(found is not None and found.answer(pending_id, allow))

    def answer_choice(self, client: str, pending_id: str, choice: str) -> bool:
        """The student's press on a file read's prompt on the bar (#1153
        Wave 4): ``allow``, ``deny`` or ``allow_trust``. For a trust, the
        folder comes from the waiting prompt's own info and is written
        through :attr:`trust_folder` before the read goes ahead; a folder
        WIMI will not trust (the home folder, say) still lets the read the
        student allowed go ahead, and the bar says why the folder was not
        trusted. ``allow_trust`` on anything but a file read decides
        nothing."""
        with self._lock:
            found = self._clients.get(client)
        if found is None:
            return False
        if choice != "allow_trust":
            return found.answer_choice(pending_id, choice)
        info = found.info_of(pending_id)
        if info is None or info.get("action") != FILE_READ_ACTION:
            return False
        folder = info.get("folder")
        result = {"ok": False, "message": "WIMI could not trust that folder."}
        if folder and self.trust_folder is not None:
            try:
                result = self.trust_folder(str(folder)) or result
            except Exception:  # noqa: BLE001 - the read the student allowed still goes ahead
                pass
        if result.get("ok"):
            decided = found.answer_choice(pending_id, "allow_trust")
            if decided:
                self.record(client, f"You trusted {folder}: WIMI reads images there "
                                    "without asking. Settings, Assistant can remove it.")
            return decided
        decided = found.answer_choice(pending_id, "allow")
        if decided:
            self.record(client, "You allowed it, but WIMI did not trust the folder: "
                        + str(result.get("message") or ""))
        return decided

    def release_file_reads(self, outcome: str = "stopped") -> int:
        """End every client's wait to read an image file (#1153 Wave 4),
        without stopping the client. Such a wait has no time limit and is
        about the profile that was open, so a profile switch ends it."""
        with self._lock:
            clients = list(self._clients.values())
        return sum(c.release(lambda info: info.get("action") == FILE_READ_ACTION, outcome)
                   for c in clients)

    def release_memory_prompts(self, outcome: str = "stopped", *,
                               memory_id: Optional[int] = None) -> int:
        """End every client's waiting memory prompt (or the one about
        ``memory_id``) with ``outcome``, without stopping the client (#1117).
        A memory prompt has no time limit, so a profile switch ends it here,
        and Settings ends it when the student answers the same memory
        there. The memory stays in its profile, waiting, until answered."""
        with self._lock:
            clients = list(self._clients.values())

        def match(info: Dict[str, Any]) -> bool:
            return info.get("action") == "remember" and (
                memory_id is None or info.get("memory_id") == memory_id)
        return sum(c.release(match, outcome) for c in clients)

    # -- runs over a session (#1102 Wave 3) ------------------------------------

    def offer_loop_run(self, client: str, run: Dict[str, Any]) -> None:
        """Offer a waiting run on the bar (any thread). ``run`` carries
        ``run_id``, ``instruction``, ``question_cap``, ``pause_seconds`` and
        ``session_label``; ``client`` is the cleaned label that asked."""
        offer = {"client": client, **{k: run.get(k) for k in (
            "run_id", "instruction", "question_cap", "pause_seconds",
            "session_label")}}
        offer["run_id"] = int(offer["run_id"])
        with self._lock:
            self._offers[offer["run_id"]] = offer
        self._emit({"kind": "loop_run_offer", **offer})

    def loop_run_offers(self) -> List[Dict[str, Any]]:
        """Runs waiting for the student's Start, oldest first."""
        with self._lock:
            return [dict(o) for o in self._offers.values()]

    def _close_offer(self, run_id: int, outcome: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            offer = self._offers.pop(int(run_id), None)
        if offer is not None:
            self._emit({"kind": "loop_run_offer_closed", "run_id": int(run_id),
                        "client": offer["client"], "outcome": outcome})
        return offer

    def start_loop_run(self, run_id: int, collect_mode: str) -> Dict[str, Any]:
        """The bar's Start, with the student's collect choice (GUI thread).
        The offer stays when the start is refused, so the student can fix
        what the sentence names (turn browser control on, say) and press
        Start again."""
        with self._lock:
            offer = self._offers.get(int(run_id))
        if offer is None or self.loop_runs is None:
            return {"ok": False, "message": "That run is no longer waiting."}
        result = self.loop_runs.start(int(run_id), collect_mode)
        if result.get("ok"):
            self._close_offer(run_id, "started")
            self.record(offer["client"], "You started the run over the session.")
        return result

    def decline_loop_run(self, run_id: int) -> Dict[str, Any]:
        """The bar's Don't (GUI thread): the run is never started."""
        offer = self._close_offer(run_id, "declined")
        if offer is None:
            return {"ok": False, "message": "That run is no longer waiting."}
        result: Dict[str, Any] = {"ok": True}
        if self.loop_runs is not None:
            result = self.loop_runs.decline(int(run_id))
        self.record(offer["client"], "You chose Don't: the run was not started.")
        return result

    def drop_loop_run_offers(self) -> int:
        """Forget every offer (a profile switch: the runs belong to the
        profile that was open, which stops them when it next opens)."""
        with self._lock:
            ids = list(self._offers)
        for run_id in ids:
            self._close_offer(run_id, "dropped")
        return len(ids)

    def lines(self, client: Optional[str] = None) -> List[Dict[str, str]]:
        with self._lock:
            return [dict(l) for l in self._lines if client is None or l["client"] == client]

    def pending(self) -> List[Dict[str, Any]]:
        """Every prompt still waiting, with its client."""
        with self._lock:
            clients = list(self._clients.items())
        out = []
        for name, confirmations in clients:
            out += [dict(p, client=name) for p in confirmations.pending()]
        return out

    # -- plumbing ---------------------------------------------------------------

    def _abort_if_acting(self, client: str) -> None:
        with self._lock:
            acting = client in self._acting
        if acting and self._abort is not None:
            self._abort()

    def _confirm_event(self, client: str, event: Dict[str, Any]) -> None:
        listener = self.listener
        if listener is None:
            # No bar: BrowserConfirmations turns this into "no_panel", so a
            # click nobody can see being asked about never happens.
            raise RuntimeError("no activity bar")
        listener(dict(event, client=client))

    def _emit(self, event: Dict[str, Any]) -> None:
        listener = self.listener
        if listener is None:
            return
        try:
            listener(event)
        except Exception:  # noqa: BLE001 - a line that cannot be drawn never fails a tool
            pass
