"""Regression: a toast is announced, on every page, from one module (#417).

There were seven toast implementations and none was a live region, so no
toast -- "Relation added", a save failure, a refused subject name -- ever
reached assistive technology. Each copy also created its container together
with its first toast, so a role added there would still have lost the first
announcement. The owner's decision (2026-11-11) was to consolidate:
``toast.js`` is the one module, and its two live regions (polite
``role="status"``, assertive ``role="alert"``) are direct children of
``<body>`` from the moment it loads.

Everything here is measured through CDP's ``Accessibility.getFullAXTree``,
never by reading ``aria-*``: the attributes are exactly what stays correct
when a node has been removed from the tree (#127, #319). Two of the pages
are gated (#114, #121), and inside an ``inert`` container every node is out
of the tree whichever markup is there, so:

* the entry form is measured WHILE its gate holds (a slowed bridge widens
  the window): the regions and a toast written then are in the tree, which
  they could not be from inside the inert ``.entry-page``;
* the tree editor is measured after release, and then with its container
  re-made ``inert``, with a positive control that the page's own button
  really did leave the tree, so the toast's presence is not a tautology.

The toasts after release are raised by real input -- hit-tested
``Input.dispatchMouseEvent`` clicks on a save button with no name typed --
not by calling ``Toast``. No screen reader was run: CDP cannot observe
speech, so "it is spoken" rests on the spec, as #127 records.
"""
from __future__ import annotations

import pytest

from _helpers.a11y import ax_node, enable
from _helpers.subject_search import (
    modal_state, open_entry_form, poll, seed_exam, subject, type_query)
from _helpers.tree_details import open_tree_editor, seed_step1_roots, wait_for
from _helpers.w114_form_ready import (
    assert_slow_bridge_took, install_slow_bridge, is_inert, seed_empty_session)
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

LIVE_ROLES = ("status", "alert")
PAINTED = ("[...document.querySelectorAll('.toast-container .toast')]"
           ".map(t => t.textContent)")


def _live_regions(page: WimiPage) -> list[dict]:
    """Every exposed status/alert node and the text assistive tech gets.

    The text is the concatenation of the region's non-ignored StaticText
    descendants, which is what is read out when the region changes. Ignored
    nodes (``aria-hidden``, ``inert``) contribute nothing, so a region
    swallowed by an inert container reads as absent rather than as empty.
    """
    page.tab.Accessibility.enable()
    nodes = page.tab.Accessibility.getFullAXTree().get("nodes") or []
    by_id = {n["nodeId"]: n for n in nodes}

    def text(node: dict) -> str:
        out = []
        for cid in node.get("childIds") or []:
            child = by_id.get(cid)
            if not child or child.get("ignored"):
                continue
            if (child.get("role") or {}).get("value") == "StaticText":
                out.append((child.get("name") or {}).get("value") or "")
            else:
                out.append(text(child))
        return " ".join(s for s in out if s)

    found = []
    for n in nodes:
        role = (n.get("role") or {}).get("value")
        if role not in LIVE_ROLES or n.get("ignored"):
            continue
        props = {p["name"]: (p.get("value") or {}).get("value")
                 for p in n.get("properties") or []}
        found.append({"role": role, "live": props.get("live"),
                      "text": text(n)})
    return found


def _announced(page: WimiPage, needle: str, *, timeout_ms: int = 5000):
    """The live region whose text contains ``needle``, once it appears."""
    return poll(page, lambda: next(
        (r for r in _live_regions(page) if needle in r["text"]), None),
        lambda r: r is not None, timeout_ms=timeout_ms)


def _regions_are_body_children(page: WimiPage) -> dict:
    return page.eval_js(
        "(() => { const r = [...document.querySelectorAll('.wimi-toast-announcer')];"
        " return { count: r.length,"
        "   allBodyChildren: r.every(e => e.parentElement === document.body),"
        "   noneInert: r.every(e => !e.closest('[inert]')),"
        "   display: r.map(e => getComputedStyle(e).display),"
        "   visibility: r.map(e => getComputedStyle(e).visibility) }; })()")


# ------------------------------------------------------------- entry form


@pytest.mark.slow
@pytest.mark.regression
def test_the_entry_forms_toast_regions_are_heard_while_the_gate_holds(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    session_id = seed_empty_session(wimi_session.user.db, name="W417 gate")
    install_slow_bridge(wimi_page)
    wimi_page.goto("entry-form", query={"session_id": session_id},
                   wait_for_bridge=False)
    assert poll(wimi_page, lambda: is_inert(wimi_page), lambda v: v is True,
                timeout_ms=20000), "never observed the entry form gated"
    assert_slow_bridge_took(wimi_page)

    # The regions exist before anything has toasted.
    placed = _regions_are_body_children(wimi_page)
    assert placed["count"] == 2 and placed["allBodyChildren"] \
        and placed["noneInert"], placed
    assert "none" not in placed["display"] \
        and "hidden" not in placed["visibility"], (
        f"a toast region is hidden in a way that removes it from the "
        f"accessibility tree (#127): {placed!r}")
    roles = sorted(r["role"] for r in _live_regions(wimi_page)
                   if r["live"] in ("polite", "assertive"))
    assert "alert" in roles and roles.count("status") >= 1, (
        f"while the gate holds the toast regions must already be in the "
        f"accessibility tree; exposed live regions were {roles!r}")

    # An init that fails part-way toasts while the form is still gated;
    # that toast has to be heard although the page behind it is not.
    wimi_page.eval_js("Toast.error('W417 during the gate', 'still heard')")
    assert is_inert(wimi_page), "the gate released before the probe; widen it"
    got = _announced(wimi_page, "W417 during the gate")
    assert got and got["role"] == "alert" and got["live"] == "assertive", (
        f"an error toast written while the form is gated is not an exposed "
        f"assertive alert: {got!r}; regions {_live_regions(wimi_page)!r}")


@pytest.mark.slow
@pytest.mark.regression
def test_a_refused_quick_add_is_announced_as_an_alert(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam_name = "W417 Quick Add"
    _exam, _axis, session_id = seed_exam(db, exam_name)
    subject(db, exam_name, "Cardiology", level="System")
    open_entry_form(wimi_page, session_id)
    assert not is_inert(wimi_page), "the form should be released by now"

    # Real input: open Quick Add from the search box, clear the name, press
    # Create & Select. The page answers with Toast.error('Required', ...).
    type_query(wimi_page, "primary", "Zzw417")
    wimi_page.locator(testid="entry-form-subject-create-primary").click()
    poll(wimi_page, lambda: modal_state(wimi_page), lambda m: m and m["open"])
    wimi_page.locator(testid="entry-form-quick-add-name-input").fill("")
    wimi_page.locator(testid="entry-form-quick-add-save-button").click()

    got = _announced(wimi_page, "Please enter a subject name")
    assert got is not None, (
        f"the 'Required' toast never reached a live region; regions "
        f"{_live_regions(wimi_page)!r}")
    assert got["role"] == "alert" and got["live"] == "assertive", got
    assert got["text"] == "Required. Please enter a subject name", got
    painted = wimi_page.eval_js(
        "[...document.querySelectorAll('.toast-container .toast')]"
        ".some(t => t.textContent.includes('Please enter a subject name'))")
    assert painted, "the toast was announced but never painted"


@pytest.mark.slow
@pytest.mark.regression
def test_a_toast_told_not_to_announce_is_painted_and_silent(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    """The relation proposals' path (#397): the status region owns the result.

    question_entry.js's ``notify`` paints with ``announce: false``. The
    positive control -- the same call announcing -- is what makes the
    silence mean something.
    """
    db = wimi_session.user.db
    exam_name = "W417 Silent"
    _exam, _axis, session_id = seed_exam(db, exam_name)
    subject(db, exam_name, "Cardiology", level="System")
    open_entry_form(wimi_page, session_id)

    wimi_page.eval_js("WimiToast.show({ type: 'success', title: 'W417 quiet',"
                      " message: 'painted only', announce: false })")
    wimi_page.eval_js("WimiToast.show({ type: 'success', title: 'W417 loud',"
                      " message: 'control' })")
    assert _announced(wimi_page, "W417 loud") is not None, (
        "the control toast was never announced, so silence proves nothing")
    assert not any("W417 quiet" in r["text"] for r in _live_regions(wimi_page))
    assert wimi_page.eval_js(
        "[...document.querySelectorAll('.toast')]"
        ".some(t => t.textContent.includes('W417 quiet'))"), (
        "the silent toast must still be painted")


# ------------------------------------------------------------ tree editor


@pytest.mark.slow
@pytest.mark.regression
def test_the_tree_editors_toast_is_announced_and_survives_the_gate(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    seeded = seed_step1_roots(wimi_session.user.db, "W417 Tree")
    open_tree_editor(wimi_page, seeded["exam"].id)
    placed = _regions_are_body_children(wimi_page)
    assert placed["count"] == 2 and placed["allBodyChildren"], placed

    # Real input: Add Subject, then Add with no name -> Toast.warning.
    wimi_page.locator(testid="tree-add-root").click()
    wait_for(wimi_page, "document.getElementById('node-modal')"
                        ".classList.contains('active')",
             what="the Add Subject dialog")
    # The dialog animates in; a press during it can land on the backdrop
    # and emit no click at all (#117's class). Let it settle first.
    wimi_page.wait_for_timeout(500)
    wimi_page.locator(testid="tree-node-modal-save").click()
    got = _announced(wimi_page, "Please enter a subject name")
    assert got is not None, (
        f"the tree editor's 'Required' toast never reached a live region; "
        f"regions {_live_regions(wimi_page)!r}; painted "
        f"{wimi_page.eval_js(PAINTED)!r}")
    assert got["role"] == "status" and got["live"] == "polite", got
    wimi_page.locator(testid="tree-node-modal-cancel").click()

    # Re-gate the page and toast again. Positive control first: the page's
    # own Add Subject button must really leave the tree under `inert`.
    def add_button_exposed() -> bool:
        node = ax_node(wimi_page, "#btn-add-root")
        return bool(node["found"] and not node["ignored"])

    enable(wimi_page)
    # The dialog's background hiding is lifted as it closes, so wait for it.
    assert poll(wimi_page, add_button_exposed, lambda v: v is True) is True, (
        "control: Add Subject should be exposed once the dialog has closed")
    wimi_page.eval_js(
        "document.querySelector('[data-page-gated]').setAttribute('inert', '')")
    try:
        assert poll(wimi_page, add_button_exposed, lambda v: v is False) is False, (
            "control: inert did not remove the page from the tree, so the "
            "next assertion would be a tautology")
        wimi_page.eval_js("Toast.info('W417 behind the gate', 'still heard')")
        got = _announced(wimi_page, "W417 behind the gate")
        assert got and got["role"] == "status", (
            f"a toast written while the tree editor is inert is not in the "
            f"accessibility tree: {got!r}")
    finally:
        wimi_page.eval_js(
            "document.querySelector('[data-page-gated]').removeAttribute('inert')")
