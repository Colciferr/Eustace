"""2.22.0: charts. One tool takes a chart's type, labels and numbers, and Eustace draws it: in the side panel when
it fits there comfortably, else in the conversation. The same description put in an Excel or PowerPoint file
becomes one of that program's own charts."""
import datetime
import json
import os
import random
import unittest
import unittest.mock

from rich.cells import cell_len

from _harness import ScriptedClient, RecordingApproval, sandbox, text, call, output
from rich.text import Text
from eustace import agent, core, security, toolset, ui
from test_screen import bare_screen, side_fragments, side_text, tv

SYSTEM = {"role": "system", "content": "s"}
QUOTE = dict(type="bar", title="Quote by line item", labels=["Cable", "Labor", "Testing", "Travel"], values=[21400, 17250, 4600, 2300], unit="$")
ORDERS = dict(type="line", title="Open work orders", labels=["Jan", "Feb", "Mar", "Apr", "May", "Jun"],
              series=[{"name": "2025", "values": [30, 34, 33, 41, 47, 45]}, {"name": "2026", "values": [35, 31, 29, 27, 30, 26]}])
EVERY = [
    QUOTE, ORDERS,
    dict(type="bar", title="Closed", labels=["Network", "Accounts"], series=[{"name": "Q3", "values": [42, 31]}, {"name": "Q4", "values": [55, 24]}]),
    dict(type="bar", title="Change", labels=["Travel", "Training", "Software"], values=[-12, 8, 21], unit="%"),
    dict(type="stacked", title="Hours", labels=["Survey", "Install"], series=[{"name": "Vendor", "values": [16, 120]}, {"name": "Comm", "values": [12, 30]}]),
    dict(type="share", title="Where it goes", labels=["Cable", "Labor", "Testing", "Travel", "Other"], values=[21400, 17250, 4600, 2300, 3200], unit="$"),
    dict(type="column", title="Emails per month", labels=["Jul", "Aug", "Sep", "Oct"], values=[112, 98, 143, 170]),
    dict(type="spark", title="Weekly", series=[{"name": "Tickets", "values": [12, 14, 13, 18, 22]}, {"name": "Backlog", "values": [40, 38, 39, 33, 30]}]),
    dict(type="scatter", title="Cost against runs", labels=[12, 20, 35, 48], series=[{"name": "A", "values": [9, 14, 22, 31]}, {"name": "B", "values": [12, 19, 28, 41]}]),
]
# What every font a classic console can be set to has: the old PC character set's blocks and lines, and ASCII.
BARS_READ = "The chart prints every bar's number, so your reply gives the finding without listing them again."
CLASSIC = set("█▓▒░▌▐▄─│┤┌┐└┘═║╔╗╚╝╭╮╰╯•■▲○→…") | {chr(c) for c in range(32, 127)}


def spec(**fields):
    made, problem = toolset.charts.chart_spec(**fields)
    assert made is not None, problem
    return made


def drawn(fields, width=72, fine=True, tall=True):
    return toolset.charts.chart_text(toolset.charts.chart_rows(spec(**fields), width, fine, tall)[0])


def charted(fields, id="c1", result=None):
    """A chart call as a saved conversation holds it."""
    return [{"role": "assistant", "content": None, "tool_calls": [
                {"id": id, "type": "function", "function": {"name": "chart", "arguments": json.dumps(fields)}}]},
            {"role": "tool", "tool_call_id": id, "content": result or toolset.charts.CHART_IN_PANEL + ", under x."}]


class Base(unittest.TestCase):
    def setUp(self):
        saved = (ui.view.SCREEN, core.term.console, dict(toolset.notes._PAD_VIEW), dict(ui.star._STAR))
        self.addCleanup(self.restore, saved)
        toolset.notes.set_pad({})
        toolset.plan.set_tasks([])
        security.checkpoints._ACTIVITY.update(using=[], changed=[])
        toolset.notes._PAD_VIEW.update(hidden=False, config=None)
        ui.star._STAR.update(plain=False)

    @staticmethod
    def restore(saved):
        ui.view.SCREEN, core.term.console, view, star = saved
        toolset.notes._PAD_VIEW.update(view)
        ui.star._STAR.clear()
        ui.star._STAR.update(star)
        toolset.notes.set_pad({})
        toolset.plan.set_tasks([])
        security.checkpoints._ACTIVITY.update(using=[], changed=[])


class SpecTests(unittest.TestCase):
    def test_the_names_people_use_for_a_chart_all_work(self):
        for said, kind in (("pie", "share"), ("Pie chart", "share"), ("donut", "donut"), ("doughnut", "donut"), ("horizontal-bar", "bar"), ("BAR", "bar"),
                           ("stacked bar", "stacked"), ("histogram", "column"), ("trend", "line"), ("sparkline", "spark"),
                           ("scatter plot", "scatter"), ("line_chart", "line")):
            fields = dict(type=said, title="t", labels=["1", "2"], values=[1, 2])
            self.assertEqual(spec(**fields)["type"], kind, said)
        made, problem = toolset.charts.chart_spec("radar", "t", ["a"], [1])
        self.assertIsNone(made)
        self.assertIn("bar, stacked, stacked100, share, donut, column", problem)

    def test_the_names_the_spreadsheet_programs_use_work_too(self):
        for said, kind in (("burndown", "line"), ("Burn-down chart", "line"), ("burn_down", "line"), ("burnup", "line"), ("stacked column", "stacked_column"),
                           ("column_stacked", "stacked_column"), ("clustered column", "column"), ("grouped_column", "column"), ("Clustered Bar", "bar"),
                           ("100% stacked", "stacked100"), ("percent stacked", "stacked100"), ("bridge", "waterfall"), ("Waterfall chart", "waterfall"),
                           ("stacked area", "area"), ("Area chart", "area")):
            fields = dict(type=said, title="t", labels=["1", "2"], values=[1, 2])
            self.assertEqual(spec(**fields)["type"], kind, said)

    def test_a_type_there_is_none_of_is_answered_with_what_to_use_today(self):
        for said, instead in (("dual axis", "Two scales on one chart mislead"), ("bullet", "bar with two series"), ("heatmap", "table"), ("bubble", "Use scatter"), ("funnel", "Use bar"),
                              ("Milestones chart", "Use gantt")):
            made, problem = toolset.charts.chart_spec(said, "t", ["a", "b"], [1, 2])
            self.assertIsNone(made, said)
            self.assertTrue(problem.startswith(f"Error: no chart type {said!r}. "), problem)
            self.assertIn(instead, problem)
            self.assertTrue(problem.endswith("The types are: bar, stacked, stacked100, share, donut, column, stacked_column, waterfall, line, area, combo, spark, scatter, gantt."), problem)
        self.assertEqual(toolset.charts.chart_spec("radar", "t", ["a"], [1])[1], "Error: no chart type 'radar'. The types are: bar, stacked, stacked100, share, donut, column, stacked_column, waterfall, line, area, combo, spark, scatter, gantt.")
        for said in toolset.charts._CHART_INSTEAD:   # a hint is only for a name that draws nothing
            self.assertNotIn(said, toolset.charts._CHART_ALIASES)
            self.assertNotIn(said, toolset.charts.CHART_TYPES)

    def test_a_histogram_of_bare_values_counts_them_into_ranges(self):
        made = spec(type="histogram", title="Response days", values=[3, 5, 5, 6, 7, 7, 7, 8, 9, 12, 15])
        self.assertEqual((made["type"], made["labels"], made["series"][0]["values"]), ("column", ["0-5", "5-10", "10-15", "15-20"], [1, 8, 1, 1]))
        money = spec(type="histogram", title="t", values=[1200, 4800, 5100, 7300, 15000, 22000, 900, 3100, 2600, 48000], unit="$")
        self.assertEqual((money["labels"], money["series"][0]["values"], money["unit"]), (["$0-$20K", "$20K-$40K", "$40K-$60K"], [8, 1, 1], ""))   # the columns are counts, not dollars
        below = spec(type="Histogram chart", title="t", values=[-12, -5, 0, 3, 8, 21, 4, 5, None, 6])
        self.assertEqual((below["labels"], below["series"][0]["values"]), (["-20 to 0", "0 to 20", "20 to 40"], [2, 6, 1]))
        self.assertEqual(spec(type="histogram", title="t", values=[5, 5, 5])["labels"], ["5"])
        for odd in ([0, 5e-324], [1e15, 1e15 - 1], [-1e15, 1e15], [1e-300, 2e-300, 3e-300], [0.1, 0.1 + 1e-17]):   # nothing here raises
            self.assertEqual(sum(spec(type="histogram", title="t", values=odd)["series"][0]["values"]), len(odd), odd)
        given = spec(type="histogram", title="t", labels=["0-5", "5-10"], values=[4, 9])     # ranges the model counted itself are drawn as they come
        self.assertEqual((given["type"], given["labels"], given["series"][0]["values"]), ("column", ["0-5", "5-10"], [4, 9]))
        self.assertEqual(toolset.charts.chart_spec("histogram", "t", values=[None, None])[1], "Error: there are no numbers to draw.")
        rng = random.Random(7)
        for _ in range(400):
            values = [rng.choice([rng.uniform(-1e6, 1e6), rng.randint(-5, 5), rng.gauss(0, 10 ** rng.randint(-6, 9))]) for _ in range(rng.randint(1, 150))]
            made = spec(type="histogram", title="t", values=values)
            self.assertEqual(sum(made["series"][0]["values"]), len(values))
            self.assertTrue(3 <= len(made["labels"]) <= 8 or len(set(values)) == 1, made["labels"])
            self.assertEqual(spec(**toolset.charts._chart_call(made)), made)                    # and it is the same chart when a saved conversation is read

    def test_a_line_of_one_point_keeps_its_label_whole(self):
        self.assertTrue(drawn(dict(type="line", title="t", labels=["Today"], values=[5])).endswith("\n   Today"))

    def test_numbers_are_read_the_way_they_are_written(self):
        made = spec(type="bar", title="t", labels=list("abcdefgh"), values=[48750, "48,750", "$1,200.50", "45%", "(300)", "1.5K", None, "n/a"])
        self.assertEqual(made["series"][0]["values"], [48750.0, 48750.0, 1200.5, 45.0, -300.0, 1500.0, None, None])
        for bad in ("lots", True, {"v": 1}, [1], 10 ** 30, "9" * 40):
            self.assertIn("is not a number that can be drawn", toolset.charts.chart_spec("bar", "t", ["a"], [bad])[1], bad)
        self.assertIsNone(spec(type="bar", title="t", labels=["a", "b"], values=[float("nan"), 2])["series"][0]["values"][0])

    def test_what_cannot_be_drawn_is_said_in_words_the_model_can_act_on(self):
        for fields, said in (
            (dict(type="bar", title="t", labels=["a"], values=[1, 2]), "1 labels and 2 values"),
            (dict(type="bar", title="t", values=[1, 2]), "needs labels"),
            (dict(type="share", title="t", labels=["a", "b"], values=[1, -2]), "cannot show values below zero"),
            (dict(type="share", title="t", labels=["a", "b"], values=[0, 0]), "add up to nothing"),
            (dict(type="share", title="t", labels=["a"], series=[{"name": "x", "values": [1]}, {"name": "y", "values": [2]}]), "Use stacked"),
            (dict(type="column", title="t", labels=["a"], values=[-1]), "Use bar or line"),
            (dict(type="line", title="t", values=[]), "must be a list of numbers"),
            (dict(type="line", title="t", values=[None, "n/a"]), "no numbers to draw"),
            (dict(type="line", title="t", series=[{"name": "a", "values": [1, 2]}, {"name": "b", "values": [1]}]), "same number of values"),
            (dict(type="line", title="t", series=[{"name": "a", "values": [1]}, {"name": "A", "values": [1]}]), "same name"),
            (dict(type="line", title="t", series=[{"name": str(n), "values": [1, 2]} for n in range(5)]), "4 series at most"),
            (dict(type="bar", title="t", labels=["a"], values=[1], series=[{"name": "a", "values": [1]}]), "give the numbers once"),
            (dict(type="scatter", title="t", labels=["a", "b"], values=[1, 2]), "labels are the x values"),
            (dict(type="scatter", title="t", labels=[1], values=[1, 2]), "one for each y value"),
            (dict(type="bar", title="t", labels=["a"], values=list(range(toolset.charts.MAX_CHART_VALUES + 1))), "is the most"),
        ):
            made, problem = toolset.charts.chart_spec(**fields)
            self.assertIsNone(made, fields)
            self.assertTrue(problem.startswith("Error: "), problem)
            self.assertIn(said, problem)

    def test_a_series_sent_in_another_shape_is_still_read(self):
        self.assertEqual(spec(type="bar", title="t", labels="a, b", series=[3, 4])["series"], [{"name": "", "values": [3.0, 4.0]}])
        self.assertEqual([s["name"] for s in spec(type="line", title="t", series={"2025": [1, 2], "2026": [2, 3]})["series"]], ["2025", "2026"])
        self.assertEqual(spec(type="line", title="t", series={"name": "one", "values": [1, 2]})["series"][0]["name"], "one")
        self.assertEqual(spec(type="scatter", title="t", values=[[1, 2], {"x": 3, "y": 4}, [5, None]])["series"][0]["values"], [(1.0, 2.0), (3.0, 4.0)])
        self.assertEqual(spec(type="line", title="t", labels=["Jan", "Dec"], values=[1, 2, 3, 4])["labels"], ["Jan", "Dec"])   # first and last

    def test_odd_input_is_an_answer_never_an_exception(self):
        rng = random.Random(22)
        junk = [None, "", "x", 0, -1, 3.5, float("inf"), float("nan"), True, [], {}, [None], ["a", 1], [[1, 2]], [[1]], {"name": 1}, {"values": "x"},
                [{"name": "a"}], [{"name": "a", "values": [1, "x"]}], [{"values": [1, 2]}], "1,2,3", 10 ** 30, "9" * 400, ["\x1b[31m", "\n"], [{}], b"x",
                [1, 2, 3], ["a", "b", "c"], [{"name": "s", "values": [1, 2, 3]}], [1e308, -1e308, 1e-300], ["１２", "٣"], [[1, 2], [3, 4]]]
        made_some = 0
        for _ in range(6000):
            fields = dict(type=rng.choice(list(toolset.charts.CHART_TYPES) + ["pie", "", None, 7]), title=rng.choice(["t", "", None, 5, "x" * 300]),
                          labels=rng.choice(junk), values=rng.choice(junk), series=rng.choice(junk), unit=rng.choice(["", "$", "%", None, 9, "x" * 50]),
                          note=rng.choice(["", "n", None, 4, "word " * 200]))
            made, problem = toolset.charts.chart_spec(**fields)
            if made is None:
                self.assertTrue(problem.startswith("Error: "), (fields, problem))
                continue
            made_some += 1
            for width in (rng.randint(toolset.charts.CHART_MIN_WIDTH, 140), toolset.charts.CHART_PANEL_WIDTH):
                for fine in (True, False):
                    rows, _, _ = toolset.charts.chart_rows(made, width, fine, rng.random() < 0.5)
                    for line in toolset.charts.chart_text(rows).split("\n"):
                        self.assertLessEqual(cell_len(line), width, (fields, width, line))
            self.assertEqual(toolset.charts.chart_spec(**toolset.charts._chart_call(made))[0], made, fields)   # what a mark keeps gives the same chart
        self.assertGreater(made_some, 20)

    def test_any_chart_that_is_accepted_is_drawn_within_its_width_at_every_size(self):
        rng = random.Random(2022)
        words = ["Cable", "Labor and travel", "Q1", "2026-11-05", "資材費", "Überstunden", "a" * 60, "x", "1", "Bldg 1220 Closet 2B", "🙂 ok", ""]
        sizes = [0, 0.0001, 0.5, 1, 3, 12, 99.5, 100, 1234.5, 48750, 1e6, 2.5e9, 9e14]
        def number(kind):
            v = rng.choice(sizes) * rng.choice([1, 1, 1, rng.random()])
            if kind in ("bar", "line", "spark", "scatter", "waterfall", "combo") and rng.random() < 0.25:
                v = -v
            return None if rng.random() < 0.08 else v
        for n in range(1500 * int(os.environ.get("EUSTACE_FUZZ", "1"))):
            kind = rng.choice(toolset.charts.CHART_TYPES)
            count = rng.choice([1, 1, 2, 3, 5, 8, 13, 31, 60, 400])
            many = (1 if kind in ("share", "donut", "waterfall") else rng.randint(2 if kind == "combo" else 1, toolset.charts.MAX_CHART_PARTS
                    if kind in toolset.charts._CHART_STACKS else toolset.charts.MAX_CHART_SERIES))
            fields = dict(type=kind, title=rng.choice(words) or "t", unit=rng.choice(["", "", "$", "%", "hours", "GB"]), note=rng.choice(["", "Source: the quote"]),
                          series=[{"name": f"{s} {rng.choice(words)}", "values": [number(kind) for _ in range(count)]} for s in range(many)])
            if kind == "gantt":
                days = [(rng.randint(0, rng.choice([3, 40, 400, 4000])), rng.choice([0, 0, 1, 9, 200])) for _ in range(count)]
                at = lambda n: (datetime.date(2026, 1, 1) + datetime.timedelta(days=n)).isoformat()
                fields = dict(type=kind, title=fields["title"], note=fields["note"], labels=[f"{rng.choice(words)} {i}" for i in range(count)],
                              start=[at(a) for a, _ in days], end=[None if rng.random() < 0.1 else at(a + b) for a, b in days])
            elif kind == "scatter":
                fields["labels"] = [rng.choice(sizes) * rng.choice([1, -1]) for _ in range(count)]
            elif kind != "spark" and not (kind in ("line", "column", "area") and rng.random() < 0.3):
                fields["labels"] = [f"{rng.choice(words)} {i}" for i in range(count)]
            made, problem = toolset.charts.chart_spec(**fields)
            if made is None:
                self.assertRegex(problem, r"no (numbers|points) to draw|add up to nothing|takes 200 steps at most|more than a chart can scale", fields)
                continue
            self.assertEqual(toolset.charts.chart_spec(**json.loads(json.dumps(toolset.charts._chart_call(made))))[0], made)
            for width in (toolset.charts.CHART_MIN_WIDTH, toolset.charts.CHART_PANEL_WIDTH, rng.randint(toolset.charts.CHART_MIN_WIDTH, 90), toolset.charts.MAX_CHART_WIDTH):
                for fine in (True, False):
                    for tall in (True, False):
                        rows, tight, left_out = toolset.charts.chart_rows(made, width, fine, tall)
                        shown = toolset.charts.chart_text(rows)
                        for line in shown.split("\n"):
                            self.assertLessEqual(cell_len(line), width, (n, fields, width, fine, tall, line))
                        self.assertLessEqual(len(rows), 70, (n, kind, len(rows)))
                        self.assertNotIn("nan", shown.lower().replace("finance", ""), (n, fields))
                        self.assertNotIn("inf", shown.lower(), (n, fields))


class DrawingTests(unittest.TestCase):
    def test_nothing_is_wider_than_asked_at_any_width_in_either_character_set(self):
        for fields in EVERY:
            for width in list(range(toolset.charts.CHART_MIN_WIDTH, 60)) + [72, 76, 120, 200]:
                for fine in (True, False):
                    for tall in (True, False):
                        for line in drawn(fields, width, fine, tall).split("\n"):
                            self.assertLessEqual(cell_len(line), width, (fields["title"], width, fine, line))

    def test_a_classic_console_font_has_every_character_drawn_for_it(self):
        for fields in EVERY:
            for tall in (True, False):
                used = set(drawn(fields, 60, False, tall)) - {"\n"}
                self.assertFalse(used - CLASSIC, (fields["title"], sorted(used - CLASSIC)))
        self.assertIn("▇", drawn(QUOTE, 60, True))                          # and the star font gets the taller bar

    def test_bars_are_as_long_as_their_numbers_and_each_carries_its_number(self):
        lines = drawn(QUOTE, 72).split("\n")
        self.assertEqual(len(lines), 4)
        solid = [line.count("▇") for line in lines]
        self.assertEqual(solid[0], toolset.charts.MAX_CHART_BAR)                       # the largest fills the room, and no bar is longer than that
        for cells, value in zip(solid, QUOTE["values"]):
            self.assertAlmostEqual(cells / toolset.charts.MAX_CHART_BAR, value / 21400, delta=0.02)
        for line, label, value in zip(lines, QUOTE["labels"], ("$21,400", "$17,250", "$4,600", "$2,300")):
            self.assertTrue(line.startswith(label) and line.endswith(value), line)
        tiny = drawn(dict(type="bar", title="t", labels=["big", "tiny", "none"], values=[100000, 1, 0]), 40).split("\n")
        self.assertRegex(tiny[1], r"tiny ▇ +1$")                            # more than nothing always shows
        self.assertRegex(tiny[2], r"none +0$")

    def test_the_bars_of_two_rows_never_join_into_one_shape(self):
        # A full block fills its cell, and the Textual view paints it as background, so solid bars in rows one
        # under another drew as a single staircase. A bar's own character stops short of the top of its cell.
        for fine, block in ((True, "▇"), (False, "▄")):
            for tall in (True, False):
                lines = drawn(QUOTE, 60, fine, tall).split("\n")
                self.assertTrue(all(block in line and "█" not in line for line in lines), lines)
        stacked = dict(type="stacked", title="t", labels=["Q1", "Q2", "Q3"], series=[{"name": "a", "values": [1, 2, 3]}, {"name": "b", "values": [3, 2, 1]}])
        rows = drawn(stacked, 60).split("\n")
        self.assertEqual([bool(r) for r in rows[:5]], [True, False, True, False, True])     # layers fill their cells: an empty row parts them
        self.assertTrue(all(drawn(stacked, 30, True, False).split("\n")[:3]))                # the side panel has no rows to spare
        many = dict(stacked, labels=[str(n) for n in range(20)], series=[{"name": "a", "values": [1] * 20}, {"name": "b", "values": [2] * 20}])
        self.assertTrue(all(drawn(many, 60).split("\n")))

    def test_bars_below_zero_grow_left_from_a_shared_zero(self):
        lines = drawn(dict(type="bar", title="t", labels=["down", "up"], values=[-10, 10]), 40).split("\n")
        down, up = (line[5:line.rindex(" ")] for line in lines)
        self.assertEqual(len(down.rstrip()), len(up) - len(up.lstrip()))    # where one ends the other begins
        self.assertTrue(lines[0].endswith("-10") and lines[1].endswith(" 10"))

    def test_series_differ_by_pattern_as_well_as_by_color(self):
        grouped = drawn(EVERY[2], 60)
        self.assertIn("▇▇ Q3  ▓▓ Q4", grouped)
        self.assertRegex(grouped, r"Network +▇+ +42\n +▓+ 55")
        lines = drawn(ORDERS, 60)
        self.assertIn("── 2025  ══ 2026", lines)
        self.assertTrue(set("─╭╯") & set(lines) and set("═╚╗") & set(lines))
        dots = drawn(EVERY[8], 60)
        self.assertIn("• A  ■ B", dots)
        marks = [mark for n in range(toolset.charts.MAX_CHART_SERIES) for mark in (toolset.charts._CHART_FILLS[n], toolset.charts._CHART_MARKS[n])]
        self.assertEqual(len(set(marks)), len(marks))
        for fields in EVERY:                                                # a color is only ever given along with one of them
            for row in toolset.charts.chart_rows(spec(**fields), 60)[0]:
                for key, part in row:
                    if isinstance(key, int):
                        self.assertFalse(set(part) & set("abcdefghijklmnopqrstuvwxyz0123456789"), (fields["title"], part))

    def test_a_share_chart_is_one_strip_cut_into_the_parts_with_percents_that_add_up(self):
        lines = drawn(EVERY[5], 72).split("\n")
        self.assertEqual(len(lines[0]), toolset.charts.MAX_CHART_BAR + 12)
        self.assertEqual([lines[0].count(ch) for ch in "▓▒░"], [18, 5, 3])
        self.assertEqual(lines[1], "██ Cable    44% $21,400")
        self.assertEqual(lines[-1], "Total      100% $48,750")
        self.assertEqual(sum(int(line.split("%")[0].split()[-1]) for line in lines[1:-1]), 100)
        even = drawn(dict(type="pie", title="t", labels=["a", "b", "c"], values=[1, 1, 1]), 40).split("\n")
        self.assertEqual(sorted(line.split()[2] for line in even[1:4]), ["33%", "33%", "34%"])
        small = drawn(dict(type="pie", title="t", labels=["most", "speck"], values=[100000, 1]), 40).split("\n")
        self.assertIn("▓", small[0])                                        # a part that is more than nothing gets a cell
        self.assertIn("<1%", small[2])

    def test_more_parts_than_patterns_and_more_rows_than_fit_are_added_up_or_counted_and_said(self):
        many = spec(type="pie", title="t", labels=[f"part {n}" for n in range(12)], values=list(range(1, 13)))
        rows, _, left_out = toolset.charts.chart_rows(many, 60)
        self.assertEqual(left_out, ["the 5 smallest parts are added up as Other"])
        shown = toolset.charts.chart_text(rows)
        self.assertIn("Other (5)", shown)
        self.assertNotIn("part 0 ", shown)
        self.assertEqual(len(shown.split("\n")), 1 + toolset.charts.MAX_CHART_PARTS + 1)
        long = spec(type="bar", title="t", labels=[f"row {n}" for n in range(45)], values=list(range(45)))
        rows, _, left_out = toolset.charts.chart_rows(long, 60)
        self.assertEqual(len(rows), toolset.charts.MAX_CHART_ROWS)
        self.assertEqual(left_out, [f"the first {toolset.charts.MAX_CHART_ROWS} of 45 labels are drawn"])

    def test_a_line_keeps_its_scale_its_ends_and_its_gaps(self):
        lines = drawn(dict(type="line", title="t", labels=["Jan", "Dec"], values=[10, 20, None, 40, 30]), 60).split("\n")
        self.assertTrue(lines[0].startswith("40 ┤") and lines[8].startswith("10 ┤") and lines[4].startswith("25 ┤"))
        self.assertTrue(lines[8][4:].startswith("─"))                       # it starts at the bottom, at the left
        self.assertRegex(lines[9], r"^ +Jan +Dec$")
        plot = [line[4:] for line in lines[:9]]
        width = max(map(len, plot))
        empty = [x for x in range(width) if all(len(row) <= x or row[x] == " " for row in plot)]
        self.assertTrue(empty and all(0 < x < width - 1 for x in empty))    # the missing value is a break, not a guess
        flat = drawn(dict(type="line", title="t", values=[5, 5, 5]), 40).split("\n")
        self.assertEqual(sum("─" in line for line in flat), 1)
        year = drawn(dict(type="line", title="t", values=[n % 37 for n in range(365)]), 50).split("\n")
        self.assertLessEqual(max(map(len, year)), 50)                       # more points than columns are averaged in

    def test_columns_stand_on_zero_and_are_named_underneath(self):
        lines = drawn(EVERY[6], 72).split("\n")
        self.assertTrue(lines[0].startswith("170 ┤") and lines[6].startswith("  0 ┤"))
        self.assertEqual(lines[7].split(), ["Jul", "Aug", "Sep", "Oct"])
        self.assertEqual(lines[7].index("Aug"), lines[6].index("█", lines[6].index(" ", 6)))   # each name under its column
        heights = [sum(line[5 + n * 7:5 + n * 7 + 1] not in ("", " ") for line in lines[:7]) for n in range(4)]
        self.assertEqual(heights, [5, 4, 6, 7])                             # 112, 98, 143 and 170 of 170, in sevenths

    def test_a_spark_is_one_row_a_series_with_where_it_started_and_ended(self):
        self.assertEqual(drawn(EVERY[7], 40), "Tickets ▁▂▂▅█ 12→22\nBacklog █▇▇▃▁ 40→30")
        self.assertEqual(len(drawn(EVERY[7], 40, fine=False).split("\n")), 4)   # two rows each where a cell has only halves

    def test_numbers_are_short_where_room_is_short(self):
        self.assertEqual([toolset.charts._chart_value(v, u, s) for v, u, s in ((48750, "$", False), (48750, "$", True), (-1200000, "$", True), (0.5, "", False),
                                                                     (12.345, "%", False), (3, "h", False), (None, "", False), (2.5e9, "", False), (1234.5, "", False))],
                         ["$48,750", "$48.8K", "-$1.2M", "0.5", "12.35%", "3 h", "n/a", "2.5B", "1,234.5"])
        self.assertIn("$1.2M", drawn(dict(type="bar", title="t", labels=["a", "b"], values=[1234567, 2345678], unit="$"), 28))


SCHEDULE = dict(type="gantt", title="Bldg 1220 cabling schedule", labels=["Site survey", "Quote and funding", "Award", "Install closet 2B"],
                start=["2026-09-14", "2026-10-19", "2026-12-09", "2027-01-25"], end=["2026-09-22", "2026-11-17", None, "2027-02-12"])


class HonestDrawingTests(unittest.TestCase):
    """What a careful reader would be misled by: found by drawing thousands of charts and comparing each with its numbers."""

    def bar_cells(self, text, label):
        row = next(line for line in text.split("\n") if line.startswith(label))
        return sum(row.count(ch) for ch in "▇▄█▓▒░")

    def test_a_small_amount_beside_a_large_one_of_the_other_sign_still_has_a_bar(self):
        for width in (30, 76):
            text = drawn(dict(type="bar", title="t", labels=["Gate", "UPS", "AV", "None"], values=[150, -36750, 90, 0], unit="$"), width)
            self.assertGreaterEqual(self.bar_cells(text, "Gate"), 1, text)
            self.assertGreaterEqual(self.bar_cells(text, "AV"), 1, text)
            self.assertEqual(self.bar_cells(text, "None"), 0, text)
            text = drawn(dict(type="bar", title="t", labels=["Big", "Tiny"], values=[90000, -3]), width)
            self.assertGreaterEqual(self.bar_cells(text, "Tiny"), 1, text)

    def test_a_larger_part_is_never_drawn_shorter_than_a_smaller_one(self):
        rng = random.Random(7)
        self.assertEqual(toolset.charts._chart_split([50, 45, 1, 1, 1, 1, 1], 30)[:2], [13, 12])
        for _ in range(3000 * int(os.environ.get("EUSTACE_FUZZ", "1"))):
            sizes = [rng.choice([0, rng.random() * 100, rng.random()]) for _ in range(rng.randint(1, 8))]
            cells = rng.randint(1, 60)
            out = toolset.charts._chart_split(sizes, cells)
            self.assertEqual(sum(out), cells if sum(sizes) > 0 else 0, (sizes, cells))
            for i, a in enumerate(sizes):
                for j, b in enumerate(sizes):
                    self.assertFalse(a > b and out[i] < out[j], (sizes, cells, out))

    def test_a_stacked_bar_that_adds_up_to_something_is_drawn(self):
        text = drawn(dict(type="stacked", title="t", labels=["a", "b"], series=[{"name": "x", "values": [1, 500]}, {"name": "y", "values": [1, 499]}]))
        self.assertGreaterEqual(self.bar_cells(text, "a"), 1, text)

    def test_the_last_label_under_a_plot_is_never_the_one_left_out(self):
        months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        for kind in ("line", "column"):
            for count in range(2, 13):
                for width in (30, 50, 76):
                    for tall in (True, False):
                        rows = drawn(dict(type=kind, title="t", labels=months[:count], values=list(range(1, count + 1))), width, tall=tall).split("\n")
                        under = next(row for row in rows if "Jan" in row)
                        self.assertIn(months[count - 1], under, (kind, count, width, rows))

    def test_a_point_with_a_gap_on_each_side_is_still_drawn(self):
        plot = lambda values, **more: [row.split("┤")[-1].split("│")[-1] for row in drawn(dict(type="line", title="t", values=values, **more)).split("\n")[:9]]
        self.assertTrue(any("─" in row for row in plot([None, 5, None])))
        top = plot([4, None, 9, None, 2])[0]
        self.assertIn("─", top)                                              # the 9 the scale's top names is on the plot
        two = drawn(dict(type="line", title="t", labels=["a", "b", "c"], series=[{"name": "Plan", "values": [1, 2, 3]}, {"name": "Actual", "values": [None, 2.5, None]}]))
        self.assertIn("═", two.split("Plan")[0])

    def test_a_scale_whose_ends_would_read_the_same_is_written_out(self):
        text = drawn(dict(type="line", title="t", values=[1250000, 1262000, 1290000], unit="$"))
        self.assertIn("$1,290,000", text)
        self.assertIn("$1,250,000", text)
        text = drawn(dict(type="scatter", title="t", series=[{"name": "", "values": [[10012, 10012], [10047, 10047]]}]))
        self.assertIn("10,012", text)
        self.assertIn("10,047", text)
        self.assertEqual(text.count("10,047"), 2)                            # up the side and along the bottom

    def test_a_short_number_rolls_over_to_the_next_letter(self):
        num = toolset.charts._chart_num
        self.assertEqual([num(999999, True), num(999950000, True), num(950000, True), num(960000, True)], ["1M", "1B", "950K", "960K"])

    def test_parts_given_in_percent_are_not_said_twice_and_the_total_keeps_its_word(self):
        text = drawn(dict(type="share", title="t", labels=["a", "b", "c"], values=[30, 50, 20], unit="%"), 30, tall=False)
        self.assertNotIn("30% 30%", text)
        self.assertIn("a   30%", text)
        made = toolset.charts.chart_rows(spec(type="share", title="t", labels=["a", "b", "c"], values=[30, 50, 20], unit="%"), 30, True, False)
        self.assertFalse(made[1])                                            # nothing was left out for want of room: it may go in the side panel
        text = drawn(dict(type="share", title="t", labels=["a", "b"], values=[60, 45], unit="$"))
        self.assertIn("Total", text)
        last = text.split("\n")[-1]
        self.assertTrue(last.endswith("100% $105"), last)
        self.assertEqual(len(last), len(text.split("\n")[1]))                # the total stands under the parts' numbers


class GanttTests(Base):
    """A schedule is a chart like any other: one call with the steps and their dates, in the window or in a file."""

    def test_the_steps_and_their_dates_are_all_it_takes(self):
        made = spec(**SCHEDULE)
        self.assertEqual((made["start"][2], made["end"][2]), ("2026-12-09", "2026-12-09"))   # no end: a milestone, one day
        self.assertEqual(made["series"], [{"name": "Days", "values": [9.0, 30.0, 1.0, 19.0]}])   # both days counted
        for said in ("Gantt", "gantt chart", "timeline", "schedule"):
            self.assertEqual(spec(**dict(SCHEDULE, type=said))["type"], "gantt", said)
        # dates as people write them, and all of them sent as one text
        loose = spec(**dict(SCHEDULE, start="14 Sep 2026, 10/19/2026, 9 December 2026, 2027-01-25", end=["22 Sep 2026", "17-Nov-26", "", "20270212"]))
        self.assertEqual((loose["start"], loose["end"]), (made["start"], made["end"]))
        self.assertEqual(toolset.charts.chart_spec(**json.loads(json.dumps(toolset.charts._chart_call(made))))[0], made)

    def test_what_is_wrong_with_a_schedule_is_said_so_the_model_can_correct_it(self):
        for change, said in ((dict(start=SCHEDULE["start"][:3]), "start must be a list of 4 dates"),
                             (dict(end=["2026-01-01"] * 4), "step 1 (Site survey) ends on 2026-01-01 before it starts on 2026-09-14"),
                             (dict(values=[1, 2, 3, 4]), "takes dates, not numbers"),
                             (dict(start=["soon"] + SCHEDULE["start"][1:]), "start: item 1 ('soon') is not a date"),
                             (dict(start=[None] + SCHEDULE["start"][1:]), "start: item 1 (Site survey) has no date"),
                             (dict(start=[20260914] + SCHEDULE["start"][1:]), "is not a date"),
                             (dict(labels=[]), "needs labels (the steps)"),
                             (dict(start=None), "start must be a list of 4 dates"),
                             (dict(start=["1026-09-14"] + SCHEDULE["start"][1:]), "Check the years"),
                             (dict(labels=["s"] * 201, start=["2026-01-01"] * 201, end=None), "200 steps at most")):
            made, problem = toolset.charts.chart_spec(**dict(SCHEDULE, **change))
            self.assertIsNone(made, change)
            self.assertIn(said, problem)
            self.assertTrue(problem.startswith("Error: "), problem)
        made, problem = toolset.charts.chart_spec(**dict(QUOTE, start=["2026-01-01"] * 4))
        self.assertIn("start and end are the dates of a gantt chart", problem)

    def test_each_bar_starts_and_ends_where_its_step_does(self):
        rows, tight, left_out = toolset.charts.chart_rows(spec(**SCHEDULE), 76)
        self.assertFalse(tight or left_out)
        drawn = toolset.charts.chart_text(rows).split("\n")
        bars = [(line.index("█"), line.rindex("█")) for line in drawn[:4]]
        self.assertEqual(bars[0][0], min(start for start, _ in bars))               # the first step starts the line
        self.assertEqual(bars[3][1], max(end for _, end in bars))                   # the last one ends it
        self.assertEqual(bars, sorted(bars))
        self.assertGreater(bars[1][1] - bars[1][0], bars[0][1] - bars[0][0])        # thirty days are longer than nine
        self.assertEqual(bars[2][0], bars[2][1])                                    # a milestone is one cell
        self.assertIn("14 Sep to 22 Sep 2026", drawn[0])                            # each step's dates in words: nothing is read off the line
        self.assertTrue(drawn[2].rstrip().endswith("9 Dec 2026"))
        self.assertIn("25 Jan to 12 Feb 2027", drawn[3])
        self.assertEqual(drawn[4].split()[:3] + drawn[4].split()[-3:], ["14", "Sep", "2026", "12", "Feb", "2027"])
        self.assertLessEqual(set("".join(drawn)), CLASSIC)
        same_year = toolset.charts.chart_text(toolset.charts.chart_rows(spec(**dict(SCHEDULE, labels=["a", "b"], start=["2027-01-04", "2027-01-11"], end=["2027-01-08", "2027-03-01"])), 76)[0])
        self.assertIn("4 Jan to 8 Jan", same_year)
        self.assertNotIn("8 Jan 2027", same_year)                                   # the year is said once, on the line under the bars

    def test_a_narrow_one_keeps_its_bars_and_more_steps_than_fit_are_counted(self):
        rows, tight, _ = toolset.charts.chart_rows(spec(**SCHEDULE), toolset.charts.CHART_PANEL_WIDTH)
        self.assertTrue(tight)   # so it is drawn in the conversation, never squeezed into the side panel
        self.assertEqual(sum("█" in "".join(text for _, text in row) for row in rows), 4)
        many = spec(type="gantt", title="t", labels=[f"s{i}" for i in range(45)], start=["2026-01-01"] * 45, end=["2026-01-09"] * 45)
        rows, _, left_out = toolset.charts.chart_rows(many, 76)
        self.assertEqual(left_out, ["the first 30 of 45 steps are drawn"])
        self.assertEqual(len(rows), 31)

    def test_the_tool_draws_it_and_asks_nothing(self):
        approval = RecordingApproval(default=False)
        with sandbox(approval=approval):
            self.assertTrue(toolset.charts.chart(**SCHEDULE).startswith(toolset.charts.CHART_SHOWN))
            self.assertIn("Quote and funding", output())
            self.assertEqual(approval.calls, [])
        schema = next(t["function"] for t in toolset.registry.TOOLS if t["function"]["name"] == "chart")
        self.assertIn("gantt", schema["parameters"]["properties"]["type"]["description"])
        self.assertIn("never a script", schema["description"])
        self.assertIsNone(agent.calls._parse_tool_args("chart", json.dumps(SCHEDULE))[1])   # a null end passes the argument check
        self.assertIn("charts", agent.groups.groups_for_text("make me a gantt of the install") if hasattr(agent.groups, "groups_for_text") else ["charts"])

    def test_in_a_workbook_it_is_excels_own_chart_over_real_dates(self):
        import openpyxl
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            said = toolset.office.update_excel("Alpha_Gantt.xlsx", chart=SCHEDULE)
            self.assertIn('chart added: numbers on the sheet "Chart data" at A2:D6, chart on "Sheet" at A1', said)
            self.assertIn("| Site survey | 2026-09-14 | 9 | 2026-09-22 |", approval.calls[0][1])   # what is approved is what is written
            wb = openpyxl.load_workbook("Alpha_Gantt.xlsx")
            ws = wb["Chart data"]                                          # the numbers, under a heading, on a sheet of their own
            self.assertEqual([c.value for c in ws[2]], ["Step", "Start", "Days", "End"])
            self.assertEqual([c.value for c in ws[5]], ["Award", datetime.datetime(2026, 12, 9), "=D5-B5+1", datetime.datetime(2026, 12, 9)])
            self.assertGreaterEqual(ws.column_dimensions["B"].width, 13)   # a date in a narrow column shows as ###
            drawing, = wb.active._charts
            self.assertEqual((type(drawing).__name__, drawing.type, drawing.grouping, drawing.overlap), ("BarChart", "bar", "stacked", 100))
            start, days = drawing.series
            self.assertTrue(start.graphicalProperties.noFill)                                # the stretch before a step is not drawn
            self.assertEqual(days.graphicalProperties.solidFill.srgbClr, "338CED")
            first = (datetime.date(2026, 9, 14) - datetime.date(1899, 12, 30)).days
            self.assertEqual((drawing.y_axis.scaling.min, drawing.y_axis.scaling.max, drawing.y_axis.majorUnit), (first, first + 168, 28))   # from the first step's Monday, in whole four-week steps
            self.assertEqual(drawing.y_axis.numFmt.formatCode, "d mmm yy")                   # the schedule runs into 2027
            self.assertEqual(drawing.x_axis.scaling.orientation, "maxMin")                   # the first step at the top
            self.assertIn("chart: step 3", toolset.office.update_excel("bad.xlsx", chart=dict(SCHEDULE, end=["2026-09-22", "2026-11-17", "2026-12-01", None])))
            self.assertFalse(os.path.exists("bad.xlsx"))

    def test_on_a_slide_it_is_powerpoints_own_chart_and_reads_back_in_dates(self):
        from pptx import Presentation
        from pptx.enum.chart import XL_CHART_TYPE as XL
        from pptx.enum.dml import MSO_FILL, MSO_THEME_COLOR
        with sandbox(approval=RecordingApproval(default=True)):
            self.assertTrue(toolset.slides.write_pptx("deck.pptx", [{"title": "Schedule", "chart": SCHEDULE}]).startswith("Success"))
            drawing = next(s.chart for s in Presentation("deck.pptx").slides[0].shapes if s.has_chart)
            self.assertEqual(drawing.chart_type, XL.BAR_STACKED)
            start, days = drawing.plots[0].series
            self.assertEqual(start.format.fill.type, MSO_FILL.BACKGROUND)
            self.assertEqual(days.format.fill.fore_color.theme_color, MSO_THEME_COLOR.ACCENT_1)   # the deck's own first color
            self.assertEqual(list(days.values), [9, 30, 1, 19])
            first = (datetime.date(2026, 9, 14) - datetime.date(1899, 12, 30)).days
            self.assertEqual((drawing.value_axis.minimum_scale, drawing.value_axis.maximum_scale, drawing.value_axis.major_unit), (first, first + 168, 28))
            self.assertEqual(drawing.value_axis.tick_labels.number_format, "d mmm yy")
            self.assertFalse(drawing.has_legend)
            outline = toolset.files.read_file("deck.pptx")
            self.assertIn("     | Start | End\n    Site survey | 2026-09-14 | 2026-09-22\n", outline)
            self.assertIn("Award | 2026-12-09 | 2026-12-09", outline)
            self.assertIn("slide 1 chart: step 1", toolset.slides.write_pptx("bad.pptx", [{"chart": dict(SCHEDULE, end=["2026-01-01"] * 4)}]))

    def test_the_project_skill_sends_a_gantt_to_the_tools_not_to_a_script(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skills", "project-management", "SKILL.md"), encoding="utf-8") as f:
            said = f.read()
        self.assertIn("`type` is `gantt`", said)
        self.assertIn("Never write a script or run a command to draw one", said)


class Wide:
    rows, columns = 44, 130


class Short:
    rows, columns = 8, 130


class Narrow:
    rows, columns = 44, 90


class NewerKindTests(Base):
    """The kinds a view that draws shapes draws as themselves; in text cells each is the nearest older kind with the
    same numbers."""
    PLAN = [{"name": "Plan", "values": [10, 20, 30]}, {"name": "Actual", "values": [12, 18, 0]}]

    def test_columns_take_several_series_and_stack(self):
        made = spec(type="column", title="t", labels=["Jan", "Feb", "Mar"], series=self.PLAN)
        self.assertEqual((made["type"], len(made["series"])), ("column", 2))
        self.assertEqual(spec(type="stacked column", title="t", labels=["Jan", "Feb", "Mar"], series=self.PLAN)["type"], "stacked_column")
        self.assertIn("cannot show values below zero", toolset.charts.chart_spec("stacked_column", "t", ["a", "b"], series=[{"name": "A", "values": [1, -2]}])[1])
        text = toolset.charts.chart_text(toolset.charts.chart_rows(made, 60)[0])
        for said in ("Jan", "Plan", "Actual", "12"):
            self.assertIn(said, text)

    def test_a_waterfall_adds_its_total(self):
        made = spec(type="waterfall", title="Budget", labels=["Approved", "Change order", "Credit"], values=[100, 25, -15], unit="$")
        self.assertEqual(made["series"][0]["values"], [100, 25, -15])
        text = toolset.charts.chart_text(toolset.charts.chart_rows(made, 60)[0])
        self.assertIn("Total", text)
        self.assertIn("$110", text)
        self.assertIn("takes 1 series at most", toolset.charts.chart_spec("waterfall", "t", ["a", "b"], series=self.PLAN[:1] + [{"name": "B", "values": [1, 2, 3]}])[1])
        self.assertEqual(toolset.charts.chart_data(made)["type"], "waterfall")

    def test_percent_stacks_show_each_rows_make_up(self):
        made = spec(type="100% stacked", title="t", labels=["A", "B"], series=[{"name": "Done", "values": [1, 0]}, {"name": "Open", "values": [3, 0]}])
        self.assertEqual(made["type"], "stacked100")
        form = toolset.charts._chart_text_form(made)
        self.assertEqual((form["type"], form["unit"], [s["values"] for s in form["series"]]), ("stacked", "%", [[25.0, None], [75.0, None]]))
        toolset.charts.chart_rows(made, 60)   # a row that adds up to nothing draws

    def test_an_area_is_itself_and_piles_only_what_is_not_below_zero(self):
        self.assertEqual(spec(type="area", title="t", labels=["a", "b", "c"], values=[1, -2, 3])["type"], "area")
        self.assertIn("cannot show values below zero", toolset.charts.chart_spec("area", "t", ["a", "b", "c"], series=[{"name": "A", "values": [1, -2, 3]}, {"name": "B", "values": [1, 2, 3]}])[1])

    def test_a_combo_takes_two_series_or_more_and_a_donut_folds_as_a_pie_does(self):
        self.assertIn("two series or more", toolset.charts.chart_spec("combo", "t", ["a", "b"], [1, 2])[1])
        self.assertEqual(spec(type="combo", title="t", labels=["Jan", "Feb", "Mar"], series=self.PLAN)["type"], "combo")
        ring = toolset.charts.chart_data(spec(type="donut", title="t", labels=[f"P{n}" for n in range(12)], values=[30, 22, 14, 9, 7, 5, 4, 3, 2, 2, 1, 1]))
        self.assertEqual(ring["type"], "donut")
        self.assertTrue(ring["labels"][-1].startswith("Other"))


class PageDataTests(Base):
    """What a view that draws shapes is sent: the checked numbers, cut the way the text drawing cuts them."""
    def data(self, **given):
        spec, problem = toolset.charts.chart_spec(**given)
        self.assertFalse(problem)
        out = toolset.charts.chart_data(spec)
        json.dumps(out, allow_nan=False)                                    # what the page is sent is plain JSON
        return out

    def test_bars_lines_and_points_are_sent_as_they_were_given(self):
        self.assertEqual(self.data(**QUOTE), {"type": "bar", "title": "Quote by line item", "unit": "$", "note": "", "more": 0,
                                              "labels": QUOTE["labels"], "series": [{"name": "", "values": QUOTE["values"]}]})
        line = self.data(type="line", title="Open", labels=["Jan", "Feb", "Mar"], series=[{"name": "A", "values": [1, None, 3]}])
        self.assertEqual(line["series"], [{"name": "A", "values": [1, None, 3]}])                     # a gap stays a gap
        dots = self.data(type="scatter", title="Cost", labels=[1, 2], values=[5, 7])
        self.assertEqual(dots["series"][0]["values"], [[1, 5], [2, 7]])

    def test_long_bar_charts_are_cut_and_say_how_many_rows_are_left_out(self):
        rows = toolset.charts.MAX_CHART_ROWS + 5
        out = self.data(type="bar", title="Many", labels=[f"L{n}" for n in range(rows)], values=list(range(rows)))
        self.assertEqual((len(out["labels"]), len(out["series"][0]["values"]), out["more"]), (toolset.charts.MAX_CHART_ROWS, toolset.charts.MAX_CHART_ROWS, 5))

    def test_a_pie_with_many_parts_adds_the_smallest_up(self):
        out = self.data(type="share", title="Twelve", labels=[f"P{n}" for n in range(12)], values=[30, 22, 14, 9, 7, 5, 4, 3, 2, 2, 1, 1])
        self.assertTrue(out["labels"][-1].startswith("Other"))
        self.assertLess(len(out["labels"]), 12)
        self.assertEqual(sum(out["series"][0]["values"]), 100)

    def test_a_schedule_carries_its_days_and_today(self):
        out = self.data(**SCHEDULE)
        self.assertEqual((out["type"], out["labels"], len(out["start"]), len(out["end"])), ("gantt", SCHEDULE["labels"], 4, 4))
        self.assertEqual(out["today"], datetime.date.today().isoformat())


class ToolTests(Base):
    def on_screen(self, screen, size=Wide):
        screen._size = lambda: size
        screen.started = True
        ui.view.SCREEN, core.term.console = screen, screen.console
        return screen

    def test_a_small_chart_goes_in_the_side_panel_and_a_large_one_in_the_conversation(self):
        with sandbox(), bare_screen() as screen:
            self.on_screen(screen)
            self.assertFalse(screen.side_shown())                           # nothing to show yet: the chart brings the panel up
            small = toolset.charts.chart(**QUOTE)
            self.assertTrue(screen.side_shown())
            self.assertTrue(small.startswith(toolset.charts.CHART_IN_PANEL + ", under Quote by line item."), small)
            self.assertIn("✓ Chart in the side panel: Quote by line item", screen.plain_text())
            self.assertNotIn("$21,400", screen.plain_text())    # drawn once
            side = side_text(screen)
            self.assertIn(" EUSTACE'S NOTES\n Quote by line item\n Cable   ▇▇▇▇▇▇▇▇▇▇▇▇▇▇ $21,400\n Labor   ▇▇▇▇▇▇▇▇▇▇▇    $17,250\n", side)
            self.assertTrue(all(cell_len(row) <= tv.SIDE_PANEL_WIDTH for row in side.split("\n")))
            colors = {s for s, t in side_fragments(screen) if "▇" in t}
            self.assertEqual(colors, {f"fg:{toolset.charts.CHART_COLORS[0]}"})
            big = dict(type="bar", title="Spend by office", labels=[f"Office number {n}" for n in range(14)], values=list(range(14)))
            self.assertEqual(toolset.charts.chart(**big), toolset.charts.CHART_SHOWN + ". It is the user's to read there: do not draw it again in a note. " + BARS_READ)
            self.assertIn("  Spend by office\n  Office number 0 ", screen.plain_text())
            self.assertEqual(list(toolset.notes._PAD), ["Quote by line item"])

    def test_what_keeps_a_chart_out_of_the_panel(self):
        long_label = dict(QUOTE, labels=["Cable and hardware", "Labor", "Testing", "Travel"])
        cases = (("labels that would be cut", Wide, long_label, None), ("a window with no panel", Narrow, QUOTE, None),
                 ("a title wider than the panel", Wide, dict(QUOTE, title="Quote by line item, as received in October"), None),
                 ("more rows than is comfortable", Wide, dict(type="bar", title="t", labels=list("abcdefghijk"), values=list(range(11))), None),
                 ("a panel too short for it", Short, QUOTE, None), ("notes folded away", Wide, QUOTE, "hidden"), ("notes that are full", Wide, QUOTE, "full"))
        for why, size, fields, state in cases:
            with self.subTest(why), sandbox(), bare_screen() as screen:
                toolset.notes.set_pad({f"S{n}": "x" for n in range(toolset.notes.MAX_PAD_SECTIONS)} if state == "full" else {})
                toolset.notes._PAD_VIEW.update(hidden=state == "hidden", config=core.env.CONFIG_PATH)
                self.on_screen(screen, size)
                before = dict(toolset.notes._PAD)
                self.assertTrue(toolset.charts.chart(**fields).startswith(toolset.charts.CHART_SHOWN), why)
                self.assertEqual(toolset.notes._PAD, before)
                self.assertIn("$21,400" if "values" in fields and fields["values"][0] == 21400 else "  t\n", screen.plain_text())

    def test_the_answer_says_which_numbers_the_chart_prints_and_what_it_was_drawn_as(self):
        self.assertEqual(set(toolset.charts._CHART_PRINTS), set(toolset.charts.CHART_TYPES))
        with sandbox():
            for fields in EVERY + [SCHEDULE]:
                said = toolset.charts.chart(**fields)
                printed, more = toolset.charts._CHART_PRINTS[fields["type"]]
                self.assertIn(f"The chart prints {printed}", said)
                self.assertEqual("give the one or two figures that matter in your reply" in said, more, fields["type"])
                self.assertEqual("without listing them again" in said, not more, fields["type"])
                self.assertEqual(more, fields["type"] in ("stacked", "column", "line", "scatter", "stacked_column", "area", "combo"))
                self.assertNotIn("Drawn as", said)
            self.assertNotIn("Drawn as", toolset.charts.chart(**dict(ORDERS, type="Area chart")))   # an area is drawn as an area
            counted = toolset.charts.chart("histogram", "Response days", values=[3, 5, 5, 6, 7, 7, 7, 8, 9, 12, 15])
            self.assertTrue(counted.endswith(" Drawn as a column chart of how many of the values fall in each of 4 ranges (a range holds its lower end)."), counted)
            self.assertNotIn("Drawn as", toolset.charts.chart("histogram", "t", ["0-5", "5-10"], [4, 9]))
            self.assertNotIn("Drawn as", toolset.charts.chart("donut", "t", ["a", "b"], [4, 9]))   # a ring is a pie: nothing is lost
        with sandbox(), bare_screen() as screen:
            self.on_screen(screen)
            small = toolset.charts.chart(**dict(QUOTE, type="clustered bar"))
            self.assertEqual(small, toolset.charts.CHART_IN_PANEL + ", under Quote by line item. It stays there until a chart or note of that name replaces it. " + BARS_READ)

    def test_two_titles_that_start_alike_do_not_replace_each_other_in_the_panel(self):
        first, second = "Spend against plan, FY26", "Spend against plan, FY26 Q2"      # the same first 24 characters, and both fit the panel's width
        self.assertEqual(first, second[:toolset.notes.MAX_PAD_NAME])
        with sandbox(), bare_screen() as screen:
            self.on_screen(screen)
            self.assertTrue(toolset.charts.chart(**dict(QUOTE, title=first)).startswith(toolset.charts.CHART_IN_PANEL + f", under {first}."))
            self.assertTrue(toolset.charts.chart(**dict(QUOTE, title=second, values=[1, 2, 3, 4])).startswith(toolset.charts.CHART_SHOWN))
            self.assertEqual(list(toolset.notes._PAD), [first])
            self.assertIn("21,400", side_text(screen))                       # the first chart is still the one in the panel
            self.assertIn("  " + second + "\n", screen.plain_text())         # and the second is in the conversation, under its whole title
            for title in ("Spend against plan, FY27 east", "Spend against plan, FY27 west"):   # neither of two long ones takes the other's place
                self.assertTrue(toolset.charts.chart(**dict(QUOTE, title=title)).startswith(toolset.charts.CHART_SHOWN), title)
            self.assertEqual(list(toolset.notes._PAD), [first])

    def test_a_chart_with_the_same_title_takes_the_place_of_the_earlier_one(self):
        with sandbox(), bare_screen() as screen:
            self.on_screen(screen)
            toolset.notes.scratchpad("Findings", "3 of 9 read")
            toolset.charts.chart(**QUOTE)
            toolset.notes.scratchpad("Open questions", "Who signs?")
            toolset.charts.chart(**dict(QUOTE, title="QUOTE BY LINE ITEM", values=[1, 2, 3, 4]))
            self.assertEqual(list(toolset.notes._PAD), ["Findings", "QUOTE BY LINE ITEM", "Open questions"])
            self.assertIsInstance(toolset.notes._PAD["QUOTE BY LINE ITEM"], toolset.charts.ChartNote)
            self.assertIn("Travel", toolset.notes._PAD["QUOTE BY LINE ITEM"])
            self.assertNotIn("21,400", side_text(screen))
            ui.commands._cmd_scratchpad({"messages": [dict(SYSTEM)]}, "")           # /scratchpad shows the chart as the panel does
            self.assertIn("QUOTE BY LINE ITEM\n", screen.plain_text())
            self.assertRegex(screen.plain_text(), r"Travel +▇+ +\$4 ")
            toolset.notes.scratchpad("quote by line item", "now a note")              # and a note of that name takes the chart's
            self.assertNotIsInstance(toolset.notes._PAD["quote by line item"], toolset.charts.ChartNote)
            toolset.charts.chart(**QUOTE)
            self.assertEqual(toolset.notes.scratchpad("Quote by line item"), "Scratchpad updated: Quote by line item removed.")

    def test_a_newer_chart_too_large_for_the_panel_takes_the_earlier_one_of_its_title_out(self):
        with sandbox(), bare_screen() as screen:
            self.on_screen(screen)
            toolset.notes.scratchpad("Findings", "3 of 9 read")
            toolset.charts.chart(**QUOTE)
            self.assertIn("Quote by line item", toolset.notes._PAD)
            many = dict(QUOTE, labels=[f"Line item number {n}" for n in range(14)], values=list(range(14)))
            said = toolset.charts.chart(**many)
            self.assertTrue(said.startswith(toolset.charts.CHART_SHOWN), said)
            self.assertIn(toolset.charts.CHART_TAKEN_OUT, said)
            self.assertEqual(list(toolset.notes._PAD), ["Findings"])         # old numbers do not stay beside the new chart
            self.assertNotIn("21,400", side_text(screen))
            toolset.notes.scratchpad("Spend by office", "a note of the user's work")
            said = toolset.charts.chart(**dict(many, title="Spend by office"))
            self.assertNotIn(toolset.charts.CHART_TAKEN_OUT, said)           # a note is not a chart: it stays
            self.assertIn("Spend by office", toolset.notes._PAD)
            # a saved conversation comes back the same way
            messages = [dict(SYSTEM)] + charted(QUOTE, "1") + charted(many, "2", said.replace("Spend by office", "x") + " " + toolset.charts.CHART_TAKEN_OUT)
            self.assertEqual(list(toolset.notes.pad_from_messages(messages)), [])

    def test_the_classic_layout_prints_the_chart_with_its_title_and_no_markup(self):
        with sandbox():
            said = toolset.charts.chart("bar", "Costs [bold]plain[/bold]", ["a[red]", "b"], [1, 2], note="Source: the [i]quote[/i]")
            self.assertEqual(said, toolset.charts.CHART_SHOWN + ". It is the user's to read there: do not draw it again in a note. " + BARS_READ)
            self.assertIn("  Costs [bold]plain[/bold]\n  a[red] ", output())
            self.assertIn("Source: the [i]quote[/i]", output())
            self.assertEqual(toolset.charts.chart("bar", "", ["a"], [1]), "Error: the chart needs a title that says what it shows.")
            self.assertTrue(toolset.charts.chart("pie", "t", ["a"], [-1]).startswith("Error: a share chart cannot"))
            self.assertIn("Not all of it fits: the first 30 of 40 labels are drawn.", toolset.charts.chart("bar", "t", [str(n) for n in range(40)], list(range(40))))
            line = Text.from_markup(agent.calls._summarize_args("chart", QUOTE)).plain
            self.assertEqual(line, "Drawing chart (Quote by line item)")

    def test_a_console_font_without_the_fine_characters_gets_the_plain_ones(self):
        with sandbox():
            ui.star._STAR.update(plain=True)
            toolset.charts.chart(**ORDERS)
            toolset.charts.chart(**QUOTE)
            self.assertFalse(set(output()) - CLASSIC - {"\n", "\r"}, sorted(set(output()) - CLASSIC))
            self.assertIn("┌", output())                                    # the rounded corners are not in those fonts
            self.assertNotIn("╭", output())

    def test_the_description_says_when_a_chart_helps_and_what_eustace_decides(self):
        described = next(t["function"] for t in toolset.registry.TOOLS if t["function"]["name"] == "chart")
        for said in ("asked for or not, when their shape is the answer", "One or two numbers read better in a sentence", "in a table",
                     "which numbers the chart prints", "only figures the chart does not print", "The same title replaces the earlier chart",
                     "update_excel or write_pptx, never a script"):
            self.assertIn(said, described["description"])
        for unsaid in ("and a larger one", "No other types", "sees the chart with its numbers", "hover"):   # one place or the other, and more types to come
            self.assertNotIn(unsaid, json.dumps(described))
        kinds, title = (described["parameters"]["properties"][key]["description"] for key in ("type", "title"))
        for said in ("By the question", "plan against actual: bar (largest first; up to 4 series)", "burn-down", "share or donut", "few periods", "the total is added", "one unit"):
            self.assertIn(said, kinds)
        for said in ("The measure and its scope", f"{toolset.notes.MAX_PAD_NAME} characters at most", "The finding goes in your reply"):
            self.assertIn(said, title)
        for kind in toolset.charts.CHART_TYPES:
            self.assertIn(kind, described["parameters"]["properties"]["type"]["description"])
        self.assertEqual(described["parameters"]["required"], ["type", "title"])
        self.assertLess(agent.cost._tools_tokens([t for t in toolset.registry.TOOLS if t["function"]["name"] == "chart"]), 660)   # 480 before the schedule's start and end joined it, 575 before the six newer kinds
        self.assertEqual(toolset.charts.CHART_PANEL_WIDTH, tv.SIDE_PANEL_WIDTH - 2)
        self.assertLessEqual(toolset.charts.MAX_CHART_SERIES, len(toolset.charts._CHART_FILLS))

    def test_in_a_turn_it_runs_beside_other_calls_asks_nothing_and_the_model_is_told_where_it_went(self):
        client = ScriptedClient([call("read_file", json.dumps({"path": "quote.csv"}), id="r")],
                                [call("chart", json.dumps(QUOTE), id="c")], [text("Cable and labor are most of it.")])
        approval = RecordingApproval()
        with sandbox(client=client, approval=approval) as (ws, _):
            with open(os.path.join(ws, "quote.csv"), "w") as f:
                f.write("item,cost\nCable,21400\n")
            messages = [dict(SYSTEM), {"role": "user", "content": "what is in quote.csv?"}]
            agent.loop.run_agent_turn(messages)
            self.assertEqual(approval.calls, [])
            sent = [[t["function"]["name"] for t in r["tools"]] for r in client.requests]
            self.assertNotIn("chart", sent[0])                              # not for a question about a file
            self.assertIn("chart", sent[1])                                 # there once a file of numbers has been read
            self.assertEqual(messages[-2]["content"], toolset.charts.CHART_SHOWN + ". It is the user's to read there: do not draw it again in a note. " + BARS_READ)
            self.assertIn("Cable   ▇▇", output())


class FromMessagesTests(Base):
    def test_charts_put_in_the_panel_are_notes_and_ones_shown_in_the_conversation_are_not(self):
        messages = [dict(SYSTEM), {"role": "user", "content": "chart it"}] + charted(QUOTE, "1") + \
            charted(dict(ORDERS, title="Elsewhere"), "2", toolset.charts.CHART_SHOWN + ". It is the user's to read there: do not draw it again in a note.") + charted(dict(QUOTE, type="nope"), "3") + \
            charted({"type": "bar", "bogus": 1}, "4") + charted([1], "5")
        pad = toolset.notes.pad_from_messages(messages)
        self.assertEqual(list(pad), ["Quote by line item"])
        self.assertIsInstance(pad["Quote by line item"], toolset.charts.ChartNote)
        self.assertEqual(pad["Quote by line item"].spec, spec(**QUOTE))
        self.assertIn("Cable   ▇▇▇▇▇▇▇▇▇▇▇▇▇▇ $21,400", pad["Quote by line item"])   # its text, for a summary and for /scratchpad

    def test_a_summary_and_a_saved_file_keep_the_chart_a_chart(self):
        client = ScriptedClient([text("Summary: charted the quote.")])
        with sandbox(client=client):
            note = [{"role": "assistant", "content": None, "tool_calls": [{"id": "n", "type": "function", "function": {
                        "name": "scratchpad", "arguments": json.dumps({"section": "Findings", "content": "3 of 9 read"})}}]},
                    {"role": "tool", "tool_call_id": "n", "content": "Scratchpad updated: Findings."}]
            messages = [dict(SYSTEM), {"role": "user", "content": "chart the quote"}] + note + charted(QUOTE) + charted(EVERY[8], "s") + \
                [{"role": "assistant", "content": "Done."}]
            toolset.notes.set_pad(toolset.notes.pad_from_messages(messages))
            whole = agent.compact.compact_messages(messages, keep_tokens=0)
            self.assertIn("[Quote by line item]\nCable   ▇▇▇▇▇▇▇▇▇▇▇▇▇▇ $21,400", whole[1]["content"])   # the model still has it, as text
            saved = json.loads(json.dumps(whole))                           # as a conversation file holds it
            again = toolset.notes.pad_from_messages(saved)
            self.assertEqual(again, toolset.notes._PAD)
            self.assertEqual(list(again), ["Findings", "Quote by line item", "Cost against runs"])
            self.assertEqual([type(v) for v in again.values()], [str, toolset.charts.ChartNote, toolset.charts.ChartNote])
            self.assertEqual(again["Cost against runs"].spec, spec(**EVERY[8]))
            self.assertNotIn(agent.cost.MARK, agent.cost._wire(whole)[1])

    def test_a_saved_file_cannot_put_a_chart_on_the_panel_that_the_tool_would_not(self):
        marked = lambda mark: toolset.notes.pad_from_messages([dict(SYSTEM), {"role": "user", "content": "x", agent.cost.MARK: mark}])
        text_only = {"pad": {"Chart": "plain"}, "charts": {"Chart": {"type": "bar", "title": "Chart", "labels": ["a"], "values": ["x"]}}}
        self.assertEqual([type(v) for v in marked(text_only).values()], [str])
        for charts in ("x", [1], {"Chart": "x"}, {"Chart": {"type": "bar", "evil": 1}}, {"Chart": {"title": "no type"}}, {"Other": QUOTE}):
            self.assertEqual(marked({"pad": {"Chart": "plain"}, "charts": charts}), {"Chart": "plain"}, charts)
        full = {"pad": {f"S{n}": "x" for n in range(9)}, "charts": {f"S{n}": dict(QUOTE, title=f"S{n}") for n in range(9)}}
        self.assertEqual(len(marked(full)), toolset.notes.MAX_PAD_SECTIONS)


class GroupTests(unittest.TestCase):
    def test_the_tool_comes_with_talk_of_amounts_or_a_file_of_numbers_and_never_headless(self):
        asked = lambda said: [dict(SYSTEM), {"role": "user", "content": said}]
        read = lambda path: [{"role": "assistant", "content": None, "tool_calls": [{"id": "1", "type": "function", "function": {
            "name": "read_file", "arguments": json.dumps({"path": path})}}]}, {"role": "tool", "tool_call_id": "1", "content": "..."}]
        for path, comes in (("budget.xlsx", True), ("C:\\Data\\Costs.CSV", True), ("notes.txt", False), ("xlsx notes.docx", False), ("tracker.xlsm", True)):
            self.assertEqual("charts" in agent.groups.tool_groups_for(asked("open it") + read(path)), comes, path)
        self.assertIn("charts", agent.groups.tool_groups_for(asked("where does the project stand") + [
            {"role": "assistant", "content": None, "tool_calls": [{"id": "1", "type": "function", "function": {"name": "project_status", "arguments": "{}"}}]}]))
        self.assertEqual(agent.groups.tool_groups_for(asked("go") + [{"role": "assistant", "content": None, "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "load_tools", "arguments": '{"group": "charts"}'}}]}]), ["charts"])
        charting = asked("chart the costs")
        self.assertIn("chart", [t["function"]["name"] for t in agent.groups.tools_for(charting)])
        with unittest.mock.patch.object(core.env, "HEADLESS", True):
            self.assertNotIn("chart", [t["function"]["name"] for t in agent.groups.tools_for(charting)])
        self.assertIn("charts (draw", next(t["function"]["description"] for t in toolset.registry.TOOLS if t["function"]["name"] == "load_tools"))


class ExcelTests(Base):
    def test_a_chart_in_a_workbook_is_excels_own_with_its_numbers_beside_it(self):
        import openpyxl
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            said = toolset.office.update_excel("costs.xlsx", append_rows=[["Quote PRC-2026-0417"]], chart=dict(QUOTE, type="pie"))
            self.assertIn('chart added: numbers on the sheet "Chart data" at A2:B6, chart on "Sheet" at C2', said)
            self.assertIn('Chart to add: share, "Quote by line item"', approval.calls[0][1])
            self.assertIn("| Cable | 21400 |", approval.calls[0][1])  # what is approved is what is written
            wb = openpyxl.load_workbook("costs.xlsx")
            ws = wb["Chart data"]
            self.assertEqual([[c.value for c in row] for row in wb.active.iter_rows()], [["Quote PRC-2026-0417"]])   # the sheet asked for gets the chart and no cells
            self.assertEqual([[c.value for c in row] for row in ws.iter_rows(min_row=2)],
                             [[None, "Quote by line item"], ["Cable", 21400], ["Labor", 17250], ["Testing", 4600], ["Travel", 2300]])
            self.assertEqual(ws["B3"].number_format, '"$"#,##0')
            self.assertEqual([type(c).__name__ for c in wb.active._charts], ["PieChart"])
            kinds = {}
            for fields in EVERY:
                self.assertTrue(toolset.office.update_excel("all.xlsx", sheet_name=fields["title"], chart=fields).startswith("Success"), fields["title"])
            for sheet in openpyxl.load_workbook("all.xlsx"):
                kinds[sheet.title] = [type(c).__name__ + (":" + str(c.grouping) if hasattr(c, "grouping") and c.grouping == "stacked" else "") for c in sheet._charts]
            self.assertEqual(kinds, {"Quote by line item": ["BarChart"], "Open work orders": ["LineChart"], "Closed": ["BarChart"], "Change": ["BarChart"],
                                     "Hours": ["BarChart:stacked"], "Where it goes": ["PieChart"], "Emails per month": ["BarChart"], "Weekly": ["LineChart"],
                                     "Cost against runs": ["ScatterChart"], "Chart data": []})
            wb = openpyxl.load_workbook("all.xlsx")
            self.assertEqual(wb.sheetnames.count("Chart data"), 1)                          # one sheet for every chart's numbers
            top = next(c.row for c in wb["Chart data"]["A"] if c.value == "Cost against runs")
            self.assertEqual([[c.value for c in row][:3] for row in wb["Chart data"].iter_rows(min_row=top + 1, max_row=top + 3)], [["x", "A", "B"], [12, 9, 12], [20, 14, 19]])
            self.assertEqual(len(wb["Open work orders"]._charts[0].series), 2)

    def test_a_second_chart_lands_clear_of_the_first_and_a_bad_one_changes_nothing(self):
        import openpyxl
        with sandbox(approval=RecordingApproval(default=True)):
            for n in range(3):
                toolset.office.update_excel("c.xlsx", chart=dict(QUOTE, title=f"Chart {n}"))
            rows = [c.anchor._from.row for c in openpyxl.load_workbook("c.xlsx").active._charts]
            self.assertEqual(len(rows), 3)
            self.assertTrue(all(b - a >= toolset.files._XL_CHART_ROWS for a, b in zip(rows, rows[1:])), rows)   # a chart of the usual height lies over 17 rows: one row is left between two
            with open("c.xlsx", "rb") as f:
                before = f.read()
            for bad, said in (({"type": "pie", "labels": ["a"], "values": [-1]}, "Error: chart: a share chart cannot"), ("pie", "must be an object"),
                              ({"labels": ["a"], "values": [1]}, "needs a type"), ({"type": "bar", "labels": ["a"], "values": [1], "color": "red"}, "unknown field(s): color")):
                self.assertIn(said, toolset.office.update_excel("c.xlsx", append_rows=[["x"]], chart=bad))
            with open("c.xlsx", "rb") as f:
                self.assertEqual(f.read(), before)

    def test_a_chart_goes_beside_a_table_that_ends_with_a_banner_and_writes_nothing_under_it(self):
        import openpyxl
        with sandbox(approval=RecordingApproval(default=True)):
            wb = openpyxl.Workbook()
            for row in (["CUI"], ["Task", "ECD"], ["Survey", "1 Dec"], [], ["CUI"]):
                wb.active.append(row)
            wb.save("tracker.xlsx")
            said = toolset.office.update_excel("tracker.xlsx", chart=QUOTE)                  # its numbers go on their own sheet, so the banner stays the last row
            self.assertIn('chart on "Sheet" at D2', said)
            self.assertEqual(openpyxl.load_workbook("tracker.xlsx").active.max_row, 5)
            self.assertIn("ends with a footer row", toolset.office.update_excel("tracker.xlsx", append_rows=[["x"]], chart=QUOTE))
            self.assertTrue(toolset.office.update_excel("tracker.xlsx", sheet_name="Charts", chart=QUOTE).startswith("Success"))


class PowerPointTests(Base):
    def test_a_chart_on_a_slide_is_powerpoints_own_and_reads_back_with_its_numbers(self):
        from pptx import Presentation
        from pptx.enum.chart import XL_CHART_TYPE as XL
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            slides = [{"title": fields["title"], "chart": fields} for fields in EVERY] + \
                     [{"title": "With text", "bullets": ["Cable and labor are 79% of it"], "chart": dict(QUOTE, type="pie")},
                      {"chart": dict(QUOTE, title="No slide title")}]
            self.assertTrue(toolset.slides.write_pptx("deck.pptx", slides).startswith("Success"))
            deck = Presentation("deck.pptx")
            kinds = [next(s.chart.chart_type for s in slide.shapes if s.has_chart) for slide in deck.slides]
            self.assertEqual(kinds, [XL.BAR_CLUSTERED, XL.LINE_MARKERS, XL.BAR_CLUSTERED, XL.BAR_CLUSTERED, XL.BAR_STACKED, XL.PIE,
                                     XL.COLUMN_CLUSTERED, XL.LINE, XL.XY_SCATTER, XL.PIE, XL.BAR_CLUSTERED])
            self.assertNotEqual(deck.slides[0].slide_layout.name, "Title Slide")   # a slide with a chart is a content slide
            first = next(s.chart for s in deck.slides[0].shapes if s.has_chart)
            self.assertFalse(first.has_title)                               # the slide's title already says it
            self.assertEqual(list(first.plots[0].categories), QUOTE["labels"])
            self.assertEqual(list(first.plots[0].series[0].values), [21400, 17250, 4600, 2300])
            last = next(s.chart for s in deck.slides[-1].shapes if s.has_chart)
            self.assertEqual(last.chart_title.text_frame.text, "No slide title")
            with_text = deck.slides[-2]
            body, pie = next(s for s in with_text.shapes if s.has_text_frame and "79%" in s.text_frame.text), next(s for s in with_text.shapes if s.has_chart)
            self.assertLessEqual(body.top + body.height, pie.top)           # the text above, the chart under it
            self.assertLessEqual(pie.top + pie.height, deck.slide_height)
            outline = toolset.files.read_file("deck.pptx")
            self.assertIn("(chart):\n    bar chart\n     | Quote by line item\n    Cable | 21,400\n    Labor | 17,250", outline)
            self.assertIn("     | 2025 | 2026\n    Jan | 30 | 35", outline)
            self.assertIn("Cable | 21,400", approval.calls[0][2])      # and the numbers are in what the user approves
            self.assertTrue(toolset.slides.edit_pptx("deck.pptx", [{"op": "add_slide", "title": "Added", "chart": ORDERS}]).startswith("Success"))
            self.assertTrue(any(s.has_chart for s in Presentation("deck.pptx").slides[-1].shapes))

    def test_a_chart_that_cannot_be_drawn_stops_the_deck_before_anything_is_asked(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            for chart, said in (({"type": "pie", "labels": ["a"], "values": [-1]}, "Error: slide 1 chart: a share chart cannot"),
                                ("pie", "slide 1 chart must be an object"), ({"type": "bar", "labels": ["a"], "values": [1], "x": 1}, "unknown field(s): x"),
                                ({"type": "line", "values": list(range(300))}, "more than 200 values")):
                self.assertIn(said, toolset.slides.write_pptx("deck.pptx", [{"title": "t", "chart": chart}]))
            both = toolset.slides.write_pptx("deck.pptx", [{"title": "t", "table": [["a"]], "chart": QUOTE}])
            self.assertIn("a table and a chart, and there is room for one", both)
            self.assertEqual(approval.calls, [])
            self.assertFalse(os.path.exists("deck.pptx"))


if __name__ == "__main__":
    unittest.main()
