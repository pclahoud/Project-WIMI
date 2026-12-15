"""The About panel's notices for the plan engines' packages (#1193 Wave 5).

Settings -> About is WIMI's GPL-3.0 section 5(d) notices document (#195 (a)),
and the plan's *Frozen builds and licences* gives it the Claude Agent SDK's
MIT notice. The notice is quoted verbatim, so it is compared with the text
the installed wheel carries (``dist-info/licenses/LICENSE``), never with a
copy typed from memory; where the SDK is not installed it is compared with
the digest of that file as read from the 0.2.190 wheel.

The versions shown are compared with ``requirements-prod.txt``, so a bump
that forgets the panel goes red here rather than leaving a notice that
describes another build. The rendered panel is
``tests/wimi_test/scenarios/test_about_panel_shows_notices.py``'s business.
"""
from __future__ import annotations

import hashlib
import html
import re
from importlib import metadata
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SETTINGS = REPO / "src" / "web" / "html" / "settings.html"
REQUIREMENTS = REPO / "requirements-prod.txt"

#: sha256 of claude-agent-sdk 0.2.190's dist-info/licenses/LICENSE, read
#: from the installed wheel on 2026-12-12.
SDK_LICENSE_SHA256 = "cebdde8a8fb9ee59e5eaaed19578bf8085aa7047562259c31f38f225c26f6812"


def _page() -> str:
    return SETTINGS.read_text(encoding="utf-8")


def _pin(name: str) -> str:
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        found = re.match(rf"^\s*{re.escape(name)}==([^\s;#]+)", line, re.I)
        if found:
            return found.group(1)
    raise AssertionError(f"{name} is not pinned in requirements-prod.txt")


def _notice_text() -> str:
    found = re.search(
        r'<pre class="about-licence-text" data-testid="about-notice-claude-agent-sdk">'
        r"(.*?)</pre>", _page(), re.S)
    assert found, "the Claude Agent SDK's notice is not in the About panel"
    return html.unescape(found.group(1))


def _installed_sdk_license() -> str | None:
    try:
        dist = metadata.distribution("claude-agent-sdk")
    except metadata.PackageNotFoundError:
        return None
    for entry in dist.files or ():
        if entry.name == "LICENSE" and "licenses" in entry.parts:
            return Path(dist.locate_file(entry)).read_text(encoding="utf-8")
    return None


def test_the_sdk_notice_is_the_wheels_own_text():
    shown = _notice_text()
    installed = _installed_sdk_license()
    if installed is not None:
        assert metadata.version("claude-agent-sdk") == _pin("claude-agent-sdk"), (
            "the installed SDK is not the pinned one, so its notice cannot be "
            "compared; run pip install -r requirements-prod.txt")
        assert shown == installed.rstrip("\n"), (
            "the About panel's SDK notice differs from the wheel's LICENSE")
    else:
        assert _pin("claude-agent-sdk") == "0.2.190", (
            "the SDK was bumped: install it and re-read its notice, then move "
            "SDK_LICENSE_SHA256")
        digest = hashlib.sha256(shown.encode("utf-8")).hexdigest()
        assert digest == SDK_LICENSE_SHA256, (
            "the About panel's SDK notice differs from the 0.2.190 wheel's LICENSE")
    assert shown.startswith("MIT License\n\nCopyright (c) 2025 Anthropic, PBC\n")


def test_the_digest_pin_matches_the_installed_wheel_when_there_is_one():
    """The fallback above is only honest while its digest is the file's."""
    installed = _installed_sdk_license()
    if installed is None:
        pytest.skip("claude-agent-sdk is not installed here, so the pinned "
                    "digest cannot be re-read from the wheel")
    assert hashlib.sha256(installed.encode("utf-8")).hexdigest() == SDK_LICENSE_SHA256


@pytest.mark.parametrize("label, package", [
    ("Claude Agent SDK &mdash; Anthropic, PBC", "claude-agent-sdk"),
    ("sniffio &mdash; Nathaniel J. Smith", "sniffio"),
])
def test_each_new_python_package_is_credited_at_its_pinned_version(label, package):
    row = re.search(rf"<tr><td>{re.escape(label)}</td><td>([^<]+)</td><td>([^<]+)</td></tr>",
                    _page())
    assert row, f"{package} has no row in the About panel's Python table"
    assert row.group(1) == _pin(package)


def test_pywinpty_is_credited_as_windows_only_at_its_pinned_version():
    table = re.search(r'data-testid="about-notices-windows".*?</table>', _page(), re.S)
    assert table, "the Windows-only table is gone"
    body = table.group(0)
    assert f"pywinpty &mdash; Spyder IDE ({_pin('pywinpty')})" in body
    for name in ("conpty.dll", "OpenConsole.exe", "winpty.dll", "winpty-agent.exe"):
        assert f"<code>{name}</code>" in body, name
    python_table = re.search(r'data-testid="about-notices-python".*?</table>', _page(), re.S)
    assert "pywinpty" not in python_table.group(0), (
        "pywinpty ships only in Windows builds and belongs in that table")


def test_the_panel_says_the_engine_programs_are_not_included():
    found = re.search(r'data-testid="about-engines-not-included">(.*?)</p>', _page(), re.S)
    assert found
    text = " ".join(found.group(1).split())
    assert "not part of WIMI" in text and "not distributed with it" in text
    assert "Claude Code" in text and "Codex" in text
