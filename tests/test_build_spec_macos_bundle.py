"""The macOS bundle's architecture and Info.plist keys.

Both are things whose absence is not an error message. `target_arch`
silently produces the wrong architecture if it is left to the build host,
and a missing `NSMicrophoneUsageDescription` does not deny microphone
access on macOS -- the OS **terminates the process**. That surfaces as an
unexplained crash on the least accessible platform this project ships to,
which is the worst place for a silent failure.

Asserted at the text/AST level because a `.spec` is executed by
PyInstaller with injected globals (`SPECPATH`) and cannot be imported
here. None of this can be verified by running it: macOS has never been
built at all (#143). These assertions are the only guard until it is.
"""

from __future__ import annotations

import ast
import plistlib
from pathlib import Path

import pytest

MACOS_SPEC = Path(__file__).resolve().parent.parent / 'wimi_macos.spec'


def _call_kwargs(func_name: str) -> dict:
    """Literal keyword arguments of a top-level call in the spec."""
    tree = ast.parse(MACOS_SPEC.read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, 'id', '') == func_name:
            out = {}
            for kw in node.keywords:
                try:
                    out[kw.arg] = ast.literal_eval(kw.value)
                except ValueError:
                    out[kw.arg] = kw.value  # computed, not a literal
            return out
    raise AssertionError(f"no {func_name}(...) call found in {MACOS_SPEC.name}")


@pytest.mark.unit
def test_target_arch_is_stated_not_inherited():
    """`None` means "whatever this build host is" -- a silent wrong answer."""
    assert _call_kwargs('EXE').get('target_arch') == 'arm64', (
        "wimi_macos.spec must state target_arch='arm64'. None takes the "
        "build host's architecture, so building on an Intel Mac would "
        "quietly produce an x86_64 app (#59)."
    )


@pytest.mark.unit
def test_microphone_usage_description_is_present_and_explains_itself():
    """macOS kills a process that touches the mic without this key."""
    plist = _call_kwargs('BUNDLE').get('info_plist')
    assert isinstance(plist, dict), "BUNDLE must carry a literal info_plist"

    reason = plist.get('NSMicrophoneUsageDescription')
    assert reason, (
        "NSMicrophoneUsageDescription is required before anything in this "
        "bundle opens the microphone (#59). Without it macOS TERMINATES "
        "the process -- it does not return a permission error."
    )
    # The string is shown to the student in the system prompt, so it has
    # to say what is recorded and where it goes. A placeholder would ship.
    assert len(reason) > 40, f"usage string reads like a placeholder: {reason!r}"
    assert 'microphone' in reason.lower()
    assert 'never leaves' in reason.lower(), (
        "the prompt is the one place the student is told the audio stays "
        "on their machine; say so there"
    )


@pytest.mark.unit
def test_microphone_entitlement_accompanies_the_usage_string():
    """The plist string is what the student is shown; this is what is allowed.

    They are a pair (#59). `NSMicrophoneUsageDescription` alone stops macOS
    terminating the process, and under the Hardened Runtime
    `com.apple.security.device.audio-input` is what actually permits the
    device. Nothing enforces the entitlements file while the build is
    unsigned, which is exactly why its absence would go unnoticed until
    somebody signs the bundle and the feature stops working for a reason that
    is nowhere in this repository.
    """
    entitlements = MACOS_SPEC.parent / 'entitlements.plist'
    with open(entitlements, 'rb') as handle:
        keys = plistlib.load(handle)

    assert keys.get('com.apple.security.device.audio-input') is True, (
        'entitlements.plist must grant com.apple.security.device.audio-input '
        'beside NSMicrophoneUsageDescription in the spec (#59).'
    )
    # The vendored whisper binary is built on the build host and not signed by
    # us; this is what lets it load at all.
    assert keys.get('com.apple.security.cs.disable-library-validation') is True

    assert _call_kwargs('EXE').get('entitlements_file') == 'entitlements.plist', (
        'the entitlements file has to be wired into EXE, or it is a file '
        'nothing reads'
    )


@pytest.mark.unit
def test_test_and_release_bundles_keep_distinct_identifiers():
    """Two bundle ids so a test build cannot replace a real install (#144)."""
    src = MACOS_SPEC.read_text(encoding='utf-8')
    assert "'com.wimi.app.test' if TEST_BUILD else 'com.wimi.app'" in src, (
        "the test and release bundles must keep distinct bundle_identifiers"
    )


def _spec_bundle_version_function():
    """The spec's own `_bundle_version`, lifted out by AST and executed."""
    tree = ast.parse(MACOS_SPEC.read_text(encoding='utf-8'))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == '_bundle_version':
            namespace = {'re': __import__('re')}
            exec(compile(ast.Module(body=[node], type_ignores=[]),
                         str(MACOS_SPEC), 'exec'), namespace)
            return namespace['_bundle_version']
    raise AssertionError("wimi_macos.spec has no _bundle_version()")


@pytest.mark.unit
def test_bundle_version_comes_from_app_version_not_a_literal():
    """Every macOS release called itself 1.0.0 until 0.5.0-beta.

    CFBundleShortVersionString is what Finder's Get Info shows. It was the
    literal '1.0.0' in info_plist; it is now BUNDLE(version=...) read from
    APP_VERSION, and info_plist must not carry the key, because a key there
    overrides `version`.
    """
    kwargs = _call_kwargs('BUNDLE')
    assert 'CFBundleShortVersionString' not in kwargs['info_plist'], (
        "info_plist must not set CFBundleShortVersionString: it overrides "
        "BUNDLE(version=...), which is how the literal 1.0.0 shipped"
    )
    version = kwargs.get('version')
    assert isinstance(version, ast.Name) and version.id == 'BUNDLE_VERSION'

    bundle_version = _spec_bundle_version_function()
    init = (MACOS_SPEC.parent / 'src' / 'app' / '__init__.py').read_text(
        encoding='utf-8')
    app_version = next(line for line in init.splitlines()
                       if line.startswith('APP_VERSION'))
    app_version = app_version.split('=', 1)[1].strip().strip('\'"')
    assert app_version.startswith(bundle_version(init))


@pytest.mark.unit
@pytest.mark.parametrize("app_version, expected", [
    ("0.5.0-beta", "0.5.0"),
    ("0.4.2-beta", "0.4.2"),
    ("1.2.3", "1.2.3"),
    ("10.0.12+build7", "10.0.12"),
])
def test_bundle_version_is_three_integers(app_version, expected):
    """Apple documents the key as three period-separated integers."""
    bundle_version = _spec_bundle_version_function()
    assert bundle_version(f"APP_VERSION = '{app_version}'\n") == expected


@pytest.mark.unit
@pytest.mark.parametrize("app_version", ["unknown", "0.5-beta", "0.5.0beta", ""])
def test_a_version_without_three_numbers_stops_the_build(app_version):
    bundle_version = _spec_bundle_version_function()
    with pytest.raises(SystemExit):
        bundle_version(f"APP_VERSION = '{app_version}'\n")


@pytest.mark.unit
def test_a_missing_app_version_stops_the_build():
    with pytest.raises(SystemExit):
        _spec_bundle_version_function()("nothing here\n")
