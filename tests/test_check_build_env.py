"""Tests for ``scripts/check_build_env.py`` — the #135 build environment guard.

These test the *pure* parts: pin parsing and name normalisation, plus the
invariant that the real ``requirements-prod.txt`` still declares the pins the
guard exists to protect. The runtime Qt checks are deliberately not tested —
they read the loaded library, so a test could only assert that this machine is
what it is, which is what the guard already reports.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_ROOT / "scripts" / "check_build_env.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_build_env", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_build_env"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def guard():
    return _load()


@pytest.mark.unit
def test_script_exists():
    assert SCRIPT.exists(), "the build scripts call this; it must be present"


@pytest.mark.unit
def test_normalise_follows_pep503(guard):
    assert guard._normalise("PyQt6_sip") == "pyqt6-sip"
    assert guard._normalise("PyQt6-WebEngine-Qt6") == "pyqt6-webengine-qt6"
    assert guard._normalise("python.json.logger") == "python-json-logger"


@pytest.mark.unit
def test_parses_exact_pins_only(guard, tmp_path):
    """`>=` is not a claim about an exact version, so there is nothing to check."""
    req = tmp_path / "r.txt"
    req.write_text(
        "# a comment\n"
        "\n"
        "PyQt6==6.9.1\n"
        "python-json-logger>=2.0.0\n"
        "Pillow==11.3.0  # trailing comment\n"
        "pyinstaller>6.0\n",
        encoding="utf-8",
    )
    pins = guard.parse_pins(req)
    assert pins == {"pyqt6": "6.9.1", "pillow": "11.3.0"}


@pytest.mark.unit
def test_a_platform_pin_counts_only_on_its_platform(guard, tmp_path):
    """#1193 Wave 2: pywinpty is pinned for Windows only, and checked there."""
    req = tmp_path / "r.txt"
    req.write_text(
        "Pillow==11.3.0\n"
        'pywinpty==3.1.2; sys_platform == "win32"  # Windows only\n'
        "other==1.0 ; sys_platform != 'win32'\n",
        encoding="utf-8",
    )
    assert guard.parse_pins(req, platform="win32") == {"pillow": "11.3.0", "pywinpty": "3.1.2"}
    assert guard.parse_pins(req, platform="linux") == {"pillow": "11.3.0", "other": "1.0"}


@pytest.mark.unit
def test_an_unknown_marker_is_refused_not_skipped(guard, tmp_path):
    req = tmp_path / "r.txt"
    req.write_text('pywinpty==3.1.2; python_version < "3.14"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        guard.parse_pins(req)


@pytest.mark.unit
def test_pywinpty_is_pinned_for_windows(guard):
    path = PROJECT_ROOT / "requirements-prod.txt"
    assert "pywinpty" in guard.parse_pins(path, platform="win32")
    assert "pywinpty" not in guard.parse_pins(path, platform="darwin")


@pytest.mark.unit
def test_real_requirements_pin_the_qt_binaries(guard):
    """The hole #135 went through: bindings pinned, binaries floating.

    ``PyQt6`` and ``PyQt6-WebEngine`` are thin wrappers. ``PyQt6-Qt6`` and
    ``PyQt6-WebEngine-Qt6`` carry the Qt and Chromium binaries that actually
    get bundled, and they are transitive dependencies — pinning only the
    bindings lets the shipped Chromium float inside the binding's range.
    Do not remove these pins.
    """
    pins = guard.parse_pins(PROJECT_ROOT / "requirements-prod.txt")
    for required in (
        "pyqt6",
        "pyqt6-webengine",
        "pyqt6-qt6",
        "pyqt6-webengine-qt6",
    ):
        assert required in pins, (
            f"{required} is not pinned in requirements-prod.txt. See #135: the "
            f"Qt binary wheels decide which Chromium ships, and an unpinned one "
            f"shipped Chromium 134 while every test ran 130."
        )


@pytest.mark.unit
def test_expected_chromium_is_declared(guard):
    """The one fact no package pin states, so it has to be asserted somewhere."""
    assert isinstance(guard.EXPECTED_CHROMIUM_MAJOR, int)
    assert guard.EXPECTED_CHROMIUM_MAJOR > 0


@pytest.mark.unit
def test_python_range_is_coherent(guard):
    assert guard.MIN_PYTHON <= guard.MAX_TESTED_PYTHON


@pytest.mark.unit
@pytest.mark.parametrize("script", ["build_windows.bat", "build_macos.sh"])
def test_build_scripts_call_the_guard(script):
    """A guard the build does not run is the comment it replaced."""
    text = (PROJECT_ROOT / script).read_text(encoding="utf-8")
    assert "check_build_env.py" in text, (
        f"{script} does not invoke the build environment guard"
    )
    assert "--warn-only" not in text, (
        f"{script} runs the guard with --warn-only, which cannot stop a build"
    )


# ------------------------------------------------- local version labels (#60)
#
# ``_satisfies`` was added for the relations build's torch pin. That build is
# retired (#1007 Wave 3, 2026-11-15) along with requirements-relations.txt and
# the --relations mode, but PEP 440's rule is still the right comparison and
# these two tests still hold the prod check to string equality.


@pytest.mark.unit
def test_every_prod_pin_compares_exactly_as_before(guard):
    """``_satisfies`` must not have loosened the prod check (#60).

    It was added so one portable torch pin works on all three platforms: the
    CPU-index wheel is ``2.14.1+cpu`` on Linux and Windows, while macOS has a
    single torch build reporting a bare ``2.14.1``, so ``==2.14.1+cpu`` is
    unsatisfiable there. PEP 440 says a specifier with no local version label
    ignores the candidate's label.

    The risk in implementing that is weakening the #135 guard by accident. No
    pin in ``requirements-prod.txt`` carries a local label, so for all of them
    the new comparison must agree with plain string equality -- measured here
    against what is actually installed rather than asserted in a comment.
    """
    pins = guard.parse_pins(guard.REQUIREMENTS)
    assert pins, "no pins parsed; this test would be vacuous"
    for name, expected in sorted(pins.items()):
        actual = guard.installed_version(name)
        if actual is None:
            continue
        assert guard._satisfies(actual, expected) is (actual == expected), (
            f"{name}: _satisfies disagrees with equality "
            f"(installed {actual}, pinned {expected})"
        )


@pytest.mark.unit
@pytest.mark.parametrize("actual,expected,accept", [
    # The two cases the rule exists for.
    ("2.14.1+cpu", "2.14.1", True),      # Linux/Windows CPU wheel
    ("2.14.1", "2.14.1", True),          # macOS, no label at all
    # A pin that names a label is still compared in full, so the rule cannot be
    # used to wave through a different build.
    ("2.14.1+cu124", "2.14.1+cpu", False),
    ("2.14.1+cpu", "2.14.1+cpu", True),
    # The public version still has to match.
    ("2.14.2+cpu", "2.14.1", False),
    ("2.14.1", "2.14.2", False),
])
def test_local_version_labels_follow_pep_440(guard, actual, expected, accept):
    assert guard._satisfies(actual, expected) is accept


@pytest.mark.unit
@pytest.mark.parametrize("script", ["build_windows.bat", "build_macos.sh"])
def test_the_relations_build_is_retired_everywhere(guard, script):
    """#1007 Wave 3: no relations flag, no relations requirements, no mode.

    The build scripts used to export ``WIMI_BUILD_RELATIONS`` before running
    this guard so it would also check torch. Nothing sets or reads it now, and
    the guard checks one artifact.
    """
    import re

    text = (PROJECT_ROOT / script).read_text(encoding="utf-8")
    assert not re.search(
        r'^\s*(?:export\s+|set\s+")WIMI_BUILD_RELATIONS=', text, re.MULTILINE)
    assert not (PROJECT_ROOT / "requirements-relations.txt").exists()
    source = (PROJECT_ROOT / "scripts" / "check_build_env.py").read_text(encoding="utf-8")
    assert '"--relations"' not in source
    assert not hasattr(guard, "check_relations_runtime")


@pytest.mark.unit
@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_the_real_requirements_pin_the_engine_packages(guard, platform):
    """#1193 Wave 5: the SDK and sniffio everywhere, pywinpty on Windows."""
    problems = []
    guard.check_required_pins(problems, platform=platform)
    assert problems == []
    pins = guard.parse_pins(PROJECT_ROOT / "requirements-prod.txt", platform=platform)
    assert pins["claude-agent-sdk"] == "0.2.190"
    assert pins["sniffio"] == "1.3.1"
    assert ("pywinpty" in pins) == (platform == "win32")


@pytest.mark.unit
def test_a_dropped_engine_pin_is_refused(guard, tmp_path):
    """The engines are imported lazily, so a build without the package
    succeeds silently; the pin is what makes check_pins look for it."""
    req = tmp_path / "r.txt"
    req.write_text("sniffio==1.3.1\n", encoding="utf-8")
    problems = []
    guard.check_required_pins(problems, requirements=req, platform="darwin")
    assert len(problems) == 1 and "claude-agent-sdk" in problems[0]
    problems = []
    guard.check_required_pins(problems, requirements=req, platform="win32")
    assert sorted(p.split(" does not pin ")[1].split(",")[0] for p in problems) == [
        "claude-agent-sdk", "pywinpty"]


@pytest.mark.unit
def test_main_runs_the_engine_pin_check(guard):
    import inspect
    assert "check_required_pins(problems)" in inspect.getsource(guard.main)
