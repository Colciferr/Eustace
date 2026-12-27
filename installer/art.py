"""Draws the two pictures on the installer's pages from Eustace's icon: the panel down the left side of the first
and last page, and the strip across the top of the others. Run by installer/build.py with the Python it has just
filled, which has Pillow.

    python installer/art.py fonts/eustace.ico out_folder

The sizes are the ones Windows Installer's pages are drawn for; text is laid over the white part in black."""
import os
import sys

from PIL import Image

PAGE, PANEL, STRIP = (493, 312), 164, (493, 58)


def main(icon_file: str, out: str) -> None:
    icon = Image.open(icon_file)
    icon.size = max(icon.info.get("sizes", {icon.size}))   # an .ico holds several sizes: the largest
    icon = icon.convert("RGBA")
    dark = icon.getpixel((icon.width // 2, icon.height // 12))[:3]   # the icon's own background

    page = Image.new("RGB", PAGE, "white")
    page.paste(dark, (0, 0, PANEL, PAGE[1]))
    star = icon.resize((120, 120), Image.LANCZOS)
    page.paste(star, ((PANEL - 120) // 2, 84), star)
    page.save(os.path.join(out, "dialog.bmp"))

    strip = Image.new("RGB", STRIP, "white")
    small = icon.resize((44, 44), Image.LANCZOS)
    strip.paste(small, (STRIP[0] - 44 - 10, 7), small)
    strip.save(os.path.join(out, "banner.bmp"))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
