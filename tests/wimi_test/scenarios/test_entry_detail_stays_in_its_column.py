"""Regression: the entry detail page keeps to one column at 1130x689.

The owner's screenshot (2026-11-28): on a correct entry whose notes carry
subjects named in whole sentences, the Question Notes card ran past the
window's right edge while every other card stopped at the column. The
cause was ``.attachments-notes-section``'s ``1fr 1fr`` grid: a grid track's
automatic minimum is its content's min-content width, and the notes' tab
row was ``white-space: nowrap``, so one long subject tab widened the track
(1,798 px in an 852 px column, measured) and squeezed Attachments to a
sliver whose heading broke as "ATTACHMENTS (" / "0 )". The correct answer
card also stopped halfway across, the empty half of a two-track grid.

Asserted at the project's reference viewport (1130x689):

* nothing inside the main column ends past the viewport's right edge, and
  the document does not scroll sideways;
* every section starts at the column's left edge and is the column's width,
  the lone Correct answer card included;
* the Attachments heading is on one line.

The positive control is the seed itself: the notes tab with the longest
subject name must be on the page, or the overflow had nothing to cause it.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from _helpers.w114_form_ready import poll
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

VIEWPORT_W, VIEWPORT_H = 1130, 689

LONG = ("Knows common screening tests for conditions amenable to prevention or "
        "detection in an asymptomatic patient or population.")
LONGER = ("renal (eg, Wilms tumor/nephroblastoma, renal cell carcinoma, renal "
          "tumors of childhood and their associated syndromes)")


def _seed(db) -> int:
    exam = db.create_exam_context(exam_name="Column Exam", exam_description="layout")

    def mk(name, parent=None, level="System"):
        return db.create_subject_node(exam_context=exam.exam_name, name=name,
                                      level_type=level, parent_id=parent)

    root = mk("Patient Care: Management")
    shown = mk(LONG, root.id, "Topic")
    other = mk(LONGER, root.id, "Topic")
    nephrotic = mk("nephrotic syndrome", root.id, "Topic")
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=1, total_incorrect=0,
        session_name="Column session", date_encountered=date.today(),
        totals_source="logged")
    entry = db.create_question_entry(
        session.id, "", "Quarterly abdominal ultrasound",
        reflection="<p>Guessed it.</p>", explanation="<p>WAGR syndrome.</p>",
        primary_subject_ids=[shown.id], is_correct=True)
    for subject_ids in ([shown.id], [shown.id], [other.id], [nephrotic.id], None):
        db.add_entry_note(entry.id, "<p>A note on this question.</p>",
                          linked_subject_ids=subject_ids)
    db.conn.commit()
    return entry.id


MEASURE = """JSON.stringify((() => {
  const vw = document.documentElement.clientWidth;
  const main = document.getElementById('main-content');
  const shown = el => el.getClientRects().length > 0;
  const past = [...main.querySelectorAll('*')].filter(shown)
    .filter(el => el.getBoundingClientRect().right > vw + 0.5)
    .map(el => String(el.className || el.tagName));
  const column = main.getBoundingClientRect();
  const pad = parseFloat(getComputedStyle(main).paddingLeft);
  const left = column.left + pad, width = column.width - 2 * pad;
  const blocks = [...main.querySelectorAll(
      ':scope > section, .notes-panel, .attachments-panel, .answer-card')]
    .filter(shown)
    .map(el => ({name: String(el.className),
                 left: el.getBoundingClientRect().left,
                 width: el.getBoundingClientRect().width}));
  const heading = document.querySelector('.attachments-panel .section-title');
  const range = document.createRange();
  range.selectNodeContents(heading);
  // The label and its smaller count share a baseline, not a top, so a
  // second line is a box starting at least a line's height below the first.
  const lineHeight = parseFloat(getComputedStyle(heading).fontSize);
  const lines = [];
  [...range.getClientRects()].filter(r => r.width > 0)
    .map(r => r.top).sort((a, b) => a - b)
    .forEach(t => { if (!lines.length || t - lines[lines.length - 1] > 0.8 * lineHeight) lines.push(t); });
  return {vw, scrollWidth: document.documentElement.scrollWidth, past,
          left, width, blocks, headingLines: lines.length,
          headingText: heading.textContent.replace(/\\s+/g, ' ').trim()};
})())"""


@pytest.mark.slow
@pytest.mark.regression
def test_the_entry_detail_page_keeps_to_one_column(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    entry_id = _seed(wimi_session.user.db)
    wimi_page.goto("entry-detail", query={"id": entry_id})
    wimi_page.tab._tab.Emulation.setDeviceMetricsOverride(
        width=VIEWPORT_W, height=VIEWPORT_H, deviceScaleFactor=0, mobile=False)
    assert poll(wimi_page, "document.getElementById('main-content').style.display !== 'none'"
                           " && document.querySelectorAll('.notes-tab').length === 4",
                timeout_ms=20000), "the entry's notes never drew their four tabs"
    # Positive control: the long subject's tab is there to cause the overflow.
    assert wimi_page.eval_js(
        "[...document.querySelectorAll('.notes-tab')].some(t => t.textContent.includes(%s))"
        % json.dumps(LONGER[:40])), "the long subject's tab is missing"
    wimi_page.wait_for_timeout(300)

    got = json.loads(wimi_page.eval_js(MEASURE))

    assert got["past"] == [], (
        f"these end past the {got['vw']} px viewport: {got['past'][:6]}")
    assert got["scrollWidth"] <= got["vw"], (
        f"the page scrolls sideways: {got['scrollWidth']} px wide in {got['vw']}")
    assert len(got["blocks"]) >= 6, f"measured too few sections: {got['blocks']}"
    off = [b for b in got["blocks"]
           if abs(b["left"] - got["left"]) > 1 or abs(b["width"] - got["width"]) > 1]
    assert off == [], (
        f"not the column's left edge ({got['left']:.0f}) and width "
        f"({got['width']:.0f}): {off}")
    assert got["headingText"] == "Attachments (0)", got["headingText"]
    assert got["headingLines"] == 1, (
        f"the Attachments heading takes {got['headingLines']} lines")
