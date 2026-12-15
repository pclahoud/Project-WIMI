"""#1117 Wave 4: a preference an assistant changed
(``settings.update_preferences``) carries "Entered by the AI assistant"
beside its control in Settings, with real presses.

* The bubble carries **no** ``data-field``: the page's flat save reads every
  ``[data-field]``, and a bubble posting a key would be an unknown key.
* **An edit clears it:** the student ticks the weekend box the assistant
  changed; that bubble goes and the store's mark is cleared, while the other
  preference's bubble stays -- nothing is cleared by looking.
* **Undo works:** the default view's Undo puts the student's value back in
  the database and in the control.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import apply_now
from _helpers.screen_driving import press
from _helpers.w114_form_ready import poll


def _bubble(field: str) -> str:
    return f'.assistant-mark[data-mark-key="settings-pref-mark-{field}"]'


def _pref(db, field: str):
    return getattr(db.get_preferences(), field)


@pytest.mark.slow
@pytest.mark.regression
def test_a_preference_bubble_clears_on_edit_and_undoes(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    before = _pref(db, "calendar_default_view")
    assert before == "week" and _pref(db, "show_weekend_in_calendar") in (True, 1)
    apply_now(db, "settings.update_preferences", {"calendar_default_view": "month"})
    apply_now(db, "settings.update_preferences", {"show_weekend_in_calendar": False})

    wimi_page.goto("settings")
    assert poll(wimi_page, "document.querySelectorAll('[data-page-gated][inert]').length === 0")
    press(wimi_page, '.settings-nav-item[data-panel="calendar"]')
    assert poll(wimi_page, f"!!document.querySelector('{_bubble('calendar_default_view')}')"
                           f" && !!document.querySelector('{_bubble('show_weekend_in_calendar')}')"), \
        wimi_page.eval_js("Array.from(document.querySelectorAll('.assistant-mark'))"
                          ".map(b => b.dataset.markKey)")
    assert wimi_page.eval_js(
        "document.querySelectorAll('.assistant-mark[data-field], .assistant-mark [data-field]')"
        ".length") == 0, "a bubble carries data-field, so the flat save would post it"

    # The student ticks the weekend box back on: a real press on the control.
    press(wimi_page, "#show_weekend_in_calendar")
    assert poll(wimi_page, f"!document.querySelector('{_bubble('show_weekend_in_calendar')}')"
                           f" && !!document.querySelector('{_bubble('calendar_default_view')}')"), \
        "the student's edit left its bubble up, or took the other one"
    waited = 0
    while any(m["field"] == "show_weekend_in_calendar"
              for m in db.get_assistant_marks("preferences", [0])) and waited < 10000:
        wimi_page.wait_for_timeout(200)
        waited += 200
    assert [m["field"] for m in db.get_assistant_marks("preferences", [0])] == [
        "calendar_default_view"]

    # Undo is refused while that edit is unsaved; save it, then Undo.
    press(wimi_page, f"{_bubble('calendar_default_view')} [data-testid=assistant-mark-undo]")
    assert poll(wimi_page, f"document.querySelector('{_bubble('calendar_default_view')}"
                           " [data-testid=assistant-mark-status]').textContent"
                           ".startsWith('Save or cancel your own changes first')")
    assert _pref(db, "calendar_default_view") == "month"
    press(wimi_page, "#saveBtn")
    assert poll(wimi_page, "settingsPage.isDirty === false")
    press(wimi_page, f"{_bubble('calendar_default_view')} [data-testid=assistant-mark-undo]")
    waited = 0
    while _pref(db, "calendar_default_view") != "week" and waited < 10000:
        wimi_page.wait_for_timeout(200)
        waited += 200
    assert _pref(db, "calendar_default_view") == "week"
    assert poll(wimi_page, "document.getElementById('calendar_default_view').value === 'week'"
                           f" && !document.querySelector('{_bubble('calendar_default_view')}')")
