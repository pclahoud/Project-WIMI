"""The plan engines' programs: download and detection (#1193 Wave 2).

Fake engine programs only: small shell scripts that answer ``--version`` the
way Claude Code and Codex do, on a temporary ``PATH``, with a fake home.
Downloads come from ``file://`` fixtures. Nothing here reaches the network or
the student's own ``~/.claude`` or ``~/.codex``.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import sys
import tarfile
import threading
from pathlib import Path

import pytest

from app.assistant import engine_install as ei

ROOT = Path(__file__).resolve().parents[2]
PLAN = ROOT / "docs" / "planning" / "ASSISTANT_SUBSCRIPTION_ENGINES_PLAN.md"

posix_only = pytest.mark.skipif(sys.platform.startswith("win"),
                                reason="fake engines are shell scripts")


def _fake_program(folder: Path, name: str, version_line: str, *, record_env: bool = False) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    body = "#!/bin/sh\n"
    if record_env:
        body += 'printf "%s|%s" "$CODEX_HOME" "$CLAUDE_CONFIG_DIR" > "$0.env"\n'
    body += f'echo "{version_line}"\n'
    path.write_text(body)
    path.chmod(0o755)
    return path


# -- pins ---------------------------------------------------------------------


def test_the_shipped_pins_are_the_ones_wave_0_recorded():
    plan = PLAN.read_text(encoding="utf-8")
    for (engine, platform), pin in ei.PINS.items():
        for item in pin.files:
            if platform == "linux-x64":
                continue  # Linux Claude is from Anthropic's manifest; see module doc
            assert item.sha256 in plan, (engine, platform, item.path)
            assert f"{item.size:,}" in plan, (engine, platform, item.path)


def test_codex_ships_its_code_mode_host_with_it():
    for platform in ("win32-x64", "darwin-arm64"):
        names = [item.path for item in ei.PINS[(ei.CODEX, platform)].files]
        assert any("codex-code-mode-host" in name for name in names), platform


def test_every_pin_downloads_from_its_makers_own_distribution():
    for pin in ei.PINS.values():
        if pin.engine == ei.CLAUDE:
            assert pin.url.startswith(ei.CLAUDE_RELEASES)
        else:
            assert pin.url.startswith("https://registry.npmjs.org/@openai/codex/")
            assert pin.archive_integrity.startswith("sha512-")


def test_platform_keys():
    assert ei.platform_key("win32", "AMD64") == "win32-x64"
    assert ei.platform_key("darwin", "arm64") == "darwin-arm64"
    assert ei.platform_key("linux", "x86_64") == "linux-x64"
    assert ei.platform_key("darwin", "x86_64") is None
    assert ei.pin_for(ei.CODEX, "linux-x64") is None


# -- versions -------------------------------------------------------------------


def test_versions_are_read_as_each_engine_prints_them():
    assert ei.parse_version(ei.CLAUDE, "2.1.337 (Claude Code)\n") == (2, 1, 337)
    assert ei.parse_version(ei.CODEX, "codex-cli 0.174.0\n") == (0, 174, 0)
    assert ei.parse_version(ei.CLAUDE, "codex-cli 0.174.0") is None
    assert ei.parse_version(ei.CODEX, "2.1.337 (Claude Code)") is None


def test_the_supported_range_is_a_span_around_the_pin():
    assert ei.version_supported(ei.CLAUDE, (2, 1, 337))
    assert ei.version_supported(ei.CLAUDE, (2, 1, 345))
    assert not ei.version_supported(ei.CLAUDE, (2, 1, 300))
    assert not ei.version_supported(ei.CLAUDE, (2, 2, 0))
    assert ei.version_supported(ei.CODEX, (0, 177, 1))
    assert not ei.version_supported(ei.CODEX, (0, 173, 9))
    for engine in ei.ENGINES:
        pinned = tuple(int(p) for p in ei.pin_for(engine, "darwin-arm64").version.split("."))
        assert ei.version_supported(engine, pinned)


# -- (c) detection ------------------------------------------------------------------


@posix_only
def test_a_fake_engine_on_path_is_found(tmp_path):
    bin_dir = tmp_path / "bin"
    _fake_program(bin_dir, "claude", "2.1.340 (Claude Code)")
    _fake_program(bin_dir, "codex", "codex-cli 0.175.0")
    for engine, version in ((ei.CLAUDE, "2.1.340"), (ei.CODEX, "0.175.0")):
        found = ei.find_installed(engine, tmp_path / "app_data", path_dirs=[str(bin_dir)],
                                  home=tmp_path / "home", env={}, windows=False, system_locations=False)
        assert len(found) == 1
        assert found[0].path == str(bin_dir / engine)
        assert found[0].version == version and found[0].supported


@posix_only
def test_a_copy_outside_the_range_is_refused_with_its_version_named(tmp_path):
    bin_dir = tmp_path / "bin"
    _fake_program(bin_dir, "claude", "2.0.5 (Claude Code)")
    found = ei.find_installed(ei.CLAUDE, tmp_path / "app_data", path_dirs=[str(bin_dir)],
                              home=tmp_path / "home", env={}, windows=False, system_locations=False)
    assert len(found) == 1 and not found[0].supported
    assert "2.0.5" in found[0].reason
    assert "download" in found[0].reason


@posix_only
def test_on_windows_a_claude_cmd_alone_is_not_taken(tmp_path):
    bin_dir = tmp_path / "bin"
    _fake_program(bin_dir, "claude.cmd", "2.1.337 (Claude Code)")
    found = ei.find_installed(ei.CLAUDE, tmp_path / "app_data", path_dirs=[str(bin_dir)],
                              home=tmp_path / "home", env={}, windows=True, system_locations=False)
    assert found == []


@posix_only
def test_nothing_found_says_so(tmp_path):
    found = ei.find_installed(ei.CODEX, tmp_path / "app_data", path_dirs=[str(tmp_path)],
                              home=tmp_path / "home", env={}, windows=False, system_locations=False)
    assert found == []


@posix_only
def test_the_usual_install_folder_is_searched(tmp_path):
    home = tmp_path / "home"
    _fake_program(home / ".local" / "bin", "claude", "2.1.337 (Claude Code)")
    found = ei.find_installed(ei.CLAUDE, tmp_path / "app_data", path_dirs=[],
                              home=home, env={}, windows=False, system_locations=False)
    assert [f.path for f in found] == [str(home / ".local" / "bin" / "claude")]


@posix_only
def test_npms_node_launcher_leads_to_the_program_beside_it(tmp_path):
    package = tmp_path / "lib" / "node_modules" / "@openai" / "codex"
    launcher = package / "bin" / "codex.js"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/usr/bin/env node\n")
    launcher.chmod(0o755)
    native = _fake_program(package / "node_modules" / "@openai" / "codex-linux-x64" / "vendor"
                           / "x86_64-unknown-linux-musl" / "bin", "codex", "codex-cli 0.174.0")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "codex").symlink_to(launcher)
    found = ei.find_installed(ei.CODEX, tmp_path / "app_data", path_dirs=[str(bin_dir)],
                              home=tmp_path / "home", env={}, windows=False,
                              platform="linux-x64", system_locations=False)
    assert [f.path for f in found] == [str(native)]


@posix_only
def test_the_version_check_sets_wimis_own_folders_even_for_version(tmp_path):
    """Codex writes ~/.codex unless CODEX_HOME is set, even for --version
    (Wave 0, macOS item 1); the student's own value never reaches it."""
    program = _fake_program(tmp_path / "bin", "codex", "codex-cli 0.174.0", record_env=True)
    app_data = tmp_path / "app_data"
    version = ei.read_version(ei.CODEX, program, app_data,
                              base_env={"PATH": os.environ.get("PATH", ""),
                                        "CODEX_HOME": str(tmp_path / "student" / ".codex")})
    assert version == (0, 174, 0)
    codex_home, claude_dir = (tmp_path / "bin" / "codex.env").read_text().split("|")
    assert codex_home == str(ei.engines_root(app_data) / "version_check" / "codex")
    assert claude_dir == ""
    assert not (tmp_path / "student").exists()


@posix_only
def test_wimis_own_download_is_never_listed_as_the_students(tmp_path):
    app_data = tmp_path / "app_data"
    own = ei.engines_root(app_data) / "claude" / "2.1.337"
    _fake_program(own, "claude", "2.1.337 (Claude Code)")
    found = ei.find_installed(ei.CLAUDE, app_data, path_dirs=[str(own)],
                              home=tmp_path / "home", env={}, windows=False, system_locations=False)
    assert found == []


# -- (a) the download -----------------------------------------------------------------


def _binary_pin(payload: bytes, *, sha: str = None) -> ei.EnginePin:
    return ei.EnginePin(
        engine=ei.CLAUDE, version="9.9.9", platform="test", url="unused", kind="binary",
        program="claude", files=(ei.PinnedFile("claude", sha or hashlib.sha256(payload).hexdigest(),
                                               len(payload)),),
        installed_bytes=len(payload))


def _tgz(members) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data, kind in members:
            info = tarfile.TarInfo(name)
            if kind == "file":
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            elif kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = data
                tar.addfile(info)
    return buffer.getvalue()


def _integrity(blob: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(blob).digest()).decode()


def _npm_pin(blob: bytes, files) -> ei.EnginePin:
    return ei.EnginePin(
        engine=ei.CODEX, version="9.9.9", platform="test", url="unused", kind="npm_tgz",
        program="bin/codex",
        files=tuple(ei.PinnedFile(p, hashlib.sha256(d).hexdigest(), len(d)) for p, d in files),
        installed_bytes=sum(len(d) for _, d in files), archive_integrity=_integrity(blob),
        archive_root="package/vendor/t/")


def _leftovers(app_data: Path, pin: ei.EnginePin):
    folder = ei.engines_root(app_data) / pin.engine
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def test_a_verified_download_is_installed(tmp_path):
    payload = b"#!/bin/sh\necho fake\n"
    source = tmp_path / "claude-src"
    source.write_bytes(payload)
    pin = _binary_pin(payload)
    seen = []
    program = ei.download_engine(tmp_path / "app_data", ei.CLAUDE, pin=pin,
                                 url=source.as_uri(), progress=lambda d, t: seen.append(d))
    assert program == ei.engines_root(tmp_path / "app_data") / "claude" / "9.9.9" / "claude"
    assert program.read_bytes() == payload
    if not sys.platform.startswith("win"):
        assert os.access(program, os.X_OK)
    assert seen[-1] == len(payload)
    assert _leftovers(tmp_path / "app_data", pin) == ["9.9.9"]


def test_a_download_with_a_wrong_hash_is_refused_and_deleted(tmp_path):
    payload = b"not the engine"
    source = tmp_path / "claude-src"
    source.write_bytes(payload)
    pin = _binary_pin(payload, sha="0" * 64)
    with pytest.raises(ei.EngineInstallError) as exc:
        ei.download_engine(tmp_path / "app_data", ei.CLAUDE, pin=pin, url=source.as_uri())
    assert exc.value.code == "verify_failed"
    assert "deleted" in str(exc.value)
    assert _leftovers(tmp_path / "app_data", pin) == []


def test_a_cancelled_download_leaves_nothing(tmp_path):
    source = tmp_path / "claude-src"
    source.write_bytes(b"x" * 10)
    cancel = threading.Event()
    cancel.set()
    pin = _binary_pin(b"x" * 10)
    with pytest.raises(ei.EngineInstallError) as exc:
        ei.download_engine(tmp_path / "app_data", ei.CLAUDE, pin=pin, url=source.as_uri(),
                           cancel=cancel)
    assert exc.value.code == "cancelled"
    assert _leftovers(tmp_path / "app_data", pin) == []


def test_an_unreachable_download_says_what_to_check(tmp_path):
    pin = _binary_pin(b"x")
    with pytest.raises(ei.EngineInstallError) as exc:
        ei.download_engine(tmp_path / "app_data", ei.CLAUDE, pin=pin,
                           url=(tmp_path / "missing").as_uri())
    assert exc.value.code == "download_failed"
    assert "internet connection" in str(exc.value)


def test_an_npm_archive_is_checked_unpacked_and_each_program_verified(tmp_path):
    files = [("bin/codex", b"codex program"), ("bin/codex-code-mode-host", b"host")]
    blob = _tgz([("package/package.json", b"{}", "file"),
                 ("package/vendor/t/bin/codex", files[0][1], "file"),
                 ("package/vendor/t/bin/codex-code-mode-host", files[1][1], "file")])
    source = tmp_path / "codex.tgz"
    source.write_bytes(blob)
    pin = _npm_pin(blob, files)
    program = ei.download_engine(tmp_path / "app_data", ei.CODEX, pin=pin, url=source.as_uri())
    folder = program.parent.parent
    assert program.read_bytes() == b"codex program"
    assert sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()) \
        == ["bin/codex", "bin/codex-code-mode-host"]


def test_an_npm_archive_with_the_wrong_integrity_is_refused(tmp_path):
    files = [("bin/codex", b"codex program")]
    blob = _tgz([("package/vendor/t/bin/codex", files[0][1], "file")])
    source = tmp_path / "codex.tgz"
    source.write_bytes(blob)
    pin = _npm_pin(b"another archive", files)
    with pytest.raises(ei.EngineInstallError) as exc:
        ei.download_engine(tmp_path / "app_data", ei.CODEX, pin=pin, url=source.as_uri())
    assert exc.value.code == "verify_failed"
    assert _leftovers(tmp_path / "app_data", pin) == []


@pytest.mark.parametrize("member", [
    ("package/vendor/t/../../../escape", b"x", "file"),
    ("package/vendor/t/bin/link", "/etc/passwd", "symlink"),
])
def test_an_archive_that_reaches_outside_or_holds_a_link_is_refused(tmp_path, member):
    files = [("bin/codex", b"codex program")]
    blob = _tgz([("package/vendor/t/bin/codex", files[0][1], "file"), member])
    source = tmp_path / "codex.tgz"
    source.write_bytes(blob)
    pin = _npm_pin(blob, files)
    with pytest.raises(ei.EngineInstallError) as exc:
        ei.download_engine(tmp_path / "app_data", ei.CODEX, pin=pin, url=source.as_uri())
    assert exc.value.code == "verify_failed"
    assert not (tmp_path / "escape").exists()
    assert _leftovers(tmp_path / "app_data", pin) == []


def test_no_pinned_download_says_to_install_it_yourself(tmp_path):
    with pytest.raises(ei.EngineInstallError) as exc:
        ei.download_engine(tmp_path, ei.CODEX, platform="linux-x64")
    assert exc.value.code == "no_download"
    assert "Use the one on this computer" in str(exc.value)


# -- which program a computer uses --------------------------------------------------------


def test_choices_round_trip_and_junk_reads_as_none():
    assert ei.decode_choice(ei.encode_choice("download")) == {"source": "download", "path": None}
    assert ei.decode_choice(ei.encode_choice("installed", "/x/claude")) == {
        "source": "installed", "path": "/x/claude"}
    for junk in (None, "", "{", "[]", '{"source": "elsewhere"}', '{"source": "installed"}'):
        assert ei.decode_choice(junk) is None
    with pytest.raises(ValueError):
        ei.encode_choice("installed")


def test_nothing_downloaded_and_nothing_chosen_is_not_installed(tmp_path):
    status = ei.resolve_program(tmp_path, ei.CLAUDE, None, platform="darwin-arm64")
    assert status.code == "not_installed"


def test_a_whole_download_is_used_when_nothing_else_is_chosen(tmp_path):
    pin = ei.PINS[(ei.CLAUDE, "darwin-arm64")]
    target = ei.program_dir(tmp_path, pin) / "claude"
    target.parent.mkdir(parents=True)
    with open(target, "wb") as handle:
        handle.truncate(pin.files[0].size)
    status = ei.resolve_program(tmp_path, ei.CLAUDE, None, platform="darwin-arm64")
    assert status.ok and status.source == "download" and status.version == "2.1.337"
    with open(target, "wb") as handle:
        handle.truncate(10)  # a partial file is not an install
    assert ei.resolve_program(tmp_path, ei.CLAUDE, None, platform="darwin-arm64").code \
        == "not_installed"


@posix_only
def test_an_installed_copy_is_checked_each_time_its_file_changes(tmp_path):
    program = _fake_program(tmp_path / "bin", "codex", "codex-cli 0.174.0")
    choice = {"source": "installed", "path": str(program)}
    assert ei.resolve_program(tmp_path / "app_data", ei.CODEX, choice).ok
    # It updates itself past the range.
    program.write_text('#!/bin/sh\necho "codex-cli 0.190.0"\n# a newer build\n')
    status = ei.resolve_program(tmp_path / "app_data", ei.CODEX, choice)
    assert status.code == "version_unsupported" and status.version == "0.190.0"
    program.unlink()
    assert ei.resolve_program(tmp_path / "app_data", ei.CODEX, choice).code == "not_installed"


def test_the_module_imports_neither_qt_nor_database():
    source = Path(ei.__file__).read_text(encoding="utf-8")
    assert "PyQt6" not in source
    assert "from database" not in source and "import database" not in source
