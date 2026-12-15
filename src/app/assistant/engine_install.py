"""The plan engines' programs: download one, or find the student's own (#1193 Wave 2).

The plan (``docs/planning/ASSISTANT_SUBSCRIPTION_ENGINES_PLAN.md``, *Install,
sign-in, and where the token lives*) and the owner's answer Q1 ("Option A and
C are offered to the students"):

* **(a) WIMI downloads it**, from its maker's own distribution, pinned by
  version and sha256 per platform, into this computer's
  ``app_data/assistant_engines/<engine>/<version>/``. One copy per computer,
  used by every profile. Never in WIMI's installer (R1).
* **(c) The student's own install**, found on ``PATH`` and in each engine's
  usual install folders, accepted only when its ``--version`` is inside the
  supported range (:data:`SUPPORTED_RANGES`). WIMI never updates, moves or
  deletes it.

Which of the two a computer uses is one ``app_settings`` row per engine in
the master database (:func:`program_choice_key`), which never travels in a
``.wimi`` (#126/#129). It needs no migration.

The download keeps the whisper model's discipline (``app.stt.download``):
bytes land in a ``.part`` folder, are checked against the pinned size and
digest, and only then is the folder renamed into place, so nothing that is
not a verified engine is ever named like one. A wrong digest deletes what was
fetched.

Where the pins come from (each figure was measured, not copied from a page):

* **Claude Code 2.1.337.** Windows x64 and macOS arm64: the Wave 0 results
  (``_bundled/claude.exe`` and ``_bundled/claude``), which match Anthropic's
  own release manifest for that version byte for byte. Linux x64: that
  manifest (read 2026-12-11), whose size matches Wave 0's Linux reading of
  428 MB; Linux is a development system and is not shipped.
* **Codex 0.174.0.** The npm registry's platform packages
  (``@openai/codex@0.174.0-<platform>``): the archive is checked against the
  registry's own sha512 ``integrity`` (read 2026-12-11), and each program in
  it against the sha256 Wave 0 recorded. Linux has no pinned download: Wave 0
  recorded no Codex hash there, so a Linux developer uses their own install.

No Qt and no database: the bridge reads and writes the choice row and calls
in here.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import platform as _platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

__all__ = [
    "CLAUDE", "CODEX", "ENGINES", "ENGINE_FOR_PROVIDER", "PINS",
    "SUPPORTED_RANGES", "EngineInstallError", "EnginePin", "Found",
    "ProgramStatus", "decode_choice", "download_engine", "downloaded_program",
    "encode_choice", "engines_root", "find_installed", "parse_version",
    "pin_for", "platform_key", "program_choice_key", "read_version",
    "resolve_program", "version_supported",
]

CLAUDE = "claude"
CODEX = "codex"
ENGINES = (CLAUDE, CODEX)

#: The provider kind (``device_settings.assistant_provider``) each engine
#: serves. The kinds themselves are added in the Settings half of Wave 2.
ENGINE_FOR_PROVIDER = {"claude_plan": CLAUDE, "chatgpt_plan": CODEX}

#: What each engine is called on a page. Never a brand claim beyond the
#: program's own name.
ENGINE_LABELS = {CLAUDE: "Claude Code", CODEX: "Codex"}

#: Anthropic's own distribution, the one its native installer
#: (``claude.ai/install.sh``) reads: ``<base>/<version>/<platform>/<binary>``.
CLAUDE_RELEASES = ("https://storage.googleapis.com/"
                   "claude-code-dist-86c565f3-f756-42ad-8dfa-d59b1c096819/"
                   "claude-code-releases")

#: OpenAI's own distribution of Codex, the npm registry. Each platform's
#: program is a package of its own, ``@openai/codex@<version>-<platform>``.
CODEX_REGISTRY = "https://registry.npmjs.org/@openai/codex/-/"

#: A student's own install is accepted inside these, lowest included, highest
#: not. Installed copies update themselves within hours (Wave 0 item 7:
#: 2.1.340 to 2.1.341 in two hours on Windows; 2.1.318 to 2.1.345 kept side by
#: side on macOS; Homebrew's cask at 2.1.332 and Codex's at 0.177.1), so this
#: is a span around the pin, not the pin, and it is checked each time the
#: engine is built. The SDK pinned with Wave 3 drove 2.1.341 without error.
#: Changed only in a deliberate PR (R3).
SUPPORTED_RANGES: Dict[str, Tuple[Tuple[int, ...], Tuple[int, ...]]] = {
    CLAUDE: ((2, 1, 332), (2, 2, 0)),
    CODEX: ((0, 174, 0), (0, 178, 0)),
}

#: Longest a ``--version`` may take. A first start of a 400 MB program on a
#: cold disk is slow; a hung one must not hold Settings.
VERSION_TIMEOUT_S = 20.0

#: Per socket operation, as for the whisper model: a large file over a slow
#: line must not be killed for being large.
DOWNLOAD_TIMEOUT_S = 60.0
CHUNK_BYTES = 1 << 20
USER_AGENT = "WIMI-assistant-engines/1.0"


class EngineInstallError(Exception):
    """A sentence for the student. ``code`` is one of ``cancelled``,
    ``download_failed``, ``verify_failed``, ``no_download`` and
    ``install_failed``."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PinnedFile:
    """One program in an engine's install, relative to its version folder."""
    path: str
    sha256: str
    size: int


@dataclass(frozen=True)
class EnginePin:
    engine: str
    version: str
    platform: str
    url: str
    #: ``binary`` (one file, fetched as it is) or ``npm_tgz`` (a package
    #: archive whose ``package/vendor/<target>/`` is unpacked).
    kind: str
    #: The program to run, one of :attr:`files`.
    program: str
    files: Tuple[PinnedFile, ...]
    #: Bytes on disk once installed (for the offer's "about N MB").
    installed_bytes: int
    #: ``npm_tgz`` only: the registry's ``sha512-<base64>`` of the archive,
    #: and the folder inside it that is the install.
    archive_integrity: Optional[str] = None
    archive_root: Optional[str] = None


def _claude_pin(platform: str, binary: str, sha256: str, size: int) -> EnginePin:
    version = "2.1.337"
    return EnginePin(
        engine=CLAUDE, version=version, platform=platform,
        url=f"{CLAUDE_RELEASES}/{version}/{platform}/{binary}", kind="binary",
        program=binary, files=(PinnedFile(binary, sha256, size),),
        installed_bytes=size)


def _codex_pin(platform: str, target: str, integrity: str, installed_bytes: int,
               files: Sequence[PinnedFile], exe: str = "") -> EnginePin:
    version = "0.174.0"
    return EnginePin(
        engine=CODEX, version=version, platform=platform,
        url=f"{CODEX_REGISTRY}codex-{version}-{platform}.tgz", kind="npm_tgz",
        program=f"bin/codex{exe}", files=tuple(files),
        installed_bytes=installed_bytes, archive_integrity=integrity,
        archive_root=f"package/vendor/{target}/")


#: ``(engine, platform) -> pin``. A platform missing here has no download.
PINS: Dict[Tuple[str, str], EnginePin] = {
    (CLAUDE, "win32-x64"): _claude_pin(
        "win32-x64", "claude.exe",
        "22c67de30d21ccd540329b9c81d045f023338be79ebfbce700be8656bae44a9a",
        381_035_680),
    (CLAUDE, "darwin-arm64"): _claude_pin(
        "darwin-arm64", "claude",
        "75b51a9f6ec341865954479a8ea2096e4831222816712b51bb32ace1ee45657f",
        412_399_232),
    (CLAUDE, "linux-x64"): _claude_pin(
        "linux-x64", "claude",
        "e102f5752019657477a0f39f9c8eed2bab7bf99e6adbbe4be10f939a8990e282",
        428_306_920),
    (CODEX, "win32-x64"): _codex_pin(
        "win32-x64", "x86_64-pc-windows-msvc",
        "sha512-mtEih+wFTZwiWqY+zpuf7PIknEDUUAob5s3Cr5uRu4YeNYUZr9kJrNEZGLmYLs23gUj4Xu4kja1MpKiEr7DlEQ==",
        480_141_439,
        (PinnedFile("bin/codex.exe",
                    "943ad74573ce3d54e8d052600ce1a43e2aeeba8b9622743915ec4505c94409c4",
                    377_832_240),
         # Required: MCP calls run through it in 0.174 (Wave 0 item 4).
         PinnedFile("bin/codex-code-mode-host.exe",
                    "6d736b787fb5c873e7357ee0ec252e1cf93fc523efb2b8668e00b03a7371d148",
                    67_914_032)),
        exe=".exe"),
    (CODEX, "darwin-arm64"): _codex_pin(
        "darwin-arm64", "aarch64-apple-darwin",
        "sha512-ie0JZzv1LN9jfbD8qNHYFSFNKdcaupfzHyxlXEyIpmyImAOq3Hf5Gj0FvQybgPIj7whAbypDM7Ym8ykf2AVANA==",
        364_281_950,
        (PinnedFile("bin/codex",
                    "5a636cfee64f3f39399a37ba9808fdeb737c6d90c5534dfa90deab7b8b9126c7",
                    279_061_520),
         PinnedFile("bin/codex-code-mode-host",
                    "24a9270b23b65f641f97a07ff2c33eee455b9a3be4e5891a716f04414129c3e2",
                    59_591_312),
         PinnedFile("codex-path/rg",
                    "ec2f4783fe6e36050a8b466c997ebb2046ee2a8555c25c18a08cbdde1362df68",
                    3_849_760))),
}


# -- where things are -------------------------------------------------------


def platform_key(system: Optional[str] = None, machine: Optional[str] = None) -> Optional[str]:
    """``win32-x64``, ``darwin-arm64`` or ``linux-x64``; ``None`` elsewhere."""
    system = system or sys.platform
    machine = (machine or _platform.machine() or "").lower()
    if system.startswith("win") and machine in ("amd64", "x86_64"):
        return "win32-x64"
    if system == "darwin" and machine in ("arm64", "aarch64"):
        return "darwin-arm64"
    if system.startswith("linux") and machine in ("x86_64", "amd64"):
        return "linux-x64"
    return None


def pin_for(engine: str, platform: Optional[str] = None) -> Optional[EnginePin]:
    return PINS.get((engine, platform or platform_key() or ""))


def engines_root(app_data_dir) -> Path:
    """``app_data/assistant_engines``: device-local, never in a ``.wimi``
    (``build_profile_archive`` packs the database and media only)."""
    return Path(app_data_dir) / "assistant_engines"


def program_dir(app_data_dir, pin: EnginePin) -> Path:
    return engines_root(app_data_dir) / pin.engine / pin.version


def program_choice_key(engine: str) -> str:
    """The master database ``app_settings`` key holding this computer's
    choice for ``engine``."""
    return f"assistant_engines.{engine}.program"


def encode_choice(source: str, path: Optional[str] = None) -> str:
    if source not in ("download", "installed"):
        raise ValueError(f"unknown program source {source!r}")
    if source == "installed" and not path:
        raise ValueError("an installed program needs its path")
    return json.dumps({"source": source, "path": path if source == "installed" else None})


def decode_choice(text: Optional[str]) -> Optional[Dict[str, Optional[str]]]:
    """The stored choice, or ``None`` for none or anything unreadable."""
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if not isinstance(value, dict) or value.get("source") not in ("download", "installed"):
        return None
    if value["source"] == "installed" and not isinstance(value.get("path"), str):
        return None
    return {"source": value["source"], "path": value.get("path")}


# -- versions ---------------------------------------------------------------

_VERSION_PATTERNS = {
    CLAUDE: re.compile(r"^\s*(\d+)\.(\d+)\.(\d+)\s*\(Claude Code\)", re.MULTILINE),
    CODEX: re.compile(r"^\s*codex-cli\s+(\d+)\.(\d+)\.(\d+)", re.MULTILINE),
}


def parse_version(engine: str, output: str) -> Optional[Tuple[int, int, int]]:
    """``2.1.337 (Claude Code)`` and ``codex-cli 0.174.0`` (Wave 0 item 7)."""
    match = _VERSION_PATTERNS[engine].search(output or "")
    return tuple(int(part) for part in match.groups()) if match else None


def version_text(version: Sequence[int]) -> str:
    return ".".join(str(part) for part in version)


def version_supported(engine: str, version: Sequence[int]) -> bool:
    low, high = SUPPORTED_RANGES[engine]
    return low <= tuple(version) < high


def supported_range_text(engine: str) -> str:
    low, high = SUPPORTED_RANGES[engine]
    return f"{version_text(low)} or later, below {version_text(high)}"


#: Variables an engine would read instead of the folder or the sign-in WIMI
#: gives it. Removed from every child's environment. ``RUST_LOG`` too
#: (#1220): Codex's own log filter is replaced whole by it, and at a debug
#: level ``codex login`` writes a revoke's raw error body into
#: ``$CODEX_HOME/log/codex-login.log`` (openai/codex ``rust-v0.174.0``,
#: ``codex-rs/cli/src/login.rs:52-53`` and ``login/src/auth/util.rs:4``).
ENGINE_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                   "CLAUDE_CONFIG_DIR", "CODEX_HOME", "OPENAI_API_KEY", "CODEX_API_KEY",
                   "RUST_LOG")


def scrubbed_environment(base: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    env = dict(os.environ if base is None else base)
    for name in ENGINE_ENV_VARS:
        env.pop(name, None)
    return env


_version_cache: Dict[Tuple[str, int, int], Optional[Tuple[int, int, int]]] = {}
_version_lock = threading.Lock()


def read_version(engine: str, program, app_data_dir, *,
                 base_env: Optional[Mapping[str, str]] = None,
                 timeout: float = VERSION_TIMEOUT_S) -> Optional[Tuple[int, int, int]]:
    """Run ``program --version`` and parse it; ``None`` when it does not run
    or does not answer like the engine.

    ``CODEX_HOME`` is set on every call, including this one: Codex writes
    ``~/.codex`` otherwise, even for ``--version`` (Wave 0, macOS item 1).
    ``CLAUDE_CONFIG_DIR`` likewise, so nothing reaches the student's
    ``~/.claude``. Both point into WIMI's own folder.

    Cached by path, size and modification time: an installed copy that
    updates itself changes both, and is read again.
    """
    path = Path(program)
    try:
        info = path.stat()
    except OSError:
        return None
    key = (str(path), info.st_size, info.st_mtime_ns)
    with _version_lock:
        if key in _version_cache:
            return _version_cache[key]
    scratch = engines_root(app_data_dir) / "version_check" / engine
    scratch.mkdir(parents=True, exist_ok=True)
    env = scrubbed_environment(base_env)
    env["CODEX_HOME" if engine == CODEX else "CLAUDE_CONFIG_DIR"] = str(scratch)
    try:
        completed = subprocess.run(
            [str(path), "--version"], capture_output=True, text=True,
            timeout=timeout, env=env, cwd=str(scratch), stdin=subprocess.DEVNULL,
            **_no_window())
    except (OSError, subprocess.SubprocessError) as exc:
        logger.info("%s --version did not run: %s", engine, type(exc).__name__)
        return None
    version = parse_version(engine, (completed.stdout or "") + "\n" + (completed.stderr or ""))
    with _version_lock:
        _version_cache[key] = version
    return version


def _no_window() -> dict:
    """No console window for a child on Windows."""
    if sys.platform.startswith("win"):
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


# -- (c) the student's own install --------------------------------------------


@dataclass
class Found:
    """One copy of an engine found on this computer."""
    path: str
    version: Optional[str]
    supported: bool
    #: Why it is not accepted, as a sentence; ``None`` when it is.
    reason: Optional[str] = None


def _program_names(engine: str, windows: bool) -> Tuple[str, ...]:
    # On Windows the SDK refuses npm's claude.cmd shim and wants claude.exe,
    # and a .cmd is never a program WIMI can hand an engine to.
    return (f"{engine}.exe",) if windows else (engine,)


def _usual_locations(engine: str, home: Path, env: Mapping[str, str],
                     windows: bool, system_locations: bool = True) -> List[Path]:
    """Each installer's own folder (Wave 0 item 7), after ``PATH``.
    ``system_locations=False`` leaves out the folders outside the home
    (Homebrew's, ``/usr/local``), for a test with a fake home."""
    out: List[Path] = []
    if engine == CLAUDE:
        if windows:
            out.append(home / ".local" / "bin" / "claude.exe")
        else:
            out += [home / ".local" / "bin" / "claude", home / ".claude" / "local" / "claude",
                    home / ".npm-global" / "bin" / "claude"]
            if system_locations:
                out += [Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")]
    else:
        if windows:
            local = env.get("LOCALAPPDATA")
            if env.get("CODEX_INSTALL_DIR"):
                out.append(Path(env["CODEX_INSTALL_DIR"]) / "codex.exe")
            if local:
                out.append(Path(local) / "Programs" / "OpenAI" / "Codex" / "bin" / "codex.exe")
            appdata = env.get("APPDATA")
            if appdata:
                out.append(Path(appdata) / "npm" / "node_modules" / "@openai" / "codex"
                           / "bin" / "codex.js")
        else:
            out += [home / ".npm-global" / "bin" / "codex", home / ".local" / "bin" / "codex"]
            if system_locations:
                out += [Path("/opt/homebrew/bin/codex"), Path("/usr/local/bin/codex")]
    return out


#: npm's platform package and the vendor folder inside it, per platform.
_CODEX_NPM_NATIVE = {
    "win32-x64": ("codex-win32-x64", "x86_64-pc-windows-msvc", "codex.exe"),
    "darwin-arm64": ("codex-darwin-arm64", "aarch64-apple-darwin", "codex"),
    "linux-x64": ("codex-linux-x64", "x86_64-unknown-linux-musl", "codex"),
}


def _is_node_launcher(path: Path) -> bool:
    if path.suffix == ".js":
        return True
    try:
        with open(path, "rb") as handle:
            first = handle.readline(200)
    except OSError:
        return False
    return first.startswith(b"#!") and b"node" in first


def _codex_native_beside(launcher: Path, platform: Optional[str]) -> Optional[Path]:
    """npm's ``codex`` is a Node launcher; the program is in the platform
    package beside it. WIMI runs that program, with no Node."""
    native = _CODEX_NPM_NATIVE.get(platform or "")
    if native is None:
        return None
    package, target, binary = native
    package_root = launcher.resolve().parent.parent  # .../@openai/codex
    for scope_dir in (package_root / "node_modules" / "@openai", package_root.parent):
        candidate = scope_dir / package / "vendor" / target / "bin" / binary
        if candidate.is_file():
            return candidate
    return None


def find_installed(engine: str, app_data_dir, *, path_dirs: Optional[Iterable[str]] = None,
                   home: Optional[Path] = None, env: Optional[Mapping[str, str]] = None,
                   windows: Optional[bool] = None, platform: Optional[str] = None,
                   base_env: Optional[Mapping[str, str]] = None,
                   system_locations: bool = True) -> List[Found]:
    """Every copy of ``engine`` on this computer, ``PATH`` first, each with
    its version and whether it is accepted. Never WIMI's own download.

    Every argument but the first two is for tests: a temporary ``PATH``, a
    fake home, a pretend Windows.
    """
    env = dict(os.environ if env is None else env)
    windows = sys.platform.startswith("win") if windows is None else windows
    home = Path(home) if home is not None else Path.home()
    platform = platform or platform_key()
    if path_dirs is None:
        path_dirs = (env.get("PATH") or "").split(os.pathsep)
    own = engines_root(app_data_dir).resolve()
    candidates: List[Path] = []
    for directory in path_dirs:
        if not directory:
            continue
        for name in _program_names(engine, windows):
            candidates.append(Path(directory) / name)
    candidates += _usual_locations(engine, home, env, windows, system_locations)

    found: List[Found] = []
    seen = set()
    for candidate in candidates:
        if not candidate.is_file():
            continue
        program = candidate
        if engine == CODEX and _is_node_launcher(candidate):
            program = _codex_native_beside(candidate, platform)
            if program is None:
                continue
        if not windows and not os.access(program, os.X_OK):
            continue
        try:
            resolved = program.resolve()
        except OSError:
            continue
        if resolved in seen or own in resolved.parents:
            continue
        seen.add(resolved)
        version = read_version(engine, program, app_data_dir, base_env=base_env)
        if version is None:
            found.append(Found(str(program), None, False,
                               f"{program} did not answer like {ENGINE_LABELS[engine]} "
                               f"when asked its version."))
        elif not version_supported(engine, version):
            found.append(Found(str(program), version_text(version), False,
                               f"This copy is version {version_text(version)}; WIMI works "
                               f"with {supported_range_text(engine)}. Update it, or let "
                               f"WIMI download its own copy."))
        else:
            found.append(Found(str(program), version_text(version), True))
    return found


# -- (a) the download --------------------------------------------------------

ProgressCallback = Callable[[int, Optional[int]], None]


def downloaded_program(app_data_dir, engine: str,
                       platform: Optional[str] = None) -> Optional[Path]:
    """The program of WIMI's own download, when it is installed whole.

    A size check per file, not a digest: hashing 400 MB every time a page
    asks would be slow, and the digest was checked before the folder got its
    name (nothing unverified is ever named like an install)."""
    pin = pin_for(engine, platform)
    if pin is None:
        return None
    folder = program_dir(app_data_dir, pin)
    for item in pin.files:
        target = folder / item.path
        try:
            if target.stat().st_size != item.size:
                return None
        except OSError:
            return None
    return folder / pin.program


def download_engine(app_data_dir, engine: str, *, platform: Optional[str] = None,
                    progress: Optional[ProgressCallback] = None,
                    cancel: Optional[threading.Event] = None,
                    url: Optional[str] = None, pin: Optional[EnginePin] = None,
                    timeout: float = DOWNLOAD_TIMEOUT_S) -> Path:
    """Fetch, verify and install the pinned engine; returns its program.

    Already installed means no network at all. ``url`` and ``pin`` are for
    tests (a ``file://`` fixture and a pin made for it). Raises
    :class:`EngineInstallError`; a wrong digest deletes what was fetched.
    """
    pin = pin or pin_for(engine, platform)
    if pin is None:
        raise EngineInstallError(
            "no_download",
            f"WIMI has no download of {ENGINE_LABELS.get(engine, engine)} for this "
            f"computer's system. Install it yourself, then choose \"Use the one on "
            f"this computer\".")
    existing = downloaded_program(app_data_dir, engine, pin.platform) if pin is pin_for(
        engine, pin.platform) else None
    if existing is not None:
        return existing
    final = program_dir(app_data_dir, pin)
    staging = final.with_name(final.name + ".part")
    archive = final.with_name(final.name + ".download")
    _remove(staging)
    _remove(archive)
    final.parent.mkdir(parents=True, exist_ok=True)
    try:
        digests = _fetch(url or pin.url, archive, progress=progress, cancel=cancel,
                         timeout=timeout)
        _raise_if_cancelled(cancel)
        staging.mkdir(parents=True)
        if pin.kind == "binary":
            item = pin.files[0]
            if digests["sha256"] != item.sha256 or archive.stat().st_size != item.size:
                raise EngineInstallError(
                    "verify_failed",
                    f"The download of {ENGINE_LABELS[pin.engine]} did not match what "
                    f"WIMI expects, so it was deleted. Try again.")
            os.replace(archive, staging / item.path)
        elif pin.kind == "npm_tgz":
            if not _integrity_matches(pin.archive_integrity, digests):
                raise EngineInstallError(
                    "verify_failed",
                    f"The download of {ENGINE_LABELS[pin.engine]} did not match what "
                    f"WIMI expects, so it was deleted. Try again.")
            _unpack(archive, staging, pin.archive_root, cancel)
            _remove(archive)
        else:
            raise EngineInstallError("install_failed", f"unknown pin kind {pin.kind!r}")
        _verify_folder(staging, pin, cancel)
        for item in pin.files:
            target = staging / item.path
            if not sys.platform.startswith("win"):
                target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        _remove(final)
        os.replace(staging, final)
    except BaseException:
        _remove(staging)
        _remove(archive)
        raise
    logger.info("installed %s %s", pin.engine, pin.version)
    return final / pin.program


def _raise_if_cancelled(cancel: Optional[threading.Event]) -> None:
    if cancel is not None and cancel.is_set():
        raise EngineInstallError("cancelled", "The download was cancelled.")


def _fetch(source: str, destination: Path, *, progress, cancel, timeout) -> Dict[str, str]:
    """Stream ``source`` to ``destination``, hashing as it goes."""
    request = urllib.request.Request(source, headers={"User-Agent": USER_AGENT})
    sha256 = hashlib.sha256()
    sha512 = hashlib.sha512()
    done = 0
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        logger.info("engine download did not start: %s", type(exc).__name__)
        raise EngineInstallError(
            "download_failed",
            "WIMI could not reach the download. Check the internet connection, "
            "then try again.") from None
    with response:
        total = _int_or_none(response.headers.get("Content-Length"))
        if progress:
            progress(0, total)
        try:
            with open(destination, "wb") as handle:
                while True:
                    if cancel is not None and cancel.is_set():
                        handle.close()
                        _remove(destination)
                        raise EngineInstallError("cancelled", "The download was cancelled.")
                    block = response.read(CHUNK_BYTES)
                    if not block:
                        break
                    handle.write(block)
                    sha256.update(block)
                    sha512.update(block)
                    done += len(block)
                    if progress:
                        progress(done, total)
        except EngineInstallError:
            raise
        except (urllib.error.URLError, OSError) as exc:
            logger.info("engine download stopped: %s", type(exc).__name__)
            raise EngineInstallError(
                "download_failed",
                "The download stopped part way. Check the internet connection, then "
                "try again.") from None
    return {"sha256": sha256.hexdigest(),
            "sha512": base64.b64encode(sha512.digest()).decode("ascii")}


def _integrity_matches(integrity: Optional[str], digests: Mapping[str, str]) -> bool:
    if not integrity or not integrity.startswith("sha512-"):
        return False
    return integrity[len("sha512-"):] == digests["sha512"]


def _unpack(archive: Path, destination: Path, root: Optional[str], cancel) -> None:
    """Copy the files under ``root`` out of the archive. Regular files only:
    a link, a device or a path leaving ``destination`` is refused, so a bad
    archive cannot write outside WIMI's folder."""
    root = root or ""
    base = destination.resolve()
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar:
                _raise_if_cancelled(cancel)
                if not member.name.startswith(root) or member.name == root:
                    continue
                relative = member.name[len(root):]
                if member.isdir():
                    continue
                if not member.isfile():
                    raise EngineInstallError(
                        "verify_failed", "The download held something that is not a "
                        "file, so WIMI did not install it.")
                target = (destination / relative).resolve()
                if base not in target.parents:
                    raise EngineInstallError(
                        "verify_failed", "The download tried to write outside WIMI's "
                        "folder, so WIMI did not install it.")
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is None:
                    continue
                with source, open(target, "wb") as handle:
                    shutil.copyfileobj(source, handle, CHUNK_BYTES)
    except (tarfile.TarError, OSError, EOFError) as exc:
        logger.info("engine archive did not unpack: %s", type(exc).__name__)
        raise EngineInstallError(
            "verify_failed", "The download could not be unpacked, so it was deleted. "
            "Try again.") from None


def _verify_folder(folder: Path, pin: EnginePin, cancel) -> None:
    for item in pin.files:
        _raise_if_cancelled(cancel)
        target = folder / item.path
        try:
            size = target.stat().st_size
        except OSError:
            size = -1
        if size != item.size or _sha256(target) != item.sha256:
            raise EngineInstallError(
                "verify_failed",
                f"The download of {ENGINE_LABELS[pin.engine]} did not match what WIMI "
                f"expects, so it was deleted. Try again.")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(CHUNK_BYTES), b""):
            digest.update(block)
    return digest.hexdigest()


def _remove(path: Path) -> None:
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists() or path.is_symlink():
            path.unlink()
    except OSError as exc:
        logger.warning("could not remove %s: %s", path.name, type(exc).__name__)


def _int_or_none(value) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def download_folder(app_data_dir, engine: str) -> Path:
    """Everything WIMI downloaded for ``engine``: its version folders and
    any half-finished ``.part`` or ``.download`` beside them. Never a
    profile's folder, the computer's sign-in or the version-check scratch,
    which are siblings of this folder, not inside it."""
    if engine not in ENGINES:
        raise ValueError(f"unknown engine {engine!r}")
    return engines_root(app_data_dir) / engine


def remove_download(app_data_dir, engine: str) -> bool:
    """Delete WIMI's own downloaded copy of ``engine``; ``True`` if there
    was one. The caller checks first that no profile uses it (the plan:
    "only while no profile on this computer uses it"). Never touches the
    student's own installed copy, which is never under this folder."""
    folder = download_folder(app_data_dir, engine)
    if not folder.exists():
        return False
    shutil.rmtree(folder)
    return True


#: The master database ``app_settings`` key recording which profile on this
#: computer chose which plan: ``{"<user_id>": provider_kind}``, keyed by the
#: master database's own ``users.id``, so a name is one master read. Written
#: when a profile chooses or leaves a plan, so whether a downloaded program
#: is in use is known with no profile database opened. Device-local (the
#: master database never travels), no migration.
PLAN_USERS_KEY = "assistant_engines.plan_users"


def decode_plan_users(text: Optional[str]) -> Dict[int, str]:
    try:
        value = json.loads(text) if text else {}
    except ValueError:
        return {}
    if not isinstance(value, dict):
        return {}
    out: Dict[int, str] = {}
    for key, kind in value.items():
        try:
            user_id = int(key)
        except (TypeError, ValueError):
            continue
        if isinstance(kind, str) and kind in ENGINE_FOR_PROVIDER:
            out[user_id] = kind
    return out


# -- which program a computer uses -------------------------------------------


@dataclass
class ProgramStatus:
    """Whether ``engine`` can run on this computer, and with what.

    ``code`` is ``None`` when it can, else ``not_installed`` or
    ``version_unsupported`` (the panel's setup codes)."""
    engine: str
    code: Optional[str]
    source: Optional[str] = None
    path: Optional[str] = None
    version: Optional[str] = None
    message: Optional[str] = None
    extra: Dict[str, object] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.code is None


def resolve_program(app_data_dir, engine: str, choice: Optional[Mapping[str, Optional[str]]],
                    *, platform: Optional[str] = None,
                    base_env: Optional[Mapping[str, str]] = None) -> ProgramStatus:
    """The program this computer uses for ``engine``, checked now.

    With no choice made, WIMI's own download is used when it is there. A
    student's own copy is asked its version every time its file changes, and
    refused outside :data:`SUPPORTED_RANGES` (R5b)."""
    source = (choice or {}).get("source")
    if source == "installed":
        path = Path((choice or {}).get("path") or "")
        if not path.is_file():
            return ProgramStatus(engine, "not_installed", "installed", str(path))
        version = read_version(engine, path, app_data_dir, base_env=base_env)
        if version is None or not version_supported(engine, version):
            return ProgramStatus(engine, "version_unsupported", "installed", str(path),
                                 version_text(version) if version else None)
        return ProgramStatus(engine, None, "installed", str(path), version_text(version))
    program = downloaded_program(app_data_dir, engine, platform)
    if program is None:
        return ProgramStatus(engine, "not_installed", "download")
    pin = pin_for(engine, platform)
    return ProgramStatus(engine, None, "download", str(program), pin.version if pin else None)
