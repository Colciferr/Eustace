"""Builds fonts/EustaceMono-Regular.ttf: Cascadia Mono plus the 16 pixel-art glyphs Eustace animates while it
works. They were a star until 3.15.0 and are now the bow tie of Eustace's cat (eustace/ui/logo.py), which is why
the names here still say STAR: the settings, the glyph names in the font and the code points have not moved.

    python -m pip install fonttools
    python tools/build_star_font.py path/to/CascadiaMono-Regular.ttf
    python tools/build_star_font.py --redraw      (only draws the sixteen glyphs again, in the font already here)

The base font is the static CascadiaMono-Regular.ttf from a Cascadia Code release
(https://github.com/microsoft/cascadia-code/releases, ttf/static/ in the zip). It is licensed under the SIL
Open Font License 1.1 with the reserved name "Cascadia Code", so the result gets its own family name and
ships with fonts/OFL.txt.

Run this only when the art changes. Eustace itself never needs fontTools: the built font is committed
and installed by "eustace --install-font".

To change the art, edit BOW in eustace/ui/logo.py. Every glyph is generated from it:
  glyph = STAR_BASE + width_index * len(STAR_HEIGHTS) + height_index
Those three constants are repeated in eustace/ui/star.py; tests/test_star.py fails if the two copies disagree or if the
committed font does not match them.
"""
import os
import runpy
import sys

# The art and the way it turns are Eustace's own (eustace/ui/logo.py, which the window draws from too): one pixel
# per character, '#' filled, the same left and right (the spin relies on it) and 7 wide.
_LOGO = runpy.run_path(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eustace", "ui", "logo.py"))
STAR, squeeze = _LOGO["BOW"], _LOGO["turned"]
STAR_BASE = 0xE900            # Private Use Area; clear of the Powerline (E0A0-E0D4) and Nerd Font icon ranges
STAR_WIDTHS = (7, 5, 3, 1)    # pixel widths of the spin frames: face on, turning, turning, edge on
STAR_HEIGHTS = (0, 2, 4, 5)   # pixels above the baseline for the bounce frames
STAR_FONT_FAMILY = "Eustace Mono"
STAR_FONT_FILE = "EustaceMono-Regular.ttf"
PIXELS_PER_CELL = 8           # the star's pixel is 1/8 of the cell width
# The static Cascadia Mono files leave the PANOSE classification empty; the variable Cascadia Mono in the same
# release has this one (the fourth number, 9, means "monospaced"). Copied so that Windows classifies Eustace
# Mono the way it classifies that font. tests/test_star.py checks the result on a real console in CI.
PANOSE = (2, 11, 6, 9, 2, 0, 0, 2, 0, 4)


def outline(rows: list[str]) -> list[list[tuple[int, int]]]:
    """Closed contours around the filled pixels, in pixel units with y up and (0, 0) at the grid's bottom left.
    Filled areas are traced clockwise (TrueType's outer direction), holes come out counter-clockwise, and
    there are no edges between neighbouring pixels, so nothing can show as a seam when the glyph is drawn."""
    h = len(rows)
    edges = set()
    for r, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch != "#":
                continue
            y = h - 1 - r
            for a, b in (((x, y + 1), (x + 1, y + 1)), ((x + 1, y + 1), (x + 1, y)),
                         ((x + 1, y), (x, y)), ((x, y), (x, y + 1))):
                if (b, a) in edges:
                    edges.remove((b, a))   # shared with the neighbouring pixel: not part of the outline
                else:
                    edges.add((a, b))
    out_of: dict = {}
    for a, b in edges:
        out_of.setdefault(a, []).append(b)
    contours = []
    while edges:
        start = min(edges)
        a, b = start
        points = [a]
        while True:
            edges.remove((a, b))
            out_of[a].remove(b)
            if b == start[0]:
                break
            points.append(b)
            dx, dy = b[0] - a[0], b[1] - a[1]
            # Where two pixels touch only at a corner there are two ways on; turning right keeps them as
            # two simple contours instead of one that crosses itself.
            nxt = min(out_of[b], key=lambda n: {(dy, -dx): 0, (dx, dy): 1, (-dy, dx): 2}[(n[0] - b[0], n[1] - b[1])])
            a, b = b, nxt
        # drop points in the middle of a straight run
        n = len(points)
        contours.append([p for i, p in enumerate(points)
                         if (p[0] - points[i - 1][0]) * (points[(i + 1) % n][1] - p[1])
                         != (p[1] - points[i - 1][1]) * (points[(i + 1) % n][0] - p[0])])
    return contours


def glyph_names() -> list[str]:
    return [f"eustace.star.w{w}.h{h}" for w in STAR_WIDTHS for h in STAR_HEIGHTS]


# Box-drawing and block characters (U+2500-U+259F) must meet their neighbours with no gap, or every panel border
# in the classic Windows console shows as separate dashes and bars. Cascadia draws them to end exactly on the
# cell's edges (and hints them), which leaves a faint or empty pixel row or column at many sizes once the cell is
# rounded to whole pixels. Consolas does not have the problem; Windows Terminal hides it by drawing these
# characters itself. Here every point on a cell edge is pushed BOX_OVERSHOOT units past it, and the glyph's
# hinting is dropped, so the ink always runs off the cell and is cut at its edge.
BOX_FIRST, BOX_LAST = 0x2500, 0x259F
BOX_SKIP = {0x2591, 0x2592, 0x2593}   # shades are dot patterns, not shapes that touch their neighbours
BOX_OVERSHOOT = 256                   # more than one pixel at any size the console offers (1/8 em)
BOX_NOTE = "box drawing refitted"
GLYPHS_NOTE = "Eustace animation glyphs"


def fit_box_glyphs(font) -> int:
    """Extends the box-drawing and block glyphs past the cell on every side they touch. Safe to run twice.
    Returns how many glyphs it covers."""
    from fontTools.ttLib.tables import ttProgram

    glyf, hmtx, os2 = font["glyf"], font["hmtx"], font["OS/2"]
    cmap = font.getBestCmap()
    top, bottom = os2.usWinAscent, -os2.usWinDescent
    count = 0
    for cp in range(BOX_FIRST, BOX_LAST + 1):
        name = cmap.get(cp)
        if name is None or cp in BOX_SKIP:
            continue
        glyph = glyf[name]
        if glyph.isComposite() or glyph.numberOfContours <= 0:
            continue
        cell = hmtx[name][0]
        coords = glyph.coordinates
        for i, (x, y) in enumerate(coords):
            x = -BOX_OVERSHOOT if x <= 0 else cell + BOX_OVERSHOOT if x >= cell else x
            y = top + BOX_OVERSHOOT if y >= top else bottom - BOX_OVERSHOOT if y <= bottom else y
            coords[i] = (x, y)
        glyph.program = ttProgram.Program()
        glyph.program.fromBytecode(b"")
        glyph.recalcBounds(glyf)
        hmtx[name] = (cell, glyph.xMin)
        count += 1
    return count


def refit(path: str) -> int:
    """Applies fit_box_glyphs to an already built Eustace Mono (the Cascadia file is not needed for this)."""
    from fontTools.ttLib import TTFont

    font = TTFont(path, recalcTimestamp=False)
    count = fit_box_glyphs(font)
    for record in list(font["name"].names):
        if record.nameID == 5 and BOX_NOTE not in record.toUnicode():
            font["name"].setName(f"{record.toUnicode()}; {BOX_NOTE}", 5, record.platformID, record.platEncID, record.langID)
    font.save(path)
    return count


def draw_glyphs(font, cell: int, px: int) -> None:
    """Draws the sixteen glyphs from STAR into the font: new ones in a font that has none, over the old ones in
    a font that has them."""
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    names = glyph_names()
    i = 0
    for w in STAR_WIDTHS:
        rows = squeeze(STAR, w)
        left = (cell - w * px) // 2
        for h in STAR_HEIGHTS:
            pen = TTGlyphPen(None)
            for contour in outline(rows):
                pts = [(left + x * px, (h + y) * px) for x, y in contour]
                pen.moveTo(pts[0])
                for p in pts[1:]:
                    pen.lineTo(p)
                pen.closePath()
            name = names[i]
            font["glyf"][name] = pen.glyph()   # also appends a new name to the glyph order
            font["hmtx"][name] = (cell, left + min(x for c in outline(rows) for x, _ in c) * px)
            for table in font["cmap"].tables:
                if table.isUnicode():
                    table.cmap[STAR_BASE + i] = name
            i += 1


def redraw(path: str) -> int:
    """Draws the sixteen glyphs again in an already built Eustace Mono (the Cascadia file is not needed for
    this), and says so in the font's own description. Returns how many it drew."""
    from fontTools.ttLib import TTFont

    if any(row != row[::-1] for row in STAR) or len({len(row) for row in STAR}) != 1:
        raise SystemExit("STAR must be rectangular and left-right symmetric.")
    font = TTFont(path, recalcTimestamp=False)
    names = glyph_names()
    missing = [name for name in names if name not in font["glyf"].glyphs]
    if missing:
        raise SystemExit(f"{path} has no {missing[0]}: build it from the Cascadia file first.")
    cell = font["hmtx"][names[0]][0]
    draw_glyphs(font, cell, cell // PIXELS_PER_CELL)
    for record in list(font["name"].names):
        said = record.toUnicode()
        for old, new in (("Eustace star glyphs", GLYPHS_NOTE), ("sixteen pixel-star glyphs", "sixteen pixel-art glyphs")):
            said = said.replace(old, new)
        if said != record.toUnicode():
            font["name"].setName(said, record.nameID, record.platformID, record.platEncID, record.langID)
    font.save(path)
    return len(names)


def build(base_path: str, out_path: str) -> None:
    from fontTools.ttLib import TTFont

    if any(row != row[::-1] for row in STAR) or len({len(row) for row in STAR}) != 1:
        raise SystemExit("STAR must be rectangular and left-right symmetric.")
    font = TTFont(base_path, recalcTimestamp=False)
    advances = {adv for adv, _ in font["hmtx"].metrics.values() if adv}
    if len(advances) != 1 or not font["post"].isFixedPitch:
        raise SystemExit("The base font is not monospaced.")
    cell = advances.pop()
    px = cell // PIXELS_PER_CELL
    top = (max(STAR_HEIGHTS) + len(STAR)) * px
    if top > font["hhea"].ascent:
        raise SystemExit(f"The highest bounce frame ({top}) would be cut off above the ascender ({font['hhea'].ascent}).")
    taken = [cp for cp in font.getBestCmap() if STAR_BASE <= cp < STAR_BASE + len(glyph_names())]
    if taken:
        raise SystemExit(f"The base font already uses {', '.join(hex(c) for c in taken)}.")

    draw_glyphs(font, cell, px)
    names = glyph_names()
    font["OS/2"].ulUnicodeRange2 |= 1 << (60 - 32)   # Private Use Area
    fit_box_glyphs(font)
    for field, value in zip(("bFamilyType", "bSerifStyle", "bWeight", "bProportion", "bContrast", "bStrokeVariation",
                             "bArmStyle", "bLetterForm", "bMidline", "bXHeight"), PANOSE):
        setattr(font["OS/2"].panose, field, value)

    base_family = font["name"].getDebugName(1)
    base_version = font["name"].getDebugName(5)
    ps_name = STAR_FONT_FILE.rsplit(".", 1)[0]
    for name_id, value in (
        (1, STAR_FONT_FAMILY), (2, "Regular"), (4, STAR_FONT_FAMILY), (6, ps_name),
        (3, f"{ps_name};Eustace;derived from {base_family}"),
        (5, f"{base_version}; {GLYPHS_NOTE} U+{STAR_BASE:04X}-U+{STAR_BASE + len(names) - 1:04X}; {BOX_NOTE}"),
        (10, f"{base_family} with sixteen pixel-art glyphs added in the Private Use Area for the Eustace CLI. "
             "Not a Microsoft release."),
        (13, "This Font Software is licensed under the SIL Open Font License, Version 1.1."),
    ):
        font["name"].setName(value, name_id, 3, 1, 0x409)
        font["name"].setName(value, name_id, 1, 0, 0)
    for stale in (16, 17, 21, 22):   # typographic family names would still say Cascadia
        font["name"].removeNames(nameID=stale)
    if "DSIG" in font:
        del font["DSIG"]             # the signature covers the original bytes only
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    font.save(out_path)


if __name__ == "__main__":
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    target = os.path.join(here, "fonts", STAR_FONT_FILE)
    if sys.argv[1:] == ["--refit"]:   # only redo the box-drawing fix on the font already in the repository
        print(f"Refitted {refit(target)} box-drawing glyphs in {target}")
        raise SystemExit(0)
    if sys.argv[1:] == ["--redraw"]:  # only draw the sixteen glyphs again in the font already in the repository
        print(f"Drew {redraw(target)} glyphs again in {target}")
        raise SystemExit(0)
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    build(sys.argv[1], target)
    print(f"Wrote {target}")
