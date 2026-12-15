"""A frozen WIMI carries the plan engines' Python and none of their programs
(#1193 Wave 5, plan *Frozen builds and licences*).

The Claude Agent SDK's wheel carries ``claude_agent_sdk/_bundled/claude``, a
Claude Code binary of about 428 MB whose notice reads "(c) Anthropic PBC. All
rights reserved." Nothing found grants WIMI the right to redistribute it, so
it must never reach ``dist/`` (plan R1). Codex is not bundled either (Q1).
PyInstaller does not collect the first today: pyinstaller-hooks-contrib
2026.7 has no hook for the package, and a data file is collected only by a
hook or the spec. That is a default; this file makes it a test, because one
``collect_data_files('claude_agent_sdk')`` line, added for any reason, would
silently ship it.

Three instruments, because each sees something the others cannot:

* **the spec's source** (AST): a planted ``collect_*`` call on the SDK or a
  ``_bundled`` path, which on a machine without the SDK installed collects
  nothing and so passes any check of what the spec produced;
* **the executed spec** (PyInstaller's globals stubbed, as
  ``test_build_spec_whisper_tree.py`` does): every ``datas``/``binaries``
  entry the spec hands to ``Analysis``, however it was computed;
* **a built folder**, when ``WIMI_TEST_BINARY`` or ``WIMI_RELEASE_BINARY``
  names one: what PyInstaller actually put there, hooks included. Skipped
  otherwise, and the skip says so.

Also here: every module of ``app.assistant`` is a hidden import of both specs
(the ``mcp_tools`` rule in ``tests/app/test_mcp_server_wave2.py``, one package
over), the SDK's modules are, and pywinpty and its runtime are on the Windows
spec only.
"""
from __future__ import annotations

import ast
import importlib
import os
import sys
from pathlib import Path

import pytest

from tests.test_build_spec_whisper_tree import spec_env  # noqa: F401 - fixture

REPO = Path(__file__).resolve().parent.parent
WINDOWS_SPEC = REPO / "wimi.spec"
MACOS_SPEC = REPO / "wimi_macos.spec"
SPECS = [pytest.param(WINDOWS_SPEC, "windows", "whisper-cli.exe", id="windows"),
         pytest.param(MACOS_SPEC, "macos-arm64", "whisper-cli", id="macos")]

#: The programs WIMI must never carry: Claude Code and Codex, by the names
#: their own distributions give them on each system.
ENGINE_PROGRAM_NAMES = frozenset({"claude", "claude.exe", "codex", "codex.exe"})

#: PyInstaller's helpers that collect a package's files wholesale.
COLLECTING_HELPERS = frozenset({
    "collect_data_files", "collect_all", "collect_dynamic_libs",
    "copy_metadata", "collect_submodules", "collect_entry_point",
})

#: pywinpty's runtime, which the Windows spec collects by name.
WINPTY_RUNTIME = ("conpty.dll", "OpenConsole.exe", "winpty.dll", "winpty-agent.exe")


def engine_paths(paths) -> list[str]:
    """Every path in *paths* that is, or is inside, an engine program.

    A path names the SDK's bundled engine when ``_bundled`` follows
    ``claude_agent_sdk`` among its parts (or is the destination's first
    part, which is what a spec entry bound for ``claude_agent_sdk/_bundled``
    looks like once split), and names an engine program by its file name,
    ``codex-<platform>`` included."""
    found = []
    for raw in paths:
        text = str(raw).replace("\\", "/")
        parts = [p for p in text.split("/") if p]
        lowered = [p.lower() for p in parts]
        name = lowered[-1] if lowered else ""
        bundled = "_bundled" in lowered and (
            "claude_agent_sdk" in lowered[:lowered.index("_bundled")]
            or lowered.index("_bundled") == 0)
        if (bundled or name in ENGINE_PROGRAM_NAMES
                or (name.startswith("codex-") and "." not in name.removeprefix("codex-"))
                or (name.startswith("codex-") and name.endswith(".exe"))):
            found.append(text)
    return found


def _spec_entries(calls) -> list[str]:
    (_, kwargs), = calls["Analysis"]
    out = []
    for key in ("datas", "binaries"):
        for entry in kwargs[key]:
            out.extend(str(part) for part in entry[:2])
    return out


def _hiddenimports(calls) -> list[str]:
    (_, kwargs), = calls["Analysis"]
    return list(kwargs["hiddenimports"])


# -- the instrument's own control -----------------------------------------

def test_the_checker_names_the_engine_and_nothing_else():
    """Without this the checks below could pass by flagging nothing."""
    planted = [
        "/v/site-packages/claude_agent_sdk/_bundled/claude",
        "C:\\v\\Lib\\site-packages\\claude_agent_sdk\\_bundled\\claude.exe",
        "claude_agent_sdk/_bundled",
        "_bundled",
        "dist/WIMI/_internal/claude.exe",
        "dist/WIMI/_internal/codex",
        "dist/WIMI/_internal/codex-x86_64-pc-windows-msvc.exe",
        "dist/WIMI/_internal/codex-aarch64-apple-darwin",
    ]
    assert engine_paths(planted) == [p.replace("\\", "/") for p in planted]
    innocent = [
        "/v/site-packages/claude_agent_sdk/_internal/transport/subprocess_cli.py",
        "dist/WIMI/_internal/winpty/winpty-agent.exe",
        "dist/WIMI/_internal/winpty/OpenConsole.exe",
        "dist/WIMI/_internal/app/assistant/engines/claude_plan.pyc",
        "dist/WIMI/_internal/whisper/windows/whisper-cli.exe",
        "src/web/js/codex_notes.js",
    ]
    assert engine_paths(innocent) == []


# -- the spec's source ------------------------------------------------------

def _source_findings(text: str) -> list[str]:
    findings = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "_bundled" in node.value:
                findings.append(f"a string naming _bundled: {node.value!r}")
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else (
                func.attr if isinstance(func, ast.Attribute) else "")
            if name in COLLECTING_HELPERS and node.args:
                first = node.args[0]
                if (isinstance(first, ast.Constant) and isinstance(first.value, str)
                        and first.value.split(".")[0] == "claude_agent_sdk"):
                    findings.append(f"{name}({first.value!r})")
    return findings


@pytest.mark.parametrize("spec", [WINDOWS_SPEC, MACOS_SPEC], ids=lambda p: p.name)
def test_no_spec_line_would_collect_the_engine(spec):
    findings = _source_findings(spec.read_text(encoding="utf-8"))
    assert not findings, (
        f"{spec.name} would collect the Claude Agent SDK's bundled Claude Code "
        f"binary, which WIMI may not redistribute (#1193 plan R1): {findings}")


def test_the_source_check_catches_a_planted_line():
    """Its control: the two shapes the plan names, as a spec would write them."""
    assert _source_findings("datas += collect_data_files('claude_agent_sdk')\n")
    assert _source_findings("d, b, h = collect_all('claude_agent_sdk')\n")
    assert _source_findings("x = hooks.collect_data_files('claude_agent_sdk._bundled')\n")
    assert _source_findings("binaries += [(sdk_dir + '/_bundled/claude', 'x')]\n")
    assert not _source_findings("datas += collect_data_files('katex')\n")


# -- the executed spec -----------------------------------------------------

@pytest.mark.parametrize("spec_path, platform, binary", SPECS)
def test_the_executed_spec_hands_analysis_no_engine(spec_env, spec_path, platform, binary):  # noqa: F811
    (namespace, calls), _ = spec_env(spec_path, platform, binary)
    entries = _spec_entries(calls)
    assert entries, "no datas/binaries read; the stub is broken"
    assert not engine_paths(entries), engine_paths(entries)
    assert not [m for m in _hiddenimports(calls) if "_bundled" in m]


# -- hidden imports ----------------------------------------------------------

def _assistant_modules() -> list[str]:
    root = REPO / "src"
    out = []
    for path in sorted((root / "app" / "assistant").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        dotted = ".".join(path.relative_to(root).with_suffix("").parts)
        out.append(dotted.removesuffix(".__init__"))
    return out


@pytest.mark.parametrize("spec", [WINDOWS_SPEC, MACOS_SPEC], ids=lambda p: p.name)
def test_every_assistant_module_is_a_hidden_import(spec):
    """The engines are imported inside functions and the SDK only by
    ``engines.claude_plan``; the specs name every module of the package, as
    they name every ``mcp_tools`` module, so nothing rests on one import."""
    modules = _assistant_modules()
    assert "app.assistant.engines.claude_plan" in modules, "the folder read is broken"
    text = spec.read_text(encoding="utf-8")
    missing = [m for m in modules if f"'{m}'" not in text]
    assert not missing, f"{spec.name} is missing hidden imports: {missing}"


@pytest.mark.parametrize("spec_path, platform, binary", SPECS)
def test_the_sdk_and_sniffio_are_hidden_imports(spec_env, spec_path, platform, binary):  # noqa: F811
    (_, calls), _ = spec_env(spec_path, platform, binary)
    hidden = set(_hiddenimports(calls))
    assert {"claude_agent_sdk", "claude_agent_sdk._internal.transport.subprocess_cli",
            "claude_agent_sdk.types", "sniffio"} <= hidden
    assert "claude_agent_sdk.testing" not in hidden


def test_every_installed_sdk_module_is_named():
    """Against the installed SDK, when it is installed: a version bump that
    adds a module shows up here rather than as a missing import in a frozen
    build. ``testing`` is left out on purpose (nothing imports it)."""
    try:
        sdk = importlib.import_module("claude_agent_sdk")
    except ImportError:
        pytest.skip("claude-agent-sdk is not installed in this environment, so "
                    "its module list cannot be read (pip install -r requirements-prod.txt)")
    root = Path(sdk.__file__).parent
    modules = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root.parent).with_suffix("")
        dotted = ".".join(rel.parts).removesuffix(".__init__")
        if ".testing" in dotted or "_bundled" in dotted:
            continue
        modules.append(dotted)
    assert "claude_agent_sdk._internal.transport.subprocess_cli" in modules
    for spec in (WINDOWS_SPEC, MACOS_SPEC):
        text = spec.read_text(encoding="utf-8")
        missing = [m for m in modules if f"'{m}'" not in text]
        assert not missing, f"{spec.name} is missing SDK modules: {missing}"


# -- pywinpty, Windows only ---------------------------------------------------

@pytest.fixture
def fake_winpty(tmp_path, monkeypatch):
    """A stand-in ``winpty`` package with the four runtime files, importable
    for the length of one test, so the Windows spec's block can be read off
    Windows."""
    site = tmp_path / "fake-site"
    pkg = site / "winpty"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    for name in WINPTY_RUNTIME:
        (pkg / name).write_bytes(b"not really a binary")
    monkeypatch.syspath_prepend(str(site))
    sys.modules.pop("winpty", None)
    importlib.invalidate_caches()
    yield pkg
    sys.modules.pop("winpty", None)


def test_the_windows_spec_collects_pywinpty_and_its_runtime(spec_env, fake_winpty):  # noqa: F811
    (namespace, calls), _ = spec_env(WINDOWS_SPEC, "windows", "whisper-cli.exe")
    (_, kwargs), = calls["Analysis"]
    for name in WINPTY_RUNTIME:
        assert (str(fake_winpty / name), "winpty") in kwargs["binaries"], name
        assert f"winpty/{name}" in namespace["whisper_upx_exclude"], name
    assert {"winpty", "winpty._winpty", "winpty.ptyprocess"} <= set(kwargs["hiddenimports"])
    assert not engine_paths(_spec_entries(calls))


def test_the_macos_spec_carries_no_pywinpty(spec_env, fake_winpty):  # noqa: F811
    (_, calls), _ = spec_env(MACOS_SPEC, "macos-arm64", "whisper-cli")
    assert not [m for m in _hiddenimports(calls) if m.split(".")[0] == "winpty"]
    assert not [e for e in _spec_entries(calls) if "winpty" in e]


def test_the_windows_spec_reads_without_pywinpty_off_windows(spec_env):  # noqa: F811
    """Off Windows the spec is only ever read; without pywinpty it collects
    none of its files rather than failing every other spec test."""
    if sys.platform == "win32":
        pytest.skip("on Windows a missing pywinpty fails the spec, by design")
    (_, calls), _ = spec_env(WINDOWS_SPEC, "windows", "whisper-cli.exe")
    assert not [e for e in _spec_entries(calls) if "/winpty" in e.replace("\\", "/")]


# -- a built folder ---------------------------------------------------------

def _built_folders() -> list[tuple[str, Path]]:
    out = []
    for var in ("WIMI_TEST_BINARY", "WIMI_RELEASE_BINARY"):
        value = os.environ.get(var, "").strip()
        if not value:
            continue
        path = Path(value)
        folder = path if path.is_dir() else path.parent
        for ancestor in (folder, *folder.parents):
            if ancestor.suffix == ".app":
                folder = ancestor.parent
                break
        out.append((var, folder))
    return out


@pytest.mark.skipif(not _built_folders(),
                    reason="Set WIMI_TEST_BINARY or WIMI_RELEASE_BINARY to a built "
                           "WIMI to check that no engine program reached it.")
def test_a_built_folder_holds_no_engine_program():
    for var, folder in _built_folders():
        assert folder.is_dir(), f"{var} names {folder}, which is not a folder"
        walked = []
        for dirpath, dirnames, filenames in os.walk(folder):
            walked.extend(os.path.join(dirpath, n) for n in dirnames + filenames)
        assert len(walked) > 10, f"{var}: {folder} holds almost nothing; wrong folder?"
        found = engine_paths(walked)
        assert not found, (
            f"the build at {folder} ({var}) carries an engine program WIMI may "
            f"not redistribute (#1193 plan R1, Q1): {found[:10]}")
