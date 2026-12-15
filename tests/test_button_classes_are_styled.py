"""Every ``btn-*`` class the pages use has a rule somewhere (2026-11-27).

``.btn`` itself sets no colour. A colour variant that is used but never
defined therefore leaves the button painting the BROWSER's light-grey face
with black text, on every theme. That is how ten ``btn-outline`` buttons on
the entry form and the deep dive, and three ``btn-warning`` confirmations on
the calendar and the dashboard, came to look like pale slabs on the dark
themes, reported on High Contrast. Nothing errors and every DOM check passes:
the class is right there on the element.

The per-page stylesheet gotcha (CLAUDE.md) at the level of one class. Sizes
are exempt by name below, each with a reason, because a size with no rule
only means the default size.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "src" / "web"

#: Size-only modifiers: no rule means the default size, which is harmless.
SIZE_ONLY = {"btn-xs": "a size hint on three compact actions; .btn-sm-like spacing is the default"}

_CLASS_SITES = re.compile(
    r"class(?:Name)?\s*[=:]\s*[\"'`]([^\"'`]*)[\"'`]"      # class="..." / className = '...'
    r"|\bel\(\s*['\"][a-z]+['\"]\s*,\s*['\"]([^'\"]*)['\"]"  # el('button', 'btn ...')
    r"|\bmanage(?:Button|El)\(\s*(?:['\"][a-z]+['\"]\s*,\s*)?['\"]([^'\"]*)['\"]"
)


def _sources():
    for path in list(WEB.glob("**/*.html")) + list((WEB / "js").glob("**/*.js")):
        if "/lib/" in path.as_posix():
            continue
        yield path, path.read_text(encoding="utf-8", errors="ignore")


def btn_classes_used() -> dict[str, set[str]]:
    used: dict[str, set[str]] = {}
    for path, text in _sources():
        for match in _CLASS_SITES.finditer(text):
            for name in " ".join(g for g in match.groups() if g).split():
                if re.fullmatch(r"btn(-[a-z0-9]+)+", name):
                    used.setdefault(name, set()).add(path.name)
    return used


def styled(name: str, css: str) -> bool:
    return re.search(r"\." + re.escape(name) + r"(?![\w-])", css) is not None


def _css() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in (WEB / "css").glob("*.css"))


def test_every_btn_class_in_use_has_a_rule():
    used = btn_classes_used()
    assert "btn-outline" in used and "btn-primary" in used, (
        f"the reader found too little to mean anything: {sorted(used)}")
    css = _css()
    missing = {name: sorted(files) for name, files in used.items()
               if name not in SIZE_ONLY and not styled(name, css)}
    assert not missing, (
        f"{missing}: these btn-* classes are used but no stylesheet defines them, so "
        "those buttons paint the browser's default face on every theme. Define the "
        "variant in styles.css with theme tokens.")


def test_the_exemptions_are_still_used():
    used = btn_classes_used()
    stale = [name for name in SIZE_ONLY if name not in used]
    assert not stale, f"exempt but no longer used, so drop them: {stale}"


def test_the_check_would_catch_a_missing_variant():
    css = _css()
    assert styled("btn-outline", css)
    assert not styled("btn-outlin", css), "a prefix must not count as a rule"
    assert not styled("btn-made-up-variant", css)
