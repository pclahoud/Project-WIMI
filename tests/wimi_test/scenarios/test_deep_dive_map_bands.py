"""Regression: the deep dive graph's bands, names, counts and keys (#1007 Wave 4).

The owner's agreed design (#1007 comment 13652): fixed bands -- parents
above, children below, related subjects to either side -- the same on every
visit; every node a real control named for its role; a mistake count on each
by the deep dive's own rule; "+N more" past eight children; arrow keys
between bands and along one; and a node's click or Enter opens that
subject's deep dive.

Measured at the 1130x689 reference viewport (``resizeWindowForTest``), with
hit-tested clicks, real key events, and names read from the CDP
Accessibility domain rather than from ``aria-label``. The fixture is in
``_helpers/subject_map.py``.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers import a11y
from _helpers import subject_map as g


def _name(page, testid):
    node = a11y.ax_node(page, g.sel(testid))
    assert node['found'] and not node['ignored'], a11y.describe(node)
    return node['role'], node['name']


def _total_mistakes(page) -> int:
    return int(page.eval_js("document.getElementById('totalMistakes').textContent.trim()"))


@pytest.mark.slow
@pytest.mark.regression
def test_the_bands_names_and_counts(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)
    g.open_map(wimi_page, seed['htn'], seed['exam'])
    a11y.enable(wimi_page)

    centre = g.box(wimi_page, 'deep-dive-map-node-centre')
    cardio = g.box(wimi_page, f"deep-dive-map-node-parent-{seed['cardio']}")
    renal = g.box(wimi_page, f"deep-dive-map-node-parent-{seed['renal']}")
    child = g.box(wimi_page, f"deep-dive-map-node-child-{seed['children'][0]}")
    stroke = g.box(wimi_page, f"deep-dive-map-node-related-{seed['stroke']}")
    ed = g.box(wimi_page, f"deep-dive-map-node-related-{seed['ed']}")

    # ---- the bands
    assert cardio['bottom'] < centre['top'] and renal['bottom'] < centre['top'], (
        'both parents of the polyhierarchy subject sit above it')
    assert child['top'] > centre['bottom'], 'children sit below'
    assert stroke['left'] > centre['right'] and ed['left'] > centre['right'], (
        'subjects this one points to sit to its side (right)')
    assert abs(cardio['y'] - renal['y']) < 1, 'the two parents share a band'

    # ---- refuted and unconfirmed relations are not drawn
    for hidden in ('refuted', 'proposed'):
        assert not wimi_page.eval_js(
            g.exists(f"deep-dive-map-node-related-{seed[hidden]}")), hidden
    assert wimi_page.eval_js(
        g.exists(f"deep-dive-relation-subject-{seed['causes']}")), (
        'the control: the list still shows the drawn relation')

    # ---- names stating the role, read from the AX tree
    role, name = _name(wimi_page, f"deep-dive-map-node-parent-{seed['cardio']}")
    assert role == 'button' and name.startswith('RG Cardiology, parent, '), name
    role, name = _name(wimi_page, f"deep-dive-map-node-child-{seed['children'][0]}")
    assert name.startswith('RG Child 01, child, '), name
    role, name = _name(wimi_page, f"deep-dive-map-node-related-{seed['stroke']}")
    assert name.startswith('RG Stroke, related: causes, '), name
    role, name = _name(wimi_page, f"deep-dive-map-node-related-{seed['ed']}")
    assert name.startswith('RG Emergency department, related: leads to, '), name
    assert name.endswith(', in Site of Care'), (
        f'a related subject in another axis names its dimension: {name!r}')
    role, name = _name(wimi_page, 'deep-dive-map-node-centre')
    assert name.startswith('RG Hypertension, this subject, '), name

    # ---- the centre's count is the page's own Total Mistakes
    total = _total_mistakes(wimi_page)
    assert name == f'RG Hypertension, this subject, {total} mistakes', name

    # ---- "+N more": ten children, seven drawn and the eighth slot says 3
    drawn = wimi_page.eval_js(
        "document.querySelectorAll('[data-testid^=\"deep-dive-map-node-child-\"]').length")
    assert drawn == 7, drawn
    role, name = _name(wimi_page, 'deep-dive-map-more-children')
    assert name == 'Show 3 more children', name


@pytest.mark.slow
@pytest.mark.regression
def test_every_count_matches_the_page_it_opens(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    """Point 4 and point 1 together: open each node by a hit-tested click and
    read that page's Total Mistakes, which is the deep dive's counting rule."""
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)
    for testid, target in (
        (f"deep-dive-map-node-parent-{seed['cardio']}", seed['cardio']),
        (f"deep-dive-map-node-child-{seed['children'][0]}", seed['children'][0]),
        (f"deep-dive-map-node-related-{seed['stroke']}", seed['stroke']),
    ):
        g.open_map(wimi_page, seed['htn'], seed['exam'])
        g.scroll_into_view(wimi_page, testid)
        shown = wimi_page.eval_js(
            f"document.querySelector('{g.sel(testid)}').getAttribute('aria-label')")
        count = int(shown.split(', ')[-1].split(' ')[0])
        point = g.box(wimi_page, testid)
        wimi_page.eval_js("window.__mapScenarioMark = true")
        hit = g.hit_click(wimi_page, point['x'], point['y'])
        assert hit == testid, f'the click at the node hit {hit!r}'
        assert g.wait_for(wimi_page, "!window.__mapScenarioMark"), (
            f'clicking {testid} did not open a page')
        assert g.wait_for(wimi_page, f"""
            new URLSearchParams(location.search).get('subject') === '{target}'
            && document.getElementById('totalMistakes').textContent.trim() !== '-'
        """), f'{testid} did not open its own deep dive'
        assert int(wimi_page.eval_js(
            "document.getElementById('totalMistakes').textContent.trim()")) == count, testid


@pytest.mark.slow
@pytest.mark.regression
def test_positions_are_the_same_on_every_visit(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)
    g.open_map(wimi_page, seed['htn'], seed['exam'])
    first = g.settle(wimi_page)
    g.open_map(wimi_page, seed['stroke'], seed['exam'])
    g.open_map(wimi_page, seed['htn'], seed['exam'])
    assert g.settle(wimi_page) == first


@pytest.mark.slow
@pytest.mark.regression
def test_the_asymmetric_relation_reads_from_the_other_end(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)
    g.open_map(wimi_page, seed['stroke'], seed['exam'])
    a11y.enable(wimi_page)

    centre = g.box(wimi_page, 'deep-dive-map-node-centre')
    htn = g.box(wimi_page, f"deep-dive-map-node-related-{seed['htn']}")
    assert htn['right'] < centre['left'], (
        'a subject that only points here sits on the left')
    _, name = _name(wimi_page, f"deep-dive-map-node-related-{seed['htn']}")
    assert name.startswith('RG Hypertension, related: caused by, '), name
    _, name = _name(wimi_page, f"deep-dive-map-line-handle-{seed['causes']}")
    assert name == f"Edit relation: Caused by RG Hypertension. Reason: {g.REASON_CAUSES}", name


@pytest.mark.slow
@pytest.mark.regression
def test_more_children_expands_in_place_and_keeps_focus(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)
    g.open_map(wimi_page, seed['htn'], seed['exam'])
    before = {t: (x, y) for t, x, y, _w, _h in g.settle(wimi_page)}

    g.scroll_into_view(wimi_page, 'deep-dive-map-more-children')
    point = g.box(wimi_page, 'deep-dive-map-more-children')
    assert g.hit_click(wimi_page, point['x'], point['y']) == 'deep-dive-map-more-children'

    after = g.settle(wimi_page)
    kids = [t for t, *_ in after if t.startswith('deep-dive-map-node-child-')]
    assert len(kids) == 10 and not wimi_page.eval_js(g.exists('deep-dive-map-more-children'))
    assert g.active_testid(wimi_page) == f"deep-dive-map-node-child-{seed['children'][7]}", (
        'focus moves to the first child the press revealed')
    # In place: the parents and the related subjects did not move.
    moved_from = {t: (x, y) for t, x, y, _w, _h in after}
    for t in (f"deep-dive-map-node-parent-{seed['cardio']}",
              f"deep-dive-map-node-related-{seed['stroke']}"):
        dx = abs(moved_from[t][0] - before[t][0])
        assert dx <= 1, f'{t} moved sideways when the children expanded'


@pytest.mark.slow
@pytest.mark.regression
def test_arrow_keys_move_between_bands_and_enter_opens(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)
    g.open_map(wimi_page, seed['htn'], seed['exam'])

    # One Tab stop: walk in with real Tabs until the graph has focus.
    # The filters come first and are ordinary checkboxes; the canvas is next.
    reached = a11y.walk_to(
        wimi_page, lambda s: ((s.get('testid') or '').startswith('deep-dive-map-')
                              and not (s.get('testid') or '').startswith('deep-dive-map-filter-')),
        presses=80)
    assert reached and reached['testid'] == 'deep-dive-map-node-centre', reached
    a11y.real_key(wimi_page, 'Tab')
    assert not (g.active_testid(wimi_page) or '').startswith('deep-dive-map-node-'), (
        'the graph is one Tab stop: Tab leaves it rather than walking its nodes')
    wimi_page.eval_js(
        f"document.querySelector('{g.sel('deep-dive-map-node-centre')}').focus()")

    # Up reaches the parent band (through the "Show as part of" toggles,
    # which are drawn between it and the subject).
    for _ in range(3):
        a11y.real_key(wimi_page, 'ArrowUp')
        if (g.active_testid(wimi_page) or '').startswith('deep-dive-map-node-parent-'):
            break
    assert (g.active_testid(wimi_page) or '').startswith('deep-dive-map-node-parent-')

    a11y.real_key(wimi_page, 'Home')
    assert g.active_testid(wimi_page) == 'deep-dive-map-node-centre'
    for _ in range(3):
        a11y.real_key(wimi_page, 'ArrowDown')
        if (g.active_testid(wimi_page) or '').startswith('deep-dive-map-node-child-'):
            break
    first = g.active_testid(wimi_page)
    assert first.startswith('deep-dive-map-node-child-'), first
    y0 = g.box(wimi_page, first)['y']
    a11y.real_key(wimi_page, 'ArrowRight')
    second = g.active_testid(wimi_page)
    assert second != first and abs(g.box(wimi_page, second)['y'] - y0) < 1, (
        f'Right moved along the band: {first} -> {second}')

    # Enter on a node opens its page.
    target = int(second.rsplit('-', 1)[1])
    wimi_page.eval_js("window.__mapScenarioMark = true")
    a11y.real_key(wimi_page, 'Enter')
    assert g.wait_for(wimi_page, "!window.__mapScenarioMark")
    assert g.wait_for(
        wimi_page, f"new URLSearchParams(location.search).get('subject') === '{target}'")
