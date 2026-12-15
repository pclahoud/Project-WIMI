"""Helpers for the #1102 Wave 3 run-over-a-session scenarios.

A run belongs to the review session the entry form names, which the pane
learns through ``setBrowserPaneSession`` (#991). These scenarios name it
from the dashboard, as the entry form would, so the panel's Start has a
session without a navigation that would clear it again.
"""
from __future__ import annotations

import json
from datetime import date

from _helpers.assistant_panel import call, tab_click, tab_eval, tab_poll
from _helpers.screen_driving import enable_writes
from _helpers.w114_form_ready import poll

READY = ("!document.querySelector('.assistant-page').hasAttribute('inert')"
         " && document.getElementById('assistant-problem').hidden")


def seed_session(wimi_session):
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Loop exam", exam_description="",
                                  hierarchy_levels=["System"])
    return db.create_review_session(
        exam_context_id=exam.id, total_questions=None, total_incorrect=None,
        session_name="Block 7", date_encountered=date(2026, 12, 1),
        totals_source="logged")


def prepare(wimi_page, session_id, model, *, control: bool):
    """Dashboard loaded, changes on, the model configured, the pane naming
    ``session_id``, and browser control set to ``control``."""
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    saved = call(wimi_page, "await api.saveAssistantSettings(" + json.dumps(
        {"provider": "local", "model": "fake-model", "endpoint": model.endpoint}) + ")")
    assert saved["provider"] == "local", saved
    call(wimi_page, "await api.updateUserPreferences({browser_control_enabled: "
         + ("true" if control else "false") + "})")
    call(wimi_page, f"await api.setBrowserPaneSession({int(session_id)})")
    status = call(wimi_page, "await api.getBrowserPaneStatus()") or {}
    assert status.get("session_id") == session_id, status


def open_dialog(wimi_page, tab):
    assert tab_poll(wimi_page, tab, READY)
    tab_click(tab, "#assistant-run-open")
    assert tab_poll(wimi_page, tab, "!document.getElementById('assistant-run-dialog').hidden"
                    " && document.getElementById('assistant-run-cap').value !== ''")


def type_into(tab, selector, text):
    press(tab, selector)
    tab.Input.insertText(text=text)


def set_number(tab, selector, value):
    press(tab, selector)
    tab_eval(tab, f"document.querySelector({json.dumps(selector)}).select()")
    tab.Input.insertText(text=str(value))


def runs(wimi_session):
    return wimi_session.user.db.list_loop_runs()


def press(tab, selector):
    """A hit-tested click on ``selector`` after scrolling it into view: the
    run dialog scrolls inside itself when the panel is short, and a click
    at a point outside the dialog lands on its backdrop, which closes it."""
    tab_eval(tab, f"document.querySelector({json.dumps(selector)})"
                  ".scrollIntoView({block: 'center'})")
    tab_click(tab, selector)
