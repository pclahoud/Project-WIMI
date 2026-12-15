"""#1193 Wave 10, in the running app: a turn's changes, listed in the panel.

The model in the panel renames two subjects with a real
``propose_subject_rename``. When the turn ends, the conversation shows one
block:

1. "The 2 changes this turn made", each change's sentence, its status in
   words ("Made."), and the field it changed as words a screen reader reads:
   "Name", "Before: Renal", "After: Kidney". Each has "Undo this change", and
   the block has "Undo all of this turn".
2. The first row's Undo, pressed by a real (hit-tested, trusted) click,
   renames that subject back, and that row now says "Undone." with no Undo.
3. "Undo all of this turn", pressed the same way, undoes what is left, and
   with nothing left to undo the button is no longer drawn.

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

BLOCK = "document.querySelector('[data-testid=\"assistant-turn-changes\"]')"

_DRAWN = """(() => {
    const block = document.querySelector('[data-testid="assistant-turn-changes"]');
    if (!block) return null;
    const rows = [...block.querySelectorAll('[data-testid="assistant-turn-change"]')];
    return {
        title: (block.querySelector('h2') || {}).textContent,
        rows: rows.map(r => ({
            status: r.querySelector('[data-testid="assistant-turn-change-status"]').textContent,
            fields: [...r.querySelectorAll('dt')].map(dt => dt.textContent),
            values: [...r.querySelectorAll('dd')].map(dd => dd.textContent),
            undo: !!r.querySelector('[data-testid="assistant-turn-change-undo"]'),
        })),
        undoAll: !!block.querySelector('[data-testid="assistant-turn-undo-all"]'),
        message: (block.querySelector('[data-testid="assistant-turn-changes-message"]') || {}).textContent,
    };
})()"""


def _name(db, subject_id: int) -> str:
    return db.fetchone("SELECT name FROM subject_nodes WHERE id = ?", (subject_id,))["name"]


def _press(tab, selector: str) -> None:
    tab_eval(tab, f"document.querySelector({json.dumps(selector)})"
                  ".scrollIntoView({block: 'center'})")
    tab_click(tab, selector)


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_lists_a_turns_changes_and_undoes_them(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W10 turn changes", exam_description="",
                                  hierarchy_levels=["System"])
    renal = db.create_subject_node(exam_context=exam.exam_name, name="Renal",
                                   level_type="System")
    lungs = db.create_subject_node(exam_context=exam.exam_name, name="Pulmonary",
                                   level_type="System", sort_order=2)

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    with FakeModelServer([
        tool_call_reply("call_1", "propose_subject_rename",
                        {"subject_id": renal.id, "name": "Kidney"}),
        tool_call_reply("call_2", "propose_subject_rename",
                        {"subject_id": lungs.id, "name": "Lungs"}),
        text_reply("Renamed both."),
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
                tab.Input.insertText(text="Rename Renal to Kidney and Pulmonary to Lungs.")
                tab_click(tab, "#assistant-send")
                assert tab_poll(wimi_page, tab,
                                f"!!{BLOCK} && {BLOCK}.querySelectorAll("
                                "'[data-testid=\"assistant-turn-change\"]').length === 2",
                                timeout_ms=40000), (
                    tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))

                # 1. listed, field by field, in words.
                drawn = tab_eval(tab, _DRAWN)
                assert drawn["title"] == "The 2 changes this turn made", drawn
                assert [r["status"] for r in drawn["rows"]] == ["Made.", "Made."], drawn
                assert drawn["rows"][0]["fields"] == ["Name"], drawn
                assert drawn["rows"][0]["values"] == ["Before: RenalAfter: Kidney"], drawn
                assert drawn["rows"][1]["values"] == ["Before: PulmonaryAfter: Lungs"], drawn
                assert all(r["undo"] for r in drawn["rows"]) and drawn["undoAll"], drawn
                assert (_name(db, renal.id), _name(db, lungs.id)) == ("Kidney", "Lungs")

                # 2. one row's own Undo, by a trusted click.
                _press(tab, "[data-testid='assistant-turn-change'] "
                            "[data-testid='assistant-turn-change-undo']")
                assert tab_poll(wimi_page, tab,
                                f"{BLOCK} && {BLOCK}.textContent.includes('Undid 1 change.')"), (
                    tab_eval(tab, _DRAWN))
                after_one = tab_eval(tab, _DRAWN)
                assert [r["status"] for r in after_one["rows"]] == ["Undone.", "Made."], after_one
                assert [r["undo"] for r in after_one["rows"]] == [False, True], after_one
                assert after_one["undoAll"] is True, after_one
                assert (_name(db, renal.id), _name(db, lungs.id)) == ("Renal", "Lungs")

                # 3. Undo all of this turn undoes the rest; the button goes.
                _press(tab, "[data-testid='assistant-turn-undo-all']")
                assert tab_poll(wimi_page, tab,
                                f"{BLOCK} && !{BLOCK}.querySelector("
                                "'[data-testid=\"assistant-turn-undo-all\"]')"), tab_eval(tab, _DRAWN)
                after_all = tab_eval(tab, _DRAWN)
                assert [r["status"] for r in after_all["rows"]] == ["Undone.", "Undone."], after_all
                assert after_all["message"] == "Undid 1 change.", after_all
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")

    assert (_name(db, renal.id), _name(db, lungs.id)) == ("Renal", "Pulmonary")
