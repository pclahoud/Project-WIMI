# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec file for WIMI - macOS
Build with: pyinstaller wimi_macos.spec --noconfirm
"""

import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

block_cipher = None

# Project paths
project_root = Path(SPECPATH)
src_dir = project_root / 'src'

# ------------------------------------------------------------ bundle version
# Info.plist's CFBundleShortVersionString, which Finder's Get Info shows. It
# was the literal '1.0.0' until 0.5.0-beta, so every macOS release called
# itself 1.0.0. It is now read from APP_VERSION, the one source the About
# panel and the zip's name already use.
#
# Apple documents the key as three period-separated integers, so a
# pre-release suffix ('-beta') is dropped here; the About panel and the
# archive name keep the full version. An APP_VERSION that does not start
# with three integers stops the build rather than shipping a guess.
import re


def _bundle_version(init_text):
    """'0.5.0-beta' -> '0.5.0', from the text of src/app/__init__.py."""
    for line in init_text.splitlines():
        if line.startswith('APP_VERSION'):
            value = line.split('=', 1)[1].strip().strip('\'"')
            match = re.match(r'(\d+)\.(\d+)\.(\d+)(?:$|[-+])', value)
            if match:
                return '.'.join(match.groups())
            raise SystemExit(
                f"APP_VERSION {value!r} does not start with three numbers, "
                "so the macOS bundle cannot carry it as its version"
            )
    raise SystemExit("APP_VERSION not found in src/app/__init__.py")


BUNDLE_VERSION = _bundle_version(
    (src_dir / 'app' / '__init__.py').read_text(encoding='utf-8'))

# ---------------------------------------------------------------- build variant
# Release or test (#144). Decided at BUILD time and baked into the bundle:
# the test variant adds one runtime hook that marks the bundle as a test
# build, which is the only thing that lets a frozen WIMI accept --test-mode
# (see src/app/cli.py). A release bundle has no hook, so nothing at runtime
# can turn test mode on. Everything else is identical, on purpose -- the
# binary the suite drives should differ from the one users get by as
# little as possible. build_windows.bat / build_macos.sh set this; `test`
# as their first argument selects the test variant.
import os
BUILD_VARIANT = os.environ.get('WIMI_BUILD_VARIANT', 'release')
if BUILD_VARIANT not in ('release', 'test'):
    raise SystemExit(f"WIMI_BUILD_VARIANT must be 'release' or 'test', not {BUILD_VARIANT!r}")
TEST_BUILD = BUILD_VARIANT == 'test'

# ------------------------------------------------ packages never bundled
# The local relation-extraction runtime (#60) shipped as a second, larger
# artifact until #1007 Wave 3 (2026-11-15) retired it: Find related topics
# asks the student's assistant, and there is one artifact again. Nothing in
# WIMI imports these any more. They stay EXCLUDED so the artifact is the same
# whatever happens to be installed on the build machine: PyInstaller's
# analysis is static, and a maintainer whose venv still has the old relations
# requirements installed must not collect gigabytes of torch through some
# third-party optional import. Same list and same effect as the default build
# had before the retirement.
NEVER_BUNDLED_PACKAGES = [
    'torch',
    'torchvision',
    'torchaudio',
    'transformers',
    'gliner2',
    'gliner',
    'tokenizers',
    'safetensors',
    'huggingface_hub',
    'accelerate',
    'sentencepiece',
]

runtime_hooks = []

# Per-module collection overrides, passed to Analysis below. Empty: the one
# override (transformers as source, #364) left with the relations build.
module_collection_mode = {}
if TEST_BUILD:
    runtime_hooks.append(str(project_root / 'packaging' / 'rthook_test_build.py'))
# Every build, AFTER the test hook (hooks run in list order): a release
# build drops Qt WebEngine's own remote-debugger environment (#1080).
runtime_hooks.append(str(project_root / 'packaging' / 'rthook_no_remote_debugger.py'))
# The folder name is what tells the variants apart on disk:
#
#   dist/WIMI                 release
#   dist/WIMI-test            test
DIST_NAME = 'WIMI' + ('-test' if TEST_BUILD else '')

# Collect all web assets (HTML, CSS, JS, libraries, data)
web_datas = [
    (str(src_dir / 'web' / 'html'), 'web/html'),
    (str(src_dir / 'web' / 'css'), 'web/css'),
    (str(src_dir / 'web' / 'js'), 'web/js'),
    (str(src_dir / 'web' / 'lib'), 'web/lib'),      # Quill, KaTeX, and other libraries
    (str(src_dir / 'web' / 'data'), 'web/data'),    # Exam templates JSON
    (str(src_dir / 'assets'), 'assets'),            # the window icon PNGs
]

# Collect database schema files
schema_datas = [
    (str(src_dir / 'database' / 'schema'), 'database/schema'),
    (str(src_dir / 'database' / 'migrations'), 'database/migrations'),
    # #794: the self-assessment's instrument files (#766). The resolver
    # in database/domains/_assessment_scoring.py reads
    # <exe dir>/_internal/fixtures/assessments/<version> when frozen, so
    # the destination is 'fixtures', NOT 'database/fixtures'. Every
    # frozen build before this line offered the assessment on the
    # dashboard and could not load a single item; the scenarios never
    # saw it because they run from a checkout (#760).
    (str(src_dir / 'database' / 'fixtures'), 'fixtures'),
]

# Combine all data files
datas = web_datas + schema_datas

# Third-party executables and shared libraries WIMI carries but does not link
# against. Empty until the speech-to-text block below.
binaries = []

# ------------------------------------------------------------- speech-to-text
# The vendored whisper.cpp CLI and its shared libraries (#59), COMPILED into
# vendor/whisper/macos-arm64/ by build_macos.sh. There is nothing to fetch:
# whisper.cpp publishes no macOS binary and never has -- its one macos-latest
# release job builds an iOS xcframework (plan section 3.2), which is why
# scripts/fetch_whisper.py answers --platform macos-arm64 with a source-build
# recipe instead of a download. Model weights are deliberately NOT here: owner
# decision D2 downloads them on first run into app_data/models/, so nothing in
# this file may reference them (plan section 3.8).
#
# binaries=, NOT datas=. Stated identically in wimi.spec and wimi_macos.spec,
# because those two files are clones with no shared helper and a change made
# in one of them is a bug that only shows on the other platform.
#
#   The two lists produce the SAME bundle here, and that is the reason for the
#   choice rather than an argument against caring. PyInstaller 6 reclassifies
#   every collected file by inspecting its contents before it acts on any of
#   them -- "Automatic binary vs. data reclassification" in
#   building/build_main.py, via bindepend.classify_binary_vs_data(), which
#   reads the PE MZ header on Windows and opens the file with macholib on
#   macOS. whisper-cli and its libraries come out BINARY whichever list they
#   were declared in, and LICENSE comes out DATA. So the declaration is not a
#   switch; it is a statement about what the files are, and it should be the
#   true one.
#
#   It stops being cosmetic in exactly one case: classification returns None
#   when it cannot answer (file missing, pefile/macholib unavailable, an
#   unexpected parse error), and then the DECLARED typecode stands. Declared
#   BINARY, a whisper-cli that failed classification still gets dependency
#   analysis, still gets its macOS load paths rewritten and re-signed, and
#   still lands in Contents/Frameworks. Declared DATA it silently would not,
#   and the result is a bundle that is wrong in a way nothing reports.
#
#   The directory is mixed and does not need splitting: the reclassification
#   pass runs before dependency analysis and before any binary processing, so
#   LICENSE is DATA again by the time anything would have tried to read it as
#   an executable. That keeps the file list where the build step owns it,
#   instead of copied into two spec files to drift.
#
#   feature/ai-capture declares its llama-server tree as datas. It is not a
#   counter-example and does not need changing: the same reclassification pass
#   lands it in the same place.
#
# #158 -- the MSVC runtime -- is a Windows-only concern and has no macOS half.
# It is recorded in wimi.spec, not repeated here, so this clone does not grow a
# paragraph about a platform it cannot reach.
#
# FROZEN PATH. One answer, and it is not the one app_data uses:
#
#     Path(sys._MEIPASS) / 'whisper' / '<platform>'
#
#   Windows onedir:  dist/WIMI/_internal/whisper/windows/whisper-cli.exe
#   macOS .app:      WIMI.app/Contents/Frameworks/whisper/macos-arm64/whisper-cli
#                    (cross-linked from Contents/Resources; the Frameworks copy
#                    is the real file, because these are BINARY entries)
#
#   Path(sys.executable).parent / '_internal' is the OTHER frozen base path in
#   this codebase (main_window.py:12-26, migrations/_helpers.py:41). It names
#   the same directory on Windows and DOES NOT EXIST inside a macOS .app,
#   where sys.executable is Contents/MacOS/WIMI. sys._MEIPASS is the one that
#   is right on both: PyInstaller points it at _internal on Windows and at
#   Contents/Frameworks in an .app (fake-modules/_pyi_rth_utils/__init__.py
#   keys on exactly that suffix).
#
#   The platform key must stay free of dots. PyInstaller rewrites any
#   directory name containing one under Contents/Frameworks to satisfy
#   codesign, and leaves a symlink behind -- so 'macos-arm64' is collected
#   verbatim and 'macos.arm64' would not have been.
#
# build_macos.sh owns the file list; it is deliberately not repeated here,
# because a second copy of it would drift. This check catches only the one
# failure a silent build would otherwise ship: the build step never ran.
WHISPER_PLATFORM = 'macos-arm64'
WHISPER_BINARY = 'whisper-cli'
whisper_src = project_root / 'vendor' / 'whisper' / WHISPER_PLATFORM
whisper_dest = 'whisper/' + WHISPER_PLATFORM
if not (whisper_src / WHISPER_BINARY).is_file():
    raise SystemExit(
        'vendor/' + whisper_dest + '/' + WHISPER_BINARY + ' is missing -- '
        'build it with ./build_macos.sh, which compiles whisper.cpp from '
        'source (Xcode Command Line Tools and CMake required)'
    )
binaries += [(str(whisper_src), whisper_dest)]

# Never UPX the vendored tree. UPX on a third-party native binary is a known
# way to produce something that will not execute, and on macOS it invalidates
# the signature as well. This is load-bearing, not decoration: the files above
# are BINARY entries, EXE, COLLECT and the BUNDLE that inherits COLLECT's
# settings all set upx=True, and PyInstaller would compress them without this.
#
# Matched against the SOURCE path by pathlib.PurePath.match -- right to left,
# '*' but no '**', case sensitivity per the OS (building/utils.py,
# process_collected_binary). So the pattern carries the two trailing
# directories on purpose: a bare '*.dylib' would also match every Qt library.
whisper_upx_exclude = [whisper_dest + '/*']

# Hidden imports for PyQt6 WebEngine and MCP server
#
# PyQt6.QtMultimedia is deliberately absent (#59). PyInstaller 6.19 ships
# hook-PyQt6.QtMultimedia.py and collects the Qt multimedia plugins itself as
# soon as anything in the analysed graph imports the module, which src/app/stt
# does. Measured by T2. Listing it here would add an entry that reads as
# load-bearing and is not, and hand-rolling a plugin-collection step beside it
# would be worse.
hiddenimports = [
    'PyQt6.QtWebEngineWidgets',
    'PyQt6.QtWebEngineCore',
    'PyQt6.QtWebChannel',
    'PyQt6.QtCore',
    'PyQt6.QtWidgets',
    'PyQt6.QtGui',
    'PyQt6.sip',
    'sqlite3',
    'json',
    'dataclasses',
    'pathlib',
    'PIL',
    'PIL.Image',
    # MCP server (embedded, activated via --mcp-server flag and SSE from Settings)
    'mcp',
    'mcp.server',
    'mcp.server.fastmcp',
    'mcp_server',
    'mcp_tools',
    'mcp_tools._paging',
    'mcp_tools.context',
    'mcp_tools._common',
    'mcp_tools.analytics',
    'mcp_tools.anki',  # #1203 Wave 2: the Anki read tools
    'mcp_tools.anki_access',  # #1203 Wave 1: how a tool reaches Anki
    'mcp_tools.assessments',
    'mcp_tools.ask_user',  # #1193 Wave 8
    'mcp_tools.progress',  # #1193 Wave 9
    'mcp_tools.bank_browser',
    'mcp_tools.assistant_memory',
    'mcp_tools.bank_page',
    'mcp_tools.pane_access',  # #1104
    'mcp_tools.dev',
    'mcp_tools.entries',
    'mcp_tools.exams',
    'mcp_tools.images',  # #1153 Wave 3
    'mcp_tools.import_format',
    'mcp_tools.loop_runs',  # #1102 Wave 3
    'mcp_tools.plans',
    'mcp_tools.profile',
    'mcp_tools.prompts',
    'mcp_tools.propose_content',
    'mcp_tools.propose_anki',  # #1203 Wave 3: the Anki change tools
    'mcp_tools.propose_anki_options',  # #1203 Wave 5: deck options, scheduling, note types
    'mcp_tools.propose_anki_notes',  # #1203 Wave 4: notes, images and media in Anki
    'mcp_tools.proposals',
    'mcp_tools.propose_plans',
    'mcp_tools.resources',
    'mcp_tools.screens',
    'mcp_tools.sessions',
    'mcp_tools.subjects',
    'mcp_tools.turn_policy',  # #1193 Wave 1
    # #1159 Wave 4 (plan risk 10): imported from inside
    # proposal_ops_content.content_operations, named here so a frozen
    # build cannot lose the level operations.
    'database.proposal_ops_levels',
    'database.proposal_ops_anki',  # #1203 Wave 3, imported inside register_builtin_ops
    'database.proposal_ops_anki_options',  # #1203 Wave 5, imported inside register_builtin_ops
    'database.proposal_ops_anki_notes',  # #1203 Wave 4, imported inside register_builtin_ops
    'app.anki.field_html',  # #1203 Wave 4, imported inside the note tools
    'app.data_folder',
    'app.data_move',
    'app.data_startup',
    'app.profile_choice',
    'anyio',
    'anyio._backends',
    'anyio._backends._asyncio',
    'pydantic',
    'pydantic_settings',
    'httpx',
    'httpx_sse',
    # The assistant panel (#984 Wave 6). Its own modules, listed like the
    # MCP tool modules above, and keyring's backends: keyring finds them
    # through entry points at run time, which PyInstaller's analysis cannot
    # follow, so each platform's backend and its helpers are named here.
    # Listing another platform's backend is harmless: a module that is not
    # installed is reported and skipped.
    'app.assistant',
    'app.assistant.client',
    'app.assistant.conversation',
    'app.assistant.engines',  # #1193 Wave 1
    'app.assistant.engines.api',
    'app.assistant.engines.base',
    'app.assistant.engines.policy',
    'app.assistant.jobs',
    'app.assistant.keystore',
    'app.assistant.loop',
    'app.assistant.loop_runs',  # #1102 Wave 1
    'app.loop_run_panel',  # #1102 Wave 3
    'app.assistant.memory',  # #1089
    'app.assistant.memory_ops',  # #1104
    'app.assistant.providers',
    'app.assistant.providers._http',
    'app.assistant.providers._images',
    'app.assistant.providers._sse',
    'app.assistant.providers.anthropic',
    'app.assistant.providers.base',
    'app.assistant.providers.errors',
    'app.assistant.providers.openai_compat',
    'app.assistant.undone',  # #1128
    'app.assistant_view',
    'app.side_slot',
    'app.browser_control',  # #1079
    'app.browser_pane_control',  # #1079
    'app.outside_activity',  # #1104
    'app.browser_pane_activity',  # #1104
    'app.bridge_domains.assistant_panel',
    'app.bridge_domains.assistant_settings',
    # #1193 Wave 5: the assistant's modules added since #984 Wave 6, so the
    # list above is every module of app.assistant (a test reads the folder
    # and both specs), and the plan engines behind them.
    'app.assistant.actions',
    'app.assistant.anki_actions',  # #1203 Wave 2
    'app.assistant.direct_changes',  # #1117
    'app.assistant.engine_install',  # #1193 Wave 2
    'app.assistant.engine_signin',  # #1193 Wave 2
    'app.assistant.engines.claude_plan',  # #1193 Wave 3
    'app.assistant.engines.claude_scripted',  # #1193 Wave 3, test-mode slot
    'app.assistant.engines.chatgpt_plan',  # #1193 Wave 4
    'app.assistant.engines.codex_scripted',  # #1193 Wave 4, test-mode slot
    'app.assistant.engines.panel_endpoint',  # #1193 Wave 4
    'app.assistant.guard',  # #1079
    'app.assistant.media_release',  # #1153
    'app.assistant.progress',  # #1193 Wave 9
    'app.assistant.questions',  # #1193 Wave 8
    'app.assistant.relations',  # #1007 Wave 2
    'app.assistant.writing_rules',
    # The Claude Agent SDK (MIT) and its one new dependency, sniffio. The
    # SDK is imported inside a function of engines.claude_plan only, so its
    # modules are named here rather than left to that one import. Its
    # PYTHON only: the wheel's claude_agent_sdk/_bundled/claude is a Claude
    # Code binary WIMI may not redistribute (plan R1, "All rights
    # reserved"). PyInstaller collects it only through a hook or this file,
    # pyinstaller-hooks-contrib 2026.7 has no hook for the package, and
    # tests/test_build_spec_engine_binaries.py fails on any spec line that
    # would collect it (collect_data_files, collect_all, a `_bundled` path)
    # and on any Claude Code or Codex program in a built folder. Do not add
    # `claude_agent_sdk.testing`: nothing imports it.
    'claude_agent_sdk',
    'claude_agent_sdk._cli_version',
    'claude_agent_sdk._errors',
    'claude_agent_sdk._version',
    'claude_agent_sdk.client',
    'claude_agent_sdk.query',
    'claude_agent_sdk.types',
    'claude_agent_sdk._internal',
    'claude_agent_sdk._internal._client_app',
    'claude_agent_sdk._internal._mcp_compat',
    'claude_agent_sdk._internal._task_compat',
    'claude_agent_sdk._internal.client',
    'claude_agent_sdk._internal.message_parser',
    'claude_agent_sdk._internal.query',
    'claude_agent_sdk._internal.sdk_mcp_bridge',
    'claude_agent_sdk._internal.session_import',
    'claude_agent_sdk._internal.session_mutations',
    'claude_agent_sdk._internal.session_resume',
    'claude_agent_sdk._internal.session_store',
    'claude_agent_sdk._internal.session_store_validation',
    'claude_agent_sdk._internal.session_summary',
    'claude_agent_sdk._internal.sessions',
    'claude_agent_sdk._internal.transcript_mirror_batcher',
    'claude_agent_sdk._internal.transport',
    'claude_agent_sdk._internal.transport.subprocess_cli',
    'sniffio',
    'keyring',
    'keyring.backend',
    'keyring.core',
    'keyring.errors',
    'keyring.backends',
    'keyring.backends.chainer',
    'keyring.backends.fail',
    'keyring.backends.null',
    'keyring.backends.Windows',
    'keyring.backends.macOS',
    'keyring.backends.macOS.api',
    'keyring.backends.SecretService',
    'keyring.backends.libsecret',
    'keyring.backends.kwallet',
    'jaraco.classes',
    'jaraco.functools',
    'jaraco.context',
    'win32ctypes',
    'win32ctypes.core',
    'win32ctypes.pywin32',
    'win32ctypes.pywin32.win32cred',
    'secretstorage',
    'jeepney',
    'uvicorn',
    'uvicorn.config',
    'uvicorn.main',
    'uvicorn.protocols',
    'uvicorn.protocols.http',
    'uvicorn.protocols.http.auto',
    'uvicorn.protocols.http.h11_impl',
    'uvicorn.protocols.websockets',
    'uvicorn.protocols.websockets.auto',
    'uvicorn.lifespan',
    'uvicorn.lifespan.on',
    'uvicorn.loops',
    'uvicorn.loops.auto',
    'uvicorn.loops.asyncio',
    'starlette',
    'starlette.applications',
    'starlette.routing',
    'starlette.responses',
    'starlette.requests',
    'starlette.middleware',
    'sse_starlette',
    'sse_starlette.sse',
    'jsonschema',
    'python_multipart',
    'typing_extensions',
    'typing_inspection',
]

a = Analysis(
    [str(src_dir / 'app' / 'main.py')],
    pathex=[str(src_dir)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=runtime_hooks,
    excludes=[
        # Exclude dev/test dependencies.
        #
        # `_pytest` IS NOT A SUBMODULE OF `pytest` (#409). The pytest
        # distribution installs two sibling top-level packages, and PyInstaller
        # matches excludes by module name -- so 'pytest' here covers `pytest`
        # and `pytest.*` and has no effect whatever on `_pytest`. This list
        # read as complete and was not: measured on Windows machine B, the
        # relations release build's PYZ carried **49 `_pytest` modules**.
        #
        # They arrive through third-party *testing* submodules the hooks
        # collect wholesale -- `torch.testing._internal.common_utils`,
        # `sympy.testing.runtests_pytest`, `networkx.utils.backends`,
        # `fsspec.conftest` -- so this bites hardest on the relations build,
        # where torch is present. Nothing in WIMI imports any of them; with
        # these excluded they become missing-module warnings and the modules
        # are simply not collected.
        #
        # Measured on Windows; the mechanism is PyInstaller's static analysis
        # and is not platform-specific, so this list and wimi.spec's must stay
        # identical. tests/test_spec_excludes_the_test_framework.py asserts
        # both, and is self-counting over whatever pytest plugins are
        # installed -- CLAUDE.md records that these two files drift.
        'pytest',
        '_pytest',
        'pytest_asyncio',
        'pytest_cov',
        'pytest_mock',
        'pytest_qt',
        'pytest_timeout',
        'coverage',
        'sphinx',
        'black',
        'flake8',
        'pylint',
        'mypy',
        'isort',
        'app_data_test',
        'app_data_test_diag',
        # The retired relation-extraction runtime (#60, #1007 Wave 3); see
        # NEVER_BUNDLED_PACKAGES above for why it is still excluded.
        *NEVER_BUNDLED_PACKAGES,
    ],
    cipher=block_cipher,
    noarchive=False,
    module_collection_mode=module_collection_mode,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='WIMI',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # macOS .app bundles must not be console apps
    disable_windowed_traceback=False,
    argv_emulation=False,
    # Apple Silicon only (#59). WIMI no longer builds for Intel Macs, and
    # 'universal2' cost roughly 2x the download to carry a slice nobody
    # runs. It also screened out every arm64-only wheel -- which is most
    # ML tooling, including what a local speech-to-text model needs.
    #
    # Stated as 'arm64' rather than None on purpose: None means "whatever
    # this build host happens to be", so building on an Intel Mac would
    # quietly produce an x86_64 app that looks fine and is not what we
    # ship. 'arm64' fails loudly there instead.
    target_arch='arm64',
    codesign_identity=None,
    entitlements_file='entitlements.plist',
    icon=str(project_root / 'assets' / 'wimi.icns'),  # WIMI the fox (scripts/build_icons.py)
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=whisper_upx_exclude,
    name=DIST_NAME,
)

app = BUNDLE(
    coll,
    name=DIST_NAME + '.app',
    icon=str(project_root / 'assets' / 'wimi.icns'),  # WIMI the fox (scripts/build_icons.py)
    bundle_identifier='com.wimi.app.test' if TEST_BUILD else 'com.wimi.app',
    # Written by PyInstaller as CFBundleShortVersionString; see
    # BUNDLE_VERSION at the top. Not in info_plist, which would override it.
    version=BUNDLE_VERSION,
    info_plist={
        'NSHighResolutionCapable': True,
        'CFBundleDisplayName': 'WIMI',
        # Qt 6.11.2's frameworks are built with minos 13.0 (#993, read off
        # QtCore's LC_BUILD_VERSION). Declaring it makes macOS 12 and older
        # refuse the app with "requires a newer version of macOS" instead
        # of letting it crash at launch with a dyld error.
        'LSMinimumSystemVersion': '13.0',
        # Required before anything in this bundle touches the microphone
        # (#59). macOS does not hand a process without this key an error
        # -- it KILLS it, so the absence would surface as an unexplained
        # crash rather than a denied permission. It costs nothing while
        # the feature does not exist yet: the string is only ever shown
        # in the system prompt, which is raised on first use.
        #
        # This is also why speech capture is Qt's and not the web page's:
        # getUserMedia would open the device from the nested
        # QtWebEngineProcess.app, whose Info.plist is Qt's, not ours.
        'NSMicrophoneUsageDescription':
            'WIMI uses the microphone only when you press record, so you '
            'can speak an explanation instead of typing it. The audio is '
            'transcribed on this Mac and never leaves it.',
        # Asked once, on a first launch, and only when no data is found in
        # the new place or beside the app (#1259 Wave 0).
        'NSDownloadsFolderUsageDescription':
            'WIMI is looking for work you did in an older copy of WIMI, so '
            'it can bring it along.',
    },
)
