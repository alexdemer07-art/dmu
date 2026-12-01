"""Square transparent PNG → Android adaptive-icon foreground (108dp, 432px).

Crops to the artwork's alpha bounding box, scales it into the 66% safe zone and
centres it on a transparent canvas. Optionally renders a preview on a background
colour so the result can be eyeballed before wiring it into the app.

    py scripts/make_adaptive_icon.py --src icon.png \
        --out client/app/src/main/res/drawable-nodpi/ic_launcher_foreground.png \
        --preview client/icon_preview.png --bg "#FFF8EF"
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw

CANVAS = 432
SAFE = 0.66


def _rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--preview", default=None)
    parser.add_argument("--bg", default="#FFF8EF")
    parser.add_argument("--bg-end", default=None, help="end colour for a vertical gradient preview")
    args = parser.parse_args()

    image = Image.open(args.src).convert("RGBA")
    bbox = image.split()[-1].getbbox()
    if bbox:
        image = image.crop(bbox)

    target = int(CANVAS * SAFE)
    width, height = image.size
    scale = min(target / width, target / height)
    scaled_w = max(1, int(width * scale))
    scaled_h = max(1, int(height * scale))
    image = image.resize((scaled_w, scaled_h), Image.LANCZOS)

    canvas = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    canvas.paste(image, ((CANVAS - scaled_w) // 2, (CANVAS - scaled_h) // 2), image)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, "PNG")

    if args.preview:
        top = _rgb(args.bg)
        bottom = _rgb(args.bg_end) if args.bg_end else top
        background = Image.new("RGBA", (CANVAS, CANVAS))
        draw = ImageDraw.Draw(background)
        for y in range(CANVAS):
            t = y / max(1, CANVAS - 1)
            color = tuple(int(a + (b - a) * t) for a, b in zip(top, bottom))
            draw.line([(0, y), (CANVAS, y)], fill=color + (255,))
        background.alpha_composite(canvas)
        preview = Path(args.preview)
        preview.parent.mkdir(parents=True, exist_ok=True)
        background.convert("RGB").save(preview, "PNG")

    print(f"saved {out} ({CANVAS}x{CANVAS}, content {scaled_w}x{scaled_h}, bbox {bbox})")


if __name__ == "__main__":
    main()
