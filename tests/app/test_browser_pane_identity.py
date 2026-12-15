"""What "Desktop site" claims, as pure functions (#993 option 1).

The scenario ``test_browser_pane_identity_is_consistent.py`` checks the real
pane against a local server; these pin the two builders without Qt.

Run with: pytest tests/app/test_browser_pane_identity.py --no-cov -v
"""
import pytest

from app.browser_pane import desktop_brand_list, desktop_chrome_ua


@pytest.mark.parametrize("platform, token", [
    ("win32", "Windows NT 10.0; Win64; x64"),
    ("darwin", "Macintosh; Intel Mac OS X 10_15_7"),
    ("linux", "X11; Linux x86_64"),
    ("freebsd14", "X11; Linux x86_64"),
])
def test_the_ua_names_this_os(platform, token):
    ua = desktop_chrome_ua("140.0.7339.225", platform)
    assert f"({token})" in ua


def test_the_ua_carries_the_engines_major_in_reduced_form():
    ua = desktop_chrome_ua("140.0.7339.225", "linux")
    assert "Chrome/140.0.0.0 " in ua
    assert "QtWebEngine" not in ua
    assert ua.startswith("Mozilla/5.0 (") and ua.endswith("Safari/537.36")


def test_the_ua_follows_a_future_engine():
    assert "Chrome/151.0.0.0" in desktop_chrome_ua("151.0.7922.71", "win32")


def test_the_brand_list_keeps_the_engines_grease_and_adds_chrome():
    default = {"Chromium": "140.0.7339.225", "Not=A?Brand": "24.0.0.0"}
    out = desktop_brand_list(default, "140.0.7339.225")
    assert list(out) == ["Chromium", "Not=A?Brand", "Google Chrome"]
    assert out == {"Chromium": "140.0.7339.225", "Not=A?Brand": "24.0.0.0",
                   "Google Chrome": "140.0.7339.225"}


def test_the_brand_list_never_duplicates_a_real_brand():
    default = {"Google Chrome": "1.0", "Chromium": "1.0", "Not?A_Brand": "99.0.0.0"}
    out = desktop_brand_list(default, "140.0.7339.225")
    assert out["Google Chrome"] == "140.0.7339.225"
    assert out["Chromium"] == "140.0.7339.225"
    assert out["Not?A_Brand"] == "99.0.0.0"
    assert len(out) == 3


def test_an_empty_default_still_gives_both_real_brands():
    assert desktop_brand_list({}, "140.0.1.2") == {
        "Chromium": "140.0.1.2", "Google Chrome": "140.0.1.2"}
