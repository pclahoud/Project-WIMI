"""Every screen either redraws when an assistant's change lands, or says why
it need not (#1193 Wave 11).

Since #1117 Wave 2 an assistant's change is applied at once and announced on
the bridge's ``assistantEvent`` as ``{kind: 'applied', marks}``. A page that
shows data an assistant can write and does not listen shows a stale figure
until the student leaves and comes back, with nothing to say so. The plan
measured two such pages (the entry browser and the analytics dashboard);
this wave's audit found two more that listened to part of what they show
(the entry detail page, images only; the deep dive, relations and notes
only).

**Self-counting.** The pages are read from ``app.screen_routes.ROUTES``,
so a new page fails here until it is declared in exactly one of the two
tables below: ``LISTENERS`` (the script that redraws it) or ``EXEMPT``
(why it shows nothing an assistant writes). Both tables are checked against
the code in both directions:

* a listener's script must be linked by the page and must CALL a listener
  (comments stripped, so a docstring naming one does not count), and the
  helper it calls must be linked before it;
* an exempt page's own scripts must call no listener, so a page that starts
  listening has to move to ``LISTENERS`` rather than stay "exempt".

``INFRASTRUCTURE`` scripts listen on every page for other reasons (moving
the screen, the badge, the dialog over a page) and are not a page's redraw.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HTML = ROOT / "src" / "web" / "html"
JS = ROOT / "src" / "web" / "js"
CSS = ROOT / "src" / "web" / "css"

if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from app.screen_routes import ROUTES  # noqa: E402

#: route -> (the script that redraws the page, what it redraws).
LISTENERS = {
    "dashboard": ("landing.js",
                  "the exam cards on a change to an exam, an entry or a session, and "
                  "Quick Analytics on an entry or session change (owner, #1199)"),
    "entry-form": ("question_entry.js",
                   "the entry on screen and the session's entries, only while the "
                   "form holds nothing unsaved (a dirty form keeps what it has and "
                   "says why); images at any time"),
    "analytics": ("analytics_dashboard.js",
                  "every shown card, on a change to anything they count"),
    "entry-browser": ("entry_browser.js",
                      "the grid with the same filters and rows loaded, the counts, "
                      "and each filter list whose panel is closed"),
    "entry-detail": ("entry_detail.js",
                     "the whole entry, on a change to it or to a subject, error "
                     "type or note it names"),
    "tree-editor": ("tree_marks.js",
                    "the tree, on a change to a subject, weight, axis or level, "
                    "unless an edit is unsaved"),
    "session-setup": ("session_setup.js", "the sessions and the question banks"),
    "subject-deep-dive": ("subject_deep_dive.js",
                          "the page, on a change to a relation, note, entry, subject, "
                          "weight or error type; after an open dialog closes"),
    "settings": ("settings.js",
                 "the question banks, and the settings unless the page is dirty"),
    "calendar": ("calendar.js", "the grid, on any assistant event"),
    "assistant-proposals": ("assistant_proposals.js",
                            "the history, on any assistant event"),
    "exam-wizard": ("exam_wizard.js",
                    "nothing: in edit mode it says the assistant changed the exam and "
                    "that the student's changes here are kept, and never redraws over "
                    "typing (owner, #1199)"),
}

#: route -> why the page needs no redraw.
EXEMPT = {
    "error-viewer": "a developer page showing the log, not the student's data",
    "profile-select": "no profile is open, so no assistant can change anything shown",
    "assessment": "the self-assessment's answers; no assistant operation writes them",
    "help": "the manual, generated at build time; no student data",
}

#: Scripts that listen on every page for reasons other than a redraw.
INFRASTRUCTURE = {
    "ai_screen.js", "assistant_badge.js", "proposals_dialog.js",
    "assistant_mark.js", "assistant_redraw.js",
}

LISTEN_CALL = re.compile(
    r"\b(AssistantRedraw\.watch|AssistantMark\.onApplied|api\.onAssistantEvent)\s*\(")
HELPER_FOR = {
    "AssistantRedraw.watch": "assistant_redraw.js",
    "AssistantMark.onApplied": "assistant_mark.js",
    "api.onAssistantEvent": None,
}


def _strip_comments(source: str) -> str:
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$|(?<=[;{}),])\s*//[^\n]*", "", source)


def _scripts(route: str) -> list:
    """The first-party scripts a route's page links, in order, by name."""
    text = (HTML / ROUTES[route]).read_text(encoding="utf-8")
    names = re.findall(r'<script[^>]*\bsrc="(?:\.\./)+js/([^"]+)"', text)
    return [n for n in names if not n.startswith("api/") and not n.startswith("lib/")]


def _calls(script: str) -> set:
    source = _strip_comments((JS / script).read_text(encoding="utf-8"))
    return {m.group(1) for m in LISTEN_CALL.finditer(source)}


def test_every_route_is_declared_once():
    declared = set(LISTENERS) | set(EXEMPT)
    assert not set(LISTENERS) & set(EXEMPT), set(LISTENERS) & set(EXEMPT)
    missing = sorted(set(ROUTES) - declared)
    assert not missing, (
        f"{missing}: a page must say whether it redraws when an assistant's change "
        "lands. Add it to LISTENERS (and make it listen) or to EXEMPT with a reason.")
    stale = sorted(declared - set(ROUTES))
    assert not stale, f"{stale} are declared here but are not routes any more"


def test_the_exempt_list_stays_short_and_reasoned():
    assert len(EXEMPT) <= 6, "the exempt list is meant to be short"
    for route, reason in EXEMPT.items():
        assert len(reason.split()) >= 6, f"{route}: say why, in a sentence"


@pytest.mark.parametrize("route", sorted(LISTENERS))
def test_a_listening_page_links_and_calls_its_listener(route):
    script, _what = LISTENERS[route]
    scripts = _scripts(route)
    assert script in scripts, f"{ROUTES[route]} does not link {script}"
    calls = _calls(script)
    assert calls, f"{script} calls no assistant listener"
    for call in calls:
        helper = HELPER_FOR[call]
        if helper is None:
            continue
        assert helper in scripts, f"{ROUTES[route]} calls {call} but does not link {helper}"
        assert scripts.index(helper) < scripts.index(script), (
            f"{ROUTES[route]} links {helper} after {script}, which uses it")


@pytest.mark.parametrize("route", sorted(EXEMPT))
def test_an_exempt_page_does_not_listen(route):
    listening = {s: _calls(s) for s in _scripts(route)
                 if s not in INFRASTRUCTURE and (JS / s).exists()}
    listening = {s: c for s, c in listening.items() if c}
    assert not listening, (
        f"{ROUTES[route]} is EXEMPT but {listening} listen: move it to LISTENERS")


def test_the_comment_stripper_does_not_count_a_mention():
    """The reader's control: a docstring naming a listener is not a call."""
    src = "/** AssistantRedraw.watch({}) in prose */\n// api.onAssistantEvent(x)\nlet a = 1;"
    assert not LISTEN_CALL.search(_strip_comments(src))
    assert LISTEN_CALL.search(_strip_comments("x(); AssistantMark.onApplied(['a'], f);"))


def test_the_highlight_honours_reduced_motion():
    css = (CSS / "styles.css").read_text(encoding="utf-8")
    assert re.search(r"\.assistant-redrawn\s*\{[^}]*animation:", css)
    reduced = re.findall(
        r"@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{(.*?)\n\}", css, flags=re.S)
    assert any(re.search(r"\.assistant-redrawn\s*\{[^}]*animation:\s*none", b)
               for b in reduced), "the highlight must not fade under reduced motion"


def test_the_announcer_is_clipped_not_hidden():
    """#127: display:none or visibility:hidden would take it out of the tree."""
    css = (CSS / "styles.css").read_text(encoding="utf-8")
    block = re.search(r"\.assistant-redraw-announcer\s*\{([^}]*)\}", css)
    assert block and "clip-path" in block.group(1)
    assert "display: none" not in block.group(1)
    assert "visibility" not in block.group(1)


def test_every_page_that_loads_the_module_links_styles_css():
    for page in HTML.rglob("*.html"):
        text = page.read_text(encoding="utf-8")
        if "assistant_redraw.js" in text:
            assert "css/styles.css" in text, page.name
