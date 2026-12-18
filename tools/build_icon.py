"""Builds fonts/eustace.ico, the icon of the desktop and Start menu shortcut (eustace --shortcut): a four-pointed
star in the view's accent color on its panel color.

    python -m pip install pillow
    python tools/build_icon.py

Run this only when the icon changes. Eustace itself never needs Pillow: the built icon is committed.
"""
import math
import os

from PIL import Image, ImageDraw

GROUND, STAR = "#1f1f23", "#74b4e4"   # ui.screen.THEME "panel" and "blue"
SIZES = (16, 24, 32, 48, 64, 256)


def picture(size: int) -> Image.Image:
    big = size * 8   # drawn large and scaled down, for smooth edges
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([0, 0, big - 1, big - 1], radius=big * 0.2, fill=GROUND)
    middle, points = big / 2, []
    for i in range(8):
        angle, reach = i * math.pi / 4 - math.pi / 2, big * (0.40 if i % 2 == 0 else 0.11)
        points.append((middle + reach * math.cos(angle), middle + reach * math.sin(angle)))
    draw.polygon(points, fill=STAR)
    return image.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fonts", "eustace.ico")
    picture(max(SIZES)).save(out, sizes=[(s, s) for s in SIZES])
    print("wrote", out)
