"""Иконки PWA без Pillow: минимальный PNG на zlib + struct.

Зачем свой генератор: на VPS не нужна ни одна библиотека ради двух картинок,
а `Pillow` — это десятки мегабайт и лишний слой сборки. PNG здесь простейший:
RGBA, без интерлейса, сжатие zlib. Рисуем вручную по пикселям — 512×512 это
262 тысячи операций, для скрипта, который запускают раз в жизни, нормально.

Запуск (из каталога core/):
    python scripts/make_icons.py            # перезапишет web/icons/*.png
    python scripts/make_icons.py --check    # только проверить размеры файлов
"""

from __future__ import annotations

import argparse
import struct
import sys
import zlib
from pathlib import Path

# Палитра та же, что в CSS веб-клиента: тёмный фон и фиолетовый акцент.
BACKGROUND = (15, 17, 21, 255)      # #0f1115
ACCENT = (124, 92, 255, 255)        # #7c5cff
ACCENT_DIM = (42, 35, 80, 255)      # #2a2350

SIZES = (192, 512)
ICONS_DIR = Path(__file__).resolve().parent.parent / "web" / "icons"


def _chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def png_bytes(width: int, height: int, pixels: bytes) -> bytes:
    """Готовый PNG из сырых RGBA-байт (по 4 на пиксель, построчно)."""
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    # Каждая строка начинается с байта фильтра 0 (None): сжатие всё равно съест
    # однотонную заливку, а фильтры усложняют код без выигрыша.
    stride = width * 4
    raw = b"".join(
        b"\x00" + pixels[row * stride : (row + 1) * stride] for row in range(height)
    )
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(raw, 9))
        + _chunk(b"IEND", b"")
    )


def render(size: int) -> bytes:
    """Тёмный квадрат, фиолетовый круг-пластинка и тёмное отверстие в центре.

    Круг держим в пределах 80% площади: столько требует маска Android
    (maskable icon), иначе система обрежет края сама и по-своему.
    """
    center = size / 2
    outer = size * 0.40
    inner = size * 0.12
    ring = size * 0.035

    rows = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            dx = x + 0.5 - center
            dy = y + 0.5 - center
            distance = (dx * dx + dy * dy) ** 0.5

            if distance <= inner:
                color = BACKGROUND
            elif distance <= inner + ring:
                color = ACCENT_DIM
            elif distance <= outer:
                color = ACCENT
            else:
                color = BACKGROUND
            row += bytes(color)
        rows.append(bytes(row))

    return png_bytes(size, size, b"".join(rows))


def write_icons(icons_dir: Path = ICONS_DIR) -> list[Path]:
    icons_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for size in SIZES:
        path = icons_dir / f"icon-{size}.png"
        path.write_bytes(render(size))
        written.append(path)
    return written


def check_icons(icons_dir: Path = ICONS_DIR) -> list[str]:
    """Проверяет, что файлы есть и что в IHDR записан нужный размер."""
    problems = []
    for size in SIZES:
        path = icons_dir / f"icon-{size}.png"
        if not path.is_file():
            problems.append(f"нет файла {path.name}")
            continue
        data = path.read_bytes()
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            problems.append(f"{path.name}: не PNG")
            continue
        width, height = struct.unpack(">II", data[16:24])
        if (width, height) != (size, size):
            problems.append(f"{path.name}: {width}x{height} вместо {size}x{size}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Иконки PWA для веб-клиента DMU")
    parser.add_argument("--check", action="store_true", help="только проверить готовые файлы")
    args = parser.parse_args(argv)

    if args.check:
        problems = check_icons()
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0

    for path in write_icons():
        print(f"{path} — {path.stat().st_size} байт")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
