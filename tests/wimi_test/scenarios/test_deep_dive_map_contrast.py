"""Regression: the deep dive graph's contrast, rendered, in all six themes (#1007 Wave 4).

Every piece of text the graph draws is measured against the background it is
actually painted on (the nearest non-transparent ancestor), and every line and
handle against the card, under each of the six themes. Text needs 4.5:1; a
line or a handle is a graphical object the student needs to read the picture
or to find a control, so it needs 3:1 (WCAG 1.4.11).

The fade is the case worth having a test for: a second-hop node drawn at
reduced opacity takes its text under 4.5:1 on the light themes, so
``subject_map.css`` fades it with a dashed border and the secondary surface
instead. A theme switch is confirmed to have happened (the card's background
must change at least once) so the six readings are not one palette six times.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers import subject_map as g
from _helpers.contrast import contrast_ratio, is_transparent
from _helpers.theme_probe import THEMES


MEASURE = """
(() => {
  const bgOf = el => {
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
      const c = getComputedStyle(n).backgroundColor;
      if (c && c !== 'rgba(0, 0, 0, 0)' && c !== 'transparent') return c;
    }
    return getComputedStyle(document.body).backgroundColor;
  };
  const q = s => document.querySelector(s);
  const card = q('.relations-card');
  const text = {}, objects = {};
  // Computed colour ignores opacity, so a faded-by-opacity node would
  // measure as full contrast. Report the effective opacity alongside.
  const opacityOf = el => {
    let o = 1;
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
      o *= parseFloat(getComputedStyle(n).opacity || '1');
    }
    return o;
  };
  const t = (label, sel) => {
    const el = q(sel);
    text[label] = el ? [getComputedStyle(el).color, bgOf(el), opacityOf(el)] : null;
  };
  const o = (label, sel, prop) => {
    const el = q(sel);
    objects[label] = el ? [getComputedStyle(el)[prop], bgOf(card)] : null;
  };
  t('node name', '.subject-map-node--parent .subject-map-name');
  t('node count', '.subject-map-node--parent .subject-map-meta');
  t('centre name', '.subject-map-node--centre .subject-map-name');
  t('centre count', '.subject-map-node--centre .subject-map-meta');
  t('related dimension', '.subject-map-node--related .subject-map-meta');
  t('faded name', '.subject-map-node--faded .subject-map-name');
  t('faded count', '.subject-map-node--faded .subject-map-meta');
  t('more children', '.subject-map-node--more');
  t('toggle', '.subject-map-context[aria-pressed="false"]');
  t('toggle pressed', '.subject-map-context[aria-pressed="true"]');
  t('link', '.subject-map-link');
  t('expand', '.subject-map-expand');
  t('tooltip type', '.subject-map-tip-type');
  t('tooltip reason', '.subject-map-tip-reason');
  t('filter label', '.subject-map-filter');
  t('filter legend', '.subject-map-filters legend');
  o('relation line', '.subject-map-line--relation', 'stroke');
  o('parent line', '.subject-map-line--parent:not(.subject-map-line--active)', 'stroke');
  o('active line', '.subject-map-line--active', 'stroke');
  o('hop line', '.subject-map-line--hop', 'stroke');
  o('arrowhead', '.subject-map-arrow', 'fill');
  o('handle', '.subject-map-handle', 'borderTopColor');
  return JSON.stringify({text, objects, card: bgOf(card)});
})()
"""


@pytest.mark.slow
@pytest.mark.regression
def test_map_text_and_lines_meet_contrast_in_every_theme(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seed = g.seed(wimi_session.user.db)
    g.resize_to_reference(wimi_page)
    g.open_map(wimi_page, seed['htn'], seed['exam'])

    # Put every state on screen: a pressed toggle and a lit line, a hop, a
    # tooltip. (Driving these is not what this test is about.)
    toggle = g.sel(f"deep-dive-map-context-{seed['renal']}")
    wimi_page.eval_js(f"document.querySelector('{toggle}').click()")
    assert g.wait_for(wimi_page, "!!document.querySelector('.subject-map-line--active')")
    expand = f"deep-dive-map-expand-{seed['stroke']}"
    assert g.wait_for(wimi_page, g.exists(expand))
    wimi_page.eval_js(f"document.querySelector('{g.sel(expand)}').click()")
    assert g.wait_for(wimi_page, "!!document.querySelector('.subject-map-node--faded')")
    g.settle(wimi_page)
    handle = g.sel(f"deep-dive-map-line-handle-{seed['causes']}")
    wimi_page.eval_js(f"document.querySelector('{handle}').focus()")

    failures, cards = [], set()
    for theme in THEMES:
        wimi_page.eval_js(f"_wimiApplyThemeVariables('{theme}')")
        wimi_page.wait_for_timeout(150)
        reading = json.loads(wimi_page.eval_js(MEASURE))
        cards.add(reading['card'])
        for label, pair in reading['text'].items():
            assert pair is not None, f'{label} was not on screen under {theme}'
            fg, bg, opacity = pair
            assert not is_transparent(bg), (label, theme)
            if opacity < 1:
                failures.append(f'{theme}: {label} is drawn at opacity {opacity}, '
                                'which its computed colour does not show')
            ratio = contrast_ratio(fg, bg)
            if ratio < 4.5:
                failures.append(f'{theme}: {label} {fg} on {bg} = {ratio:.2f}:1')
        for label, pair in reading['objects'].items():
            assert pair is not None, f'{label} was not drawn under {theme}'
            fg, bg = pair
            ratio = contrast_ratio(fg, bg)
            if ratio < 3:
                failures.append(f'{theme}: {label} {fg} on {bg} = {ratio:.2f}:1')

    assert len(cards) > 1, 'the theme never changed, so this measured one palette six times'
    assert not failures, 'contrast under the minimum:\n  ' + '\n  '.join(failures)
