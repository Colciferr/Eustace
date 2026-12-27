"""Eustace's logo: a tuxedo cat with a bow tie, drawn by hand as pixel art. Every picture of it comes from the
grids in this file: the icon (tools/build_icon.py writes fonts/eustace.ico from icon()), the installer's pages
(installer/art.py), and in Eustace's own window the head and the name in the top row, the window's own icon, the
bow tie that turns while Eustace works, and the short animation when Eustace starts.

A grid is a tuple of rows, one character to a pixel: '#' black, 'o' white, 'g' grey, '.' nothing. Pixel art
survives only when a pixel of the drawing is a whole number of pixels on the screen, so nothing here is ever
scaled by anything but a whole number, and each icon size has its own picture instead of a shrunk copy of the
largest: the sitting cat is 48 pixels high, so it is the icon from 48 pixels up (the desktop's sizes), and below
that the head alone is shown (the taskbar's and the title bar's sizes).

This module is loaded with the window (eustace.LAZY_MODULES) and by the two build scripts, which run it as a
file. It uses nothing of Eustace and nothing outside the standard library.
"""
import struct
import zlib

BLACK, WHITE, GREY = (0, 0, 0, 255), (255, 255, 255, 255), (128, 128, 128, 255)
INK = {"#": BLACK, "o": WHITE, "g": GREY, ".": (0, 0, 0, 0)}

# The sitting cat, 43 by 48. Its bow tie's wings step 6, 6, 4, 4, 2 on the way in to the knot.
CAT = (
    "....##.............##......................",
    "....###............###.....................",
    "....#o##..........##o#.....................",
    "....#oo###......###oo#.....................",
    "....#ooo##########ooo#.....................",
    "....#oo############oo#.....................",
    "....#o##############o#.....................",
    "....######o###########.....................",
    "....#####ooo##########.....................",
    "....#####ooo##########.....................",
    "...##o#o#ooo#o#o#######....................",
    "...##o#o#ooo#o#o#######....................",
    "...######ooo###########....................",
    "######oo###ooooooooo###....................",
    "...###ooo#ooooo########....................",
    "...###ooo#ooooooo#####................####.",
    "##..##o##o##ooo##ooo##...............######",
    ".....#oooooooooo######..............#######",
    "......#ooooooooo####oo#.............######.",
    ".....##.......#####oo###...........#####...",
    ".....####.#.#####oo######..........####....",
    ".....###########o#########.........####....",
    ".....###########o###########.......####....",
    ".....####.#.####o############......####....",
    ".....##.......##o#############.....#####...",
    "......#..........##############....#####...",
    "......#.........################...######..",
    "......#.........#################...#####..",
    "......#........##################....####..",
    "......#.......####################...#####.",
    "......##.....#####################....####.",
    ".......#.....######################...#####",
    ".......##....######################...#####",
    ".......##....############ooo########...####",
    "........##....######o###o###########...####",
    "........###...######o##o############...####",
    "........#####.#####o##o#############...####",
    "........#####.#####o##o#############...####",
    ".........####.#####o##o#############..#####",
    ".........####.#####o##o#############..####.",
    ".........####.####o###o#############.#####.",
    ".........####.####o###o###################.",
    ".........####.####o###o##################..",
    ".........####.###o#####o################...",
    ".......##########o#####################....",
    "......##oo##oooo#####ooooo###########......",
    "......#ooo##ooooo###ooooooo########........",
    ".......##########..##############..........",
)

# The head, 12 by 11, and the same with whiskers, 14 by 12.
HEAD = (
    "##........##",
    "#o#......#o#",
    "#oo#....#oo#",
    "#oo######oo#",
    "#o########o#",
    "#####oo#####",
    "##oo#oo#oo##",
    "##o##oo##o##",
    "####o##o####",
    ".#oooooooo#.",
    "..########..",
)
HEAD_WHISKERS = (
    ".##........##.",
    ".#o#......#o#.",
    ".#oo#....#oo#.",
    ".#oo######oo#.",
    ".#o########o#.",
    ".#####oo#####.",
    ".##oo#oo#oo##.",
    ".##o##oo##o##.",
    "#o###o##o###o#",
    ".###oooooo###.",
    "#o#oooooooo#o#",
    "...########...",
)

# A bow tie reads as one only when its wings narrow toward the knot; two blocks and a bar read as a dumbbell.
# Three rows cannot hold that step in black and white, so the smallest one makes it with a grey pixel.
BOW_16 = ("#g..g#", "######", "#g..g#")
BOW_24 = ("##......##", "####..####", "##########", "####..####", "##......##")
BOW_32 = ("###......###", "#####..#####", "############", "#####..#####", "###......###")
BOW_48 = (
    "##................##",
    "####............####",
    "######..####..######",
    "####################",
    "####################",
    "####################",
    "######..####..######",
    "####............####",
    "##................##",
)

# The bow tie on its own, 7 by 7: what turns and bounces while Eustace works. Eustace's window draws it from
# here, and tools/build_star_font.py draws the same frames into the Eustace Mono font for the terminal. It must
# be the same left and right: the turn relies on it.
BOW = ("#.....#", "##...##", "###.###", "#######", "###.###", "##...##", "#.....#")


def turned(rows, width: int) -> list:
    """The grid narrowed to `width` columns the way an old sprite turns: columns are folded toward the centre
    (a pixel survives if any column folded onto it had one), so the result stays symmetric and keeps its height."""
    full = len(rows[0])
    if width == full:
        return list(rows)
    half, new_half = (full - 1) / 2, (width - 1) / 2
    out = []
    for row in rows:
        cells = ["."] * width
        for c, ch in enumerate(row):
            if ch == "#":
                d = c - half
                # round half up, on the distance from the centre, so both sides fold the same way
                folded = int(abs(d) * new_half / half + 0.5) if half else 0
                cells[int(new_half + (folded if d > 0 else -folded))] = "#"
        out.append("".join(cells))
    return out


# The name, in the logo's own letters: four pixels wide and five tall, the t three wide and seven tall, one pixel apart.
LETTERS = {
    "e": ("....", "....", ".##.", "#..#", "####", "#...", ".##."),
    "u": ("....", "....", "#..#", "#..#", "#..#", "#..#", ".###"),
    "s": ("....", "....", ".###", "#...", ".##.", "...#", "###."),
    "t": (".#.", ".#.", "###", ".#.", ".#.", ".#.", "..#"),
    "a": ("....", "....", ".##.", "...#", ".###", "#..#", ".###"),
    "c": ("....", "....", ".##.", "#..#", "#...", "#..#", ".##."),
}
NAME = tuple(".".join(LETTERS[ch][y] for ch in "eustace") for y in range(7))   # 33 by 7

# The sizes Windows asks an icon file for at 100, 125, 150 and 200 percent: 16, 20, 24 and 32 for a title bar,
# 24, 30, 36 and 48 for the taskbar, 32, 40, 48 and 64 for Start, 48, 60, 72 and 96 for the desktop. A size
# that is missing is made by Windows from a larger one with smoothing, which blurs pixel art.
ICON_SIZES = (16, 20, 24, 30, 32, 36, 40, 48, 60, 64, 72, 96, 256)


def scaled(rows, k: int) -> list:
    """The grid with every pixel k by k."""
    return ["".join(ch * k for ch in row) for row in rows for _ in range(k)]


def stacked(head, gap: int, bow) -> list:
    """A head, gap empty rows, and a bow tie centred under it."""
    width = len(head[0])
    left = (width - len(bow[0])) // 2
    return list(head) + ["." * width] * gap + ["." * left + row + "." * (width - len(row) - left) for row in bow]


def tile(n: int, frame: bool = True) -> list:
    """A white square n by n with its corners cut round, and a black line around it as in the drawing. The
    tile is what keeps a black cat visible on a dark taskbar."""
    steps = (4, 2, 1, 1) if n >= 40 else (2, 1) if n >= 20 else (1,)

    def inside(x: int, y: int) -> bool:
        x, y = min(x, n - 1 - x), min(y, n - 1 - y)
        return 0 <= x and 0 <= y and not (y < len(steps) and x < steps[y])

    edge = lambda x, y: any(not inside(x + dx, y + dy) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))
    return ["".join("." if not inside(x, y) else "#" if frame and edge(x, y) else "o" for x in range(n)) for y in range(n)]


def on_tile(art, n: int, frame: bool = True) -> list:
    """The drawing in the middle of a tile; where the drawing has nothing, the tile shows."""
    rows = [list(row) for row in tile(n, frame)]
    left, top = (n - len(art[0])) // 2, (n - len(art) + 1) // 2
    for y, row in enumerate(art):
        for x, ch in enumerate(row):
            if ch != ".":
                rows[top + y][left + x] = ch
    return ["".join(row) for row in rows]


def head(size: int) -> list:
    """The head on its tile, for a place `size` pixels square: drawn for 16, 24, 32 and 48, and for a size
    between two of those the smaller one's drawing with more room around it."""
    if size < 16:
        raise ValueError(f"no drawing for {size} pixels")
    if size < 24:
        return on_tile(stacked(HEAD, 1, BOW_16), size, frame=size >= 20)   # at 16 a frame would take two of sixteen columns
    if size < 32:
        return on_tile(stacked(HEAD_WHISKERS, 1, BOW_24), size)
    if size < 48:
        return on_tile(stacked(scaled(HEAD, 2), 1, BOW_32), size)
    return on_tile(stacked(scaled(HEAD, 3), 2, BOW_48), size)


def icon(size: int) -> list:
    """The picture for one size of the icon: the head below 48 pixels, the sitting cat from there up. At 48 (and
    at 96, the same with each pixel twice) the cat is as high as the tile, so the tile has no line around it;
    256 is the 64 picture with each pixel four times."""
    if size < 48:
        return head(size)
    if size % 64 == 0:
        return scaled(on_tile(CAT, 64), size // 64)
    if size % 48 == 0:
        return scaled(on_tile(CAT, 48, frame=False), size // 48)
    return on_tile(CAT, size)


# ---- the animation when Eustace starts: the cat lifts a front paw, licks it, and winks -----------------

def _changed(rows, cells: dict) -> list:
    grid = [list(row) for row in rows]
    for (x, y), ch in cells.items():
        if 0 <= y < len(grid) and 0 <= x < len(grid[0]):
            grid[y][x] = ch
    return ["".join(row) for row in grid]


def _box(x0: int, y0: int, x1: int, y1: int, ch: str) -> dict:
    return {(x, y): ch for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)}


_EYES_SHUT = {**_box(5, 10, 7, 10, "#"), **_box(13, 10, 15, 10, "#"), **_box(5, 11, 7, 11, "o"), **_box(13, 11, 15, 11, "o")}
_WINK = {**_box(13, 10, 15, 10, "#"), **_box(13, 11, 15, 11, "o")}


def _head_moved(rows, dx: int, dy: int) -> list:
    """The cat with its head (rows 0 to 17 left of the back, and the chin) moved, in front of the bow tie."""
    head = {(x, y): rows[y][x] for y in range(18) for x in range(23) if rows[y][x] != "."}
    head.update({(x, 18): rows[18][x] for x in range(6, 20)})
    cells = {at: "." for at in head}
    cells.update(_box(15, 15, 21, 18, "#"))   # the neck behind the head stays black
    cells.update({(x + dx, y + dy): ch for (x, y), ch in head.items()})
    return _changed(rows, cells)


def _leg_lifted() -> dict:
    """The near front leg off the floor: all of it below the elbow goes, and the elbow gets a round underside."""
    return {**_box(8, 37, 12, 43, "."), **_box(6, 44, 9, 47, "."), **_box(9, 37, 11, 37, "#")}


def _paw(x0: int, y0: int, closed: bool = False) -> dict:
    """A white paw seven wide hanging from a bent wrist: a round top, and two toe lines rising from its lower edge."""
    cells = {**_box(x0 + 1, y0, x0 + 5, y0, "#"), **_box(x0, y0 + 1, x0 + 6, y0 + 4, "#"), **_box(x0 + 1, y0 + 1, x0 + 5, y0 + 4, "o"),
             **_box(x0 + 2, y0 + 3, x0 + 2, y0 + 4, "#"), **_box(x0 + 4, y0 + 3, x0 + 4, y0 + 4, "#")}
    cells.update(_box(x0 + (1 if closed else 0), y0 + 5, x0 + (5 if closed else 6), y0 + 5, "#"))
    return cells


def _licking(paw_top: int, dx: int, dy: int) -> list:
    """Paw at the mouth, eyes shut, the head down to it. The arm is one band from the elbow up to the wrist; it
    passes in front of the bow tie's near wing, with a white line between it and the knot."""
    cells = _leg_lifted()
    for y in range(paw_top + 6, 37):
        left = 4 + min(4, max(0, round((y - 20) * 4 / 13)))
        cells.update(_box(left, y, left + 4, y, "#"))
    cells.update(_box(9, 19, 9, 24, "."))
    cells.update(_box(3, 19, 3, 24, "."))
    cells.update(_paw(3, paw_top))
    return _changed(_head_moved(_changed(CAT, _EYES_SHUT), dx, dy), cells)


def _lifting() -> list:
    """Halfway: the paw held forward off the floor, the forearm level, the head starting down."""
    return _changed(_head_moved(CAT, 0, 1), {**_leg_lifted(), **_box(7, 30, 12, 35, "#"), **_paw(1, 27, closed=True)})


def poses() -> dict:
    """The cat's poses for the animation, each on the 64 pixel tile."""
    cats = {"sit": CAT, "lift": _lifting(), "lick_a": _licking(16, -1, 1), "lick_b": _licking(17, -1, 3), "wink": _changed(CAT, _WINK)}
    return {name: on_tile(cat, 64) for name, cat in cats.items()}


FRAME_SECONDS = 0.05
# (pose, frames): the cat sits, lifts the paw, licks twice, puts it down, winks.
CAT_STEPS = (("sit", 2), ("lift", 1), ("lick_a", 2), ("lick_b", 2), ("lick_a", 2), ("lick_b", 2), ("lift", 1), ("sit", 2), ("wink", 4), ("sit", 1))
# Then the tile shrinks on its way to the top row's corner, a frame each: the cat at 2 and at 1 times, then the
# head's own drawings, head() (drawing size, times). The last one is the size that stays in the top row.
SHRINK_STEPS = ((64, 2), (64, 1), (48, 1), (32, 1), (24, 1))
NAME_STEPS = (6, 13, 20, 27, 33)   # columns of the name shown, a frame each
SECONDS = (sum(n for _, n in CAT_STEPS) + len(SHRINK_STEPS) + len(NAME_STEPS)) * FRAME_SECONDS


# ---- pictures as files, without Pillow ---------------------------------------------------------------------

def png(rows, k: int = 1) -> bytes:
    """The grid as a PNG file (8 bits, with transparency), every pixel k by k."""
    rows = scaled(rows, k) if k != 1 else rows
    raw = b"".join(b"\x00" + b"".join(bytes(INK[ch]) for ch in row) for row in rows)
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    head = struct.pack(">IIBBBBB", len(rows[0]), len(rows), 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def ico(sizes=ICON_SIZES) -> bytes:
    """The icon file: one PNG for each size, which Windows has read since Vista."""
    pictures = [(size, png(icon(size))) for size in sizes]
    out, at = struct.pack("<HHH", 0, 1, len(pictures)), 6 + 16 * len(pictures)
    for size, data in pictures:
        out += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), at)   # 0 stands for 256
        at += len(data)
    return out + b"".join(data for _, data in pictures)
