# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec file for WIMI
Build with: pyinstaller wimi.spec
"""

import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

block_cipher = None

# Project paths
project_root = Path(SPECPATH)
src_dir = project_root / 'src'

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
# The vendored whisper.cpp CLI and its shared libraries (#59), fetched into
# vendor/whisper/windows/ by scripts/fetch_whisper.py, which build_windows.bat
# runs before PyInstaller. Model weights are deliberately NOT here: owner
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
#   macOS. whisper-cli and the twelve libraries come out BINARY whichever list
#   they were declared in, and LICENSE and fetch_manifest.json come out DATA.
#   So the declaration is not a switch; it is a statement about what the files
#   are, and it should be the true one.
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
#   LICENSE and fetch_manifest.json are DATA again by the time anything would
#   have tried to read them as executables. That keeps the file list in the
#   fetcher, which owns it, instead of copied into two spec files to drift.
#
#   feature/ai-capture declares its llama-server tree as datas. It is not a
#   counter-example and does not need changing: the same reclassification pass
#   lands it in the same place.
#
# #158 -- the MSVC runtime. Because these DLLs are analysed as binaries,
# PyInstaller WILL read their import tables, and its _win_includes list
# (depend/dylib.py) explicitly permits collecting vcomp140.dll, msvcp140.dll,
# vcruntime140.dll and vcruntime140_1.dll off the build host. That is not a
# fix and must not be recorded as one: a discovered dependency is collected to
# the bundle's TOP LEVEL, while Windows resolves a subprocess's imports from
# the directory holding whisper-cli.exe. T18 measures whether the files arrive
# and where. Nothing here decides whether to redistribute them.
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
# The fetcher owns the file list; it is deliberately not repeated here, because
# a second copy of it would drift. This check catches only the one failure a
# silent build would otherwise ship: the fetch step never ran.
WHISPER_PLATFORM = 'windows'
WHISPER_BINARY = 'whisper-cli.exe'
whisper_src = project_root / 'vendor' / 'whisper' / WHISPER_PLATFORM
whisper_dest = 'whisper/' + WHISPER_PLATFORM
if not (whisper_src / WHISPER_BINARY).is_file():
    raise SystemExit(
        'vendor/' + whisper_dest + '/' + WHISPER_BINARY + ' is missing -- run: '
        'python scripts/fetch_whisper.py --platform windows '
        '(build_windows.bat does this for you)'
    )
binaries += [(str(whisper_src), whisper_dest)]

# #158 -- the MSVC runtime, PUT BESIDE whisper-cli.exe rather than left where
# PyInstaller happens to collect it.
#
# The note above explains why arriving in the bundle is not enough. This is
# the fix, and it is the one thing here that was verified on a machine
# without the Visual C++ redistributable (Windows Sandbox, 2026-09-24):
#
#   with only the 15 vendored files, whisper-cli.exe --version
#     exit code -1073741515 (0xC0000135, STATUS_DLL_NOT_FOUND)
#     stdout 0 bytes, stderr 0 bytes
#
#   with these four DLLs copied in beside it, nothing else changed
#     exit 0, "whisper.cpp version: 1.9.4"
#
# Both streams empty because the loader refuses the image before main() --
# there is nowhere for a message to come from. A student would see
# "whisper-cli exited -1073741515:" and nothing after the colon.
#
# All four are needed, established by dumpbin on all 13 vendored PE files:
# ggml-base.dll and the nine ggml-cpu-*.dll import VCOMP140 (OpenMP), and
# whisper-cli.exe itself imports the other three. None ships in whisper.cpp's
# release zip.
#
# Sourced from System32 because that is where the redistributable puts them
# and a build host that lacks them could not run the engine it is bundling.
# Missing is a hard failure: shipping the bundle without them is #158, and a
# warning here would be read on a developer machine where it does not matter
# and ignored on the one where it does.
MSVC_RUNTIME_DLLS = (
    'vcomp140.dll',       # OpenMP -- ggml-base + every ggml-cpu-* variant
    'msvcp140.dll',       # C++ standard library -- whisper-cli.exe
    'vcruntime140.dll',
    'vcruntime140_1.dll',
)
_system32 = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32'
_missing_runtime = [n for n in MSVC_RUNTIME_DLLS if not (_system32 / n).is_file()]
if _missing_runtime:
    raise SystemExit(
        'Cannot bundle the MSVC runtime beside whisper-cli.exe (#158): '
        + ', '.join(_missing_runtime) + ' not found in ' + str(_system32)
        + '.\nInstall the Microsoft Visual C++ 2015-2022 Redistributable (x64) '
        'on this build machine. Without these four DLLs sitting next to '
        'whisper-cli.exe, speech-to-text fails at image load on any machine '
        'that does not already have the redistributable -- silently, with '
        'both output streams empty.'
    )
binaries += [(str(_system32 / name), whisper_dest) for name in MSVC_RUNTIME_DLLS]

# Never UPX the vendored tree. UPX on a third-party native binary is a known
# way to produce something that will not execute, and on macOS it invalidates
# the signature as well. This is load-bearing, not decoration: the files above
# are BINARY entries, both EXE and COLLECT here set upx=True, and PyInstaller
# would compress them without this.
#
# Matched against the SOURCE path by pathlib.PurePath.match -- right to left,
# '*' but no '**', case sensitivity per the OS (building/utils.py,
# process_collected_binary). So the pattern carries the two trailing
# directories on purpose: a bare '*.dll' would also match every Qt DLL.
whisper_upx_exclude = [whisper_dest + '/*']

# The MSVC runtime DLLs need excluding BY NAME, not by the pattern above.
# That pattern is matched against the SOURCE path, and these are sourced from
# System32 -- 'whisper/windows/*' does not match 'C:/Windows/System32/
# vcomp140.dll', so without this they would be the only files in that
# directory that PyInstaller compresses.
#
# PyInstaller would probably skip them anyway: process_collected_binary
# disables UPX for any binary with Control Flow Guard, which Microsoft's
# runtime has. Probably is not a guarantee, it depends on a detection that
# could change, and the failure it protects against is the same silent
# image-load refusal as #158 itself. A bare filename is a valid pattern here
# because matching runs right to left, and it also catches the copy
# PyInstaller collects to the bundle root.
whisper_upx_exclude += list(MSVC_RUNTIME_DLLS)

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
    # pywinpty (MIT), Windows only: the guided sign-in runs `claude
    # setup-token` under ConPTY (#1193 Wave 2). Imported inside a function
    # of app.assistant.engine_signin. Its runtime files are collected below.
    'winpty',
    'winpty._winpty',
    'winpty.enums',
    'winpty.ptyprocess',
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

# pywinpty's runtime (#1193 Wave 5), Windows only. `winpty/_winpty.pyd`
# imports conpty.dll and winpty.dll (read off its import table), so
# PyInstaller would find those two itself; conpty.dll starts OpenConsole.exe
# and winpty.dll starts winpty-agent.exe at run time, which no analysis can
# see and pyinstaller-hooks-contrib 2026.7 has no hook for. So all four are
# collected here, into winpty/ beside the extension, the layout the wheel
# installs and the one the sign-in was measured with in a checkout.
# conpty.dll and OpenConsole.exe are Windows Terminal's (Microsoft); winpty.dll
# and winpty-agent.exe are winpty's. Their notices are an open licence
# question on #1193 Wave 5, recorded on the PR.
#
# A missing pywinpty fails a Windows build (check_build_env.py refuses it
# first). Anywhere else this spec is only ever READ, by tests, and the block
# collects nothing unless a stand-in `winpty` package is importable.
import importlib.util as _importlib_util
WINPTY_RUNTIME_FILES = ('conpty.dll', 'OpenConsole.exe', 'winpty.dll', 'winpty-agent.exe')
_winpty_spec = _importlib_util.find_spec('winpty')
if _winpty_spec is None or not _winpty_spec.submodule_search_locations:
    if sys.platform == 'win32':
        raise SystemExit(
            'ERROR: pywinpty is not installed -- run: '
            'pip install -r requirements-prod.txt')
else:
    _winpty_dir = Path(list(_winpty_spec.submodule_search_locations)[0])
    for _winpty_name in WINPTY_RUNTIME_FILES:
        _winpty_file = _winpty_dir / _winpty_name
        if not _winpty_file.is_file():
            raise SystemExit(
                f'ERROR: pywinpty is installed without {_winpty_name} at '
                f'{_winpty_file}; the sign-in cannot start a console without it.')
        binaries.append((str(_winpty_file), 'winpty'))
# Never UPX them, for the vendored tree's reason above: these are third-party
# native programs, and two are Microsoft-signed. The pattern carries the
# package folder so it matches the source path and nothing else.
whisper_upx_exclude += ['winpty/' + _name for _name in WINPTY_RUNTIME_FILES]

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
        # tests/test_spec_excludes_the_test_framework.py is self-counting over
        # whatever pytest plugins are installed, so a plugin added to
        # requirements-test.txt without a line here goes red.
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
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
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
    # A console-subsystem binary whose console window hides itself (#142).
    #
    # The obvious fix for "a terminal opens beside the GUI" is console=False,
    # and it is the wrong one here. A windowed Windows build has no standard
    # streams of its own, so `print()` diagnostics become no-ops -- and the
    # harness reads `TEST_MODE_READY:port=N` off stdout to know WIMI is up
    # (#138). hide_console keeps the streams real and only hides the WINDOW,
    # and only when this process owns it: double-clicked from Explorer, the
    # window is hidden; launched from an existing terminal, that terminal is
    # left alone and still receives the output. Redirected stdout (the
    # harness, `> log.txt`) is unaffected either way.
    #
    # 'hide-early' hides as soon as the bootloader finds the PKG archive, so
    # the one failure that happens before that -- a missing or corrupt
    # archive, i.e. "the exe will not start at all" -- still prints where
    # somebody can read it.
    #
    # This applies to BOTH variants on purpose: a test build that differed
    # from the release build in subsystem would stop being evidence about
    # it, which is the whole point of #144's one-hook difference.
    console=True,
    hide_console='hide-early',
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(project_root / 'assets' / 'wimi.ico'),  # WIMI the fox (scripts/build_icons.py)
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
