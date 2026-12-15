"""The pane controller's half of #991, without a QApplication.

``open_pane``, ``set_session`` and ``_session_landing`` are called unbound on
a stub carrying only what they touch, so the rule is tested without building a
web view: the first open in a session lands on the session's bank, a reopen in
the same session keeps the page, a new session lands again, an explicit url
always wins, and with nothing to land on the old open-mode path runs.

Run with: pytest tests/app/test_browser_pane_follows_session.py --no-cov -v
"""
import types

from app.browser_pane import BrowserPaneController as C


class _View:
    def __init__(self):
        self.loaded = []

    def load(self, qurl):
        self.loaded.append(qurl.toString())


def _stub(sources, *, has_page=False):
    s = types.SimpleNamespace()
    s.session_id = None
    s._landed_session = None
    s._view = _View()
    s.refreshes = 0
    s.ua = []
    s._sources_provider = lambda: sources(s.session_id)

    def refresh():
        s.refreshes += 1

    s.refresh_shortcuts = refresh
    s._restore_zoom = lambda: None
    s._show_widget = lambda: None
    s._notify_pane_state = lambda: None
    s.get_status = lambda: {'open': True}
    s._has_loaded_page = lambda: has_page or bool(s._view.loaded)
    s._opening_url = lambda: 'about:blank#setting'
    s._apply_desktop_site = lambda on, reload=True: s.ua.append(on)
    s._session_landing = lambda: C._session_landing(s)
    s.open_pane = lambda url='': C.open_pane(s, url)
    s.set_session = lambda sid: C.set_session(s, sid)
    # Loads go through _load since #1028, which moves a local tab back to the
    # question bank profile first; these stubs have no local tabs.
    s._is_local_view = lambda view: False
    s._load = lambda url: C._load(s, url)
    return s


BANKS = {
    1: [{'id': 10, 'url': 'https://uw.example', 'link_order': 1,
         'desktop_site': True, 'is_session_source': False},
        {'id': 11, 'url': 'https://amboss.example', 'link_order': 2,
         'desktop_site': False, 'is_session_source': True}],
    2: [{'id': 12, 'url': 'https://nbme.example', 'link_order': 1,
         'desktop_site': True, 'is_session_source': False}],
    3: [],
}


def _sources(session_id):
    return BANKS.get(session_id, [])


def test_the_first_open_in_a_session_lands_on_its_bank():
    s = _stub(_sources)
    s.set_session(1)
    s.open_pane()
    assert s._view.loaded == ['https://amboss.example']
    assert s.ua == [False]  # the bank's own desktop-site setting


def test_reopening_in_the_same_session_keeps_the_page():
    s = _stub(_sources)
    s.set_session(1)
    s.open_pane()
    s.open_pane()
    assert s._view.loaded == ['https://amboss.example']


def test_a_new_session_lands_again_even_with_a_page_open():
    s = _stub(_sources)
    s.set_session(1)
    s.open_pane()
    s.set_session(None)  # a page load in between
    s.set_session(2)
    s.open_pane()
    assert s._view.loaded == ['https://amboss.example', 'https://nbme.example']


def test_coming_back_to_the_same_session_does_not_reload():
    s = _stub(_sources)
    s.set_session(1)
    s.open_pane()
    s.set_session(None)
    s.set_session(1)
    s.open_pane()
    assert s._view.loaded == ['https://amboss.example']


def test_an_explicit_url_wins_and_does_not_spend_the_landing():
    s = _stub(_sources)
    s.set_session(1)
    s.open_pane('https://other.example')
    s.open_pane()
    assert s._view.loaded == ['https://other.example', 'https://amboss.example']


def test_nothing_to_land_on_falls_back_to_the_setting():
    s = _stub(_sources)
    s.set_session(3)
    s.open_pane()
    assert s._view.loaded == ['about:blank#setting']


def test_no_session_uses_the_setting():
    s = _stub(_sources)
    s.open_pane()
    assert s._view.loaded == ['about:blank#setting']


def test_changing_the_session_rebuilds_the_buttons_once():
    s = _stub(_sources)
    s.set_session(1)
    s.set_session(1)
    s.set_session(0)
    assert s.refreshes == 2
    assert s.session_id is None
