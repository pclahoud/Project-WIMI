"""Regression: on the dark themes no button shows the browser's own face (2026-11-27).

Reported on High Contrast: the entry form's Back button was a pale slab with
pale text. Measured on master `d2df6e2e` by sweeping every visible button on
13 pages in High Contrast and Midnight:

* Back (a ``<button class="back-button">``, where every other page's Back is
  a link) had no background of its own, so it painted the browser's
  ``rgb(239, 239, 239)`` face under ``--text-secondary``: 1.34:1 on High
  Contrast, 1.29:1 on Midnight.
* + Add Entries, Quick note, Open question bank and + Add Note carry
  ``btn-outline``, which no stylesheet defined: the same grey face.
* The reflection editor's empty hint kept TinyMCE's fixed dark navy.

Each check reads the RENDERED colours and computes the contrast against the
background actually behind the element, after the theme has settled.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from _helpers.w114_form_ready import poll, wait_for_form_ready
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

THEMES = ("high_contrast", "midnight")

_LIB = r"""
const parse = c => { const m = c.match(/rgba?\(([^)]+)\)/); if (!m) return null;
  const p = m[1].split(',').map(x => parseFloat(x));
  return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1}; };
const behind = el => { for (let n = el; n; n = n.parentElement) {
    const c = parse(getComputedStyle(n).backgroundColor); if (c && c.a > 0.5) return c; }
  return {r: 255, g: 255, b: 255, a: 1}; };
const lum = c => { const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); };
const ratio = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
const uaFace = el => { const c = parse(getComputedStyle(el).backgroundColor);
  return !!c && c.a > 0.5 && Math.round(c.r) === 239 && Math.round(c.g) === 239 && Math.round(c.b) === 239; };
"""

_ENTRY_FORM = "(() => {" + _LIB + r"""
  const out = {};
  for (const id of ['btn-back', 'btn-add-entries', 'btn-quick-note', 'btn-add-note']) {
    const el = document.getElementById(id);
    if (!el || el.getBoundingClientRect().width === 0) { out[id] = null; continue; }
    out[id] = {ua: uaFace(el), ratio: ratio(parse(getComputedStyle(el).color), behind(el))};
  }
  const ed = EntryState.reflectionEditor && EntryState.reflectionEditor.editor;
  if (ed && ed.getBody()) {
    const body = ed.getBody();
    const hint = parse(ed.getWin().getComputedStyle(body, '::before').color);
    const bg = parse(ed.getWin().getComputedStyle(body).backgroundColor);
    out.placeholder = {empty: body.hasAttribute('data-mce-placeholder'), ratio: ratio(hint, bg)};
  }
  return JSON.stringify(out);
})()"""

def _seed(db) -> dict:
    exam = db.create_exam_context(exam_name="Dark Buttons Exam")
    subject = db.create_subject_node(exam.exam_name, "Cardiology", "System")
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=3, total_incorrect=2,
        session_name="Dark buttons", date_encountered=date.today())
    db.create_question_entry(session.id, "a", "b", reflection="<p>r</p>",
                             explanation="<p>e</p>", primary_subject_ids=[subject.id])
    db.conn.commit()
    return {"session": session.id}


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.parametrize("theme", THEMES)
def test_no_button_shows_the_browsers_face_on_a_dark_theme(
    wimi_session: WimiTestSession, wimi_page: WimiPage, theme: str,
) -> None:
    db = wimi_session.user.db
    ids = _seed(db)
    db.update_preferences(theme_name=theme)

    # The empty second slot: a new entry, so the reflection editor shows its hint.
    wimi_page.goto("entry-form", query={"session_id": ids["session"]})
    wait_for_form_ready(wimi_page)
    assert poll(wimi_page, "!!(EntryState.reflectionEditor && EntryState.reflectionEditor.isInitialized)",
                timeout_ms=20000), f"{theme}: the reflection editor never mounted"
    # The theme's colours reach the editor's own document after it mounts.
    assert poll(wimi_page, "!!EntryState.reflectionEditor.editor.getDoc()"
                           ".getElementById('wimi-theme-override')", timeout_ms=8000)
    wimi_page.wait_for_timeout(500)  # let theme transitions settle (#325's lesson)
    got = json.loads(wimi_page.eval_js(_ENTRY_FORM))

    problems = []
    for name in ("btn-back", "btn-add-entries", "btn-quick-note", "btn-add-note"):
        m = got.get(name)
        assert m is not None, f"{theme}: #{name} is not on the page, so nothing was measured"
        if m["ua"]:
            problems.append(f"#{name} paints the browser's grey face")
        if m["ratio"] < 4.5:
            problems.append(f"#{name} text is {m['ratio']:.2f}:1")
    ph = got.get("placeholder")
    assert ph and ph["empty"], f"{theme}: the reflection editor showed no hint to measure: {got}"
    if ph["ratio"] < 3:
        problems.append(f"the reflection editor's hint is {ph['ratio']:.2f}:1")

    assert not problems, f"{theme}: " + "; ".join(problems)
