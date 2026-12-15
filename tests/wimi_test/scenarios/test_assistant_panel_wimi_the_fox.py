"""#1090: the assistant is WIMI the Fox, drawn in the real panel.

Owner, 2026-11-21: the panel is titled WIMI and replies are WIMI's; each
action is "Wimi the Fox doing different actions and different words
detailing what Wimi is doing", and the plain result line stays.

The rows are driven through running, done and refused by handing the
panel's own event handler (``window.AssistantPanel.onEvent``) the events the
job emits, built by the same functions the job calls
(``running_action``/``finished_action``/``describe_call``), so the pieces are
the real ones and the timing is the test's. ``test_assistant_panel_action_rows``
covers a refused row reached through a real turn.

Three things are measured rendered, at the 1130x689 reference window:

* the pose and the words of each state, the status line's step text, and
  the state said in text;
* motion: a running fox has running animations and a finished one none, and
  with ``prefers-reduced-motion: reduce`` emulated (CDP
  ``Emulation.setEmulatedMedia``) a running fox has none either;
* the error mark is painted in the theme's ``--color-error`` on all six
  themes.

Set ``WIMI_FOX_SHOTS`` to a directory to keep screenshots of the panel on
the default and Midnight themes.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from app.assistant.actions import describe_call, finished_action, running_action

from _helpers.assistant_panel import FakeModelServer, call, panel_tab, tab_eval, tab_poll
from _helpers.w114_form_ready import poll

READY = ("!document.querySelector('.assistant-page').hasAttribute('inert')"
         " && document.getElementById('assistant-problem').hidden")

THEMES = ("default", "midnight", "warm_study", "forest", "nord", "high_contrast")

ROW = """(() => {
    const rows = document.querySelectorAll('.assistant-action');
    const row = rows[rows.length - 1];
    const svg = row.querySelector('.assistant-action-fox svg');
    const live = svg.getAnimations({subtree: true}).filter(a => a.playState === 'running');
    const disc = svg.querySelector('.wf-mark-disc');
    return {
        state: row.dataset.state,
        pose: svg.dataset.pose,
        hidden: row.querySelector('.assistant-action-fox').getAttribute('aria-hidden'),
        said: row.querySelector('.assistant-sr-only').textContent,
        head: row.querySelector('.assistant-action-head').textContent,
        verb: (row.querySelector('.assistant-action-verb') || {}).textContent || '',
        result: (row.querySelector('.assistant-action-result') || {}).textContent || '',
        animations: live.length,
        mark: !!disc,
        width: Math.round(svg.getBoundingClientRect().width),
    };
})()"""


def _emit(tab, event: dict) -> None:
    tab_eval(tab, "window.AssistantPanel.onEvent(" + json.dumps(json.dumps(event)) + ")")


def _start(tab, name: str, args: dict, step: int) -> None:
    _emit(tab, {"kind": "tool_started", "name": name, "step": step, "step_cap": 50,
                "doing": describe_call(name, args), **running_action(name, args)})


def _finish(tab, name: str, args: dict, content: dict) -> None:
    _emit(tab, {"kind": "tool_finished", "name": name, "ok": "error" not in content,
                **finished_action(name, args, json.dumps(content), False)})


def _shot(tab, name: str) -> None:
    where = os.environ.get("WIMI_FOX_SHOTS")
    if not where:
        return
    data = tab.Page.captureScreenshot(format="png")["data"]
    Path(where).mkdir(parents=True, exist_ok=True)
    (Path(where) / name).write_bytes(base64.b64decode(data))


@pytest.mark.slow
@pytest.mark.regression
def test_wimi_takes_a_pose_per_action_and_says_it(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    with FakeModelServer([]) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings(" + json.dumps(
            {"provider": "local", "model": "fake-model", "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        try:
            assert call(wimi_page, "await api.resizeWindowForTest(1130, 689)")["window_width"] == 1130
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab, READY)

                # The title and the hello, before anything is said.
                title = tab_eval(tab, """(() => {
                    const h = document.querySelector('.assistant-title');
                    return {seen: h.innerText.trim(), all: h.getAttribute('aria-label'),
                            fox: !!document.querySelector('#assistant-title-fox svg'),
                            hello: !document.getElementById('assistant-empty').hidden,
                            hello_text: document.getElementById('assistant-empty').innerText};
                })()""")
                assert title["seen"] == "WIMI" and title["all"] == "WIMI, your assistant", title
                assert title["fox"] and title["hello"], title
                assert "I’m WIMI" in title["hello_text"], title
                tab.Accessibility.enable()
                names = [n.get("name", {}).get("value") for n in tab.Accessibility.getFullAXTree()["nodes"]
                         if n.get("role", {}).get("value") == "heading"]
                assert "WIMI, your assistant" in names, names
                _shot(tab, "fox_default_empty.png")

                # Thinking beside the status line while no tool runs.
                _emit(tab, {"kind": "turn_started"})
                status = tab_eval(tab, """(() => {
                    const fox = document.getElementById('assistant-status-fox');
                    return {shown: !fox.hidden, pose: fox.querySelector('svg').dataset.pose,
                            text: document.getElementById('assistant-status').textContent};
                })()""")
                assert status == {"shown": True, "pose": "think", "text": "WIMI is thinking."}, status

                # Running: the magnifying glass moves, and WIMI's words.
                find = {"text": "next page"}
                _start(tab, "bank_find", find, 1)
                row = tab_eval(tab, ROW)
                assert row["state"] == "running" and row["pose"] == "magnify", row
                assert row["said"] == "Running: " and row["hidden"] == "true", row
                assert row["head"] == "Running: Sniffing out “next page”…", row
                assert row["animations"] > 0 and not row["mark"] and row["width"] == 24, row
                assert tab_eval(tab, "document.getElementById('assistant-status').textContent") == \
                    "Step 1 of 50: Sniffing out “next page”"
                assert tab_eval(tab, "document.getElementById('assistant-status-fox').hidden") is True
                _shot(tab, "fox_default_running.png")

                # Done: still, and the plain fact.
                _finish(tab, "bank_find", find, {"total": 3, "matches": [{}, {}, {}]})
                row = tab_eval(tab, ROW)
                assert (row["state"], row["pose"], row["said"], row["verb"]) == (
                    "done", "magnify", "Done: ", "Find"), row
                assert row["head"] == "Done: Find “next page”", row
                assert row["result"] == "⎿ 3 matches" and row["animations"] == 0, row

                # Refused: still, with the error mark, said in text.
                click = {"label": "Submit answers"}
                _start(tab, "bank_click", click, 2)
                assert tab_eval(tab, ROW)["pose"] == "paw"
                _finish(tab, "bank_click", click, {"error": "no", "code": "not_allowed"})
                row = tab_eval(tab, ROW)
                assert (row["state"], row["pose"], row["said"], row["animations"], row["mark"]) == (
                    "error", "paw", "Not done: ", 0, True), row
                assert row["result"] == "⎿ declined: you answered Don’t", row

                # A turn that ends with a row still running settles it as refused.
                _start(tab, "bank_navigate", {"url": "https://next.amboss.com/q?t=1"}, 3)
                assert tab_eval(tab, ROW)["head"] == \
                    "Running: Following the trail to next.amboss.com…"
                _emit(tab, {"kind": "text", "text": "I could not press Submit: you said not to."})
                _shot(tab, "fox_default_rows.png")
                _emit(tab, {"kind": "turn_end", "state": "cancelled"})
                row = tab_eval(tab, ROW)
                assert (row["state"], row["pose"], row["mark"], row["animations"]) == (
                    "error", "trot", True, 0), row
                assert row["head"] == "Not done: Open next.amboss.com", row
                assert tab_eval(tab, "document.getElementById('assistant-empty').hidden") is True
                who = tab_eval(tab, "document.querySelector('.assistant-item--assistant .assistant-who').textContent")
                assert who == "WIMI", who

                # Reduced motion: a running fox is still.
                tab.Emulation.setEmulatedMedia(features=[{"name": "prefers-reduced-motion",
                                                          "value": "reduce"}])
                try:
                    _start(tab, "bank_scroll", {"where": "down"}, 4)
                    row = tab_eval(tab, ROW)
                    assert (row["state"], row["pose"], row["animations"]) == (
                        "running", "scroll", 0), row
                    assert row["head"] == "Running: Combing the page…", row
                finally:
                    tab.Emulation.setEmulatedMedia(features=[])
                _emit(tab, {"kind": "turn_end", "state": "done"})

                # The error mark is the theme's error colour, on every theme.
                for theme in THEMES:
                    tab_eval(tab, f"_wimiApplyThemeVariables({json.dumps(theme)})")
                    wimi_page.wait_for_timeout(450)
                    paint = tab_eval(tab, """(() => {
                        const probe = document.createElement('span');
                        probe.style.color = 'var(--color-error)';
                        document.body.appendChild(probe);
                        const want = getComputedStyle(probe).color;
                        probe.remove();
                        const discs = document.querySelectorAll('.assistant-action .wf-mark-disc');
                        return {want, got: getComputedStyle(discs[discs.length - 1]).fill};
                    })()""")
                    assert paint["got"] == paint["want"], (theme, paint)
                    if theme == "midnight":
                        _shot(tab, "fox_midnight_rows.png")
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
            call(wimi_page, "await api.resizeWindowForTest(1400, 900)")
