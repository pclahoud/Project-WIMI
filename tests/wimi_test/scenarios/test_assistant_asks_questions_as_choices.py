"""#1193 Wave 8, in the running app: the panel's model asks two questions
with ``ask_user``, the student answers them in the carousel by KEYBOARD, and
the reflection they typed goes into an entry.

1. The model asks a single-choice question and a free-text one. The panel
   draws "WIMI has 2 questions for you", "Question 1 of 2", the first
   question only, and its options plus Other.
2. The student picks an option with the arrow keys, Tabs to Next and presses
   Enter: the second question shows and takes focus.
3. They type the reflection, Tab to Send answers and press Enter: the
   questions close with what was answered.
4. The model makes the entry with that reflection, which passes decision
   14's own-words check because the student typed it (it would be refused
   as the model's words otherwise).

The "model" is :class:`FakeModelServer`, an OpenAI-compatible server on
127.0.0.1 in this test process; nothing leaves the machine. Every press is a
real CDP key or mouse event, so the page's ``isTrusted`` check is met the
way a student meets it.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import seed_exam
from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
    tool_call_reply,
)
from _helpers.screen_driving import enable_writes
from _helpers.w114_form_ready import poll

REFLECTION = "I read past the word except in the stem."
OPEN = 'li[data-testid="assistant-questions"]:not([data-closed])'

_KEYS = {
    "Tab": ("Tab", 9, None),
    "Enter": ("Enter", 13, "\r"),
    "ArrowDown": ("ArrowDown", 40, None),
}


def _press(tab, key: str) -> None:
    code, vk, text = _KEYS[key]
    down = {"type": "keyDown" if text else "rawKeyDown", "key": key, "code": code,
            "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk}
    if text:
        down["text"] = text
    tab.Input.dispatchKeyEvent(**down)
    tab.Input.dispatchKeyEvent(type="keyUp", key=key, code=code,
                               windowsVirtualKeyCode=vk, nativeVirtualKeyCode=vk)


def _focused(tab) -> str:
    return tab_eval(tab, "(document.activeElement && document.activeElement.dataset"
                         " && document.activeElement.dataset.testid) || ''")


@pytest.mark.slow
@pytest.mark.regression
def test_the_student_answers_by_keyboard_and_their_reflection_is_kept(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W8 questions")
    session_id = seeded["session"].id

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    with FakeModelServer([
        tool_call_reply("call_1", "ask_user", {"questions": [
            {"question": "Which part did you miss?", "kind": "single",
             "options": ["The stem", "The answer choices"]},
            {"question": "In your words, why did you miss it?", "kind": "text"}]}),
        tool_call_reply("call_2", "propose_entry", {
            "review_session_id": session_id, "user_answer": "A",
            "correct_answer": "C", "reflection": REFLECTION}),
        text_reply("Logged it with your reflection."),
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
                tab.Input.insertText(text="Log the question I just missed.")
                tab_click(tab, "#assistant-send")

                # 1. drawn: two questions, the first shown.
                assert tab_poll(wimi_page, tab, f"!!document.querySelector('{OPEN}')"), (
                    tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))
                drawn = tab_eval(tab, f"""(() => {{
                    const li = document.querySelector('{OPEN}');
                    const sets = [...li.querySelectorAll('fieldset')];
                    return {{
                        title: li.querySelector('.assistant-questions-title').textContent,
                        count: li.querySelector('[data-testid="assistant-questions-count"]').textContent,
                        live: li.querySelector('[data-testid="assistant-questions-count"]')
                                .getAttribute('aria-live'),
                        shown: sets.map(f => !f.hidden),
                        legend: sets[0].querySelector('legend').textContent,
                        options: [...sets[0].querySelectorAll('label')].map(l => l.textContent),
                        group: sets[0].querySelector('[role="radiogroup"]') !== null,
                        steps: [...li.querySelectorAll('[data-testid="assistant-questions-step"]')]
                                 .map(b => b.getAttribute('aria-label')),
                    }};
                }})()""")
                assert drawn["title"] == "WIMI has 2 questions for you", drawn
                assert drawn["count"] == "Question 1 of 2" and drawn["live"] == "polite", drawn
                assert drawn["shown"] == [True, False], drawn
                assert drawn["legend"] == "Which part did you miss?", drawn
                assert drawn["options"] == ["The stem", "The answer choices", "Other"], drawn
                assert drawn["group"] is True
                assert drawn["steps"] == ["Question 1, not answered yet",
                                          "Question 2, not answered yet"], drawn

                # 2. by keyboard: pick with the arrows, Tab to Next, Enter.
                tab_click(tab, f"{OPEN} [data-testid='assistant-question-option']")
                _press(tab, "ArrowDown")
                picked = tab_eval(tab, f"[...document.querySelectorAll('{OPEN} "
                                       "[data-testid=\"assistant-question-option\"]')]"
                                       ".map(i => i.checked)")
                assert picked == [False, True], picked
                _press(tab, "Tab")
                assert _focused(tab) == "assistant-question-other-text"
                _press(tab, "Tab")
                assert _focused(tab) == "assistant-questions-next", _focused(tab)
                _press(tab, "Enter")
                assert tab_poll(wimi_page, tab,
                                f"document.querySelector('{OPEN} [data-testid=\"assistant-questions-count\"]')"
                                ".textContent === 'Question 2 of 2'")
                assert _focused(tab) == "assistant-question-text", "focus moved to the shown question"

                # 3. type the reflection, Tab to Send answers, Enter.
                tab.Input.insertText(text=REFLECTION)
                _press(tab, "Tab")
                assert _focused(tab) == "assistant-questions-back"
                _press(tab, "Tab")
                assert _focused(tab) == "assistant-questions-send", _focused(tab)
                _press(tab, "Enter")

                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-transcript').textContent"
                                ".includes('Logged it with your reflection')", timeout_ms=40000), (
                    tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))
                closed = tab_eval(tab, """(() => {
                    const li = document.querySelector('li[data-testid="assistant-questions"]');
                    return {closed: li.dataset.closed,
                            note: li.querySelector('[data-testid="assistant-questions-note"]').textContent,
                            answers: [...li.querySelectorAll('dd')].map(d => d.textContent),
                            controls: li.querySelectorAll('fieldset, button').length};
                })()""")
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")

    assert closed == {"closed": "answered", "note": "You answered.",
                      "answers": ["The answer choices", REFLECTION], "controls": 0}, closed
    rows = db.fetchall("SELECT op, status FROM assistant_proposals ORDER BY id")
    assert [(r["op"], r["status"]) for r in rows] == [("entry.create", "applied")], [
        dict(r) for r in rows]
    entries = db.fetchall("SELECT reflection FROM question_entries WHERE review_session_id = ?",
                          (session_id,))
    assert [r["reflection"] for r in entries] == [REFLECTION]
