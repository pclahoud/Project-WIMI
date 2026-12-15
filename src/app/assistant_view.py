"""The assistant panel's view (#984 Wave 6, design item 8).

A second ``QWebEngineView`` with its own ``QWebChannel``, on which the one
registered object is the panel's :class:`AssistantPanelBridge` (as
``assistant``). It lives in the right-hand :class:`~app.side_slot.SideSlot`
the question-bank pane also uses, so the two are alternatives in one place
(owner's answer 12, A). Because it is a separate view, a navigation of the
main view -- including one the assistant itself causes -- leaves the panel
and its conversation where they are.

The page is loaded the first time the panel opens, not at startup, so a
student who never opens it pays nothing and no extra page exists for the
test harness to see.

Teardown follows #153: :meth:`teardown` detaches the panel's page from its
view and deletes it, from ``MainWindow.closeEvent``, before any profile can
be released; then the jobs thread is shut down so the conversation is gone
with the window (owner's answer 13).
"""
from __future__ import annotations

import json
import uuid
from typing import Optional

from PyQt6.QtCore import QTimer, QUrl
from PyQt6.QtWebChannel import QWebChannel
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QSplitter

__all__ = ["AssistantPanelController"]


class AssistantPanelController:
    """Owns the panel's view, page and channel, and opens and closes it."""

    #: First-open split, app view : panel, as the pane's default. At the
    #: 1130x689 reference window that leaves the app view about 678 px.
    DEFAULT_SPLIT_PERCENT = (60, 40)
    MIN_PANEL_WIDTH = 300
    #: How long the main view's page has to say it is opening the review
    #: dialog before the press falls back to navigating (#1077). A ready
    #: page answers as soon as the event arrives, before it loads anything.
    REVIEW_ANSWER_MS = 1500
    REVIEW_PAGE = 'assistant_proposals.html'

    def __init__(self, window, panel_bridge, slot, splitter: QSplitter):
        self.window = window
        self.bridge = panel_bridge
        self._slot = slot
        self._splitter = splitter
        self._torn_down = False
        self._loaded = False
        #: The open review request (#1077): its id, and whether the page has
        #: said yes. A later "no" for the same id (the dialog's files failed
        #: to load) still falls back to the page.
        self._review_request: Optional[str] = None
        self._review_accepted = False
        self.view = QWebEngineView()
        self.view.setMinimumWidth(self.MIN_PANEL_WIDTH)
        self.page = QWebEnginePage(self.view)
        self.view.setPage(self.page)
        settings = self.page.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        self.channel = QWebChannel(self.page)
        self.channel.registerObject('assistant', panel_bridge)
        self.page.setWebChannel(self.channel)
        # #1092: the panel's page loading again takes its recording with it.
        release = getattr(panel_bridge, 'release_microphone', None)
        if release is not None:
            self.page.loadStarted.connect(lambda: release())
        panel_bridge._controller = self
        slot.add_page('assistant', self.view, 'WIMI',
                      opener=self.open_panel, closer=self.close_panel)
        self.view.hide()

    # -- the page ------------------------------------------------------------

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        path = self.window.web_dir / 'html' / 'assistant.html'
        self.page.load(QUrl.fromLocalFile(str(path)))

    # -- open / close --------------------------------------------------------

    def is_open(self) -> bool:
        return not self.view.isHidden()

    def open_panel(self) -> dict:
        if self._torn_down:
            return self.get_status()
        self._ensure_loaded()
        slot_was_hidden = self._slot.isHidden()
        self.view.show()
        if slot_was_hidden:
            total = sum(self._splitter.sizes()) or self._splitter.width()
            if total > 0:
                app = total * self.DEFAULT_SPLIT_PERCENT[0] // 100
                self._splitter.setSizes([app, total - app])
        self._sync_action()
        return self.get_status()

    def receive_selection(self, selected_text: str) -> dict:
        """*Send selection to WIMI* in the question-bank pane (#1024):
        the text waits in the message box, unsent, and the panel takes the
        pane's place in the slot as its own button would."""
        if self._torn_down or not self.bridge.offer_quote(selected_text):
            return self.get_status()
        status = self.open_panel()
        self.view.setFocus()
        return status

    def close_panel(self) -> dict:
        if not self.view.isHidden():
            self.view.hide()
        self._sync_action()
        return self.get_status()

    def toggle(self) -> dict:
        return self.close_panel() if self.is_open() else self.open_panel()

    def _sync_action(self) -> None:
        action = getattr(self.window, 'assistant_panel_action', None)
        if action is not None:
            action.setChecked(self.is_open())

    def open_review_list(self, proposal_ids=None) -> dict:
        """The panel's "Assistant changes" press (#1077, owner 2026-11-21):
        a dialog with the proposals over whatever page the main view shows.

        Since #1117 Wave 2 WIMI also opens it by itself for an assistant's
        removal, which asks first (decision 6): ``proposal_ids`` names the
        removal, the event carries them, and the dialog shows just those
        cards. That is WIMI's own act on the student's behalf, not a screen
        command: no tool can name what the dialog shows or open it for
        anything but a removal it has just been asked to make.

        The main bridge's ``assistantEvent`` carries
        ``{"kind": "review_dialog", "request_id": ...}`` to the page, whose
        ``ai_screen.js`` answers through ``answerReviewDialog``. A page that
        says no (still loading, the profile picker, or the proposals page
        itself), or says nothing within :data:`REVIEW_ANSWER_MS`, gets the
        old behaviour: the main view goes to the Assistant changes page,
        through the window's own navigation, so the usual leave-page check
        applies if a form there has unsaved work. Only this press and a
        removal that asks first emit the event; no screen command can."""
        bridge = getattr(self.window, 'db_bridge', None)
        signal = getattr(bridge, 'assistantEvent', None)
        if signal is None:
            self._navigate_to_review()
            return self.get_status()
        request_id = uuid.uuid4().hex
        self._review_request, self._review_accepted = request_id, False
        event = {"kind": "review_dialog", "request_id": request_id}
        if proposal_ids:
            event["proposal_ids"] = [int(i) for i in proposal_ids]
        signal.emit(json.dumps(event))
        QTimer.singleShot(self.REVIEW_ANSWER_MS, lambda: self._review_timed_out(request_id))
        return dict(self.get_status(), review_request=request_id)

    def review_answered(self, request_id: str, opened: bool) -> bool:
        """The page's answer to :meth:`open_review_list`. Returns whether it
        was for the request still open."""
        if not request_id or request_id != self._review_request:
            return False
        if opened:
            self._review_accepted = True
            return True
        self._review_request = None
        self._navigate_to_review()
        return True

    def _review_timed_out(self, request_id: str) -> None:
        if request_id == self._review_request and not self._review_accepted:
            self._review_request = None
            self._navigate_to_review()

    def _navigate_to_review(self) -> None:
        self.window.load_page(self.REVIEW_PAGE)

    #: Where the panel's step-limit notice sends the student (#1095):
    #: Settings, the WIMI panel, with the step-limit field focused.
    SETTINGS_PAGE = 'settings.html'
    STEP_LIMIT_FIELD = 'assistant_step_limit'
    #: The plan section of Settings, WIMI (#1193 Wave 2).
    PLAN_SECTION = 'assistant_plan'

    def open_plan_setting(self) -> dict:
        """The press under a plan's setup message (#1193 Wave 2): Settings,
        the WIMI panel, at the plan section, by the window's own navigation
        as for the step limit."""
        page_path = self.window.web_dir / 'html' / self.SETTINGS_PAGE
        url = QUrl.fromLocalFile(str(page_path))
        url.setQuery('focus=' + self.PLAN_SECTION)
        url.setFragment('assistant')
        self.window.web_view.setUrl(url)
        return dict(self.get_status(), opened=url.toString())

    def open_step_limit_setting(self) -> dict:
        """The step-limit notice's "Change the number of steps" press
        (#1095, owner 2026-11-22): the main view goes to Settings, the WIMI
        panel, at the field. Through the window's own navigation, like the
        Settings menu item, so a form with unsaved work there asks before it
        is left; no screen command can reach this."""
        page_path = self.window.web_dir / 'html' / self.SETTINGS_PAGE
        url = QUrl.fromLocalFile(str(page_path))
        url.setQuery('focus=' + self.STEP_LIMIT_FIELD)
        url.setFragment('assistant')
        self.window.web_view.setUrl(url)
        return dict(self.get_status(), opened=url.toString())

    def get_status(self) -> dict:
        sizes = self._splitter.sizes() if self._splitter is not None else []
        return {
            'open': self.is_open(),
            'loaded': self._loaded,
            'app_view_width': self.window.web_view.width(),
            'panel_width': self.view.width() if self.is_open() else 0,
            'window_width': self.window.width(),
            'window_height': self.window.height(),
            'splitter_sizes': list(sizes),
            'side_slot': self._slot.current(),
        }

    # -- teardown ------------------------------------------------------------

    def teardown(self) -> None:
        """Page before profile (#153), then drop the conversation. Safe to
        call more than once."""
        if self._torn_down:
            return
        self._torn_down = True
        try:
            self.bridge.shutdown()
        finally:
            page: Optional[QWebEnginePage] = self.view.page()
            self.view.setPage(None)
            if page is not None:
                page.deleteLater()
            self.page = None
