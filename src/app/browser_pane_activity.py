"""The question bank pane's activity bar (#1104).

Owner, 2026-11-23: an outside MCP client gets the assistant panel's tools,
and the safeguard is *"an activity bar in WIMI. A bar along the top of the
pane names the outside client, lists each read and action, has Stop, and
shows the Allow/Don't prompt for a click that looks irreversible."*

:class:`ActivityBar` is that bar: Qt chrome at the very top of the pane's
widget, above its toolbar, styled like the note strip below it. It is the
one listener of the screen driver's :class:`app.outside_activity.OutsideActivity`
and the only thing that answers it:

* the client's name, then the newest line; **Show all** lists every line
  this run (the same text the panel draws for the same call);
* **Stop**, which refuses every later pane action from that client until
  **Resume** on this bar;
* a prompt row, *"<client> wants to press “Submit answers” on bank.example"*,
  with **Allow** and **Don't**, for a click (or a key) that looks
  irreversible, and for a memory saved after the client read the page. No
  answer in 60 seconds is Don't for a click; a memory prompt waits with no
  time limit (#1117), and one ended unanswered is kept and asked again.
* the same prompt when a client asks to read an image file on this
  computer (#1153 Wave 4), with no time limit and a third button, **Allow,
  and trust this folder**, shown only when the prompt names a folder WIMI
  would trust. The folder is the prompt's own; the bar never supplies one.

**Everything a client supplies is drawn as plain text.** Its name is the
``clientInfo.name`` it chose, and a label is a page's; every ``QLabel`` here
is ``Qt.TextFormat.PlainText``, because a ``QLabel`` left on ``AutoText``
renders anything that looks like HTML as rich text. Buttons carry only
WIMI's own words.

A run over a session an outside client asks for (#1102 Wave 3, owner
2026-12-01: "on the pane's activity bar") is offered here too: what the
client asked for, the warning about the student's question bank account,
the collect choice with **metadata only** preselected (the text choice with
its own warning beside it, asked every run and never remembered), and
**Start** and **Don't**. Only Start here runs it; a refusal (browser
control off, no model chosen) is said on the bar and the offer stays.

Events arrive from the server's worker threads through ``listener`` and are
queued to the GUI thread (``_relay``) before anything is drawn. When an
outside client acts or asks while the pane is hidden, the bar calls
``reveal`` (the controller shows the pane without navigating it), because a
safeguard nobody can see is not one.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QLabel, QListWidget, QPushButton, QRadioButton,
    QVBoxLayout, QWidget,
)

from app.browser_control import FILE_READ_ACTION, short_label

__all__ = ["ACTIVITY_BAR_QSS", "ActivityBar"]

#: Scoped by objectName, like the toolbar's, so nothing leaks.
ACTIVITY_BAR_QSS = """
QWidget#paneActivityBar {
    background-color: #e0f2fe;
    border-bottom: 1px solid #7dd3fc;
}
QLabel#paneActivityClient { color: #0c4a6e; font-weight: bold; }
QLabel#paneActivityLine { color: #0c4a6e; }
QLabel#paneActivityState { color: #7c2d12; }
QWidget#paneActivityPrompt {
    background-color: #fef3c7;
    border: 1px solid #f59e0b;
    border-radius: 4px;
}
QLabel#paneActivityAsk { color: #78350f; }
QWidget#paneActivityRun {
    background-color: #fef3c7;
    border: 1px solid #f59e0b;
    border-radius: 4px;
}
QLabel#paneActivityRunAsk { color: #78350f; font-weight: bold; }
QLabel#paneActivityRunWarning { color: #7c2d12; }
QLabel#paneActivityRunMessage { color: #7c2d12; font-weight: bold; }
QListWidget#paneActivityList {
    background: white; color: #0f172a; border: 1px solid #bae6fd;
    font-size: 12px;
}
"""

_OUTCOME_LINES = {
    "deny": "You chose Don't: {what} was not done.",
    "timeout": "No answer within a minute: {what} was not done.",
    "stopped": "Stopped: {what} was not done.",
    "no_panel": "WIMI could not ask you: {what} was not done.",
}

#: A memory prompt that ended with no answer (#1117): the memory is kept,
#: waiting, and the panel and Settings ask again.
_MEMORY_KEPT_LINE = ("Not answered: the memory is not saved yet. WIMI keeps it and "
                     "asks you again in its panel and in Settings, Assistant.")


def _plain(label: QLabel) -> QLabel:
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


class ActivityBar(QWidget):
    """The bar. ``outside`` is attached later (:meth:`attach`), because the
    pane is built before the screen driver exists."""

    #: Events from any thread, queued to the GUI thread.
    _relay = pyqtSignal(object)

    def __init__(self, parent: Optional[QWidget] = None, *,
                 reveal: Optional[Callable[[], None]] = None):
        super().__init__(parent)
        self.setObjectName('paneActivityBar')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(ACTIVITY_BAR_QSS)
        self._reveal = reveal
        self._outside = None
        #: The client the bar is showing: the last one to act or ask.
        self.client: Optional[str] = None
        #: Prompts waiting, oldest first: {id, client, action, label, host, text?}.
        self._pending: List[Dict[str, Any]] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 4, 8, 4)
        outer.setSpacing(4)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.client_label = _plain(QLabel('', self))
        self.client_label.setObjectName('paneActivityClient')
        row.addWidget(self.client_label)
        self.line_label = _plain(QLabel('', self))
        self.line_label.setObjectName('paneActivityLine')
        self.line_label.setWordWrap(True)
        row.addWidget(self.line_label, 1)
        self.show_all_button = QPushButton('Show all', self)
        self.show_all_button.setCheckable(True)
        self.show_all_button.toggled.connect(self._toggle_list)
        row.addWidget(self.show_all_button)
        self.stop_button = QPushButton('Stop', self)
        self.stop_button.clicked.connect(self._stop_or_resume)
        row.addWidget(self.stop_button)
        self.hide_button = QPushButton('Hide', self)
        self.hide_button.clicked.connect(self.hide)
        row.addWidget(self.hide_button)
        outer.addLayout(row)

        self.state_label = _plain(QLabel('', self))
        self.state_label.setObjectName('paneActivityState')
        self.state_label.setWordWrap(True)
        self.state_label.hide()
        outer.addWidget(self.state_label)

        self.prompt = QWidget(self)
        self.prompt.setObjectName('paneActivityPrompt')
        self.prompt.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        prompt_row = QHBoxLayout(self.prompt)
        prompt_row.setContentsMargins(6, 4, 6, 4)
        self.ask_label = _plain(QLabel('', self.prompt))
        self.ask_label.setObjectName('paneActivityAsk')
        self.ask_label.setWordWrap(True)
        prompt_row.addWidget(self.ask_label, 1)
        self.allow_button = QPushButton('Allow', self.prompt)
        self.allow_button.clicked.connect(lambda: self._answer(True))
        prompt_row.addWidget(self.allow_button)
        self.trust_button = QPushButton('Allow, and trust this folder', self.prompt)
        self.trust_button.clicked.connect(self._answer_trust)
        self.trust_button.hide()
        prompt_row.addWidget(self.trust_button)
        self.deny_button = QPushButton("Don't", self.prompt)
        self.deny_button.clicked.connect(lambda: self._answer(False))
        prompt_row.addWidget(self.deny_button)
        self.prompt.hide()
        outer.addWidget(self.prompt)

        # -- a run over a session, waiting for Start (#1102 Wave 3) --------
        from app.loop_run_panel import ACCOUNT_WARNING, TEXT_COPY_WARNING
        #: Runs offered and not answered, oldest first.
        self._offers: List[Dict[str, Any]] = []
        self.run_offer = QWidget(self)
        self.run_offer.setObjectName('paneActivityRun')
        self.run_offer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        run_col = QVBoxLayout(self.run_offer)
        run_col.setContentsMargins(6, 4, 6, 4)
        run_col.setSpacing(4)
        self.run_ask_label = _plain(QLabel('', self.run_offer))
        self.run_ask_label.setObjectName('paneActivityRunAsk')
        self.run_ask_label.setWordWrap(True)
        run_col.addWidget(self.run_ask_label)
        self.run_warning_label = _plain(QLabel(ACCOUNT_WARNING, self.run_offer))
        self.run_warning_label.setObjectName('paneActivityRunWarning')
        self.run_warning_label.setWordWrap(True)
        run_col.addWidget(self.run_warning_label)
        self.run_metadata_choice = QRadioButton(
            'Record only right or wrong, the subject and the time', self.run_offer)
        self.run_text_choice = QRadioButton(
            "Also copy the question's text and explanation", self.run_offer)
        self.run_choices = QButtonGroup(self.run_offer)
        self.run_choices.addButton(self.run_metadata_choice)
        self.run_choices.addButton(self.run_text_choice)
        self.run_metadata_choice.setChecked(True)
        run_col.addWidget(self.run_metadata_choice)
        text_row = QHBoxLayout()
        text_row.addWidget(self.run_text_choice)
        self.run_text_warning = _plain(QLabel(TEXT_COPY_WARNING, self.run_offer))
        self.run_text_warning.setObjectName('paneActivityRunWarning')
        self.run_text_warning.setWordWrap(True)
        text_row.addWidget(self.run_text_warning, 1)
        run_col.addLayout(text_row)
        self.run_message = _plain(QLabel('', self.run_offer))
        self.run_message.setObjectName('paneActivityRunMessage')
        self.run_message.setWordWrap(True)
        self.run_message.hide()
        run_col.addWidget(self.run_message)
        run_buttons = QHBoxLayout()
        run_buttons.addStretch(1)
        self.run_start_button = QPushButton('Start', self.run_offer)
        self.run_start_button.clicked.connect(self._start_run)
        run_buttons.addWidget(self.run_start_button)
        self.run_decline_button = QPushButton("Don't", self.run_offer)
        self.run_decline_button.clicked.connect(self._decline_run)
        run_buttons.addWidget(self.run_decline_button)
        run_col.addLayout(run_buttons)
        self.run_offer.hide()
        outer.addWidget(self.run_offer)

        self.list = QListWidget(self)
        self.list.setObjectName('paneActivityList')
        self.list.setMaximumHeight(120)
        self.list.hide()
        outer.addWidget(self.list)

        self._relay.connect(self._on_event, Qt.ConnectionType.QueuedConnection)
        self.hide()

    # -- wiring ---------------------------------------------------------------

    def attach(self, outside) -> None:
        """Become ``outside``'s listener (the screen driver's)."""
        self._outside = outside
        outside.listener = self._relay.emit

    # -- what the student sees ------------------------------------------------

    def _stopped(self, client: Optional[str]) -> bool:
        return bool(client and self._outside is not None and self._outside.stopped(client))

    def _redraw(self) -> None:
        client = self.client
        self.client_label.setText(f"{client}:" if client else '')
        lines = self._outside.lines(client) if (self._outside is not None and client) else []
        self.line_label.setText(lines[-1]['text'] if lines else "is connected to WIMI.")
        self.show_all_button.setText(f"Show all ({len(lines)})" if lines else 'Show all')
        self.show_all_button.setEnabled(bool(lines))
        if self.list.isVisible() or self.show_all_button.isChecked():
            self._fill_list()
        stopped = self._stopped(client)
        self.stop_button.setText('Resume' if stopped else 'Stop')
        self.stop_button.setEnabled(bool(client))
        if stopped:
            self.state_label.setText(
                f"Stopped. {client} cannot read or act in this page until you "
                "press Resume.")
            self.state_label.show()
        else:
            self.state_label.hide()
        pending = self._pending[0] if self._pending else None
        if pending is None:
            self.prompt.hide()
        else:
            self.ask_label.setText(self._ask_text(pending))
            self.trust_button.setVisible(
                pending.get('action') == FILE_READ_ACTION and bool(pending.get('folder')))
            self.prompt.show()
        offer = self._offers[0] if self._offers else None
        if offer is None:
            self.run_offer.hide()
        else:
            self.run_ask_label.setText(self._run_text(offer))
            self.run_offer.show()
        # A waiting prompt or run keeps the bar up: hiding it would hide the
        # question the student is being asked.
        self.hide_button.setEnabled(pending is None and offer is None)

    @staticmethod
    def _ask_text(pending: Dict[str, Any]) -> str:
        client = pending.get('client') or ''
        host = pending.get('host') or ''
        if pending.get('action') == FILE_READ_ACTION:
            return (f"{client} wants WIMI to read this image file on your computer "
                    f"and add it to an entry: “{pending.get('text') or pending.get('label') or ''}”")
        if pending.get('action') == 'remember':
            return (f"{client} wants WIMI to remember {host or 'this'}: "
                    f"“{short_label(pending.get('text') or pending.get('label') or '', 200)}”")
        verb = 'press' if pending.get('action') == 'press_key' else 'click'
        on = f" on {host}" if host else ''
        return (f"{client} wants to {verb} “{short_label(pending.get('label') or '', 80)}”"
                f"{on}. This may not be undoable.")

    @staticmethod
    def _run_text(offer: Dict[str, Any]) -> str:
        where = offer.get('session_label') or 'a review session'
        return (f"{offer.get('client') or ''} wants WIMI's assistant to run this over "
                f"{where}, up to {offer.get('question_cap')} questions with "
                f"{offer.get('pause_seconds')} s between pages: "
                f"\u201c{short_label(offer.get('instruction') or '', 300)}\u201d")

    def _fill_list(self) -> None:
        self.list.clear()
        if self._outside is None or not self.client:
            return
        for line in self._outside.lines(self.client):
            self.list.addItem(line['text'])
        self.list.scrollToBottom()

    def _toggle_list(self, on: bool) -> None:
        if on:
            self._fill_list()
        self.list.setVisible(on)

    def _show(self) -> None:
        if self._reveal is not None:
            try:
                self._reveal()
            except Exception:  # noqa: BLE001 - the bar must still show
                pass
        self.show()

    # -- presses --------------------------------------------------------------

    def _stop_or_resume(self) -> None:
        client = self.client
        if not client or self._outside is None:
            return
        if self._outside.stopped(client):
            self._outside.resume(client)
        else:
            self._outside.stop(client)
        self._redraw()

    def _start_run(self) -> None:
        if not self._offers or self._outside is None:
            return
        offer = self._offers[0]
        mode = 'with_text' if self.run_text_choice.isChecked() else 'metadata'
        result = self._outside.start_loop_run(offer['run_id'], mode)
        if result.get('ok'):
            self.run_message.hide()
        else:
            self.run_message.setText(result.get('message') or 'WIMI could not start the run.')
            self.run_message.show()

    def _decline_run(self) -> None:
        if not self._offers or self._outside is None:
            return
        self._outside.decline_loop_run(self._offers[0]['run_id'])

    def _answer(self, allow: bool) -> None:
        if not self._pending or self._outside is None:
            return
        pending = self._pending[0]
        self._outside.answer(pending['client'], pending['id'], allow)
        # The closed event removes it; drawing waits for that.

    def _answer_trust(self) -> None:
        """*Allow, and trust this folder* (#1153 Wave 4). Only the prompt's
        id goes to ``OutsideActivity.answer_choice``, which reads the folder
        from the waiting prompt itself and refuses a trust on anything but
        a file read."""
        if not self._pending or self._outside is None:
            return
        pending = self._pending[0]
        self._outside.answer_choice(pending['client'], pending['id'], 'allow_trust')

    # -- events (GUI thread) ----------------------------------------------------

    def _on_event(self, event: Dict[str, Any]) -> None:
        kind = event.get('kind')
        client = event.get('client')
        if kind in ('activity', 'outside_acting', 'browser_confirm') and client:
            self.client = client
        if kind == 'loop_run_offer' and client:
            self.client = client
            self._offers.append(dict(event))
            if len(self._offers) == 1:
                # Every run starts on metadata only (decision 1).
                self.run_metadata_choice.setChecked(True)
                self.run_message.hide()
            self._show()
        elif kind == 'loop_run_offer_closed':
            first = self._offers[0]['run_id'] if self._offers else None
            self._offers = [o for o in self._offers if o.get('run_id') != event.get('run_id')]
            if self._offers and self._offers[0]['run_id'] != first:
                self.run_metadata_choice.setChecked(True)
                self.run_message.hide()
        elif kind == 'browser_confirm':
            self._pending.append(dict(event))
            self._show()
        elif kind == 'browser_confirm_closed':
            gone = [p for p in self._pending if p.get('id') == event.get('id')]
            self._pending = [p for p in self._pending if p.get('id') != event.get('id')]
            outcome = event.get('outcome')
            if gone and outcome in _OUTCOME_LINES and self._outside is not None:
                what = self._what(gone[0])
                line = _OUTCOME_LINES[outcome].format(what=what)
                if gone[0].get('action') == 'remember' and outcome != 'deny':
                    line = _MEMORY_KEPT_LINE  # #1117: kept, asked again
                self._outside.record(gone[0]['client'], line)
                return  # the recorded line redraws
        elif kind in ('activity', 'outside_acting'):
            self._show()
        self._redraw()

    @staticmethod
    def _what(pending: Dict[str, Any]) -> str:
        if pending.get('action') == 'remember':
            return 'the memory'
        if pending.get('action') == FILE_READ_ACTION:
            return f"reading “{short_label(pending.get('label') or 'the file', 60)}”"
        return f"“{short_label(pending.get('label') or '', 40)}”"
