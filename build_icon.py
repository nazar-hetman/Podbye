"""Render Podbye's Windows .ico and PNG exports from the Cycle SVG sources.

Each ICO frame is drawn from vector at its own size rather than scaled down
from one large raster: 32 px and below use the heavier small-size drawing so
the loop and leaf survive. Run branding/cycle/generate.py first if the SVGs
changed, then:  .venv\\Scripts\\python.exe build_icon.py
"""
import os
import struct
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = os.path.dirname(os.path.abspath(__file__))
CYCLE = os.path.join(ROOT, "branding", "cycle")
TILE = os.path.join(CYCLE, "podbye-cycle-tile.svg")
TILE_SMALL = os.path.join(CYCLE, "podbye-cycle-tile-small.svg")
MARK = os.path.join(ROOT, "app", "assets", "logo.svg")
OUT_ICO = os.path.join(ROOT, "app", "assets", "podbye.ico")
OUT_PNG = os.path.join(CYCLE, "png")

ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
PNG_SIZES = (16, 24, 32, 48, 64, 128, 256, 512, 1024)
SMALL_MAX = 32
# Text colours of the Forest and Paper themes, for the transparent mark.
MARK_INKS = {"on-dark": "#D9E1DB", "on-light": "#232621"}


def _render(svg_text: str, width: int, height: int) -> QImage:
    renderer = QSvgRenderer(QByteArray(svg_text.encode("utf-8")))
    if not renderer.isValid():
        raise SystemExit("invalid SVG")
    img = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.Antialiasing, True)
    renderer.render(painter, QRectF(0, 0, width, height))
    painter.end()
    return img


def _tile(size: int) -> QImage:
    path = TILE_SMALL if size <= SMALL_MAX else TILE
    with open(path, encoding="utf-8") as fh:
        return _render(fh.read(), size, size)


def _png_bytes(img: QImage) -> bytes:
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QBuffer.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(ba.data())


def write_ico() -> None:
    frames = [(s, _png_bytes(_tile(s))) for s in ICO_SIZES]
    with open(OUT_ICO, "wb") as f:
        f.write(struct.pack("<HHH", 0, 1, len(frames)))  # ICONDIR
        offset = 6 + 16 * len(frames)
        for s, data in frames:
            dim = 0 if s >= 256 else s
            f.write(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset))
            offset += len(data)
        for _, data in frames:
            f.write(data)
    print(f"wrote {os.path.relpath(OUT_ICO, ROOT)} ({len(frames)} sizes)")


def write_pngs() -> None:
    os.makedirs(OUT_PNG, exist_ok=True)
    for s in PNG_SIZES:
        _tile(s).save(os.path.join(OUT_PNG, f"podbye-cycle-{s}.png"))
    with open(MARK, encoding="utf-8") as fh:
        mark = fh.read()
    renderer = QSvgRenderer(QByteArray(mark.encode("utf-8")))
    vb = renderer.viewBoxF()
    for name, ink in MARK_INKS.items():
        w = 1024
        h = round(w * vb.height() / vb.width())
        _render(mark.replace("currentColor", ink), w, h).save(
            os.path.join(OUT_PNG, f"podbye-cycle-mark-{name}.png"))
    print(f"wrote {os.path.relpath(OUT_PNG, ROOT)}")


def main() -> None:
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    write_ico()
    write_pngs()
    del app


if __name__ == "__main__":
    main()
