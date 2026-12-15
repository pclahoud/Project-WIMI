"""Regression: the By Subject sunburst's labels were unreadable (owner's
screenshot, dark theme, 2026-11-28).

What the screenshot showed, on a three-ring chart with long subject names:

1. labels from several rings piled on top of each other on narrow arcs;
2. a root label ("Infectious, immunologic, and inflammatory disorders,…")
   ran straight across the centre and out past the outer ring, because a
   radial label was cut to a length set by the arc's ANGLE while the room
   a radial label has is the ring's THICKNESS;
3. that label covered the centre's number and subject name;
4. names were cut to a few characters ("Sjögren synd…", "disseminated…"),
   which no longer name anything, and rotated text ran in mixed directions;
5. one outer arc looked as though it stuck out past the ring.

What is asserted, all measured in the real engine and none of it read off
the chart's own layout code:

* every label drawn lies inside ITS OWN arc's fill (``isPointInFill`` on
  the arc's path, sampled at the label box's corners and edge midpoints),
  which also keeps it out of the centre hole and off every other arc;
* no two label boxes intersect (separating-axis test on the rotated boxes);
* no label box meets the centre readout's box;
* a label drawn says the subject's whole name, not a cut-down one;
* every arc can still be reached by name: it carries an accessible name
  naming its subject, the chart has one keyboard stop, and hovering the
  narrowest arc shows its full name beside the chart;
* no arc reaches past the chart's radius (item 5).

The #6 semantics are not this test's business and are left to
``test_sunburst_centre_distinct_total.py``.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

EXAM = "Sunburst Label Regression"

# Synthetic names, long on purpose, with several narrow outer arcs.
TREE = [
    ("Infectious, immunologic, and inflammatory disorders, including autoimmune conditions", 9, [
        ("Connective tissue disorders", 0, [
            ("Sjögren syndrome", 2), ("mixed connective tissue disease", 1),
            ("systemic lupus erythematosus", 3), ("disseminated gonococcal infection", 1)]),
        ("Vasculitides", 0, [("giant cell arteritis", 1), ("Kawasaki disease", 1)]),
    ]),
    ("Nervous system and special senses", 0, [
        ("Neoplasms and neurologic tumors", 0, [("neurofibromatosis type 1", 1), ("medulloblastoma", 1)]),
        ("Cerebrovascular disease", 0, [("subarachnoid hemorrhage", 4), ("lacunar infarct", 1)]),
        ("Seizure disorders", 1, []),
    ]),
    ("Genetic, metabolic, and developmental disorders", 0, [
        ("Overgrowth syndromes", 0, [("Beckwith-Wiedemann syndrome", 1), ("large for gestational age", 1)]),
        ("Genetic, metabolic storage disease", 0, [("Gaucher disease", 2), ("Fabry disease", 1)]),
    ]),
    ("Cardiovascular system", 0, [
        ("Ischemic heart disease", 0, [("stable angina", 3), ("ST-elevation myocardial infarction", 2)]),
        ("Valvular disease", 2, []),
    ]),
    ("Renal and urinary system", 1, []),
]


def _seed(db) -> int:
    db._ensure_phase2_schema()
    exam = db.create_exam_context(exam_name=EXAM, exam_description="labels")
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=80, total_incorrect=80,
        session_name="labels", date_encountered=date.today(),
    )
    order = iter(range(1, 1000))

    def entries(subject_id, count):
        for _ in range(count):
            cur = db.execute(
                "INSERT INTO question_entries (review_session_id, entry_order, "
                "user_answer, correct_answer, is_draft) VALUES (?, ?, 'a', 'b', 0)",
                (session.id, next(order)),
            )
            db.execute(
                "INSERT INTO entry_subject_mappings (question_entry_id, "
                "subject_node_id, mapping_type) VALUES (?, ?, 'primary')",
                (cur.lastrowid, subject_id),
            )

    def node(name, parent, level):
        return db.create_subject_node(exam_context=EXAM, name=name, level_type=level,
                                      parent_id=parent, sort_order=1)

    for root, n, kids in TREE:
        r = node(root, None, "System")
        entries(r.id, n)
        for kname, kn, grandkids in kids:
            k = node(kname, r.id, "Topic")
            entries(k.id, kn)
            for gname, gn in grandkids:
                entries(node(gname, k.id, "Subtopic").id, gn)
    db.conn.commit()
    return exam.id


# Everything in chart coordinates: the arc paths' own user space.
_MEASURE_JS = r"""
(() => {
  const svg = document.querySelector('#subjectSunburst svg');
  if (!svg) return JSON.stringify({ready: false});
  const arcs = [...svg.querySelectorAll('path[data-testid^="analytics-sunburst-arc-"]')];
  if (arcs.length < 10) return JSON.stringify({ready: false});
  const toArc = (el, arc, x, y) => {
    const m = arc.getScreenCTM().inverse().multiply(el.getScreenCTM());
    return new DOMPoint(x, y).matrixTransform(m);
  };
  const vb = svg.viewBox.baseVal;
  const radius = Math.min(vb.width, vb.height) / 2;
  const arcInfo = arcs.map(a => {
    const len = a.getTotalLength();
    let maxR = 0;
    for (let i = 0; i <= 400; i++) {
      const p = a.getPointAtLength(len * i / 400);
      maxR = Math.max(maxR, Math.hypot(p.x, p.y));
    }
    return {
      id: a.dataset.testid.replace('analytics-sunburst-arc-', ''),
      name: (a.__data__ && a.__data__.data && a.__data__.data.name) || null,
      label: a.getAttribute('aria-label') || '',
      tabindex: a.getAttribute('tabindex'),
      maxR,
      width: a.__data__ ? a.__data__.x1 - a.__data__.x0 : null,
      depth: a.__data__ ? a.__data__.depth : null,
    };
  });
  const labels = [...svg.querySelectorAll('text[data-testid^="analytics-sunburst-label-"]')]
    .filter(t => t.textContent.trim() && getComputedStyle(t).display !== 'none'
                 && getComputedStyle(t).visibility !== 'hidden');
  const anyArc = arcs[0];
  const out = labels.map(t => {
    const id = t.dataset.testid.replace('analytics-sunburst-label-', '');
    const arc = svg.querySelector(`path[data-testid="analytics-sunburst-arc-${id}"]`);
    const b = t.getBBox();
    const local = [[b.x, b.y], [b.x + b.width, b.y], [b.x + b.width, b.y + b.height], [b.x, b.y + b.height],
                   [b.x + b.width / 2, b.y], [b.x + b.width, b.y + b.height / 2],
                   [b.x + b.width / 2, b.y + b.height], [b.x, b.y + b.height / 2]];
    const pts = local.map(([x, y]) => toArc(t, anyArc, x, y));
    const outside = arc ? pts.filter(p => !arc.isPointInFill(p)).length : -1;
    const lines = t.querySelectorAll('tspan').length
      ? [...t.querySelectorAll('tspan')].map(s => s.textContent.trim())
      : [t.textContent.trim()];
    return {id, text: lines.join(' '), outside,
            corners: pts.slice(0, 4).map(p => [p.x, p.y]),
            screen: t.getBoundingClientRect().toJSON()};
  });
  const centre = document.querySelector('.sunburst-center-label');
  const tabStops = [...svg.querySelectorAll('[tabindex="0"]')].length
                 + (svg.getAttribute('tabindex') === '0' ? 1 : 0);
  return JSON.stringify({ready: true, radius, arcs: arcInfo, labels: out, tabStops,
                         centre: centre ? centre.getBoundingClientRect().toJSON() : null});
})()
"""


def _measure(wimi_page: WimiPage) -> dict:
    got = {"ready": False}
    for _ in range(80):
        got = json.loads(wimi_page.eval_js(_MEASURE_JS))
        if got["ready"]:
            break
        wimi_page.wait_for_timeout(250)
    assert got["ready"], "the sunburst never drew its arcs"
    wimi_page.wait_for_timeout(400)  # let any transition settle before measuring
    return json.loads(wimi_page.eval_js(_MEASURE_JS))


def _overlap(a, b) -> bool:
    """Separating-axis test for two convex quadrilaterals."""
    for poly in (a, b):
        for i in range(4):
            x1, y1 = poly[i]
            x2, y2 = poly[(i + 1) % 4]
            nx, ny = y2 - y1, x1 - x2
            pa = [nx * x + ny * y for x, y in a]
            pb = [nx * x + ny * y for x, y in b]
            if max(pa) <= min(pb) + 1e-6 or max(pb) <= min(pa) + 1e-6:
                return False
    return True


def _boxes_meet(r1, r2) -> bool:
    return not (r1["right"] <= r2["left"] or r2["right"] <= r1["left"]
                or r1["bottom"] <= r2["top"] or r2["bottom"] <= r1["top"])


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.parametrize("theme", ["midnight", "default"])
def test_every_sunburst_label_is_whole_and_inside_its_arc(
    wimi_session: WimiTestSession, wimi_page: WimiPage, theme: str,
) -> None:
    # ---- Arrange -----------------------------------------------------
    db = wimi_session.user.db
    exam_id = _seed(db)
    db.update_preferences(theme_name=theme)

    # ---- Act ---------------------------------------------------------
    wimi_page.goto("analytics", query={"exam": exam_id})
    got = _measure(wimi_page)
    names = {a["id"]: a["name"] for a in got["arcs"]}

    # ---- Assert ------------------------------------------------------
    assert len(got["arcs"]) >= 25, f"expected a three-ring chart, got {len(got['arcs'])} arcs"
    assert got["labels"], "no label was drawn at all, so nothing was measured"

    problems = []
    for lab in got["labels"]:
        if lab["outside"] != 0:
            problems.append(f"{lab['text']!r}: {lab['outside']} of 8 box points outside its own arc")
        if lab["text"] != names.get(lab["id"]):
            problems.append(f"label {lab['text']!r} does not name its subject {names.get(lab['id'])!r}")
        if got["centre"] and _boxes_meet(lab["screen"], got["centre"]):
            problems.append(f"{lab['text']!r} is drawn over the centre readout")
    labels = got["labels"]
    for i in range(len(labels)):
        for j in range(i + 1, len(labels)):
            if _overlap(labels[i]["corners"], labels[j]["corners"]):
                problems.append(f"{labels[i]['text']!r} overlaps {labels[j]['text']!r}")
    for arc in got["arcs"]:
        if arc["maxR"] > got["radius"] + 0.5:
            problems.append(f"arc {arc['name']!r} reaches r={arc['maxR']:.1f} past the chart's {got['radius']}")
    assert not problems, f"{theme}:\n" + "\n".join(problems)

    # Every arc, labelled or not, can be reached by name.
    unnamed = [a["name"] for a in got["arcs"] if not a["name"] or a["name"] not in a["label"]]
    assert not unnamed, f"{theme}: arcs with no accessible name naming the subject: {unnamed}"
    assert got["tabStops"] == 1, f"{theme}: the chart should be one keyboard stop, found {got['tabStops']}"

    narrowest = min((a for a in got["arcs"] if a["depth"] == 3), key=lambda a: a["width"])
    readout = wimi_page.eval_js(
        "(() => { const p = document.querySelector("
        f"'path[data-testid=\"analytics-sunburst-arc-{narrowest['id']}\"]');"
        " p.dispatchEvent(new MouseEvent('mouseenter'));"
        " const r = document.querySelector('[data-testid=\"analytics-sunburst-readout\"]');"
        " return r ? r.textContent : null; })()"
    )
    assert readout and narrowest["name"] in readout, (
        f"{theme}: hovering {narrowest['name']!r} showed {readout!r} beside the chart"
    )
