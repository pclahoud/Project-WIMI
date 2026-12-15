"""The rules for the assistant's control of the question bank pane (#1079).

Owner, 2026-11-21 (#1079 comment 14555): "Yes, full control". The in-app
assistant may navigate, go back, reload, scroll, find, click, type and press
keys in the question bank pane on its own, with four safeguards, all chosen:

1. its own switch, off by default (``device_settings.browser_control_enabled``,
   m053), in Settings, Assistant and in the panel's message bar;
2. every action shown as a line in the conversation;
3. the panel's Stop halts it mid-action;
4. before a click whose label looks irreversible (Submit, End block, Reset,
   Delete...), WIMI asks the student in the panel, and decides by the
   button's text.

This module is the part of that with no Qt and no database, so it is tested
without an event loop: the irreversible-label rule (:func:`looks_irreversible`),
the address rule (:func:`web_address`), the key allow-list (:data:`KEYS`),
the line each action adds to the conversation (:func:`short_label`), and
:class:`BrowserConfirmations`, the thread-safe handshake between a tool
waiting on the server's thread and the student's press in the panel on the
GUI thread.

**Who can answer a confirmation.** Only :meth:`BrowserConfirmations.answer`
decides one, and its only caller is the assistant panel's own channel object
(``AssistantPanelBridge.answerBrowserConfirmation``), a slot on the panel's
QWebChannel, which no MCP tool and no screen command can reach. The id it
needs is random and is sent only to the panel's page. No answer within
:data:`CONFIRM_TIMEOUT_S`, the panel's Stop, or *Don't* all mean the click does
not happen.

**A memory prompt has no time limit** (#1117 Wave 0, owner decision 7: "A
memory prompt waits until answered"). Its caller passes ``wait_forever=True``
and the wait ends only on an answer, Stop (or anything else that calls
:meth:`BrowserConfirmations.stop`) or :meth:`BrowserConfirmations.release`.
The memory it is about is already in the profile, waiting, so an unanswered
wait loses nothing. Clicks and keys keep the minute: a press on a bank page
that nobody answers is safest not done, and the page it was for will not
wait either.

**An image file on this computer** (#1153 Wave 4, owner: "ask each time,
with a trust this directory") asks with ``action=FILE_READ_ACTION`` and no
time limit, and its prompt has a third answer, ``allow_trust``: read it,
and trust its folder from now on. Only :meth:`BrowserConfirmations.answer_choice`
gives that answer, and it refuses it for any prompt that is not a file
read, so a click can never be answered with a trust. The folder trusted is
the one in the waiting prompt's own info, never anything a page sends.
"""
from __future__ import annotations

import re
import secrets
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

__all__ = [
    "BROWSER_TOOL_NAMES", "AFFIRMATIVE_WORDS", "BrowserConfirmations", "CONFIRM_TIMEOUT_S",
    "IRREVERSIBLE_PHRASES", "IRREVERSIBLE_WORDS", "KEYS", "MAX_TYPED_CHARS",
    "FILE_READ_ACTION", "OUTCOMES", "canonical_key", "looks_irreversible", "short_label",
    "web_address",
]

#: The panel's browser-control tools (``mcp_tools.bank_browser``). Named here,
#: with no Qt, so the conversation can draw each one's line without importing
#: the server.
BROWSER_TOOL_NAMES = (
    "bank_navigate", "bank_back", "bank_reload", "bank_scroll", "bank_find",
    "bank_click", "bank_type", "bank_press_key", "bank_snapshot",
)

#: How long a click waits for the student's answer. Unanswered is *Don't*.
CONFIRM_TIMEOUT_S = 60.0

#: What a confirmation can come to. Only ``allow`` lets the click happen;
#: ``allow_trust`` is a file read's (#1153 Wave 4) and only a file read's.
OUTCOMES = ("allow", "deny", "timeout", "stopped", "no_panel", "allow_trust")

#: The ``action`` of a prompt asking to read an image file (#1153 Wave 4).
FILE_READ_ACTION = "read_file"

#: The longest text one ``bank_type`` call types.
MAX_TYPED_CHARS = 2000

# -- the irreversible-label rule ---------------------------------------------

#: A label containing any of these WORDS asks first. Whole words, any case:
#: "Submit answers" and "End Block" ask, "Endocrine" and "Submitted" do not.
#: "Submit feedback" asks too, by decision: what WIMI can read is the label,
#: not what the site does with the press, and a press that sends something
#: off the page cannot be taken back; asking once too often costs the student
#: one press, not asking costs a submitted block.
IRREVERSIBLE_WORDS = (
    "submit", "end", "finish", "finalize", "finalise", "reset", "delete",
    "remove", "erase", "discard", "clear", "purchase", "buy", "pay",
    "checkout", "unsubscribe", "deactivate", "logout", "signout", "confirm",
)

#: Phrases that ask though none of their words would alone.
IRREVERSIBLE_PHRASES = (
    "sign out", "log out", "exit test", "exit block", "exit exam",
    "exit session", "start over", "place order", "cancel subscription",
    "close account",
)

#: A label that agrees to what the dialog it sits in asks ("Yes" under "End
#: this block?"). Such a press asks when the DIALOG's text looks irreversible.
AFFIRMATIVE_WORDS = (
    "yes", "ok", "okay", "continue", "proceed", "agree", "accept", "sure",
    "i'm sure", "im sure", "i am sure", "do it",
)

_WORD = re.compile(r"[a-z0-9']+")


def _words(text: str) -> List[str]:
    return _WORD.findall((text or "").lower().replace("’", "'"))


def _matches(text: str) -> bool:
    words = _words(text)
    if any(w in IRREVERSIBLE_WORDS for w in words):
        return True
    joined = " " + " ".join(words) + " "
    return any(" " + phrase + " " in joined for phrase in IRREVERSIBLE_PHRASES)


def looks_irreversible(label: str, dialog_text: str = "") -> bool:
    """Whether a click on an element with accessible name ``label`` asks
    the student first (owner, #1079 safeguard 4: "WIMI decides by the
    button's text").

    ``label`` asks when it holds one of :data:`IRREVERSIBLE_WORDS` or
    :data:`IRREVERSIBLE_PHRASES`. ``dialog_text`` is the text of the dialog
    the element sits in, if any: an affirmative label (:data:`AFFIRMATIVE_WORDS`,
    the whole label) inside a dialog whose text looks irreversible asks too,
    because the "Yes" under "Are you sure you want to end this block?" is the
    irreversible press. A label with no words (an icon with no name) never
    asks on its own; the dialog rule still applies to it.
    """
    if _matches(label):
        return True
    if dialog_text and _matches(dialog_text):
        name = " ".join(_words(label))
        return name in AFFIRMATIVE_WORDS
    return False


# -- addresses -----------------------------------------------------------------

_NOT_WEB = ("The assistant opens only web addresses (http or https). It cannot "
            "open {what}.")


def web_address(text: str) -> Tuple[bool, str]:
    """``(True, url)`` for an address the assistant may open, else
    ``(False, sentence)``. Only ``http`` and ``https``: never ``file:``,
    ``data:``, ``javascript:``, ``blob:``, ``about:`` or anything else. A
    bare host ("uworld.com/app") gets ``https://``, as the address bar does.
    """
    raw = (text or "").strip()
    if not raw:
        return False, "Give the address to open."
    if any(ord(c) < 0x20 or c.isspace() for c in raw):
        return False, "That address has spaces or control characters in it."
    if "://" not in raw and ":" not in raw.split("/", 1)[0]:
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
    except ValueError:
        return False, "That is not an address WIMI can read."
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        what = f"a {scheme}: address" if scheme else "that address"
        return False, _NOT_WEB.format(what=what)
    if not parts.hostname:
        return False, "That address has no site in it."
    return True, raw


def host_of(url: str) -> str:
    """The host of ``url``, for the line in the conversation; never the
    address, since a query string can carry a token."""
    try:
        return urlsplit(url or "").hostname or ""
    except ValueError:
        return ""


# -- keys --------------------------------------------------------------------

#: The keys ``bank_press_key`` may press, by the name the tool takes. The
#: values are Qt key NAMES (``Qt.Key.Key_<value>``), so this module stays free
#: of Qt; ``app.browser_pane_control`` turns them into key events.
KEYS: Dict[str, str] = {
    "Enter": "Return", "Tab": "Tab", "Escape": "Escape",
    "ArrowUp": "Up", "ArrowDown": "Down", "ArrowLeft": "Left",
    "ArrowRight": "Right", "PageUp": "PageUp", "PageDown": "PageDown",
    "Home": "Home", "End": "End", "Space": "Space",
}

_KEY_ALIASES = {"return": "Enter", "esc": "Escape", "up": "ArrowUp",
                "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight",
                " ": "Space", "spacebar": "Space"}


def canonical_key(name: str) -> Optional[str]:
    """The allow-listed name for ``name`` (any case, a few aliases), or None."""
    raw = name if name == " " else (name or "").strip()
    low = raw.lower()
    for key in KEYS:
        if key.lower() == low:
            return key
    return _KEY_ALIASES.get(low)


# -- the line in the conversation ---------------------------------------------

def short_label(text: str, limit: int = 40) -> str:
    """``text`` on one line, cut to ``limit`` characters with an ellipsis."""
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


# -- the confirmation handshake ---------------------------------------------------

class _Pending:
    __slots__ = ("id", "event", "outcome", "info")

    def __init__(self, pid: str, info: Dict[str, Any]):
        self.id, self.info = pid, info
        self.event = threading.Event()
        self.outcome: Optional[str] = None


class BrowserConfirmations:
    """The handshake between a click waiting for the student and the panel.

    Thread-safe. :meth:`request` is called on the tool's worker thread and
    blocks; :meth:`answer`, :meth:`stop` and :meth:`begin_turn` are called on
    the GUI thread by the assistant panel's own object. ``notify`` (set by
    the panel) receives each event as a plain dict and must be safe to call
    from any thread; the panel queues it to the GUI thread.

    ``on_stop`` callables run inside :meth:`stop`, on the caller's thread
    (the GUI thread): the pane's controller registers one that halts an
    action already under way (a page still loading, text still being typed).
    """

    def __init__(self, timeout_s: float = CONFIRM_TIMEOUT_S):
        self.timeout_s = timeout_s
        self._lock = threading.Lock()
        self._pending: Dict[str, _Pending] = {}
        self._stopped = False
        self.notify: Optional[Callable[[Dict[str, Any]], None]] = None
        self.on_stop: List[Callable[[], None]] = []

    # -- the panel's side (GUI thread) ------------------------------------

    def begin_turn(self) -> None:
        """The student sent a message: actions are allowed again."""
        with self._lock:
            self._stopped = False

    def stop(self) -> None:
        """The panel's Stop (or a new conversation, or the window closing):
        every waiting confirmation ends ``stopped``, every action still to
        come in this turn is refused, and the ``on_stop`` hooks halt the one
        under way."""
        with self._lock:
            self._stopped = True
            pending = list(self._pending.values())
        for item in pending:
            self._finish(item, "stopped")
        for hook in list(self.on_stop):
            try:
                hook()
            except Exception:  # noqa: BLE001 - Stop must always finish
                pass

    def answer(self, pending_id: str, allow: bool) -> bool:
        """The student's press on Allow or Don't. ``True`` if it decided a
        confirmation that was still waiting."""
        with self._lock:
            item = self._pending.get(str(pending_id))
        if item is None:
            return False
        return self._finish(item, "allow" if allow else "deny")

    def answer_choice(self, pending_id: str, outcome: str) -> bool:
        """The student's press on a file read's prompt (#1153 Wave 4):
        ``allow``, ``deny`` or ``allow_trust``. ``allow_trust`` is refused
        (``False``, nothing decided) unless the waiting prompt is a file
        read. ``True`` if it decided a prompt that was still waiting."""
        if outcome not in ("allow", "deny", "allow_trust"):
            return False
        with self._lock:
            item = self._pending.get(str(pending_id))
        if item is None:
            return False
        if outcome == "allow_trust" and item.info.get("action") != FILE_READ_ACTION:
            return False
        return self._finish(item, outcome)

    def info_of(self, pending_id: str) -> Optional[Dict[str, Any]]:
        """A copy of a waiting prompt's info, or ``None``: where a trust
        press reads the folder from (never from the page)."""
        with self._lock:
            item = self._pending.get(str(pending_id))
            return None if item is None else dict(item.info)

    def release(self, match: Callable[[Dict[str, Any]], bool], outcome: str) -> int:
        """End every waiting confirmation whose info ``match`` accepts with
        ``outcome``, without refusing what comes next (unlike :meth:`stop`).
        Settings answering a memory the panel is also asking about uses it,
        and so does a profile switch for an outside client's memory prompt
        (#1117). Returns how many it ended."""
        with self._lock:
            chosen = [p for p in self._pending.values() if match(dict(p.info))]
        return sum(1 for item in chosen if self._finish(item, outcome))

    def pending(self) -> List[Dict[str, Any]]:
        """The confirmations still waiting, for a panel page that reloads."""
        with self._lock:
            return [dict(p.info, id=p.id) for p in self._pending.values()]

    # -- the tool's side (worker thread) --------------------------------------

    @property
    def stopped(self) -> bool:
        with self._lock:
            return self._stopped

    def request(self, *, action: str, label: str, host: str,
                timeout: Optional[float] = None, text: Optional[str] = None,
                wait_forever: bool = False,
                extra: Optional[Dict[str, Any]] = None) -> str:
        """Ask the student and wait. Returns one of :data:`OUTCOMES`.
        ``text`` is shown whole beside the short ``label`` (#1089: the
        memory the assistant asks to save, at most 500 characters).

        ``wait_forever`` (#1117: memory prompts only) waits with no time
        limit, so the outcome is never ``timeout``, and the event carries
        ``timeout_s: None``. ``extra`` is copied into the event (a memory
        prompt's ``memory_id``)."""
        notify = self.notify
        wait_s = None if wait_forever else (self.timeout_s if timeout is None else timeout)
        with self._lock:
            if self._stopped:
                return "stopped"
            if notify is None:
                return "no_panel"
            item = _Pending(secrets.token_hex(12), {
                **(extra or {}),
                "action": action, "label": short_label(label, 80), "host": host,
                "timeout_s": None if wait_s is None else int(wait_s)})
            if text is not None:
                item.info["text"] = str(text)[:500]
            self._pending[item.id] = item
        try:
            notify({"kind": "browser_confirm", "id": item.id, **item.info})
        except Exception:  # noqa: BLE001 - no panel to ask is a refusal
            self._finish(item, "no_panel")
        if not item.event.wait(wait_s):
            self._finish(item, "timeout")
        return item.outcome or "timeout"

    def _finish(self, item: _Pending, outcome: str) -> bool:
        with self._lock:
            if item.outcome is not None:
                return False
            item.outcome = outcome
            self._pending.pop(item.id, None)
        item.event.set()
        notify = self.notify
        if notify is not None:
            try:
                notify({"kind": "browser_confirm_closed", "id": item.id,
                        "outcome": outcome})
            except Exception:  # noqa: BLE001
                pass
        return True
