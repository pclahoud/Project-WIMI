"""Regression: what the deep dive graph's lines and controls do (#1007 Wave 4).

The owner's agreed design (#1007 comment 13652), points 2, 3, 6, 7 and 8,
plus reduced motion:

* **2** a relation line's hover or focus shows its type and reason, and its
  click opens the relation edit dialog (#1007 Wave 4b). The line's midpoint
  handle is its keyboard equivalent (an agreed interpretation).
* **3** "Show as part of" is coupled both ways: a parent's toggle sets the
  selector, and the selector highlights that parent's line and presses its
  toggle (agreed interpretation: the node itself still navigates).
* **6** a related node's expand control draws that subject's own relations,
  faded.
* **7** layer filters hide in place: nothing left on screen moves.
* **8** the "+" on the centre opens the existing "Link a related topic".

Hit-tested clicks and real keys throughout; the fixture is in
``_helpers/subject_map.py``.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers import a11y
from _helpers import subject_map as g


def _tip(page):
    return page.eval_js(f"""
        (() => {{
            const t = document.querySelector('{g.sel('deep-dive-map-tooltip')}');
            return t && !t.hidden ? t.textContent : null;
        }})()
    """)


def _line_point(page, relation_id, at=0.25):
    """A point on the relation line away from its handle, in viewport px."""
    return page.eval_js(f"""
        (() => {{
            const p = document.querySelector(
                '{g.sel(f"deep-dive-map-line-hit-{relation_id}")}');
            const svg = p.ownerSVGElement.getBoundingClientRect();
            const pt = p.getPointAtLength(p.getTotalLength() * {at});
            return JSON.stringify({{x: svg.left + pt.x, y: svg.top + pt.y}});
        }})()
    """)


@pytest.mark.slow
@pytest.mark.regression
def test_a_relation_line_shows_its_type_and_reason_and_opens_the_edit(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    import json
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)
    g.open_map(wimi_page, seed['htn'], seed['exam'])
    handle = f"deep-dive-map-line-handle-{seed['causes']}"
    g.scroll_into_view(wimi_page, handle)

    # Hover on the line itself, away from the handle.
    point = json.loads(_line_point(wimi_page, seed['causes']))
    g.hover(wimi_page, point['x'], point['y'])
    tip = _tip(wimi_page)
    assert tip and 'Causes RG Stroke' in tip and g.REASON_CAUSES in tip, tip

    # Focus on the handle shows the same, and Escape dismisses it (1.4.13).
    g.hover(wimi_page, 2, 2)
    wimi_page.eval_js(f"document.querySelector('{g.sel(handle)}').focus()")
    assert g.wait_for(wimi_page, f"""
        (() => {{ const t = document.querySelector('{g.sel('deep-dive-map-tooltip')}');
                  return t && !t.hidden; }})()
    """)
    assert 'Causes RG Stroke' in _tip(wimi_page)
    a11y.real_key(wimi_page, 'Escape')
    assert _tip(wimi_page) is None, 'Escape should dismiss the tooltip'

    # A click on the line opens the edit dialog for THAT relation.
    hit = g.hit_click(wimi_page, point['x'], point['y'])
    assert hit == f"deep-dive-map-line-hit-{seed['causes']}", hit
    assert g.wait_for(wimi_page, g.exists('relation-edit-modal')), 'no edit dialog'
    assert wimi_page.eval_js(
        f"document.querySelector('{g.sel('relation-edit-reason')}').value") == g.REASON_CAUSES
    a11y.real_key(wimi_page, 'Escape')
    assert g.wait_for(wimi_page, f"!{g.exists('relation-edit-modal')}")

    # The handle's Enter is the keyboard equivalent; focus comes back to it.
    wimi_page.eval_js(f"document.querySelector('{g.sel(handle)}').focus()")
    a11y.real_key(wimi_page, 'Enter')
    assert g.wait_for(wimi_page, g.exists('relation-edit-modal'))
    a11y.real_key(wimi_page, 'Escape')
    assert g.wait_for(wimi_page, f"!{g.exists('relation-edit-modal')}")
    assert g.active_testid(wimi_page) == handle


@pytest.mark.slow
@pytest.mark.regression
def test_saving_an_edit_from_the_map_redraws_it_and_keeps_focus(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)
    g.open_map(wimi_page, seed['htn'], seed['exam'])
    handle = f"deep-dive-map-line-handle-{seed['causes']}"
    g.scroll_into_view(wimi_page, handle)
    box = g.box(wimi_page, handle)
    assert g.hit_click(wimi_page, box['x'], box['y']) == handle
    assert g.wait_for(wimi_page, g.exists('relation-edit-modal'))

    wimi_page.eval_js(f"document.querySelector('{g.sel('relation-edit-reason')}').select()")
    a11y.real_type(wimi_page, 'Small vessel disease.')
    wimi_page.locator(testid='relation-edit-save').click()
    assert g.wait_for(wimi_page, f"!{g.exists('relation-edit-modal')}")

    name = a11y.ax_node(wimi_page, g.sel(handle))
    assert name['name'] == 'Edit relation: Causes RG Stroke. Reason: Small vessel disease.', (
        a11y.describe(name))
    assert g.wait_for(wimi_page, f"""
        document.activeElement && document.activeElement.getAttribute('data-testid')
            === '{handle}'
    """), f'focus ended on {g.active_testid(wimi_page)!r}'


@pytest.mark.slow
@pytest.mark.regression
def test_show_as_part_of_is_coupled_both_ways(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)
    g.open_map(wimi_page, seed['htn'], seed['exam'])
    a11y.enable(wimi_page)

    def state():
        return wimi_page.eval_js(f"""
            JSON.stringify({{
                selector: document.getElementById('multiParentSelectorControl').value,
                pressed: Array.from(document.querySelectorAll('.subject-map-context'))
                    .filter(t => t.getAttribute('aria-pressed') === 'true')
                    .map(t => t.getAttribute('data-testid')),
                lit: Array.from(document.querySelectorAll('.subject-map-line--active'))
                    .map(l => l.getAttribute('data-testid')),
            }})
        """)

    import json
    toggle = f"deep-dive-map-context-{seed['renal']}"
    node = a11y.ax_node(wimi_page, g.sel(toggle))
    assert (node['role'], node['name']) == ('button', 'Show as part of RG Renal'), (
        a11y.describe(node))
    assert json.loads(state()) == {'selector': '', 'pressed': [], 'lit': []}

    # Graph -> selector.
    g.scroll_into_view(wimi_page, toggle)
    box = g.box(wimi_page, toggle)
    assert g.hit_click(wimi_page, box['x'], box['y']) == toggle
    assert g.wait_for(wimi_page, f"""
        document.getElementById('multiParentSelectorControl').value === '{seed['renal']}'
        && !!document.querySelector('.subject-map-line--active')
    """), state()
    assert json.loads(state()) == {
        'selector': str(seed['renal']), 'pressed': [toggle],
        'lit': [f"deep-dive-map-parent-line-{seed['renal']}"]}
    assert g.active_testid(wimi_page) == toggle, 'focus stays on the toggle after the redraw'
    total = wimi_page.eval_js("document.getElementById('totalMistakes').textContent.trim()")
    centre = a11y.ax_node(wimi_page, g.sel('deep-dive-map-node-centre'))['name']
    assert centre.endswith(f', {total} mistakes') or centre.endswith(f', {total} mistake'), (
        'the centre counts under the chosen context, like Total Mistakes')

    # Selector -> graph.
    wimi_page.eval_js(f"""
        (() => {{ const s = document.getElementById('multiParentSelectorControl');
                  s.value = '{seed['cardio']}'; s.dispatchEvent(new Event('change')); }})()
    """)
    cardio = f"deep-dive-map-context-{seed['cardio']}"
    assert g.wait_for(wimi_page, f"""
        (() => {{ const t = document.querySelector('{g.sel(cardio)}');
                  return t && t.getAttribute('aria-pressed') === 'true'; }})()
    """), state()
    assert json.loads(state())['lit'] == [f"deep-dive-map-parent-line-{seed['cardio']}"]

    # Pressing the pressed toggle goes back to All parents.
    g.scroll_into_view(wimi_page, cardio)
    box = g.box(wimi_page, cardio)
    g.hit_click(wimi_page, box['x'], box['y'])
    assert g.wait_for(wimi_page,
                      "document.getElementById('multiParentSelectorControl').value === ''")


@pytest.mark.slow
@pytest.mark.regression
def test_expanding_a_related_subject_draws_its_relations_faded(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)
    g.open_map(wimi_page, seed['htn'], seed['exam'])
    a11y.enable(wimi_page)
    expand = f"deep-dive-map-expand-{seed['stroke']}"
    hop = f"deep-dive-map-node-hop-{seed['stroke']}-{seed['aphasia']}"
    assert not wimi_page.eval_js(g.exists(hop)), 'one hop by default'

    node = a11y.ax_node(wimi_page, g.sel(expand))
    assert node['name'] == "Show RG Stroke's related topics", a11y.describe(node)
    g.scroll_into_view(wimi_page, expand)
    box = g.box(wimi_page, expand)
    assert g.hit_click(wimi_page, box['x'], box['y']) == expand
    assert g.wait_for(wimi_page, g.exists(hop)), 'expanding drew no hop'
    g.settle(wimi_page)

    name = a11y.ax_node(wimi_page, g.sel(hop))['name']
    assert name.startswith('RG Aphasia, related to RG Stroke: presents with, '), name
    assert wimi_page.eval_js(
        f"document.querySelector('{g.sel(hop)}').classList.contains('subject-map-node--faded')")
    assert wimi_page.eval_js(
        f"document.querySelector('{g.sel(expand)}').getAttribute('aria-expanded')") == 'true'
    assert g.active_testid(wimi_page) == expand
    stroke = g.box(wimi_page, f"deep-dive-map-node-related-{seed['stroke']}")
    assert g.box(wimi_page, hop)['left'] > stroke['right'], 'the hop is drawn further out'
    # The subject's relation back to the centre is not drawn a second time.
    assert not wimi_page.eval_js(
        g.exists(f"deep-dive-map-node-hop-{seed['stroke']}-{seed['htn']}"))

    a11y.real_key(wimi_page, 'Enter')
    assert g.wait_for(wimi_page, f"!{g.exists(hop)}"), 'collapsing left the hop drawn'


@pytest.mark.slow
@pytest.mark.regression
def test_filters_hide_layers_in_place(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)
    g.open_map(wimi_page, seed['htn'], seed['exam'])
    before = {t: (x, y) for t, x, y, _w, _h in g.settle(wimi_page)}

    def click_filter(key):
        testid = f'deep-dive-map-filter-{key}'
        g.scroll_into_view(wimi_page, testid)
        box = g.box(wimi_page, testid)
        assert g.hit_click(wimi_page, box['x'], box['y']) == testid

    click_filter('parents')
    after = {t: (x, y) for t, x, y, _w, _h in g.settle(wimi_page)}
    assert not any(t.startswith('deep-dive-map-node-parent-') for t in after)
    for t, pos in after.items():
        assert before[t] == pos, f'{t} moved when the parents were hidden: {before[t]} -> {pos}'

    click_filter(f"type-{seed['types']['causes']}")
    left = {t for t, *_ in g.settle(wimi_page)}
    assert f"deep-dive-map-node-related-{seed['stroke']}" not in left, (
        'the only relation to Stroke is a "causes" one')
    assert f"deep-dive-map-node-related-{seed['ed']}" in left, 'the untyped one stays'

    click_filter('related')
    assert not any(t.startswith('deep-dive-map-node-related-')
                   for t, *_ in g.settle(wimi_page))
    click_filter('children')
    left = {t for t, *_ in g.settle(wimi_page)}
    assert not any(t.startswith('deep-dive-map-node-child-') for t in left)
    assert 'deep-dive-map-node-centre' in left


@pytest.mark.slow
@pytest.mark.regression
def test_the_plus_opens_link_a_related_topic(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)
    g.open_map(wimi_page, seed['htn'], seed['exam'])
    a11y.enable(wimi_page)
    node = a11y.ax_node(wimi_page, g.sel('deep-dive-map-link'))
    assert (node['role'], node['name']) == ('button', 'Link a related topic'), a11y.describe(node)
    g.scroll_into_view(wimi_page, 'deep-dive-map-link')
    box = g.box(wimi_page, 'deep-dive-map-link')
    assert g.hit_click(wimi_page, box['x'], box['y']) == 'deep-dive-map-link'
    assert g.wait_for(wimi_page, g.exists('relation-modal')), 'no "Link a related topic"'
    assert wimi_page.eval_js(
        "document.getElementById('relation-modal-title').textContent.trim()") == (
        'Link a related topic')


@pytest.mark.slow
@pytest.mark.regression
def test_reduced_motion_removes_the_fade(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)

    def hop_animation():
        g.open_map(wimi_page, seed['htn'], seed['exam'])
        expand = f"deep-dive-map-expand-{seed['stroke']}"
        wimi_page.eval_js(f"document.querySelector('{g.sel(expand)}').focus()")
        a11y.real_key(wimi_page, 'Enter')
        hop = f"deep-dive-map-node-hop-{seed['stroke']}-{seed['aphasia']}"
        assert g.wait_for(wimi_page, g.exists(hop))
        return wimi_page.eval_js(
            f"getComputedStyle(document.querySelector('{g.sel(hop)}')).animationName")

    assert hop_animation() == 'subject-map-fade-in', 'the control: motion is on by default'
    wimi_page.tab.Emulation.setEmulatedMedia(
        features=[{'name': 'prefers-reduced-motion', 'value': 'reduce'}])
    try:
        assert hop_animation() == 'none'
    finally:
        wimi_page.tab.Emulation.setEmulatedMedia(features=[])
