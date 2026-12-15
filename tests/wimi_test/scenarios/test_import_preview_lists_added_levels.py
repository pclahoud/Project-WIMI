"""Regression: the import preview names the levels a file adds (#1159 Wave 1).

Owner, #1159 decision 1: level names an outline uses that the exam's list
does not have are added to the list, "in the order they appear, so 'one
level deeper' always exists". The import is a merge behind a preview (#67),
so what it does to the list has to be in the preview before the student
presses Import: each new level and where it goes, a nesting that goes
against the list's order, and a name too long to be listed.

Like ``test_whole_exam_preview_reports_axes.py``, these read the panel's
``textContent`` for the facts rather than its markup, through the real
``previewSubjectHierarchyImport`` slot and the page's own
``renderImportMergePlan``. The apply goes through the real
``importSubjectHierarchy`` slot and is checked in the database, because
"the preview said so" is only worth something if the import then does it.
"""

from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

_RUNNER = """
window.__w1159 = async function (examId, file) {
    const plan = await window.api.previewSubjectHierarchyImport(examId, file);
    const host = document.createElement('div');
    host.innerHTML = window.renderImportMergePlan(plan);
    return {
        text: host.textContent.replace(/\\s+/g, ' ').trim(),
        levelNotes: Array.from(host.querySelectorAll('.import-plan-levels')).map(
            // The note's words, without its icon.
            el => el.lastElementChild.textContent.replace(/\\s+/g, ' ').trim()),
        injected: !!host.querySelector('img'),
        levels: plan.levels,
    };
};
true
"""


@pytest.fixture
def preview(wimi_session: WimiTestSession, wimi_page: WimiPage):
    db = wimi_session.user.db
    db.create_exam_context(exam_name="Issue 1159", exam_description="levels",
                           hierarchy_levels=["System", "Category", "Topic"])
    exam_id = db.get_exam_context_by_name("Issue 1159").id
    db.conn.commit()

    wimi_page.goto("tree-editor", query={"exam_id": exam_id})
    for _ in range(60):
        if wimi_page.eval_js("!!(window.renderImportMergePlan && window.api)"):
            wimi_page.eval_js(_RUNNER)
            break
        wimi_page.wait_for_timeout(100)
    else:
        raise AssertionError("the preview renderer never loaded")

    def run(file_obj):
        return wimi_page.eval_js(
            f"window.__w1159({exam_id}, {json.dumps(json.dumps(file_obj))})",
            await_promise=True)

    def apply(file_obj):
        return wimi_page.eval_js(
            f"window.api.importSubjectHierarchy({exam_id}, "
            f"{json.dumps(json.dumps(file_obj))})",
            await_promise=True)

    def levels():
        return [lvl.level_name for lvl in db.get_hierarchy_levels(exam_id)]

    run.apply = apply
    run.levels = levels
    return run


def _outline():
    return {"root_nodes": [
        {"name": "Cardio", "level_type": "System", "children": [
            {"name": "Heart", "level_type": "Category", "children": [
                {"name": "Valves", "level_type": "Subcategory", "children": [
                    {"name": "Mitral", "level_type": "Topic"}]}]}]}]}


@pytest.mark.slow
@pytest.mark.regression
def test_the_preview_names_each_added_level_and_where_it_goes(preview):
    out = preview(_outline())

    assert out["levels"]["added"] == [
        {"name": "Subcategory", "after": "Category", "before": "Topic"}]
    assert ("Levels added to this exam's list: Subcategory (after Category)."
            in out["levelNotes"]), out["levelNotes"]
    # Nothing is written by a preview.
    assert preview.levels() == ["System", "Category", "Topic"]


@pytest.mark.slow
@pytest.mark.regression
def test_the_import_then_adds_exactly_what_the_preview_said(preview):
    shown = preview(_outline())["levels"]

    result = preview.apply(_outline())

    assert [a["name"] for a in result["levels_added"]] == ["Subcategory"]
    assert preview.levels() == shown["order"] == [
        "System", "Category", "Subcategory", "Topic"]


@pytest.mark.slow
@pytest.mark.regression
def test_a_file_using_only_listed_levels_shows_no_level_note(preview):
    """Negative control: the note is about the file, not always on."""
    out = preview({"root_nodes": [
        {"name": "Cardio", "level_type": "System", "children": [
            {"name": "Heart", "level_type": "category"}]}]})

    assert out["levelNotes"] == []
    assert out["levels"]["added"] == []


@pytest.mark.slow
@pytest.mark.regression
def test_a_contradicting_nesting_and_an_overlong_name_are_said(preview):
    long_name = "L" * 51
    out = preview({"root_nodes": [
        {"name": "T", "level_type": "Topic", "children": [
            {"name": "C", "level_type": "Category"},
            {"name": "X", "level_type": long_name}]}]})

    text = " ".join(out["levelNotes"])
    assert "puts Category under Topic once" in text, text
    assert "That order is kept." in text
    assert f"The level {long_name} is not added to this exam's list" in text
    assert "Its subjects still import with it." in text


@pytest.mark.slow
@pytest.mark.regression
def test_a_level_name_from_the_file_is_drawn_as_text(preview):
    """A file is somebody else's text: its level names are escaped."""
    out = preview({"root_nodes": [
        {"name": "Cardio", "level_type": "System", "children": [
            {"name": "Heart", "level_type": "<img src=x onerror=1>"}]}]})

    assert not out["injected"], "a level name from the file became markup"
    assert "<img src=x onerror=1>" in " ".join(out["levelNotes"])


@pytest.mark.slow
@pytest.mark.regression
def test_a_whole_exam_file_shows_its_levels_once(preview):
    """One list for every axis: the note appears once, at the top."""
    out = preview({"dimensions": [
        {"name": "System", "display_order": 1, "root_nodes": [
            {"name": "Cardio", "level_type": "System", "children": [
                {"name": "Heart", "level_type": "Domain"}]}]},
        {"name": "Task", "display_order": 2, "root_nodes": [
            {"name": "Dx", "level_type": "System", "children": [
                {"name": "Ddx", "level_type": "Domain"}]}]},
    ]})

    assert [a["name"] for a in out["levels"]["added"]] == ["Domain"]
    added_notes = [n for n in out["levelNotes"] if n.startswith("Levels added")]
    assert added_notes == ["Levels added to this exam's list: Domain (after System)."]
