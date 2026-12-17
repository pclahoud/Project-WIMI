"""
Main Application Window for WIMI
PyQt6 window with embedded QWebEngineView for the UI
"""

import os
import sys
from pathlib import Path
from typing import Optional


def get_resource_path(relative_path: str) -> Path:
    """
    Get absolute path to a resource, works for dev and PyInstaller.
    
    In development: paths are relative to the src directory.
    In frozen mode: paths are relative to the executable directory.
    """
    if getattr(sys, 'frozen', False):
        # Running as compiled executable
        base_path = Path(sys.executable).parent
    else:
        # Running in development
        base_path = Path(__file__).parent.parent
    
    return base_path / relative_path

from PyQt6.QtWidgets import (
    QMainWindow, QVBoxLayout, QWidget, QApplication,
    QMenuBar, QMenu, QStatusBar, QMessageBox, QFileDialog, QSplitter
)
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWebEngineCore import QWebEngineSettings, QWebEnginePage
from PyQt6.QtWebChannel import QWebChannel
from PyQt6.QtCore import QUrl, Qt, QSize
from PyQt6.QtGui import QAction, QKeySequence, QShortcut, QIcon

from app import APP_VERSION
from app.bridge import DatabaseBridge
from app.browser_pane import BrowserPaneController
from app.media_manager import MediaManager
from app import window_geometry
from database import MasterDatabase, UserDatabase
from app_logging import ErrorLogger, JavaScriptErrorBridge


class WIMIWebPage(QWebEnginePage):
    """Custom web page to handle JavaScript console messages"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
    
    def javaScriptConsoleMessage(self, level, message, line, source):
        """Capture JavaScript console messages for debugging"""
        level_names = {0: 'INFO', 1: 'WARNING', 2: 'ERROR'}
        level_name = level_names.get(level, 'DEBUG')
        print(f"[JS {level_name}] {source}:{line} - {message}")


class MainWindow(QMainWindow):
    """
    Main application window with embedded web view.
    
    Features:
    - QWebEngineView for rendering HTML/CSS/JS UI
    - WebChannel bridge for Python-JavaScript communication
    - Hot reload capability (F5)
    - Menu bar with common actions
    - Status bar for feedback
    - Error logging integration
    """
    
    def __init__(
        self,
        master_db: Optional[MasterDatabase] = None,
        user_db: Optional[UserDatabase] = None,
        error_logger: Optional[ErrorLogger] = None,
        dev_mode: bool = True,
        app_data_dir: Optional[Path] = None,
        plugin_manager=None,
        initial_page: str = 'index.html'
    ):
        super().__init__()

        self.master_db = master_db
        self.user_db = user_db
        self.error_logger = error_logger or ErrorLogger(mode='development' if dev_mode else 'production')
        self.dev_mode = dev_mode
        self.app_data_dir = app_data_dir or Path(__file__).parent.parent.parent / 'app_data'
        self.plugin_manager = plugin_manager
        
        # Media manager (will be initialized when user_db is set)
        self.media_manager: Optional[MediaManager] = None
        
        # Path configuration - handles both dev and frozen modes
        self.is_frozen = getattr(sys, 'frozen', False)
        if self.is_frozen:
            # PyInstaller sets sys._MEIPASS to the temp/data directory
            # This works on both Windows (_internal/) and macOS (.app bundle)
            self.src_dir = Path(sys.executable).parent
            self.web_dir = Path(sys._MEIPASS) / 'web'
            print(f"[FROZEN] Executable: {sys.executable}")
            print(f"[FROZEN] _MEIPASS: {sys._MEIPASS}")
            print(f"[FROZEN] Web dir: {self.web_dir}")
            print(f"[FROZEN] Web dir exists: {self.web_dir.exists()}")
        else:
            self.src_dir = Path(__file__).parent.parent
            self.web_dir = self.src_dir / 'web'
        self.static_dir = self.web_dir
        
        # Initialize UI components
        self._setup_window()
        self._setup_web_view()
        self._setup_web_channel()
        self._setup_browser_pane()
        self._setup_assistant_panel()
        self._setup_media_handler()
        self._setup_menu_bar()
        self._setup_status_bar()
        self._setup_shortcuts()
        
        # Load initial page (test mode constructs with the default and
        # re-issues load_page('index.html') itself after its page swap)
        self.load_page(initial_page)
    
    def _setup_window(self):
        """Configure the main window properties"""
        self._update_window_title()
        # The fixed request test mode keeps, so every scenario's viewport is
        # the one the suite is measured against. A real launch replaces it
        # with the remembered place or a screen-sized default before the
        # window is shown (run_application -> app.window_geometry.restore).
        self.setGeometry(100, 100, 1400, 900)
        self.setMinimumSize(QSize(window_geometry.MIN_WIDTH, window_geometry.MIN_HEIGHT))
        # Set by run_application only, so test mode never writes a place.
        self.remember_geometry = False
        
        # The window icon: WIMI the fox (assets/wimi_icon*.svg, rendered by
        # scripts/build_icons.py). Frozen, the PNGs are data under _MEIPASS
        # (both specs stage src/assets as 'assets'); the executable's own
        # icon comes from the spec's icon= instead.
        assets_dir = (Path(sys._MEIPASS) / 'assets') if self.is_frozen \
            else (self.src_dir / 'assets')
        icon = QIcon()
        for size in (16, 32, 64, 256):
            icon_path = assets_dir / f'icon_{size}.png'
            if icon_path.exists():
                icon.addFile(str(icon_path), QSize(size, size))
        if not icon.isNull():
            self.setWindowIcon(icon)
        
        # Create central widget and layout
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        
        layout = QVBoxLayout(central_widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        
        self.central_layout = layout

    def _update_window_title(self):
        """Set the window title, including the open profile's display name."""
        if self.user_db is None:
            self.setWindowTitle('WIMI - Why I Missed It')
            return
        display_name = self.user_db.username
        if self.master_db is not None:
            try:
                user = self.master_db.get_user(user_id=self.user_db.user_id)
                if user is not None and user.display_name:
                    display_name = user.display_name
            except Exception:
                pass  # fall back to the username
        self.setWindowTitle(f'WIMI — {display_name}')

    def _setup_web_view(self):
        """Initialize and configure the web view"""
        self.web_view = QWebEngineView()
        
        # Use custom page for console message capture
        self.web_page = WIMIWebPage(self.web_view)
        self.web_view.setPage(self.web_page)
        
        # Configure web settings
        settings = self.web_view.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        
        if self.dev_mode and not self.is_frozen:
            # Enable developer tools in dev mode (not in production builds)
            settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
        
        # Handle file downloads (e.g. export JSON from subject tree)
        self.web_page.profile().downloadRequested.connect(self._handle_download)

        # Add to layout inside a splitter so the browser pane (a second
        # QWebEngineView, hidden by default — see _setup_browser_pane)
        # can sit beside the app view. External sites can't be iframed
        # (X-Frame-Options/CSP), hence native Qt chrome for the pane.
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)

        # Make the seam between the app and the browser pane obvious.
        #
        # Qt's default handle is a hairline, which reads as a rendering
        # artifact rather than a divider you can drag -- and the two sides
        # are entirely different documents (the app's own page on the
        # left, a question bank on the right), so the boundary carries
        # real meaning. A 7px bar with a centred grip mark says "these are
        # two things" and "this moves"; the accent on hover confirms the
        # second before you press.
        #
        # The colours are fixed rather than themed: the handle sits
        # between a page that follows the student's WIMI theme and a page
        # styled by whoever runs the question bank, so there is no theme
        # it could inherit that is right on both sides. A mid-slate reads
        # against light and dark alike.
        self.splitter.setHandleWidth(7)
        self.splitter.setStyleSheet("""
            QSplitter::handle:horizontal {
                background: qlineargradient(
                    x1:0, y1:0, x2:0, y2:1,
                    stop:0.00 #cbd5e1,
                    stop:0.44 #cbd5e1,
                    stop:0.45 #64748b,
                    stop:0.55 #64748b,
                    stop:0.56 #cbd5e1,
                    stop:1.00 #cbd5e1);
                border-left: 1px solid #94a3b8;
                border-right: 1px solid #94a3b8;
            }
            QSplitter::handle:horizontal:hover {
                background: #2563eb;
                border-left-color: #2563eb;
                border-right-color: #2563eb;
            }
            QSplitter::handle:horizontal:pressed {
                background: #1d4ed8;
                border-left-color: #1d4ed8;
                border-right-color: #1d4ed8;
            }
        """)

        self.splitter.addWidget(self.web_view)
        self.central_layout.addWidget(self.splitter)
    
    def _handle_download(self, download):
        """Handle file download requests from the web view (e.g. JSON export)"""
        suggested_name = download.downloadFileName()
        path, _ = QFileDialog.getSaveFileName(
            self, 'Save File', suggested_name
        )
        if path:
            file_path = Path(path)
            download.setDownloadDirectory(str(file_path.parent))
            download.setDownloadFileName(file_path.name)
            download.accept()
        else:
            download.cancel()

    def _setup_web_channel(self):
        """Set up the WebChannel for Python-JavaScript communication"""
        self.channel = QWebChannel()
        
        # Create database bridge
        self.db_bridge = DatabaseBridge(
            master_db=self.master_db,
            user_db=self.user_db,
            error_logger=self.error_logger
        )
        
        # Wire up plugin manager
        if self.plugin_manager:
            self.db_bridge.plugin_manager = self.plugin_manager
            self.db_bridge._plugin_registry = self.plugin_manager.get_plugin_registry()

        # Profile-switch hook: when a bridge slot swaps in a new user_db
        # (selectProfile in production, loadTestUserDatabase in test
        # mode), route through set_user_database() so the media manager /
        # scheme handler / plugin manager get rewired consistently.
        self.db_bridge.userDatabaseLoaded.connect(self._on_test_user_database_loaded)

        # #984 Wave 1: tell open pages when an assistant files a proposal on
        # another connection (bridge.assistantEvent). Main-thread QTimer.
        from app.assistant_notifier import AssistantNotifier
        self.assistant_notifier = AssistantNotifier(self.db_bridge, parent=self)
        self.assistant_notifier.start()

        # #984 Wave 5: an assistant moves this window through the driver,
        # never by loading a page itself (the page leaves on its own). The
        # bridge's screen slots and the in-app MCP server's screen tools
        # reach it as db_bridge._screen_driver.
        from app.screen_driver import ScreenDriver
        self.screen_driver = ScreenDriver(self.db_bridge, parent=self)
        self.db_bridge._screen_driver = self.screen_driver

        # Create JavaScript error bridge
        self.js_error_bridge = JavaScriptErrorBridge(self.error_logger)
        
        # Register objects with the channel
        self.channel.registerObject('bridge', self.db_bridge)
        self.channel.registerObject('errorBridge', self.js_error_bridge)
        
        # Attach channel to the page
        self.web_page.setWebChannel(self.channel)
    
    def _setup_browser_pane(self):
        """Build the embedded browser pane.

        A second QWebEngineView with its own persistent profile, living
        in the right half of the splitter and hidden until a page calls
        the openBrowserPane bridge slot. Lets a question bank sit beside
        the entry form without alt-tabbing.

        Must run after _setup_web_channel() (the bridge must exist to
        attach the controller to) and after _setup_web_view() (the
        splitter must exist).
        """
        # The controller takes the window and derives run_js_in_app,
        # app_data_dir and error_logger from it. It resolves
        # web_view.page() at call time rather than capturing
        # self.web_page: test mode swaps the view's page after
        # construction, and a captured reference would go stale.
        self.browser_pane = BrowserPaneController(self)
        # #984 Wave 6: the pane is one page of the right-hand slot it shares
        # with the assistant panel (owner's answer 12, A); see app.side_slot.
        from app.side_slot import SideSlot
        self.side_slot = SideSlot(self.splitter)
        self.browser_pane.attach_to_splitter(self.splitter, slot=self.side_slot)

        # Shortcut buttons come from the student's question sources. Both
        # callables resolve self.user_db at call time rather than closing
        # over it: the database is swapped on profile switch, and a
        # captured reference would keep serving the previous profile's
        # banks. A missing database yields an empty row, not an error —
        # the profile picker runs before any user database is attached.
        # With a session named by the app page, only that session's exam's
        # banks (#991). The session is read off the controller at call time
        # for the same reason the database is.
        def _pane_sources():
            db = getattr(self, 'user_db', None)
            if not db:
                return []
            return db.get_pane_sources(
                getattr(self.browser_pane, 'session_id', None))

        def _pane_source_opened(source_id):
            db = getattr(self, 'user_db', None)
            if db:
                db.touch_pane_source(source_id)

        self.browser_pane.set_sources_provider(
            _pane_sources, on_opened=_pane_source_opened
        )

        # Pane state: where it opens, how wide it was, what zoom. Same
        # call-time resolution, same "no database is an empty answer
        # rather than an error" rule as the sources provider above.
        # Six values from two stores since m021 (#126): open mode,
        # default bank and shortcut behaviour are stated preferences that
        # follow the student, while the last URL, the split and the zoom
        # describe THIS machine's window and stay behind. Both sides go
        # through get_all_settings / update_settings so the pane never
        # has to know which is which.
        def _pane_state():
            db = getattr(self, 'user_db', None)
            if not db:
                return {}
            s = db.get_all_settings()
            return {
                'open_mode': s.get('pane_open_mode'),
                'default_source_id': s.get('pane_default_source_id'),
                'last_url': s.get('pane_last_url'),
                'split_app_pct': s.get('pane_split_app_pct'),
                'zoom_pct': s.get('pane_zoom_pct'),
                'shortcut_opens': s.get('pane_shortcut_opens'),
            }

        def _pane_state_save(**fields):
            db = getattr(self, 'user_db', None)
            if db and fields:
                db.update_settings(**fields)

        self.browser_pane.set_state_provider(_pane_state, saver=_pane_state_save)

        # Every page load forgets the session (#991); the entry form names it
        # again through setBrowserPaneSession once it knows it. A page that
        # never names one therefore shows every bank, and leaving the entry
        # form cannot leave its exam's filter on the pane. The view's signal
        # follows whichever page the view holds, so test mode's page swap
        # does not disconnect it.
        self.web_view.loadStarted.connect(
            lambda: self.browser_pane.set_session(None))
        # #1092: a page leaving takes its microphone with it, so the WIMI
        # panel's button is not left waiting on a page that is gone.
        self.web_view.loadStarted.connect(self._release_main_view_microphone)

        # BrowserPaneBridgeMixin's slots (openBrowserPane /
        # closeBrowserPane / getBrowserPaneStatus) delegate to this.
        self.db_bridge._browser_pane_controller = self.browser_pane

        # #1104: what an outside MCP client does in the pane is drawn on the
        # pane's activity bar, which answers its prompts and holds its Stop.
        driver = getattr(self, 'screen_driver', None)
        if driver is not None and getattr(driver, 'outside', None) is not None:
            self.browser_pane.attach_outside_activity(driver.outside)

    def _release_main_view_microphone(self) -> None:
        """The main view is loading another page (#1092): a recording the
        old page held is discarded and its lock released."""
        release = getattr(self.db_bridge, 'release_microphone_for_view', None)
        if release is not None:
            try:
                release('main')
            except Exception as e:  # noqa: BLE001 - navigation must go on
                print(f"Microphone release on navigation failed: {e}")

    def _setup_assistant_panel(self):
        """Build the assistant panel (#984 Wave 6): its own view and
        QWebChannel, in the right-hand slot beside the question bank.

        Must run after _setup_browser_pane(), which builds the slot. The
        page itself loads the first time the panel opens.
        """
        from app.assistant_view import AssistantPanelController
        from app.bridge_domains.assistant_panel import AssistantPanelBridge
        self.assistant_bridge = AssistantPanelBridge(self.db_bridge, parent=self)
        self.assistant_panel = AssistantPanelController(
            self, self.assistant_bridge, self.side_slot, self.splitter)
        self.db_bridge._assistant_panel_controller = self.assistant_panel
        # #1024: the pane's right-click menu can hand a selection to it.
        pane = getattr(self, 'browser_pane', None)
        if pane is not None and hasattr(pane, 'set_selection_handler'):
            pane.set_selection_handler(self.assistant_panel.receive_selection)

    def _setup_media_handler(self):
        """Set up the media manager the bridge serves images through.

        Images reach the page as base64 data URLs built by the bridge
        (``_get_media_data_url``). A ``wimi-media://`` scheme handler used to
        be installed here too; nothing ever built such a URL, and it was
        deleted (#140).
        """
        # Initialize MediaManager if we have a user database
        if self.user_db:
            self.media_manager = MediaManager(
                base_path=self.app_data_dir,
                user_id=self.user_db.user_id,
                username=self.user_db.username,
                # Thumbnail failures are reported through this and nowhere
                # else (#139). All three construction sites pass it.
                error_logger=self.error_logger
            )
        else:
            # Create a placeholder manager (will be updated when user_db is set)
            self.media_manager = MediaManager(
                base_path=self.app_data_dir,
                user_id=0,
                username='temp',
                error_logger=self.error_logger
            )
        
        # Store reference in bridge for access from JavaScript
        self.db_bridge.media_manager = self.media_manager

        # #1153: where an assistant's image change finds its file (media.add's
        # ``ready``), by this window's own app data folder.
        from database.proposal_ops_media import media_dir_for, set_media_dir_resolver
        set_media_dir_resolver(media_dir_for(self.app_data_dir))
        if self.user_db:
            self._release_assistant_media_files()
            self._reconcile_assistant_anki_changes()

        # Give plugins access to the media manager
        if self.plugin_manager:
            self.plugin_manager.set_media_manager(self.media_manager)

        if self.dev_mode:
            print(f"Media handler installed for: {self.media_manager.user_media_path}")
    
    def _setup_menu_bar(self):
        """Create the application menu bar"""
        menu_bar = self.menuBar()
        
        # File Menu
        file_menu = menu_bar.addMenu('&File')
        
        new_exam_action = QAction('&New Exam Setup...', self)
        new_exam_action.setShortcut(QKeySequence.StandardKey.New)
        new_exam_action.triggered.connect(lambda: self.load_page('wizards/exam_wizard.html'))
        file_menu.addAction(new_exam_action)
        
        settings_action = QAction('&Settings...', self)
        settings_action.setShortcut(QKeySequence('Ctrl+,'))
        settings_action.triggered.connect(lambda: self.load_page('settings.html'))
        file_menu.addAction(settings_action)

        switch_profile_action = QAction('Switch &Profile…', self)
        switch_profile_action.triggered.connect(lambda: self.load_page('profile_select.html'))
        file_menu.addAction(switch_profile_action)

        file_menu.addSeparator()

        exit_action = QAction('E&xit', self)
        exit_action.setShortcut(QKeySequence.StandardKey.Quit)
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)
        
        # View Menu
        view_menu = menu_bar.addMenu('&View')
        
        reload_action = QAction('&Reload', self)
        reload_action.setShortcut(QKeySequence.StandardKey.Refresh)
        reload_action.triggered.connect(self.reload_page)
        view_menu.addAction(reload_action)

        # The browser pane lives in the menu rather than on a page,
        # because it is useful from every page and a per-page button
        # would need HTML, CSS and JS wiring repeated on each one. The
        # bridge slots still exist so a page can open the pane AT a
        # specific URL; this is just the always-available toggle.
        self.browser_pane_action = QAction('&Browser Pane', self)
        self.browser_pane_action.setCheckable(True)
        self.browser_pane_action.setShortcut(QKeySequence('Ctrl+B'))
        self.browser_pane_action.setStatusTip(
            'Show a web browser beside the app, for a question bank')
        self.browser_pane_action.triggered.connect(self._toggle_browser_pane)
        view_menu.addAction(self.browser_pane_action)

        # #984 Wave 6: the assistant panel shares the pane's slot, so
        # showing one hides the other. Ctrl+Shift+A is used nowhere else in
        # WIMI (Ctrl+B is the pane, Ctrl+Shift+N is Quick note on a page).
        self.assistant_panel_action = QAction('&WIMI', self)
        self.assistant_panel_action.setCheckable(True)
        self.assistant_panel_action.setShortcut(QKeySequence('Ctrl+Shift+A'))
        self.assistant_panel_action.setStatusTip(
            'Show WIMI, your assistant, beside the app, in the question bank\'s place')
        self.assistant_panel_action.triggered.connect(self._toggle_assistant_panel)
        view_menu.addAction(self.assistant_panel_action)
        # The pane's check mark follows the slot too: opening the assistant closes
        # the pane through its own close, which a menu check mark cannot see.
        if getattr(self, 'side_slot', None) is not None:
            self.side_slot.changed = self._sync_side_actions
        
        if self.dev_mode:
            view_menu.addSeparator()
            
            dev_tools_action = QAction('&Developer Tools', self)
            dev_tools_action.setShortcut(QKeySequence('F12'))
            dev_tools_action.triggered.connect(self._open_dev_tools)
            view_menu.addAction(dev_tools_action)
        
        # Help Menu
        help_menu = menu_bar.addMenu('&Help')
        
        about_action = QAction('&About WIMI', self)
        about_action.triggered.connect(self._show_about)
        help_menu.addAction(about_action)
    
    def _toggle_browser_pane(self, checked: bool):
        """Show or hide the browser pane from the View menu.

        Keeps the menu item's checked state in step with what actually
        happened: if the controller is missing or refuses, the check mark is
        put back rather than left claiming a pane that is not there.
        """
        pane = getattr(self, 'browser_pane', None)
        if pane is None:
            self.browser_pane_action.setChecked(False)
            return
        try:
            state = pane.open_pane('') if checked else pane.close_pane()
        except Exception as e:  # noqa: BLE001 — a menu action must not crash the app
            if self.error_logger:
                self.error_logger.error(f'Browser pane toggle failed: {e}')
            self.browser_pane_action.setChecked(not checked)
            return
        if isinstance(state, dict) and 'open' in state:
            self.browser_pane_action.setChecked(bool(state['open']))

    def _toggle_assistant_panel(self, checked: bool):
        """Show or hide the assistant panel from the View menu."""
        panel = getattr(self, 'assistant_panel', None)
        if panel is None:
            self.assistant_panel_action.setChecked(False)
            return
        try:
            state = panel.open_panel() if checked else panel.close_panel()
        except Exception as e:  # noqa: BLE001 - a menu action must not crash the app
            if self.error_logger:
                self.error_logger.error(f'Assistant panel toggle failed: {e}')
            self.assistant_panel_action.setChecked(not checked)
            return
        self.assistant_panel_action.setChecked(bool(state.get('open')))

    def _sync_side_actions(self, current):
        """Keep both View menu check marks true to what the slot shows."""
        for action, name in ((getattr(self, 'browser_pane_action', None), 'bank'),
                             (getattr(self, 'assistant_panel_action', None), 'assistant')):
            if action is not None:
                action.setChecked(current == name)

    def _setup_status_bar(self):
        """Create the status bar, shown only in a development checkout.

        Its messages ("Loaded: index.html", "Page reloaded", "User database
        loaded") are for whoever is developing WIMI, and a student reported
        them as a stray bar in the release build, costing a strip of screen
        height. The widget still exists in every build, because several
        paths call ``showMessage`` on it; a frozen build (release or test)
        just never shows it.
        """
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage('Ready')
        self.status_bar.setVisible(not self.is_frozen)
    
    def _setup_shortcuts(self):
        """Set up keyboard shortcuts"""
        # F5 for hot reload
        reload_shortcut = QShortcut(QKeySequence('F5'), self)
        reload_shortcut.activated.connect(self.reload_page)
        
        # Ctrl+Shift+I for dev tools (if in dev mode)
        if self.dev_mode:
            dev_shortcut = QShortcut(QKeySequence('Ctrl+Shift+I'), self)
            dev_shortcut.activated.connect(self._open_dev_tools)
    
    def load_page(self, page_name: str):
        """
        Load an HTML page from the web directory.
        
        Args:
            page_name: Relative path to the HTML file from web/html/
        """
        # Construct the full path
        page_path = self.web_dir / 'html' / page_name
        
        if not page_path.exists():
            self.error_logger.error(
                f"Page not found: {page_path}",
                context={'page_name': page_name}
            )
            self.status_bar.showMessage(f'Error: Page not found - {page_name}')
            return
        
        # Load the page
        url = QUrl.fromLocalFile(str(page_path))
        self.web_view.setUrl(url)
        
        self.status_bar.showMessage(f'Loaded: {page_name}')
        
        if self.dev_mode:
            print(f"Loaded page: {page_path}")
    
    def reload_page(self):
        """Reload the current page (hot reload)"""
        self.web_view.reload()
        self.status_bar.showMessage('Page reloaded')
        
        if self.dev_mode:
            print("Page reloaded")
    
    def _open_dev_tools(self):
        """Open browser developer tools (dev mode only)"""
        if self.dev_mode:
            # Create a new window for dev tools
            self.dev_tools = QWebEngineView()
            self.web_page.setDevToolsPage(self.dev_tools.page())
            self.dev_tools.setWindowTitle('WIMI Developer Tools')
            self.dev_tools.resize(1200, 800)
            self.dev_tools.show()
    
    def _show_about(self):
        """Show the About dialog"""
        QMessageBox.about(
            self,
            'About WIMI',
            '<h2>WIMI - Why I Missed It</h2>'
            f'<p>Version {APP_VERSION}</p>'
            '<p>A metacognitive exam preparation tool for analyzing '
            'mistakes and improving learning outcomes.</p>'
            '<p>© 2025 Project WIMI</p>'
        )
    
    def _release_assistant_media_files(self) -> None:
        """On opening a profile, remove the image files no assistant change
        needs any more (#1153): one a crash left between an undo's commit and
        its delete, or one whose image went with a deleted entry. Never
        stops a profile opening."""
        try:
            from app.assistant.media_release import release_assistant_media_files
            release_assistant_media_files(self.user_db, self.media_manager)
        except Exception as exc:  # noqa: BLE001 - housekeeping only
            self.error_logger.error(
                f"Could not remove the assistant's unused image files: {exc}",
                context={'phase': 'profile open'})

    def _reconcile_assistant_anki_changes(self) -> None:
        """On opening a profile: an assistant's change to Anki that WIMI
        closed in the middle of is asked about once (#1203 Wave 1, the
        bridge's ``assistant_reconcile``). Never stops a profile opening."""
        reconcile = getattr(self.db_bridge, 'reconcile_assistant_anki_changes', None)
        if callable(reconcile):
            reconcile()

    def set_user_database(self, user_db: UserDatabase):
        """Update the user database reference"""
        old_db = self.user_db
        self.user_db = user_db
        self.db_bridge.set_user_database(user_db)

        # Update media manager for new user
        self.media_manager = MediaManager(
            base_path=self.app_data_dir,
            user_id=user_db.user_id,
            username=user_db.username,
            error_logger=self.error_logger
        )
        self.db_bridge.media_manager = self.media_manager
        self._release_assistant_media_files()
        self._reconcile_assistant_anki_changes()

        # Give plugins access to the updated media manager, then reload them
        # for the incoming profile -- before the outgoing database is closed
        # below, because every loaded PluginAPI still holds it (#505).
        if self.plugin_manager:
            self.plugin_manager.set_media_manager(self.media_manager)
            try:
                self.plugin_manager.set_user_database(user_db)
            except Exception as exc:
                self.error_logger.error(
                    f"Failed to reload plugins for the new profile: {exc}",
                    context={'user_id': user_db.user_id}
                )
            self.db_bridge._plugin_registry = self.plugin_manager.get_plugin_registry()

        # Close the outgoing user database. Nothing else closes it, and
        # a lingering SQLite WAL handle keeps the file locked on Windows,
        # which would block a later export/delete of that profile.
        if old_db is not None and old_db is not user_db:
            try:
                old_db.close()
            except Exception as exc:
                self.error_logger.error(
                    f"Failed to close previous user database: {exc}",
                    context={'old_user_id': getattr(old_db, 'user_id', None)}
                )

        self._update_window_title()
        self.status_bar.showMessage(f'User database loaded')

    def _on_test_user_database_loaded(self, user_id: int) -> None:
        """Complete the user-DB wiring after a bridge slot (selectProfile
        in production, loadTestUserDatabase in test mode) has set
        bridge.user_db. The bridge can't reach the media manager / scheme
        handler / plugin manager directly, so we route through the
        existing set_user_database() which knows how to wire all four.
        """
        user_db = self.db_bridge.user_db
        if user_db is None:
            # Slot fired the signal but cleared user_db before we got
            # here — race that shouldn't happen, but bail safely.
            return
        self.set_user_database(user_db)

    def closeEvent(self, event):
        """Handle window close event"""
        # Clean up resources
        if hasattr(self, 'dev_tools'):
            self.dev_tools.close()

        # Detach and delete the browser pane's pages before its persistent
        # QWebEngineProfile is released (#153). Two things about this call:
        #
        # getattr, not self.browser_pane: the pane is an OPTIONAL feature --
        # the bridge slots degrade to 'browser pane not available' when no
        # controller is attached -- and teardown must not be the one thing
        # that assumes it exists.
        #
        # try/except, because a window that cannot close is worse than a
        # profile released in the wrong order: the databases below still have
        # to be closed, or a SQLite WAL handle keeps the profile file locked.
        # The assistant panel's page first, on the same rule (#153), and its
        # conversation and jobs thread with it (#984 Wave 6, answer 13).
        panel = getattr(self, 'assistant_panel', None)
        if panel is not None:
            try:
                panel.teardown()
            except Exception as exc:  # noqa: BLE001 - close must not raise
                logger = getattr(self, 'error_logger', None)
                if logger is not None:
                    logger.error(
                        f"Assistant panel teardown failed on close: {exc}",
                        context={'phase': 'closeEvent'}
                    )

        pane = getattr(self, 'browser_pane', None)
        if pane is not None:
            try:
                pane.teardown()
            except Exception as exc:  # noqa: BLE001 - close must not raise
                logger = getattr(self, 'error_logger', None)
                if logger is not None:
                    logger.error(
                        f"Browser pane teardown failed on close: {exc}",
                        context={'phase': 'closeEvent'}
                    )

        # Stop the folder-sync worker and discard anything it staged but
        # never handed back. A push whose job was never polled -- the window
        # closed mid-sync -- otherwise leaves a sealed copy of the whole
        # profile in app_data for good (#123).
        if getattr(self, 'db_bridge', None) is not None:
            self.db_bridge.teardownFolderSync()
            # The Anki worker likewise (#784): drop jobs nobody polled, so no
            # finish phase writes to a database this method is about to close.
            # getattr because the bridge is sometimes a stand-in in tests.
            teardown_anki = getattr(self.db_bridge, 'teardownAnki', None)
            if teardown_anki is not None:
                teardown_anki()

        # Remember where the window is, before master_db closes below.
        if getattr(self, 'remember_geometry', False):
            window_geometry.save(self, self.master_db)

        # Close database connections. After the teardown above, deliberately:
        # phase 3 of a sync job runs on this thread and may touch master_db.
        if self.user_db:
            self.user_db.close()
        if self.master_db:
            self.master_db.close()

        event.accept()


def run_application(
    master_db: Optional[MasterDatabase] = None,
    user_db: Optional[UserDatabase] = None,
    dev_mode: bool = True,
    app_data_dir: Optional[Path] = None,
    plugin_manager=None,
    initial_page: str = 'index.html',
    error_logger=None
) -> int:
    """
    Run the WIMI application.

    Args:
        master_db: Optional master database instance
        user_db: Optional user database instance
        dev_mode: Whether to run in development mode
        app_data_dir: Path to application data directory
        plugin_manager: Optional PluginManager instance
        initial_page: First page to load ('profile_select.html' when
            startup profile resolution decides to show the picker)

    Returns:
        Application exit code
    """
    # app.data_startup may have made one already, to ask about old data.
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName('WIMI')
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName('Project WIMI')

    # Create and show main window
    window = MainWindow(
        master_db=master_db,
        user_db=user_db,
        error_logger=error_logger,
        dev_mode=dev_mode,
        app_data_dir=app_data_dir,
        plugin_manager=plugin_manager,
        initial_page=initial_page
    )
    # Drain the log from aboutToQuit (#278). Installed here because this
    # is the first point where both halves exist: the ErrorLogger is built
    # before any QApplication (Logging invariant 4), so it cannot connect
    # itself.
    #
    # window.error_logger, not the error_logger parameter: the parameter is
    # Optional and MainWindow falls through to minting its own, so
    # connecting the argument would leave the minted logger -- the one
    # actually receiving records -- with no hook at all. Reading it back off
    # the window attaches to whichever logger won.
    window.error_logger.install_shutdown_hook(app)

    # Open where the student left the window, or sized to the screen on a
    # first launch (app/window_geometry.py). Before show(), so it never
    # flashes at the fixed default first.
    window.remember_geometry = True
    window_geometry.restore(window, master_db, app)

    window.show()

    # Auto-start MCP SSE server if enabled in preferences
    _auto_start_mcp_server(window)

    return app.exec()


def _auto_start_mcp_server(window):
    """Start the MCP SSE server on launch if the user has it enabled."""
    try:
        bridge = window.db_bridge
        if not bridge or not bridge.user_db:
            return

        # mcp_server_* is device-local since m021 (#126): the server
        # binds a TCP port on THIS machine, so a port that is free on the
        # desktop may be taken on the laptop and "the server is running"
        # is a fact about one machine's processes.
        prefs = bridge.user_db.get_device_settings()
        if prefs and prefs.mcp_server_enabled:
            import json
            result_json = bridge.startMcpServer(
                json.dumps({'port': prefs.mcp_server_port})
            )
            result = json.loads(result_json)
            if result.get('success'):
                port = result.get('data', {}).get('port', prefs.mcp_server_port)
                print(f'MCP server auto-started on port {port}')
            else:
                print(f'MCP server auto-start failed: {result.get("error", "unknown")}')
    except Exception as e:
        print(f'MCP server auto-start error: {e}')


if __name__ == '__main__':
    sys.exit(run_application())
