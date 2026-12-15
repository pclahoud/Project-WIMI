"""Bridge surface for the assistant's screen control (#984 Wave 5).

The page half of :mod:`app.screen_driver`. ``ai_screen.js`` answers every
screen command through :meth:`reportScreenResult`; a page an assistant
opened asks for what it was opened with through :meth:`takeScreenArrival`.

**#1117 Wave 3 retired the form-review slots** ``getProposalPrefill``,
``recordProposalSavedInForm`` and ``prepareProposalReview``: an assistant's
entry or note is now made at once (Wave 2), so nothing waits for a form to
fill in. Only the entry form, Quick note and the review list's "Open in ..."
buttons called them, and those callers went in the same change. The
assistant now moves the screen to the entry it made
(``open_entry_in_form``), which needs no slot of its own.

None of these slots saves anything. Without a driver (a bridge built
without a window) they answer ``screen control not available``.
"""
import json

from PyQt6.QtCore import pyqtSlot

from app.bridge_test_instrumentation import instrumented_slot
from ..bridge_helpers import serialize_response


class ScreenBridgeMixin:
    """Bridge mixin for screen control. Composed into DatabaseBridge."""

    def _get_screen_driver(self):
        return getattr(self, '_screen_driver', None)

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def reportScreenResult(self, result_json: str) -> str:
        """``ai_screen.js``'s answer to a screen command:
        ``{"command_id", "ok", "code", "message", ...}``."""
        from app.screen_driver import NOT_AVAILABLE
        driver = self._get_screen_driver()
        if driver is None:
            return serialize_response(False, error=NOT_AVAILABLE)
        try:
            result = json.loads(result_json or '{}')
        except ValueError:
            return serialize_response(False, error='Not a screen result.')
        command_id = result.pop('command_id', None)
        return serialize_response(True, data={
            'waiting': driver.resolve(command_id, result)})

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def takeScreenArrival(self, token: str) -> str:
        """What this page was opened with, once. An expired, used or
        unknown token is ``success=false``; the page then simply shows
        itself as it would have anyway."""
        from app.screen_driver import NOT_AVAILABLE
        driver = self._get_screen_driver()
        if driver is None:
            return serialize_response(False, error=NOT_AVAILABLE)
        arrival = driver.take_token(token)
        if arrival is None:
            return serialize_response(
                False, error='This link from the assistant has expired or '
                             'was already used.')
        return serialize_response(True, data=arrival)
