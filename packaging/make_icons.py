"""Make every icon size from the owner's design (packaging/icons/source.png).

Outputs (committed, so packaging needs no image tools):
  packaging/icons/chroma-<N>.png    hicolor sizes for Linux menus, panels and desktops
  packaging/icons/chroma.ico        Windows icon (PNG-compressed entries, Vista+)
  src/chroma/resources/chroma.png   256 px window and taskbar icon used by the app

Run:  .venv/bin/python packaging/make_icons.py
"""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication, QImage  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ICONS = ROOT / "packaging" / "icons"
LINUX_SIZES = (16, 22, 24, 32, 48, 64, 128, 256, 512)
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)


def scaled(img: QImage, n: int) -> QImage:
    return img.scaled(n, n, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)


def png_bytes(img: QImage) -> bytes:
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not img.save(buf, "PNG"):
        raise RuntimeError("PNG encoding failed")
    return bytes(ba.data())


def write_ico(path: Path, images: list[tuple[int, bytes]]) -> None:
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, blobs = b"", b""
    for size, data in images:
        dim = 0 if size >= 256 else size  # 0 means 256 in the ICO format
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        blobs += data
        offset += len(data)
    path.write_bytes(header + entries + blobs)


def main() -> int:
    QGuiApplication(sys.argv)
    src = QImage(str(ICONS / "source.png"))
    if src.isNull() or src.width() != src.height():
        print("packaging/icons/source.png must be a square image", file=sys.stderr)
        return 1
    src = src.convertToFormat(QImage.Format.Format_ARGB32)
    for n in LINUX_SIZES:
        scaled(src, n).save(str(ICONS / f"chroma-{n}.png"), "PNG")
    write_ico(ICONS / "chroma.ico", [(n, png_bytes(scaled(src, n))) for n in ICO_SIZES])
    scaled(src, 256).save(str(ROOT / "src" / "chroma" / "resources" / "chroma.png"), "PNG")
    print("icons written:", ", ".join(f"{n}px" for n in LINUX_SIZES), "+ chroma.ico + resources/chroma.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
