"""The star: the font that carries it, the thinking animation, and installing the font."""
import contextlib
import importlib.util
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from rich.cells import cell_len

from _harness import cli, ScriptedClient, RecordingApproval, sandbox, text, keys, output

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT = os.path.join(ROOT, "fonts", cli.STAR_FONT_FILE)
ENTER = "\r"
REAL_ENSURE = cli._ensure_star_font   # the harness replaces it while a sandbox is open
GLYPHS = [chr(cli.STAR_BASE + i) for i in range(len(cli.STAR_WIDTHS) * len(cli.STAR_HEIGHTS))]


def builder():
    spec = importlib.util.spec_from_file_location("build_star_font", os.path.join(ROOT, "tools", "build_star_font.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # fontTools is only imported inside build(), so this needs nothing extra
    return module


class Ttf:
    """Just enough of a TrueType reader to check the committed font without fontTools (a dev-only dependency)."""

    def __init__(self, path):
        with open(path, "rb") as f:
            self.data = f.read()
        count = struct.unpack(">H", self.data[4:6])[0]
        self.tables = {}
        for i in range(count):
            tag, _, offset, length = struct.unpack(">4sIII", self.data[12 + 16 * i:28 + 16 * i])
            self.tables[tag.decode("latin-1")] = self.data[offset:offset + length]

    def cmap(self) -> dict:
        """codepoint -> glyph index, from the Windows full-repertoire (format 12) subtable."""
        table = self.tables["cmap"]
        for i in range(struct.unpack(">H", table[2:4])[0]):
            platform, encoding, offset = struct.unpack(">HHI", table[4 + 8 * i:12 + 8 * i])
            if (platform, encoding) == (3, 10) and struct.unpack(">H", table[offset:offset + 2])[0] == 12:
                groups = struct.unpack(">I", table[offset + 12:offset + 16])[0]
                out = {}
                for g in range(groups):
                    start, end, glyph = struct.unpack(">III", table[offset + 16 + 12 * g:offset + 28 + 12 * g])
                    out.update({cp: glyph + cp - start for cp in range(start, end + 1)})
                return out
        raise AssertionError("no format 12 cmap")

    def names(self) -> dict:
        """name ID -> text, Windows English records."""
        table = self.tables["name"]
        count, strings = struct.unpack(">HH", table[2:6])
        out = {}
        for i in range(count):
            platform, _, language, name_id, length, offset = struct.unpack(">HHHHHH", table[6 + 12 * i:18 + 12 * i])
            if platform == 3 and language == 0x409:
                out[name_id] = table[strings + offset:strings + offset + length].decode("utf-16-be")
        return out

    def advance(self, glyph: int) -> int:
        metrics = struct.unpack(">H", self.tables["hhea"][34:36])[0]
        return struct.unpack(">H", self.tables["hmtx"][4 * min(glyph, metrics - 1):][:2])[0]

    def box(self, glyph: int):
        """(xMin, yMin, xMax, yMax), or None for a glyph with no outline."""
        long_offsets = struct.unpack(">h", self.tables["head"][50:52])[0]
        loca = self.tables["loca"]
        if long_offsets:
            start, end = struct.unpack(">II", loca[4 * glyph:4 * glyph + 8])
        else:
            start, end = (2 * v for v in struct.unpack(">HH", loca[2 * glyph:2 * glyph + 4]))
        return struct.unpack(">hhhh", self.tables["glyf"][start + 2:start + 10]) if end > start else None

    ascent = property(lambda self: struct.unpack(">h", self.tables["hhea"][4:6])[0])
    panose = property(lambda self: tuple(self.tables["OS/2"][32:42]))
    fixed_pitch = property(lambda self: struct.unpack(">I", self.tables["post"][12:16])[0])


@contextlib.contextmanager
def star_font(mode=None):
    """A sandbox whose console reports the Eustace Mono font and whose input box is usable."""
    with sandbox() as (ws, home), keys() as pipe:
        cli._console_font_face = lambda: cli.STAR_FONT_FAMILY
        if mode is not None:
            with open(cli.CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump({"star": mode}, f)
        yield pipe


LIVE = [False, True]  # Rich hides and restores the cursor itself while a reply streams in


def cursor_log():
    """Replaces console.show_cursor with a recorder; returns the list it appends to."""
    calls = []
    cli.console.show_cursor = lambda show=True: calls.append(show)
    return calls


class FontFileTests(unittest.TestCase):
    """The committed font, the constants in cli.py and the build script must describe the same sixteen glyphs."""

    def test_cli_and_the_build_script_agree(self):
        b = builder()
        for name in ("STAR_BASE", "STAR_WIDTHS", "STAR_HEIGHTS", "STAR_FONT_FAMILY", "STAR_FONT_FILE"):
            self.assertEqual(getattr(cli, name), getattr(b, name), name)

    def test_every_glyph_is_in_the_font_one_cell_wide_and_inside_the_line(self):
        font, b = Ttf(FONT), builder()
        cmap = font.cmap()
        cell = font.advance(cmap[ord("A")])
        px = cell // b.PIXELS_PER_CELL
        seen = set()
        for i, ch in enumerate(GLYPHS):
            self.assertIn(ord(ch), cmap, hex(ord(ch)))
            glyph = cmap[ord(ch)]
            seen.add(glyph)
            self.assertEqual(font.advance(glyph), cell, "a different advance would make the console treat it as wide")
            x0, y0, x1, y1 = font.box(glyph)
            width, height = cli.STAR_WIDTHS[i // len(cli.STAR_HEIGHTS)], cli.STAR_HEIGHTS[i % len(cli.STAR_HEIGHTS)]
            self.assertEqual((x1 - x0, y0), (width * px, height * px), hex(ord(ch)))
            self.assertEqual(y1 - y0, len(b.STAR) * px)
            self.assertEqual(x0 + x1, cell, "centred in the cell")
            self.assertLessEqual(y1, font.ascent, "the top of the bounce would be clipped")
        self.assertEqual(len(seen), len(GLYPHS), "two frames share a glyph")

    def test_the_font_is_renamed_as_its_license_requires(self):
        names = Ttf(FONT).names()
        self.assertEqual(names[1], cli.STAR_FONT_FAMILY)
        self.assertEqual(names[4], cli.STAR_FONT_FAMILY)
        for name_id in (1, 2, 4, 6, 16, 17):
            self.assertNotIn("cascadia", names.get(name_id, "").lower(), name_id)
        self.assertIn("Open Font License", names[13])
        with open(os.path.join(ROOT, "fonts", "OFL.txt"), encoding="utf-8") as f:
            license_text = f.read()
        self.assertIn("Reserved Font Name Cascadia Code", license_text)
        self.assertIn("SIL OPEN FONT LICENSE Version 1.1", license_text)

    def test_the_font_is_classified_as_monospaced(self):
        # the classification the build script copies from the variable Cascadia Mono
        font, b = Ttf(FONT), builder()
        self.assertEqual(font.panose, b.PANOSE)
        self.assertEqual(font.panose[3], 9, "PANOSE proportion 9 is 'monospaced'")
        self.assertTrue(font.fixed_pitch)

    def test_the_rest_of_the_font_is_untouched(self):
        cmap = Ttf(FONT).cmap()
        missing = [ch for ch in "Aa0>·—•…↑↓│─╭╰●✓❯" if ord(ch) not in cmap]  # symbols Eustace prints
        self.assertEqual(missing, [])
        private = [cp for cp in cmap if 0xE000 <= cp <= 0xF8FF]
        self.assertEqual(sorted(private), [ord(g) for g in GLYPHS])

    def test_box_drawing_runs_past_the_cell_so_borders_join(self):
        # Cascadia's box characters end exactly on the cell's edges, which left a gap between them at most sizes
        # in the classic console (panel borders showed as separate dashes and bars). The build pushes them past.
        font, b = Ttf(FONT), builder()
        cmap = font.cmap()
        win_ascent, win_descent = struct.unpack(">HH", font.tables["OS/2"][74:78])
        cell = font.advance(cmap[ord("─")])
        over = b.BOX_OVERSHOOT
        self.assertGreaterEqual(over, 2048 // 9, "at least one pixel at the smallest console size")
        touches = {"│": "tb", "┃": "tb", "─": "lr", "━": "lr", "╭": "rb", "╮": "lb", "╰": "rt", "╯": "lt",
                   "┼": "lrtb", "├": "rtb", "┤": "ltb", "┬": "lrb", "┴": "lrt", "█": "lrtb", "▄": "lrb"}
        for ch, sides in touches.items():
            x_min, y_min, x_max, y_max = font.box(cmap[ord(ch)])
            self.assertEqual(font.advance(cmap[ord(ch)]), cell, ch)   # still one cell wide
            for side, value, edge in (("l", -x_min, 0), ("r", x_max, cell), ("t", y_max, win_ascent), ("b", -y_min, win_descent)):
                if side in sides:
                    self.assertEqual(value, edge + over, f"{ch} {side}")
                else:
                    self.assertLess(value, edge, f"{ch} {side} should stay inside the cell")
        self.assertIn(b.BOX_NOTE, font.names()[5])
        x_min, _, x_max, _ = font.box(cmap[ord("A")])                 # ordinary letters are untouched
        self.assertTrue(0 <= x_min and x_max <= cell)

    def test_every_symbol_eustace_prints_is_in_the_font(self):
        # Seven symbols used to be in neither Consolas nor Cascadia Mono and showed as boxes. Anything added to
        # cli.py later has to be a character the font can draw.
        cmap = Ttf(FONT).cmap()
        with open(os.path.join(ROOT, "cli.py"), encoding="utf-8") as f:
            used = {ch for ch in f.read() if ord(ch) > 126}
        used.discard("\ufeff")  # a byte-order mark Eustace strips from files it reads; never printed
        self.assertEqual(sorted(ch for ch in used if ord(ch) not in cmap), [])

    def test_the_font_and_license_are_installed_with_the_package(self):
        with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as f:
            project = f.read()
        self.assertIn(f'"fonts/{cli.STAR_FONT_FILE}"', project)
        self.assertIn('"fonts/OFL.txt"', project)
        self.assertEqual(os.path.basename(cli.SHIPPED_FONT_PATH), cli.STAR_FONT_FILE)

    def test_squeezed_frames_stay_symmetric_and_keep_their_height(self):
        b = builder()
        for width in b.STAR_WIDTHS:
            rows = b.squeeze(b.STAR, width)
            self.assertEqual([len(r) for r in rows], [width] * len(b.STAR))
            self.assertTrue(all(r == r[::-1] for r in rows), rows)
            self.assertTrue(all("#" in r for r in rows), "a row vanished")
            self.assertTrue(all(any(r[c] == "#" for r in rows) for c in range(width)), "an empty column")

    def test_outline_traces_each_shape_once_without_inner_edges(self):
        b = builder()
        self.assertEqual(b.outline(["#"]), [[(0, 0), (0, 1), (1, 1), (1, 0)]])
        self.assertEqual(b.outline(["##", "##"]), [[(0, 0), (0, 2), (2, 2), (2, 0)]])
        ring = b.outline(["###", "#.#", "###"])
        self.assertEqual(len(ring), 2)  # outside and hole
        self.assertEqual(len(b.outline(["#.", ".#"])), 2)  # corner-touching pixels stay two simple contours
        for width in b.STAR_WIDTHS:
            for contour in b.outline(b.squeeze(b.STAR, width)):
                self.assertEqual(len(contour), len(set(contour)), "a contour passes through a point twice")
                area = sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(contour, contour[1:] + contour[:1])) / 2
                self.assertLess(area, 0, "filled shapes must run clockwise")
        filled = sum(row.count("#") for row in b.STAR)
        total = sum(-sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(c, c[1:] + c[:1])) / 2 for c in b.outline(list(b.STAR)))
        self.assertEqual(total, filled)  # the outline encloses exactly the filled pixels


class FrameTests(unittest.TestCase):
    def test_frames_stay_inside_the_sixteen_glyphs_and_start_from_the_idle_star(self):
        self.assertEqual(cli.star_frame(0), cli.STAR_IDLE)
        self.assertEqual(cli.STAR_IDLE, GLYPHS[0])
        for n in range(200):
            self.assertIn(cli.star_frame(n), GLYPHS)

    def test_the_loop_closes_and_every_frame_moves(self):
        loop = len(cli._STAR_SPIN) * len(cli._STAR_BOUNCE) // 2  # lcm(6, 8)
        frames = [cli.star_frame(n) for n in range(loop)]
        self.assertEqual([cli.star_frame(n) for n in range(loop, 2 * loop)], frames)
        for a, b in zip(frames, frames[1:] + frames[:1]):
            self.assertNotEqual(a, b)
        self.assertEqual(max(cli._STAR_SPIN), len(cli.STAR_WIDTHS) - 1)
        self.assertEqual(max(cli._STAR_BOUNCE), len(cli.STAR_HEIGHTS) - 1)
        for steps in (cli._STAR_SPIN, cli._STAR_BOUNCE):  # no jumps: each step is one size or one height
            self.assertTrue(all(abs(a - b) <= 1 for a, b in zip(steps, steps[1:] + steps[:1])))

    def test_every_glyph_takes_one_cell_in_both_width_tables(self):
        import wcwidth
        for ch in GLYPHS:
            self.assertEqual(cell_len(ch), 1)        # Rich: the status line and the transcript
            self.assertEqual(wcwidth.wcwidth(ch), 1)  # prompt_toolkit: the input box


class WhenTheStarShowsTests(unittest.TestCase):
    def test_default_is_auto_and_bad_values_fall_back_to_it(self):
        with sandbox():
            self.assertEqual(cli.get_star_mode(), "auto")
            for raw, want in ((" ON ", "on"), ("Off", "off"), ("auto", "auto"), ("yes", "auto"), (True, "auto"),
                              (1, "auto"), (None, "auto"), (["on"], "auto")):
                with open(cli.CONFIG_PATH, "w", encoding="utf-8") as f:
                    json.dump({"star": raw}, f)
                self.assertEqual(cli.get_star_mode(), want, raw)

    def test_auto_needs_the_font_in_a_console_whose_font_can_be_read(self):
        with star_font():
            self.assertTrue(cli._refresh_star())
            cli._console_font_face = lambda: "Consolas"
            self.assertFalse(cli._refresh_star())
            self.assertIn("Consolas", cli._star_reason()[1])
            self.assertIn("--install-font", cli._star_reason()[1])
            cli._console_font_face = lambda: ""
            self.assertFalse(cli._refresh_star())
            cli._console_font_face = lambda: cli.STAR_FONT_FAMILY
            cli._console_is_hosted = lambda: True
            self.assertFalse(cli._refresh_star(), "a hosted terminal's reported font is not the one on screen")
            self.assertIn('"star": "on"', cli._star_reason()[1])

    def test_on_and_off_override_the_font_check(self):
        with star_font("on"):
            cli._console_font_face = lambda: "Consolas"
            cli._console_is_hosted = lambda: True
            self.assertTrue(cli._refresh_star())
        with star_font("off"):
            self.assertFalse(cli._refresh_star())

    def test_never_with_the_plain_prompt(self):
        with star_font("on"):
            cli._ui_enabled = lambda: False
            self.assertFalse(cli._refresh_star())

    def test_hosted_terminals_are_recognized_by_their_environment(self):
        real = cli._console_is_hosted
        with sandbox():
            for var in ("WT_SESSION", "TERM_PROGRAM", "ConEmuPID"):
                with mock.patch.dict(os.environ, {var: "x"}):
                    self.assertTrue(real(), var)

    def test_only_the_classic_console_window_counts_as_not_hosted(self):
        real = cli._console_is_hosted
        clean = {k: v for k, v in os.environ.items() if k not in ("WT_SESSION", "TERM_PROGRAM", "ConEmuPID")}
        with sandbox(), mock.patch.dict(os.environ, clean, clear=True):
            # "PseudoConsoleWindow" is what a GitHub runner's console reported, with IsWindowVisible true
            for window_class, hosted in (("ConsoleWindowClass", False), ("PseudoConsoleWindow", True), ("", True),
                                         ("CASCADIA_HOSTING_WINDOW_CLASS", True), ("consolewindowclass", True)):
                with mock.patch.object(cli, "_console_window_class", lambda: window_class):
                    self.assertEqual(real(), hosted, window_class)

    def test_the_window_class_is_empty_when_it_cannot_be_read(self):
        with mock.patch.object(cli, "_kernel32") as k32, mock.patch.object(cli, "_user32") as u32:
            k32.GetConsoleWindow.return_value = None
            self.assertEqual(cli._console_window_class(), "")
            k32.GetConsoleWindow.return_value = 1234
            u32.GetClassNameW.return_value = 0
            self.assertEqual(cli._console_window_class(), "")
            k32.GetConsoleWindow.side_effect = OSError("no console")
            self.assertEqual(cli._console_window_class(), "")

    def test_the_accent_is_the_banner_border_color(self):
        saved = cli.DEV_MODE
        try:
            with sandbox():
                for elevated, dev, color in ((False, False, "cyan"), (False, True, "yellow"), (True, False, "red"),
                                             (True, True, "red")):
                    cli.ELEVATED, cli.DEV_MODE = elevated, dev
                    self.assertEqual(cli._accent(), color)
        finally:
            cli.DEV_MODE = saved


class FakeConsole:
    """Stands in for the console's font calls. accepts: the font names it will switch to; any other request
    leaves it on `fallback`, the way a real console answers a name it cannot use."""

    def __init__(self, face="Consolas", height=16, weight=400, accepts=("Eustace Mono", "Consolas"), fallback="Courier New"):
        self.face, self.height, self.weight, self.family = face, height, weight, 0x36
        self.accepts, self.fallback, self.requests = accepts, fallback, []

    def read(self):
        info = cli._ConsoleFontInfoEx()
        info.cbSize = cli.ctypes.sizeof(info)
        info.FaceName, info.FontWeight, info.FontFamily = self.face, self.weight, self.family
        info.dwFontSize.X, info.dwFontSize.Y = self.height // 2, self.height
        return info

    def set(self, info):
        self.requests.append((info.FaceName, info.dwFontSize.X, info.dwFontSize.Y, info.FontWeight))
        self.face = info.FaceName if info.FaceName in self.accepts else self.fallback
        self.height, self.weight = info.dwFontSize.Y, info.FontWeight
        return True


class AdoptFontTests(unittest.TestCase):
    """Eustace switches its own classic console window to the star font at startup and puts the old one back."""

    @contextlib.contextmanager
    def window(self, console=None, installed=True, mode=None):
        console = console or FakeConsole()
        with star_font(mode), tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
            if installed:
                os.makedirs(os.path.dirname(cli._user_font_path()))
                open(cli._user_font_path(), "wb").close()
            cli._read_console_font, cli._set_console_font = console.read, console.set
            cli._CONSOLE_FONT_BEFORE.clear()
            cli._FONT_FRESH["loaded"] = False
            try:
                yield console
            finally:
                cli._CONSOLE_FONT_BEFORE.clear()
                cli._FONT_FRESH["loaded"] = False

    def test_it_switches_at_the_same_height_and_restores_exactly(self):
        with self.window(FakeConsole(height=20, weight=700)) as console:
            self.assertTrue(cli._adopt_star_font())
            self.assertEqual(console.face, "Eustace Mono")
            self.assertEqual(console.requests, [("Eustace Mono", 0, 20, 700)])
            cli._restore_console_font()
            self.assertEqual((console.face, console.height, console.weight), ("Consolas", 20, 700))
            self.assertEqual(console.requests[-1], ("Consolas", 10, 20, 700))
            cli._restore_console_font()  # registered with atexit; a second call changes nothing
            self.assertEqual(len(console.requests), 2)

    def test_the_star_is_on_once_the_window_has_switched(self):
        with self.window() as console:
            cli._console_font_face = lambda: console.face
            self.assertFalse(cli._refresh_star())
            cli._adopt_star_font()
            self.assertTrue(cli._refresh_star())

    def test_nothing_is_touched_when_it_should_not_switch(self):
        cases = {
            "star off": dict(mode="off"),
            "font not installed": dict(installed=False),
            "already the star font": dict(console=FakeConsole(face="Eustace Mono")),
        }
        for name, kwargs in cases.items():
            with self.window(**kwargs) as console:
                self.assertFalse(cli._adopt_star_font(), name)
                self.assertEqual(console.requests, [], name)
                cli._restore_console_font()
                self.assertEqual(console.requests, [], name)
        with self.window() as console:
            cli._console_is_hosted = lambda: True
            self.assertFalse(cli._adopt_star_font(), "hosted terminal")
            self.assertEqual(console.requests, [])
        with self.window() as console:
            cli._ui_enabled = lambda: False
            self.assertFalse(cli._adopt_star_font(), "plain prompt")
            self.assertEqual(console.requests, [])
        with self.window() as console:
            cli._read_console_font = lambda: None
            self.assertFalse(cli._adopt_star_font(), "font cannot be read")
            self.assertEqual(console.requests, [])

    def test_a_console_that_picks_some_other_font_gets_its_old_one_back(self):
        with self.window(FakeConsole(accepts=("Consolas",))) as console:
            self.assertFalse(cli._adopt_star_font())
            self.assertEqual(console.face, "Consolas")
            self.assertEqual([r[0] for r in console.requests], ["Eustace Mono", "Consolas"])
            self.assertEqual(cli._CONSOLE_FONT_BEFORE, [])

    def test_a_window_that_refuses_the_font_is_noted_in_the_log(self):
        with self.window(FakeConsole(accepts=("Consolas",))) as console, self.assertLogs("eustace", level="WARNING") as logged:
            cli._adopt_star_font()
        self.assertIn("did not take the font Eustace Mono", logged.output[0])
        self.assertIn("Courier New", logged.output[0])

    def test_a_window_set_to_the_font_but_opened_before_it_was_loaded_is_asked_again(self):
        # A shortcut with Eustace Mono saved, started in a logon where the font was not loaded, shows Windows'
        # substitute. Once this start has loaded the font, the window is asked for it again; nothing to restore.
        with self.window(FakeConsole(face="Eustace Mono", height=18)) as console:
            cli._FONT_FRESH["loaded"] = True
            self.assertFalse(cli._adopt_star_font())
            self.assertEqual(console.requests, [("Eustace Mono", 9, 18, 400)])
            cli._restore_console_font()
            self.assertEqual(len(console.requests), 1)

    def test_a_refused_call_changes_nothing(self):
        with self.window() as console:
            cli._set_console_font = lambda info: False
            self.assertFalse(cli._adopt_star_font())
            self.assertEqual((console.face, cli._CONSOLE_FONT_BEFORE), ("Consolas", []))

    def test_on_also_switches_a_classic_window(self):
        with self.window(mode="on") as console:
            self.assertTrue(cli._adopt_star_font())

    def test_startup_switches_before_anything_is_printed(self):
        saved_init, saved_adopt = cli._init_client, cli._adopt_star_font
        cli._init_client = lambda: None
        seen = []
        try:
            with star_font() as pipe:
                cli.client = ScriptedClient()
                cli._adopt_star_font = lambda: seen.append(output())
                pipe.send_text("/exit" + ENTER)
                cli.main()
        finally:
            cli._init_client, cli._adopt_star_font = saved_init, saved_adopt
        self.assertEqual(seen, [""])


class PromptTests(unittest.TestCase):
    def test_the_prompt_and_the_transcript_keep_the_arrow_and_never_show_the_star(self):
        import inspect
        self.assertIn('[("class:prompt", "> ")]', inspect.getsource(cli._prompt_box))
        self.assertFalse(any(name.startswith("star") for name in cli._UI_STYLE))
        with star_font() as pipe:
            pipe.send_text("what changed?" + ENTER)
            self.assertEqual(cli._read_user_input([{"role": "system", "content": "s"}]), "what changed?")
            self.assertTrue(cli._STAR["on"])
            self.assertIn("> what changed?", output())
            self.assertFalse(any(g in output() for g in GLYPHS))

    def test_a_font_change_is_noticed_at_the_next_message(self):
        with star_font() as pipe:
            pipe.send_text("one" + ENTER + "two" + ENTER)
            cli._read_user_input([])
            self.assertTrue(cli._STAR["on"])
            cli._console_font_face = lambda: "Consolas"
            cli._read_user_input([])
            self.assertFalse(cli._STAR["on"])

    def test_status_says_whether_the_star_is_on_and_why(self):
        with star_font():
            cli._cmd_status({"messages": []}, "")
            self.assertIn("Star:", output())
            self.assertIn(f"font is {cli.STAR_FONT_FAMILY}", " ".join(output().split()))


class ThinkingLineTests(unittest.TestCase):
    MESSAGES = [{"role": "system", "content": "s"}, {"role": "user", "content": "go"}]

    def turn(self, *rounds, width=120):
        """Runs one turn with the star on; returns (everything printed, cursor calls)."""
        with star_font():
            cli.client = ScriptedClient(*rounds)
            cli.APPROVAL_HANDLER = RecordingApproval()
            cli.console = cli.Console(file=io.StringIO(), width=width, force_terminal=True, color_system="standard")
            cursor = cursor_log()
            cli._refresh_star()
            cli.run_agent_turn([dict(m) for m in self.MESSAGES])
            self.assertIsNone(cli._STAR["text"])
            return output(), cursor

    @staticmethod
    def slow(seconds, *chunks):
        def stream():
            time.sleep(seconds)
            yield from chunks
        return stream

    def test_without_the_star_the_line_is_unchanged(self):
        with sandbox(client=ScriptedClient([text("ok")]), approval=RecordingApproval()):
            cursor = cursor_log()
            cli.run_agent_turn([dict(m) for m in self.MESSAGES])
            out = output()
        self.assertIn("  Thinking... (press ESC or Ctrl+C to stop)\r", out)
        self.assertFalse(any(g in out for g in GLYPHS))
        self.assertEqual(cursor, LIVE)
        with sandbox(client=ScriptedClient(RuntimeError("boom")), approval=RecordingApproval()):
            cursor = cursor_log()
            cli.run_agent_turn([dict(m) for m in self.MESSAGES])
            self.assertEqual(cursor, [], "the plain line never touches the cursor")

    def test_the_star_sits_where_the_t_was_and_the_text_moves_right(self):
        out, cursor = self.turn([text("ok")])
        self.assertIn(f"  \x1b[36m{cli.STAR_IDLE}\x1b[0m\x1b[2;36m Thinking... (press ESC or Ctrl+C to stop)\x1b[0m\r", out)
        self.assertEqual(cursor, [False, True] + LIVE)

    def test_it_animates_in_order_while_waiting_and_stops_at_the_first_chunk(self):
        out, cursor = self.turn(self.slow(0.55, text("done")))
        shown = [ch for ch in out if ch in GLYPHS]
        self.assertGreaterEqual(len(shown), 4, "several frames in half a second")
        self.assertLessEqual(len(shown), 8, "about one frame per 100 ms, not one per poll")
        self.assertEqual(shown, [cli.star_frame(n) for n in range(len(shown))])
        self.assertLess(out.rindex(shown[-1]), out.index("done"))
        self.assertEqual(cursor, [False, True] + LIVE)

    def test_each_frame_overwrites_the_last_instead_of_scrolling(self):
        out, _ = self.turn(self.slow(0.35, text("done")), width=24)
        waiting = out[:out.index("done")]
        frames = [line for line in waiting.split("\r") if any(g in line for g in GLYPHS)]
        self.assertGreaterEqual(len(frames), 3)
        for frame in frames:
            self.assertNotIn("\n", frame, "a wrapped status line scrolls the window on every frame")
            self.assertLessEqual(cell_len(cli.Text.from_ansi(frame).plain), 23)

    def test_escape_while_waiting_gives_the_cursor_back(self):
        with star_font():
            cli.client = ScriptedClient(self.slow(5, text("never")))
            cli.console = cli.Console(file=io.StringIO(), width=120)
            cursor = cursor_log()
            cli._refresh_star()
            polls = {"n": 0}

            def abort():
                polls["n"] += 1
                if polls["n"] > 4:
                    raise KeyboardInterrupt("Aborted via ESC key")
            cli.check_user_abort = abort
            messages = [dict(m) for m in self.MESSAGES]
            cli.run_agent_turn(messages)
            self.assertIn("Stopped by user", output())
            self.assertIsNone(cli._STAR["text"])
            self.assertEqual(cursor, [False, True])

    def test_an_api_error_gives_the_cursor_back(self):
        out, cursor = self.turn(RuntimeError("boom"))
        self.assertIn("boom", out)
        self.assertEqual(cursor, [False, True])

    def test_a_failure_before_the_stream_starts_still_gives_the_cursor_back(self):
        with star_font():
            cli.console = cli.Console(file=io.StringIO(), width=120)
            cursor = cursor_log()
            cli._refresh_star()
            with mock.patch.object(cli, "_StreamWorker", side_effect=RuntimeError("can't start new thread")):
                cli.run_agent_turn([dict(m) for m in self.MESSAGES])
            self.assertIn("can't start new thread", output())
            self.assertIsNone(cli._STAR["text"])
            self.assertEqual(cursor, [False, True])

    def test_each_round_of_a_turn_starts_again_from_the_idle_star(self):
        from _harness import call
        out, cursor = self.turn([call("list_directory", "{}", id="c1")], [text("ok")])
        self.assertEqual([ch for ch in out if ch in GLYPHS], [cli.STAR_IDLE, cli.STAR_IDLE])
        self.assertEqual(cursor, [False, True] + [False, True] + LIVE)

    def test_the_color_follows_dev_mode_and_elevation(self):
        saved = cli.DEV_MODE
        try:
            with star_font():
                cli.console = cli.Console(file=io.StringIO(), width=120, force_terminal=True, color_system="standard")
                cli._refresh_star()
                for elevated, dev, code in ((False, True, "33"), (True, False, "31")):
                    cli.ELEVATED, cli.DEV_MODE = elevated, dev
                    cli._show_status_line("Thinking...")
                    cli._clear_status_line()
                    self.assertIn(f"\x1b[{code}m{cli.STAR_IDLE}\x1b[0m\x1b[2;36m Thinking...", output())
        finally:
            cli.DEV_MODE = saved

    def test_compacting_uses_the_same_line(self):
        with star_font():
            cli.client = ScriptedClient(self.slow(0.25, text("summary")))
            cursor = cursor_log()
            cli._refresh_star()
            history = self.MESSAGES + [{"role": "assistant", "content": "hi"}]
            cli.compact_messages([dict(m) for m in history])
            self.assertIn(f"{cli.STAR_IDLE} Compacting conversation...", output())
            self.assertIsNone(cli._STAR["text"])
            self.assertEqual(cursor, [False, True])

    def test_ticks_do_nothing_when_no_status_line_is_showing(self):
        with star_font():
            cli._refresh_star()
            cli._star_tick()
            cli._clear_status_line()
            cli._abandon_status_line()
            self.assertFalse(any(g in output() for g in GLYPHS))

    def test_exit_with_the_line_still_showing_restores_the_cursor(self):
        with star_font():
            cursor = cursor_log()
            cli._refresh_star()
            cli._show_status_line("Thinking...")
            cli._abandon_status_line()  # registered with atexit
            self.assertEqual(cursor, [False, True])
            cli._abandon_status_line()
            self.assertEqual(cursor, [False, True])


class FakeRegistry:
    """Stands in for winreg: one key, values in a dict."""
    HKEY_CURRENT_USER, KEY_SET_VALUE, KEY_QUERY_VALUE, REG_SZ = "HKCU", 2, 1, 1

    def __init__(self, fail=None):
        self.values, self.fail, self.opened = {}, fail, []

    @contextlib.contextmanager
    def _key(self, root, path):
        if self.fail:
            raise self.fail
        self.opened.append((root, path))
        yield self

    def CreateKeyEx(self, root, path, reserved, access):
        return self._key(root, path)

    def OpenKey(self, root, path, reserved, access):
        return self._key(root, path)

    def SetValueEx(self, key, name, reserved, kind, value):
        self.values[name] = (kind, value)

    def QueryValueEx(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name][1], self.values[name][0]

    def DeleteValue(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        del self.values[name]


class InstallTests(unittest.TestCase):
    @contextlib.contextmanager
    def machine(self, registry=None, loaded=1):
        """A fake user profile: LOCALAPPDATA and the .eustace folder in a temp folder, a fake registry, and GDI
        calls recorded. Windows "has the font loaded" once it was announced and until it is unloaded."""
        registry = registry or FakeRegistry()
        announced = []
        self.in_session = in_session = set()

        def announce(path, add):
            announced.append((path, add))
            if loaded:
                in_session.add(path) if add else in_session.discard(path)
            return loaded

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}), \
                mock.patch.object(cli, "winreg", registry), \
                mock.patch.object(cli, "_announce_font", announce), \
                mock.patch.object(cli, "_font_family_loaded", lambda: bool(in_session)), \
                mock.patch.object(cli, "_UPDATE_HOME", os.path.join(tmp, ".eustace")), \
                mock.patch.object(cli, "SHIPPED_FONT_PATH", FONT), \
                contextlib.redirect_stdout(io.StringIO()) as printed:
            self.legacy = os.path.join(tmp, "Microsoft", "Windows", "Fonts", cli.STAR_FONT_FILE)
            self.mark = os.path.join(tmp, ".eustace", cli._FONT_REMOVED_MARK)
            self.assertNotEqual(cli._user_font_path(), self.legacy)
            self.assertEqual(os.path.dirname(cli._user_font_path()), os.path.dirname(self.legacy))
            yield cli._user_font_path(), registry, announced, printed

    def old_install(self, registry, registered=True, loaded=True):
        """What 2.4.0 and earlier left behind: an earlier build of the font under the plain file name."""
        os.makedirs(os.path.dirname(self.legacy), exist_ok=True)
        with open(self.legacy, "wb") as f:
            f.write(b"the font as it was built on 13 Nov")
        if registered:
            registry.values["Eustace Mono (TrueType)"] = (registry.REG_SZ, self.legacy)
        if loaded:
            self.in_session.add(self.legacy)

    def test_install_copies_registers_for_the_user_only_and_loads(self):
        with self.machine() as (dest, registry, announced, printed):
            self.assertEqual(cli._install_star_font(), 0)
            with open(dest, "rb") as a, open(FONT, "rb") as b:
                self.assertEqual(a.read(), b.read())
            self.assertEqual(registry.values, {"Eustace Mono (TrueType)": (registry.REG_SZ, dest)})
            self.assertEqual(set(registry.opened), {("HKCU", r"Software\Microsoft\Windows NT\CurrentVersion\Fonts")})
            self.assertEqual(announced, [(dest, True)])
            self.assertIn("puts your font back when it exits", printed.getvalue())
            self.assertIn("--remove-font", printed.getvalue())
            self.assertNotIn("[!!]", printed.getvalue())

    def test_installing_again_does_not_rewrite_a_font_that_is_in_use(self):
        with self.machine() as (dest, registry, announced, printed):
            cli._install_star_font()
            with mock.patch.object(cli.shutil, "copyfile", side_effect=PermissionError("in use")):
                self.assertEqual(cli._install_star_font(), 0)

    def test_a_damaged_copy_is_replaced(self):
        with self.machine() as (dest, registry, announced, printed):
            os.makedirs(os.path.dirname(dest))
            with open(dest, "wb") as f:
                f.write(b"half a font")
            self.assertEqual(cli._install_star_font(), 0)
            self.assertEqual(os.path.getsize(dest), os.path.getsize(FONT))
            self.assertEqual(cli._installed_font_files(), [dest])   # no ".part" file left behind

    def test_the_installed_file_is_named_for_the_font_it_holds(self):
        with self.machine() as (dest, registry, announced, printed), tempfile.TemporaryDirectory() as other:
            self.assertRegex(os.path.basename(dest), r"^EustaceMono-Regular-[0-9a-f]{8}\.ttf$")
            changed = os.path.join(other, cli.STAR_FONT_FILE)
            with open(FONT, "rb") as f, open(changed, "wb") as g:
                g.write(f.read() + b"\0")
            with mock.patch.object(cli, "SHIPPED_FONT_PATH", changed):
                self.assertNotEqual(cli._user_font_path(), dest)   # another build of the font is another file

    def test_a_new_build_never_writes_over_the_old_file_which_windows_keeps_locked(self):
        # The bug in 2.4.0: the font changed on 30 Nov, every install then copied it over the loaded file,
        # Windows refused, and the install stopped before registering or loading anything.
        with self.machine() as (dest, registry, announced, printed):
            self.old_install(registry)
            real_copy, real_remove, legacy = cli.shutil.copyfile, os.remove, self.legacy

            def copy(src, dst):
                if os.path.normcase(dst) == os.path.normcase(legacy):
                    raise PermissionError(13, "Permission denied")
                return real_copy(src, dst)

            def remove(path):
                if os.path.normcase(path) == os.path.normcase(legacy):
                    raise PermissionError(13, "Permission denied")   # a window still draws with it
                return real_remove(path)

            with mock.patch.object(cli.shutil, "copyfile", copy), mock.patch.object(cli.os, "remove", remove):
                self.assertEqual(cli._install_star_font(brief=True), 0)
                self.assertTrue(cli._same_file_bytes(FONT, dest))
                self.assertEqual(registry.values, {"Eustace Mono (TrueType)": (registry.REG_SZ, dest)})
                self.assertEqual(announced, [(legacy, False), (dest, True)])
                self.assertTrue(os.path.exists(legacy), "still locked: left for a later start")
                self.assertIn("previous version until they are closed", printed.getvalue())
                self.assertNotIn("[!!]", printed.getvalue())
            # Windows has let go of the old file (the window was closed): the next start deletes it, silently
            said = printed.getvalue()
            REAL_ENSURE()
            self.assertEqual(cli._installed_font_files(), [dest])
            self.assertEqual(printed.getvalue(), said)
            self.assertEqual(announced[-1], (legacy, False))
            self.assertEqual(announced.count((dest, True)), 1, "the font is loaded once, not at every start")

    def test_a_copy_that_fails_stops_before_the_registry(self):
        with self.machine() as (dest, registry, announced, printed):
            with mock.patch.object(cli.shutil, "copyfile", side_effect=PermissionError("in use")):
                self.assertEqual(cli._install_star_font(), 1)
            self.assertEqual((registry.values, announced), ({}, []))
            self.assertIn("close it", printed.getvalue())

    def test_a_registry_refusal_is_reported(self):
        with self.machine(FakeRegistry(fail=PermissionError("denied by policy"))) as (dest, registry, announced, printed):
            self.assertEqual(cli._install_star_font(), 1)
            self.assertEqual(announced, [])
            self.assertIn("denied by policy", printed.getvalue())

    def test_windows_refusing_to_load_the_font_is_said_plainly(self):
        with self.machine(loaded=0) as (dest, registry, announced, printed):
            self.assertEqual(cli._install_star_font(), 0)
            self.assertIn("did not load it", printed.getvalue())

    def test_a_missing_font_file_is_an_error(self):
        with self.machine() as (dest, registry, announced, printed):
            with mock.patch.object(cli, "_star_font_source", lambda: None):
                self.assertEqual(cli._install_star_font(), 1)
            self.assertFalse(os.path.exists(dest))

    def test_the_source_checkout_copy_is_found_when_nothing_is_installed(self):
        with mock.patch.object(cli, "SHIPPED_FONT_PATH", os.path.join(ROOT, "nowhere", "x.ttf")):
            self.assertEqual(os.path.normcase(cli._star_font_source()), os.path.normcase(FONT))

    def test_setup_and_updates_install_once_and_then_stay_silent(self):
        with self.machine() as (dest, registry, announced, printed):
            self.assertEqual(cli._install_star_font(brief=True), 0)
            self.assertTrue(os.path.isfile(dest))
            self.assertEqual(registry.values, {"Eustace Mono (TrueType)": (registry.REG_SZ, dest)})
            first = printed.getvalue()
            self.assertIn("puts your font back when it exits", first)
            self.assertLessEqual(first.count("\n"), 2)
            self.assertEqual(cli._install_star_font(brief=True), 0)
            self.assertEqual(printed.getvalue(), first, "nothing more is printed once the font is in place")

    def test_star_off_keeps_setup_and_updates_from_installing_but_not_the_explicit_flag(self):
        with self.machine() as (dest, registry, announced, printed), tempfile.TemporaryDirectory() as home, \
                mock.patch.object(cli, "_UPDATE_HOME", home):
            for off in ("off", " OFF "):
                with open(os.path.join(home, "config.json"), "w", encoding="utf-8") as f:
                    json.dump({"star": off}, f)
                self.assertEqual(cli._install_star_font(brief=True), 0)
                self.assertFalse(os.path.exists(dest))
                self.assertEqual((registry.values, announced, printed.getvalue()), ({}, [], ""))
            self.assertEqual(cli._install_star_font(), 0)
            self.assertTrue(os.path.isfile(dest))

    def test_anything_but_off_does_not_opt_out(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(cli, "_UPDATE_HOME", home):
            self.assertFalse(cli._star_opted_out())  # no config at all
            for content in ('{"star": "auto"}', '{"star": "on"}', '{"star": false}', '{}', '[]', 'not json'):
                with open(os.path.join(home, "config.json"), "w", encoding="utf-8") as f:
                    f.write(content)
                self.assertFalse(cli._star_opted_out(), content)

    def test_an_update_installs_the_font_and_survives_its_failure(self):
        from _harness import sandbox as box
        with box(), contextlib.redirect_stdout(io.StringIO()) as printed:
            calls = []
            cli._install_star_font = lambda brief=False: calls.append(brief) or 0
            self.assertEqual(cli._post_update(["1.7.0", "-"]), 0)
            self.assertEqual(calls, [True])

            def broken(brief=False):
                raise OSError("font folder is read-only")
            cli._install_star_font = broken
            self.assertEqual(cli._post_update(["1.7.0", "-"]), 0)
            self.assertIn("font folder is read-only", printed.getvalue())

    def test_a_start_installs_the_font_when_it_is_missing_and_says_nothing(self):
        # an install from the package index never runs setup.ps1, which is where the font used to come from
        with self.machine() as (dest, registry, announced, printed):
            REAL_ENSURE()
            self.assertTrue(cli._same_file_bytes(FONT, dest))
            self.assertEqual(registry.values, {"Eustace Mono (TrueType)": (registry.REG_SZ, dest)})
            self.assertEqual(announced, [(dest, True)])
            REAL_ENSURE()
            self.assertEqual(announced, [(dest, True)], "a font in place is left alone")
            self.assertEqual(printed.getvalue(), "")

    def test_a_start_repairs_each_thing_that_can_be_missing(self):
        # 2.4.0 took "the file exists" to mean "the font is installed" and never looked at the other two
        with self.machine() as (dest, registry, announced, printed):
            REAL_ENSURE()
            del registry.values["Eustace Mono (TrueType)"]        # unregistered: Windows stops loading it at logon
            REAL_ENSURE()
            self.assertEqual(registry.values, {"Eustace Mono (TrueType)": (registry.REG_SZ, dest)})
            self.in_session.clear()                                # registered, but not loaded in this logon
            del announced[:]
            REAL_ENSURE()
            self.assertEqual(announced, [(dest, True)])
            registry.values["Eustace Mono (TrueType)"] = (registry.REG_SZ, self.legacy)   # points at a file long gone
            REAL_ENSURE()
            self.assertEqual(registry.values, {"Eustace Mono (TrueType)": (registry.REG_SZ, dest)})
            self.assertEqual(printed.getvalue(), "")

    def test_a_start_moves_an_install_from_before_the_font_changed(self):
        cases = {"as 2.4.0 left a working install": dict(),
                 "file left behind by --remove-font, unregistered and not loaded": dict(registered=False, loaded=False)}
        for name, kwargs in cases.items():
            with self.subTest(name), self.machine() as (dest, registry, announced, printed):
                self.old_install(registry, **kwargs)
                REAL_ENSURE()
                self.assertEqual(cli._installed_font_files(), [dest])
                self.assertEqual(registry.values, {"Eustace Mono (TrueType)": (registry.REG_SZ, dest)})
                self.assertEqual(self.in_session, {dest})
                self.assertEqual(printed.getvalue(), "")

    def test_a_start_leaves_the_font_alone_when_it_is_switched_off_or_was_removed(self):
        with self.machine() as (dest, registry, announced, printed):
            os.makedirs(cli._UPDATE_HOME)
            with open(os.path.join(cli._UPDATE_HOME, "config.json"), "w", encoding="utf-8") as f:
                json.dump({"star": "off"}, f)
            REAL_ENSURE()
            self.assertEqual((cli._installed_font_files(), registry.values, announced), ([], {}, []))
        with self.machine() as (dest, registry, announced, printed):
            cli._install_star_font()
            cli._remove_star_font()
            self.assertTrue(os.path.exists(self.mark))
            del announced[:]
            REAL_ENSURE()
            self.assertEqual((cli._installed_font_files(), registry.values, announced), ([], {}, []))
            # setup, an update or --install-font brings it back, and starts look after it again
            self.assertEqual(cli._install_star_font(brief=True), 0)
            self.assertFalse(os.path.exists(self.mark))
            self.assertEqual(cli._installed_font_files(), [dest])

    def test_a_removed_font_whose_file_windows_still_holds_does_not_come_back(self):
        # --remove-font in a window that uses the font: the registration goes and the file stays. 2.4.0 then
        # saw the file, took the font for installed, and left it unregistered for good.
        with self.machine() as (dest, registry, announced, printed):
            cli._install_star_font()
            with mock.patch.object(cli.os, "remove", side_effect=PermissionError("in use")):
                cli._remove_star_font()
            self.assertEqual(cli._installed_font_files(), [dest])
            del announced[:]
            REAL_ENSURE()
            self.assertEqual((registry.values, announced), ({}, []))

    def test_a_font_that_will_not_install_is_logged_and_never_stops_eustace(self):
        for failure in (PermissionError("blocked by policy"), RuntimeError("something else")):
            with self.subTest(failure=failure), self.machine() as (dest, registry, announced, printed), \
                    self.assertLogs("eustace", level="WARNING") as logged:
                with mock.patch.object(cli.shutil, "copyfile", side_effect=failure):
                    REAL_ENSURE()
                    REAL_ENSURE()   # and it is tried again at the next start
                self.assertEqual(len(logged.records), 2)
                self.assertIn(str(failure), logged.output[0])
                self.assertEqual(printed.getvalue(), "")

    def test_the_font_check_comes_before_the_window_font_is_chosen(self):
        with open(os.path.join(ROOT, "cli.py"), encoding="utf-8") as f:
            source = f.read()
        body = source[source.index("def main():"):]
        self.assertLess(body.index("_ensure_star_font()"), body.index("_adopt_star_font()"))
        self.assertLess(body.index("_setup_logging()"), body.index("_ensure_star_font()"))

    def test_setup_installs_the_font_through_the_installed_command(self):
        with open(os.path.join(ROOT, "setup.ps1"), encoding="utf-8") as f:
            setup = f.read()
        self.assertIn("--install-font auto", setup)
        self.assertLess(setup.index("pipx install"), setup.index("--install-font auto"))

    def test_the_badges_use_only_plain_characters(self):
        for badge, word in ((cli.AUTO_BADGE, "AUTO"), (cli.ADMIN_BADGE, "ADMIN")):
            self.assertTrue(badge.isascii(), "the symbols used before showed as boxes in the console")
            self.assertIn(word, badge)

    def test_remove_undoes_install(self):
        with self.machine() as (dest, registry, announced, printed):
            cli._install_star_font()
            self.assertEqual(cli._remove_star_font(), 0)
            self.assertFalse(os.path.exists(dest))
            self.assertEqual(registry.values, {})
            self.assertEqual(announced[-1], (dest, False))

    def test_remove_takes_every_build_of_the_font(self):
        with self.machine() as (dest, registry, announced, printed):
            self.old_install(registry)
            cli._install_star_font()
            with open(self.legacy, "wb") as f:   # an old build that could not be deleted at the time
                f.write(b"old")
            self.assertEqual(cli._remove_star_font(), 0)
            self.assertEqual(cli._installed_font_files(), [])
            self.assertEqual({path for path, add in announced if not add}, {dest, self.legacy})

    def test_remove_when_nothing_is_installed(self):
        with self.machine() as (dest, registry, announced, printed):
            self.assertEqual(cli._remove_star_font(), 0)
            self.assertEqual(announced, [])
            self.assertIn("not installed", printed.getvalue())

    def test_remove_with_the_file_still_in_use_says_what_is_left(self):
        with self.machine() as (dest, registry, announced, printed):
            cli._install_star_font()
            with mock.patch.object(cli.os, "remove", side_effect=PermissionError("in use")):
                self.assertEqual(cli._remove_star_font(), 0)
            self.assertEqual(registry.values, {})
            self.assertIn(dest, printed.getvalue())

    def test_the_flags_are_documented_and_never_start_a_session(self):
        cli_py = os.path.join(ROOT, "cli.py")
        shown = subprocess.run([sys.executable, cli_py, "--help"], capture_output=True, text=True, timeout=120)
        self.assertIn("--install-font", shown.stdout)
        self.assertIn("--remove-font", shown.stdout)
        with open(cli_py, encoding="utf-8") as f:
            source = f.read()
        # both are handled where --update is: before the API client, the config or the console exist
        self.assertLess(source.index('if "--install-font" in _ARGS'), source.index("DEV_MODE = "))
        self.assertLess(source.index('if "--remove-font" in _ARGS'), source.index("DEV_MODE = "))


# Runs in a classic console window of its own (started through conhost.exe): installs the font for real, asks Windows (GDI, which the classic console
# draws with) whether it can see the font and the star glyphs, then switches that console to the font and reads
# the face back the way Eustace does.
REAL_CONSOLE_SCRIPT = r'''
import contextlib, ctypes, io, json, os, shutil, sys, winreg
from ctypes import wintypes
sys.argv = ["cli"]
out = {}
try:
    sys.path.insert(0, ROOT)
    import cli
    cli._UPDATE_HOME = os.path.dirname(RESULT)   # the "removed" mark goes here, not into the runner's own folder
    names = lambda: sorted(os.path.basename(p) for p in cli._installed_font_files())
    out["family_at_first"] = cli._font_family_loaded()
    old = os.environ.get("EUSTACE_OLD_FONT", "")
    if os.path.isfile(old):
        # An install from before the font changed on 30 Nov: the old build under the plain name, registered,
        # and loaded the way Windows loads a registered font at logon.
        legacy = os.path.join(cli._user_font_dir(), cli.STAR_FONT_FILE)
        os.makedirs(os.path.dirname(legacy), exist_ok=True)
        shutil.copyfile(old, legacy)
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, cli._FONT_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, cli._FONT_REG_VALUE, 0, winreg.REG_SZ, legacy)
        out["old_loaded"] = cli._announce_font(legacy, add=True)
        out["old_family"] = cli._font_family_loaded()
        try:   # what 2.4.0 did next: copy the new build over it
            shutil.copyfile(cli._star_font_source(), legacy)
            out["old_overwrite"] = "written"
        except OSError as e:
            out["old_overwrite"] = type(e).__name__ + ": " + str(e)
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            out["upgrade"] = cli._install_star_font(brief=True)
        out["upgrade_said"] = said.getvalue()
        out["upgrade_files"] = names()
        out["upgrade_registered"] = os.path.basename(cli._registered_font_path() or "")
        out["upgrade_family"] = cli._font_family_loaded()
    out["install"] = cli._install_star_font()
    out["install_files"] = names()
    out["install_family"] = cli._font_family_loaded()
    gdi32, user32, k32 = ctypes.WinDLL("gdi32"), ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetDC.restype = wintypes.HDC
    gdi32.CreateFontW.restype = wintypes.HFONT
    gdi32.CreateFontW.argtypes = [ctypes.c_int] * 5 + [wintypes.DWORD] * 8 + [wintypes.LPCWSTR]
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.GetTextFaceW.argtypes = [wintypes.HDC, ctypes.c_int, wintypes.LPWSTR]
    gdi32.GetGlyphIndicesW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.WORD), wintypes.DWORD]
    dc = user32.GetDC(None)
    font = gdi32.CreateFontW(16, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 0, 0, cli.STAR_FONT_FAMILY)
    gdi32.SelectObject(dc, font)
    face = ctypes.create_unicode_buffer(64)
    gdi32.GetTextFaceW(dc, 64, face)
    out["gdi_face"] = face.value
    stars = "".join(chr(cli.STAR_BASE + i) for i in range(16))
    indices = (wintypes.WORD * 16)()
    gdi32.GetGlyphIndicesW(dc, stars, 16, indices, 1)  # GGI_MARK_NONEXISTING_GLYPHS: missing ones come back 0xFFFF
    out["gdi_glyphs"] = list(indices)
    sizes = (ctypes.c_int * 16)()
    gdi32.GetCharWidth32W.argtypes = [wintypes.HDC, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_int)]
    gdi32.GetCharWidth32W(dc, cli.STAR_BASE, cli.STAR_BASE + 15, sizes)
    letter = (ctypes.c_int * 1)()
    gdi32.GetCharWidth32W(dc, ord("M"), ord("M"), letter)
    out["gdi_widths"] = [list(sizes), letter[0]]

    class TEXTMETRICW(ctypes.Structure):
        _fields_ = [(n, wintypes.LONG) for n in ("tmHeight", "tmAscent", "tmDescent", "tmInternalLeading",
                    "tmExternalLeading", "tmAveCharWidth", "tmMaxCharWidth", "tmWeight", "tmOverhang",
                    "tmDigitizedAspectX", "tmDigitizedAspectY")] + [(n, wintypes.WCHAR) for n in (
                    "tmFirstChar", "tmLastChar", "tmDefaultChar", "tmBreakChar")] + [(n, wintypes.BYTE) for n in (
                    "tmItalic", "tmUnderlined", "tmStruckOut", "tmPitchAndFamily", "tmCharSet")]
    tm = TEXTMETRICW()
    gdi32.GetTextMetricsW.argtypes = [wintypes.HDC, ctypes.POINTER(TEXTMETRICW)]
    gdi32.GetTextMetricsW(dc, ctypes.byref(tm))
    out["gdi_pitch_and_family"] = tm.tmPitchAndFamily & 0xFF

    out["face_before"] = cli._console_font_face()
    out["hosted"] = cli._console_is_hosted()
    info = cli._ConsoleFontInfoEx()
    info.cbSize = ctypes.sizeof(info)
    handle = cli._kernel32.GetStdHandle(cli._STD_OUTPUT_HANDLE)
    cli._kernel32.GetCurrentConsoleFontEx(handle, False, ctypes.byref(info))
    k32.SetCurrentConsoleFontEx.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(cli._ConsoleFontInfoEx)]
    out["code_page"] = k32.GetConsoleOutputCP()
    out["window"] = cli._console_window_class()

    def switch_to(face):
        info.FaceName, info.FontFamily, info.FontWeight, info.nFont = face, 0x36, 400, 0
        info.dwFontSize.X, info.dwFontSize.Y = 0, 16
        ok = bool(k32.SetCurrentConsoleFontEx(handle, False, ctypes.byref(info)))
        return [ok, cli._console_font_face()]
    out["control"] = switch_to("Courier New")   # a stock font: shows this console can change fonts at all
    out["missing"] = switch_to("No Such Font")  # what the console does with a name it cannot use
    out["before_adopt"] = [cli._console_font_face(), cli._read_console_font().dwFontSize.Y]
    out["adopted"] = cli._adopt_star_font()   # what Eustace does at startup
    out["face_after"] = cli._console_font_face()
    out["height_after"] = cli._read_console_font().dwFontSize.Y
    out["star_on"] = cli._star_reason()
    cli._restore_console_font()               # and at exit
    out["restored"] = [cli._console_font_face(), cli._read_console_font().dwFontSize.Y]
    out["remove"] = cli._remove_star_font()
    out["remove_files"] = names()
    out["remove_registered"] = cli._registered_font_path()
    out["remove_family"] = cli._font_family_loaded()
except BaseException:
    import traceback
    out["error"] = traceback.format_exc()
with open(RESULT, "w", encoding="utf-8") as f:
    json.dump(out, f)
'''


class WindowsTerminalTests(unittest.TestCase):
    """2.21.1: in Windows Terminal Eustace leaves a settings file that gives the PowerShell profiles the star's
    font, and the star is on only when everything says the tab is drawn with it."""
    PS, PS7, CMD = "61c54bbd-c2c6-5271-96e7-009a87ff44bf", "574e775e-4f2a-5b96-ac1e-a2962a402336", "0caa0dad-35be-5f56-a8ff-afceeeaa6101"

    @contextlib.contextmanager
    def pc(self, profile=PS, terminal=True, installed=True, settings="{}", starts=(), config=None):
        """A user's AppData with Windows Terminal's settings in it, and this process as a tab of it."""
        env = {"WT_SESSION": "1", "WT_PROFILE_ID": "{" + profile.upper() + "}"} if terminal else {}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp, **env}), \
                mock.patch.object(cli, "_UPDATE_HOME", os.path.join(tmp, ".eustace")), \
                mock.patch.object(cli, "SHIPPED_FONT_PATH", FONT), \
                mock.patch.object(cli, "_registered_font_path", lambda: cli._user_font_path() if installed else None), \
                mock.patch.object(cli, "_process_starts", lambda exe: None if starts is None else list(starts)):
            if not terminal:
                os.environ.pop("WT_SESSION", None)
                os.environ.pop("WT_PROFILE_ID", None)
            os.makedirs(cli._UPDATE_HOME)
            if config is not None:
                with open(os.path.join(cli._UPDATE_HOME, "config.json"), "w", encoding="utf-8") as f:
                    json.dump(config, f)
            if installed:
                os.makedirs(os.path.dirname(cli._user_font_path()))
                open(cli._user_font_path(), "wb").close()
            if settings is not None:
                path = os.path.join(tmp, "Packages", cli._WT_PACKAGES[0], "LocalState", "settings.json")
                os.makedirs(os.path.dirname(path))
                with open(path, "w", encoding="utf-8") as f:
                    f.write(settings)
            cli._WT_STAR.clear()
            try:
                yield tmp
            finally:
                cli._WT_STAR.clear()

    def written(self, age=0.0):
        """Eustace's file, in place since `age` seconds ago."""
        self.assertTrue(cli._sync_wt_fragment())
        when = time.time() - age
        os.utime(cli._wt_fragment_path(), (when, when))
        return when

    def test_the_file_names_the_two_powershell_profiles_and_only_the_font(self):
        with self.pc() as tmp:
            self.assertTrue(cli._sync_wt_fragment())
            path = os.path.join(tmp, "Microsoft", "Windows Terminal", "Fragments", "Eustace", "eustace.json")
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data, {"profiles": [{"updates": "{" + guid + "}", "font": {"face": "Eustace Mono"}}
                                                 for guid in (self.PS, self.PS7)]})
            self.assertEqual(os.listdir(os.path.dirname(path)), ["eustace.json"])
            self.assertTrue(cli._WT_STAR.pop("wrote"))       # the user is told once, when the window opens
            self.assertTrue(cli._sync_wt_fragment())
            self.assertNotIn("wrote", cli._WT_STAR)
            self.assertIn("eustace --remove-font", cli.WT_FONT_NOTE)

    def test_a_file_that_is_right_keeps_its_date_and_a_wrong_one_is_replaced(self):
        with self.pc():
            when = self.written(age=3600)
            self.assertTrue(cli._sync_wt_fragment())
            self.assertAlmostEqual(os.stat(cli._wt_fragment_path()).st_mtime, when, delta=1)
            with open(cli._wt_fragment_path(), "w", encoding="utf-8") as f:
                f.write("{}")
            os.utime(cli._wt_fragment_path(), (when, when))
            self.assertTrue(cli._sync_wt_fragment())
            self.assertTrue(cli._wt_fragment_in_place())
            self.assertGreater(os.stat(cli._wt_fragment_path()).st_mtime, when + 60)

    def test_nothing_is_written_outside_windows_terminal_without_the_font_or_when_the_star_is_off(self):
        for kwargs in ({"terminal": False}, {"installed": False}, {"config": {"star": "off"}}):
            with self.pc(**kwargs) as tmp:
                self.assertFalse(cli._sync_wt_fragment(), kwargs)
                self.assertFalse(os.path.exists(os.path.join(tmp, "Microsoft", "Windows Terminal")), kwargs)
        with self.pc() as tmp:
            cli._font_removed_mark(write=True)     # the user ran --remove-font
            self.assertFalse(cli._sync_wt_fragment())
            self.assertFalse(os.path.exists(os.path.join(tmp, "Microsoft", "Windows Terminal")))

    def test_a_failure_to_write_is_not_an_error(self):
        with self.pc() as tmp:
            with open(os.path.join(tmp, "Microsoft", "Windows Terminal"), "w") as f:   # a file where the folder would go
                f.write("x")
            with self.assertLogs("eustace", level="WARNING"):
                self.assertFalse(cli._sync_wt_fragment())

    def test_removing_takes_the_file_and_its_folder_and_leaves_other_apps_alone(self):
        with self.pc() as tmp:
            self.written()
            fragments = os.path.join(tmp, "Microsoft", "Windows Terminal", "Fragments")
            os.makedirs(os.path.join(fragments, "Git"))
            self.assertTrue(cli._remove_wt_fragment())
            self.assertEqual(os.listdir(fragments), ["Git"])
            self.assertFalse(cli._remove_wt_fragment())   # nothing there: nothing to say

    def test_remove_font_takes_the_file_with_it(self):
        with self.pc(), mock.patch.object(cli, "winreg", FakeRegistry()), \
                mock.patch.object(cli, "_announce_font", lambda path, add: 1), \
                contextlib.redirect_stdout(io.StringIO()) as printed:
            self.written()
            self.assertEqual(cli._remove_star_font(), 0)
            self.assertFalse(os.path.exists(cli._wt_fragment_path()))
            self.assertIn("Windows Terminal goes back to its own font", printed.getvalue())
            self.assertFalse(cli._sync_wt_fragment())   # and a start does not bring it back

    def test_settings_with_comments_and_trailing_commas_are_read(self):
        read = cli._json_with_comments
        self.assertEqual(read('// top\n{\n  "a": "x // not a comment, /* nor this */", /* c */\n  "b": [1, 2,],\n}\n'),
                         {"a": "x // not a comment, /* nor this */", "b": [1, 2]})
        self.assertEqual(read(r'{"path": "C:\\Users\\me\\", "q": "say \"hi\", ]"}'), {"path": "C:\\Users\\me\\", "q": 'say "hi", ]'})
        for broken in ("", "{", "not json", '{"a": /* never closed', '{"a": "never closed'):
            self.assertIsNone(read(broken), broken)

    def test_what_the_users_settings_say_about_the_profiles_font(self):
        font = lambda settings, guid=self.PS: cli._wt_user_font(settings, guid)
        entry = {"guid": "{" + self.PS.upper() + "}", "name": "Windows PowerShell"}
        self.assertEqual(font({}), ("", False))
        self.assertEqual(font({"profiles": {"defaults": {}, "list": [entry]}}), ("", False))
        self.assertEqual(font({"profiles": {"list": [{**entry, "font": {"face": "Consolas"}}]}}), ("Consolas", False))
        self.assertEqual(font({"profiles": [{**entry, "fontFace": "Fira Code"}]}), ("Fira Code", False))      # the old spellings
        self.assertEqual(font({"profiles": {"defaults": {"font": {"face": "Consolas"}}, "list": [entry]}}), ("Consolas", False))
        self.assertEqual(font({"profiles": {"defaults": {"font": {"face": "Consolas"}},
                                            "list": [{**entry, "font": {"face": "Eustace Mono"}}]}}), ("Eustace Mono", False))
        self.assertEqual(font({"profiles": {"defaults": {"font": {"size": 14}}, "list": [{**entry, "font": {"size": 12}}]}}), ("", False))
        self.assertEqual(font({"profiles": {"list": [{"guid": "{" + self.CMD + "}", "font": {"face": "Consolas"}}]}}), ("", False))
        self.assertEqual(font({"disabledProfileSources": ["Windows.Terminal.Wsl", "eustace"]}), ("", True))
        for odd in (None, [], "x", {"profiles": 3}, {"profiles": {"defaults": [], "list": []}}, {"profiles": {"list": {}}},
                    {"profiles": [{**entry, "font": "Consolas"}]}, {"profiles": [{**entry, "font": {"face": 3}}]}):
            self.assertIsNone(font(odd)[0], odd)

    def test_the_star_is_on_once_every_terminal_was_opened_after_the_file_was_written(self):
        now = time.time()
        with self.pc(starts=(now - 60, now - 30)):
            self.written(age=3600)
            self.assertEqual(cli._wt_font_applies(), (True, "Windows Terminal draws Windows PowerShell tabs with Eustace Mono"))
        with self.pc(profile=self.PS7, starts=(now - 60,)):
            self.written(age=3600)
            self.assertEqual(cli._wt_font_applies(), (True, "Windows Terminal draws PowerShell tabs with Eustace Mono"))

    def test_the_star_stays_off_whenever_the_font_is_not_certain(self):
        now = time.time()
        own_font = '{"profiles": {"list": [{"guid": "{%s}", "font": {"face": "Consolas"}}]}}' % self.PS
        all_fonts = '{"profiles": {"defaults": {"font": {"face": "Fira Code"}}}}'
        cases = (
            ({"starts": (now - 7200, now - 30)}, "was open before the font was set"),        # one window is older than the file
            ({"starts": ()}, "could not be told when Windows Terminal was opened"),          # e.g. a Terminal under another name
            ({"starts": None}, "could not be told when Windows Terminal was opened"),
            ({"starts": (now - 30,), "profile": self.CMD}, "PowerShell profiles only"),
            ({"starts": (now - 30,), "settings": None}, "settings were not found"),
            ({"starts": (now - 30,), "settings": "{ this is not json"}, "settings could not be read"),
            ({"starts": (now - 30,), "settings": own_font}, "give this profile the font Consolas"),
            ({"starts": (now - 30,), "settings": all_fonts}, "give this profile the font Fira Code"),
            ({"starts": (now - 30,), "settings": '{"disabledProfileSources": ["Eustace"]}'}, "switched off in Windows Terminal"),
        )
        for kwargs, why in cases:
            with self.pc(**kwargs):
                self.written(age=3600)
                on, said = cli._wt_font_applies()
                self.assertFalse(on, kwargs)
                self.assertIn(why, said)
        with self.pc(starts=(now - 30,)):                 # the file is not there yet
            self.assertIn("not set for Windows Terminal yet", cli._wt_font_applies()[1])
            self.assertFalse(cli._wt_font_applies()[0])
        with self.pc(starts=(now - 30,)):                 # the file was written a moment ago, in this very tab
            self.written(age=0)
            self.assertFalse(cli._wt_font_applies()[0])
        with self.pc(starts=(now - 30,)):                 # the font went missing
            self.written(age=3600)
            os.remove(cli._user_font_path())
            self.assertIn("is not installed", cli._wt_font_applies()[1])
        with self.pc(starts=(now - 30,), terminal=False):  # some other hosted terminal
            self.assertEqual(cli._wt_font_applies()[0], False)
            self.assertIn("this terminal's font cannot be checked", cli._wt_font_applies()[1])

    def test_a_font_the_user_set_in_terminal_themselves_needs_no_file_and_any_profile_will_do(self):
        mine = '{"profiles": {"defaults": {"font": {"face": "eustace mono"}}}} // set by hand'
        with self.pc(profile=self.CMD, settings=mine, starts=None):
            self.assertEqual(cli._wt_font_applies()[0], True)

    def test_a_second_terminal_whose_settings_differ_keeps_the_star_off(self):
        now = time.time()
        with self.pc(starts=(now - 30,)) as tmp:
            self.written(age=3600)
            preview = os.path.join(tmp, "Packages", cli._WT_PACKAGES[1], "LocalState", "settings.json")
            os.makedirs(os.path.dirname(preview))
            with open(preview, "w", encoding="utf-8") as f:
                f.write('{"profiles": {"defaults": {"fontFace": "Consolas"}}}')
            self.assertFalse(cli._wt_font_applies()[0])

    def test_status_and_the_thinking_line_follow_it_and_it_is_worked_out_once(self):
        now = time.time()
        asked = []
        with sandbox(), self.pc(starts=(now - 30,)), star_font():
            self.written(age=3600)
            cli._console_is_hosted = lambda: True
            real = cli._wt_font_applies
            with mock.patch.object(cli, "_wt_font_applies", lambda: asked.append(1) or real()):
                self.assertEqual(cli._star_reason(), (True, "Windows Terminal draws Windows PowerShell tabs with Eustace Mono"))
                self.assertTrue(cli._refresh_star())
                self.assertEqual(len(asked), 1)
            with mock.patch.object(cli, "_wt_font_applies", mock.Mock(side_effect=OSError("x"))):
                cli._WT_STAR.clear()
                self.assertEqual(cli._star_reason()[0], False)     # a check that fails is a no
            cli._update_config(star="off")
            cli._WT_STAR.clear()
            self.assertEqual(cli._star_reason()[0], False)

    @unittest.skipUnless(os.name == "nt", "asks Windows about running processes")
    def test_windows_says_when_a_running_program_was_started(self):
        starts = cli._process_starts(os.path.basename(sys.executable))
        self.assertTrue(starts)
        now = time.time()
        self.assertTrue(any(now - 3600 < s <= now + 1 for s in starts), (starts, now))
        self.assertEqual(cli._process_starts("no-such-program-eustace.exe"), [])


@unittest.skipUnless(os.environ.get("GITHUB_ACTIONS"), "installs a font for the current user; only on a CI runner")
class RealConsoleTests(unittest.TestCase):
    """On a stock Windows runner: a font installed for one user, without admin rights, is usable by the classic
    console, and Eustace reads its name back. (Whether a managed PC's policy allows the same is for that PC to say.)"""

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            result = os.path.join(tmp, "result.json")
            script = os.path.join(tmp, "probe.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write(f"ROOT = {ROOT!r}\nRESULT = {result!r}\n" + REAL_CONSOLE_SCRIPT)
            # Started plainly, the runner gives the script a pseudo console (window class "PseudoConsoleWindow"),
            # which accepts any font name and changes nothing. conhost.exe opens the classic window.
            conhost = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "conhost.exe")
            subprocess.run([conhost, sys.executable, script], timeout=180)
            for _ in range(120):
                if os.path.exists(result) and os.path.getsize(result):
                    break
                time.sleep(0.5)
            with open(result, encoding="utf-8") as f:
                cls.result = json.load(f)
        print("\nreal console probe:", json.dumps({**cls.result, "gdi_glyphs": len(set(cls.result.get("gdi_glyphs", []))),
                                                   "gdi_widths": str(cls.result.get("gdi_widths"))}))

    def test_the_probe_ran_and_the_install_succeeded(self):
        self.assertNotIn("error", self.result, self.result.get("error"))
        self.assertEqual(self.result["install"], 0)
        self.assertEqual(self.result["remove"], 0)

    def test_eustace_can_tell_whether_windows_has_the_font_loaded(self):
        self.assertFalse(self.result["family_at_first"], "the runner already had the font; the checks below prove less")
        self.assertTrue(self.result["install_family"])
        self.assertIn(os.path.basename(cli._user_font_path()), self.result["install_files"])
        self.assertIsNone(self.result["remove_registered"])

    def test_an_install_from_before_the_font_changed_moves_to_the_new_font(self):
        if "upgrade" not in self.result:
            self.skipTest("the workflow did not fetch the old font (EUSTACE_OLD_FONT)")
        self.assertEqual(self.result["old_loaded"], 1, "Windows did not load the old font, so nothing was tested")
        self.assertTrue(self.result["old_family"])
        self.assertEqual(self.result["upgrade"], 0, self.result["upgrade_said"])
        self.assertNotIn("[!!]", self.result["upgrade_said"])
        self.assertIn(os.path.basename(cli._user_font_path()), self.result["upgrade_files"])
        self.assertEqual(self.result["upgrade_registered"], os.path.basename(cli._user_font_path()))
        self.assertTrue(self.result["upgrade_family"])

    def test_windows_refuses_to_write_over_a_font_file_it_has_loaded(self):
        # Why 2.4.0's install ended in "permission denied" once the font had changed. If this ever fails, Windows
        # stopped locking loaded fonts and the hash in the file name is no longer needed.
        if "old_overwrite" not in self.result:
            self.skipTest("the workflow did not fetch the old font (EUSTACE_OLD_FONT)")
        self.assertTrue(self.result["old_overwrite"].startswith("PermissionError"), self.result["old_overwrite"])

    def test_windows_resolves_the_font_by_name_and_finds_all_sixteen_stars(self):
        self.assertEqual(self.result["gdi_face"], cli.STAR_FONT_FAMILY)
        self.assertNotIn(0xFFFF, self.result["gdi_glyphs"])
        self.assertEqual(len(set(self.result["gdi_glyphs"])), 16)

    def test_the_stars_are_as_wide_as_a_letter(self):
        stars, letter = self.result["gdi_widths"]
        self.assertEqual(set(stars), {letter})

    def test_the_console_takes_the_font_and_eustace_reads_its_name(self):
        if self.result["window"] != cli._CLASSIC_CONSOLE_WINDOW:
            self.skipTest(f"no classic console on this runner (window class {self.result['window']!r})")
        self.assertFalse(self.result["hosted"])
        self.assertEqual(self.result["control"], [True, "Courier New"], "this console cannot change fonts at all")
        self.assertNotEqual(self.result["missing"][1], "No Such Font")
        self.assertNotEqual(self.result["face_before"], cli.STAR_FONT_FAMILY)
        # Eustace's own startup switch and exit restore, on this real window
        self.assertTrue(self.result["adopted"])
        self.assertEqual(self.result["face_after"], cli.STAR_FONT_FAMILY)
        self.assertEqual(self.result["height_after"], self.result["before_adopt"][1])
        self.assertTrue(self.result["star_on"][0], self.result["star_on"][1])
        self.assertEqual(self.result["restored"], self.result["before_adopt"])

    def test_windows_classifies_the_font_the_way_the_console_requires(self):
        value = self.result["gdi_pitch_and_family"]
        self.assertEqual(value & 0xF0, 0x30, "FF_MODERN")
        self.assertEqual(value & 0x01, 0, "the low bit is set for variable-pitch fonts")


if __name__ == "__main__":
    unittest.main()
