"""3.15.0: the cat. Every picture of Eustace's logo comes from the grids in eustace/ui/logo.py: the icon file, the
installer's pages, and in Eustace's own window the head and the name in the top row, the window's icon, the bow
tie that turns while Eustace works, and the animation of a start. These tests hold the committed icon to the
grids, the animation to its limits, and the window to what the grids say. The bow tie's glyphs in the font are
tests/test_star.py's."""
import base64
import importlib
import io
import json
import os
import re
import runpy
import struct
import tempfile
import time
import unittest
import zlib
from unittest import mock

from _harness import REPO, sandbox
from eustace import core, ui
import test_window

wv = importlib.import_module("eustace.ui.window_view")
logo = ui.logo
REAL_ANIMATION = wv.startup_animation   # test_window's views play none, so a test run leaves no mark in the real settings folder


def pixels(data: bytes) -> list:
    """A PNG as rows of (r, g, b, a). Reads the one kind logo.png writes: 8 bits, RGBA, no filter. What the
    bytes are after zlib is not compared anywhere, since zlib builds differ in what they write for one picture."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    at, packed, size = 8, b"", None
    while at < len(data):
        length, kind = struct.unpack(">I4s", data[at:at + 8])
        body = data[at + 8:at + 8 + length]
        assert zlib.crc32(kind + body) == struct.unpack(">I", data[at + 8 + length:at + 12 + length])[0]
        if kind == b"IHDR":
            size = struct.unpack(">II", body[:8])
            assert body[8:] == bytes((8, 6, 0, 0, 0)), body[8:]
        elif kind == b"IDAT":
            packed += body
        at += 12 + length
    raw, (wide, high) = zlib.decompress(packed), size
    assert len(raw) == high * (1 + 4 * wide)
    rows = []
    for y in range(high):
        line = raw[y * (1 + 4 * wide):(y + 1) * (1 + 4 * wide)]
        assert line[0] == 0
        rows.append([tuple(line[1 + 4 * x:5 + 4 * x]) for x in range(wide)])
    return rows


def painted(rows) -> list:
    return [[logo.INK[ch] for ch in row] for row in rows]


def icon_entries(data: bytes) -> dict:
    """An .ico file as {size: the PNG it holds for that size}."""
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind) == (0, 1)
    out = {}
    for i in range(count):
        wide, high, _, _, planes, bits, length, offset = struct.unpack("<BBBBHHII", data[6 + 16 * i:22 + 16 * i])
        assert wide == high and (planes, bits) == (1, 32)
        out[wide or 256] = data[offset:offset + length]
    return out


class GridTests(unittest.TestCase):
    def test_every_grid_is_a_rectangle_of_the_four_characters(self):
        grids = {"CAT": logo.CAT, "HEAD": logo.HEAD, "HEAD_WHISKERS": logo.HEAD_WHISKERS, "BOW": logo.BOW, "NAME": logo.NAME,
                 **{f"BOW_{n}": getattr(logo, f"BOW_{n}") for n in (16, 24, 32, 48)}, **{f"icon {n}": logo.icon(n) for n in logo.ICON_SIZES},
                 **{f"pose {name}": rows for name, rows in logo.poses().items()}}
        for name, rows in grids.items():
            with self.subTest(grid=name):
                self.assertEqual({len(row) for row in rows}, {len(rows[0])})
                self.assertLessEqual(set("".join(rows)), set("#og."))

    def test_every_size_windows_asks_for_has_its_own_picture_and_none_is_scaled_by_a_fraction(self):
        self.assertEqual(logo.ICON_SIZES, (16, 20, 24, 30, 32, 36, 40, 48, 60, 64, 72, 96, 256))
        for size in logo.ICON_SIZES:
            rows = logo.icon(size)
            self.assertEqual((len(rows), len(rows[0])), (size, size))
            self.assertEqual({rows[0][0], rows[0][-1], rows[-1][0], rows[-1][-1]}, {"."}, "a tile's corners are cut")
        self.assertEqual(logo.icon(256), logo.scaled(logo.icon(64), 4))
        self.assertEqual(logo.icon(96), logo.scaled(logo.icon(48), 2))
        self.assertEqual(logo.scaled(("#o", ".g"), 2), ["##oo", "##oo", "..gg", "..gg"])
        for small, large in ((16, 24), (24, 32), (32, 48)):   # no head is another one made bigger
            self.assertNotEqual(logo.scaled(logo.head(small), 2)[:large], logo.head(large)[:large])
        self.assertIn("g", "".join(logo.head(16)), "the 16 pixel bow tie makes its step with a grey pixel")
        self.assertNotIn("g", "".join("".join(logo.icon(size)) for size in logo.ICON_SIZES if size >= 24))
        self.assertRaises(ValueError, logo.head, 12)

    def test_the_icon_is_the_head_below_48_pixels_and_the_sitting_cat_from_there_up(self):
        # 48 pixels is the desktop's size at 100 percent, and the desktop shows the cat
        inside = lambda art, rows, k=1: any(
            all(rows[top + y][left + x] == ch for y, row in enumerate(logo.scaled(art, k)) for x, ch in enumerate(row) if ch != ".")
            for top in range(len(rows) - len(art) * k + 1) for left in range(len(rows[0]) - len(art[0]) * k + 1))
        for size in logo.ICON_SIZES:
            with self.subTest(size=size):
                cat = inside(logo.CAT, logo.icon(size), 4 if size == 256 else 2 if size == 96 else 1) if size >= 48 else False
                self.assertEqual(cat, size >= 48)
                if size < 48:
                    self.assertEqual(logo.icon(size), logo.head(size))
        framed = lambda rows: set(rows[0].strip(".")) == {"#"} and set(rows[-1].strip(".")) == {"#"}
        self.assertEqual({size: framed(logo.icon(size)) for size in logo.ICON_SIZES if size != 256},
                         {16: False, 20: True, 24: True, 30: True, 32: True, 36: True, 40: True, 48: False, 60: True, 64: True, 72: True, 96: False})
        # a size between two drawings is the smaller drawing with more room, never a resized one
        for size, drawn in ((20, 16), (30, 24), (36, 32), (40, 32)):
            self.assertEqual(sum(row.count("#") for row in logo.head(size)) - sum(row.count("#") for row in logo.tile(size)),
                             sum(row.count("#") for row in logo.head(drawn)) - sum(row.count("#") for row in logo.tile(drawn, drawn >= 20)), (size, drawn))

    def test_the_name_is_seven_letters_one_pixel_apart(self):
        self.assertEqual((len(logo.NAME[0]), len(logo.NAME)), (33, 7))
        self.assertEqual([row[:4] for row in logo.NAME], list(logo.LETTERS["e"]))
        self.assertEqual({row[4] for row in logo.NAME}, {"."})

    def test_the_bow_tie_is_the_same_left_and_right_and_narrows_to_its_knot(self):
        self.assertTrue(all(row == row[::-1] for row in logo.BOW))
        counts = [row.count("#") for row in logo.BOW]
        self.assertEqual(counts, counts[::-1])
        self.assertEqual(counts[:4], sorted(counts[:4]), "the wings narrow toward the top and the bottom, not toward the knot")
        self.assertEqual(logo.turned(logo.BOW, 7), list(logo.BOW))
        self.assertEqual(logo.turned(logo.BOW, 1), ["#"] * 7)


class IconFileTests(unittest.TestCase):
    def test_the_committed_icon_holds_every_size_as_drawn(self):
        with open(os.path.join(REPO, "fonts", "eustace.ico"), "rb") as f:
            entries = icon_entries(f.read())
        self.assertEqual(sorted(entries), sorted(logo.ICON_SIZES))
        for size, data in entries.items():
            with self.subTest(size=size):
                self.assertEqual(pixels(data), painted(logo.icon(size)))

    def test_the_build_script_writes_that_icon_without_pillow(self):
        with open(os.path.join(REPO, "tools", "build_icon.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertNotIn("PIL", source)
        built = icon_entries(logo.ico())
        self.assertEqual({size: pixels(data) for size, data in built.items()}, {size: painted(logo.icon(size)) for size in logo.ICON_SIZES})
        self.assertEqual(pixels(logo.png(("#o", ".g"), 2))[1], [logo.BLACK, logo.BLACK, logo.WHITE, logo.WHITE])

    def test_the_installers_pages_show_the_cat_and_the_head_at_whole_sizes(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is not installed")
        art = runpy.run_path(os.path.join(REPO, "installer", "art.py"))
        with tempfile.TemporaryDirectory() as out:
            art["main"](out)
            page, strip = Image.open(os.path.join(out, "dialog.bmp")).convert("RGBA"), Image.open(os.path.join(out, "banner.bmp")).convert("RGBA")
        self.assertEqual((page.size, strip.size), ((493, 312), (493, 58)))
        white = (255, 255, 255, 255)
        on_white = lambda rows, k: [[white if ch == "." else logo.INK[ch] for ch in row] for row in logo.scaled(rows, k)]
        found = lambda picture, rows: any(
            [[picture.getpixel((x + i, y + j)) for i in range(len(rows[0]))] for j in range(len(rows))] == rows
            for y in range(picture.height - len(rows) + 1) for x in range(picture.width - len(rows[0]) + 1)
            if picture.getpixel((x + len(rows[0]) // 2, y)) == rows[0][len(rows[0]) // 2] and picture.getpixel((x + 2, y + len(rows) // 2)) == rows[len(rows) // 2][2])
        self.assertTrue(found(page.crop((0, 0, art["PANEL"], 312)), on_white(logo.icon(64), 2)), "the cat, each pixel two by two")
        self.assertTrue(found(page.crop((0, 0, art["PANEL"], 312)), on_white(logo.NAME, 4)), "the name, each pixel four by four")
        self.assertTrue(found(strip.crop((400, 0, 493, 58)), on_white(logo.head(48), 1)), "the head as drawn for 48 pixels")
        self.assertEqual({page.getpixel((x, y)) for x in range(art["PANEL"] + 1, 493, 7) for y in range(0, 312, 7)}, {white})


class AnimationTests(unittest.TestCase):
    def test_it_is_under_two_seconds_and_ends_on_the_drawing_that_stays(self):
        self.assertLess(logo.SECONDS, 2)
        frames = sum(n for _, n in logo.CAT_STEPS) + len(logo.SHRINK_STEPS) + len(logo.NAME_STEPS)
        self.assertAlmostEqual(logo.SECONDS, frames * logo.FRAME_SECONDS)
        self.assertEqual(logo.SHRINK_STEPS[-1], (24, 1))
        sizes = [size * times for size, times in logo.SHRINK_STEPS]
        self.assertEqual(sizes, sorted(sizes, reverse=True))
        self.assertEqual(list(logo.NAME_STEPS), sorted(set(logo.NAME_STEPS)))
        self.assertEqual(logo.NAME_STEPS[-1], len(logo.NAME[0]))

    def test_the_cat_sits_as_on_the_icon_and_every_pose_moves_only_the_cat(self):
        poses = logo.poses()
        self.assertEqual(poses["sit"], logo.icon(64))
        self.assertLessEqual({pose for pose, _ in logo.CAT_STEPS}, set(poses))
        self.assertEqual(len({tuple(rows) for rows in poses.values()}), len(poses), "two poses are one picture")
        self.assertEqual((logo.CAT_STEPS[0][0], logo.CAT_STEPS[-1][0]), ("sit", "sit"))
        for name, rows in poses.items():
            with self.subTest(pose=name):
                self.assertEqual((len(rows), len(rows[0])), (64, 64))
                changed = [(x, y) for y in range(64) for x in range(64) if rows[y][x] != poses["sit"][y][x]]
                self.assertTrue(all(9 <= x <= 33 and 7 <= y <= 56 for x, y in changed), "the tail or the tile's frame moved")

    def test_the_wink_moves_one_eye_and_a_lick_moves_the_head_and_the_leg(self):
        poses = logo.poses()
        changed = lambda name: [(x, y) for y in range(64) for x in range(64) if poses[name][y][x] != poses["sit"][y][x]]
        self.assertEqual(len(changed("wink")), 3)
        self.assertEqual(({y for _, y in changed("wink")}, len({x for x, _ in changed("wink")})), ({18, 19}, 3))
        for name in ("lift", "lick_a", "lick_b"):
            self.assertTrue(any(y < 20 for _, y in changed(name)) and any(y > 44 for _, y in changed(name)), name)
        self.assertLess(len(changed("lift")), len(changed("lick_a")))


class StartTests(unittest.TestCase):
    def test_the_first_start_of_a_day_plays_all_of_it_and_later_ones_only_the_name(self):
        with sandbox() as (_, home):
            self.assertEqual(REAL_ANIMATION(), "full")
            self.assertEqual(REAL_ANIMATION(), "name")
            with open(os.path.join(home, wv.HELLO_MARK), encoding="utf-8") as f:
                self.assertEqual(f.read(), time.strftime("%Y-%m-%d"))
            with open(os.path.join(home, wv.HELLO_MARK), "w", encoding="utf-8") as f:
                f.write("2026-01-01")
            self.assertEqual(REAL_ANIMATION(), "full")
            self.assertEqual(REAL_ANIMATION(), "name")
            with open(os.path.join(home, wv.HELLO_MARK), "wb") as f:
                f.write(b"\xff\xfe not a day")
            self.assertEqual(REAL_ANIMATION(), "full")

    def test_the_setting_turns_it_off_and_a_settings_folder_that_cannot_be_written_only_repeats_it(self):
        with sandbox() as (_, home):
            core.config._update_config(startup_animation=False)
            self.assertEqual(REAL_ANIMATION(), "")
            self.assertFalse(os.path.exists(os.path.join(home, wv.HELLO_MARK)))
            self.assertFalse(wv.settings_data()["animation"])
            core.config._update_config(startup_animation=True)
            self.assertTrue(wv.settings_data()["animation"])
            with mock.patch.object(core.env, "EUSTACE_HOME", os.path.join(home, "config.json", "under a file")):
                self.assertEqual(REAL_ANIMATION(), "full")
                self.assertEqual(REAL_ANIMATION(), "full")

    def test_the_command_switches_the_setting_and_says_where_the_animation_plays(self):
        command = ui.tips.COMMANDS["/animation"][1]
        with sandbox():
            said = lambda: core.term.console.file.getvalue()
            command({}, "off")
            self.assertIs(core.config._read_config()["startup_animation"], False)
            self.assertIn("/animation on brings it back", said())
            command({}, " ON ")
            self.assertIs(core.config._read_config()["startup_animation"], True)
            command({}, "sideways")
            self.assertIn("Usage: /animation", said())
            self.assertIs(core.config._read_config()["startup_animation"], True)
            with mock.patch.object(ui.view, "SCREEN", None):
                command({}, "")
            self.assertIn("This view has none", said())
            screen = mock.Mock()
            screen.greet.return_value = True
            with mock.patch.object(ui.view, "SCREEN", screen):
                command({}, "")
            screen.greet.assert_called_once_with()
            self.assertEqual(said().count("This view has none"), 1)
        self.assertIn("startup_animation", importlib.import_module("eustace.program.support")._SUPPORT_SHOWN)
        self.assertFalse(importlib.import_module("eustace.ui.textual_view")._TextualView.greet(None))


class PageTests(unittest.TestCase):
    def test_the_page_draws_from_the_grids(self):
        held = json.loads(re.search(r"^const LOGO = (\{.*\});$", wv.PAGE, re.M).group(1))
        self.assertEqual(held["icons"], {str(size): logo.head(size) for size in (16, 24, 32, 48)})
        self.assertEqual(held["poses"], logo.poses())
        self.assertEqual(held["name"], list(logo.NAME))
        self.assertEqual([tuple(step) for step in held["cat"]], list(logo.CAT_STEPS))
        self.assertEqual([tuple(step) for step in held["shrink"]], list(logo.SHRINK_STEPS))
        self.assertEqual((held["typed"], held["seconds"], held["bow_seconds"]), (list(logo.NAME_STEPS), logo.FRAME_SECONDS, ui.star.STAR_FRAME_SECONDS))
        self.assertLessEqual({size for size, _ in logo.SHRINK_STEPS}, {64} | {int(size) for size in held["icons"]})
        self.assertNotIn("__LOGO__", wv.PAGE)

    def test_the_bow_tie_turns_and_bounces_as_its_glyph_does_in_the_terminal(self):
        frames = wv._bow_frames()
        star = ui.star
        self.assertEqual(len(frames), 24)
        for n, rows in enumerate(frames):
            with self.subTest(frame=n):
                self.assertEqual((len(rows), {len(row) for row in rows}), (len(logo.BOW) + max(star.STAR_HEIGHTS), {len(logo.BOW[0])}))
                glyph = ord(star.star_frame(n)) - star.STAR_BASE
                width, up = star.STAR_WIDTHS[glyph // len(star.STAR_HEIGHTS)], star.STAR_HEIGHTS[glyph % len(star.STAR_HEIGHTS)]
                drawn = [row.strip(".") or "." * width for row in rows[len(rows) - up - len(logo.BOW):len(rows) - up]]
                self.assertEqual([row.center(width, ".") for row in drawn], logo.turned(logo.BOW, width))
                self.assertEqual(sum(row.count("#") for row in rows), sum(row.count("#") for row in logo.turned(logo.BOW, width)))
                self.assertTrue(all(row == row[::-1] for row in rows))
        self.assertEqual(frames[0][-len(logo.BOW):], list(logo.BOW), "at rest it is face on and on the line")

    def test_the_top_row_shows_the_head_and_the_name_and_the_window_has_the_icon(self):
        self.assertIn('<span class="name" role="img" aria-label="Eustace"><canvas id="mark"></canvas><canvas id="word"></canvas></span>', wv.PAGE)
        self.assertNotIn("&#10022;", wv.PAGE)
        self.assertNotIn("\u2726", wv.PAGE)
        held = re.search(r'<link rel="icon" href="data:image/x-icon;base64,([A-Za-z0-9+/=]+)">', wv.PAGE).group(1)
        entries = icon_entries(base64.b64decode(held))
        self.assertEqual({size: pixels(data) for size, data in entries.items()}, {size: painted(logo.icon(size)) for size in logo.ICON_SIZES})

    def test_the_names_letters_give_way_last_when_the_top_row_is_full(self):
        # the head stays; the letters go only when the row would otherwise cut the credits or the key's state
        fit = wv.PAGE.split("function fitBar()")[1].split("\n}\n")[0]
        self.assertLess(fit.index('for (const what of ["model", "tokens"])'), fit.index('if (top.scrollWidth > top.clientWidth) $("word").classList.add("off");'))
        self.assertLess(fit.index('$("word").classList.remove("off");'), fit.index('for (const what of ["model", "tokens"])'))
        self.assertNotIn('$("mark")', fit)
        self.assertIn("#facts .off,#word.off{display:none}", wv.PAGE)
        resize = wv.PAGE.split('addEventListener("resize"')[1].split("\n")[0]
        self.assertLess(resize.index("redraw();"), resize.index("fitBar();"), "the name is measured at its new size")

    def test_the_animation_keeps_its_limits_in_the_page(self):
        script = wv.PAGE.split("<script", 1)[1]
        cat = script[script.index("// ---- the cat"):script.index("function drawItem")]
        self.assertNotIn("innerHTML", cat)
        self.assertIn('matchMedia("(prefers-reduced-motion: reduce)")', cat)
        self.assertIn('if (on && !bowTimer && !still.matches)', cat)                                  # the bow tie stands still too
        self.assertIn('if ((kind === "full" || kind === "name") && !still.matches) hello(kind);', script)
        self.assertIn('addEventListener("keydown", end, true); addEventListener("pointerdown", end, true);', cat)
        # the key or click that ends it does nothing else while the cat covers the page, and a question that waited
        # under it gets the moment's grace a new question gets
        self.assertIn('if (e && over.className) { e.preventDefault(); e.stopImmediatePropagation(); }', cat)
        self.assertIn('if (over.className) uncovered = performance.now();', cat)
        self.assertIn('if (performance.now() - Math.max(shownAt, uncovered) >= GRACE) post("answer", {id: ask.id, key});', script)
        self.assertEqual(wv.PAGE.count("__HELLO__"), 1)
        self.assertIn('<html lang="en" data-hello="__HELLO__">', wv.PAGE)
        self.assertIn('line("Startup animation", d.animation ?', script)
        self.assertIn('d.animation ? "/animation off" : "/animation on"', script)


class ServedPageTests(test_window.WindowCase):
    def get(self, view) -> str:
        return test_window.ServerTests.get(self, view, f"/{view.server.key}/")[1].decode("utf-8")

    def test_the_first_page_of_a_start_is_given_the_animation_and_one_loaded_again_is_not(self):
        def work(view):
            view.read_input()

        with sandbox() as (_, home), mock.patch.object(wv, "startup_animation", REAL_ANIMATION):
            view, page = self.start(work)
            self.assertFalse(os.path.exists(os.path.join(home, wv.HELLO_MARK)), "a window that no page asked for showed nothing")
            self.assertIn('<html lang="en" data-hello="full">', self.get(view))
            self.assertIn('<html lang="en" data-hello="">', self.get(view))
            self.assertTrue(os.path.exists(os.path.join(home, wv.HELLO_MARK)))
            self.assertTrue(view.greet())                      # /animation
            page.until(lambda s: {"t": "hello"} in page.events)
            page.post("send", {"text": "/exit"})
            self.ended()

    def test_a_later_start_that_day_is_given_only_the_name_and_none_when_it_is_off(self):
        def work(view):
            view.read_input()

        with sandbox(), mock.patch.object(wv, "startup_animation", REAL_ANIMATION):
            self.assertEqual(REAL_ANIMATION(), "full")
            view, page = self.start(work)
            self.assertIn('<html lang="en" data-hello="name">', self.get(view))
            page.post("send", {"text": "/exit"})
            self.ended()
        with sandbox(), mock.patch.object(wv, "startup_animation", REAL_ANIMATION):
            core.config._update_config(startup_animation=False)
            self.urls.clear()
            view, page = self.start(work)
            self.assertIn('<html lang="en" data-hello="">', self.get(view))
            page.post("send", {"text": "/exit"})
            self.ended()


if __name__ == "__main__":
    unittest.main()
