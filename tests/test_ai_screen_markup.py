"""#984 Wave 5: every page loads ai_screen.js, after the API.

An assistant can only move WIMI away from a page that answers it, and a
page answers through ai_screen.js. A page without it cannot be left by an
assistant at all -- every command times out as screen_not_ready -- so the
check is that EVERY page has it, and it is self-counting: it discovers the
pages under src/web/html (and wizards/) rather than listing them, so a new
page is checked the day it is written. The control asserts the discovery
found both kinds of page: the 16 written by hand and the chapter pages
check_manual_sync.py generates (their template carries the tag; editing a
generated page by hand would be the wrong fix).

It must come after api/_loader.js: it reaches the bridge through
window.api, which the loader's last script assigns.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
WEB_HTML = ROOT / "src" / "web" / "html"


#: Pages that are not main-view screens, and why. The assistant panel (#984
#: Wave 6) is its own view beside the app, on its own QWebChannel with no
#: main bridge on it: no screen command may ever land on it, so it must NOT
#: load ai_screen.js. tests/test_assistant_surfaces_markup.py asserts that.
NOT_A_SCREEN = {"assistant.html"}


def _pages():
    return sorted(p for p in [*WEB_HTML.glob("*.html"), *WEB_HTML.glob("wizards/*.html")]
                  if p.name not in NOT_A_SCREEN)


def _scripts(path: Path):
    return re.findall(r'<script\s+src="([^"]+)"', path.read_text(encoding="utf-8"))


def test_the_sweep_found_every_page():
    pages = _pages()
    generated = [p for p in pages if p.name.startswith("help_")]
    written = [p for p in pages if not p.name.startswith("help_")]
    chapters = list((ROOT / "docs" / "manual").glob("[0-9][0-9]_*.md"))
    assert len(generated) == len(chapters) > 0
    assert len(written) == 16, [p.name for p in written]
    for name in NOT_A_SCREEN:  # the exemption still names a real page
        assert (WEB_HTML / name).exists(), name
    assert len(pages) == len(generated) + len(written)


@pytest.mark.parametrize("page", _pages(), ids=lambda p: p.relative_to(WEB_HTML).as_posix())
def test_every_page_loads_ai_screen_after_the_api(page):
    scripts = _scripts(page)
    names = [s.rsplit("/", 1)[-1] for s in scripts]
    assert "ai_screen.js" in names, f"{page.name} does not load ai_screen.js"
    assert names.index("ai_screen.js") > names.index("_loader.js")
    src = scripts[names.index("ai_screen.js")]
    assert (page.parent / src).resolve() == (ROOT / "src" / "web" / "js" / "ai_screen.js")


def test_the_manual_template_carries_it():
    text = (ROOT / "scripts" / "check_manual_sync.py").read_text(encoding="utf-8")
    assert '<script src="../js/ai_screen.js"></script>' in text


def test_the_forms_without_a_dirty_flag_mark_their_work_area():
    """Review finding: the exam wizard and session setup keep no dirty flag
    of their own, so ai_screen.js's generic registration counts input in a
    data-ai-screen-work container as unsaved work."""
    from pathlib import Path
    html = Path(__file__).resolve().parents[1] / "src" / "web" / "html"
    for page in ("wizards/exam_wizard.html", "session_setup.html"):
        assert "data-ai-screen-work" in (html / page).read_text(encoding="utf-8"), page
    js = (html.parent / "js" / "ai_screen.js").read_text(encoding="utf-8")
    assert "isDirty : genericDirty" in js
