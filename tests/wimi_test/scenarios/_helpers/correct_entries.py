"""The entry form's new-session controls (#831 Wave 2), by real input.

Every press goes through CDP's ``Input`` domain (``real_click``,
``real_type``, ``entry_header.press``), because ``el.click()`` and a
synthetic event pass against a control a student cannot reach (#304, #114).
"""
from __future__ import annotations

import json

from wimi_test.page import WimiPage

from _helpers.w114_form_ready import centre_of, poll, real_click, real_type


def pick_primary_subject(page: WimiPage, name: str, subject_id: int) -> None:
    """Click the primary search, type, and click the subject's option."""
    real_click(page, centre_of(page, "#primary-subject-search"))
    real_type(page, name)
    option = f"#primary-subject-dropdown [data-id='{subject_id}']"
    assert poll(page, f"!!document.querySelector({json.dumps(option)})",
                timeout_ms=10000), f"the option for {name!r} never appeared"
    real_click(page, centre_of(page, option))
    assert poll(page, "EntryState.formData.primarySubjects.length > 0",
                timeout_ms=5000), f"choosing {name!r} picked nothing"


STATE = ("JSON.stringify({index: EntryState.currentEntryIndex,"
         " entries: (EntryState.entries || []).length,"
         " dirty: EntryState.isDirty === true,"
         " navigating: EntryState.isNavigating === true,"
         " busy: EntryState.gotItRightBusy === true,"
         " subjects: EntryState.formData.primarySubjects.length,"
         " active: document.activeElement && document.activeElement.id})")


def state(page: WimiPage) -> dict:
    return json.loads(page.eval_js(STATE))


def wait_entries(page: WimiPage, count: int, *, timeout_ms: int = 15000) -> dict:
    """Wait for the form to have ``count`` entries and be on the open slot."""
    assert poll(page, f"(EntryState.entries || []).length === {count}"
                      f" && EntryState.currentEntryIndex === {count}"
                      " && !EntryState.isNavigating && !EntryState.gotItRightBusy",
                timeout_ms=timeout_ms), f"the form never reached {count} entries: {state(page)}"
    page.wait_for_timeout(150)
    return state(page)


def dot_name(page: WimiPage, index: int) -> str:
    return page.eval_js(
        f"document.querySelector('[data-testid=\"entry-form-nav-dot-{index}\"]')"
        "?.getAttribute('aria-label') || ''")


PAINTED = ("(el => !!el && el.getClientRects().length > 0"
           " && getComputedStyle(el).visibility !== 'hidden')")


def painted(page: WimiPage, selector: str) -> bool:
    """Drawn: the element has a box. Not the `hidden` attribute, which a
    class's own `display` rule overrides (#778's trap, and #1069's: Edit
    Session's totals row carried `hidden` and was drawn anyway)."""
    return page.eval_js(f"{PAINTED}(document.querySelector({json.dumps(selector)}))") is True


_IN_COLLAPSED_MORE = (
    "(el => !!el && !!window.EntryMoreMenu && EntryMoreMenu.isCompact()"
    " && !!document.getElementById('entry-header-actions')"
    " && document.getElementById('entry-header-actions').contains(el))")


def shown(page: WimiPage, testid: str) -> bool:
    """Drawn, by test id: see painted().

    Below 1280 wide or 800 high, entry.css folds the header's actions
    (+ Add Entries, Finish session, Quick note, Open question bank) behind
    More (#1029), so none of them has a box until the menu is open. At
    machine B's real 1130x689 that made a control the session offers read as
    absent, and one it does not offer read as absent for the wrong reason.
    So a control inside the collapsed menu is judged with the menu open,
    which is what a student sees after pressing More, and the menu is closed
    again before returning.
    """
    selector = f'[data-testid="{testid}"]'
    q = f"document.querySelector({json.dumps(selector)})"
    if page.eval_js(f"{_IN_COLLAPSED_MORE}({q})") is not True:
        return painted(page, selector)
    page.eval_js("EntryMoreMenu.open('first')")
    try:
        assert poll(page, "EntryMoreMenu.isOpen()", timeout_ms=3000), "More did not open"
        return painted(page, selector)
    finally:
        page.eval_js("EntryMoreMenu.close(false)")
