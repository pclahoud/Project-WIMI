"""Regression: nothing promises a sibling redistribution Apply never makes (#687, #740).

Nothing in WIMI shares a weight out among siblings except the **Rebalance
siblings** button (#447). Two surfaces said otherwise:

* #740 -- the weight editor's preview. While a value was edited,
  ``calculatePreviewWeights`` spread the change across the unlocked siblings by
  the exam's "balancing algorithm", the chart drew their new bars and deltas,
  and the total read "Weights will sum to 100%". Apply then wrote the one
  subject. The total also judged siblings' *exam* weights against 100%, the
  children-sum rule #64 denies (#664 removed it from the feasibility badge).
* #687 -- the exam wizard's "Autonomous Weight Balancing" toggle and its
  "Balancing Algorithm" select. Nothing reachable read either.

The edit is typed through CDP ``Input`` (a real click, a real keystroke), not
by setting ``.value``, because the preview runs from the input's own listener.
"""

from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.tree_details import open_tree_editor, select_subject, wait_for

_STATE = """
(() => {
    const rows = [...document.querySelectorAll(
        '#siblings-chart-enhanced .sibling-row')];
    const total = document.getElementById('siblings-total-enhanced');
    const badge = document.querySelector('.weight-preview-badge');
    return {
        rows: rows.map(r => ({
            name: r.querySelector('.sibling-row-name').textContent.trim(),
            current: r.classList.contains('current'),
            willChange: r.classList.contains('will-change'),
            delta: r.querySelector('.sibling-preview-value').textContent.trim(),
            previewBars: r.querySelectorAll('.sibling-bar-preview').length,
        })),
        total: total ? total.innerText : null,
        badge: badge && getComputedStyle(badge).display !== 'none'
            ? badge.textContent.trim() : null,
        algorithmRow: !!document.querySelector('.weight-algorithm-info'),
        display: (document.getElementById('weight-display') || {}).textContent,
    };
})()
"""


def _type_weight(page: WimiPage, value: str) -> None:
    """Click into the editor's value box, select it, and type ``value``."""
    page.locator(css="#weight-input-enhanced").click()
    # Select the existing text with the keyboard, as a student would.
    tab = page.tab._tab
    for kind in ("keyDown", "keyUp"):
        tab.Input.dispatchKeyEvent(type=kind, key="a", code="KeyA",
                                   windowsVirtualKeyCode=65, modifiers=2,
                                   commands=["selectAll"] if kind == "keyDown"
                                   else [])
    tab.Input.insertText(text=value)
    wait_for(page, "(() => { const d = document.getElementById("
                   "'weight-display'); return d && d.textContent.trim()"
                   f" === {json.dumps(value + '.0%')}; }})()",
             what=f"the editor to preview {value}%")


@pytest.mark.slow
@pytest.mark.regression
def test_editing_a_share_previews_only_that_subject(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W740 shares",
                                  exam_description="#740")
    # Dimensioned: the common case, and the load path that carries a child's
    # relative weight to the page (the plain path drops it, filed separately).
    dim = db.create_dimension(exam_id=exam.id, name="System",
                              display_order=1, is_required=True)
    parent = db.create_subject_node_with_weight(
        exam_context=exam.exam_name, name="W740 Parent", level_type="System",
        exam_weight_low=20, exam_weight_high=20, dimension_id=dim)
    ids = {}
    for name, share in (("W740 A", 40), ("W740 B", 30), ("W740 C", 30)):
        ids[name] = db.create_subject_node_with_weight(
            exam_context=exam.exam_name, name=name, level_type="Topic",
            parent_id=parent.id, relative_weight=share,
            weight_source="user_estimate", dimension_id=dim).id
        # The tree reads a child's share off its edge, and the helper above
        # writes only the node's legacy column.
        db.conn.execute("UPDATE subject_edges SET relative_weight = ?"
                        " WHERE child_id = ?", (share, ids[name]))
    db.conn.commit()

    open_tree_editor(wimi_page, exam.id)
    select_subject(wimi_page, ids["W740 A"])
    before = wimi_page.eval_js(_STATE)
    assert len(before["rows"]) == 3, f"premise: three siblings drawn: {before!r}"
    assert before["badge"] is None, f"no badge before any edit: {before!r}"
    assert not before["algorithmRow"], (
        "#740: the editor still names a balancing algorithm that no save uses")

    _type_weight(wimi_page, "60")
    got = wimi_page.eval_js(_STATE)

    by_name = {r["name"]: r for r in got["rows"]}
    a, b, c = by_name["W740 A"], by_name["W740 B"], by_name["W740 C"]
    # Positive control: the edited subject DOES preview its change, so the
    # siblings' silence below is not a preview that never ran.
    assert a["current"] and a["delta"] == "+20.0%" and a["previewBars"] == 1, (
        f"the edited subject must preview its own change: {a!r}")
    for other in (b, c):
        assert not other["willChange"] and other["previewBars"] == 0 \
            and other["delta"] == "—", (
            f"#740: a sibling is drawn changing, but Apply writes only the "
            f"edited subject: {other!r}")
    assert "will sum to 100%" not in (got["total"] or ""), got["total"]
    assert "120.0%" in got["total"], (
        f"the after-total must be the stored total plus this change: "
        f"{got['total']!r}")
    assert "over 100%" in got["total"], got["total"]
    assert got["badge"] == "Not applied: only this subject changes", got
    assert not got["algorithmRow"], got

    # What the preview said is what Apply does: the siblings are untouched.
    wimi_page.locator(css="#btn-apply-weight-enhanced").click()
    wait_for(wimi_page, "(() => { const b = document.querySelector("
                        "'.weight-preview-badge'); return !b || "
                        "getComputedStyle(b).display === 'none'; })()",
             what="Apply to finish and redraw the editor")
    shares = {name: db.fetchone(
        "SELECT relative_weight FROM subject_edges WHERE child_id = ?",
        (nid,))["relative_weight"] for name, nid in ids.items()}
    assert shares == {"W740 A": 60, "W740 B": 30, "W740 C": 30}, shares


@pytest.mark.slow
@pytest.mark.regression
def test_exam_weights_are_not_totalled_against_100(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W740 roots",
                                  exam_description="#740")
    roots = [db.create_subject_node(
        exam_context=exam.exam_name, name=name, level_type="System",
        exam_weight_low=w, exam_weight_high=w, sort_order=i + 1).id
        for i, (name, w) in enumerate((("W740 R1", 10.0), ("W740 R2", 20.0),
                                       ("W740 R3", 30.0)))]
    db.conn.commit()

    open_tree_editor(wimi_page, exam.id)
    select_subject(wimi_page, roots[0])
    _type_weight(wimi_page, "15")
    got = wimi_page.eval_js(_STATE)

    assert len(got["rows"]) == 3, f"premise: three roots drawn: {got!r}"
    total = got["total"] or ""
    # Three exam weights summing to 60 are a correct blueprint (#64); a
    # verdict against 100% here is the children-sum check #664 removed.
    assert "100%" not in total and "Total" not in total, (
        f"#740: exam weights are judged against 100%: {total!r}")
    for r in got["rows"]:
        if not r["current"]:
            assert not r["willChange"] and r["delta"] == "—", r


@pytest.mark.slow
@pytest.mark.regression
def test_the_wizard_offers_no_balancing(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    wimi_page.goto("exam-wizard")
    wait_for(wimi_page, "typeof examWizard === 'object' && !!examWizard"
                        " && !!document.getElementById('weight-precision-select')",
             what="the wizard to initialise")
    got = wimi_page.eval_js("""(() => ({
        toggle: !!document.getElementById('autonomous-balancing'),
        select: !!document.getElementById('balancing-algorithm-select'),
        preview: !!document.getElementById('algorithm-preview'),
        summary: !!document.getElementById('summary-balancing')
            || !!document.getElementById('summary-algorithm'),
        text: document.getElementById('step-4').textContent,
        keys: Object.keys(examWizard.data.weightSettings).sort(),
    }))()""")
    assert not got["toggle"] and not got["select"] and not got["preview"], (
        f"#687: the wizard still offers weight balancing: {got!r}")
    assert not got["summary"], f"#687: the review still lists it: {got!r}"
    assert "automatically adjusts sibling weights" not in got["text"], got
    assert got["keys"] == ["precision"], (
        f"#687: the wizard still carries a balancing setting to save: {got!r}")
