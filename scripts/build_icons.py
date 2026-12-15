"""Regenerate WIMI's icon files from the two SVG sources in assets/.

    python scripts/build_icons.py

The full drawing (assets/wimi_icon.svg) is used at 48 px and up, and the
simplified one (assets/wimi_icon_small.svg) at 32 px and below, where the
smile, the nose and the hat seam would only be noise. Writes:

- assets/wimi.ico   (Windows: 16, 24, 32, 48, 64, 128, 256)
- assets/wimi.icns  (macOS: 16 to 1024)
- src/assets/icon_<n>.png (the window icon, read by MainWindow)

Rendering uses Qt's own SVG renderer, which the app already ships, so no
new dependency is needed. Re-run after editing either SVG and commit the
outputs; tests/test_app_icon.py checks they exist and the specs use them.
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FULL = ROOT / "assets" / "wimi_icon.svg"
SMALL = ROOT / "assets" / "wimi_icon_small.svg"
SMALL_MAX = 32
WINDOW_SIZES = (16, 32, 64, 256)


def render(size: int):
    from PIL import Image
    from PyQt6.QtCore import QBuffer, QIODevice, QRectF
    from PyQt6.QtGui import QImage, QPainter
    from PyQt6.QtSvg import QSvgRenderer
    svg = SMALL if size <= SMALL_MAX else FULL
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(0)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(str(svg)).render(painter, QRectF(0, 0, size, size))
    painter.end()
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return Image.open(io.BytesIO(bytes(buf.data()))).convert("RGBA")


def main() -> int:
    from PyQt6.QtGui import QGuiApplication
    app = QGuiApplication(sys.argv[:1] + ["-platform", "offscreen"])  # noqa: F841
    ico_sizes = [16, 24, 32, 48, 64, 128, 256]
    images = {s: render(s) for s in sorted(set(ico_sizes) | {512, 1024} | set(WINDOW_SIZES))}
    largest = images[256]
    largest.save(ROOT / "assets" / "wimi.ico", format="ICO",
                 sizes=[(s, s) for s in ico_sizes],
                 append_images=[images[s] for s in ico_sizes if s != 256])
    images[1024].save(ROOT / "assets" / "wimi.icns", format="ICNS",
                      append_images=[images[s] for s in (16, 32, 64, 128, 256, 512)])
    for s in WINDOW_SIZES:
        images[s].save(ROOT / "src" / "assets" / f"icon_{s}.png")
    print("icons written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
