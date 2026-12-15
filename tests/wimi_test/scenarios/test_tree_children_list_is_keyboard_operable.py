"""#304: the details panel's Children list is a list of real controls.

What was wrong
--------------
``renderChildrenList`` rendered each child as::

    <div class="child-item" onclick="selectNode(id); toggleNode(parent, true);">

No role, no ``tabindex``. Measured on Windows with real OS Tabs (#304
comment #5038): the panel's tab order went ``+ Add parent`` ... ``Manage
Aliases``, ``+ Add Child``, ``Delete`` and then ``BODY``, skipping all five
child rows between Manage Aliases and Add Child. A keyboard user could not
open a child from the panel at all.

#304's other parts were fixed earlier: the tree rows and entry dots in PR
#328 (``2042790``), the Exam Overview legend through #346 replacing it
(PR #359). This is the last part.

Why these assertions
--------------------
``el.click()`` fires the old ``onclick`` on a ``<div>`` that is not
focusable, so it passes against the bug. Reach is a real
``Input.dispatchKeyEvent`` Tab walk; activation is a real Enter and a real
Space; and both are asserted by **consequence** -- the child selected and
its name heading the details panel. Role and name come from the AX tree,
not from attributes.
"""

from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers import a11y
from _helpers.tree_details import open_tree_editor, select_subject, wait_for


def _seed(wimi_session: WimiTestSession) -> dict:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W304 Children",
                                  exam_description="")
    parent = db.create_subject_node(
        exam_context=exam.exam_name, name="Cardiovascular System",
        level_type="System", exam_weight_low=9.0, exam_weight_high=13.0,
        sort_order=1).id
    first = db.create_subject_node(
        exam_context=exam.exam_name, name="Hypertension", level_type="Topic",
        parent_id=parent, exam_weight_low=2.0, exam_weight_high=4.0,
        sort_order=1).id
    second = db.create_subject_node(
        exam_context=exam.exam_name, name="Heart Failure", level_type="Topic",
        parent_id=parent, sort_order=2).id
    return {"exam": exam, "parent": parent, "first": first, "second": second}


def _panel_title(page: WimiPage) -> str:
    return page.eval_js(
        "(() => { const t = document.getElementById('detail-name');"
        " return t ? t.textContent.trim() : ''; })()")


def _details_name(page: WimiPage, node_id: int) -> bool:
    return page.eval_js(
        "(() => { const p = document.querySelector('.details-panel');"
        f" const n = TreeState.flatNodes.get({node_id});"
        " return !!p && !!n && (p.innerText || '').includes(n.name); })()")


@pytest.mark.slow
@pytest.mark.regression
def test_a_child_row_is_reachable_and_opens_the_child_by_keyboard(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    # ---- Arrange ------------------------------------------------------
    seeded = _seed(wimi_session)
    first, second = seeded["first"], seeded["second"]
    open_tree_editor(wimi_page, seeded["exam"].id)
    select_subject(wimi_page, seeded["parent"])

    rows = wimi_page.eval_js(
        "document.querySelectorAll('#children-list .child-item').length")
    assert rows == 2, f"arrange is void: {rows} child rows, expected 2"

    # ---- Assert 1: a real Tab walk lands on a child row ---------------
    #
    # Start the walk from the control just above the list, so the presses
    # measure the panel and not the whole tree pane in front of it.
    wimi_page.eval_js(
        "document.querySelector('[data-testid=\"tree-children-list\"]')"
        ".closest('.details-section').scrollIntoView({block: 'center'})")
    a11y.start_tab_walk(wimi_page)
    stop = a11y.walk_to(
        wimi_page,
        lambda s: s.get("testid") == f"tree-child-item-{first}",
        presses=80)
    if stop is None:
        a11y.start_tab_walk(wimi_page)
        order = a11y.summarise(a11y.tab_walk(wimi_page, presses=80))
        raise AssertionError(
            f"#304: no Tab press reached the first Children row. The tab "
            f"order was: {order}. `el.click()` on the old <div> would still "
            f"have worked, which is why this is measured with real Tabs.")
    assert a11y.has_focus_ring(stop), (
        f"the child row takes focus with no visible indicator: {stop!r}")

    # ---- Assert 2: exposed as a button named for the child -----------
    a11y.enable(wimi_page)
    node = a11y.ax_node(wimi_page, f'[data-testid="tree-child-item-{first}"]')
    assert node["role"] == "button", (
        f"#304: the child row is not exposed as a control: "
        f"{a11y.describe(node)}")
    assert "Hypertension" in node["name"], (
        f"#304: the child row does not announce its subject: "
        f"{a11y.describe(node)}")

    # ---- Assert 3: Enter opens the child (by consequence) -------------
    holding = a11y.active_element(wimi_page)
    assert holding.get("testid") == f"tree-child-item-{first}", (
        f"the probe lost the row before Enter (focus is on "
        f"{holding.get('testid') or holding['tag']})")
    a11y.real_key(wimi_page, "Enter", settle_ms=800)
    assert wimi_page.eval_js("TreeState.selectedNodeId") == first, (
        "#304: Enter on the focused child row did not select the child")
    wait_for(wimi_page, f"document.getElementById('detail-name')"
                        f" && document.getElementById('detail-name')"
                        f".textContent.includes('Hypertension')",
             what="the details panel to show the child")
    assert _details_name(wimi_page, first), (
        "#304: Enter selected the child but the details panel does not "
        f"name it (title {_panel_title(wimi_page)!r})")

    # The pressed button is destroyed by the re-render; focus must not fall
    # to <body>, or the route works exactly once.
    after = a11y.active_element(wimi_page)
    assert after["tag"] != "BODY", (
        "#304: after Enter the keyboard user is dropped on <body> -- the "
        "pressed row was re-rendered away and focus went nowhere")

    # ---- Assert 4: Space does it too ----------------------------------
    #
    # A native <button> gets Space from the browser; a role="button" div
    # does not, so this is what distinguishes the two implementations.
    select_subject(wimi_page, seeded["parent"])
    a11y.start_tab_walk(wimi_page)
    stop = a11y.walk_to(
        wimi_page,
        lambda s: s.get("testid") == f"tree-child-item-{second}",
        presses=80)
    assert stop is not None, "the second child row is not in the tab order"
    a11y.real_key(wimi_page, " ", settle_ms=800)
    assert wimi_page.eval_js("TreeState.selectedNodeId") == second, (
        "#304: Space on the focused child row did not select the child")
    assert _details_name(wimi_page, second), (
        "#304: Space selected the child but the details panel does not "
        "name it")
