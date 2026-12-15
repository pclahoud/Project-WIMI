"""#984 Wave 5: the production route registry agrees with the harness's.

``app/screen_routes.py`` and ``wimi_test/routes.py`` name the same pages by
the same names; nothing in ``src/`` imports ``wimi_test`` (it stays a
test-only leaf); and the analytics cards an assistant may point at are the
keys of ``CHART_SELECTORS`` in ``analytics_dashboard.js``.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.screen_routes import (
    ANALYTICS_CARDS, DESTINATIONS, ROUTES, ScreenRouteError, destination_url, page_url,
)
from wimi_test import routes as test_routes

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


def test_the_two_registries_are_the_same():
    assert dict(ROUTES) == dict(test_routes.ROUTES)


def test_every_route_names_a_page_that_exists():
    for route, path in ROUTES.items():
        assert (ROOT / "src" / "web" / "html" / path).is_file(), route


def test_nothing_in_src_imports_wimi_test():
    """src/wimi_test_mcp is the test harness's own MCP server and drives
    wimi_test by design; it is not shipped. Everything else in src/ is."""
    hits = []
    for path in (ROOT / "src").rglob("*.py"):
        if "wimi_test_mcp" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"^\s*(from|import)\s+wimi_test\b", text, re.M):
            hits.append(str(path.relative_to(ROOT)))
    assert hits == []


def test_no_destination_switches_profile_or_needs_what_it_cannot_name():
    assert set(DESTINATIONS) <= set(ROUTES)
    for kept_out in ("profile-select", "entry-form", "subject-deep-dive",
                     "entry-detail", "exam-wizard", "error-viewer"):
        assert kept_out not in DESTINATIONS
        with pytest.raises(ScreenRouteError):
            destination_url(kept_out)


def test_a_screen_that_needs_an_exam_says_so():
    with pytest.raises(ScreenRouteError) as exc:
        destination_url("tree-editor")
    assert exc.value.code == "exam_required"
    assert destination_url("tree-editor", 4) == "tree_editor.html?exam_id=4"
    assert destination_url("analytics", 4) == "analytics_dashboard.html?exam=4"
    assert destination_url("analytics") == "analytics_dashboard.html"
    assert page_url("subject-deep-dive", {"subject": 2, "exam": None}) == \
        "subject_deep_dive.html?subject=2"


def test_the_cards_are_the_analytics_pages_own():
    js = (ROOT / "src" / "web" / "js" / "analytics_dashboard.js").read_text(encoding="utf-8")
    block = re.search(r"const CHART_SELECTORS = \{([\s\S]*?)\};", js).group(1)
    keys = tuple(re.findall(r"'([a-z_]+)':", block))
    assert keys and keys == ANALYTICS_CARDS
