"""The screens an assistant may move WIMI to (#984 Wave 5, design item 4).

The production route registry. ``wimi_test/routes.py`` is the test
harness's registry and stays a test-only leaf: nothing in ``src/`` imports
it. The two name the same pages by the same names, and
``tests/app/test_screen_routes_parity.py`` keeps them equal.

Every route has a page; only some are DESTINATIONS an assistant may name
with ``open_screen``. Left out, each for a reason:

* ``entry-form`` -- it needs a session and an entry: ``open_entry_in_form``
  (#1117 Wave 3; it was ``open_entry_proposal_in_form`` until then).
* ``subject-deep-dive`` -- it needs a subject: ``open_subject``.
* ``entry-detail`` -- it needs an entry; not offered in Wave 5.
* ``profile-select`` -- switching profile is one of the things an assistant
  may never do (design item 7).
* ``exam-wizard`` -- a creation flow; an assistant proposes an exam instead.
* ``error-viewer`` -- a developer page.

This module is pure: no Qt, no database.
"""
from __future__ import annotations

from types import MappingProxyType
from typing import Dict, Optional
from urllib.parse import urlencode

__all__ = [
    "ANALYTICS_CARDS", "DESTINATIONS", "ROUTES", "ScreenRouteError",
    "destination_url", "label_of", "page_url",
]

#: Route name -> page path relative to ``src/web/html/``. The same mapping
#: as ``wimi_test/routes.py``'s ``ROUTES``.
ROUTES: MappingProxyType = MappingProxyType({
    "dashboard": "index.html",
    "entry-form": "question_entry.html",
    "analytics": "analytics_dashboard.html",
    "entry-browser": "entry_browser.html",
    "entry-detail": "entry_detail.html",
    "tree-editor": "tree_editor.html",
    "session-setup": "session_setup.html",
    "subject-deep-dive": "subject_deep_dive.html",
    "settings": "settings.html",
    "exam-wizard": "wizards/exam_wizard.html",
    "error-viewer": "error-viewer.html",
    "profile-select": "profile_select.html",
    "assessment": "assessment.html",
    "calendar": "calendar.html",
    "assistant-proposals": "assistant_proposals.html",
    "help": "help.html",
})

#: The screens ``open_screen`` accepts: route -> (what the student reads,
#: the query key for an exam id or None, whether that exam is required).
#: The query keys are the ones each page reads: analytics and the entry
#: browser read ``exam``, the tree editor and session setup ``exam_id``.
DESTINATIONS: MappingProxyType = MappingProxyType({
    "dashboard": ("the dashboard", None, False),
    "analytics": ("Analytics", "exam", False),
    "entry-browser": ("the entry browser", "exam", False),
    "tree-editor": ("the subject tree", "exam_id", True),
    "session-setup": ("session setup", "exam_id", True),
    "settings": ("Settings", None, False),
    "calendar": ("the Calendar", None, False),
    "assessment": ("the self-assessment", None, False),
    "assistant-proposals": ("the assistant's suggestions", None, False),
    "help": ("the manual", None, False),
})

#: The analytics cards ``highlight_card`` can point at. The same names as
#: ``CHART_SELECTORS`` in ``analytics_dashboard.js``; a test compares them.
ANALYTICS_CARDS = (
    "subject_sunburst", "tag_chart", "activity_chart", "activity_heatmap",
    "streak_stats", "weekly_goal", "difficulty_distribution",
    "difficulty_time", "patterns_insights", "cross_dimension_heatmap",
    "study_recommendations", "interaction_effects", "weight_analysis",
    "source_comparison",
)

_LABELS = {
    "entry-form": "the entry form",
    "subject-deep-dive": "the subject's page",
}


class ScreenRouteError(ValueError):
    """A screen or its parameters cannot be opened. ``code`` is stable."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def label_of(route: str) -> str:
    if route in DESTINATIONS:
        return DESTINATIONS[route][0]
    return _LABELS.get(route, route)


def page_url(route: str, params: Optional[Dict[str, object]] = None) -> str:
    """The page a page may assign to ``location.href``: a path relative to
    ``src/web/html/`` with its query, never an absolute or remote URL.
    The leaving page appends ``ai=<token>`` itself."""
    if route not in ROUTES:
        raise ScreenRouteError(
            "unknown_screen", f"WIMI has no screen called {route!r}.")
    query = {k: v for k, v in (params or {}).items() if v is not None}
    path = ROUTES[route]
    return f"{path}?{urlencode(query)}" if query else path


def destination_url(route: str, exam_id: Optional[int] = None) -> str:
    """The URL for ``open_screen``. Refuses a screen that is not a
    destination, and one that needs an exam when none is given."""
    if route not in DESTINATIONS:
        allowed = ", ".join(sorted(DESTINATIONS))
        raise ScreenRouteError(
            "not_a_destination",
            f"{route!r} is not a screen an assistant can open. It can open: "
            f"{allowed}.")
    _label, key, required = DESTINATIONS[route]
    if key is None:
        return page_url(route)
    if exam_id is None and required:
        raise ScreenRouteError(
            "exam_required", f"{label_of(route).capitalize()} needs an exam: "
            "pass exam_id (list_exams gives them).")
    return page_url(route, {key: exam_id})
