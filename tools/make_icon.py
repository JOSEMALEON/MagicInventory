"""Build assets/app_icon.ico from assets/app_icon.svg.

Run from the project root after editing the SVG:
    python tools/make_icon.py

The .ico holds PNG images at every size Windows asks for (16-256 px),
rendered with Qt, so no extra dependency is needed.
"""

import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parent.parent
SVG_PATH = ROOT / "assets" / "app_icon.svg"
ICO_PATH = ROOT / "assets" / "app_icon.ico"

SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def render_png(renderer, size):

    image = QImage(size, size, QImage.Format_ARGB32)
    image.fill(Qt.transparent)

    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    renderer.render(painter)
    painter.end()

    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data)


def build_ico():

    app = QGuiApplication(sys.argv)  # noqa: F841 (Qt needs an app to render)
    renderer = QSvgRenderer(str(SVG_PATH))
    images = [render_png(renderer, size) for size in SIZES]

    # ICO header + one 16-byte directory entry per image, then the PNG data.
    # A width/height of 0 in the directory means 256.
    header = struct.pack("<HHH", 0, 1, len(SIZES))
    offset = len(header) + 16 * len(SIZES)
    directory = b""

    for size, data in zip(SIZES, images):
        directory += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)

    ICO_PATH.write_bytes(header + directory + b"".join(images))
    print(f"Saved {ICO_PATH} ({len(SIZES)} sizes)")


if __name__ == "__main__":
    build_ico()
