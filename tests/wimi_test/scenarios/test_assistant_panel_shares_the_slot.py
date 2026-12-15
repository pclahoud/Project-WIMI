"""#984 Wave 6: the assistant panel shares the right-hand slot with the
question bank, and the app keeps room to work at the reference viewport.

Owner's answer 12 (A): the panel is an ALTERNATIVE to the bank in one
place, not a third column. The plan measured why: a third column at the
1130x689 reference window leaves the app about 516 px, under the 640 px
breakpoints. So this resizes WIMI's real window (not a CSS emulation, which
would not move the splitter) to 1130x689 and requires the app view to stay
at or above 640 px with the panel open. It then shows the bank and the
assistant in turn, and navigates the main view, which must leave the panel
where it is.

Measured on Linux offscreen at the commit that added it: app view 674 px,
panel 449 px, at a 1130x689 window. Offscreen never clamps a window, so a
native run on a scaled display is the measurement that matters (#752).
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call, panel_status, panel_tab, tab_poll
from _helpers.w114_form_ready import poll

APP_VIEW_FLOOR_PX = 640


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_takes_the_banks_place_and_leaves_the_app_640px(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    try:
        resized = call(wimi_page, "await api.resizeWindowForTest(1130, 689)")
        assert resized["window_width"] == 1130, resized
        status = call(wimi_page, "await api.openAssistantPanel()")
        assert status["open"] is True, status
        wimi_page.wait_for_timeout(300)
        status = panel_status(wimi_page)
        print(f"assistant panel at 1130x689: {status}")
        assert status["side_slot"] == "assistant", status
        assert status["app_view_width"] >= APP_VIEW_FLOOR_PX, status
        assert status["panel_width"] > 0, status

        with panel_tab(wimi_session) as tab:
            assert tab_poll(wimi_page, tab,
                            "!document.querySelector('.assistant-page').hasAttribute('inert')"), (
                "the panel's page never released its gate")
            assert tab_poll(wimi_page, tab,
                            "document.getElementById('assistant-problem').textContent"
                            ".includes('Settings')"), "an unconfigured panel says where to set it up"

            # The bank in the same place: showing it puts the assistant away.
            call(wimi_page, "await api.openBrowserPane('')")
            wimi_page.wait_for_timeout(200)
            status = panel_status(wimi_page)
            assert status["open"] is False and status["side_slot"] == "bank", status
            # And back: the assistant puts the bank away.
            call(wimi_page, "await api.openAssistantPanel()")
            wimi_page.wait_for_timeout(200)
            pane = call(wimi_page, "await api.getBrowserPaneStatus()")
            assert pane["open"] is False, pane
            assert panel_status(wimi_page)["side_slot"] == "assistant"

            # A navigation of the main view leaves the panel and its page alone.
            tab_marker = "window.__panelMarker = 7; true"
            assert tab_poll(wimi_page, tab, tab_marker)
            wimi_page.goto("settings")
            assert poll(wimi_page, "document.readyState === 'complete'")
            assert panel_status(wimi_page)["open"] is True
            assert tab_poll(wimi_page, tab, "window.__panelMarker === 7"), (
                "the panel's page was reloaded by a main-view navigation")
    finally:
        try:
            call(wimi_page, "await api.closeAssistantPanel()")
            call(wimi_page, "await api.closeBrowserPane()")
            call(wimi_page, "await api.resizeWindowForTest(1400, 900)")
        except Exception:  # noqa: BLE001 - teardown must not mask the assertion
            pass
