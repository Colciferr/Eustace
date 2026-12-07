"""2.12.3: the authorization bar. GenAI.mil's website carries a green bar across its top that reads "APPROVED FOR
IL5 - CUI AND PII AUTHORIZED - NO PHI". Eustace shows the same bar across the top of its screen while it is
talking to GenAI.mil, and only then: of any other service the line would be false."""
import unittest
from unittest import mock

from _harness import cli, sandbox, output
from test_screen import bare_screen

GENAI = "https://api.genai.mil/v1"
LINE = "APPROVED FOR IL5 - CUI AND PII AUTHORIZED - NO PHI"


class Base(unittest.TestCase):
    def setUp(self):
        saved = (cli.BACKEND_BASE_URL, cli.BACKEND_NAME, cli.DEV_MODE)
        self.addCleanup(lambda: [setattr(cli, n, v) for n, v in zip(("BACKEND_BASE_URL", "BACKEND_NAME", "DEV_MODE"), saved)])
        self.endpoint(GENAI)
        cli.DEV_MODE = False

    @staticmethod
    def endpoint(url):
        cli.BACKEND_BASE_URL, cli.BACKEND_NAME = url, cli._backend_name(url)


def painted(screen, columns, rows=30):
    """The screen as the view would paint it at this size: its rows as text, and the style of each row's cells."""
    from prompt_toolkit.application.current import set_app
    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.layout.mouse_handlers import MouseHandlers
    from prompt_toolkit.layout.screen import Screen, WritePosition

    screen._size = lambda: Size(rows=rows, columns=columns)
    canvas = Screen()
    screen.app.render_counter += 1   # as each real paint does; the parts keep what they drew for one paint
    with set_app(screen.app):
        screen.app.layout.container.write_to_screen(
            canvas, MouseHandlers(), WritePosition(xpos=0, ypos=0, width=columns, height=rows), "", True, None)
    cells = [[canvas.data_buffer[y][x] for x in range(columns)] for y in range(rows)]
    return ["".join(c.char for c in row) for row in cells], [[c.style for c in row] for row in cells]


class WordingTests(Base):
    def test_the_line_is_the_websites_word_for_word_in_plain_ascii(self):
        self.assertEqual(cli.IL5_BANNER, LINE)
        for wording in (cli.IL5_BANNER, *cli.IL5_BANNER_SHORTER):
            self.assertTrue(wording.isascii() and wording == wording.upper() and wording.isprintable(), wording)

    def test_it_fills_the_row_with_the_line_in_the_middle(self):
        for columns in (50, 51, 80, 123, 240):
            row = cli.il5_banner(columns)
            self.assertEqual(len(row), columns)
            self.assertEqual(row.strip(), LINE)
            left, right = len(row) - len(row.lstrip()), len(row) - len(row.rstrip())
            self.assertLessEqual(abs(left - right), 1, columns)

    def test_a_narrow_window_gets_the_longest_wording_that_fits_and_never_a_cut_one(self):
        wordings = (cli.IL5_BANNER, *cli.IL5_BANNER_SHORTER)
        self.assertEqual(sorted(wordings, key=len, reverse=True), list(wordings))
        for columns in range(0, 60):
            row = cli.il5_banner(columns)
            fits = [w for w in wordings if len(w) <= columns]
            self.assertEqual(row.strip(), fits[0] if fits else "", columns)
            self.assertEqual(len(row), columns if fits else 0, columns)
        for wording in wordings[:-1]:                    # what is dropped is never the limit on health records
            self.assertIn("NO PHI", wording)
        for wording in wordings:
            self.assertIn("IL5", wording)

    def test_only_genai_mil_is_called_approved(self):
        for url in ("https://api.genai.mil/v1", "https://genai.mil/stark/api/v1", "https://API.GenAI.mil/v1",
                    "https://a.b.genai.mil:8443/v1"):
            self.endpoint(url)
            self.assertEqual(cli.il5_banner(80).strip(), LINE, url)
        for url in ("", "https://generativelanguage.googleapis.com/v1beta/openai/", "http://localhost:11434/v1",
                    "https://genai.mil.example.com/v1", "https://notgenai.mil/v1", "https://example.com/genai.mil/v1",
                    "https://genai.mil@example.com/v1", "https://example.com/v1?host=api.genai.mil",
                    "https://genai.mil.evil/v1", "https://xn--genai-9ra.mil/v1", "not an address", "https://[::1"):
            cli.BACKEND_BASE_URL = url
            self.assertEqual(cli.il5_banner(80), "", url)

    def test_devmode_never_shows_it_whatever_the_address_says(self):
        cli.DEV_MODE = True
        self.assertEqual(cli.il5_banner(80), "")


class ScreenTests(Base):
    def test_it_is_the_top_row_white_on_green_from_edge_to_edge(self):
        with sandbox(), bare_screen() as screen:
            self.endpoint(GENAI)
            for columns in (140, 80, 50):
                rows, styles = painted(screen, columns)
                self.assertEqual(rows[0].strip(), LINE, columns)
                self.assertTrue(all("class:il5" in style for style in styles[0]), columns)   # the bar has no gaps
                self.assertTrue(rows[1].startswith(" Eustace"), columns)                     # the old top row is under it
                self.assertFalse(any("class:il5" in style for row in styles[1:] for style in row))
            self.assertEqual(cli._FS_STYLE["il5"], "bg:#007a33 #ffffff bold")

    def test_a_narrow_window_shortens_it_and_a_tiny_one_goes_without(self):
        with sandbox(), bare_screen() as screen:
            self.endpoint(GENAI)
            for columns, wording in ((49, "IL5 - CUI AND PII AUTHORIZED - NO PHI"), (30, "IL5 - CUI AND PII - NO PHI"),
                                     (14, "IL5 - NO PHI"), (5, "IL5")):
                rows, styles = painted(screen, columns)
                self.assertEqual(rows[0].strip(), wording, columns)
                self.assertTrue(all("class:il5" in style for style in styles[0]), columns)
            rows, styles = painted(screen, 2)
            self.assertFalse(any("class:il5" in style for row in styles for style in row))

    def test_another_service_has_no_bar_and_loses_no_row(self):
        with sandbox(), bare_screen() as screen:
            self.endpoint("https://llm.example.org/v1")
            rows, styles = painted(screen, 120)
            self.assertTrue(rows[0].startswith(" Eustace"))
            self.assertNotIn("IL5", "\n".join(rows))
            self.assertFalse(any("class:il5" in style for row in styles for style in row))
            without = (screen.body_size(), screen._height())
            self.endpoint(GENAI)                         # the endpoint can be set after the screen is built (first run)
            rows, _ = painted(screen, 120)
            self.assertEqual(rows[0].strip(), LINE)
            self.assertEqual(screen.body_size(), (without[0][0], without[0][1] - 1))   # the bar's row comes off the conversation
            cli.DEV_MODE = True
            rows, _ = painted(screen, 120)
            self.assertNotIn("IL5", "\n".join(rows))

    def test_the_bar_takes_its_row_from_the_conversation_and_nothing_is_pushed_off_the_screen(self):
        with sandbox(), bare_screen() as screen:
            for url in (GENAI, "https://llm.example.org/v1"):
                self.endpoint(url)
                for columns, height in ((140, 40), (124, 36), (80, 24), (40, 12), (20, 8)):
                    rows, _ = painted(screen, columns, height)
                    self.assertIn(f"v{cli.VERSION}", rows[-1], (url, columns, height))    # the key row is still the last
                    self.assertEqual(sum(row.startswith(" Eustace") for row in rows[:2]), 1)

    def test_the_side_panel_starts_under_the_bar_and_fits_what_is_left(self):
        with sandbox(), bare_screen() as screen:
            self.endpoint(GENAI)
            screen.started = True
            cli._ACTIVITY["using"][:] = [f"file{n}.docx" for n in range(30)]
            rows, styles = painted(screen, 140, 20)
            self.assertEqual(rows[0].strip(), LINE)
            self.assertIn(f"v{cli.VERSION}", rows[-1])
            lines = lambda parts: sum(t.count("\n") for _, t in parts)
            self.assertLessEqual(lines(screen._side_text()), 20 - 4)   # the bar, the top row, its rule and the key row

    def test_white_on_the_bars_green_is_readable(self):
        text, bar = cli.IL5_BANNER_COLORS

        def luminance(color):
            channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            r, g, b = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
            return 0.2126 * r + 0.7152 * g + 0.0722 * b
        hi, lo = sorted((luminance(text), luminance(bar)), reverse=True)
        self.assertGreaterEqual((hi + 0.05) / (lo + 0.05), 4.5)
        r, g, b = (int(bar[i:i + 2], 16) for i in (1, 3, 5))
        self.assertTrue(g > 2 * r and g > 2 * b)         # green, on any background


class ClassicTests(Base):
    def test_the_classic_layout_prints_it_above_its_panel_only_on_genai_mil(self):
        with sandbox():
            cli._print_banner()
            shown = output()
            self.assertIn(LINE, shown)
            self.assertLess(shown.index(LINE), shown.index("Eustace v"))
        with sandbox():
            self.endpoint("https://llm.example.org/v1")
            cli._print_banner()
            self.assertNotIn("IL5", output())
        with sandbox():
            self.endpoint(GENAI)
            with mock.patch.object(cli, "DEV_MODE", True):
                cli._print_banner()
            self.assertNotIn("IL5", output())


if __name__ == "__main__":
    unittest.main()
