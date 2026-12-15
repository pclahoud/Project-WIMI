"""WIMI's icon is wired into both builds and the window (owner 2026-11-21).

The art is two hand-drawn SVGs in assets/; scripts/build_icons.py renders
the .ico, the .icns and the window PNGs. These checks keep the outputs
present and the specs pointing at them, so a missing file fails here
rather than as a default PyInstaller icon in a shipped build."""
from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


def test_the_sources_and_outputs_exist():
    for rel in ("assets/wimi_icon.svg", "assets/wimi_icon_small.svg",
                "assets/wimi.ico", "assets/wimi.icns",
                "src/assets/icon_16.png", "src/assets/icon_32.png",
                "src/assets/icon_64.png", "src/assets/icon_256.png"):
        assert (ROOT / rel).is_file(), rel


def test_the_ico_carries_every_windows_size():
    from PIL import Image
    sizes = set(Image.open(ROOT / "assets" / "wimi.ico").info["sizes"])
    assert {(s, s) for s in (16, 24, 32, 48, 64, 128, 256)} <= sizes


def test_the_small_sizes_use_the_simplified_drawing():
    """16 px in the .ico is the small SVG's rendering, not the full one."""
    from PIL import Image, ImageChops
    ico = Image.open(ROOT / "assets" / "wimi.ico")
    ico.size = (16, 16)
    ico.load()
    window = Image.open(ROOT / "src" / "assets" / "icon_16.png").convert("RGBA")
    assert ImageChops.difference(ico.convert("RGBA"), window).getbbox() is None


@pytest.mark.parametrize("spec, ext, uses", [("wimi.spec", "ico", 1), ("wimi_macos.spec", "icns", 2)])
def test_each_spec_names_the_icon_and_stages_the_window_pngs(spec, ext, uses):
    text = (ROOT / spec).read_text(encoding="utf-8")
    assert text.count(f"icon=str(project_root / 'assets' / 'wimi.{ext}')") == uses
    assert "icon=None" not in text
    assert "(str(src_dir / 'assets'), 'assets')" in text


def test_the_window_reads_the_pngs_from_the_bundle_when_frozen():
    text = (ROOT / "src" / "app" / "main_window.py").read_text(encoding="utf-8")
    assert "Path(sys._MEIPASS) / 'assets'" in text
    assert "icon_{size}.png" in text
