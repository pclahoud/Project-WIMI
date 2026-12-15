"""Embedded browser pane: a second web view beside the app view.

A ``QWebEngineView`` living in the right half of ``MainWindow``'s
``QSplitter``, hidden until a page asks for it, with its own persistent
``QWebEngineProfile`` under ``<app_data>/browser_pane/`` so qbank logins
survive restarts, and a small toolbar (Back / URL bar / Go / "Chrome
mode" UA toggle / close).

WIMI never drives the site: the pane navigates only where the student
types or clicks. Nothing is read out of the page and nothing is
screenshotted — the pane is a browser, not an observer.

The one way text leaves the page is the student's own (#1024, owner
2026-11-16): they select it and choose *Send selection to WIMI* in the
right-click menu, and the selected text, only, goes into the assistant
panel's message box, unsent. Since #831 Wave 4 (owner 2026-11-19) that text
also carries the labels (``alt``, ``aria-label``) of icons inside the
selection, read at that press and only from the selection, because question
banks show right and wrong as icons. The pane still reads nothing by itself.

**2026-11-21 (#1078, owner): the rule "nothing is read out of the page" is
REVERSED for one path.** The in-app assistant's ``read_bank_page`` tool reads
the text of the pane's current tab (the whole of ``document.body``, with icon
labels, through :data:`_BODY_TEXT_WITH_LABELS_JS`) whenever the assistant
decides to, behind its own switch (``device_settings.bank_page_read_enabled``,
m052, off until the student turns it on in Settings, Assistant). Each read is
drawn in the conversation as "The assistant read the page at <host>". It is
:meth:`BrowserPaneController.read_current_page`, reached only through the
screen driver's main-thread hop; it changes nothing in the page, never reads
a local file's tab or the PDF viewer, and is not the archived capture feature
(#154, #145): no extraction pipeline, nothing created from what it reads.
**RETRACTED IN PART 2026-12-04 (#1153 Wave 5, owner's source 1): "nothing
created from what it reads" is no longer true of images.**
``add_bank_image_to_entry`` copies one ``<img>`` of the current tab onto an
entry (:meth:`BrowserPaneController.fetch_page_image`), fetched with the
pane's own session, behind the control switch (m053) and the write switch,
and drawn in the chat as "WIMI copied an image from <host> to an entry";
``bank_list_images`` lists the tab's images behind the reading switch.
Still not the capture feature: no extraction pipeline, nothing
screenshotted, and only the one image the assistant names.
The rest of this paragraph is still true of everything else: the pane
navigates only where the student goes (until #1079, next paragraph), and
nothing is screenshotted.

**2026-11-21 (#1079, owner, #1079 comment 14555: "Yes, full control"): "WIMI
never drives the site" and "the pane navigates only where the student types
or clicks" are REVERSED for the in-app assistant.** Behind its own switch
(``device_settings.browser_control_enabled``, m053, off until the student
turns it on in Settings, Assistant or in the assistant panel's message bar),
the panel's ``bank_*`` tools (``mcp_tools.bank_browser``) navigate, go back,
reload, scroll, find, click, type and press keys in the pane's current tab on
the assistant's own decision, through :meth:`BrowserPaneController.assistant_action`
(``app.browser_pane_control``), reached only through the screen driver's
main-thread hop. Clicks, typing and keys are real Qt input events; each
action is a line in the conversation; the panel's Stop halts one under way;
and a click whose label looks irreversible waits for the student's Allow in
the panel (``app.browser_control``). Still true: nothing is screenshotted,
local files' tabs are never acted on, and this is not the archived capture
feature (#154, #145).

**2026-11-23 (#1104, owner: "i'd like for it to be 1-1 experience"): the
same reads and actions are open to an outside MCP client** of the in-app SSE
/ Streamable HTTP server, behind the same two switches (never to a stdio
server, which has no window). Its safeguard is the activity bar along the
very top of this widget (``app.browser_pane_activity``): it names the client,
lists each read and action, holds that client's Stop until Resume, and asks
Allow / Don't for a click that looks irreversible. When an outside client
acts on a hidden pane the pane is shown, never navigated, so the bar can be
seen (:meth:`BrowserPaneController._reveal_for_outside`).

**2026-11-23 (#1106, owner: "i want it to be able to read the code"): the
read goes below the text.** ``read_bank_page_code`` reads the live HTML of
the tab in front, or of one part of it (a CSS selector or a
``bank_snapshot`` ref), with its inline scripts and styles, through
:meth:`BrowserPaneController.read_page_code` and :data:`_PAGE_CODE_JS`,
behind the same switch as the text read and refused for the same tabs. The
copy it serialises is made in an inert document, so nothing in it loads or
runs; password fields and token-like hidden fields are blanked; external
scripts are named by host and path and never fetched.

**#1102 Wave 2 (owner 2026-11-26, decision 2): a loop run stops the moment
the student touches the pane.** :class:`PaneTouchWatcher`
(``BrowserPaneController.touch_watcher``), armed by the run driver only
while a run acts, fires once on the student's first mouse press, key press,
wheel or touch inside the pane (the activity bar excepted), and ends the
pane action under way; the assistant's own input, sent inside
``app.browser_pane_control.synthetic_input``, is never taken for a touch.

PDFs, downloads and local files (#1028, owner 2026-11-16): the built-in
PDF viewer is on; nothing is ever downloaded (every ``downloadRequested`` is
cancelled with a one-line notice, and an attachment PDF is fetched inside the
page that asked for it and shown from a blob URL instead); Print goes through
a print dialog; and a ``.pdf``/``.html``/``.htm`` file from disk opens in a
local tab with its own off-the-record profile, held to the file's folder.
**NARROWED 2026-12-04 (#1153 Wave 5, owner's answer 2 on the images
plan):** one download is kept, an image WIMI itself starts downloading for
``add_bank_image_to_entry`` when the page may not fetch another site's
image (no CORS). It is matched to the request that started it
(:meth:`BrowserPaneController._claim_image_download`), written into the
pane's own folder in WIMI's data (``image_fetch/``; Qt 6.11 has no way to
keep a download in memory), read and deleted at once, and capped at 10 MB.
Every download the page or the student starts is still cancelled with the
notice.

The bridge mixin delegates its pane slots to a controller attached to
the bridge instance. This module provides that controller; the protocol
the bridge expects is ``open_pane(url) -> dict``, ``close_pane() ->
dict``, ``get_status() -> dict``.

Teardown ordering: the pane's ``QWebEnginePage`` must be detached and
deleted *before* its profile is released, otherwise QtWebEngine warns
"Release of profile requested but WebEnginePage still not deleted.
Expect troubles !" on exit. ``MainWindow.closeEvent`` calls
:meth:`BrowserPaneController.teardown` to enforce this -- since #153,
which is the commit that made this paragraph true. It had claimed the
call existed since the pane was written and **nothing called it**.

What the invariant is actually worth, measured on Qt 6.9.0 / PyQt 6.9.1
rather than inferred (#153):

- Release the profile with a page alive and the warning fires, once per
  live page. In the control that forced that order inside a live
  ``MainWindow``, the process then **dumped core** -- "Expect troubles"
  is not only a log line.
- And yet the warning was *not* reachable through ``MainWindow`` before
  #153, which is why the bug went unnoticed for the pane's whole life.
  Qt destroys a parent's children in child-list order, and
  ``MainWindow.__init__`` runs ``_setup_web_view()`` (central widget ->
  splitter -> tab widget -> views -> pages, child 1) before
  ``_setup_browser_pane()`` (the controller, which owns the profile,
  child 2). So the pages were already gone by the time the profile went.
  **The ordering was an accident of two lines of construction order, not
  a guarantee**, and nothing recorded the dependency. Reordering
  ``__init__``, or parenting the profile anywhere earlier, would have
  turned it back on silently. ``teardown()`` from ``closeEvent`` is the
  guarantee now; the parent chain is a second line of defence.
- ``teardown()`` is safe with navigations in flight on every tab and
  safe to call twice (``_torn_down``), both measured.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Callable, Optional, Union
from urllib.parse import urlparse

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QAction, QResizeEvent
from PyQt6.QtPrintSupport import QPrintDialog, QPrinter
from PyQt6.QtWebEngineCore import (
    QWebEngineDownloadRequest, QWebEnginePage, QWebEnginePermission, QWebEngineProfile,
    QWebEngineScript, QWebEngineSettings, QWebEngineUrlRequestInterceptor,
    qWebEngineChromiumVersion,
)
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QMenu,
    QTabWidget,
    QToolButton,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

# Name of the pane's app_data subdirectory (cookie store + cache).
BROWSER_PROFILE_DIR_NAME = 'browser_pane'

# Event name the app page subscribes to on window.eventBus so its pane
# toggle button stays in sync. This is a contract with the frontend —
# do not rename without updating the subscriber.
PANE_STATE_EVENT = 'browser:pane_state'

DEFAULT_PANE_URL = 'about:blank'

# How many question-bank shortcuts sit on the toolbar before the rest
# overflow into a menu. Three keeps the address bar usable at the pane's
# minimum width; the row is ordered most-recently-opened first, so the
# one or two banks in daily rotation are the ones that stay visible.
MAX_SHORTCUT_BUTTONS = 3

# Zoom steps, as percentages. A question bank laid out for a full window
# sits in half of one, which is the constraint a side pane imposes and a
# full window does not. Stepped rather than free so the control is two
# buttons instead of a slider that needs a label to be readable.
ZOOM_STEPS = (50, 67, 75, 80, 90, 100, 110, 125, 150, 175, 200)
DEFAULT_ZOOM_PCT = 100

# Toolbar chrome stylesheet. One committed light-chrome look — browser
# chrome stays constant while page content varies, like any browser.
# Zoning is done by weight, not separators: ghost navigation, quiet
# meta controls. Every rule is scoped by objectName so nothing leaks
# into other Qt widgets.
_TOOLBAR_QSS = """
QWidget#paneToolbar {
    background-color: #f8fafc;
    border-bottom: 1px solid #e2e8f0;
}
QPushButton#paneNavButton {
    background: transparent; border: none; border-radius: 5px;
    padding: 5px 9px; color: #334155; font-size: 12px;
}
QTabWidget#paneTabs::pane { border: none; }
QTabBar::tab {
    background: #0f172a; color: #94a3b8; border: none;
    padding: 4px 10px; font-size: 11px; max-width: 160px;
}
QTabBar::tab:selected { background: #1e293b; color: #e2e8f0; }
QTabBar::tab:hover { color: #e2e8f0; }

QPushButton#paneZoomLabel {
    background: transparent; color: #64748b; border: none;
    padding: 3px 4px; font-size: 11px; min-width: 34px;
}
QPushButton#paneZoomLabel:hover { color: #e2e8f0; }

QPushButton#paneShortcutButton {
    background: #1e293b; color: #e2e8f0; border: 1px solid #334155;
    border-radius: 4px; padding: 3px 10px; font-size: 12px;
}
QPushButton#paneShortcutButton:hover { background: #334155; border-color: #475569; }
QToolButton#paneNavButton {
    background: transparent; color: #94a3b8; border: none;
    padding: 3px 6px; font-size: 13px;
}
QToolButton#paneNavButton:hover { color: #e2e8f0; }
QToolButton#paneNavButton::menu-indicator { image: none; }
QPushButton#paneNavButton:hover { background: #e2e8f0; }
QPushButton#paneNavButton:pressed { background: #cbd5e1; }
QLineEdit#paneAddress {
    background: white; color: #1e293b;
    border: 1px solid #e2e8f0; border-radius: 6px;
    padding: 4px 10px; font-size: 12px;
    selection-background-color: #2563eb;
}
QLineEdit#paneAddress:focus { border: 1px solid #2563eb; }
QPushButton#paneCloseButton {
    background: transparent; border: none; border-radius: 5px;
    padding: 4px; color: #64748b;
}
QPushButton#paneCloseButton:hover { background: #e2e8f0; color: #1e293b; }
"""

# What "Desktop site" sends (#993, owner 2026-11-13: make the pane's user
# agent and client hints agree).
#
# Until #993 this was one fixed string: Chrome 139 on Windows, on every host.
# Measured on Qt 6.11.2 it contradicted everything else the pane reports:
# only the User-Agent header and navigator.userAgent change with the profile
# UA, while Sec-CH-UA, navigator.userAgentData and navigator.platform keep the
# engine's real version (Chromium 140) and the host's real platform, with no
# "Google Chrome" brand. A UA that disagrees with its own client hints is a
# bot signal, and users reported sites blocking the pane.
#
# So both halves are now derived from the running engine and the host:
# ``desktop_chrome_ua`` builds the UA from qWebEngineChromiumVersion()'s major
# and this OS's own token, and ``desktop_brand_list`` gives the client hints
# the brand list real Chrome sends. Platform, platform version, architecture
# and bitness are left at the engine's values, which are already the host's.
# Since #1028 (owner 2026-11-16: turn on the built-in PDF viewer) the profile
# has PluginsEnabled and PdfViewerEnabled, so two of the three tells this
# comment used to list are gone: measured on Qt 6.11.2, navigator.plugins has
# 5 entries and navigator.pdfViewerEnabled is true, as in real Chrome. One
# cannot be changed through these APIs and remains: window.chrome is {}.
# Whether that changes anything for the sites that blocked the pane is
# unmeasured.

#: The OS token real desktop Chrome sends, per ``sys.platform``. Chrome froze
#: these (reduced User-Agent), including "Intel Mac OS X 10_15_7" on Apple
#: silicon and "Windows NT 10.0" on Windows 11.
_CHROME_OS_TOKENS = {
    'win32': 'Windows NT 10.0; Win64; x64',
    'darwin': 'Macintosh; Intel Mac OS X 10_15_7',
}
_CHROME_OS_TOKEN_DEFAULT = 'X11; Linux x86_64'

_REAL_BRANDS = ('Chromium', 'Google Chrome')


def desktop_chrome_ua(chromium_version: str, platform: str = sys.platform) -> str:
    """A desktop Chrome UA for the engine's Chromium version on this OS.

    Reduced form, as Chrome itself sends: only the major is real
    (``Chrome/140.0.0.0``).
    """
    major = (chromium_version or '').split('.')[0] or '0'
    os_token = _CHROME_OS_TOKENS.get(platform, _CHROME_OS_TOKEN_DEFAULT)
    return (
        f"Mozilla/5.0 ({os_token}) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    )


def desktop_brand_list(default_brands: dict, chromium_version: str) -> dict:
    """The client-hint brand list Chrome sends, built on the engine's own.

    Keeps the engine's GREASE brand ("Not=A?Brand" and the like) with its
    version, rather than inventing one, and adds ``Chromium`` and
    ``Google Chrome`` at the engine's full version, in the order Chrome uses:
    Chromium, the GREASE brand, Google Chrome. Measured on Qt 6.11:
    QWebEngineClientHints.setFullVersionList changes the low-entropy
    Sec-CH-UA header and navigator.userAgentData.brands too, not only the
    high-entropy list.
    """
    grease = {k: v for k, v in (default_brands or {}).items()
              if k not in _REAL_BRANDS}
    out = {'Chromium': chromium_version}
    out.update(grease)
    out['Google Chrome'] = chromium_version
    return out

# One-line note surfaced on first navigation to UWorld (risk table:
# "UWorld single-session bounce surprises students").
UWORLD_NOTE_TEXT = (
    'UWorld allows one active session — logging in here signs you out '
    'elsewhere.'
)

# --- #1028: PDFs, no downloads, local files ---------------------------------
#
# Owner, 2026-11-16: "I don't want any downloads occurring via the builtin
# browser." Every downloadRequested in either of the pane's profiles is
# cancelled and this line is shown. Qt's own behaviour with no handler is a
# silent cancel, which looks like a broken link. The PDF viewer's Save button
# is a download like any other (measured: isSavePageDownload False, the URL of
# the document on show), so it lands here too and gets the same sentence.
DOWNLOADS_OFF_TEXT = 'Downloads are turned off in the question bank pane.'
#
# Cancelling does not mean nothing touches the disk (#1039, measured on macOS,
# Qt 6.11.2): by the time downloadRequested is emitted, Chromium has already
# created a hidden ``.org.chromium.Chromium.XXXXXX`` file holding the response
# in the system Downloads folder (on Windows a ``<uuid>.tmp`` file, measured on
# machine B for #1059), and it deletes that file when the download is
# cancelled. The folder is not the profile's: qtwebengine's
# ``DownloadManagerDelegateQt::GetSaveDir`` returns a process-wide ``static``
# taken from ``QStandardPaths::DownloadLocation`` on first use, so neither
# ``QWebEngineProfile.setDownloadPath`` nor ``setDownloadDirectory`` before
# ``cancel()`` moves it (both measured on #1039). The owner accepted the brief
# temp file (#1039, 2026-11-17); test_browser_pane_pdf.py pins it, so a Qt
# upgrade that changes it is noticed.

#: A PDF the server sends as an attachment opens in the viewer instead
#: (owner's decision 3). When that cannot be done, this is said rather than
#: nothing.
PDF_NOT_SHOWN_TEXT = (
    'This PDF could not be shown in the pane. ' + DOWNLOADS_OFF_TEXT)

#: The only files the pane opens from disk (owner, comments #13883/#13884).
LOCAL_FILE_SUFFIXES = ('.pdf', '.html', '.htm')

LOCAL_FILE_REFUSED_TEXT = (
    'The question bank pane opens only PDF and web page files from your '
    'computer (.pdf, .html or .htm).')

LOCAL_FILE_FILTER = 'PDFs and web pages (*.pdf *.html *.htm)'

_PDF_MIME_TYPES = ('application/pdf', 'application/x-pdf')


def classify_address(text: str):
    """What the address bar should do with ``text`` (#1028).

    Returns ``('web', url)`` for anything that is not a ``file:`` address
    (normalised as before), ``('local', path)`` for an absolute ``file://``
    address ending in .pdf, .html or .htm, and ``('refused', sentence)`` for
    any other ``file:`` address, so the pane never becomes a file browser.
    Pure (QUrl only), so the rule is testable without an application.
    """
    raw = (text or '').strip()
    if not re.match(r'^file:', raw, re.IGNORECASE):
        return 'web', normalize_url(raw)
    url = QUrl(raw)
    path = url.toLocalFile() if url.isLocalFile() else ''
    if not path or not os.path.isabs(path) or url.host():
        return 'refused', (
            'Type the whole address of a file on this computer, starting '
            'file:///, or use Open file…')
    if not path.lower().endswith(LOCAL_FILE_SUFFIXES):
        return 'refused', LOCAL_FILE_REFUSED_TEXT
    return 'local', path


# path_is_within moved to app.image_intake (#1153 Wave 0), which needs it
# without Qt; it is re-exported here so #1028's callers and tests keep it.
from app.image_intake import path_is_within  # noqa: E402,F401


def is_pdf_download(mime_type: str, url_path: str, file_name: str = '') -> bool:
    """Whether a download is a PDF the viewer should show instead.

    By MIME type, or by name when a server sends a PDF as
    ``application/octet-stream``.
    """
    mime = (mime_type or '').split(';')[0].strip().lower()
    if mime in _PDF_MIME_TYPES:
        return True
    for name in (url_path or '', file_name or ''):
        if name.lower().endswith('.pdf'):
            return True
    return False


def attachment_pdf_title(name: str, url: str) -> str:
    """The tab title for an attachment PDF shown from a blob URL (#1039).

    The server's file name, else the last part of the URL's path, else
    ``PDF``. The viewer's own title for a blob URL is the blob's UUID.
    """
    for candidate in (name, urlparse(url or '').path.rsplit('/', 1)[-1]):
        candidate = (candidate or '').strip()
        if candidate:
            return candidate
    return 'PDF'


def _blob_fetch_script(key: str, url: str) -> str:
    """JS that fetches ``url`` into a blob URL, recording the outcome.

    Run in the page that started the download, so the request goes out with
    that page's cookies: a PDF behind a sign-in still loads (#1028 comment
    13903 chose this route for that reason). ``cache: 'no-store'`` keeps this
    second request out of the HTTP cache. The first five bytes are checked,
    so a sign-in page sent in place of the PDF is not shown as a broken one.
    The bytes stay in memory as a Blob; nothing is written to disk by WIMI.
    """
    k = json.dumps(key)
    u = json.dumps(url)
    return (
        '(function () {\n'
        f'  var key = {k};\n'
        "  window[key] = {state: 'pending'};\n"
        f"  fetch({u}, {{credentials: 'include', cache: 'no-store'}})\n"
        "    .then(function (r) { if (!r.ok) { throw new Error('HTTP ' + r.status); }"
        ' return r.blob(); })\n'
        '    .then(function (b) { return b.slice(0, 5).text().then(function (head) {\n'
        "      if (head !== '%PDF-') { throw new Error('not a PDF'); }\n"
        "      window[key] = {state: 'ok', url: URL.createObjectURL("
        "new Blob([b], {type: 'application/pdf'}))};\n"
        '    }); })\n'
        "    .catch(function (e) { window[key] = {state: 'error', error: String(e)}; });\n"
        '})();'
    )


# ---------------------------------------------------------------------------
# Pure helpers (unit-testable without Qt)
# ---------------------------------------------------------------------------


# normalize_url lives in database.url_rules (#984 T3.6), so the rule an
# assistant's bank address is checked against is the pane's own.
from database.url_rules import normalize_url  # noqa: E402


def is_uworld_url(url: str) -> bool:
    """True when ``url``'s host is uworld.com or any subdomain of it."""
    try:
        host = urlparse(url or '').hostname or ''
    except ValueError:
        return False
    host = host.lower()
    return host == 'uworld.com' or host.endswith('.uworld.com')


def should_show_uworld_note(url: str, already_shown: bool) -> bool:
    """Whether the single-session note should appear for this navigation.

    Shown at most once per app run (``already_shown`` is the
    per-controller latch).
    """
    return (not already_shown) and is_uworld_url(url)


def session_landing_source(sources) -> Optional[dict]:
    """The bank the pane opens for a session, or None (#991).

    ``sources`` is ``get_pane_sources(session_id)``'s list. The owner's
    rule (2026-11-12): the session's own bank first; when it has none, or
    none with an address, the exam's default, which is the first bank set
    on that exam (the lowest ``link_order``). None means the student's
    "When the pane opens" setting decides, as it does with no session.
    Only rows with an address are considered: a bank that cannot be
    loaded is not a destination.
    """
    usable = [s for s in (sources or []) if normalize_url(s.get('url') or '')]
    for src in usable:
        if src.get('is_session_source'):
            return src
    ordered = [s for s in usable if s.get('link_order') is not None]
    if not ordered:
        return None
    return min(ordered, key=lambda s: (s['link_order'], s.get('id') or 0))


def _build_emit_script(payload: dict, event: str = PANE_STATE_EVENT) -> str:
    """Return the JS that emits ``event`` with ``payload`` on the app page.

    The payload is embedded as a *double-encoded* JSON string literal
    and revived with ``JSON.parse`` on the JS side:

    * the inner ``json.dumps`` serializes the payload to JSON text;
    * the outer ``json.dumps`` turns that text into a quoted,
      fully-escaped string literal (a JSON string literal is a valid JS
      string literal), which handles every embedding hazard at once —
      quotes and backslashes, newlines, and (thanks to
      ``ensure_ascii=True``) the U+2028/U+2029 line separators that are
      legal raw inside JSON strings but illegal inside JS string
      literals.

    Embedding raw ``json.dumps`` output as a JS object literal would be
    *almost* correct, and that "almost" (U+2028/U+2029) is exactly why
    the double-encoding form is used instead.
    """
    literal = json.dumps(json.dumps(payload, ensure_ascii=True),
                         ensure_ascii=True)
    return (
        '(function () {\n'
        f'    var payload = JSON.parse({literal});\n'
        f"    window.eventBus && window.eventBus.emit('{event}',"
        ' payload);\n'
        '})();'
    )


def pane_permission_decision(permission_type) -> Optional[str]:
    """``'grant'`` for the clipboard, ``None`` (leave unanswered) otherwise.

    Pure, so the policy is testable without a ``QApplication``. See
    ``_PanePage._on_permission_requested`` for why.
    """
    if permission_type == QWebEnginePermission.PermissionType.ClipboardReadWrite:
        return 'grant'
    return None


def _tidy_separators(menu: QMenu) -> None:
    """Drop leading, trailing and doubled separators left by removals."""
    previous_separator = True
    for action in list(menu.actions()):
        if action.isSeparator():
            if previous_separator:
                menu.removeAction(action)
                continue
            previous_separator = True
        else:
            previous_separator = False
    actions = menu.actions()
    while actions and actions[-1].isSeparator():
        menu.removeAction(actions[-1])
        actions = menu.actions()


class _LocalConfinement(QWebEngineUrlRequestInterceptor):
    """Keep a local page's ``file://`` requests inside its own folder.

    Owner's decision (#1028 comment 13885): a local page may read files in
    its own folder and the folders inside it, and nothing else on the disk.
    Measured: this blocks out-of-folder ``img``, ``link``, ``script``,
    ``fetch``, XHR, iframe and navigation requests, and allows everything
    inside. Paths are compared through ``os.path.realpath``
    (:func:`path_is_within`), or a symlink inside the folder reads a file
    outside it. One interceptor per local tab, on that tab's own profile, so
    a page is held to the folder of the file the student opened and not to
    another tab's.

    Only ``file:`` requests are judged; the PDF viewer's own resources and
    anything else pass.
    """

    def __init__(self, root: str, parent=None):
        super().__init__(parent)
        self.root = os.path.realpath(root)
        #: (url, allowed) for recent file requests, for tests and diagnosis.
        self.seen: list = []

    def interceptRequest(self, info):  # noqa: N802 (Qt casing)
        url = info.requestUrl()
        if url.scheme().lower() != 'file':
            return
        path = url.toLocalFile() if url.isLocalFile() else ''
        allowed = bool(path) and not url.host() and path_is_within(path, self.root)
        self.seen.append((url.toString(), allowed))
        if len(self.seen) > 500:
            del self.seen[:250]
        if not allowed:
            info.block(True)


#: The page-text script, in two scopes (#1078 generalised it, owner
#: 2026-11-21): the student's selection (:data:`_SELECTION_WITH_LABELS_JS`)
#: or the whole of ``document.body`` (:data:`_BODY_TEXT_WITH_LABELS_JS`,
#: what the assistant's ``read_bank_page`` reads). One walk, so a whole-page
#: read gets the icon labels a selection does. Whole-body mode answers
#: ``{pdf: true}`` on the PDF viewer, whose text no page script can reach.
#:
#: As first written, *Send selection to WIMI*'s script
#: (#831 Wave 4, owner 2026-11-19). Qt's ``selectedText()`` drops images and
#: icons, and question banks show right and wrong as icons (an ``<img alt>``,
#: or an ``svg``/``span``/``i`` carrying ``aria-label``), so a results table
#: arrived with its answers missing. In selection mode it walks the student's
#: selection only: every node it reads intersects a selected range, and it
#: never reads the rest of the page. In either mode it changes nothing (no DOM
#: write, no selection change). A
#: text node gives the selected part of its text (whitespace collapsed unless
#: its computed ``white-space`` keeps it); a hidden element gives nothing; an
#: image, or a labelled element with no text of its own, gives its label as a
#: word; ``<br>`` and block or table-row boxes give a line break and a table
#: cell a tab, so a results table keeps one line per row (and a paragraph a
#: blank line around it). It answers
#: ``{text, labels}``; the caller uses ``text`` only when ``labels`` > 0, so
#: a selection with no icons sends exactly what it sent before. Run in
#: ApplicationWorld, so the page's own scripts cannot see or alter it.
_PAGE_TEXT_WITH_LABELS_JS = r"""((wholeBody) => {
  let ranges = [];
  if (wholeBody) {
    // The PDF viewer: the document is the viewer's shell and the text is in
    // an out-of-process plugin frame no page script can read (#1028).
    const only = document.body && document.body.children.length === 1
      ? document.body.children[0] : null;
    if (document.contentType === 'application/pdf'
        || (only && only.localName === 'embed'
            && (only.getAttribute('type') || '') === 'application/pdf')) {
      return {pdf: true};
    }
    if (!document.body) return {text: '', labels: 0};
    const all = document.createRange();
    all.selectNodeContents(document.body);
    ranges = [all];
  } else {
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount) return null;
    for (let i = 0; i < sel.rangeCount; i += 1) ranges.push(sel.getRangeAt(i));
  }
  const out = [];
  let labels = 0;
  const BLOCK = /^(block|flex|grid|list-item|table|table-row|table-caption|flow-root|table-row-group|table-header-group|table-footer-group)$/;
  const KEEP = /^(pre|pre-wrap|pre-line|break-spaces)$/;
  function label(el) {
    const own = (el.getAttribute('aria-label') || '').trim();
    if (own) return own;
    if (el.namespaceURI === 'http://www.w3.org/2000/svg') {
      const t = el.querySelector('title');
      if (t && t.textContent.trim()) return t.textContent.trim();
    }
    // NBME's results grid labels its status cell only with a title
    // attribute (machine B, #831 Wave 4). Read it only when nothing inside
    // carries a label of its own, so an image's alt still wins over a tooltip
    // on the link around it.
    const tip = (el.getAttribute('title') || '').trim();
    if (tip && !el.querySelector('img[alt], [aria-label], title')) return tip;
    return '';
  }
  function walk(node, range) {
    if (!range.intersectsNode(node)) return;
    if (node.nodeType === Node.TEXT_NODE) {
      const parent = node.parentElement;
      const style = parent ? getComputedStyle(parent) : null;
      if (style && (style.visibility === 'hidden' || style.visibility === 'collapse')) return;
      let s = 0, e = node.data.length;
      if (node === range.startContainer) s = range.startOffset;
      if (node === range.endContainer) e = range.endOffset;
      let text = node.data.slice(s, e);
      if (!(style && KEEP.test(style.whiteSpace))) text = text.replace(/\s+/g, ' ');
      out.push(text);
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) {
      if (node.nodeType === Node.DOCUMENT_FRAGMENT_NODE || node.nodeType === Node.DOCUMENT_NODE) {
        for (const c of node.childNodes) walk(c, range);
      }
      return;
    }
    const el = node;
    const tag = el.localName;
    if (tag === 'script' || tag === 'style' || tag === 'noscript' || tag === 'template') return;
    const style = getComputedStyle(el);
    if (style.display === 'none') return;
    const visible = style.visibility !== 'hidden' && style.visibility !== 'collapse';
    if (tag === 'img') {
      const alt = (el.getAttribute('alt') || '').trim() || label(el);
      if (visible && alt) { out.push(' ' + alt + ' '); labels += 1; }
      return;
    }
    if (tag === 'br') { out.push('\n'); return; }
    const named = label(el);
    if (named && !(el.textContent || '').trim() || tag === 'svg') {
      if (visible && named) { out.push(' ' + named + ' '); labels += 1; }
      return;
    }
    // A block boundary is a mark, not a newline: two boundaries that meet
    // (one row ends, the next begins) make one line break, and a paragraph's
    // make a blank line, as the page reads.
    const block = BLOCK.test(style.display);
    const mark = tag === 'p' ? '\u0002' : '\u0001';
    if (block) out.push(mark);
    for (const c of el.childNodes) walk(c, range);
    if (style.display === 'table-cell') out.push('\t');
    else if (block) out.push(mark);
  }
  ranges.forEach((range, i) => {
    if (i) out.push('\u0001');
    walk(range.commonAncestorContainer, range);
  });
  const text = out.join('')
    .replace(/[ \t]*[\u0001\u0002][\u0001\u0002 ]*/g,
             m => (m.indexOf('\u0002') >= 0 ? '\n\n' : '\n'))
    .replace(/[ \t]*\n[ \t]*/g, '\n')
    .replace(/ *\t */g, '\t')
    .replace(/ {2,}/g, ' ')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
  return {text: text, labels: labels};
})(__WHOLE_BODY__)"""

#: *Send selection to WIMI*'s script: the selection only.
_SELECTION_WITH_LABELS_JS = _PAGE_TEXT_WITH_LABELS_JS.replace('__WHOLE_BODY__', 'false')
#: ``read_bank_page``'s script (#1078): the whole of ``document.body``.
_BODY_TEXT_WITH_LABELS_JS = _PAGE_TEXT_WITH_LABELS_JS.replace('__WHOLE_BODY__', 'true')

_PDF_VIEWER_REFUSAL = (
    "The question bank pane is showing a PDF, and the text of "
    "WIMI's PDF viewer cannot be read. Ask the student to "
    "select the text they want and use Send selection to "
    "WIMI in the right-click menu.")
_PAGE_UNREADABLE = (
    "The question bank page could not be read; it may still be "
    "loading. Try again in a moment.")

#: The most characters of HTML one code read takes from the page (#1106).
#: More than one reply can carry (40 KB, and JSON escapes every quote), so
#: ``mcp_tools.bank_page`` always has enough to fill a reply and cuts there.
PAGE_CODE_SLICE = 48000
#: The most external scripts one code read lists.
PAGE_CODE_SCRIPTS = 100

#: Why the code read's script said no, as the sentence the model gets.
_PAGE_CODE_REFUSALS = {
    'bad_selector': "That CSS selector is not valid.",
    'not_found': ("Nothing on the page matches that selector. Read the whole "
                  "page's code (no selector) or its text with read_bank_page "
                  "to see what is there."),
    'stale_ref': ("That ref is from an earlier map of the page, or the page has "
                  "changed since. Map the page again with bank_snapshot and use "
                  "the new refs, or give a CSS selector."),
    'bad_ref': ("There is no such ref. Refs look like s2-14 and come from the "
                "latest bank_snapshot."),
    'past_end': ("That offset is past the end of the code. Start again from "
                 "offset 0; the page may have changed since the last read."),
}

#: ``read_bank_page_code``'s script (#1106, owner 2026-11-23: "Live HTML plus
#: scripts", read "by part, then page"). ``__SPEC__`` is ``{selector, ref,
#: offset, limit}``. It picks the part: a ``bank_snapshot`` ref (from this
#: world's ``window.__wimiAssist``, so it must run in ApplicationWorld, as
#: ``app.browser_pane_control`` does), the first match of a CSS selector, or
#: the whole document. It then copies that part into a document made with
#: ``createHTMLDocument``, which has no browsing context, so nothing in the
#: copy loads or runs, and writes nothing to the page itself.
#:
#: The copy is the DOM as it is now, after the page's scripts ran, with the
#: inline ``<script>`` and ``<style>`` contents. What the student has set in
#: a form is written into it too (a field's value, a box or answer choice
#: checked, an option selected), since ``outerHTML`` alone gives only what
#: the server sent. Blanked, and counted in ``redacted``: every password
#: field's value, and the value of a hidden field or a ``<meta>`` whose
#: name or id looks like a token (CSRF, session, nonce, signature, key).
#: Every address in the copy (``src``, ``href``, ``srcset``, ``action``,
#: ``formaction``, ``data``, ``poster``) loses its query string and fragment,
#: where a signed URL or a session token would sit (owner on #1106,
#: 2026-11-26: "Strip in HTML too"); a ``data:`` URL is left whole. Addresses
#: inside inline scripts and styles are not touched. External scripts are
#: listed by host and path only and never fetched. It answers ``{html, full_length, tag, scripts, scripts_total,
#: redacted}`` with ``html`` the slice from ``offset``; ``{pdf: true}`` on
#: the PDF viewer; or ``{error: code}``.
_PAGE_CODE_JS = r"""((spec) => {
  const only = document.body && document.body.children.length === 1
    ? document.body.children[0] : null;
  if (document.contentType === 'application/pdf'
      || (only && only.localName === 'embed'
          && (only.getAttribute('type') || '') === 'application/pdf')) {
    return {pdf: true};
  }
  let el = null;
  if (spec.ref != null) {
    const m = /^s(\d+)-(\d+)$/.exec(String(spec.ref).trim());
    if (!m) return {error: 'bad_ref'};
    const S = window.__wimiAssist;
    if (!S || !S.refs || Number(m[1]) !== S.refs.snap) return {error: 'stale_ref'};
    el = S.refs.list[Number(m[2]) - 1] || null;
    if (!el) return {error: 'bad_ref'};
    if (!el.isConnected) return {error: 'stale_ref'};
  } else if (spec.selector) {
    try { el = document.querySelector(spec.selector); }
    catch (e) { return {error: 'bad_selector'}; }
    if (!el) return {error: 'not_found'};
  } else {
    el = document.documentElement;
  }
  if (!el) return {error: 'page_unreadable'};
  const inert = document.implementation.createHTMLDocument('');
  const copy = inert.importNode(el, true);
  const TOKEN = /csrf|xsrf|token|nonce|secret|session|auth|signature|api[-_]?key|passw/i;
  const looksSecret = (n) => TOKEN.test((n.getAttribute('name') || '') + ' '
                                        + (n.getAttribute('id') || '') + ' '
                                        + (n.getAttribute('property') || ''));
  const FIELDS = 'input,textarea,option,meta';
  const pick = (root) => (root.matches(FIELDS) ? [root] : [])
    .concat(Array.from(root.querySelectorAll(FIELDS)));
  const live = pick(el), out = pick(copy);
  let redacted = 0;
  for (let i = 0; i < live.length && i < out.length; i += 1) {
    const a = live[i], b = out[i];
    const tag = a.localName;
    if (tag === 'meta') {
      if (b.hasAttribute('content') && looksSecret(b)) {
        if (b.getAttribute('content')) redacted += 1;
        b.setAttribute('content', '');
      }
    } else if (tag === 'textarea') {
      b.textContent = a.value;
    } else if (tag === 'option') {
      if (a.selected) b.setAttribute('selected', ''); else b.removeAttribute('selected');
    } else {
      const type = (a.type || '').toLowerCase();
      if (type === 'password' || (type === 'hidden' && looksSecret(a))) {
        if (a.value || b.getAttribute('value')) redacted += 1;
        b.setAttribute('value', '');
      } else if (type === 'checkbox' || type === 'radio') {
        if (a.checked) b.setAttribute('checked', ''); else b.removeAttribute('checked');
      } else if (type !== 'file') {
        b.setAttribute('value', a.value);
      }
    }
  }
  const cut = (v) => (/^\s*data:/i.test(v) ? v : v.replace(/[?#][\s\S]*$/, ''));
  const URL_ATTRS = ['src', 'href', 'action', 'formaction', 'data', 'poster'];
  const withUrls = [copy].concat(Array.from(copy.querySelectorAll('*')));
  for (const n of withUrls) {
    for (const name of URL_ATTRS) {
      if (n.hasAttribute(name)) n.setAttribute(name, cut(n.getAttribute(name)));
    }
    if (n.hasAttribute('srcset')) {
      n.setAttribute('srcset', n.getAttribute('srcset').split(',').map((part) => {
        const m = /^(\s*)(\S+)([\s\S]*)$/.exec(part);
        return m ? m[1] + cut(m[2]) + m[3] : part;
      }).join(','));
    }
  }
  const scripts = [];
  const srcs = (copy.matches('script[src]') ? [copy] : [])
    .concat(Array.from(copy.querySelectorAll('script[src]')));
  for (const s of srcs) {
    if (scripts.length >= 100) break;
    try {
      const u = new URL(s.getAttribute('src'), document.baseURI);
      const web = u.protocol === 'http:' || u.protocol === 'https:';
      scripts.push({host: web ? u.host : u.protocol.replace(':', ''),
                    path: web ? u.pathname : ''});
    } catch (e) { scripts.push({host: '', path: ''}); }
  }
  const html = copy.outerHTML;
  const offset = Math.max(0, Number(spec.offset) || 0);
  if (offset > 0 && offset >= html.length) return {error: 'past_end'};
  return {html: html.slice(offset, offset + Number(spec.limit)), full_length: html.length,
          tag: el.localName, scripts: scripts, scripts_total: srcs.length,
          redacted: redacted};
})(__SPEC__)"""


# --- #1153 Wave 5: an image on the bank page --------------------------------
#
# Owner (#1153, 2026-11-28): an assistant may copy an ``<img>`` on the
# question bank pane's current page onto an entry, fetched with the pane's
# own session. Owner's answer 2 on the plan (2026-12-01): when the site
# refuses the in-page fetch (another site, no CORS), the pane's own download
# machinery fetches it instead; that loosens #1028's "every download is
# cancelled" for that one download WIMI starts, and nothing else.

#: The most images one ``bank_list_images`` lists.
PAGE_IMAGES_LIMIT = 100
#: The largest image WIMI fetches off a page, checked in the page before
#: the bytes are read (and on a download as it arrives). The raster cap;
#: ``app.image_intake`` applies the smaller SVG cap afterwards.
from app.image_intake import RASTER_MAX_BYTES as PAGE_IMAGE_MAX_BYTES  # noqa: E402
#: Characters of the fetched image (as a data URL) one script reply carries.
PAGE_IMAGE_SLICE = 1_000_000
#: How long the page is given to fetch an image, and a download to finish.
PAGE_IMAGE_FETCH_MS = 30_000
IMAGE_DOWNLOAD_MS = 30_000
#: Where an image WIMI downloads for the assistant is written, inside the
#: pane's own folder in WIMI's data (Qt 6.11 cannot keep a download in
#: memory: ``QWebEngineDownloadRequest`` writes a file and has no other
#: sink, measured 2026-12-04), and deleted as soon as it has been read.
IMAGE_DOWNLOAD_DIR_NAME = 'image_fetch'

#: Why a page-image script said no, as the sentence the model gets.
_PAGE_IMAGE_REFUSALS = {
    'bad_selector': "That CSS selector is not valid.",
    'not_found': ("Nothing visible on the page matches that selector. List the "
                  "page's images with bank_list_images and use a ref."),
    'stale_ref': ("That ref is from an earlier list of the page's images, or "
                  "the page has changed since. Call bank_list_images again "
                  "and use one of the new refs."),
    'bad_ref': ("There is no such ref. Image refs look like i2-3 and come "
                "from the latest bank_list_images."),
    'hidden': "That image is not visible on the page.",
    'not_an_image': ("That element is not an image (an <img>). List the "
                     "page's images with bank_list_images and use a ref."),
    'no_source': "That image has no address to copy it from.",
    'not_web_image': ("WIMI copies only an image the page loads from the web "
                      "(http or https), or a data: or blob: image, never a "
                      "file from this computer."),
    'too_large': "The image is larger than 10 MB, so WIMI did not copy it.",
    'image_http': ("The site would not send that image (HTTP {status}), so "
                   "nothing was copied."),
    'image_blocked': ("The site would not let WIMI fetch that image, even "
                      "through the pane's own download, so nothing was "
                      "copied. Ask the student to save it and use "
                      "add_image_file_to_entry instead."),
    'image_timeout': ("The image did not arrive in time, so nothing was "
                      "copied. Try again in a moment."),
}

#: ``bank_list_images``'s script, in ApplicationWorld (where the
#: ``bank_snapshot`` refs live, in ``window.__wimiAssist``). It numbers the
#: VISIBLE ``<img>`` elements of the top document, those in view first when
#: the list must be cut, kept in page order; the refs (``i<list>-<n>``) are
#: good only for the latest list of this document. An address is given as
#: host and path only, its query string and fragment cut (#1106's rule), and
#: a ``data:`` or ``blob:`` image as just that. Writes nothing to the page.
_LIST_IMAGES_JS = r"""((limit) => {
  const only = document.body && document.body.children.length === 1
    ? document.body.children[0] : null;
  if (document.contentType === 'application/pdf'
      || (only && only.localName === 'embed'
          && (only.getAttribute('type') || '') === 'application/pdf')) {
    return {pdf: true};
  }
  const S = window.__wimiAssist || (window.__wimiAssist = {matches: [], target: null});
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (!el || !el.isConnected || !el.getClientRects().length) return false;
    const st = getComputedStyle(el);
    return st.visibility !== 'hidden' && st.display !== 'none';
  };
  const inView = (el) => {
    const r = el.getBoundingClientRect();
    return r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth;
  };
  S.imageList = (S.imageList || 0) + 1;
  const all = Array.from(document.images).filter(visible);
  const order = new Map(all.map((e, i) => [e, i]));
  const kept = all.filter(inView).concat(all.filter((e) => !inView(e))).slice(0, limit);
  kept.sort((a, b) => order.get(a) - order.get(b));
  S.images = {list: S.imageList, items: kept};
  const where = (el) => {
    const src = el.currentSrc || el.src || '';
    try {
      const u = new URL(src, document.baseURI);
      if (u.protocol === 'http:' || u.protocol === 'https:') {
        return {host: u.host, path: u.pathname.slice(0, 200)};
      }
      return {host: '', path: u.protocol};
    } catch (e) { return {host: '', path: ''}; }
  };
  return {total: all.length, items: kept.map((el, i) => Object.assign({
    ref: 'i' + S.imageList + '-' + (i + 1),
    alt: clean(el.alt || el.title).slice(0, 80),
    width: el.naturalWidth || el.width || 0,
    height: el.naturalHeight || el.height || 0,
    in_view: inView(el)}, where(el)))};
})(__LIMIT__)"""

#: ``add_bank_image_to_entry``'s script, in ApplicationWorld. ``__SPEC__`` is
#: ``{ref, selector, key, cap}``. It resolves the image (an ``i`` ref from
#: ``bank_list_images``, an ``s`` ref from ``bank_snapshot`` that is an
#: image, or the first VISIBLE match of a selector) and refuses anything that
#: is not an ``<img>``. Then it fetches ``currentSrc || src`` with the page's
#: own session: same-origin (and ``data:``, ``blob:``) with
#: ``credentials: 'include'``; another site's image with ``'include'`` first
#: and then ``'same-origin'``, because a CDN that answers
#: ``Access-Control-Allow-Origin: *`` refuses a credentialed fetch (measured
#: on Qt 6.11.2: ``include`` failed and ``same-origin`` worked). The size is
#: checked against ``cap`` in the page before the bytes are read; the result
#: goes into ``window[key]`` as a data URL, which Python reads back in slices
#: and then deletes. ``file:`` and every other scheme is refused. A fetch the
#: site refuses (no CORS) ends ``blocked``, and Python falls back to the
#: pane's download. Answers ``{started, url, scheme, same, name, alt}`` (the
#: full ``url`` stays in Python, never in a reply) or ``{error}``.
_FETCH_IMAGE_JS = r"""((spec) => {
  const only = document.body && document.body.children.length === 1
    ? document.body.children[0] : null;
  if (document.contentType === 'application/pdf'
      || (only && only.localName === 'embed'
          && (only.getAttribute('type') || '') === 'application/pdf')) {
    return {pdf: true};
  }
  const S = window.__wimiAssist || {};
  const visible = (el) => {
    if (!el || !el.isConnected || !el.getClientRects().length) return false;
    const st = getComputedStyle(el);
    return st.visibility !== 'hidden' && st.display !== 'none';
  };
  let el = null;
  if (spec.ref != null) {
    const ref = String(spec.ref).trim();
    let m = /^i(\d+)-(\d+)$/.exec(ref);
    if (m) {
      if (!S.images || Number(m[1]) !== S.images.list) return {error: 'stale_ref'};
      el = S.images.items[Number(m[2]) - 1] || null;
    } else {
      m = /^s(\d+)-(\d+)$/.exec(ref);
      if (!m) return {error: 'bad_ref'};
      if (!S.refs || Number(m[1]) !== S.refs.snap) return {error: 'stale_ref'};
      el = S.refs.list[Number(m[2]) - 1] || null;
    }
    if (!el) return {error: 'bad_ref'};
    if (!el.isConnected) return {error: 'stale_ref'};
  } else {
    let all;
    try { all = Array.from(document.querySelectorAll(spec.selector)); }
    catch (e) { return {error: 'bad_selector'}; }
    el = all.filter(visible)[0] || null;
    if (!el) return {error: 'not_found'};
  }
  if (el.localName !== 'img') return {error: 'not_an_image'};
  if (!visible(el)) return {error: 'hidden'};
  const src = el.currentSrc || el.src || '';
  if (!src) return {error: 'no_source'};
  let u;
  try { u = new URL(src, document.baseURI); } catch (e) { return {error: 'no_source'}; }
  const scheme = u.protocol.replace(':', '');
  if (!['http', 'https', 'data', 'blob'].includes(scheme)) return {error: 'not_web_image'};
  const same = scheme === 'data' || scheme === 'blob' || u.origin === location.origin;
  const key = spec.key, cap = Number(spec.cap);
  window[key] = {state: 'pending'};
  const done = (v) => { window[key] = v; };
  const get = (credentials) => fetch(u.href, {credentials: credentials, cache: 'no-store'})
    .then((r) => {
      if (!r.ok) { const e = new Error('HTTP ' + r.status); e.http = r.status; throw e; }
      const length = Number(r.headers.get('content-length') || 0);
      if (length > cap) { const e = new Error('too large'); e.big = length; throw e; }
      return r.blob();
    });
  let p = get('include');
  if (!same) p = p.catch((e) => { if (e.http || e.big) throw e; return get('same-origin'); });
  p.then((blob) => {
    if (blob.size > cap) { done({state: 'too_large', size: blob.size}); return; }
    const reader = new FileReader();
    reader.onload = () => done({state: 'ok', size: blob.size, data: String(reader.result)});
    reader.onerror = () => done({state: 'blocked', error: 'read'});
    reader.readAsDataURL(blob);
  }).catch((e) => {
    if (e && e.big) done({state: 'too_large', size: e.big});
    else if (e && e.http) done({state: 'http', status: e.http});
    else done({state: 'blocked', error: String(e)});
  });
  const name = scheme === 'http' || scheme === 'https'
    ? decodeURIComponent(u.pathname.split('/').pop() || '') : '';
  return {started: true, url: (scheme === 'http' || scheme === 'https') ? u.href : '',
          scheme: scheme, same: same, name: name.slice(0, 200),
          alt: String(el.alt || '').replace(/\s+/g, ' ').trim().slice(0, 200)};
})(__SPEC__)"""


def page_image_bytes(data_url: str) -> Optional[bytes]:
    """The bytes of the data URL the page's ``FileReader`` made, or None
    when it is not one (#1153 Wave 5). Pure, so testable without Qt."""
    import base64
    import binascii
    if not isinstance(data_url, str) or not data_url.lower().startswith('data:'):
        return None
    head, sep, body = data_url.partition(',')
    if not sep or ';base64' not in head.lower():
        return None
    try:
        return base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError):
        return None


def page_image_refusal(code: str, **values) -> str:
    """The sentence for a page-image refusal ``code``."""
    text = _PAGE_IMAGE_REFUSALS.get(code, _PAGE_UNREADABLE)
    try:
        return text.format(**values)
    except (KeyError, IndexError):
        return text


def selection_with_labels(result, fallback: str) -> str:
    """What *Send selection to WIMI* hands over, given the page
    script's answer (#831 Wave 4). The script's text only when it found an
    icon label; anything else (no labels, a failed script, a selection the
    page cannot see such as one in the PDF viewer) is ``fallback``, the text
    sent before Wave 4. No cut here: ``quote_selection`` is the one cut."""
    if isinstance(result, dict):
        text = result.get('text')
        try:
            labels = int(result.get('labels') or 0)
        except (TypeError, ValueError):
            labels = 0
        if labels > 0 and isinstance(text, str) and text.strip():
            return text
    return fallback


class PaneTouchWatcher(QObject):
    """Notices the student touching the question bank pane (#1102 Wave 2).

    Owner, 2026-11-26 (#1102 decision 2): an assistant loop run "stops the
    moment the student touches the pane". This is that moment: while armed,
    the first **mouse press** (or double-click), **key press**, **wheel** or
    **touch** that Qt delivers to a widget inside the pane fires once, as the
    :attr:`touched` signal (its argument is ``'mouse'``, ``'key'``,
    ``'wheel'`` or ``'touch'``) and the callback given to :meth:`arm`. The
    watcher then disarms itself; arm it again to watch again. The event is
    never eaten: the student's click still reaches the page.

    The API the run driver (#1102 Wave 1) calls, on the GUI thread::

        watcher = controller.touch_watcher
        watcher.arm(on_touch)   # on_touch(kind) -> None, optional
        watcher.touched.connect(...)   # or listen to the signal instead
        watcher.disarm()        # when the run pauses or ends; safe twice
        watcher.armed           # bool

    It knows nothing of runs: pausing the run is the caller's. What the
    controller adds (:meth:`BrowserPaneController._on_student_touch`) is
    ending the pane action under way, so a typing action does not go on
    typing under the student's hands.

    **What counts as the pane.** Every widget under the pane's widget (the
    tabs' web views and the widgets QtWebEngine puts inside them, the
    toolbar, the tab strip, the note strip) **except the activity bar**
    (:mod:`app.browser_pane_activity`): its Stop, Resume and Allow / Don't
    are how the student answers the assistant, so pressing them must not
    pause a run as though the student had grabbed the page.

    **The assistant's own input is not a touch.** Clicks, typing and keys
    are real ``QMouseEvent`` / ``QKeyEvent`` objects
    (:mod:`app.browser_pane_control`), as trusted to Qt as the student's, so
    the test is :func:`app.browser_pane_control.sending_synthetic_input`, a
    span the control module opens around exactly its own sends. A key press
    must also be ``spontaneous()`` (from the keyboard), because QtWebEngine
    hands a key the page did not use back to the view's parents later, as a
    new event, after the span has closed. A mouse press or wheel is not
    held to that, so the span is what keeps the assistant's clicks out.

    **Each event is judged once**, at the first widget it reaches. Qt sends
    an ignored input event on up the parent chain as a copy with the same
    timestamp, and a press on the activity bar's label reached the pane's
    root that way (measured), so judging every copy would have counted it.

    **Why an application-wide filter, installed only while armed.** A
    ``QWebEngineView`` hands input to a child widget QtWebEngine makes (its
    focus proxy), and that child is replaced when the page's renderer is,
    and every new tab brings its own; a filter on the application sees
    whichever is current without tracking them. It costs one dictionary
    lookup per event, so it is installed by :meth:`arm` and removed by
    :meth:`disarm` rather than kept.
    """

    touched = pyqtSignal(str)

    #: The event types that are the student touching, and the kind each is.
    TOUCH_KINDS = {
        QEvent.Type.MouseButtonPress: 'mouse',
        QEvent.Type.MouseButtonDblClick: 'mouse',
        QEvent.Type.KeyPress: 'key',
        QEvent.Type.Wheel: 'wheel',
        QEvent.Type.TouchBegin: 'touch',
    }

    def __init__(self, root: QWidget, exclude=(), parent: Optional[QObject] = None):
        super().__init__(parent)
        self._root = root
        self._exclude = tuple(exclude)
        self._armed = False
        self._installed = False
        self._on_touch: Optional[Callable[[str], object]] = None
        #: (type, timestamp) of the last input event judged, so the copies
        #: Qt sends up the parent chain are not judged again.
        self._judged = None

    @property
    def armed(self) -> bool:
        return self._armed

    def arm(self, on_touch: Optional[Callable[[str], object]] = None) -> None:
        """Watch for the student's next touch. Re-arming replaces the
        callback."""
        self._on_touch = on_touch
        self._armed = True
        app = QApplication.instance()
        if app is not None and not self._installed:
            app.installEventFilter(self)
            self._installed = True

    def disarm(self) -> None:
        """Stop watching. Safe to call when not armed."""
        self._armed = False
        self._on_touch = None
        if self._installed:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._installed = False

    def _in_pane(self, widget: QWidget) -> bool:
        root = self._root
        if root is None or sip.isdeleted(root):
            return False
        if widget is not root and not root.isAncestorOf(widget):
            return False
        for other in self._exclude:
            if other is not None and not sip.isdeleted(other) and (
                    widget is other or other.isAncestorOf(widget)):
                return False
        return True

    def eventFilter(self, obj, event):  # noqa: N802 (Qt casing)
        kind = self.TOUCH_KINDS.get(event.type())
        if kind is None or not self._armed or not isinstance(obj, QWidget):
            return False
        from app.browser_pane_control import sending_synthetic_input
        if sending_synthetic_input():
            return False
        # An input event a widget ignores is sent again, as a copy with the
        # same timestamp, to its parent, and the parent of a widget in the
        # activity bar is the pane itself (measured: a press on the bar's
        # label reached the pane's root widget twice more). So an event is
        # judged once, at the first widget it reaches, which is the one the
        # student pressed or typed into.
        stamp = (event.type(), event.timestamp())
        if stamp[1] and stamp == self._judged:
            return False
        self._judged = stamp
        if not self._in_pane(obj):
            return False
        if kind == 'key' and not event.spontaneous():
            # QtWebEngine hands a key the page did not use back to the view's
            # parents as a new, non-spontaneous event, after the assistant's
            # span has closed (measured: every assistant key's KeyRelease
            # came back that way). A student's key comes from the keyboard,
            # which Qt always marks spontaneous.
            return False
        callback = self._on_touch
        # Disarmed before anyone is told, so a press Qt goes on to deliver
        # to a parent widget, or a handler that sends input, fires nothing.
        self.disarm()
        try:
            self.touched.emit(kind)
            if callback is not None:
                callback(kind)
        except Exception:  # noqa: BLE001 - never break the student's input
            logging.getLogger(__name__).exception(
                'A handler for the student touching the pane failed')
        return False


class _PaneView(QWebEngineView):
    """The pane's view: Qt's own context menu, plus Copy whenever text is selected.

    Qt's stock menu is chosen by what is under the pointer. Right-click a link
    inside a selection and it offers Back, Reload, Open link, Copy link address
    and Inspect, with no Copy for the selection. Measured on the MacBook
    (#941, 2026-11-09), and on link-dense pages (Wikipedia, a qbank's
    explanation) that is most right-clicks. Owner, 2026-11-09: offer Copy
    first whenever there is a selection, as Chrome does.
    """

    #: The menu item that hands the selection to the assistant (#1024).
    SEND_LABEL = 'Send selection to WIMI'

    #: Set by the controller: called with the selected text when the student
    #: chooses :data:`SEND_LABEL`. None leaves the item out of the menu.
    send_selection: Optional[Callable[[str], object]] = None

    #: Menu items that would only start a download, which the pane refuses
    #: (#1028). Left in, each would be a press whose only result is the
    #: refusal notice, so they are taken out of the menu; the notice stays as
    #: the backstop for the PDF viewer's own Save button, which WIMI cannot
    #: remove.
    _DOWNLOAD_ACTIONS = (
        QWebEnginePage.WebAction.SavePage,
        QWebEnginePage.WebAction.DownloadLinkToDisk,
        QWebEnginePage.WebAction.DownloadImageToDisk,
        QWebEnginePage.WebAction.DownloadMediaToDisk,
    )

    def menu_selection_text(self) -> str:
        """The selected text the right-click is about.

        Read from the context-menu request, not from ``hasSelection()``:
        text selected in the PDF viewer, an out-of-process plugin frame, is
        invisible to ``hasSelection()``, ``selectedText()``, the page's
        ``getSelection()`` and CDP, and only
        ``lastContextMenuRequest().selectedText()`` carries it (measured,
        #1028 comment 13903, ``mediaType`` ``MediaTypePlugin``). The view's
        own selection is the fallback for a menu built with no request.
        """
        request = self.lastContextMenuRequest()
        text = request.selectedText() if request is not None else ''
        if not text and self.hasSelection():
            text = self.selectedText()
        return text or ''

    def build_context_menu(self) -> QMenu:
        menu = self.createStandardContextMenu()
        for kind in self._DOWNLOAD_ACTIONS:
            action = self.pageAction(kind)
            if action in menu.actions():
                menu.removeAction(action)
        _tidy_separators(menu)
        selected = self.menu_selection_text()
        copy = self.pageAction(QWebEnginePage.WebAction.Copy)
        if selected and not self.hasSelection():
            # A selection the view cannot see: text in the PDF viewer
            # (#1028). The page's own Copy, pressed from this menu, copied
            # nothing there (measured: the clipboard was unchanged), so this
            # Copy puts the request's text on the clipboard itself.
            copy = QAction('Copy', menu)
            copy.triggered.connect(
                lambda _checked=False, text=selected:
                    QApplication.clipboard().setText(text))
        if selected and copy not in menu.actions():
            actions = menu.actions()
            if actions:
                menu.insertSeparator(actions[0])
                menu.insertAction(menu.actions()[0], copy)
            else:
                menu.addAction(copy)
        if selected and self.send_selection is not None:
            # #1024, owner 2026-11-16. The student's selection and this press
            # are the only way text leaves the page: the pane still reads
            # nothing by itself. Placed right after Copy, its closest kin.
            # The press adds the labels of icons inside the selection, read
            # from the selection only (#831 Wave 4; send_selected).
            send = QAction(self.SEND_LABEL, menu)
            send.triggered.connect(
                lambda _checked=False, text=selected: self.send_selected(text))
            actions = menu.actions()
            after = actions.index(copy) + 1 if copy in actions else 0
            if after < len(actions):
                menu.insertAction(actions[after], send)
            else:
                menu.addAction(send)
        return menu

    def send_selected(self, fallback: str) -> None:
        """Hand the selection to :attr:`send_selection`, with the labels of
        any icons inside it (#831 Wave 4). Asks the page only when the view
        itself has the selection: a PDF viewer selection is invisible to
        page scripts, so it goes as ``fallback`` straight away. The page is
        asked once, at the student's press, about their selection only."""
        handler = self.send_selection
        if handler is None:
            return
        if not self.hasSelection():
            handler(fallback)
            return
        sent = []

        def deliver(result):
            if sent:
                return
            sent.append(True)
            handler(selection_with_labels(result, fallback))

        try:
            self.page().runJavaScript(
                _SELECTION_WITH_LABELS_JS,
                QWebEngineScript.ScriptWorldId.ApplicationWorld, deliver)
        except Exception:  # noqa: BLE001 -- never lose the student's press
            deliver(None)

    def contextMenuEvent(self, event):  # noqa: N802 (Qt casing)
        menu = self.build_context_menu()
        # The view must own the menu. createStandardContextMenu() hands back
        # a parentless QMenu, popup() does not block, and with nothing
        # holding it PyQt frees the menu the moment this method returns, so
        # no menu appears at all (Windows machine B, 2026-11-09). Parenting
        # it keeps it alive while open; WA_DeleteOnClose frees it after.
        menu.setParent(self, menu.windowFlags())
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        menu.popup(event.globalPos())


class _PanePage(QWebEnginePage):
    """The pane's page, with popups redirected into the pane itself.

    A single-view page returns None from ``createWindow``, so anything a
    site opens in a tab or popup silently does nothing: no new window, no
    error, no indication the click was received. That matters here
    because institutional and SSO sign-in flows routinely open a popup —
    the student would see a "Sign in with…" button that appears broken,
    with nothing in the log to explain it.

    There is nowhere to put a second window (the pane is one view in a
    splitter), so the honest behaviour is to load the request in this
    view instead. The student can come back with the Back button, which
    is a normal browser gesture, rather than being stuck.

    Returning ``self`` is what tells QtWebEngine to do that: the returned
    page receives the navigation.
    """

    def __init__(self, profile, parent, controller=None, local_root=None):
        super().__init__(profile, parent)
        self._controller = controller
        #: The folder a local page is held to (#1028), None on a web page.
        self.local_root = local_root
        self.permissionRequested.connect(self._on_permission_requested)

    def acceptNavigationRequest(self, url, nav_type, is_main_frame):  # noqa: N802
        """A web page in the pane never loads a ``file:`` address (#1028).

        Only the student opens a local file, through Open file… or the
        address bar, and those load it in a local tab with its own profile.
        Chromium already blocks a remote page's link, popup, iframe, embed
        and redirect to ``file://`` before Qt sees it (measured, comment
        13903); this refuses whatever still arrives on the question bank
        profile, which keeps every ``file:`` load on the confined profile.
        A typed one is handed to the local route.
        """
        if self.local_root is None and url.scheme().lower() == 'file':
            if (is_main_frame and self._controller is not None
                    and nav_type == QWebEnginePage.NavigationType.NavigationTypeTyped):
                # Deferred: never rebuild tabs inside Chromium's callback.
                target = url.toString()
                controller = self._controller
                QTimer.singleShot(0, lambda: controller.open_address(target))
            return False
        return super().acceptNavigationRequest(url, nav_type, is_main_frame)

    def _on_permission_requested(self, permission) -> None:
        """Answer a site's clipboard request; leave every other one alone.

        A site's own Copy button almost always writes through
        ``navigator.clipboard``, and Qt (6.8 and later) turns that into a
        ``ClipboardReadWrite`` permission request. Nothing answered it, so
        the promise stayed pending forever and the button silently did
        nothing: measured on Linux, with a real click, as ``pending`` after
        1.5 s and the clipboard unchanged. Copying an image from a site goes
        the same way.

        **Granted for every site, by the owner's decision (2026-11-09).** Qt
        has one permission for reading and writing, so this also lets a site
        in the pane read the clipboard without asking. The owner chose that
        over a per-site prompt and over refusing. Do not narrow it to a
        prompt without asking: that is the option that was not chosen.

        Other permission types (camera, microphone, location, notifications
        and so on) are untouched, so they stay unanswered as before.
        """
        if pane_permission_decision(permission.permissionType()) == 'grant':
            permission.grant()

    def createWindow(self, _type):  # noqa: N802 (Qt casing)
        """Open a site's popup as a real tab in this pane.

        A single-view page returns None here, so anything a site opened
        in a tab or popup silently did nothing: no window, no error, no
        log line. Institutional and SSO sign-in flows routinely use a
        popup, so the student met a "Sign in with..." button that simply
        appeared broken.

        Returning a NEW TAB's page is what those flows expect — they
        write into the opened window and often close it themselves — and
        it leaves the original page untouched underneath. Before tabs
        this returned ``self``, which loaded the popup over the top of
        whatever the student was reading.
        """
        if self._controller is not None:
            # A local page's popup stays a local page, held to the same
            # folder (#1028); a web page's popup is a web page.
            view = self._controller.new_tab(focus=True, local_root=self.local_root)
            if view is not None:
                return view.page()
        return self


def _enable_pdf_viewer(profile) -> None:
    """Turn on Chromium's built-in PDF viewer for ``profile`` (#1028).

    Qt defaults ``PluginsEnabled`` to off, and with it off the viewer cannot
    run and a PDF becomes a download (measured on Qt 6.11.2). Always on, with
    no setting: the owner asked for the viewer, and a switch would be a
    setting over nothing (#289, #174).
    """
    settings = profile.settings()
    settings.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, True)
    settings.setAttribute(QWebEngineSettings.WebAttribute.PdfViewerEnabled, True)


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------


class BrowserPaneController(QObject):
    """Owns the browser pane: profile, view, toolbar, open/close state.

    Satisfies the pane-controller protocol the bridge mixin documents
    (``open_pane`` / ``close_pane`` / ``get_status``); ``MainWindow``
    attaches an instance to the bridge.

    Args:
        parent_window: The owning ``MainWindow``. Used as the QObject
            parent, and as the fallback source of ``app_data_dir``,
            ``error_logger`` and the app web view when those are not
            passed explicitly.
        run_js_in_app: How pane events reach the app page. Either a
            callable ``(script: str) -> None`` or an object with a
            ``.page()`` returning something with ``runJavaScript``
            (i.e. the main ``QWebEngineView``). When omitted, resolves
            ``parent_window.web_view.page()`` at call time so test
            mode's page swap can't leave a stale reference.
        error_logger: WIMI's ``ErrorLogger``; defaults to the parent
            window's. Stored for callers — the surviving pane code has
            no background paths of its own to log.
        app_data_dir: WIMI's resolved app_data root (already
            ``app_data_test`` in test mode — MainWindow receives the
            resolved path from ``app.main``). Defaults to
            ``parent_window.app_data_dir``. The pane's persistent
            profile lives in ``<app_data_dir>/browser_pane/``.
        profile_name: Storage name for the ``QWebEngineProfile``.
            Overridable so tests can give each controller a distinct
            name within one process.
    """

    # First-open split when no saved sizes exist: app view | pane.
    DEFAULT_SPLIT_PERCENT = (60, 40)

    # Explicit minimum pane width. Without it QSplitter uses the
    # toolbar layout's natural minimum, which on modest windows grew
    # past 40% as the toolbar gained controls — the splitter would then
    # refuse the 60/40 default and squeeze the app view instead. A
    # cramped (clipping) toolbar on narrow panes is the lesser evil
    # versus a pane that cannot shrink.
    MIN_PANE_WIDTH = 280

    def __init__(
        self,
        parent_window,
        run_js_in_app: Optional[Union[Callable[[str], None], object]] = None,
        error_logger=None,
        app_data_dir: Optional[Union[str, Path]] = None,
        profile_name: str = 'wimi_browser_pane',
    ):
        super().__init__(parent_window)

        self._parent_window = parent_window
        self.error_logger = (
            error_logger if error_logger is not None
            else getattr(parent_window, 'error_logger', None)
        )

        # Resolve the app page lazily by default: test mode swaps the
        # view's page after construction, and a captured reference
        # would go stale.
        if run_js_in_app is None:
            def run_js_in_app(script):
                parent_window.web_view.page().runJavaScript(script)
        self._run_js_in_app_target = run_js_in_app

        if app_data_dir is None:
            app_data_dir = getattr(parent_window, 'app_data_dir', None)
        if app_data_dir is None:
            raise ValueError(
                'BrowserPaneController needs app_data_dir (explicitly, or '
                'as parent_window.app_data_dir)'
            )
        self._profile_dir = Path(app_data_dir) / BROWSER_PROFILE_DIR_NAME
        self._profile_dir.mkdir(parents=True, exist_ok=True)

        # Persistent named profile: explicit storage/cache paths plus
        # ForcePersistentCookies so qbank logins survive restarts.
        # Parented to the controller so it outlives the page — see
        # teardown() for the ordering fix.
        self._profile = QWebEngineProfile(profile_name, self)
        self._profile.setPersistentStoragePath(
            str(self._profile_dir / 'storage')
        )
        self._profile.setCachePath(str(self._profile_dir / 'cache'))
        self._profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
        )

        self._default_ua = self._profile.httpUserAgent()
        # The engine's own client hints, restored when Desktop site is off,
        # exactly as _default_ua is for the user agent (#993).
        hints = self._profile.clientHints()
        self._default_brands = dict(hints.fullVersionList() or {})
        self._default_full_version = hints.fullVersion()
        chromium = qWebEngineChromiumVersion()
        self._desktop_ua = desktop_chrome_ua(chromium)
        self._desktop_brands = desktop_brand_list(self._default_brands, chromium)
        self._desktop_full_version = chromium
        # The UA override defaults ON (spike finding: some qbank auth
        # providers block the default QtWebEngine UA). QtWebEngine
        # applies the profile UA to *subsequent* requests only, so it
        # must be set here, before anything loads; _on_ua_toggled()
        # reloads the page for later toggles.
        self._set_identity(desktop=True)

        # #1028: the built-in PDF viewer, and no downloads, ever. The pane's
        # profile gets its own downloadRequested handler; until it had one,
        # Qt cancelled every download silently (a PDF link did nothing).
        _enable_pdf_viewer(self._profile)
        self._profile.downloadRequested.connect(self._on_download_requested)

        # Mirrors the profile's identity, set to the desktop one just
        # above. Per-source from here on: opening a shortcut applies that
        # source's setting.
        self._desktop_site = True

        # Injected by MainWindow. Resolved at call time, never cached:
        # the user database changes on profile switch, and a captured
        # reference would keep serving the previous student's banks.
        self._sources_provider = None
        self._on_source_opened = None

        # Pane state the student never sets directly: restored on open,
        # saved as it changes. Supplied by MainWindow, same call-time
        # resolution as the sources provider.
        self._state_provider = None
        self._state_saver = None
        self._zoom_pct = DEFAULT_ZOOM_PCT

        # Built by _build_widget below; declared here so refresh_shortcuts
        # is safe to call at any point in construction.
        self._shortcut_box = None
        self._shortcut_bar = None
        self._zoom_label = None
        self._tabs = None
        #: Where *Send selection to WIMI* hands the text (#1024); set by
        #: the window once the assistant panel exists.
        self._selection_handler: Optional[Callable[[str], object]] = None

        self._splitter: Optional[QSplitter] = None
        self._saved_splitter_sizes: Optional[list] = None
        self._uworld_note_shown = False
        self._torn_down = False

        # The session the app page is on (#991). MainWindow clears it at
        # every page load and the entry form sets it again, so a page that
        # never names a session shows every bank. ``_landed_session`` is the
        # last session whose bank the pane opened, so toggling the pane
        # within one session keeps the student's place.
        self.session_id: Optional[int] = None
        self._landed_session: Optional[int] = None
        self._shortcut_ids: list = []

        # #1028. The last notice shown in the pane's note strip; every URL
        # a download was refused for (bounded); the printers of prints in
        # flight, keyed by view, so a QPrinter outlives view.print(); and a
        # counter naming each attachment-PDF fetch.
        self._last_notice: Optional[str] = None
        self.refused_downloads: list = []
        self._printing: dict = {}
        self._pdf_seq = 0
        #: The outcome of the last attachment PDF the pane tried to show:
        #: {'url', 'state', 'error'?}. For diagnosis and tests.
        self.last_pdf: Optional[dict] = None
        # #1153 Wave 5: a counter naming each page-image fetch, and the image
        # downloads WIMI itself started for the assistant, by URL, each
        # waiting to be matched to the downloadRequested it causes.
        self._image_seq = 0
        self._image_downloads: dict = {}
        #: The URLs of the image downloads WIMI accepted (bounded). For
        #: diagnosis and tests: every other download is in refused_downloads.
        self.accepted_image_downloads: list = []

        self._build_widget()

    # ------------------------------------------------------------- widget

    def _build_widget(self) -> None:
        self._widget = QWidget()
        # See MIN_PANE_WIDTH: an explicit minimum overrides the toolbar
        # layout's natural minimum in QSplitter's size negotiation.
        self._widget.setMinimumWidth(self.MIN_PANE_WIDTH)
        outer = QVBoxLayout(self._widget)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # --- The activity bar (#1104), hidden until an outside client acts --
        # Along the very top of the pane: who is acting, each read and
        # action, Stop / Resume, and Allow / Don't. See
        # app.browser_pane_activity; the window attaches the screen driver's
        # OutsideActivity to it (attach_outside_activity).
        from app.browser_pane_activity import ActivityBar
        self.activity_bar = ActivityBar(self._widget, reveal=self._reveal_for_outside)
        outer.addWidget(self.activity_bar)

        # --- The touch watcher (#1102 Wave 2), armed only during a loop run --
        # The activity bar is not the pane for this: its buttons answer the
        # assistant. See PaneTouchWatcher.
        self.touch_watcher = PaneTouchWatcher(
            self._widget, exclude=(self.activity_bar,), parent=self)
        self.touch_watcher.touched.connect(self._on_student_touch)

        # --- Toolbar row --------------------------------------------------
        # Qt-side chrome, not themed web CSS (the web theme variables
        # only apply inside src/web). Styled by _TOOLBAR_QSS above.
        toolbar = QWidget(self._widget)
        toolbar.setObjectName('paneToolbar')
        toolbar.setStyleSheet(_TOOLBAR_QSS)
        bar = QHBoxLayout(toolbar)
        bar.setContentsMargins(8, 6, 8, 6)
        bar.setSpacing(8)

        self._back_btn = QPushButton('←', toolbar)
        self._back_btn.setObjectName('paneNavButton')
        self._back_btn.setToolTip('Back')
        self._back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._back_btn.clicked.connect(self._go_back)
        bar.addWidget(self._back_btn)

        # Reload was missing entirely. On a qbank you page through
        # questions, it is the button wanted most often.
        self._reload_btn = QPushButton('↻', toolbar)
        self._reload_btn.setObjectName('paneNavButton')
        self._reload_btn.setToolTip('Reload')
        self._reload_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._reload_btn.clicked.connect(lambda: self._view.reload())
        bar.addWidget(self._reload_btn)

        self._zoom_out_btn = QPushButton('−', toolbar)
        self._zoom_out_btn.setObjectName('paneNavButton')
        self._zoom_out_btn.setToolTip('Zoom out')
        self._zoom_out_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._zoom_out_btn.clicked.connect(lambda: self._step_zoom(-1))
        bar.addWidget(self._zoom_out_btn)

        # Shows the level AND resets it on click: at 100% there is
        # nothing to read, and at 125% the number is the only way to know
        # why the page looks different from the app beside it.
        self._zoom_label = QPushButton('100%', toolbar)
        self._zoom_label.setObjectName('paneZoomLabel')
        self._zoom_label.setToolTip('Reset zoom to 100%')
        self._zoom_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self._zoom_label.clicked.connect(lambda: self._set_zoom(DEFAULT_ZOOM_PCT))
        bar.addWidget(self._zoom_label)

        self._zoom_in_btn = QPushButton('+', toolbar)
        self._zoom_in_btn.setObjectName('paneNavButton')
        self._zoom_in_btn.setToolTip('Zoom in')
        self._zoom_in_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._zoom_in_btn.clicked.connect(lambda: self._step_zoom(1))
        bar.addWidget(self._zoom_in_btn)

        # --- Question bank shortcuts ---------------------------------
        # Populated from the student's sources on every open, so the row
        # reflects what they actually study without being a second list
        # to curate. Held in its own container so refresh_shortcuts()
        # can rebuild it without touching the rest of the toolbar.
        self._shortcut_box = QWidget(toolbar)
        self._shortcut_bar = QHBoxLayout(self._shortcut_box)
        self._shortcut_bar.setContentsMargins(0, 0, 0, 0)
        self._shortcut_bar.setSpacing(4)
        bar.addWidget(self._shortcut_box)

        self._url_bar = QLineEdit(toolbar)
        self._url_bar.setObjectName('paneAddress')
        self._url_bar.setPlaceholderText(
            "Your qbank's address — uworld.com, amboss.com…"
        )
        self._url_bar.returnPressed.connect(self._navigate)
        bar.addWidget(self._url_bar, 1)

        go_btn = QPushButton('Go', toolbar)
        go_btn.setObjectName('paneNavButton')
        go_btn.setToolTip('Open the address')
        go_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        go_btn.clicked.connect(self._navigate)
        bar.addWidget(go_btn)

        # '+ Tab', not '+'. The zoom control a few widgets to the left is
        # also a '+' with the same styling, so a bare plus here was two
        # identical buttons doing unrelated things. The toolbar already
        # labels its actions in words ('Go'), so a word fits the row.
        self._new_tab_btn = QPushButton('+ Tab', toolbar)
        self._new_tab_btn.setObjectName('paneNavButton')
        self._new_tab_btn.setToolTip('Open a new tab in this pane')
        self._new_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._new_tab_btn.clicked.connect(lambda: self.new_tab())
        bar.addWidget(self._new_tab_btn)

        # #1028 (owner, comments 13883/13884): a PDF or web page from this
        # computer opens from here or from a file:/// address in the bar,
        # and from nowhere else.
        self._open_file_btn = QPushButton('Open file…', toolbar)
        self._open_file_btn.setObjectName('paneNavButton')
        self._open_file_btn.setToolTip(
            'Open a PDF or a saved web page from this computer')
        self._open_file_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._open_file_btn.clicked.connect(self._open_file_dialog)
        bar.addWidget(self._open_file_btn)

        self._close_btn = QPushButton('✕', toolbar)
        self._close_btn.setObjectName('paneCloseButton')
        self._close_btn.setToolTip(
            'Close the browser pane (keeps your page and login)'
        )
        self._close_btn.setFixedWidth(28)
        self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_btn.clicked.connect(self.close_pane)
        bar.addWidget(self._close_btn)

        outer.addWidget(toolbar)

        # --- First-use UWorld note bar (hidden until triggered) -----------
        self._note_bar = QWidget(self._widget)
        self._note_bar.setStyleSheet(
            'background-color: #fff3cd; color: #664d03;'
        )
        note_layout = QHBoxLayout(self._note_bar)
        note_layout.setContentsMargins(8, 4, 8, 4)
        self._note_label = QLabel(UWORLD_NOTE_TEXT, self._note_bar)
        self._note_label.setWordWrap(True)
        note_layout.addWidget(self._note_label, 1)
        dismiss_btn = QPushButton('Dismiss', self._note_bar)
        dismiss_btn.clicked.connect(self._note_bar.hide)
        note_layout.addWidget(dismiss_btn)
        self._note_bar.hide()
        outer.addWidget(self._note_bar)

        # --- Web view -----------------------------------------------------
        # The page is built explicitly against the pane's own persistent
        # profile; a default-constructed page would use the global
        # profile and lose the qbank cookie store.
        # A QTabWidget whose bar hides at one tab, so the ordinary
        # single-bank case looks exactly as it did before tabs and costs
        # no vertical space in an already narrow pane.
        self._tabs = QTabWidget(self._widget)
        self._tabs.setObjectName('paneTabs')
        self._tabs.setDocumentMode(True)
        self._tabs.setTabsClosable(True)
        self._tabs.setMovable(True)
        self._tabs.tabCloseRequested.connect(self._close_tab)
        self._tabs.currentChanged.connect(self._on_tab_changed)
        self._tabs.tabBar().setVisible(False)
        outer.addWidget(self._tabs, 1)

        self.new_tab()

        # Hidden until open_pane(); explicit hide so isHidden() is the
        # authoritative "pane open?" flag even before the widget is
        # parented into the window's splitter.
        self._widget.hide()

    # ----------------------------------------------------------------- tabs

    @property
    def _view(self):
        """The active tab's view.

        A property rather than a field so every existing caller —
        navigation, zoom, reload, status — keeps working against
        "the page the student is looking at" without knowing about tabs.
        """
        return self._tabs.currentWidget() if self._tabs is not None else None

    def new_tab(self, url: str = '', focus: bool = True,
                local_root: Optional[str] = None):
        """Add a tab and return its view.

        With no url the tab lands on the default question bank, not
        blank: a new tab is an intent to go somewhere, and the bank the
        student nominated is the only sensible guess. It deliberately
        does NOT honour 'where I left off' — that would duplicate the
        tab they are already on.

        With ``local_root`` the tab is a local tab (#1028): its own
        off-the-record profile, held to that folder, and ``url`` (a
        ``file://`` address) is loaded as given, or nothing is when it is
        empty (a local page's popup, which Chromium then navigates).
        """
        view = self._new_view(focus=focus, local_root=local_root)
        if local_root is not None:
            if url:
                view.load(QUrl(url))
            return view
        target = normalize_url(url) or self._new_tab_url()
        view.load(QUrl(target))
        return view

    def _new_view(self, focus: bool = True, local_root: Optional[str] = None):
        """Build a tab's view and page and add it, loading nothing."""
        view = _PaneView(self._tabs)
        view.send_selection = self._selection_handler
        self._install_page(view, local_root)
        view.urlChanged.connect(
            lambda u, v=view: self._on_view_url_changed(v, u)
        )
        view.titleChanged.connect(
            lambda t, v=view: self._on_view_title_changed(v, t)
        )
        # #1028: Print is allowed (owner's decision 4), and with nothing
        # connected the viewer's print button and window.print() did
        # nothing at all (measured). Both signals: a frame's print is
        # printed as the whole view.
        view.printRequested.connect(lambda v=view: self._on_print_requested(v))
        view.printRequestedByFrame.connect(
            lambda _frame, v=view: self._on_print_requested(v))
        view.printFinished.connect(
            lambda _ok, v=view: self._printing.pop(id(v), None))

        index = self._tabs.addTab(view, 'New tab')
        self._sync_tab_bar()
        if focus:
            self._tabs.setCurrentIndex(index)
        return view

    def _install_page(self, view, local_root: Optional[str]) -> None:
        """Give ``view`` a fresh page: the question bank profile, or a new
        confined local profile when ``local_root`` is a folder (#1028)."""
        if local_root is None:
            page = _PanePage(self._profile, view, controller=self)
        else:
            profile = self._make_local_profile(local_root)
            page = _PanePage(profile, view, controller=self, local_root=local_root)
            # The page must go before its profile (see teardown()).
            page.destroyed.connect(profile.deleteLater)
        view.setPage(page)
        # Zoom is per page, so a new tab, or a tab whose page was swapped,
        # keeps the pane's current level rather than reverting to 100%.
        view.setZoomFactor(self._zoom_pct / 100.0)

    def _swap_page(self, view, local_root: Optional[str]) -> None:
        """Move a tab to the other kind of page, dropping the old one."""
        old = view.page()
        self._install_page(view, local_root)
        if old is not None:
            old.deleteLater()

    def _make_local_profile(self, root: str):
        """A local tab's own profile (owner's decisions, comment 13885).

        Off the record (no storage name), so it has no cookies, storage or
        logins from the question bank profile, and nothing a local page
        stores survives a restart. The same PDF viewer and no-download
        handler as the pane's profile, plus :class:`_LocalConfinement`,
        which holds every ``file://`` request to ``root``.
        """
        profile = QWebEngineProfile(self)
        _enable_pdf_viewer(profile)
        settings = profile.settings()
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
        confinement = _LocalConfinement(root, profile)
        profile.setUrlRequestInterceptor(confinement)
        profile.wimi_confinement = confinement
        profile.downloadRequested.connect(self._on_download_requested)
        return profile

    def _is_local_view(self, view) -> bool:
        page = view.page() if view is not None else None
        return getattr(page, 'local_root', None) is not None

    # --------------------------------------------- local files (#1028)

    def open_address(self, text: str):
        """Open what the student typed in the address bar.

        A ``file://`` address ending in .pdf, .html or .htm opens in a local
        tab; any other ``file:`` address is refused with a sentence, not a
        blank tab; everything else loads as a web address, as before.
        """
        kind, value = classify_address(text)
        if kind == 'local':
            return self.open_local_file(value, url=(text or '').strip())
        if kind == 'refused':
            self.show_notice(value)
            return None
        if value:
            self._load(value)
        return self._view

    def open_local_file(self, path: str, url: Optional[str] = None):
        """Open a PDF or web page from this computer in a local tab.

        The tab is held to the file's own folder and the folders inside it
        (symlinks resolved). The current tab is reused only while it shows
        nothing; otherwise the file opens in a new tab, so the question bank
        page the student was on stays where it was. Returns the view, or
        None when the file was refused.
        """
        path = path or ''
        if not path.lower().endswith(LOCAL_FILE_SUFFIXES):
            self.show_notice(LOCAL_FILE_REFUSED_TEXT)
            return None
        if not os.path.isfile(path):
            self.show_notice(f'There is no file at {path}.')
            return None
        root = os.path.dirname(os.path.realpath(path))
        target = QUrl(url) if url else QUrl.fromLocalFile(path)
        self._show_widget()
        view = self._view
        if view is not None and not self._has_loaded_page():
            self._swap_page(view, root)
            view.load(target)
        else:
            view = self.new_tab(target.toString(), focus=True, local_root=root)
        return view

    def _open_file_dialog(self) -> None:
        path = self._pick_local_file()
        if path:
            self.open_local_file(path)

    def _pick_local_file(self) -> str:
        """Ask for a file (a seam: tests replace it)."""
        path, _ = QFileDialog.getOpenFileName(
            self._widget, 'Open a file in the question bank pane', '',
            LOCAL_FILE_FILTER)
        return path or ''

    def _load(self, url: str) -> None:
        """Load a web address in the current tab, on the question bank
        profile: a local tab is moved back to it first, so a qbank never
        loads without the student's logins or with a local tab's folder
        rule."""
        view = self._view
        if self._is_local_view(view):
            self._swap_page(view, None)
        view.load(QUrl(url))

    # --------------------------------------------- notices (#1028)

    def show_notice(self, text: str) -> None:
        """Show one line in the pane's note strip, replacing any other."""
        self._last_notice = text
        self._note_label.setText(text)
        self._note_bar.show()

    # --------------------------------------------- downloads (#1028)

    def _on_download_requested(self, download) -> None:
        """Refuse every download; show an attachment PDF in the viewer.

        Owner: no downloads through the pane (decision 2), a PDF sent as an
        attachment opens in the viewer (decision 3), and the viewer's Save
        shows a notice (decision 4). The download is cancelled before
        anything else, so no file is ever kept. It is not true that nothing
        is written: Chromium has already put a hidden temp file with the
        whole response into the system Downloads folder, and deletes it on
        this cancel (#1039; see the note at ``DOWNLOADS_OFF_TEXT``).

        The viewer's Save is recognised as a download of the document the
        page is showing (its URL is the page's own) or a save-page download.
        It is not re-opened, or Save would open a second copy.
        """
        # #1153 Wave 5 (owner's answer 2 on the plan): the one download that
        # is kept is an image WIMI itself started for the assistant, matched
        # to the request that started it. Every other one is refused below.
        if self._claim_image_download(download):
            return
        url = download.url()
        page = download.page()
        mime = download.mimeType()
        name = download.suggestedFileName() or download.downloadFileName()
        is_save = download.isSavePageDownload()
        try:
            download.cancel()
        except Exception:  # noqa: BLE001 — refusing must not crash the pane
            pass
        self.refused_downloads.append(url.toString())
        del self.refused_downloads[:-50]
        shown = page.url() if page is not None else QUrl()
        if (not is_save and page is not None and shown != url
                and url.scheme().lower() in ('http', 'https')
                and getattr(page, 'local_root', None) is None
                and is_pdf_download(mime, url.path(), name)):
            self._show_attachment_pdf(page, url.toString(), name)
            return
        self.show_notice(DOWNLOADS_OFF_TEXT)

    def _show_attachment_pdf(self, page, url: str, name: str = '') -> None:
        """Fetch the PDF inside the page that asked for it, and show it.

        Re-requesting the URL downloads again, because the server sends the
        attachment header every time (measured). Fetched from the page that
        started it, the request carries that page's cookies, so a PDF behind
        a sign-in still loads; the bytes become a Blob, held in memory, and a
        new tab shows its blob URL in the viewer (measured: a blob URL made
        in one page loads in another page on the same profile). Run in the
        application's own script world, so the site's scripts cannot see or
        replace it. A cross-origin PDF whose server refuses the fetch is not
        shown, and the pane says so.
        """
        self._pdf_seq += 1
        key = f'__wimiPdf{self._pdf_seq}'
        self.last_pdf = {'url': url, 'state': 'pending'}
        title = attachment_pdf_title(name, url)
        world = QWebEngineScript.ScriptWorldId.ApplicationWorld
        page.runJavaScript(_blob_fetch_script(key, url), world)
        self._poll_attachment_pdf(page, key, url, 0, title)

    def _poll_attachment_pdf(self, page, key: str, url: str, tries: int,
                             title: str = '') -> None:
        if self._torn_down or sip.isdeleted(page):
            return
        world = QWebEngineScript.ScriptWorldId.ApplicationWorld

        def got(raw):
            try:
                state = json.loads(raw) if isinstance(raw, str) else None
            except ValueError:
                state = None
            state = state or {}
            if state.get('state') == 'ok' and state.get('url'):
                self.last_pdf = {'url': url, 'state': 'ok'}
                view = self._new_view(focus=True)
                # The viewer titles a blob URL with its UUID (#1039), so
                # the tab carries the file's name instead.
                view.wimi_title = title
                self._on_view_title_changed(view, title)
                view.load(QUrl(state['url']))
                return
            if state.get('state') == 'error' or tries >= 300:
                self.last_pdf = {'url': url, 'state': 'error',
                                 'error': state.get('error') or 'timed out'}
                self.show_notice(PDF_NOT_SHOWN_TEXT)
                return
            QTimer.singleShot(
                100, lambda: self._poll_attachment_pdf(
                    page, key, url, tries + 1, title))

        page.runJavaScript(
            f'JSON.stringify(window[{json.dumps(key)}] || null)', world, got)

    # --------------------------------------------------- printing (#1028)

    def _on_print_requested(self, view) -> None:
        """Print the tab, after a real print dialog.

        The viewer's print button and ``window.print()`` emit
        ``printRequested``; with nothing connected nothing happened and
        nothing was reported (measured). One print per tab at a time: the
        printer is kept until ``printFinished``.
        """
        if self._torn_down or id(view) in self._printing:
            return
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        if not self._ask_print(printer, view):
            return
        self._printing[id(view)] = printer
        view.print(printer)

    def _ask_print(self, printer, view) -> bool:
        """Show the print dialog (a seam: tests replace it)."""
        dialog = QPrintDialog(printer, view)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def _new_tab_url(self) -> str:
        """Where a new tab lands: the nominated bank, else blank."""
        state = self._read_state()
        wanted = state.get('default_source_id')
        if wanted is not None and self._sources_provider is not None:
            try:
                for src in self._sources_provider() or []:
                    if src.get('id') == wanted:
                        return normalize_url(src.get('url') or '') or DEFAULT_PANE_URL
            except Exception:  # noqa: BLE001
                pass
        return DEFAULT_PANE_URL

    def _close_tab(self, index: int) -> None:
        """Close one tab; closing the last one closes the pane.

        An empty tabbed pane is a dead rectangle taking half the window,
        so there is no such state — the pane's own X and closing the
        final tab mean the same thing.
        """
        view = self._tabs.widget(index)
        if view is None:
            return
        if self._tabs.count() <= 1:
            self.close_pane()
            return
        self._tabs.removeTab(index)
        view.setPage(None)
        view.deleteLater()
        self._sync_tab_bar()

    def _sync_tab_bar(self) -> None:
        self._tabs.tabBar().setVisible(self._tabs.count() > 1)

    def _on_tab_changed(self, _index: int) -> None:
        """Point the address bar at whichever tab is now in front."""
        view = self._view
        if view is not None:
            self._url_bar.setText(view.url().toString())

    def _on_view_title_changed(self, view, title: str) -> None:
        index = self._tabs.indexOf(view)
        if index < 0:
            return
        fixed = getattr(view, 'wimi_title', '')
        if fixed and view.url().scheme().lower() in ('blob', ''):
            title = fixed
        text = (title or 'New tab').strip() or 'New tab'
        self._tabs.setTabText(index, text[:24])
        self._tabs.setTabToolTip(index, text)

    def _on_view_url_changed(self, view, url: QUrl) -> None:
        """Only the ACTIVE tab may drive the address bar.

        Without the guard a background tab finishing a redirect rewrites
        the address bar under the student while they are reading a
        different page.
        """
        if view is not self._view:
            return
        self._on_url_changed(url)

    def set_state_provider(self, provider, saver=None) -> None:
        """Supply the pane's remembered state and a way to save it.

        ``provider()`` returns a dict of ``open_mode``, ``default_source_id``,
        ``last_url``, ``split_app_pct`` and ``zoom_pct``. ``saver(**fields)``
        persists whichever of those changed.

        Callables, not data, for the same reason as the sources provider:
        the pane outlives a profile switch.
        """
        self._state_provider = provider
        self._state_saver = saver
        self._restore_zoom()

    def _opening_url(self) -> str:
        """Where a first open lands, per the student's open-mode setting.

        Every branch falls back to ``DEFAULT_PANE_URL`` rather than
        failing: 'source' can name a bank that has since been deleted or
        had its address cleared, and 'last' has nothing to reopen on a
        first run. A blank pane is a recoverable state — the shortcut
        row is right there — where an error dialog on open is not.
        """
        state = self._read_state()
        mode = state.get('open_mode') or 'last'

        if mode == 'blank':
            return DEFAULT_PANE_URL

        if mode == 'source':
            wanted = state.get('default_source_id')
            if wanted is not None and self._sources_provider is not None:
                try:
                    for src in self._sources_provider() or []:
                        if src.get('id') == wanted:
                            url = normalize_url(src.get('url') or '')
                            if url:
                                self._apply_desktop_site(
                                    bool(src.get('desktop_site')), reload=False
                                )
                                return url
                except Exception:  # noqa: BLE001
                    pass
            return DEFAULT_PANE_URL

        return normalize_url(state.get('last_url') or '') or DEFAULT_PANE_URL

    def _read_state(self) -> dict:
        if self._state_provider is None:
            return {}
        try:
            return dict(self._state_provider() or {})
        except Exception:  # noqa: BLE001 — chrome must not break on data
            return {}

    def _save_state(self, **fields) -> None:
        if self._state_saver is None:
            return
        try:
            self._state_saver(**fields)
        except Exception:  # noqa: BLE001 — remembering is not worth a crash
            pass

    def _restore_zoom(self) -> None:
        pct = self._read_state().get('zoom_pct') or DEFAULT_ZOOM_PCT
        self._set_zoom(int(pct), save=False)

    def _step_zoom(self, direction: int) -> None:
        """Move one step along ZOOM_STEPS, clamped at both ends.

        Finds the nearest step rather than assuming the current value is
        one of them: a level restored from a database written by a
        future version with different steps must still be adjustable.
        """
        nearest = min(
            range(len(ZOOM_STEPS)),
            key=lambda i: abs(ZOOM_STEPS[i] - self._zoom_pct),
        )
        idx = max(0, min(len(ZOOM_STEPS) - 1, nearest + direction))
        self._set_zoom(ZOOM_STEPS[idx])

    def _set_zoom(self, pct: int, save: bool = True) -> None:
        pct = max(ZOOM_STEPS[0], min(ZOOM_STEPS[-1], int(pct)))
        self._zoom_pct = pct
        self._view.setZoomFactor(pct / 100.0)
        if self._zoom_label is not None:
            self._zoom_label.setText(f'{pct}%')
        if save:
            self._save_state(pane_zoom_pct=pct)

    def set_sources_provider(self, provider, on_opened=None) -> None:
        """Supply the question banks the shortcut row offers.

        ``provider()`` returns the list ``get_pane_sources()`` produces:
        dicts of ``id``, ``source_name``, ``url`` and ``desktop_site``,
        most-recently-opened first. ``on_opened(source_id)`` records a
        click so that ordering keeps up.

        Both are callables rather than data because the pane outlives a
        profile switch.
        """
        self._sources_provider = provider
        self._on_source_opened = on_opened
        self.refresh_shortcuts()

    def refresh_shortcuts(self) -> None:
        """Rebuild the shortcut row from the current sources.

        Called on every open rather than once at construction: a source
        gains a button the moment its address is filled in, without
        restarting the app.
        """
        if self._shortcut_bar is None:
            return

        while self._shortcut_bar.count():
            item = self._shortcut_bar.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        sources = []
        if self._sources_provider is not None:
            try:
                sources = list(self._sources_provider() or [])
            except Exception:  # noqa: BLE001 — chrome must not break on data
                sources = []

        # What the row offers, overflow included, for get_status (#991):
        # the buttons are Qt chrome, so a scenario has no other handle on
        # which banks the pane is showing.
        self._shortcut_ids = [src.get('id') for src in sources]

        for src in sources[:MAX_SHORTCUT_BUTTONS]:
            self._shortcut_bar.addWidget(self._make_shortcut_button(src))

        overflow = sources[MAX_SHORTCUT_BUTTONS:]
        if overflow:
            more = QToolButton(self._shortcut_box)
            more.setObjectName('paneNavButton')
            more.setText('⋯')
            more.setToolTip('More question banks')
            more.setCursor(Qt.CursorShape.PointingHandCursor)
            more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            menu = QMenu(more)
            for src in overflow:
                action = menu.addAction(src.get('source_name') or 'Untitled')
                action.triggered.connect(
                    lambda _checked=False, s=src: self.open_source(s)
                )
            more.setMenu(menu)
            self._shortcut_bar.addWidget(more)

        self._shortcut_box.setVisible(bool(sources))

    def _make_shortcut_button(self, src: dict) -> QPushButton:
        name = src.get('source_name') or 'Untitled'
        btn = QPushButton(name, self._shortcut_box)
        btn.setObjectName('paneShortcutButton')
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(f"Open {name} — {src.get('url') or ''}".strip(' —'))
        btn.clicked.connect(lambda _checked=False, s=src: self.open_source(s))
        return btn

    def open_source(self, src: dict) -> None:
        """Open one question bank, honouring its own desktop-site setting.

        The user agent is applied WITHOUT a reload, because the load on
        the next line picks it up — reloading here would fetch the page
        twice and, on a site mid-login, can lose the redirect.
        """
        url = normalize_url(src.get('url') or '')
        if not url:
            return
        self._apply_desktop_site(bool(src.get('desktop_site')), reload=False)
        self._show_widget()
        # Reuse the current tab or open a new one, per the student's
        # setting. Reusing is the default: switching banks is the common
        # case, and accumulating a tab per click is not what "switch to
        # AMBOSS" means.
        if self._read_state().get('shortcut_opens') == 'new':
            self.new_tab(url)
        else:
            self._load(url)
        source_id = src.get('id')
        if self._on_source_opened is not None and source_id is not None:
            try:
                self._on_source_opened(source_id)
            except Exception:  # noqa: BLE001 — ordering is not worth a crash
                pass
        self.refresh_shortcuts()

    # ------------------------------------------- the assistant's read (#1078)

    def _front_web_tab(self, reply: Callable[[dict], object]):
        """The tab in front as ``(view, host, title)`` for one of the
        assistant's reads, or ``None`` after refusing through ``reply``.
        Refused before any page script runs: no page, a local file's tab, an
        address that is not a web page (#1078; the code read of #1106 shares
        it)."""
        from app.screen_driver import refusal
        view = self._view
        if view is None or not self._has_loaded_page():
            reply(refusal(
                'pane_blank',
                "The question bank pane has no page open, so there is nothing "
                "to read. Ask the student to open the question bank (View, "
                "then Question bank, or Ctrl+B) and go to the page."))
            return None
        url = view.url()
        scheme = url.scheme().lower()
        if self._is_local_view(view) or url.isLocalFile() or scheme == 'file':
            reply(refusal(
                'local_file',
                "The tab in front of the question bank pane is a file from "
                "this computer, and the assistant does not read local files. "
                "Ask the student to switch to the question bank's own tab."))
            return None
        if scheme == 'blob':
            # An attachment PDF shown from a blob URL (#1028); the origin is
            # inside the path.
            host = QUrl(url.path()).host()
        elif scheme in ('http', 'https'):
            host = url.host()
        else:
            host = ''
        if not host:
            reply(refusal(
                'not_a_web_page',
                "The question bank pane is not showing a web page the assistant "
                "can read. Ask the student to go to the question bank page."))
            return None
        # #1221: what is "in view" means nothing on a 0x0 viewport.
        self.lay_out_hidden_view(view)
        return view, host, view.title() or ''

    @staticmethod
    def _once(answer: Callable[[dict], object]) -> Callable[[dict], None]:
        answered = []

        def reply(result):
            if not answered:
                answered.append(True)
                answer(result)
        return reply

    def read_current_page(self, answer: Callable[[dict], object]) -> None:
        """Read the text of the tab in front for ``read_bank_page`` (#1078).

        Called on the GUI thread, by the screen driver's hop, only after the
        tool has found the switch on. ``answer`` is called once with
        ``{ok: True, host, title, text}`` or a refusal
        ``{ok: False, code, message}``. A hidden pane still has its page (it
        is hidden whenever the assistant panel has the right-hand slot), so a
        read is refused only when there is no page, not when the pane is not
        on screen. Refused before any page script runs: no page, a local
        file's tab, an address that is not a web page
        (:meth:`_front_web_tab`). The PDF viewer is refused from the script's
        own answer, which is the only way to tell. The script runs in
        ApplicationWorld and writes nothing.
        """
        from app.screen_driver import refusal
        reply = self._once(answer)
        front = self._front_web_tab(reply)
        if front is None:
            return
        view, host, title = front

        def got(result):
            if isinstance(result, dict) and result.get('pdf'):
                reply(refusal('pdf_viewer', _PDF_VIEWER_REFUSAL))
                return
            text = result.get('text') if isinstance(result, dict) else None
            if not isinstance(text, str):
                reply(refusal('page_unreadable', _PAGE_UNREADABLE))
                return
            reply({'ok': True, 'host': host, 'title': title, 'text': text})

        try:
            view.page().runJavaScript(
                _BODY_TEXT_WITH_LABELS_JS,
                QWebEngineScript.ScriptWorldId.ApplicationWorld, got)
        except Exception:  # noqa: BLE001 -- the tool must always get an answer
            got(None)

    def read_page_code(self, args: dict, answer: Callable[[dict], object]) -> None:
        """Read the code of the tab in front for ``read_bank_page_code``
        (#1106): the live HTML of one part of the page, or of the whole
        document, scripts and styles included, from ``args['offset']``.

        ``args`` holds at most one of ``selector`` (CSS, the first match)
        and ``ref`` (from ``bank_snapshot``), and ``offset``. ``answer`` is
        called once with ``{ok: True, host, title, html, full_length, tag,
        scripts, redacted}`` (``html`` the slice from ``offset``, at most
        :data:`PAGE_CODE_SLICE` characters) or a refusal. The same tabs are
        refused as for the text read (:meth:`_front_web_tab`, then the PDF
        viewer). :data:`_PAGE_CODE_JS` runs in ApplicationWorld, where
        ``bank_snapshot``'s refs live, serialises a copy made in an inert
        document (so nothing in it loads or runs) and writes nothing to the
        page.
        """
        from app.screen_driver import refusal
        reply = self._once(answer)
        front = self._front_web_tab(reply)
        if front is None:
            return
        view, host, title = front
        spec = {
            'selector': args.get('selector') or None,
            'ref': args.get('ref') or None,
            'offset': max(0, int(args.get('offset') or 0)),
            'limit': PAGE_CODE_SLICE,
        }

        def got(result):
            if isinstance(result, dict) and result.get('pdf'):
                reply(refusal('pdf_viewer', _PDF_VIEWER_REFUSAL))
                return
            if isinstance(result, dict) and result.get('error'):
                code = str(result['error'])
                reply(refusal(code, _PAGE_CODE_REFUSALS.get(code, _PAGE_UNREADABLE)))
                return
            html = result.get('html') if isinstance(result, dict) else None
            if not isinstance(html, str):
                reply(refusal('page_unreadable', _PAGE_UNREADABLE))
                return
            scripts = [s for s in (result.get('scripts') or [])
                       if isinstance(s, dict)][:PAGE_CODE_SCRIPTS]
            reply({'ok': True, 'host': host, 'title': title, 'html': html,
                   'full_length': int(result.get('full_length') or 0),
                   'tag': str(result.get('tag') or ''),
                   'scripts': [{'host': str(s.get('host') or ''),
                                'path': str(s.get('path') or '')} for s in scripts],
                   'scripts_total': int(result.get('scripts_total') or len(scripts)),
                   'redacted': int(result.get('redacted') or 0)})

        try:
            view.page().runJavaScript(
                _PAGE_CODE_JS.replace('__SPEC__', json.dumps(spec)),
                QWebEngineScript.ScriptWorldId.ApplicationWorld, got)
        except Exception:  # noqa: BLE001 -- the tool must always get an answer
            got(None)

    # ---------------------------- an image on the bank page (#1153 Wave 5)

    def list_page_images(self, answer: Callable[[dict], object]) -> None:
        """The visible images of the tab in front, for ``bank_list_images``.

        Called on the GUI thread by the screen driver's hop, only after the
        tool found the reading switch (m052) on. ``answer`` is called once
        with ``{ok: True, host, title, total, items}`` (each item ``{ref,
        alt, width, height, host, path, in_view}``, at most
        :data:`PAGE_IMAGES_LIMIT`) or a refusal. The same tabs are refused as
        for a text read (:meth:`_front_web_tab`, then the PDF viewer).
        :data:`_LIST_IMAGES_JS` runs in ApplicationWorld and writes nothing
        to the page; only the refs it keeps for the next call.
        """
        from app.screen_driver import refusal
        reply = self._once(answer)
        front = self._front_web_tab(reply)
        if front is None:
            return
        view, host, title = front

        def got(result):
            if isinstance(result, dict) and result.get('pdf'):
                reply(refusal('pdf_viewer', _PDF_VIEWER_REFUSAL))
                return
            items = result.get('items') if isinstance(result, dict) else None
            if not isinstance(items, list):
                reply(refusal('page_unreadable', _PAGE_UNREADABLE))
                return
            clean = []
            for item in items[:PAGE_IMAGES_LIMIT]:
                if not isinstance(item, dict):
                    continue
                clean.append({
                    'ref': str(item.get('ref') or '')[:20],
                    'alt': str(item.get('alt') or '')[:80],
                    'width': int(item.get('width') or 0),
                    'height': int(item.get('height') or 0),
                    'host': str(item.get('host') or '')[:200],
                    'path': str(item.get('path') or '')[:200],
                    'in_view': bool(item.get('in_view')),
                })
            reply({'ok': True, 'host': host, 'title': title,
                   'total': int(result.get('total') or len(clean)), 'items': clean})

        try:
            view.page().runJavaScript(
                _LIST_IMAGES_JS.replace('__LIMIT__', str(PAGE_IMAGES_LIMIT)),
                QWebEngineScript.ScriptWorldId.ApplicationWorld, got)
        except Exception:  # noqa: BLE001 -- the tool must always get an answer
            got(None)

    def fetch_page_image(self, args: dict, answer: Callable[[dict], object]) -> None:
        """Fetch one image of the tab in front, for ``add_bank_image_to_entry``.

        Called on the GUI thread by the screen driver's hop, only after the
        tool found its switches on. ``args`` holds one of ``ref`` (from
        ``bank_list_images``, or a ``bank_snapshot`` ref of an image) and
        ``selector``. ``answer`` is called once with ``{ok: True, host,
        title, data, name, alt, via}`` (``data`` the image's bytes, ``via``
        ``'page'`` or ``'download'``) or a refusal. Nothing is screenshotted.

        First the page fetches it with its own session
        (:data:`_FETCH_IMAGE_JS`, ApplicationWorld). When another site's
        image is refused there (no CORS), the pane's own download machinery
        fetches it instead (owner's answer 2), which carries the same
        sign-in and is matched to this request, so a download the page
        starts is still refused (:meth:`_claim_image_download`).
        """
        from app.screen_driver import refusal
        reply = self._once(answer)
        front = self._front_web_tab(reply)
        if front is None:
            return
        view, host, title = front
        page = view.page()
        self._image_seq += 1
        key = f'__wimiImage{self._image_seq}'
        spec = {'ref': args.get('ref') or None, 'selector': args.get('selector') or None,
                'key': key, 'cap': PAGE_IMAGE_MAX_BYTES}

        def started(result):
            if isinstance(result, dict) and result.get('pdf'):
                reply(refusal('pdf_viewer', _PDF_VIEWER_REFUSAL))
                return
            if isinstance(result, dict) and result.get('error'):
                code = str(result['error'])
                reply(refusal(code, page_image_refusal(code)))
                return
            if not isinstance(result, dict) or not result.get('started'):
                reply(refusal('page_unreadable', _PAGE_UNREADABLE))
                return
            found = {'host': host, 'title': title,
                     'name': str(result.get('name') or ''),
                     'alt': str(result.get('alt') or ''),
                     'url': str(result.get('url') or ''),
                     'same': bool(result.get('same'))}
            self._poll_page_image(page, key, found, 0, reply)

        try:
            page.runJavaScript(
                _FETCH_IMAGE_JS.replace('__SPEC__', json.dumps(spec)),
                QWebEngineScript.ScriptWorldId.ApplicationWorld, started)
        except Exception:  # noqa: BLE001 -- the tool must always get an answer
            started(None)

    def _image_state(self, page, key: str, then: Callable[[dict], None]) -> None:
        script = (f'(() => {{ const v = window[{json.dumps(key)}];'
                  ' if (!v) return null;'
                  ' return {state: v.state, size: v.size || 0, status: v.status || 0,'
                  " length: typeof v.data === 'string' ? v.data.length : 0}; })()")
        page.runJavaScript(script, QWebEngineScript.ScriptWorldId.ApplicationWorld,
                           lambda raw: then(raw if isinstance(raw, dict) else {}))

    def _forget_image(self, page, key: str) -> None:
        if self._torn_down or sip.isdeleted(page):
            return
        page.runJavaScript(f'delete window[{json.dumps(key)}];',
                           QWebEngineScript.ScriptWorldId.ApplicationWorld)

    def _poll_page_image(self, page, key: str, found: dict, tries: int, reply) -> None:
        from app.screen_driver import refusal
        if self._torn_down or sip.isdeleted(page):
            reply(refusal('pane_closed', "The question bank pane closed."))
            return

        def got(state):
            name = state.get('state')
            if name == 'ok':
                self._pull_page_image(page, key, found, int(state.get('length') or 0),
                                      [], reply)
                return
            if name in ('too_large', 'http', 'blocked') or tries >= PAGE_IMAGE_FETCH_MS // 100:
                self._forget_image(page, key)
                if name == 'too_large':
                    reply(refusal('too_large', page_image_refusal('too_large')))
                elif name == 'http':
                    reply(refusal('image_http', page_image_refusal(
                        'image_http', status=int(state.get('status') or 0))))
                elif name == 'blocked' and found['url'] and not found['same']:
                    self._fetch_image_by_download(page, found, reply)
                elif name == 'blocked':
                    reply(refusal('image_blocked', page_image_refusal('image_blocked')))
                else:
                    reply(refusal('image_timeout', page_image_refusal('image_timeout')))
                return
            QTimer.singleShot(100, lambda: self._poll_page_image(
                page, key, found, tries + 1, reply))

        self._image_state(page, key, got)

    def _pull_page_image(self, page, key: str, found: dict, length: int,
                         parts: list, reply) -> None:
        """Read the page's data URL back :data:`PAGE_IMAGE_SLICE`
        characters at a time, so no one script reply is huge, then delete
        it from the page."""
        from app.screen_driver import refusal
        if self._torn_down or sip.isdeleted(page):
            reply(refusal('pane_closed', "The question bank pane closed."))
            return
        have = sum(len(p) for p in parts)
        if have >= length:
            self._forget_image(page, key)
            data = page_image_bytes(''.join(parts))
            if data is None:
                reply(refusal('page_unreadable', _PAGE_UNREADABLE))
                return
            reply({'ok': True, 'host': found['host'], 'title': found['title'],
                   'name': found['name'], 'alt': found['alt'], 'data': data,
                   'via': 'page'})
            return
        script = (f'(() => {{ const v = window[{json.dumps(key)}];'
                  f" return v && typeof v.data === 'string'"
                  f' ? v.data.substr({have}, {PAGE_IMAGE_SLICE}) : null; }})()')

        def got(chunk):
            if not isinstance(chunk, str) or not chunk:
                self._forget_image(page, key)
                reply(refusal('page_unreadable', _PAGE_UNREADABLE))
                return
            parts.append(chunk)
            self._pull_page_image(page, key, found, length, parts, reply)

        page.runJavaScript(script, QWebEngineScript.ScriptWorldId.ApplicationWorld, got)

    def _image_download_dir(self) -> Path:
        return self._profile_dir / IMAGE_DOWNLOAD_DIR_NAME

    def _fetch_image_by_download(self, page, found: dict, reply) -> None:
        """Owner's answer 2: another site's image the page could not fetch
        is downloaded through the pane's own profile (its sign-in, no CORS),
        into WIMI's own folder, read into memory and deleted."""
        import uuid as _uuid
        from app.screen_driver import refusal
        token = _uuid.uuid4().hex
        url = found['url']
        record = {'token': token, 'page': page, 'found': found, 'reply': reply,
                  'claimed': False}
        self._image_downloads.setdefault(url, []).append(record)

        def too_long():
            waiting = self._image_downloads.get(url) or []
            if record in waiting:
                waiting.remove(record)
                if not waiting:
                    self._image_downloads.pop(url, None)
            download = record.get('download')
            if download is not None and not sip.isdeleted(download) \
                    and not download.isFinished():
                download.cancel()
            self._clear_image_download_files(token)
            reply(refusal('image_timeout', page_image_refusal('image_timeout')))

        QTimer.singleShot(IMAGE_DOWNLOAD_MS, too_long)
        try:
            page.download(QUrl(url), f'{token}.part')
        except Exception:  # noqa: BLE001 -- the tool must always get an answer
            too_long()

    def _claim_image_download(self, download) -> bool:
        """Whether ``download`` is an image download WIMI started for the
        assistant (:meth:`_fetch_image_by_download`); if so it is kept, in
        WIMI's own folder, and read when it finishes. Matched by its URL
        and the page that was asked, once each: a download the page starts
        for the same address a moment later is not claimed, and is refused
        as every other download is."""
        from app.screen_driver import refusal
        if download.isSavePageDownload():
            return False
        url = download.url().toString()
        waiting = self._image_downloads.get(url) or []
        page = download.page()
        record = next((r for r in waiting if not r['claimed']
                       and (page is None or r['page'] is page)), None)
        if record is None:
            return False
        record['claimed'] = True
        record['download'] = download
        token, reply = record['token'], record['reply']
        folder = self._image_download_dir()
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f'{token}.part'
        finished = []

        def forget():
            left = self._image_downloads.get(url) or []
            if record in left:
                left.remove(record)
            if not left:
                self._image_downloads.pop(url, None)

        def check_size():
            if max(download.receivedBytes(), download.totalBytes()) > PAGE_IMAGE_MAX_BYTES \
                    and not download.isFinished():
                record['too_large'] = True
                download.cancel()

        def done():
            if finished or not download.isFinished():
                return
            finished.append(True)
            forget()
            data = None
            try:
                if (download.state() == QWebEngineDownloadRequest.DownloadState.DownloadCompleted
                        and not record.get('too_large')):
                    with open(target, 'rb') as fh:
                        data = fh.read(PAGE_IMAGE_MAX_BYTES + 1)
            except OSError:
                data = None
            finally:
                self._clear_image_download_files(token)
            if record.get('too_large') or (data is not None and len(data) > PAGE_IMAGE_MAX_BYTES):
                reply(refusal('too_large', page_image_refusal('too_large')))
            elif not data:
                reply(refusal('image_blocked', page_image_refusal('image_blocked')))
            else:
                found = record['found']
                reply({'ok': True, 'host': found['host'], 'title': found['title'],
                       'name': found['name'], 'alt': found['alt'], 'data': data,
                       'via': 'download'})

        download.receivedBytesChanged.connect(check_size)
        download.totalBytesChanged.connect(check_size)
        download.isFinishedChanged.connect(done)
        download.setDownloadDirectory(str(folder))
        download.setDownloadFileName(target.name)
        self.accepted_image_downloads.append(url)
        del self.accepted_image_downloads[:-50]
        download.accept()
        return True

    def _clear_image_download_files(self, token: str) -> None:
        """Remove every file of one image download from WIMI's own folder
        (the file and anything Chromium left beside it)."""
        folder = self._image_download_dir()
        try:
            names = os.listdir(folder)
        except OSError:
            return
        for name in names:
            if name.startswith(token):
                try:
                    os.remove(folder / name)
                except OSError:
                    pass

    # ------------------------------------- the assistant's control (#1079)

    def assistant_action(self, action: str, args: dict,
                         answer: Callable[[dict], object]) -> None:
        """Do one browser-control action for the panel's ``bank_*`` tools
        (#1079), on the GUI thread, answering once through ``answer``.
        Called by the screen driver's hop only after the tool found the
        student's switch on. See :mod:`app.browser_pane_control`."""
        control = getattr(self, '_assistant_control', None)
        if control is None:
            from app.browser_pane_control import PaneControl
            control = self._assistant_control = PaneControl(self)
        control.run(action, args, answer)

    def attach_outside_activity(self, outside) -> None:
        """Show what outside MCP clients do here on the activity bar
        (#1104); ``outside`` is the screen driver's ``OutsideActivity``."""
        self.activity_bar.attach(outside)

    def _reveal_for_outside(self) -> None:
        """An outside client acts or asks while the pane is hidden: show the
        pane, so the activity bar on it can be seen (#1104). Shown, never
        navigated: ``open_pane('')`` could land on the session's bank and
        move the page out from under the action."""
        if self._widget.isHidden():
            self.refresh_shortcuts()
            self._restore_zoom()
            self._show_widget()
            self._notify_pane_state()

    def abort_assistant_action(self) -> None:
        """The assistant panel's Stop: end the action under way (#1079)."""
        control = getattr(self, '_assistant_control', None)
        if control is not None:
            control.abort()

    def _on_student_touch(self, _kind: str) -> None:
        """The student touched the pane while a watcher was armed (#1102
        Wave 2): end the pane action under way, answered ``touched``, before
        the student's own input reaches the page. Pausing the run is the
        run driver's, through the watcher's callback or signal."""
        control = getattr(self, '_assistant_control', None)
        if control is not None:
            from app.browser_pane_control import TOUCHED_MESSAGE
            control.abort('touched', TOUCHED_MESSAGE)

    def widget(self) -> QWidget:
        """The pane widget (toolbar + note bar + web view)."""
        return self._widget

    def set_selection_handler(self, handler: Optional[Callable[[str], object]]) -> None:
        """Give every tab, open now or later, the *Send selection to
        assistant* item (#1024). None takes it away."""
        self._selection_handler = handler
        for index in range(self._tabs.count() if self._tabs else 0):
            view = self._tabs.widget(index)
            if isinstance(view, _PaneView):
                view.send_selection = handler

    def attach_to_splitter(self, splitter: QSplitter, slot=None) -> None:
        """Add the (hidden) pane widget to the window's splitter.

        The controller manages the splitter sizes itself: first open
        applies the 60/40 default, and sizes are saved on close /
        restored on reopen so the split survives toggling within a run.

        With ``slot`` (an ``app.side_slot.SideSlot``, #984 Wave 6) the pane
        is one page of the right-hand slot it shares with the assistant
        panel, rather than a splitter child of its own. Nothing else here
        changes: the pane still shows and hides its own widget and reads the
        splitter's sizes, and the slot follows it.
        """
        self._splitter = splitter
        if slot is None:
            splitter.addWidget(self._widget)
        else:
            slot.add_page('bank', self._widget, 'Question bank',
                          opener=lambda: self.open_pane(''),
                          closer=self.close_pane)
        self._widget.hide()

    # ------------------------------------------------- controller protocol

    def set_session(self, session_id: Optional[int]) -> None:
        """Tell the pane which session the app page is on (None: no session).

        The shortcut row is rebuilt at once, so a pane already open beside
        the entry form shows the new exam's banks without being reopened.
        Nothing is loaded here: the session's bank opens when the pane is
        opened (owner, #991: "the default when launching the browser pane").
        """
        session_id = int(session_id) if session_id else None
        if session_id == self.session_id:
            return
        self.session_id = session_id
        self.refresh_shortcuts()

    def _session_landing(self) -> Optional[dict]:
        """The session's bank to open now, or None (#991)."""
        if self.session_id is None or self.session_id == self._landed_session:
            return None
        if self._sources_provider is None:
            return None
        try:
            return session_landing_source(self._sources_provider())
        except Exception:  # noqa: BLE001 — chrome must not break on data
            return None

    def open_pane(self, url: str = '') -> dict:
        """Show the pane and navigate it.

        With an empty ``url`` and a session the pane has not opened a bank
        for yet, it opens that session's bank, or its exam's first bank
        (#991). Otherwise, with an empty ``url``: a fresh pane lands where
        the student's open-mode setting says, but a
        pane that already has a page keeps it — reopening mid-session
        must not throw away the student's place (or their login flow).
        Explicit URLs are normalized (https:// auto-prefix) and always
        loaded.
        """
        target = normalize_url(url)
        # A source whose address was filled in since the last open should
        # have a button now, without an app restart.
        self.refresh_shortcuts()
        self._restore_zoom()
        self._show_widget()
        landing = None if target else self._session_landing()
        if target:
            self._load(target)
        elif landing is not None:
            # A session the pane has not opened a bank for yet: open the
            # session's bank, or the exam's first (#991). Once per session,
            # so closing and reopening the pane keeps the student's place.
            self._landed_session = self.session_id
            self._apply_desktop_site(
                bool(landing.get('desktop_site')), reload=False)
            self._load(normalize_url(landing.get('url') or ''))
        elif not self._has_loaded_page():
            # Nothing loaded yet, so this is the first open of the run and
            # the student's open-mode preference decides where to land.
            # A pane that already has a page keeps it: reopening
            # mid-session must not throw away their place.
            self._load(self._opening_url())
        self._notify_pane_state()
        return self.get_status()

    def close_pane(self) -> dict:
        """Hide the pane.

        Saves the splitter sizes first so reopening restores the split.
        The web view keeps its page — closing the pane is a visibility
        toggle, not a session teardown.
        """
        if not self._widget.isHidden():
            if self._splitter is not None:
                sizes = self._splitter.sizes()
                if any(sizes):
                    self._saved_splitter_sizes = list(sizes)
                    # Also persist it, as the APP's share in percent.
                    # Percent rather than pixels because the window is a
                    # different size on the next run, and the app's share
                    # rather than the pane's so the number still reads
                    # correctly if MIN_PANE_WIDTH ever changes.
                    total = sum(sizes)
                    if total > 0:
                        self._save_state(
                            pane_split_app_pct=round(sizes[0] * 100 / total)
                        )
            self._widget.hide()
            self._notify_pane_state()
        return self.get_status()

    def _notify_pane_state(self) -> None:
        """Tell the app page the pane's open state changed.

        Emits ``browser:pane_state`` with ``{open: bool}`` so the app
        page's toggle button stays in sync no matter which side changed
        the state — the JS button or the pane's own close button.
        """
        script = _build_emit_script(
            {'open': not self._widget.isHidden()}, event=PANE_STATE_EVENT
        )
        self._run_js_in_app(script)

    def get_status(self) -> dict:
        """Pane state dict.

        Carries both the minimal keys the bridge docstring shows
        (``open``/``url``) and the richer aliases
        (``visible``/``current_url``) plus ``profile_dir`` and
        ``ua_override`` for diagnostics. Additive only — the bridge
        passes the dict through as-is.
        """
        visible = not self._widget.isHidden()
        url = self._view.url().toString()
        return {
            'open': visible,
            'visible': visible,
            'url': url,
            'current_url': url,
            'profile_dir': str(self._profile_dir),
            'desktop_site': self._desktop_site,
            'tab_count': self._tabs.count() if self._tabs else 0,
            # #991: the session the pane is following, and the banks its
            # shortcut row offers, in row order.
            'session_id': self.session_id,
            'shortcut_ids': list(self._shortcut_ids),
            # #1028: the note strip's line while it is up, and whether the
            # tab in front is a local file.
            'notice': None if self._note_bar.isHidden() else self._last_notice,
            'local': self._is_local_view(self._view),
        }

    def _run_js_in_app(self, script: str) -> None:
        target = self._run_js_in_app_target
        if callable(target):
            target(script)
        else:
            target.page().runJavaScript(script)

    # ---------------------------------------------------------- navigation

    def _go_back(self) -> None:
        self._view.back()

    def _navigate(self) -> None:
        if not (self._url_bar.text() or '').strip():
            return
        self.open_address(self._url_bar.text())

    def _apply_desktop_site(self, enabled: bool, reload: bool = True) -> None:
        """Send a desktop user agent, or don't, for what loads next.

        QtWebEngine applies the profile's HTTP user agent to
        *subsequent* requests only, so a change mid-page needs a reload
        to take effect — already-running JS keeps reporting the old
        navigator.userAgent until then. When this is called immediately
        before a load, pass ``reload=False``: the load itself picks up
        the new agent and a reload would fetch the page twice.
        """
        if enabled == self._desktop_site:
            return
        self._desktop_site = enabled
        self._set_identity(desktop=enabled)
        if reload:
            self._view.reload()

    def _set_identity(self, desktop: bool) -> None:
        """Set the profile's user agent AND client hints together (#993).

        One call for both, so the two can never be left disagreeing: the
        whole point of #993's option 1 is that a site reading the
        User-Agent header and one reading Sec-CH-UA see the same browser.
        """
        hints = self._profile.clientHints()
        if desktop:
            self._profile.setHttpUserAgent(self._desktop_ua)
            hints.setFullVersionList(self._desktop_brands)
            hints.setFullVersion(self._desktop_full_version)
        else:
            self._profile.setHttpUserAgent(self._default_ua)
            hints.setFullVersionList(self._default_brands)
            hints.setFullVersion(self._default_full_version)

    def _on_url_changed(self, url: QUrl) -> None:
        text = url.toString()
        self._url_bar.setText(text)
        self._maybe_show_uworld_note(text)
        # Remembered for 'last' mode. about:blank is skipped: reopening
        # onto a blank page is what the setting exists to avoid.
        if text and text != DEFAULT_PANE_URL:
            self._save_state(pane_last_url=text)

    def _maybe_show_uworld_note(self, url: str) -> None:
        if should_show_uworld_note(url, self._uworld_note_shown):
            # Latch immediately: once per app run, whether or not the
            # student dismisses it.
            self._uworld_note_shown = True
            self.show_notice(UWORLD_NOTE_TEXT)

    # -------------------------------------------------------------- layout

    #: A view smaller than this has never been laid out by the window (#1221).
    _UNLAID_HEIGHT = 100

    def lay_out_hidden_view(self, view) -> bool:
        """Give a hidden tab's view the size it would have on screen (#1221).

        A view that has never been on screen this run (the assistant panel
        had the shared slot from the start and the assistant opened the page
        itself, or a tab made while the pane was hidden) keeps Qt's default
        child size, 100x30, and Chromium's viewport reads 0x0:
        ``innerWidth`` and ``innerHeight`` are 0, ``elementFromPoint`` finds
        nothing, and every click is refused as "could not be brought into
        view". Measured on Qt 6.11.2 offscreen, at scale 1 and 2 alike.

        Three things are needed, each measured to be not enough without the
        others: sizing the pane to the place it would take (layouts do not
        run for hidden widgets, and ``QTabWidget`` lays out its pages only
        while visible, so the tab page, the view and the ``QQuickWidget``
        QtWebEngine renders into are sized here and the resize events Qt
        holds back for hidden widgets are delivered); the page visible; and
        one render of that ``QQuickWidget``. Without the render Chromium
        keeps the first size it was sent while hidden (100x30) however long
        it is waited for, because a hidden ``QQuickWidget`` draws no frame.
        Nothing is shown on screen and the slot does not change. A view laid
        out before (the pane was on screen once) is left alone. ``True``
        when it sized the view.
        """
        if view is None or view.isVisible():
            return False
        inner = view.focusProxy()
        if inner is None or not view.isAncestorOf(inner):
            inner = view
        if inner.width() >= self.MIN_PANE_WIDTH and inner.height() >= self._UNLAID_HEIGHT:
            return False
        self._widget.resize(self._hidden_pane_size())
        self._deliver_held_resizes(skip=view)
        tabs = self._tabs
        area = tabs.size() if tabs is not None else self._widget.size()
        if area.height() < self._UNLAID_HEIGHT:
            area = self._widget.size()
        bar = tabs.tabBar().sizeHint().height() if (
            tabs is not None and tabs.tabBar().isVisibleTo(tabs)) else 0
        size = QSize(area.width(), max(self._UNLAID_HEIGHT, area.height() - bar))
        stack = view.parentWidget()
        for widget in (stack, view):
            if widget is not None and widget is not tabs and widget is not self._widget:
                widget.resize(size)
        if inner is not view:
            inner.setGeometry(0, 0, size.width(), size.height())
        self._deliver_held_resizes()
        self._render_once(view, inner)
        return True

    @staticmethod
    def _render_once(view, inner) -> None:
        """Draw one frame of the hidden view's ``QQuickWidget`` with its page
        visible, so Chromium takes the size it was just given (#1221)."""
        try:
            from PyQt6 import sip
            from PyQt6.QtQuickWidgets import QQuickWidget
            quick = sip.cast(inner, QQuickWidget) \
                if inner.metaObject().className() == 'QQuickWidget' else None
        except Exception:  # noqa: BLE001 - a click refused beats a crash
            return
        if quick is None:
            return
        page = view.page()
        was_visible = page.isVisible()
        if not was_visible:
            page.setVisible(True)
        try:
            quick.grabFramebuffer()
        except Exception:  # noqa: BLE001
            pass
        if not was_visible:
            page.setVisible(False)

    def _deliver_held_resizes(self, skip=None) -> None:
        """Send the resize events Qt holds back for hidden widgets in the
        pane, so each one's layout (and the view's Chromium viewport) takes
        its new size now rather than when the pane is next shown. ``skip``:
        a widget whose own subtree is left alone."""
        pending = Qt.WidgetAttribute.WA_PendingResizeEvent
        for _round in range(12):
            widgets = [w for w in [self._widget] + self._widget.findChildren(QWidget)
                       if w.testAttribute(pending)
                       and not (skip is not None and (w is skip or skip.isAncestorOf(w)))]
            if not widgets:
                return
            for w in widgets:
                if not w.testAttribute(pending):
                    continue
                w.setAttribute(pending, False)
                layout = w.layout()
                if layout is not None:
                    layout.activate()
                QApplication.sendEvent(w, QResizeEvent(w.size(), QSize(-1, -1)))

    def _hidden_pane_size(self) -> QSize:
        """Where the pane would be if it were showing: the place of the page
        showing in its stead (the assistant panel, in the shared slot), or
        the splitter's share for it."""
        parent = self._widget.parentWidget()
        best = None
        if parent is not None and parent is not self._splitter:
            for sibling in parent.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
                if sibling is self._widget or not sibling.isVisible():
                    continue
                if best is None or (sibling.width() * sibling.height()
                                    > best.width() * best.height()):
                    best = sibling
        if best is not None and best.width() >= self.MIN_PANE_WIDTH \
                and best.height() >= self._UNLAID_HEIGHT:
            return best.size()
        width, height = 640, 720
        splitter = self._splitter
        if splitter is not None and splitter.width() > 0:
            pct = self.DEFAULT_SPLIT_PERCENT[0]
            width = splitter.width() * (100 - pct) // 100
            height = splitter.height() or height
        return QSize(max(self.MIN_PANE_WIDTH, width), max(self._UNLAID_HEIGHT * 4, height))

    def _has_loaded_page(self) -> bool:
        current = self._view.url().toString()
        return bool(current) and current != DEFAULT_PANE_URL

    def _show_widget(self) -> None:
        was_hidden = self._widget.isHidden()
        self._widget.show()
        if self._splitter is None or not was_hidden:
            return
        # In-run sizes win: they are what the student dragged a moment
        # ago, in this window's actual pixels.
        if self._saved_splitter_sizes:
            self._splitter.setSizes(self._saved_splitter_sizes)
            return
        total = sum(self._splitter.sizes()) or self._splitter.width()
        if total <= 0:
            return
        # Otherwise the split remembered from a previous run, falling
        # back to the default. Previously in-memory only, so a split set
        # deliberately survived closing the pane but not restarting.
        pct = self._read_state().get('split_app_pct')
        if not isinstance(pct, int) or not (10 <= pct <= 90):
            pct = self.DEFAULT_SPLIT_PERCENT[0]
        app_share = total * pct // 100
        self._splitter.setSizes([app_share, total - app_share])

    # ------------------------------------------------------------ teardown

    def teardown(self) -> None:
        """Release the page before the profile (call on app close).

        The ``QWebEnginePage`` must be detached from the view and
        deleted before its ``QWebEngineProfile`` is released, otherwise
        QtWebEngine warns "Release of profile requested but
        WebEnginePage still not deleted. Expect troubles!" on exit.
        Safe to call more than once.
        """
        if self._torn_down:
            return
        self._torn_down = True
        self.touch_watcher.disarm()
        # Every tab's page, not just the visible one: the warning fires
        # for any page still alive when the profile goes, and with tabs
        # there can be several.
        for index in range(self._tabs.count() if self._tabs else 0):
            view = self._tabs.widget(index)
            if view is None:
                continue
            page = view.page()
            view.setPage(None)
            if page is not None:
                profile = page.profile()
                page.deleteLater()
                # A local tab's own profile goes after its page (#1028),
                # posted second so it is deleted second.
                if profile is not None and profile is not self._profile:
                    profile.deleteLater()
