"""Draws the two pictures on the installer's pages from Eustace's logo (eustace/ui/logo.py): the panel down the
left side of the first and last page (the sitting cat with the name under it), and the strip across the top of
the others (the head). Run by installer/build.py with the Python it has just filled, which has Pillow.

    python installer/art.py out_folder

The logo is pixel art, so nothing here is resized except by a whole number: the panel takes the icon's 64 pixel
drawing at twice its size and the strip takes the head as drawn for 48 pixels. A smooth resize of the largest picture,
which is what a photograph would get, turns the cat's pixels to a blur.

The sizes are the ones Windows Installer's pages are drawn for; text is laid over the white part in black."""
import io
import os
import runpy
import sys

from PIL import Image

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE, PANEL, STRIP = (493, 312), 164, (493, 58)
CAT, CAT_TIMES, HEAD, NAME_TIMES = 64, 2, 48, 4   # which of the icon's drawings, and how many times their size
LINE = "#d9d9d9"                                  # between the panel and the page's words


def main(out: str) -> None:
    logo = runpy.run_path(os.path.join(REPO, "eustace", "ui", "logo.py"))   # as a file: it uses nothing of Eustace
    picture = lambda rows, times: Image.open(io.BytesIO(logo["png"](rows, times))).convert("RGBA")

    page = Image.new("RGB", PAGE, "white")
    page.paste(LINE, (PANEL - 1, 0, PANEL, PAGE[1]))
    cat, name = picture(logo["icon"](CAT), CAT_TIMES), picture(logo["NAME"], NAME_TIMES)
    top = (PAGE[1] - cat.height - 24 - name.height) // 2
    page.paste(cat, ((PANEL - cat.width) // 2, top), cat)
    page.paste(name, ((PANEL - name.width) // 2, top + cat.height + 24), name)
    page.save(os.path.join(out, "dialog.bmp"))

    strip = Image.new("RGB", STRIP, "white")
    head = picture(logo["head"](HEAD), 1)
    strip.paste(head, (STRIP[0] - HEAD - 8, (STRIP[1] - HEAD) // 2), head)
    strip.save(os.path.join(out, "banner.bmp"))


if __name__ == "__main__":
    main(sys.argv[1])
