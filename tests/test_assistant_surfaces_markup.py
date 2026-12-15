"""Static checks on the assistant's surfaces (#984 Wave 6).

The disclosure sentence beside the key field is pinned word for word (the
plan's design item 7), in Settings and in the manual chapter; the panel's
page is kept off the main bridge and off screen commands; AI text is only
ever drawn as text; and the Settings section is kept apart from the
vendor-neutral MCP Server panel.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "src" / "web"
SETTINGS = (WEB / "html/settings.html").read_text(encoding="utf-8")
PANEL = (WEB / "html/assistant.html").read_text(encoding="utf-8")
CHAPTER = (REPO / "docs/manual/84_the_assistant.md").read_text(encoding="utf-8")

DISCLOSURE = (
    "With a hosted provider, your messages and whatever WIMI looks up "
    "to answer them (entries, notes, subjects, plans, settings) are sent to that "
    "provider under your account. A local model sends nothing off this computer. "
    "Your key is kept in this computer's credential store and is not included "
    "when you export a profile."
)


def _assistant_panel_markup() -> str:
    m = re.search(r'<div class="settings-panel" data-panel="assistant".*?'
                  r'(?=<div class="settings-panel" data-panel="about")', SETTINGS, re.S)
    assert m, "the Assistant settings panel is missing"
    return m.group(0)


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).replace("&#39;", "'").split())


def test_the_disclosure_sentence_is_beside_the_key_field():
    panel = _assistant_panel_markup()
    block = re.search(r'id="assistant-disclosure"[^>]*>(.*?)</p>', panel, re.S)
    assert block, "the disclosure paragraph is missing"
    assert _text(block.group(1)) == DISCLOSURE
    key_field = panel.index('id="assistant_key"')
    assert abs(panel.index('id="assistant-disclosure"') - key_field) < 1200
    assert 'aria-describedby="assistant-disclosure' in panel


def test_the_manual_chapter_quotes_the_same_sentence():
    assert DISCLOSURE in " ".join(CHAPTER.split())


def test_the_assistant_settings_ride_no_flat_save():
    assert "data-field" not in _assistant_panel_markup()


def test_the_key_is_write_only_on_the_page():
    js = (WEB / "js/settings_assistant.js").read_text(encoding="utf-8")
    assert "field.value = ''" in js
    assert "assistant_key').value =" not in js  # never filled from the bridge


def test_the_mcp_panel_is_still_not_where_the_providers_are_named():
    mcp = re.search(r'<div class="settings-panel" data-panel="mcp_server">.*?'
                    r'(?=<!-- =+\s*Panel \d+: Profile)', SETTINGS, re.S).group(0)
    assert "Anthropic" not in mcp and "assistant-provider" not in mcp
    assert "Anthropic" in _assistant_panel_markup()


def test_the_panel_page_has_no_main_bridge_and_answers_no_screen_command():
    scripts = re.findall(r'<script\s+src="([^"]+)"', PANEL)
    names = [s.rsplit("/", 1)[-1] for s in scripts]
    assert "_loader.js" not in names and "_bridge.js" not in names
    assert "ai_screen.js" not in names
    assert "assistant.js" in names and "assistant_channel.js" in names
    title = re.search(r"<title>(.*?)</title>", PANEL).group(1)
    assert "WIMI" not in title, "the harness picks the app's page by 'WIMI' in its title"


@pytest.mark.parametrize("script", ["assistant.js", "assistant_channel.js",
                                    "settings_assistant.js", "settings_assistant_plan.js"])
def test_ai_text_is_drawn_only_as_text(script):
    js = (WEB / "js" / script).read_text(encoding="utf-8")
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert sink not in js, f"{script} uses {sink}"


def test_the_panel_names_only_controls_that_exist():
    """#174: every 'Settings, then WIMI' points at the nav item that
    exists, and the write switch named on the panel is the real label."""
    from app.assistant.providers.errors import SETTINGS_PLACE
    from mcp_tools.proposals import WRITE_SWITCH_LABEL
    assert SETTINGS_PLACE == "Settings, then WIMI"
    assert re.search(r'data-panel="assistant"[^>]*>\s*<span class="nav-icon">[^<]*</span>\s*'
                     r'<span class="nav-label">WIMI</span>', SETTINGS)
    assert WRITE_SWITCH_LABEL in _text(PANEL)
    assert WRITE_SWITCH_LABEL in SETTINGS


def test_the_provider_kinds_agree_with_the_store():
    from app.assistant.providers import PROVIDER_KINDS
    from database.domains.device_settings import ASSISTANT_PROVIDERS
    assert PROVIDER_KINDS == ASSISTANT_PROVIDERS
    from app.assistant.providers import PLAN_KINDS
    for kind in PROVIDER_KINDS:
        # #1193 Wave 2: a plan is chosen from its own card in the plan
        # section, never from Advanced options' select.
        option = f'<option value="{kind}">' in _assistant_panel_markup()
        assert option is (kind not in PLAN_KINDS), kind


def test_the_view_menu_shortcut_is_used_once():
    window = (REPO / "src/app/main_window.py").read_text(encoding="utf-8")
    assert window.count("QKeySequence('Ctrl+Shift+A')") == 1
    for page in (WEB / "js").glob("*.js"):
        text = page.read_text(encoding="utf-8")
        assert not re.search(r"toUpperCase\(\) === 'A'", text), page.name


def test_the_setup_sentences_reach_settings_by_its_shortcut_not_a_menu():
    """#174 on macOS: Qt moves "Settings..." out of File into the app menu,
    so a sentence must not send a Mac student to File. The shortcut it names
    is the one MainWindow actually binds."""
    from app.bridge_domains.assistant_panel import SETTINGS_SHORTCUT, SETUP_MESSAGES
    window = (REPO / "src/app/main_window.py").read_text(encoding="utf-8")
    assert "settings_action.setShortcut(QKeySequence('Ctrl+,'))" in window
    assert SETTINGS_SHORTCUT.startswith("Ctrl+,")
    for code in ("no_provider", "no_key"):
        assert "File" not in SETUP_MESSAGES[code], code
        assert SETTINGS_SHORTCUT in SETUP_MESSAGES[code], code
