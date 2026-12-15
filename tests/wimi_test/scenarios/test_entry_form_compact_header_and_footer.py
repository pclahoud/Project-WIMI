"""#1029: the entry form's header and footer are one slim row each when the
form is narrow (the question bank pane open) or the window short.

Measured on master dfd11fe8 before the change, timed session, bank button
showing (header / footer, px):

    1400x900   88 / 94     the full header, one row
    1130x689  113 / 94     the full header wraps below 1260 px wide
     600x689  173 / 170    the 768px rule stacked both, the pane's usual case

After it, 43 / 47 at both of the last two. This pins the shape rather than
the pixels: each bar is one row (every visible control's vertical centre
inside every other's box) and under 56 px, at a NARROW viewport and at a
SHORT one, the two halves of the owner's trigger. The wide viewport is the
positive control -- the full header still shows + Add Entries in its row and
no More -- so a stylesheet that compacted everything, or nothing, fails.

The save status keeps its voice: only the icon is painted, but the words stay
in the accessibility tree (clipped, never display:none, #127) inside a
role="status" region. The control for that read is the same query with the
words display:none, which must NOT find them; without it, a tree read that
could not see the text at all would pass.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers import a11y
from _helpers.entry_header import is_compact, seed_session, set_viewport
from _helpers.page_gate import ax_mentions, ax_snapshot, enable_accessibility
from _helpers.w114_form_ready import wait_for_form_ready

MAX_BAR_PX = 56

LAYOUT = """(() => {
  const vis = el => { if (!el) return false; const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const box = el => { const r = el.getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, mid: r.top + r.height / 2}; };
  const oneRow = sels => {
    const boxes = sels.map(s => document.querySelector(s)).filter(vis).map(box);
    return {count: boxes.length,
            ok: boxes.every(a => boxes.every(b => a.mid >= b.top && a.mid <= b.bottom))};
  };
  const h = s => Math.round(document.querySelector(s).getBoundingClientRect().height);
  return JSON.stringify({
    header: h('.entry-header'), footer: h('.entry-footer'),
    headerRow: oneRow(['#btn-back', '#session-name', '#entry-counter', '#session-timer',
                       '#auto-save-indicator', '#btn-entry-more', '#btn-add-entries']),
    footerRow: oneRow(['#draft-indicator', '#btn-save-draft', '#btn-save-next']),
    moreShown: vis(document.getElementById('btn-entry-more')),
    addShown: vis(document.getElementById('btn-add-entries')),
    timerShown: vis(document.getElementById('session-timer')),
    saveWords: vis(document.querySelector('#auto-save-indicator .auto-save-text'))
      && document.querySelector('#auto-save-indicator .auto-save-text').getBoundingClientRect().width > 2,
    draftShort: vis(document.querySelector('#draft-indicator .draft-text-short')),
  });
})()"""


def _layout(page: WimiPage) -> dict:
    return json.loads(page.eval_js(LAYOUT))


@pytest.mark.slow
@pytest.mark.regression
def test_the_header_and_footer_are_one_slim_row_when_narrow_or_short(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    session_id = seed_session(wimi_session.user.db, name="W1029 Compact",
                              answers=[], slots=4, duration_minutes=30)
    wimi_page.goto("entry-form", query={"session_id": session_id})
    wait_for_form_ready(wimi_page)
    # Start the entry: since #1149 an untouched empty slot shows no Draft
    # badge, and the footer row below measures the badge beside the buttons.
    wimi_page.eval_js("document.getElementById('question-id').focus()")
    wimi_page.tab.Input.insertText(text="W1029")
    assert wimi_page.eval_js(
        "!document.getElementById('draft-indicator').classList.contains('hidden')"), (
        "arrange is void: the started entry shows no Draft badge to measure")

    # ---- Positive control: the full layout on a wide, tall window ---------
    set_viewport(wimi_page, 1400, 900)
    wide = _layout(wimi_page)
    assert not is_compact(wimi_page), wide
    assert wide["addShown"] and not wide["moreShown"], (
        f"1400x900 must keep the full header with + Add Entries in it: {wide}")
    assert wide["saveWords"], f"the full header paints the save status's words: {wide}"
    assert wide["header"] > MAX_BAR_PX, (
        f"the full header measured {wide['header']} px; if it is now under "
        f"{MAX_BAR_PX} this test cannot tell compact from full: {wide}")
    assert wide["timerShown"], "arrange is void: the timed session drew no timer"

    # ---- Narrow (the pane open) and short (a scaled laptop) ---------------
    for viewport in [(600, 900), (1400, 700)]:
        set_viewport(wimi_page, *viewport)
        got = _layout(wimi_page)
        where = f"at {viewport[0]}x{viewport[1]}: {got}"
        assert is_compact(wimi_page), f"#1029: not compact {where}"
        assert got["moreShown"] and not got["addShown"], (
            f"#1029: + Add Entries must be under More {where}")
        assert got["header"] <= MAX_BAR_PX and got["footer"] <= MAX_BAR_PX, (
            f"#1029: a bar is taller than {MAX_BAR_PX} px {where}")
        # Back, name, counter, timer, the save icon and More, all on one line.
        assert got["headerRow"]["count"] == 6 and got["headerRow"]["ok"], (
            f"#1029: the header is not one row {where}")
        # The draft notice and the two buttons, side by side.
        assert got["footerRow"]["count"] == 3 and got["footerRow"]["ok"], (
            f"#1029: the footer is not one row {where}")
        assert got["draftShort"], f"#1029: the draft notice is not shortened {where}"
        assert not got["saveWords"], f"#1029: the save status's words are painted {where}"

    # ---- The status is still heard ------------------------------------------
    marker = "Saved at 9:41 AM test"
    wimi_page.eval_js(
        "document.querySelector('#auto-save-indicator .auto-save-text').textContent = %s"
        % json.dumps(marker))
    a11y.enable(wimi_page)
    node = a11y.ax_node(wimi_page, "#auto-save-indicator")
    assert node["role"] == "status", (
        f"#1029: the save status is not a live region: {a11y.describe(node)}")
    enable_accessibility(wimi_page)
    assert ax_mentions(ax_snapshot(wimi_page), marker), (
        "#1029: in the compact header the save status's words are not in the "
        "accessibility tree, so a reader cannot hear them")
    # Control: the same words taken out with display:none are NOT found, so
    # the read above could have failed.
    wimi_page.eval_js(
        "document.querySelector('#auto-save-indicator .auto-save-text').style.display = 'none'")
    assert not ax_mentions(ax_snapshot(wimi_page), marker), (
        "the control did not fail: the tree read cannot tell present from absent")
    wimi_page.eval_js(
        "document.querySelector('#auto-save-indicator .auto-save-text').style.display = ''")
