"""The macOS signing order (#274), on a synthetic bundle; no codesign needed.

A bundle's seal records the signatures of what is inside it, so anything signed
after its container leaves the container's seal stale. These tests pin the
order, what is skipped, and which signatures carry entitlements.
"""

import importlib.util
import os
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "sign_macos_app",
    Path(__file__).resolve().parent.parent / "scripts" / "sign_macos_app.py",
)
sign_macos_app = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sign_macos_app)

# A thin arm64 Mach-O header: magic, cputype, cpusubtype, filetype.
_DYLIB = b"\xcf\xfa\xed\xfe" + b"\x0c\x00\x00\x01" + b"\x00" * 4 + (6).to_bytes(4, "little")
_EXE = b"\xcf\xfa\xed\xfe" + b"\x0c\x00\x00\x01" + b"\x00" * 4 + (2).to_bytes(4, "little")


def _fat(inner: bytes) -> bytes:
    # fat_header (magic, nfat_arch=1) + one fat_arch whose offset is 4096.
    header = b"\xca\xfe\xba\xbe" + (1).to_bytes(4, "big")
    arch = b"\x01\x00\x00\x0c" + b"\x00" * 4 + (4096).to_bytes(4, "big") + b"\x00" * 8
    return (header + arch).ljust(4096, b"\x00") + inner


def _write(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data + b"\x00" * 32)
    os.chmod(path, mode)


@pytest.fixture
def app(tmp_path):
    root = tmp_path / "WIMI.app"
    _write(root / "Contents/MacOS/WIMI", _EXE, 0o755)
    fw = root / "Contents/Frameworks/Qt/QtCore.framework"
    _write(fw / "Versions/A/QtCore", _DYLIB, 0o755)
    (fw / "Versions/Current").symlink_to("A")
    (fw / "QtCore").symlink_to("Versions/Current/QtCore")
    helper = (root / "Contents/Frameworks/Qt/QtWebEngineCore.framework/Versions/A"
              / "Helpers/QtWebEngineProcess.app")
    _write(helper / "Contents/MacOS/QtWebEngineProcess", _fat(_EXE), 0o755)
    _write(root / "Contents/Frameworks/libwhisper.1.dylib", _DYLIB)
    _write(root / "Contents/Frameworks/whisper/whisper-cli", _EXE, 0o755)
    _write(root / "Contents/Frameworks/base_library.zip", b"PK\x03\x04")
    _write(root / "Contents/Resources/Foo.class", b"\xca\xfe\xba\xbe\x00\x00\x00\x34")
    (root / "Contents/Resources/libwhisper.1.dylib").symlink_to(
        "../Frameworks/libwhisper.1.dylib")
    return root


def _rel(app, plan):
    return [(str(p.relative_to(app.parent)), kind) for p, kind in plan]


def test_the_app_itself_is_signed_last_with_entitlements(app):
    plan = sign_macos_app.plan_signing(app)
    assert plan[-1] == (app, "app")


def test_everything_inside_a_bundle_comes_before_the_bundle(app):
    plan = sign_macos_app.plan_signing(app)
    position = {p: i for i, (p, _) in enumerate(plan)}
    for bundle, kind in plan:
        if kind not in ("bundle", "app"):
            continue
        for inner in position:
            if inner != bundle and bundle in inner.parents:
                assert position[inner] < position[bundle], (inner, bundle)


def test_symlinks_and_non_code_are_not_signed(app):
    names = [p.name for p, _ in sign_macos_app.plan_signing(app)]
    assert names.count("libwhisper.1.dylib") == 1
    assert names.count("QtCore") == 1
    assert "base_library.zip" not in names
    assert "Foo.class" not in names  # shares the fat magic, is not Mach-O
    assert "Current" not in names


def test_programs_are_told_apart_from_libraries_by_header_not_mode(app):
    kinds = dict(_rel(app, sign_macos_app.plan_signing(app)))
    assert kinds["WIMI.app/Contents/MacOS/WIMI"] == "exe"
    assert kinds["WIMI.app/Contents/Frameworks/whisper/whisper-cli"] == "exe"
    # Executable bit set, and still a library.
    assert kinds["WIMI.app/Contents/Frameworks/Qt/QtCore.framework/Versions/A/QtCore"] == "code"
    helper = ("WIMI.app/Contents/Frameworks/Qt/QtWebEngineCore.framework/Versions/A/"
              "Helpers/QtWebEngineProcess.app")
    assert kinds[helper + "/Contents/MacOS/QtWebEngineProcess"] == "exe"  # fat
    assert kinds[helper] == "app"
    assert kinds["WIMI.app/Contents/Frameworks/Qt/QtCore.framework"] == "bundle"


def test_a_real_identity_is_timestamped_and_ad_hoc_is_not():
    real = sign_macos_app.codesign_args("Developer ID Application: X (T)", None)
    adhoc = sign_macos_app.codesign_args("-", None)
    assert "--timestamp" in real and "--timestamp" not in adhoc
    for args in (real, adhoc):
        assert args[args.index("--options") + 1] == "runtime"
        assert "--deep" not in args


def test_entitlements_go_to_apps_and_only_ad_hoc_programs(app, monkeypatch):
    calls = []

    class _Done:
        returncode = 0
        stderr = ""

    def fake_run(args, **_):
        calls.append(args)
        return _Done()

    monkeypatch.setattr(sign_macos_app.subprocess, "run", fake_run)
    ents = app.parent / "entitlements.plist"
    ents.write_text("<plist/>")

    def entitled(identity):
        calls.clear()
        assert sign_macos_app.sign(app, identity, ents) == 0
        return {Path(a[-1]).name for a in calls if "--entitlements" in a}

    assert entitled("Developer ID Application: X (T)") == {
        "WIMI.app", "QtWebEngineProcess.app"}
    assert entitled("-") == {
        "WIMI.app", "QtWebEngineProcess.app",
        "WIMI", "whisper-cli", "QtWebEngineProcess"}
