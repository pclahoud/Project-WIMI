"""Toasts are one module, linked wherever they are used and only there (#417).

There were seven toast implementations -- ``toast.js`` plus a private copy in
``question_entry.js``, ``session_setup.js``, ``tree_editor.js``,
``landing.js``, ``profile_select.js`` and ``settings.js`` -- and none was a
live region, so no toast was ever announced. The owner's decision
(2026-11-11) was to consolidate them, so the announcing lives in one place.

Two properties are guarded here, both from source:

* **No first-party script defines a toast of its own.** A declaration of
  ``Toast`` or a script that builds a ``*toast*`` element is a copy coming
  back, and a copy is a toast nobody hears. No allowlist beyond ``toast.js``.
* **The per-page link is enforced in both directions**, the escape.js /
  LocalDate rule: a page whose scripts call ``Toast`` or ``WimiToast`` loads
  ``toast.js`` before them, and a page that loads it uses it. Stylesheets and
  scripts here are per page, so a missing link is a page whose toasts are
  ``undefined`` -- or, worse, behind a ``typeof Toast`` guard, silently absent.

What the live region does at runtime is measured in
``tests/wimi_test/scenarios/test_toasts_are_announced.py``.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from tests._web_sinks import ROOT, first_party_js

WEB_HTML = ROOT / 'src' / 'web' / 'html'
MODULE = 'toast.js'

#: A call into the module. Requires the call's parenthesis so prose such as
#: "no Toast. The page passes ..." (quick_note.js) is not a use.
USES = re.compile(
    r'\b(?:WimiToast|Toast)\.(?:show|success|error|warning|info|dismiss|'
    r'configure|announce)\s*\(')

#: A toast of a page's own: a declared ``Toast`` or a built toast element.
OWN_TOAST = re.compile(
    r'(?:\b(?:const|let|var|class|function)\s+Toast\b)'
    r'|(?:className\s*=\s*[`\'"][^`\'"]*toast)')


class _Scripts(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sources: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag == 'script' and dict(attrs).get('src'):
            self.sources.append(dict(attrs)['src'])

    handle_startendtag = handle_starttag


def _pages() -> list[Path]:
    return sorted(WEB_HTML.rglob('*.html'))


def _linked(page: Path) -> list[str]:
    parser = _Scripts()
    parser.feed(page.read_text(encoding='utf-8'))
    return parser.sources


def _users(page: Path) -> list[str]:
    js = {p.name: p for p in first_party_js()}
    return [s for s in _linked(page)
            if Path(s).name in js and Path(s).name != MODULE
            and USES.search(js[Path(s).name].read_text(encoding='utf-8'))]


@pytest.mark.unit
@pytest.mark.parametrize('page', _pages(), ids=lambda p: p.name)
def test_a_page_that_toasts_links_the_module_and_only_then(page: Path) -> None:
    sources = _linked(page)
    users = _users(page)
    inline = bool(USES.search(page.read_text(encoding='utf-8')))
    linked = [s for s in sources if Path(s).name == MODULE]
    if users or inline:
        assert linked, (
            f'{page.name} toasts (via {users or "an inline script"}) but does '
            f'not link {MODULE}, so Toast is undefined on that page only')
        assert len(linked) == 1, f'{page.name} links {MODULE} twice'
        if users:
            first = min(sources.index(s) for s in users)
            assert sources.index(linked[0]) < first, (
                f'{page.name} links {MODULE} after {sources[first]}, which '
                f'calls it')
    else:
        assert not linked, (
            f'{page.name} links {MODULE} but nothing on the page toasts')


@pytest.mark.unit
@pytest.mark.parametrize(
    'script', [p for p in first_party_js() if p.name != MODULE],
    ids=lambda p: p.name)
def test_no_script_defines_a_toast_of_its_own(script: Path) -> None:
    found = OWN_TOAST.findall(script.read_text(encoding='utf-8'))
    assert not found, (
        f'{script.relative_to(ROOT)} defines a toast of its own ({found}). '
        f'Use toast.js (Toast / WimiToast) and link it on the page: a private '
        f'copy is a toast that is never announced (#417).')


# ------------------------------------------------------- the sweep's controls


def test_the_sweep_found_the_pages_that_toast() -> None:
    """A self-counting sweep must not pass by discovering nothing."""
    toasting = {p.name for p in _pages() if _users(p)}
    assert {'question_entry.html', 'tree_editor.html', 'index.html',
            'session_setup.html', 'profile_select.html', 'settings.html',
            'analytics_dashboard.html', 'entry_detail.html'} <= toasting, toasting


@pytest.mark.parametrize('source', [
    'const Toast = {\n    container: null,',
    'class Toast {',
    "this.container.className = 'pf-toast-container';",
    "toast.className = 'settings-toast';",
    'toast.className = `toast toast--${type}`;',
])
def test_the_gate_fires_on_every_copy_it_replaced(source: str) -> None:
    assert OWN_TOAST.search(source), source


@pytest.mark.parametrize('source', [
    "Toast.error('Error', message);",
    "WimiToast.configure({ look: 'card' });",
    'Toast.show(type, title, message);',
])
def test_a_call_is_a_use_and_not_a_copy(source: str) -> None:
    assert USES.search(source) and not OWN_TOAST.search(source), source


def test_prose_naming_toast_is_not_a_use() -> None:
    assert not USES.search(' * no Toast. The page passes what the dialog needs')


def test_the_module_creates_its_live_regions_at_load() -> None:
    """The regions must exist before the first toast, not with it.

    A live region created together with its content is commonly not spoken,
    which is why each old copy would have lost its first announcement even
    with a role added. So the module's top level creates them, and the toast
    path only re-creates one that has gone missing.
    """
    src = (ROOT / 'src' / 'web' / 'js' / MODULE).read_text(encoding='utf-8')
    tail = src[src.rindex('window.Toast = Toast;'):]
    assert 'ensureRegions()' in tail, (
        'toast.js no longer creates its live regions at module load')
    assert "setAttribute('role', assertive ? 'alert' : 'status')" in src
    assert "'aria-live', assertive ? 'assertive' : 'polite'" in src
    assert 'document.body.appendChild(regions.polite)' in src


def test_a_relation_proposal_result_is_not_announced_by_its_toast() -> None:
    """The proposals' status region owns the result (#397; owner 2026-11-11).

    Announcing the toast as well would speak every confirm, reject and
    discard twice. The host's ``notify`` is a closure the page never exposes,
    so this reads its source; the module's half -- ``announce: false`` paints
    and stays silent -- is measured in test_toasts_are_announced.py.
    """
    src = (ROOT / 'src' / 'web' / 'js' / 'question_entry.js').read_text(
        encoding='utf-8')
    start = src.index('notify: (level, title, message) =>')
    body = src[start:src.index('}', src.index('WimiToast.show', start)) + 1]
    assert 'announce: false' in body, body


def test_a_dictation_result_is_not_announced_by_its_toast() -> None:
    """dictation.js owns the announcement through its status line (#417 review).

    Every ``notify`` in dictation.js follows a ``setView`` that writes the
    same outcome to the field's ``role="status"`` line, so an announced toast
    would speak each dictation failure twice.
    """
    src = (ROOT / 'src' / 'web' / 'js' / 'question_entry.js').read_text(
        encoding='utf-8')
    start = src.index('const notify = (level, title, message) =>')
    body = src[start:src.index('};', start)]
    assert 'WimiToast.show' in body, body
    assert 'announce: false' in body, body
