"""#1117 Wave 2 (owner decision 6): a removal asks first, in the running app.

The model in the panel calls a real ``propose_subject_archive``. WIMI does
not archive anything: the proposals dialog opens BY ITSELF over the page in
view (the dashboard, which links none of the cards' files), titled for the
removal and showing only that card, and the tool waits. The student's
hit-tested Accept in the dialog archives the subject, and only then does the
tool answer, so the panel's row says the student accepted it.

The "model" is :class:`FakeModelServer` on 127.0.0.1 in this process.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
    tool_call_reply,
)
from _helpers.screen_driving import enable_writes
from _helpers.w114_form_ready import poll

DIALOG = "[data-testid=proposals-dialog]"


def _model_heard_back(page: WimiPage, model, timeout_ms: int = 30000) -> bool:
    """Wait for the model's second request, which carries the tool's answer.
    The transcript's row is drawn from the tool's result, which can land a
    moment before the panel sends that answer on, so reading
    ``model.requests[1]`` straight after the row raced (#1162 Wave 1, seen
    once under load)."""
    waited = 0
    while len(model.requests) < 2 and waited < timeout_ms:
        page.wait_for_timeout(100)
        waited += 100
    return len(model.requests) >= 2


@pytest.mark.slow
@pytest.mark.regression
def test_an_archive_opens_the_dialog_by_itself_and_waits_for_accept(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W2 removal", exam_description="",
                                  hierarchy_levels=["System"])
    renal = db.create_subject_node(exam_context=exam.exam_name, name="Renal",
                                   level_type="System")
    db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                           level_type="System")

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                " && !document.querySelector('[data-page-gated][inert]')")
    wimi_page.eval_js("window.__stillHere = 1; true")

    with FakeModelServer([
        tool_call_reply("call_1", "propose_subject_archive", {"subject_id": renal.id}),
        text_reply("The student decided about Renal."),
    ]) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings("
                     + json.dumps({"provider": "local", "model": "fake-model",
                                   "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab,
                                "!document.querySelector('.assistant-page').hasAttribute('inert')"
                                " && document.getElementById('assistant-problem').hidden")
                tab_click(tab, "#assistant-message")
                tab.Input.insertText(text="Archive Renal, I dropped it.")
                tab_click(tab, "#assistant-send")

                # The dialog opens by itself, with the one card.
                assert poll(wimi_page, f"!!document.querySelector('{DIALOG} .proposal-card')",
                            timeout_ms=30000), "no dialog opened for the removal"
                [row] = db.fetchall("SELECT id, op, status FROM assistant_proposals")
                assert (row["op"], row["status"]) == ("subject.archive", "pending")
                shown = wimi_page.eval_js(f"""(() => {{
                    const cards = document.querySelectorAll('{DIALOG} .proposal-card');
                    return {{ ids: Array.from(cards).map(c => Number(c.dataset.proposalId)),
                              title: document.getElementById('proposals-dialog-title').textContent,
                              accept: !!document.querySelector('{DIALOG} [data-action=accept]') }};
                }})()""")
                assert shown == {"ids": [row["id"]], "accept": True,
                                 "title": "The assistant asks to remove this"}, shown
                # Nothing is archived while it waits, and the turn is still on.
                assert db.fetchone("SELECT status FROM subject_nodes WHERE id = ?",
                                   (renal.id,))["status"] == "active"
                assert len(model.requests) == 1, "the tool answered before the student did"

                wimi_page.locator(css=f"{DIALOG} [data-action=\"accept\"]").click()
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-transcript').textContent"
                                ".includes('You accepted a removal')", timeout_ms=30000), (
                    tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))
                assert _model_heard_back(wimi_page, model), \
                    "the tool's answer never reached the model"
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
        reply = json.loads(model.requests[1]["body"]["messages"][-1]["content"])
        assert reply["status"] == "applied" and reply["asked_first"] is True, reply

    assert db.fetchone("SELECT status FROM subject_nodes WHERE id = ?",
                       (renal.id,))["status"] != "active"
    assert wimi_page.eval_js("window.__stillHere === 1"), "the main view navigated away"


@pytest.mark.slow
@pytest.mark.regression
def test_taking_away_a_parent_asks_first_and_accept_removes_the_link(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    """#1162 Wave 1: ``propose_subject_remove_parent`` removes a link, so it
    asks the same way. The dialog shows that one card; the link is still
    there while it waits; the student's hit-tested Accept removes it and
    re-files the entry pinned under it to the main parent."""
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W1162 removal", exam_description="",
                                  hierarchy_levels=["System", "Topic"])
    cardio = db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                                    level_type="System")
    renal = db.create_subject_node(exam_context=exam.exam_name, name="Renal",
                                   level_type="System")
    chf = db.create_subject_node(exam_context=exam.exam_name, name="CHF",
                                 level_type="Topic", parent_id=cardio.id)
    db.add_edge(renal.id, chf.id)
    session = db.create_review_session(exam_context_id=exam.id, total_questions=10,
                                       total_incorrect=1, session_name="W1162")
    entry = db.create_question_entry(review_session_id=session.id, user_answer="A",
                                     correct_answer="B", primary_subject_ids=[chf.id])
    db.set_entry_primary_parent(entry.id, chf.id, renal.id)

    def link():
        return db.fetchone("SELECT 1 FROM subject_edges WHERE parent_id = ? AND child_id = ?",
                           (renal.id, chf.id))

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                " && !document.querySelector('[data-page-gated][inert]')")

    with FakeModelServer([
        tool_call_reply("call_1", "propose_subject_remove_parent",
                        {"subject_id": chf.id, "parent_id": renal.id}),
        text_reply("The student decided about the link."),
    ]) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings("
                     + json.dumps({"provider": "local", "model": "fake-model",
                                   "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab,
                                "!document.querySelector('.assistant-page').hasAttribute('inert')"
                                " && document.getElementById('assistant-problem').hidden")
                tab_click(tab, "#assistant-message")
                tab.Input.insertText(text="Take CHF out from under Renal.")
                tab_click(tab, "#assistant-send")

                assert poll(wimi_page, f"!!document.querySelector('{DIALOG} .proposal-card')",
                            timeout_ms=30000), "no dialog opened for the removal"
                [row] = db.fetchall("SELECT id, op, status FROM assistant_proposals")
                assert (row["op"], row["status"]) == ("subject.remove_parent", "pending")
                ids = wimi_page.eval_js(
                    f"Array.from(document.querySelectorAll('{DIALOG} .proposal-card'))"
                    ".map(c => Number(c.dataset.proposalId))")
                assert ids == [row["id"]], ids
                assert link() is not None, "the link went before the student answered"
                assert len(model.requests) == 1, "the tool answered before the student did"

                # A hit-tested press, never el.click() (#117, #114).
                wimi_page.locator(css=f"{DIALOG} [data-action=\"accept\"]").click()
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-transcript').textContent"
                                ".includes('You accepted a removal')", timeout_ms=30000), (
                    tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))
                assert _model_heard_back(wimi_page, model), \
                    "the tool's answer never reached the model"
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
        reply = json.loads(model.requests[1]["body"]["messages"][-1]["content"])
        assert reply["status"] == "applied" and reply["asked_first"] is True, reply

    assert link() is None
    assert db.fetchone("SELECT primary_parent_id FROM entry_subject_mappings"
                       " WHERE question_entry_id = ? AND subject_node_id = ?",
                       (entry.id, chf.id))["primary_parent_id"] == cardio.id


@pytest.mark.slow
@pytest.mark.regression
def test_removing_a_level_asks_which_level_its_subjects_move_to(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    """#1159 Wave 4 (decision 6): ``propose_level_remove`` asks first, and
    the dialog's card asks the student which level the level's subjects
    move to. The assistant's suggestion is shown, never chosen; an Accept
    with no choice removes nothing and the card stays; the student's
    keyboard choice on the focused select and a hit-tested Accept remove
    the level and move its subject."""
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W1159 level removal", exam_description="",
                                  hierarchy_levels=["System", "Topic", "Detail"])
    valves = db.create_subject_node(exam_context=exam.exam_name, name="Valves",
                                    level_type="Detail").id

    def levels():
        return [lvl.level_name for lvl in db.get_hierarchy_levels(exam.id)]

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                " && !document.querySelector('[data-page-gated][inert]')")
    select = f"{DIALOG} select[data-field-key=\"move_to\"]"
    accept = f"{DIALOG} [data-action=\"accept\"]"

    with FakeModelServer([
        tool_call_reply("call_1", "propose_level_remove",
                        {"exam_context_id": exam.id, "level": "Detail",
                         "suggest_move_to": "Topic"}),
        text_reply("The student chose where Valves goes."),
    ]) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings("
                     + json.dumps({"provider": "local", "model": "fake-model",
                                   "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab,
                                "!document.querySelector('.assistant-page').hasAttribute('inert')"
                                " && document.getElementById('assistant-problem').hidden")
                tab_click(tab, "#assistant-message")
                tab.Input.insertText(text="Remove the Detail level.")
                tab_click(tab, "#assistant-send")

                assert poll(wimi_page, f"!!document.querySelector('{select}')",
                            timeout_ms=30000), "the dialog did not ask which level"
                [row] = db.fetchall("SELECT id, op, status FROM assistant_proposals")
                assert (row["op"], row["status"]) == ("levels.remove", "pending")
                assert wimi_page.eval_js(f"document.querySelector('{select}').value") == ""
                assert "Topic" in wimi_page.eval_js(f"document.querySelector('{DIALOG}')"
                                                    ".textContent")
                assert levels() == ["System", "Topic", "Detail"]

                # Accept with no choice: refused, nothing removed, card stays.
                wimi_page.locator(css=accept).click()
                assert poll(wimi_page, f"document.querySelector('{DIALOG}').textContent"
                                       ".includes('Choose which level')", timeout_ms=10000)
                assert levels() == ["System", "Topic", "Detail"]
                assert len(model.requests) == 1, "the tool answered before the student did"

                # The student's choice, from the keyboard: two steps down is Topic.
                wimi_page.eval_js(f"document.querySelector('{select}').focus(); true")
                for _ in range(2):
                    for kind in ("rawKeyDown", "keyUp"):
                        wimi_page.tab.Input.dispatchKeyEvent(
                            type=kind, key="ArrowDown", code="ArrowDown",
                            windowsVirtualKeyCode=40, nativeVirtualKeyCode=40)
                    wimi_page.wait_for_timeout(80)
                assert wimi_page.eval_js(f"document.querySelector('{select}').value") == "Topic"
                wimi_page.locator(css=accept).click()
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-transcript').textContent"
                                ".includes('You accepted a removal')", timeout_ms=30000), (
                    tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))
                assert _model_heard_back(wimi_page, model), \
                    "the tool's answer never reached the model"
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
        reply = json.loads(model.requests[1]["body"]["messages"][-1]["content"])
        assert reply["status"] == "applied" and reply["asked_first"] is True, reply

    assert levels() == ["System", "Topic"]
    assert db.fetchone("SELECT level_type FROM subject_nodes WHERE id = ?",
                       (valves,))["level_type"] == "Topic"
