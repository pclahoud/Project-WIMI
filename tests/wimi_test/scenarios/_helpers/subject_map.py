"""Seeding and probing for the deep dive graph scenarios (#1007 Wave 4).

The fixture carries every shape #1007's brief asks the graph to be tested
on, around one subject, ``RG Hypertension``:

* **polyhierarchy**: two parents, ``RG Cardiology`` (primary) and
  ``RG Renal``, so "Show as part of" exists and the toggles are drawn;
* **more than eight children** (ten), so the band shows seven and "+3 more";
* a **cross-axis relation**, to ``RG Emergency department`` in the
  *Site of Care* axis while the subject is in *System*;
* an **asymmetric** type read from both ends: Hypertension *causes* Stroke,
  which Stroke's page reads as *caused by*;
* a second relation on the Stroke side, ``RG Stroke presents with RG
  Aphasia``, so expanding Stroke draws a hop;
* two relations that must **not** be drawn: a refuted one ("Checked -- not
  related") and an unconfirmed suggestion.

Every count is checked against the target page's own Total Mistakes rather
than against numbers written here.
"""
from __future__ import annotations

import json
from datetime import date

from wimi_test.page import WimiPage


REASON_CAUSES = 'Lipohyalinosis of the small penetrating arteries.'
REASON_ED = 'A hypertensive emergency is first seen there.'
REASON_APHASIA = 'A left MCA territory infarct takes Broca and Wernicke.'


def seed(db) -> dict:
    exam = db.create_exam_context(
        exam_name='Relation Graph Exam',
        exam_description='#1007 Wave 4 -- the deep dive graph')
    system = db.create_dimension(exam.id, 'System', 1)
    site = db.create_dimension(exam.id, 'Site of Care', 2)
    node = lambda name, parent=None, dim=system: db.create_subject_node(
        exam_context=exam.exam_name, name=name, level_type='Topic',
        parent_id=parent, dimension_id=dim).id

    cardio = node('RG Cardiology')
    renal = node('RG Renal')
    htn = node('RG Hypertension', cardio)
    db.add_edge(renal, htn)
    children = [node(f'RG Child {i:02d}', htn) for i in range(1, 11)]
    stroke = node('RG Stroke')
    aphasia = node('RG Aphasia')
    ed = node('RG Emergency department', dim=site)
    refuted = node('RG Refuted pair')
    proposed = node('RG Proposed pair')
    db.conn.commit()

    types = {t['label']: t['id'] for t in db.get_relation_types(exam.id)}
    causes = db.create_subject_relation(
        htn, stroke, REASON_CAUSES, relation_type_id=types['causes'])
    to_ed = db.create_subject_relation(htn, ed, REASON_ED)
    db.create_subject_relation(
        stroke, aphasia, REASON_APHASIA, relation_type_id=types['presents with'])
    db.create_subject_relation(htn, refuted, 'Checked, nothing there.', strength=-1)

    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=6, total_incorrect=6,
        session_name='RG session', date_encountered=date.today())
    entry = lambda subject: db.create_question_entry(
        review_session_id=session.id, user_answer='A', correct_answer='B',
        perceived_difficulty=3, reflection='r', explanation='e',
        primary_subject_ids=[subject])
    for subject in (htn, htn, children[0], children[9], stroke, aphasia):
        entry(subject)
    source = entry(htn)
    db.create_subject_relation(
        htn, proposed, 'A passage.', origin='extracted',
        source_entry_id=source.id if hasattr(source, 'id') else source,
        relation_type_id=types['causes'])
    db.conn.commit()
    return {
        'exam': exam.id, 'cardio': cardio, 'renal': renal, 'htn': htn,
        'children': children, 'stroke': stroke, 'aphasia': aphasia, 'ed': ed,
        'refuted': refuted, 'proposed': proposed, 'causes': causes['id'],
        'to_ed': to_ed['id'], 'types': types,
    }


def wait_for(page: WimiPage, expression: str, *, tries: int = 100):
    value = None
    for _ in range(tries):
        value = page.eval_js(expression)
        if value:
            return value
        page.wait_for_timeout(100)
    return value


def sel(testid: str) -> str:
    return f'[data-testid="{testid}"]'


def exists(testid: str) -> str:
    return f"!!document.querySelector('{sel(testid)}')"


def resize_to_reference(page: WimiPage) -> None:
    """1130x689, the project's reference viewport (CLAUDE.md, #313).

    macOS offscreen grants 1400x858 otherwise, which is the artefact, not
    the canonical size."""
    page.eval_js("(async () => { await api.resizeWindowForTest(1130, 689); })()",
                 await_promise=True)
    page.wait_for_timeout(400)


def open_map(page: WimiPage, subject_id: int, exam_id: int) -> None:
    page.eval_js("window.__mapScenarioMark = true")
    page.goto('subject-deep-dive', query={'subject': subject_id, 'exam': exam_id})
    assert wait_for(page, "!window.__mapScenarioMark"), 'The deep dive never navigated'
    assert wait_for(page, exists('deep-dive-map-node-centre')), (
        'The graph never drew its centre node')
    settle(page)


# Relative to the canvas, so scrolling the page (which a hit-tested click
# on something below the fold does) is not read as the graph moving.
GEOMETRY = """
(() => {
    const canvas = document.querySelector('[data-testid="deep-dive-map-canvas"]');
    if (!canvas) return '[]';
    const c = canvas.getBoundingClientRect();
    return JSON.stringify(Array.from(canvas.querySelectorAll('[data-map-key]'))
        .map(el => {
            const r = el.getBoundingClientRect();
            return [el.getAttribute('data-testid'),
                    Math.round(r.left - c.left), Math.round(r.top - c.top),
                    Math.round(r.width), Math.round(r.height)];
        }));
})()
"""


def geometry(page: WimiPage) -> list:
    return json.loads(page.eval_js(GEOMETRY))


def settle(page: WimiPage, *, tries: int = 40) -> list:
    """Poll until two readings of every control's box agree (#672's lesson):
    a single reading of something that may still be laying out proves nothing."""
    last = None
    for _ in range(tries):
        now = geometry(page)
        if now and now == last:
            return now
        last = now
        page.wait_for_timeout(100)
    raise AssertionError(f'The graph never stopped moving: {last!r}')


def box(page: WimiPage, testid: str) -> dict | None:
    raw = page.eval_js(f"""
        (() => {{
            const el = document.querySelector('{sel(testid)}');
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return JSON.stringify({{x: r.left + r.width / 2, y: r.top + r.height / 2,
                                    top: r.top, bottom: r.bottom, left: r.left, right: r.right}});
        }})()
    """)
    return json.loads(raw) if raw else None


def hit_click(page: WimiPage, x: float, y: float) -> str | None:
    """A hit-tested click at a point; returns the testid the point hits."""
    hit = page.eval_js(f"""
        (() => {{
            const el = document.elementFromPoint({x}, {y});
            const t = el && el.closest('[data-testid]');
            return t ? t.getAttribute('data-testid') : null;
        }})()
    """)
    tab = page.tab
    tab.Input.dispatchMouseEvent(type='mouseMoved', x=x, y=y, button='none')
    tab.Input.dispatchMouseEvent(type='mousePressed', x=x, y=y, button='left', clickCount=1)
    tab.Input.dispatchMouseEvent(type='mouseReleased', x=x, y=y, button='left', clickCount=1)
    page.wait_for_timeout(120)
    return hit


def hover(page: WimiPage, x: float, y: float) -> None:
    page.tab.Input.dispatchMouseEvent(type='mouseMoved', x=x, y=y, button='none')
    page.wait_for_timeout(120)


def scroll_into_view(page: WimiPage, testid: str) -> None:
    page.eval_js(
        f"document.querySelector('{sel(testid)}').scrollIntoView({{block: 'center'}})")
    page.wait_for_timeout(150)


def active_testid(page: WimiPage) -> str | None:
    return page.eval_js(
        "(document.activeElement && document.activeElement.getAttribute('data-testid'))")
