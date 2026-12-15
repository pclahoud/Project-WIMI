"""Moving WIMI's window for an assistant (#984 Wave 5, design items 1-7).

An MCP tool runs on the server's thread; the page it wants to move runs in
the GUI. :class:`ScreenDriver` is the bridge between them: a ``QObject`` on
the GUI thread, attached to the bridge as ``_screen_driver`` the way the
browser pane's controller is attached as ``_browser_pane_controller``.

A tool calls :meth:`ScreenChannel.request` from its own thread. That posts
the command to the GUI thread by a queued signal and waits on a
``threading.Event`` (:data:`ScreenChannel.TIMEOUT_S`). On the GUI thread the
driver checks the command and hands it to the page as the bridge signal
``assistantEvent`` (``{"kind": "screen", ...}``); the page's
``ai_screen.js`` does it, or refuses, and answers through the bridge slot
``reportScreenResult``. No answer in time is ``screen_not_ready``: a page
that is loading, or one without ``ai_screen.js``, cannot answer.

What this module never does, each enforced here and again in
``ai_screen.js`` (design item 7):

* **Python never loads a page for the assistant.** There is no
  ``load_page``/``setUrl`` anywhere on this path: a scripted unload of a
  dirty entry form raises the ``beforeunload`` modal and wedges the tab
  (CLAUDE.md, *Testing*). The page leaves ITSELF, after checking its own
  unsaved changes, by assigning ``location.href``.
* **No command saves, deletes, submits or switches profile.**
  :data:`ACTIONS` is the whole allowlist; ``ai_screen.js`` carries the same
  list and ``tests/app/test_screen_driver.py`` compares the two.
* **Every command names the profile it was meant for** (``user_id``), and
  the driver refuses it when that is not the profile open in the window.
* **It imports nothing from ``database``** (a test reads this file's
  imports): it reads ``bridge.user_db.user_id`` and nothing else.

Reading the question bank page (#1078, owner 2026-11-21) is the one thing
the driver does that is not a page command: :meth:`ScreenDriver.read_bank_page`
hops to the GUI thread with :meth:`ScreenChannel.call_on_gui` and asks the
browser pane's controller (``bridge._browser_pane_controller``) for the text
of its current tab. It is not in :data:`ACTIONS`, because it never reaches
``ai_screen.js`` and moves nothing; the tool asks for it only after finding
the student's switch on. Its code (#1106, owner 2026-11-23) goes the same
way, through :meth:`ScreenDriver.read_bank_page_code`, behind the same switch.

Controlling the question bank pane (#1079, owner 2026-11-21: "Yes, full
control") goes the same way: :meth:`ScreenDriver.browser_action` hops to the
GUI thread and hands the action to the pane's controller
(:meth:`app.browser_pane.BrowserPaneController.assistant_action`). Those
actions are not in :data:`ACTIONS` either: they act on the pane's web page,
never on WIMI's own pages, and never reach ``ai_screen.js``. The driver
holds the click confirmations (:attr:`ScreenDriver.confirmations`, an
:class:`app.browser_control.BrowserConfirmations`), which only the assistant
panel's own object answers, and whose Stop halts the pane's action under way.
Since #1104 an outside MCP client acts on the pane too, through the same
hop; its prompts and its Stop are :attr:`ScreenDriver.outside`
(:class:`app.outside_activity.OutsideActivity`), answered on the pane's
activity bar and never in the panel.

Arriving: a navigation carries a one-use, expiring token
(:meth:`ScreenChannel.issue_token`). The page it opens asks for the payload
with that token at the end of its own setup (``takeScreenArrival``) -- on
the entry form after the editors have started and before
``markEntryFormReady()``, so TinyMCE's startup flush cannot wipe a prefill.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
import uuid
from typing import Any, Callable, Dict, Optional

__all__ = [
    "ACTIONS", "MODES", "NOT_AVAILABLE", "ScreenChannel", "ScreenDriver",
    "refusal",
]

#: Every command a page will carry out for an assistant. Nothing here
#: writes: there is no save, delete, submit or profile switch, and adding
#: one is what the allowlist test exists to catch.
ACTIONS = ("status", "navigate", "highlight")

#: How a navigation happens: ``direct``, the clean page leaves at once. Every
#: client, the panel and an outside one alike, since #1104 (owner,
#: 2026-11-23: "move at once", replacing #984 answer 18). Until then an
#: outside client's move was ``offer``, a "Go there" button the student
#: pressed; nothing else used it, so the mode, the page's button and its
#: styles were removed with it. A page with unsaved changes or an open
#: dialog still refuses.
MODES = ("direct",)

#: What every screen tool answers when no window is driving (stdio, or a
#: server with no GUI): a stable string, like the pane's "browser pane not
#: available".
NOT_AVAILABLE = "screen control not available"


def refusal(code: str, message: str, **extra) -> Dict[str, Any]:
    return {"ok": False, "code": code, "message": message, **extra}


class ScreenChannel:
    """Everything the driver does that is not Qt: the allowlist, the
    profile check, the tokens and the waiting. Kept apart so it is tested
    without an event loop; :class:`ScreenDriver` supplies ``post`` (a queued
    signal to the GUI thread), ``emit`` (``assistantEvent``) and
    ``open_user_id`` (the window's profile, read at call time)."""

    #: How long a tool waits for the page to answer.
    TIMEOUT_S = 5.0
    #: How long a navigation's token stays good. It was sized for #984's
    #: "Go there" offer, pressed minutes later; since #1104 every page leaves
    #: at once and trades the token within seconds, and the figure is kept
    #: rather than tuned, since a shorter one would buy nothing measured.
    TOKEN_TTL_S = 600.0

    def __init__(self, *, post: Callable[[str], None],
                 emit: Callable[[str], None],
                 open_user_id: Callable[[], Optional[int]],
                 on_gui_thread: Callable[[], bool] = lambda: False,
                 clock: Callable[[], float] = time.monotonic,
                 post_call: Optional[Callable[[Callable[[], None]], None]] = None):
        self._post = post
        self._post_call = post_call
        self._emit = emit
        self._open_user_id = open_user_id
        self._on_gui_thread = on_gui_thread
        self._clock = clock
        self._lock = threading.Lock()
        self._waiting: Dict[str, Any] = {}
        self._tokens: Dict[str, Dict[str, Any]] = {}

    # ------------------------------------------------------------ the tool side

    def request(self, command: Dict[str, Any],
                timeout: Optional[float] = None) -> Dict[str, Any]:
        """Send ``command`` to the page and wait for its answer. Called on a
        worker thread; returns the page's answer or a refusal."""
        action = command.get("action")
        if action not in ACTIONS:
            return refusal("not_allowed",
                           f"WIMI's screen control has no {action!r} command.")
        if command.get("mode", "direct") not in MODES:
            return refusal("not_allowed", f"Unknown mode {command.get('mode')!r}.")
        if self._on_gui_thread():
            # The answer arrives on the GUI thread; waiting for it there
            # would wait forever.
            return refusal("wrong_thread",
                           "A screen command was sent from WIMI's own window "
                           "thread; send it from the server's thread.")
        command_id = uuid.uuid4().hex
        waiter = {"event": threading.Event(), "result": None}
        with self._lock:
            self._waiting[command_id] = waiter
        sent = dict(command, command_id=command_id)
        try:
            self._post(json.dumps(sent))
            if not waiter["event"].wait(self.TIMEOUT_S if timeout is None else timeout):
                self._drop_tokens_of(command_id)
                return refusal(
                    "screen_not_ready",
                    "WIMI's window did not answer: the page is still loading, "
                    "or it is a page that cannot be moved from. Try again in "
                    "a moment.")
            return waiter["result"]
        finally:
            with self._lock:
                self._waiting.pop(command_id, None)

    def call_on_gui(self, work: Callable[[Callable[[Dict[str, Any]], None]], None],
                    timeout: Optional[float] = None, *,
                    timeout_message: str = "WIMI's window did not answer in time. "
                                           "Try again in a moment.") -> Dict[str, Any]:
        """Run ``work(answer)`` on the GUI thread and wait for it to call
        ``answer(result)`` (#1078). Called on a worker thread. ``work`` may
        answer later, from a Qt callback; if it has not answered within the
        timeout this returns ``screen_not_ready`` and a late answer is
        dropped. Work posted after the tool stopped waiting is not run."""
        if self._post_call is None:
            return refusal("screen_control_not_available", NOT_AVAILABLE)
        if self._on_gui_thread():
            return refusal("wrong_thread",
                           "A window request was sent from WIMI's own window "
                           "thread; send it from the server's thread.")
        done = threading.Event()
        box: Dict[str, Any] = {}
        waiting = [True]

        def answer(result: Dict[str, Any]) -> None:
            if "result" not in box:
                box["result"] = result
                done.set()

        def run() -> None:
            if not waiting[0]:
                return
            try:
                work(answer)
            except Exception:  # noqa: BLE001 - the tool must get an answer
                answer(refusal("screen_failed",
                               "WIMI's window could not do that. WIMI's log "
                               "may say why."))

        self._post_call(run)
        if not done.wait(self.TIMEOUT_S if timeout is None else timeout):
            waiting[0] = False
            return refusal("screen_not_ready", timeout_message)
        return box["result"]

    # ------------------------------------------------------------ the GUI side

    def deliver(self, text: str) -> None:
        """On the GUI thread: check the command and hand it to the page."""
        command = json.loads(text)
        command_id = command.get("command_id")
        with self._lock:
            still_waiting = command_id in self._waiting
        if not still_waiting:
            # The tool stopped waiting (it already told the assistant
            # screen_not_ready) before the GUI thread got to this: carrying
            # it out now would move the screen behind an
            # answer that said nothing happened.
            return
        if command.get("action") not in ACTIONS:
            self.resolve(command_id, refusal("not_allowed", "Not an allowed command."))
            return
        open_id = self._open_user_id()
        if open_id is None:
            self.resolve(command_id, refusal(
                "no_open_profile", "No profile is open in WIMI."))
            return
        if command.get("user_id") != open_id:
            # The profile changed between the tool resolving it and the
            # window receiving this: never act on another student's screen.
            self.resolve(command_id, refusal(
                "profile_mismatch",
                "WIMI now has a different profile open than the one this was "
                "meant for, so nothing was moved."))
            return
        if command.get("action") == "navigate":
            command["token"] = self.issue_token(
                command.get("arrival") or {}, open_id, command_id=command_id)
            command["expires_in_s"] = self.TOKEN_TTL_S
        command.pop("arrival", None)
        self._emit(json.dumps({"kind": "screen", **command}))

    def resolve(self, command_id: Optional[str], result: Dict[str, Any]) -> bool:
        """The page's answer (or the driver's own refusal). Returns whether
        anything was waiting for it."""
        with self._lock:
            waiter = self._waiting.get(command_id) if command_id else None
        if waiter is None:
            return False
        if not result.get("ok"):
            self._drop_tokens_of(command_id)
        waiter["result"] = result
        waiter["event"].set()
        return True

    # ------------------------------------------------------------ tokens

    def issue_token(self, arrival: Dict[str, Any], user_id: int, *,
                    command_id: Optional[str] = None) -> str:
        token = secrets.token_urlsafe(18)
        with self._lock:
            self._prune()
            self._tokens[token] = {
                "arrival": dict(arrival), "user_id": user_id,
                "expires": self._clock() + self.TOKEN_TTL_S,
                "command_id": command_id,
            }
        return token

    def take_token(self, token: str) -> Optional[Dict[str, Any]]:
        """The arrival payload for ``token``, once: a second take, an
        expired token or one issued for another profile gives ``None``."""
        with self._lock:
            entry = self._tokens.pop(str(token or ""), None)
            self._prune()
        if entry is None or entry["expires"] <= self._clock():
            return None
        if entry["user_id"] != self._open_user_id():
            return None
        return entry["arrival"]

    def _drop_tokens_of(self, command_id: str) -> None:
        with self._lock:
            for token in [t for t, e in self._tokens.items()
                          if e.get("command_id") == command_id]:
                self._tokens.pop(token, None)

    def _prune(self) -> None:
        now = self._clock()
        for token in [t for t, e in self._tokens.items() if e["expires"] <= now]:
            self._tokens.pop(token, None)


try:  # pragma: no branch - Qt is always present in the GUI process
    from PyQt6.QtCore import QObject, QThread, Qt, pyqtSignal
except ImportError:  # pragma: no cover - a stdio server without Qt
    QObject = None


if QObject is not None:
    class ScreenDriver(QObject):
        """The GUI half. ``bridge`` is the ``DatabaseBridge``; its
        ``user_db`` is read at call time, never captured."""

        _posted = pyqtSignal(str)
        #: A callable to run on the GUI thread (#1078's page read).
        _posted_call = pyqtSignal(object)

        def __init__(self, bridge, parent=None):
            super().__init__(parent)
            self._bridge = bridge
            self.channel = ScreenChannel(
                post=self._posted.emit,
                emit=lambda text: bridge.assistantEvent.emit(text),
                open_user_id=self._open_user_id,
                on_gui_thread=lambda: QThread.currentThread() is self.thread(),
                post_call=self._posted_call.emit,
            )
            self._posted.connect(self.channel.deliver,
                                 Qt.ConnectionType.QueuedConnection)
            self._posted_call.connect(self._run_posted,
                                      Qt.ConnectionType.QueuedConnection)

            #: Clicks that wait for the student's Allow (#1079). The
            #: assistant panel answers them and stops them; nothing else can.
            from app.browser_control import BrowserConfirmations
            self.confirmations = BrowserConfirmations()
            self.confirmations.on_stop.append(self._abort_pane_action)
            #: What outside MCP clients do in the pane (#1104): their lines,
            #: their own prompts and their Stop, all answered on the pane's
            #: activity bar, never in the panel.
            from app.outside_activity import OutsideActivity
            self.outside = OutsideActivity(abort=self._abort_pane_action)
            #: #1153 Wave 4: the bar's *Allow, and trust this folder* writes
            #: through the bridge's one write path, on the GUI thread.
            self.outside.trust_folder = self._trust_image_folder

        def _trust_image_folder(self, folder: str) -> dict:
            trust = getattr(self._bridge, '_trust_image_folder', None)
            if not callable(trust):
                return {"ok": False, "message": "WIMI could not trust that folder."}
            return trust(folder)

        def _run_posted(self, fn) -> None:
            fn()

        def _abort_pane_action(self) -> None:
            controller = getattr(self._bridge, '_browser_pane_controller', None)
            abort = getattr(controller, 'abort_assistant_action', None)
            if callable(abort):
                abort()

        def browser_action(self, action: str, args: Optional[Dict[str, Any]] = None,
                           timeout: Optional[float] = None) -> Dict[str, Any]:
            """One action in the question bank pane (#1079), done on the GUI
            thread by the pane's controller. Called on a worker thread, after
            the tool found the switch on."""
            def work(answer):
                controller = getattr(self._bridge, '_browser_pane_controller', None)
                if controller is None or not hasattr(controller, 'assistant_action'):
                    answer(refusal("pane_not_available",
                                   "This WIMI has no question bank pane."))
                    return
                controller.assistant_action(action, dict(args or {}), answer)
            return self.channel.call_on_gui(
                work, timeout,
                timeout_message="The question bank pane did not answer in time; "
                                "the page may still be loading. Try again in a moment.")

        def read_bank_page(self, timeout=None) -> Dict[str, Any]:
            """The text of the question bank pane's current tab (#1078), read
            on the GUI thread by the pane's controller. Called on a worker
            thread, after the tool found the switch on."""
            def work(answer):
                controller = getattr(self._bridge, '_browser_pane_controller', None)
                if controller is None or not hasattr(controller, 'read_current_page'):
                    answer(refusal("pane_not_available",
                                   "This WIMI has no question bank pane to read."))
                    return
                controller.read_current_page(answer)
            return self.channel.call_on_gui(
                work, timeout,
                timeout_message="The question bank page did not answer in time; "
                                "it may still be loading. Try again in a moment.")

        def read_bank_page_code(self, args: Optional[Dict[str, Any]] = None,
                                timeout=None) -> Dict[str, Any]:
            """The code of the question bank pane's current tab, or of one
            part of it (#1106), read on the GUI thread by the pane's
            controller. Called on a worker thread, after the tool found the
            reading switch on."""
            def work(answer):
                controller = getattr(self._bridge, '_browser_pane_controller', None)
                if controller is None or not hasattr(controller, 'read_page_code'):
                    answer(refusal("pane_not_available",
                                   "This WIMI has no question bank pane to read."))
                    return
                controller.read_page_code(dict(args or {}), answer)
            return self.channel.call_on_gui(
                work, timeout,
                timeout_message="The question bank page did not answer in time; "
                                "it may still be loading. Try again in a moment.")

        def list_bank_images(self, timeout=None) -> Dict[str, Any]:
            """The visible images of the question bank pane's current tab
            (#1153 Wave 5), listed on the GUI thread by the pane's
            controller. Called on a worker thread, after the tool found the
            reading switch on."""
            def work(answer):
                controller = getattr(self._bridge, '_browser_pane_controller', None)
                if controller is None or not hasattr(controller, 'list_page_images'):
                    answer(refusal("pane_not_available",
                                   "This WIMI has no question bank pane to read."))
                    return
                controller.list_page_images(answer)
            return self.channel.call_on_gui(
                work, timeout,
                timeout_message="The question bank page did not answer in time; "
                                "it may still be loading. Try again in a moment.")

        #: How long a page-image fetch may take, the in-page fetch and the
        #: download fallback together (``app.browser_pane``'s two limits).
        FETCH_IMAGE_TIMEOUT_S = 75.0

        def fetch_bank_image(self, args: Optional[Dict[str, Any]] = None,
                             timeout=None) -> Dict[str, Any]:
            """One image of the question bank pane's current tab, fetched
            with the pane's own session (#1153 Wave 5) on the GUI thread by
            the pane's controller: ``{ok, host, title, data, name, alt,
            via}`` or a refusal. Called on a worker thread, after the tool
            found its switches on."""
            def work(answer):
                controller = getattr(self._bridge, '_browser_pane_controller', None)
                if controller is None or not hasattr(controller, 'fetch_page_image'):
                    answer(refusal("pane_not_available",
                                   "This WIMI has no question bank pane."))
                    return
                controller.fetch_page_image(dict(args or {}), answer)
            return self.channel.call_on_gui(
                work, self.FETCH_IMAGE_TIMEOUT_S if timeout is None else timeout,
                timeout_message="The image did not arrive in time, so nothing "
                                "was copied. Try again in a moment.")

        def _open_user_id(self) -> Optional[int]:
            db = getattr(self._bridge, "user_db", None)
            return getattr(db, "user_id", None) if db is not None else None

        # The surface the bridge and the tools use.
        def request(self, command, timeout=None):
            return self.channel.request(command, timeout)

        def resolve(self, command_id, result):
            return self.channel.resolve(command_id, result)

        def issue_token(self, arrival, user_id):
            return self.channel.issue_token(arrival, user_id)

        def take_token(self, token):
            return self.channel.take_token(token)
else:  # pragma: no cover
    ScreenDriver = None
