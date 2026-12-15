"""WIMI browser pane bridge operations.

The embedded browser pane is a second ``QWebEngineView`` in the right
half of the main splitter, so a question bank can sit beside the entry
form without alt-tabbing. Two groups of slots:

*Shortcuts* — ``getPaneSources``, ``recordPaneSourceOpened`` and
``setPaneDesktopSite`` read and write the per-source facts the pane
needs. A source earns a shortcut button by having a web address, which
is why the same call serves both the pane's button row and the settings
panel that fills those addresses in.

*Pane control* — ``openBrowserPane``, ``closeBrowserPane`` and
``getBrowserPaneStatus`` delegate to the controller attached by
``MainWindow._setup_browser_pane`` after the web channel exists. Each
degrades to ``success=false, error='browser pane not available'`` when
no controller is attached, because the pane is optional: a page must be
able to ask without knowing whether the feature is present, and a
missing pane is a normal state rather than an error to surface.
"""
from PyQt6.QtCore import pyqtSlot

from app.bridge_test_instrumentation import instrumented_slot

from ..bridge_helpers import serialize_response


class BrowserPaneBridgeMixin:
    """Bridge mixin for the embedded browser pane. Composed into DatabaseBridge."""

    # ------------------------------------------------------------------
    # Question bank shortcuts
    # ------------------------------------------------------------------

    @pyqtSlot(result=str)
    @instrumented_slot
    def getPaneSources(self) -> str:
        """Question sources the pane offers as shortcut buttons.

        A source earns a button by having a web address, so this is also
        what the settings panel renders: sources with an address get a
        control, sources without get an invitation to add one.

        Returns:
            JSON response with a list of
            ``{id, source_name, url, desktop_site, last_opened_at,
            link_order, is_session_source}``, most-recently-opened first.
            Every bank: this slot names no session, so the last two are
            None and False (#991).
        """
        if not self.user_db:
            return serialize_response(False, error='No user database loaded')
        try:
            return serialize_response(True, data=self.user_db.get_pane_sources())
        except Exception as e:
            self._log_error(f'getPaneSources failed: {e}')
            return serialize_response(False, error=f'Failed to read sources: {e}')

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def recordPaneSourceOpened(self, source_id: int) -> str:
        """Record that the pane opened this source, for MRU ordering."""
        if not self.user_db:
            return serialize_response(False, error='No user database loaded')
        try:
            self.user_db.touch_pane_source(source_id)
            return serialize_response(True, data={'source_id': source_id})
        except Exception as e:
            self._log_error(
                f'recordPaneSourceOpened failed: {e}', {'source_id': source_id}
            )
            return serialize_response(False, error=f'Failed to record open: {e}')

    @pyqtSlot(int, bool, result=str)
    @instrumented_slot
    def setPaneDesktopSite(self, source_id: int, enabled: bool) -> str:
        """Whether the pane sends a desktop user-agent for this source.

        Per-source rather than global: one qbank may serve a cramped
        mobile layout to an embedded view while another is fine.
        """
        if not self.user_db:
            return serialize_response(False, error='No user database loaded')
        try:
            self.user_db.set_pane_desktop_site(source_id, enabled)
            return serialize_response(
                True, data={'source_id': source_id, 'desktop_site': bool(enabled)}
            )
        except Exception as e:
            self._log_error(
                f'setPaneDesktopSite failed: {e}', {'source_id': source_id}
            )
            return serialize_response(False, error=f'Failed to save setting: {e}')

    def _get_browser_pane_controller(self):
        return getattr(self, '_browser_pane_controller', None)

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def openBrowserPane(self, url: str) -> str:
        """Show the browser pane and navigate it to ``url``.

        Returns:
            JSON response with the controller's status dict, falling back
            to ``{'open': True, 'url': url}`` if the controller returns
            something that is not a dict.
        """
        controller = self._get_browser_pane_controller()
        if controller is None:
            return serialize_response(False, error='browser pane not available')

        try:
            open_pane = getattr(controller, 'open_pane', None)
            if open_pane is None:
                return serialize_response(
                    False,
                    error='browser pane controller does not support open_pane',
                )
            result = open_pane(url)
            if not isinstance(result, dict):
                result = {'open': True, 'url': url}
            return serialize_response(True, data=result)
        except Exception as e:
            self._log_error(f'openBrowserPane failed: {e}', {'url': url})
            return serialize_response(
                False, error=f'Failed to open browser pane: {e}'
            )

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def setBrowserPaneSession(self, session_id: int) -> str:
        """Tell the pane which session the page is on; 0 means none (#991).

        With a session the pane's buttons are that session's exam's banks,
        and opening the pane opens the session's bank. Every page load
        clears it, so only a page that has a session calls this.
        """
        controller = self._get_browser_pane_controller()
        if controller is None:
            return serialize_response(False, error='browser pane not available')
        try:
            set_session = getattr(controller, 'set_session', None)
            if set_session is None:
                return serialize_response(
                    False,
                    error='browser pane controller does not support set_session',
                )
            set_session(session_id or None)
            return serialize_response(True, data={'session_id': session_id or None})
        except Exception as e:
            self._log_error(
                f'setBrowserPaneSession failed: {e}', {'session_id': session_id})
            return serialize_response(
                False, error=f'Failed to set the pane session: {e}')

    @pyqtSlot(result=str)
    @instrumented_slot
    def closeBrowserPane(self) -> str:
        """Hide the browser pane.

        Returns:
            JSON response with the controller's status dict, falling back
            to ``{'open': False}``.
        """
        controller = self._get_browser_pane_controller()
        if controller is None:
            return serialize_response(False, error='browser pane not available')

        try:
            close_pane = getattr(controller, 'close_pane', None)
            if close_pane is None:
                return serialize_response(
                    False,
                    error='browser pane controller does not support close_pane',
                )
            result = close_pane()
            if not isinstance(result, dict):
                result = {'open': False}
            return serialize_response(True, data=result)
        except Exception as e:
            self._log_error(f'closeBrowserPane failed: {e}')
            return serialize_response(
                False, error=f'Failed to close browser pane: {e}'
            )

    @pyqtSlot(result=str)
    @instrumented_slot
    def getBrowserPaneStatus(self) -> str:
        """Get the browser pane's current state.

        UI code should treat ``success=false`` as "pane not present" and
        simply not render its toggle, rather than reporting an error.

        Returns:
            JSON response with the controller's status dict, e.g.
            ``{'open': bool, 'url': str|null}``.
        """
        controller = self._get_browser_pane_controller()
        if controller is None:
            return serialize_response(False, error='browser pane not available')

        try:
            get_status = getattr(controller, 'get_status', None)
            if get_status is None:
                return serialize_response(
                    False,
                    error='browser pane controller does not support get_status',
                )
            result = get_status()
            if not isinstance(result, dict):
                result = {'open': bool(result)}
            return serialize_response(True, data=result)
        except Exception as e:
            self._log_error(f'getBrowserPaneStatus failed: {e}')
            return serialize_response(
                False, error=f'Failed to get browser pane status: {e}'
            )

    # -- the activity bar, for scenarios (#1102 Wave 3) ----------------------

    #: The bar's buttons a scenario may press, by name.
    _ACTIVITY_BAR_BUTTONS = {
        'allow': 'allow_button', 'dont': 'deny_button', 'stop': 'stop_button',
        'start': 'run_start_button', 'run_dont': 'run_decline_button',
        'run_text': 'run_text_choice',
    }

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def pressActivityBarForTest(self, which: str) -> str:
        """Test mode only: press one of the activity bar's buttons the way
        the student does, and say what the bar shows. The bar is Qt chrome,
        which CDP cannot click, so the press is a real mouse press and
        release at the button's centre, sent only after a hit test finds
        that button there and it is shown and enabled. ``which`` is a key of
        :attr:`_ACTIVITY_BAR_BUTTONS`, or ``'state'`` to press nothing.
        Refused outside test mode."""
        from app import test_mode
        if not test_mode.is_active():
            return serialize_response(
                False, error='pressActivityBarForTest is only available in test mode')
        controller = self._get_browser_pane_controller()
        bar = getattr(controller, 'activity_bar', None)
        if bar is None:
            return serialize_response(False, error='browser pane not available')
        pressed = None
        if which != 'state':
            name = self._ACTIVITY_BAR_BUTTONS.get(str(which))
            button = getattr(bar, name, None) if name else None
            if button is None:
                return serialize_response(False, error=f'No bar button {which!r}.')
            centre = button.rect().center()
            found = bar.childAt(button.mapTo(bar, centre))
            hit = found is not None and (found is button or button.isAncestorOf(found))
            if not (button.isVisible() and button.isEnabled() and hit):
                return serialize_response(
                    False, error=f'The bar button {which!r} cannot be pressed.',
                    data={'visible': button.isVisible(), 'enabled': button.isEnabled(),
                          'hit': hit})
            from PyQt6.QtCore import Qt
            from PyQt6.QtTest import QTest
            QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=centre)
            pressed = which
        outside = getattr(bar, '_outside', None)
        lines = [line['text'] for line in outside.lines()] if outside is not None else []
        return serialize_response(True, data={
            'pressed': pressed, 'visible': bar.isVisible(),
            'prompt_shown': bar.prompt.isVisible(), 'ask_text': bar.ask_label.text(),
            'run_offer_shown': bar.run_offer.isVisible(),
            'run_ask_text': bar.run_ask_label.text(),
            'run_message': bar.run_message.text() if bar.run_message.isVisible() else None,
            'lines': lines,
        })
