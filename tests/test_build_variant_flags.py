"""The build variant flag, and what the default bundle always excludes (#144, #60).

``WIMI_BUILD_VARIANT`` is release or test. The test variant adds one runtime
hook, and that hook is the only thing that lets a frozen WIMI accept
``--test-mode`` (#144).

Until #1007 Wave 3 (2026-11-15) there was a second, orthogonal flag,
``WIMI_BUILD_RELATIONS``, that bundled the local relation-extraction runtime
(torch / transformers / gliner2) as its own artifact. That runtime is retired
-- Find related topics asks the student's assistant -- so the flag, its
runtime hook and the ``-relations`` folder names are gone, and this file
shrank with them. What survives is that the spec still EXCLUDES those
packages, so the one artifact does not depend on what is installed on the
build machine.

These assertions execute the spec's variant header rather than reading it as
text. That is possible because the header depends only on ``SPECPATH`` and
``os.environ``, and it is worth doing because the property under test is the
*computed* result -- a regex over the source could not tell
``'-test' if TEST_BUILD else ''`` from a version that had the condition
inverted.

Both specs are checked on every case. CLAUDE.md records that ``wimi.spec`` and
``wimi_macos.spec`` "are clones with no shared helper and a change made in one
of them is a bug that only shows on the other platform", so a test that
checked one of them would miss exactly the drift that matters.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SPECS = {
    'wimi.spec': REPO_ROOT / 'wimi.spec',
    'wimi_macos.spec': REPO_ROOT / 'wimi_macos.spec',
}
PACKAGING = REPO_ROOT / 'packaging'

# Everything before this marker depends only on SPECPATH and os.environ, so it
# can be executed without PyInstaller, without Qt and without torch. Splitting
# on a comment is brittle in general; here it fails loudly (the marker is
# asserted present) rather than silently evaluating the wrong thing.
_HEADER_MARKER = '# Collect all web assets'


def _eval_header(spec: Path, *, variant: str, relations: str | None = None) -> dict:
    """Execute *spec*'s variant header with the given flag and return its globals.

    *relations*, when given, sets the retired ``WIMI_BUILD_RELATIONS`` so a
    test can show that nothing reads it any more.
    """
    text = spec.read_text(encoding='utf-8')
    assert text.count(_HEADER_MARKER) == 1, (
        f'{spec.name}: expected exactly one {_HEADER_MARKER!r} marker; the '
        f'header split in this test needs updating alongside the spec.'
    )
    header = text.split(_HEADER_MARKER)[0]

    namespace: dict = {'SPECPATH': str(REPO_ROOT)}
    saved = os.environ.copy()
    os.environ['WIMI_BUILD_VARIANT'] = variant
    os.environ.pop('WIMI_BUILD_RELATIONS', None)
    if relations is not None:
        os.environ['WIMI_BUILD_RELATIONS'] = relations
    try:
        exec(compile(header, str(spec), 'exec'), namespace)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return namespace


# (variant, expected dist name, expected hook basenames)
MATRIX = [
    ('release', 'WIMI', ['rthook_no_remote_debugger.py']),
    ('test', 'WIMI-test', ['rthook_test_build.py', 'rthook_no_remote_debugger.py']),
]

RETIRED_RUNTIME = ('torch', 'transformers', 'gliner2')


@pytest.mark.unit
@pytest.mark.parametrize('spec_name', sorted(SPECS))
@pytest.mark.parametrize('variant,dist_name,hooks', MATRIX)
def test_the_variant_names_its_folder(
    spec_name: str, variant: str, dist_name: str, hooks: list[str],
) -> None:
    """``dist/WIMI`` and ``dist/WIMI-test`` must not move:
    ``WIMI_TEST_BINARY`` and the build scripts' own clean step both name them.
    """
    namespace = _eval_header(SPECS[spec_name], variant=variant)

    assert namespace['DIST_NAME'] == dist_name
    assert [Path(h).name for h in namespace['runtime_hooks']] == hooks


@pytest.mark.unit
@pytest.mark.parametrize('variant,_dist,hooks', MATRIX)
def test_both_specs_agree(variant: str, _dist: str, hooks: list[str]) -> None:
    """The two clones compute the same answer, which is the drift that bites."""
    results = {name: _eval_header(path, variant=variant)
               for name, path in SPECS.items()}
    windows, macos = results['wimi.spec'], results['wimi_macos.spec']

    assert windows['DIST_NAME'] == macos['DIST_NAME']
    assert windows['TEST_BUILD'] == macos['TEST_BUILD']
    assert windows['NEVER_BUNDLED_PACKAGES'] == macos['NEVER_BUNDLED_PACKAGES']
    assert ([Path(h).name for h in windows['runtime_hooks']]
            == [Path(h).name for h in macos['runtime_hooks']])


@pytest.mark.unit
@pytest.mark.parametrize('spec_name', sorted(SPECS))
def test_relations_is_not_a_variant_value(spec_name: str) -> None:
    """``WIMI_BUILD_VARIANT=relations`` is refused loudly at spec time rather
    than quietly building a release bundle because the string did not match
    ``'test'``."""
    with pytest.raises(SystemExit) as excinfo:
        _eval_header(SPECS[spec_name], variant='relations')
    assert 'WIMI_BUILD_VARIANT' in str(excinfo.value)


@pytest.mark.unit
@pytest.mark.parametrize('spec_name', sorted(SPECS))
def test_the_retired_relations_flag_changes_nothing(spec_name: str) -> None:
    """A stale ``WIMI_BUILD_RELATIONS=1`` in somebody's shell builds the
    ordinary artifact: no relations hook, no ``-relations`` folder."""
    plain = _eval_header(SPECS[spec_name], variant='release')
    stale = _eval_header(SPECS[spec_name], variant='release', relations='1')
    assert stale['DIST_NAME'] == plain['DIST_NAME'] == 'WIMI'
    assert ([Path(h).name for h in stale['runtime_hooks']]
            == [Path(h).name for h in plain['runtime_hooks']]
            == ['rthook_no_remote_debugger.py'])
    assert 'WIMI_BUILD_RELATIONS' not in SPECS[spec_name].read_text(encoding='utf-8')


@pytest.mark.unit
@pytest.mark.parametrize('spec_name', sorted(SPECS))
def test_the_bundle_still_excludes_the_retired_runtime(spec_name: str) -> None:
    """torch and its company stay in ``excludes`` (#60, #1007 Wave 3).

    This is what makes the artifact deterministic rather than a function of
    what happens to be installed on the build machine. PyInstaller's analysis
    is static and ignores import scope, so a maintainer whose venv still has
    the old relations requirements could otherwise collect gigabytes of torch
    through a third-party optional import. The default build excluded them
    before the retirement; it still does.
    """
    text = SPECS[spec_name].read_text(encoding='utf-8')
    namespace = _eval_header(SPECS[spec_name], variant='release')
    for package in RETIRED_RUNTIME:
        assert package in namespace['NEVER_BUNDLED_PACKAGES']
    assert '*NEVER_BUNDLED_PACKAGES,' in text


@pytest.mark.unit
def test_the_test_hook_exists_and_sets_only_its_marker() -> None:
    """The hook is the mechanism, so a missing file is a silent variant, and
    the retired relations hook must not come back."""
    test_hook = PACKAGING / 'rthook_test_build.py'
    assert test_hook.is_file()
    assert 'sys._wimi_test_build = True' in test_hook.read_text(encoding='utf-8')
    assert not (PACKAGING / 'rthook_relations_build.py').exists()
