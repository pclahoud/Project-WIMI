"""#1159 Wave 3: Tidy levels adds the exam's missing levels and re-levels the
repeats, ON THE DIMENSIONED PATH, with real presses.

Owner, #1159 comment 15380: level names an outline uses and the list lacks
are added "so 'one level deeper' always exists", and "a way to re-level the
subjects already created is also needed (about 25 on exam 6)".

The exam has an axis, so the initial load is ``selectDimension() ->
loadDimensionHierarchy()`` and ``loadHierarchy`` never runs (CLAUDE.md,
*Dimension code path symmetry*). The banner is refreshed from that path;
hung off the plain path alone it would never show here.

The list is ``System, Topic, Detail, Fact``; the subjects use ``Subtopic``,
which it lacks, and two of them repeat their parent's ``Subtopic`` in a
chain. Tidy levels inserts ``Subtopic`` after ``Topic`` and fixes the chain
top-down: the first repeat becomes ``Detail`` and the one under it ``Fact``.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.screen_driving import press
from _helpers.w114_form_ready import poll


def _level(db, node_id: int) -> str:
    return db.fetchone("SELECT level_type FROM subject_nodes WHERE id = ?",
                       (node_id,))["level_type"]


@pytest.mark.slow
@pytest.mark.regression
def test_tidy_levels_adds_the_level_and_fixes_the_chain(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W1159 tidy", exam_description="",
                                  hierarchy_levels=["System", "Topic", "Detail", "Fact"])
    axis = db.create_dimension(exam.id, "System", 1)

    def node(name, level, parent=None):
        sid = db.create_subject_node(exam_context=exam.exam_name, name=name,
                                     level_type=level, dimension_id=axis).id
        if parent is not None:
            db.add_edge(parent, sid, is_primary=True)
        return sid

    cardio = node("Cardio", "System")
    heart = node("Heart", "Topic", cardio)
    valves = node("Valves", "Subtopic", heart)
    disease = node("Valve disease", "Subtopic", valves)
    murmur = node("Murmur", "Subtopic", disease)
    db.conn.commit()

    page = wimi_page
    page.goto("tree-editor", query={"exam_id": exam.id})
    assert poll(page, "document.querySelectorAll('[data-page-gated][inert]').length === 0"
                      " && TreeState.usesDimensions === true"
                      " && TreeState.currentDimensionId !== null")
    assert poll(page, "!document.getElementById('levels-banner').classList.contains('hidden')"), \
        "the dimensioned load path drew no Tidy levels banner"
    banner = page.eval_js("document.getElementById('levels-banner-text').textContent")
    assert banner == "3 subjects use levels this exam's list doesn't have.", banner

    press(page, "[data-testid=tree-tidy-levels]")
    assert poll(page, "document.getElementById('tidy-levels-modal').classList.contains('active')"
                      " && document.querySelectorAll('#tidy-levels-rows input').length === 2")
    order = page.eval_js("[...document.querySelectorAll('#tidy-levels-order .tidy-levels-level-name')]"
                         ".map(e => e.textContent)")
    assert order == ["System", "Topic", "Subtopic", "Detail", "Fact"], order
    new = page.eval_js("[...document.querySelectorAll('#tidy-levels-order .is-new"
                       " .tidy-levels-level-name')].map(e => e.textContent)")
    assert new == ["Subtopic"], new
    changes = page.eval_js("[...document.querySelectorAll('.tidy-levels-row-change')]"
                           ".map(e => e.textContent)")
    assert changes == ["Subtopic → Detail", "Subtopic → Fact"], changes
    assert page.eval_js("[...document.querySelectorAll('#tidy-levels-rows input')]"
                        ".every(b => b.checked)")

    press(page, "[data-testid=tree-tidy-levels-apply]")
    waited = 0
    while _level(db, murmur) != "Fact" and waited < 10000:
        page.wait_for_timeout(200)
        waited += 200
    assert [l.level_name for l in db.get_hierarchy_levels(exam.id)] == [
        "System", "Topic", "Subtopic", "Detail", "Fact"]
    assert (_level(db, valves), _level(db, disease), _level(db, murmur)) == (
        "Subtopic", "Detail", "Fact")

    assert poll(page, "!document.getElementById('tidy-levels-modal').classList.contains('active')"
                      " && document.getElementById('levels-banner').classList.contains('hidden')"), \
        "the banner stayed up after every level was added"
    # The tree was redrawn from the server, not from the stale axis cache.
    chip = (f"(() => {{ try {{ expandAll(); }} catch (e) {{}}"
            f" const el = document.querySelector('[data-testid=tree-node-content-{murmur}]"
            f" .tree-node-level'); return el ? el.textContent.trim() : null; }})()")
    waited, shown = 0, None
    while shown != "Fact" and waited < 10000:
        shown = page.eval_js(chip)
        page.wait_for_timeout(200)
        waited += 200
    assert shown == "Fact", f"Murmur's row reads {shown!r} after Tidy levels"
