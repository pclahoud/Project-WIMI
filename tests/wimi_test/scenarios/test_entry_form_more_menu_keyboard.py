"""#1029: the compact header's More menu works from the keyboard alone.

The menu-button contract, driven by real key presses through CDP (never
``el.click()``, which works on a control nobody can reach):

- Tab reaches More, and it says it has a menu and whether it is open;
- Enter opens it with focus on the first item; the arrows move and wrap,
  Home and End jump; Escape closes it and puts focus back on More;
- ArrowDown on More opens it too; Enter on an item does what the item does,
  and the dialog it opens (Quick note) returns focus to More when it closes,
  because the item it was opened from is no longer on screen.

The positive control is the wide window: there More is not drawn and the
container is a plain row with no menu role, so a page that made everything a
menu, or nothing, fails here.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers import a11y
from _helpers.entry_header import active, press, seed_session, set_viewport
from _helpers.quick_note import wait_dialog_closed, wait_dialog_open
from _helpers.w114_form_ready import poll, wait_for_form_ready

STATE = """JSON.stringify({
  expanded: document.getElementById('btn-entry-more').getAttribute('aria-expanded'),
  open: EntryMoreMenu.isOpen(),
  role: document.getElementById('entry-header-actions').getAttribute('role'),
  items: [...document.querySelectorAll('#entry-header-actions button')]
    .filter(b => !b.hidden).map(b => b.getAttribute('data-testid')),
})"""


def _state(page: WimiPage) -> dict:
    return json.loads(page.eval_js(STATE))


@pytest.mark.slow
@pytest.mark.regression
def test_more_opens_moves_and_closes_by_keyboard(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    session_id = seed_session(wimi_session.user.db, name="W1029 Menu", answers=["A"], slots=2)
    wimi_page.goto("entry-form", query={"session_id": session_id})
    wait_for_form_ready(wimi_page)

    # ---- Positive control: no menu on a wide window -----------------------
    set_viewport(wimi_page, 1400, 900)
    wide = _state(wimi_page)
    assert wide["role"] is None, f"the full header's row must not be a menu: {wide}"
    assert a11y.rect(wimi_page, "#btn-entry-more")["w"] == 0, "More is drawn on a wide window"

    set_viewport(wimi_page, 600, 689)
    closed = _state(wimi_page)
    assert closed["role"] == "menu" and closed["expanded"] == "false", closed
    items = closed["items"]
    assert items[:2] == ["entry-form-add-entries-button", "entry-form-quick-note-button"], items

    # ---- Tab reaches More -------------------------------------------------
    a11y.start_tab_walk(wimi_page)
    more = a11y.walk_to(wimi_page, lambda s: s.get("testid") == "entry-form-more-button",
                        presses=12)
    assert more is not None, "#1029: Tab never reached More"
    a11y.enable(wimi_page)
    node = a11y.ax_node(wimi_page, "#btn-entry-more")
    assert node["name"] == "More", a11y.describe(node)

    # ---- Enter opens on the first item; arrows move and wrap --------------
    press(wimi_page, "Enter", settle_ms=150)
    opened = _state(wimi_page)
    assert opened["open"] and opened["expanded"] == "true", opened
    assert active(wimi_page)["testid"] == items[0], active(wimi_page)
    node = a11y.ax_node(wimi_page, "#btn-quick-note")
    assert node["role"] == "menuitem", a11y.describe(node)

    press(wimi_page, "ArrowDown")
    assert active(wimi_page)["testid"] == items[1]
    press(wimi_page, "End")
    assert active(wimi_page)["testid"] == items[-1]
    press(wimi_page, "ArrowDown")
    assert active(wimi_page)["testid"] == items[0], "ArrowDown on the last item must wrap"
    press(wimi_page, "ArrowUp")
    assert active(wimi_page)["testid"] == items[-1], "ArrowUp on the first item must wrap"
    press(wimi_page, "Home")
    assert active(wimi_page)["testid"] == items[0]

    # ---- Escape closes and returns focus to More --------------------------
    press(wimi_page, "Escape", settle_ms=150)
    after = _state(wimi_page)
    assert not after["open"] and after["expanded"] == "false", after
    assert active(wimi_page)["testid"] == "entry-form-more-button", active(wimi_page)

    # ---- ArrowDown opens it; Enter on Quick note opens the dialog ---------
    press(wimi_page, "ArrowDown", settle_ms=150)
    assert _state(wimi_page)["open"], "ArrowDown on More did not open the menu"
    press(wimi_page, "ArrowDown")
    assert active(wimi_page)["testid"] == "entry-form-quick-note-button"
    press(wimi_page, "Enter", settle_ms=300)
    wait_dialog_open(wimi_page)
    assert not _state(wimi_page)["open"], "choosing an item left the menu open"
    press(wimi_page, "Escape", settle_ms=300)
    wait_dialog_closed(wimi_page)
    assert poll(wimi_page, "document.activeElement && document.activeElement.id === 'btn-entry-more'",
                timeout_ms=3000), (
        f"#1029: closing Quick note left focus at {active(wimi_page)}, not on More")
