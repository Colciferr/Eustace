"""Charts written into a workbook or onto a slide (toolset.files._xl_add_chart, _pptx_add_chart): what a person sees
when the file opens. Each test is one thing that read wrong, or was lost, before it was fixed."""
import datetime
import os
import unittest
import zipfile

from _harness import RecordingApproval, sandbox
from eustace import toolset

QUOTE = dict(type="bar", title="Quote by line item", labels=["Cable", "Labor", "Testing", "Travel"], values=[21400, 17250, 4600, 2300], unit="$")
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun"]
C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"


def spec(**fields):
    made, problem = toolset.charts.chart_spec(**fields)
    assert made is not None, problem
    return made


def sheet_chart(**fields):
    """(the sheet of the chart's numbers, the one chart of the sheet asked for) after update_excel wrote the chart into
    a new workbook; inside a sandbox. The numbers start in row 2 of their sheet, under a heading."""
    import openpyxl
    name = f"sheet{len(os.listdir('.'))}.xlsx"   # a new workbook each time
    said = toolset.office.update_excel(name, chart=fields)
    assert said.startswith("Success"), said
    wb = openpyxl.load_workbook(name)
    return wb[toolset.files.XL_CHART_DATA], wb.active._charts[0]


def slide_charts(slides):
    """The slides of a new deck, and the chart of each; inside a sandbox."""
    from pptx import Presentation
    said = toolset.slides.write_pptx("deck.pptx", slides)
    assert said.startswith("Success"), said
    deck = Presentation("deck.pptx")
    return deck, [next(s for s in slide.shapes if s.has_chart) for slide in deck.slides]


class NumberFormatTests(unittest.TestCase):
    def test_the_decimals_are_the_datas_own_and_no_number_is_rounded_away(self):
        made = toolset.files._chart_number_format
        self.assertEqual(made("$", [21400, 17250]), '"$"#,##0')
        self.assertEqual(made("$", [12.5, 3]), '"$"#,##0.0')           # was $13
        self.assertEqual(made("%", [4.5, -2.25]), '#,##0.00"%"')       # was 5% and -2%
        self.assertEqual(made("", [1234567, None]), "#,##0")           # thousands apart with no unit too
        self.assertEqual(made("", [0.126]), "#,##0.00")               # two decimals at most
        self.assertEqual(made("", []), "#,##0")

    def test_a_unit_that_is_not_money_or_percent_follows_the_number_and_cannot_break_the_format(self):
        made = toolset.files._chart_number_format
        self.assertEqual(made("hrs", [8]), '#,##0" hrs"')
        self.assertEqual(made('5" x', [8]), '#,##0" 5"\\"" x"')       # a quote stands outside the quoted runs, behind a backslash
        self.assertEqual(made("a\\b", [8]), '#,##0" a"\\\\"b"')
        self.assertEqual(made('""', [8]), '#,##0" "\\"\\"')

    def test_a_unit_of_any_characters_gives_a_workbook_and_a_deck_that_open(self):
        import openpyxl
        from pptx import Presentation
        with sandbox(approval=RecordingApproval(default=True)):
            for n, unit in enumerate(('<&>"', "hrs", '"\\"', "m²")):
                chart = dict(type="bar", title="Units", labels=["a", "b"], values=[1.5, 2], unit=unit)
                self.assertTrue(toolset.office.update_excel(f"u{n}.xlsx", chart=chart).startswith("Success"), unit)
                self.assertEqual(openpyxl.load_workbook(f"u{n}.xlsx")[toolset.files.XL_CHART_DATA]["B3"].value, 1.5)
                self.assertTrue(toolset.slides.write_pptx(f"u{n}.pptx", [{"title": "t", "chart": chart}]).startswith("Success"), unit)
                drawing = next(s.chart for s in Presentation(f"u{n}.pptx").slides[0].shapes if s.has_chart)
                code = drawing._chartSpace.xpath("//c:ser/c:val//c:formatCode")[0].text
                self.assertEqual(code, toolset.files._chart_number_format(spec(**chart)["unit"], [1.5, 2]))


class TableTests(unittest.TestCase):
    def test_scatter_points_that_share_an_x_within_a_series_are_all_kept(self):
        twice = spec(type="scatter", title="Runs", series=[{"name": "A", "values": [[1, 2], [2, 3], [2, 5]]}, {"name": "B", "values": [[1, 1], [4, 4]]}])
        self.assertEqual(toolset.files._chart_table(twice), [["A x", "A", "B x", "B"], [1, 2, 1, 1], [2, 3, 4, 4], [2, 5, None, None]])
        once = spec(type="scatter", title="Runs", series=[{"name": "A", "values": [[1, 2], [2, 3]]}, {"name": "B", "values": [[1, 1], [4, 4]]}])
        self.assertEqual(toolset.files._chart_table(once), [["x", "A", "B"], [1, 2, 1], [2, 3, None], [4, None, 4]])   # one x column while it can hold them

    def test_a_pie_leaves_out_a_part_with_no_number_and_adds_up_the_smallest_as_the_window_does(self):
        gap = spec(type="pie", title="Parts", labels=["Big", "Small", "Gap"], values=[960, 25, None])
        self.assertEqual(toolset.files._chart_table(gap), [["", "Parts"], ["Big", 960], ["Small", 25]])
        values = [30, 22, 15, 9, 7, 5, 4, 3, 2, 1, 1, 1]
        many = spec(type="pie", title="Parts", labels=[f"P{n}" for n in range(12)], values=values)
        table = toolset.files._chart_table(many)
        self.assertEqual(len(table) - 1, toolset.charts.MAX_CHART_PARTS)
        self.assertEqual(table[-1], ["Other (5)", 8])
        self.assertEqual(sum(row[1] for row in table[1:]), sum(values))                    # nothing is lost from the whole
        shown = toolset.charts._chart_fold_parts([(f"P{n}", v) for n, v in enumerate(values)])
        self.assertEqual(([list(part) for part in shown[0]], shown[1]), (table[1:], 5))    # the one rule the window draws by

    def test_a_line_given_its_first_and_last_label_keeps_them_and_numbers_nothing(self):
        ends = spec(type="line", title="Year", labels=["Jan", "Dec"], values=[1, 4, 2, 6, 3])
        self.assertEqual([row[0] for row in toolset.files._chart_table(ends)[1:]], ["Jan", "", "", "", "Dec"])
        with sandbox(approval=RecordingApproval(default=True)):
            _, drawing = sheet_chart(type="line", title="Year", labels=["Jan", "Dec"], values=[1, 4, 2, 6, 3])
            self.assertEqual(drawing.x_axis.tickLblSkip, 1)                                # so the last label is not skipped
            _, (shape,) = slide_charts([{"title": "Year", "chart": dict(type="line", labels=["Jan", "Dec"], values=[1, 4, 2, 6, 3])}])
            self.assertEqual(toolset.slides._pptx_chart_lines(shape.chart), ["line chart", " | Value", "Jan | 1", " | 4", " | 2", " | 6", "Dec | 3"])
            self.assertEqual(shape.chart.category_axis._element.find(C + "tickLblSkip").get("val"), "1")


class GanttAxisTests(unittest.TestCase):
    def axis(self, start, end):
        first, last, step, fmt = toolset.files._gantt_axis({"start": [start], "end": [end]})
        day = lambda number: datetime.date(1899, 12, 30) + datetime.timedelta(days=number)
        return day(first).isoformat(), day(last).isoformat(), step, fmt

    def test_the_marks_are_days_weeks_four_weeks_or_quarters_by_the_span_and_start_on_a_monday(self):
        self.assertEqual(self.axis("2027-01-13", "2027-01-20"), ("2027-01-13", "2027-01-21", 1, "d mmm"))       # a few days: every day
        self.assertEqual(self.axis("2027-01-13", "2027-03-10"), ("2027-01-11", "2027-03-15", 7, "d mmm"))       # weeks, from the Monday before
        self.assertEqual(self.axis("2027-01-13", "2027-09-30"), ("2027-01-11", "2027-10-18", 28, "d mmm"))
        self.assertEqual(self.axis("2027-01-13", "2029-06-30")[2:], (91, "mmm yy"))
        for start, end in (("2027-01-13", "2027-03-10"), ("2026-11-03", "2027-08-20"), ("2026-02-01", "2029-12-31")):
            first, last, step, _ = toolset.files._gantt_axis({"start": [start], "end": [end]})
            self.assertEqual(datetime.date.fromisoformat(self.axis(start, end)[0]).weekday(), 0)
            self.assertEqual((last - first) % step, 0)                                      # whole steps: a mark at each end
            self.assertLessEqual((last - first) // step, 20)                                # and never a crowd of them

    def test_the_year_is_said_when_the_schedule_runs_into_another_year(self):
        self.assertEqual(self.axis("2026-12-20", "2027-02-01")[3], "d mmm yy")
        self.assertEqual(self.axis("2027-02-01", "2027-12-20")[3], "d mmm")


class ExcelChartTests(unittest.TestCase):
    def test_a_line_shows_a_point_that_stands_alone(self):
        with sandbox(approval=RecordingApproval(default=True)):
            _, drawing = sheet_chart(type="line", title="Burn-down", labels=MONTHS, series=[{"name": "Plan", "values": [100, 80, 60, 40, 20, 0]}, {"name": "Actual", "values": [100, 85, None, None, 35, None]}])
            for n, one in enumerate(drawing.series):
                self.assertEqual(one.marker.symbol, "circle")
                self.assertFalse(one.smooth)
                self.assertEqual(one.marker.spPr.solidFill.srgbClr, toolset.charts.CHART_COLORS[n].lstrip("#").upper())
            _, drawing = sheet_chart(type="line", title="Daily", values=list(range(60)))
            with zipfile.ZipFile(sorted(n for n in os.listdir(".") if n.endswith(".xlsx"))[-1]) as z:
                self.assertIn('<marker><symbol val="none"/>', z.read("xl/charts/chart1.xml").decode())   # a long line is not a row of dots

    def test_a_new_chart_lands_under_a_taller_chart_already_on_the_sheet(self):
        import openpyxl
        from openpyxl.chart import BarChart, Reference
        placed = lambda said: int("".join(ch for ch in said.split(" at ")[-1] if ch.isdigit()))   # the row of the chart
        with sandbox(approval=RecordingApproval(default=True)):
            wb = openpyxl.Workbook()
            for row in (["m", "v"], ["a", 1], ["b", 2]):
                wb.active.append(row)
            tall = BarChart()
            tall.add_data(Reference(wb.active, min_col=2, min_row=1, max_row=3), titles_from_data=True)
            tall.height = 15                                                                # about 30 rows
            wb.active.add_chart(tall, "A6")
            wb.save("has.xlsx")
            said = toolset.office.update_excel("has.xlsx", chart=QUOTE)
            self.assertGreater(placed(said), 6 + 15 * 360000 // toolset.files._XL_ROW_EMU, said)     # the chart beside the rows would lie on the one there: it goes under it
            many = dict(type="gantt", title="Steps", labels=[f"Step {n}" for n in range(40)], start=["2027-01-04"] * 40, end=["2027-02-01"] * 40)
            toolset.office.update_excel("two.xlsx", chart=many)
            said = toolset.office.update_excel("two.xlsx", chart=QUOTE)
            self.assertGreater(placed(said), 24 * 360000 // toolset.files._XL_ROW_EMU, said)

    def test_a_scatter_chart_draws_every_point_in_filled_circles(self):
        with sandbox(approval=RecordingApproval(default=True)):
            ws, drawing = sheet_chart(type="scatter", title="Runs", unit="$", series=[{"name": "A", "values": [[1, 2], [2, 3], [2, 5.5]]}, {"name": "B", "values": [[1, 1], [4, 4]]}])
            self.assertEqual([[c.value for c in row] for row in ws.iter_rows(min_row=2, max_row=5)], [["A x", "A", "B x", "B"], [1, 2, 1, 1], [2, 3, 4, 4], [2, 5.5, None, None]])
            self.assertEqual([(one.xVal.numRef.f, one.yVal.numRef.f) for one in drawing.series],
                             [("'Chart data'!$A$3:$A$5", "'Chart data'!$B$3:$B$5"), ("'Chart data'!$C$3:$C$4", "'Chart data'!$D$3:$D$4")])   # the sheet's name has a space, so it is quoted
            self.assertEqual((ws["A3"].number_format, ws["B3"].number_format, ws["C3"].number_format), ("General", '"$"#,##0.0', "General"))   # the unit is the y's
            self.assertIsNone(drawing.style)
            for n, one in enumerate(drawing.series):
                self.assertEqual((one.marker.symbol, one.marker.size, one.marker.spPr.solidFill.srgbClr), ("circle", 7, toolset.charts.CHART_COLORS[n].lstrip("#").upper()))
            self.assertEqual((drawing.x_axis.tickLblPos, drawing.y_axis.tickLblPos), ("low", "low"))

    def test_bars_wear_the_windows_colors_with_their_labels_at_the_edge_and_the_numbers_under_them(self):
        colors = [color.lstrip("#").upper() for color in toolset.charts.CHART_COLORS]
        four = [{"name": name, "values": [1, -2, 3, 4, 5, 6]} for name in ("Design", "Build", "Test", "Rework")]
        with sandbox(approval=RecordingApproval(default=True)):
            _, drawing = sheet_chart(type="bar", title="Hours", labels=MONTHS, series=four)
            self.assertEqual([one.spPr.solidFill.srgbClr for one in drawing.series], colors[:4])
            self.assertEqual((drawing.gapWidth, drawing.x_axis.tickLblPos, drawing.y_axis.crosses, drawing.legend.position), (60, "low", "max", "b"))
            self.assertFalse(drawing.title.overlay)
            self.assertGreater(drawing.anchor.ext.height, 8.5 * 360000)                     # six groups of four bars need more than the usual height
            _, drawing = sheet_chart(type="column", title="Count", labels=MONTHS, values=[1, 2, 3, 4, 5, 6])
            self.assertEqual((drawing.y_axis.crosses, drawing.x_axis.tickLblPos, drawing.legend), (None, "low", None))   # columns stand on their axis as before
            self.assertEqual(drawing.anchor.ext.height, int(8.5 * 360000))
            ws, drawing = sheet_chart(type="stacked", title="Many", labels=[f"A much longer task name {n:02d}" for n in range(45)], series=[{"name": "A", "values": [1] * 45}, {"name": "B", "values": [2] * 45}])
            self.assertEqual(drawing.anchor.ext.height, 24 * 360000)                        # tall, but not without end
            self.assertGreaterEqual(ws.column_dimensions["A"].width, 26)                    # the labels can be read in the sheet

    def test_a_pie_has_a_color_and_a_percent_for_each_part(self):
        with sandbox(approval=RecordingApproval(default=True)):
            _, drawing = sheet_chart(type="pie", title="Where it goes", labels=["Cable", "Labor", "Testing"], values=[21400, 17250, 4600], unit="$")
            parts = drawing.series[0].dPt
            self.assertEqual([part.spPr.solidFill.srgbClr for part in parts], [color.lstrip("#").upper() for color in toolset.charts.CHART_COLORS[:3]])
            self.assertEqual({part.spPr.ln.solidFill.srgbClr for part in parts}, {"FFFFFF"})
            self.assertEqual((drawing.dataLabels.showPercent, drawing.dataLabels.showVal, drawing.legend.position), (True, False, "b"))

    def test_a_gantt_chart_has_dates_under_plain_bars(self):
        with sandbox(approval=RecordingApproval(default=True)):
            _, drawing = sheet_chart(type="gantt", title="Plan", labels=["Design", "Build"], start=["2027-01-13", "2027-02-01"], end=["2027-01-29", "2027-03-10"])
            self.assertTrue(drawing.series[1].spPr.ln.noFill)
            self.assertEqual((drawing.y_axis.majorUnit, drawing.y_axis.crosses, drawing.x_axis.tickLblPos, drawing.legend), (7, "max", "low", None))

    def test_what_is_approved_shows_plain_numbers_and_says_how_many_rows_it_leaves_out(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            toolset.office.update_excel("long.xlsx", chart=dict(type="bar", title="Hours", labels=[f"Task {n}" for n in range(20)], values=[n + 0.5 if n == 3 else n for n in range(20)]))
            shown = approval.calls[0][1]
            self.assertIn("| Task 2 | 2 |", shown)
            self.assertIn("| Task 3 | 3.5 |", shown)
            self.assertNotIn("Task 14", shown)
            self.assertIn("... (+6 more rows)", shown)

class SlideChartTests(unittest.TestCase):
    def test_the_text_over_a_chart_has_the_room_its_bullets_need_and_long_text_goes_beside_it(self):
        with sandbox(approval=RecordingApproval(default=True)):
            deck, shapes = slide_charts([{"title": "t", "bullets": ["one"] * n, "chart": QUOTE} for n in (1, 3, 5)])
            texts = [next(s for s in slide.shapes if s.has_text_frame and "one" in s.text_frame.text) for slide in deck.slides]
            self.assertLess(texts[0].height, texts[1].height)                               # three bullets get more than one
            for body, drawn in zip(texts[:2], shapes[:2]):
                self.assertLessEqual(body.top + body.height, drawn.top)                     # the text above, the chart under it
            self.assertLessEqual(texts[2].left + texts[2].width, shapes[2].left)            # five bullets: the text left, the chart right
            self.assertEqual(texts[2].top, shapes[2].top)
            for drawn in shapes:
                self.assertLessEqual(drawn.top + drawn.height, deck.slide_height)
                self.assertLessEqual(drawn.left + drawn.width, deck.slide_width)

    def test_the_chart_keeps_its_own_title_unless_the_slide_says_the_same(self):
        with sandbox(approval=RecordingApproval(default=True)):
            _, shapes = slide_charts([{"title": "Third quarter", "chart": QUOTE}, {"title": "QUOTE BY LINE ITEM", "chart": QUOTE},
                                      {"title": "No title", "chart": dict(QUOTE, title="")}])
            self.assertEqual([s.chart.has_title for s in shapes], [True, False, False])
            self.assertEqual(shapes[0].chart.chart_title.text_frame.text, "Quote by line item")

    def test_a_slide_with_no_title_gives_the_titles_room_to_the_chart(self):
        with sandbox(approval=RecordingApproval(default=True)):
            deck, shapes = slide_charts([{"chart": QUOTE}, {"title": "Titled", "chart": QUOTE}])
            self.assertIsNone(deck.slides[0].shapes.title)                                  # no empty "Click to add title"
            self.assertIsNotNone(deck.slides[1].shapes.title)
            self.assertLess(shapes[0].top, shapes[1].top)
            self.assertEqual(shapes[0].top + shapes[0].height, shapes[1].top + shapes[1].height)

    def test_bars_have_their_labels_at_the_edge_and_the_numbers_under_them(self):
        from pptx.enum.chart import XL_TICK_LABEL_POSITION as POSITION
        from pptx.util import Pt
        with sandbox(approval=RecordingApproval(default=True)):
            _, shapes = slide_charts([{"title": "t", "chart": dict(type="bar", labels=["a", "b", "c"], values=[12, -8, 3.5], unit="%")},
                                      {"title": "t", "chart": dict(type="column", labels=["a", "b", "c"], values=[12, 8, 3])},
                                      {"title": "t", "chart": dict(type="bar", labels=[f"Site {n}" for n in range(32)], values=list(range(32)))},
                                      {"title": "t", "chart": dict(type="stacked", labels=[f"Site {n}" for n in range(12)], series=[{"name": "A", "values": [1] * 12}, {"name": "B", "values": [2] * 12}])}])
            bar, column, many, dozen = (s.chart for s in shapes)
            self.assertEqual((bar.category_axis.tick_label_position, column.category_axis.tick_label_position), (POSITION.LOW, POSITION.LOW))
            self.assertEqual(bar.value_axis._element.find(C + "crosses").get("val"), "max")       # the value axis at the last label, which is the bottom
            self.assertEqual(column.value_axis._element.find(C + "crosses").get("val"), "autoZero")
            self.assertEqual(bar._chartSpace.xpath("//c:ser/c:val//c:formatCode")[0].text, '#,##0.0"%"')   # 3.5% is not 4%
            self.assertEqual((many.font.size, dozen.font.size), (Pt(9), Pt(14)))            # a long list in smaller letters

    def test_a_scatter_chart_has_its_unit_and_a_filled_circle_for_each_series(self):
        from pptx.enum.chart import XL_MARKER_STYLE
        from pptx.enum.dml import MSO_THEME_COLOR
        with sandbox(approval=RecordingApproval(default=True)):
            _, (shape,) = slide_charts([{"title": "t", "chart": dict(type="scatter", unit="$", series=[{"name": "A", "values": [[1, 2], [2, 3], [2, 5]]}, {"name": "B", "values": [[1, 1], [4, 4]]}])}])
            one, two = shape.chart.plots[0].series
            self.assertEqual(shape.chart._chartSpace.xpath("//c:ser/c:yVal//c:formatCode")[0].text, '"$"#,##0')
            self.assertEqual((one.marker.style, two.marker.style), (XL_MARKER_STYLE.CIRCLE, XL_MARKER_STYLE.CIRCLE))
            self.assertEqual((one.marker.format.fill.fore_color.theme_color, two.marker.format.fill.fore_color.theme_color), (MSO_THEME_COLOR.ACCENT_1, MSO_THEME_COLOR.ACCENT_2))
            outline = toolset.files.read_file("deck.pptx")
            self.assertIn("(chart):\n    scatter chart\n    A: (1, 2), (2, 3), (2, 5)\n    B: (1, 1), (4, 4)", outline)   # every point, with its x

    def test_a_chart_reads_back_with_its_kind(self):
        with sandbox(approval=RecordingApproval(default=True)):
            slides_in = [{"title": "t", "chart": dict(QUOTE, type=kind, title="Own title")} for kind in ("bar", "column", "pie", "line")] + \
                        [{"title": "t", "chart": dict(type="stacked", labels=["a"], series=[{"name": "A", "values": [1]}, {"name": "B", "values": [2]}])},
                         {"title": "t", "chart": dict(type="gantt", labels=["Design"], start=["2027-01-11"], end=["2027-01-29"])}]
            _, shapes = slide_charts(slides_in)
            heads = [toolset.slides._pptx_chart_lines(s.chart)[0] for s in shapes]
            self.assertEqual(heads, ["bar chart: Own title", "column chart: Own title", "pie chart: Own title", "line chart: Own title", "stacked bar chart", "gantt chart"])
            self.assertEqual(toolset.slides._pptx_chart_lines(shapes[-1].chart)[1:], [" | Start | End", "Design | 2027-01-11 | 2027-01-29"])

    def test_a_pie_on_a_slide_folds_its_smallest_parts(self):
        with sandbox(approval=RecordingApproval(default=True)):
            _, (shape,) = slide_charts([{"title": "t", "chart": dict(type="pie", labels=[f"P{n}" for n in range(12)] + ["Gap"], values=[30, 22, 15, 9, 7, 5, 4, 3, 2, 1, 1, 1, None])}])
            labels = list(shape.chart.plots[0].categories)
            self.assertEqual((len(labels), labels[-1]), (toolset.charts.MAX_CHART_PARTS, "Other (5)"))


WALK = dict(type="waterfall", title="Budget walk", unit="$", labels=["Approved", "Change order", "Savings"], values=[120000, 30000, -45000])
CROSSING = dict(type="waterfall", title="Cash", labels=["Opening", "Payroll", "Supplier", "Grant", "Tax"], values=[40, -65, -30, 120, -85.5])
PLANS = [{"name": "Actual", "values": [10, 14, 18, 16, 22, 25]}, {"name": "Plan", "values": [12, 13, 17, 19, 21, 24]},
         {"name": "Stretch", "values": [15, 16, 20, 22, 24, 28]}, {"name": "Floor", "values": [8, 9, None, 12, 14, 16]}]
STATUS = dict(type="stacked100", title="Status", unit="$", labels=["North", "South", "Nothing yet"],
              series=[{"name": "Done", "values": [12, 30, 0]}, {"name": "In progress", "values": [6, 10, 0]}, {"name": "Late", "values": [2, 0, 0]}])
TWELVE = dict(type="donut", title="Parts", labels=[f"P{n}" for n in range(12)], values=[30, 22, 15, 9, 7, 5, 4, 3, 2, 1, 1, 1])
WINDOW = [color.lstrip("#").upper() for color in toolset.charts.CHART_COLORS]


def bar_tops(table):
    """Where each bar of a waterfall's table is drawn, as stacked columns draw it: (its lowest point, its highest).
    What is above zero piles upward from zero and what is below zero downward, the Base first and unseen."""
    out = []
    for row in table[1:]:
        base, parts = row[1] or 0, [v for v in row[2:] if v is not None]
        up, down = sum(v for v in parts if v > 0), sum(v for v in parts if v < 0)
        out.append(((base if base < 0 and down else 0) + down if down else max(base, 0), (base if base > 0 and up else 0) + up if up else min(base, 0)))
    return out


def sheet_xml():
    """The chart of the workbook sheet_chart wrote last, as the file holds it (the library reads less back than it writes)."""
    with zipfile.ZipFile(sorted((n for n in os.listdir(".") if n.endswith(".xlsx")), key=lambda n: (len(n), n))[-1]) as z:
        return z.read("xl/charts/chart1.xml").decode()


class NewKindTableTests(unittest.TestCase):
    def test_a_waterfall_is_written_as_where_each_bar_starts_and_how_far_it_goes(self):
        self.assertEqual(toolset.files._chart_table(spec(**WALK)),
                         [["", "Base", "Increase", "Decrease", "Total"], ["Approved", None, None, None, 120000], ["Change order", 120000, 30000, None, None],
                          ["Savings", 105000, None, 45000, None], ["Total", None, None, None, 105000]])
        self.assertEqual(toolset.files._chart_table(spec(**WALK))[-1][0], toolset.charts.WATERFALL_TOTAL)

    def test_a_waterfall_bar_that_crosses_zero_is_split_and_one_below_zero_hangs_from_its_base(self):
        table = toolset.files._chart_table(spec(**CROSSING))
        self.assertEqual(table[0], ["", "Base", "Increase", "Decrease", "Total", "Increase below zero", "Decrease below zero"])
        self.assertEqual(table[2], ["Payroll", None, None, 40, None, None, -25])           # from 40 down to -25: no base, a part on each side of zero
        self.assertEqual(table[3], ["Supplier", -25, None, -30, None, None, None])         # from -25 down to -55: all of it below zero
        self.assertEqual(table[4], ["Grant", None, 65, None, None, -55, None])             # from -55 up to 65
        self.assertEqual(table[5], ["Tax", None, None, 65, None, None, -20.5])
        self.assertEqual(table[6], ["Total", None, None, None, -20.5, None, None])
        self.assertEqual(bar_tops(table), [(0, 40), (-25, 40), (-55, -25), (-55, 65), (-20.5, 65), (-20.5, 0)])   # each bar starts where the one before ended
        below = toolset.files._chart_table(spec(type="waterfall", title="t", labels=["Start", "Up", "Up again"], values=[-50, 20, 100]))
        self.assertEqual(below[0][5:], ["Increase below zero"])                            # only the column a bar needs
        self.assertEqual(bar_tops(below), [(-50, 0), (-50, -30), (-30, 70), (0, 70)])

    def test_a_waterfall_adds_up_cents_without_a_tail_of_digits_and_reads_a_gap_as_no_change(self):
        table = toolset.files._chart_table(spec(type="waterfall", title="t", labels=["a", "b", "c", "d"], values=[0.1, 0.2, None, -0.3]))
        self.assertEqual([row[1:] for row in table[1:]], [[None, None, None, 0.1], [0.1, 0.2, None, None], [0.3, 0, None, None], [None, None, 0.3, None], [None, None, None, 0]])

    def test_a_donut_folds_its_smallest_parts_as_a_pie_does(self):
        table = toolset.files._chart_table(spec(**TWELVE))
        self.assertEqual((len(table) - 1, table[-1]), (toolset.charts.MAX_CHART_PARTS, ["Other (5)", 8]))
        self.assertEqual(table, toolset.files._chart_table(spec(**dict(TWELVE, type="pie"))))

    def test_an_area_given_its_first_and_last_label_keeps_them(self):
        ends = spec(type="area", title="Year", labels=["Jan", "Dec"], values=[1, 4, 2, 6, 3])
        self.assertEqual([row[0] for row in toolset.files._chart_table(ends)[1:]], ["Jan", "", "", "", "Dec"])
        with sandbox(approval=RecordingApproval(default=True)):
            sheet_chart(type="area", title="Year", labels=["Jan", "Dec"], values=[1, 4, 2, 6, 3])
            self.assertIn('<tickLblSkip val="1"/></catAx>', sheet_xml())                    # so the last label is not skipped
            _, (shape,) = slide_charts([{"title": "Year", "chart": dict(type="area", labels=["Jan", "Dec"], values=[1, 4, 2, 6, 3])}])
            self.assertEqual(shape.chart.category_axis._element.find(C + "tickLblSkip").get("val"), "1")


class NewKindExcelTests(unittest.TestCase):
    def test_columns_of_several_series_stand_side_by_side_with_a_legend(self):
        from openpyxl.chart import BarChart
        with sandbox(approval=RecordingApproval(default=True)):
            ws, drawing = sheet_chart(type="column", title="Hours", labels=MONTHS, unit="hrs", series=[dict(s, values=[v or 0 for v in s["values"]]) for s in PLANS])
            self.assertIsInstance(drawing, BarChart)
            self.assertEqual((drawing.type, drawing.grouping, drawing.legend.position), ("col", "clustered", "b"))
            self.assertEqual([one.spPr.solidFill.srgbClr for one in drawing.series], WINDOW[:4])
            self.assertEqual([c.value for c in ws[2]], [None, "Actual", "Plan", "Stretch", "Floor"])

    def test_stacked_columns_pile_up_to_eight_parts(self):
        with sandbox(approval=RecordingApproval(default=True)):
            _, drawing = sheet_chart(type="stacked_column", title="Spend", labels=MONTHS, series=[{"name": f"Part {n}", "values": [n] * 6} for n in range(1, 9)])
            self.assertEqual((drawing.type, drawing.grouping, drawing.overlap, drawing.legend.position), ("col", "stacked", 100, "b"))
            self.assertEqual([one.spPr.solidFill.srgbClr for one in drawing.series], WINDOW)
            self.assertIsNone(drawing.y_axis.crosses)                                       # columns stand on their axis
            self.assertEqual(drawing.anchor.ext.height, int(8.5 * 360000))

    def test_percent_stacked_bars_keep_the_numbers_in_the_sheet_and_run_from_0_to_100_percent(self):
        with sandbox(approval=RecordingApproval(default=True)):
            ws, drawing = sheet_chart(**STATUS)
            self.assertEqual((drawing.type, drawing.grouping, drawing.overlap), ("bar", "percentStacked", 100))
            self.assertEqual((drawing.y_axis.scaling.min, drawing.y_axis.scaling.max, drawing.y_axis.numFmt.formatCode, drawing.y_axis.crosses), (0, 1, "0%", "max"))
            self.assertEqual([c.value for c in ws[3]], ["North", 12, 6, 2])                 # what was sent, not percents
            self.assertEqual(ws["B3"].number_format, '"$"#,##0')
            self.assertEqual([c.value for c in ws[5]], ["Nothing yet", 0, 0, 0])            # a row that adds up to nothing is written and draws no bar
            self.assertGreaterEqual(ws.column_dimensions["C"].width, len("In progress") + 2)   # a series' name is read whole

    def test_a_waterfall_is_stacked_columns_on_a_base_that_is_not_seen(self):
        with sandbox(approval=RecordingApproval(default=True)):
            ws, drawing = sheet_chart(**CROSSING)
            self.assertEqual((drawing.type, drawing.grouping, drawing.overlap), ("col", "stacked", 100))
            self.assertEqual([[c.value or "" if c.row == 2 else c.value for c in row] for row in ws.iter_rows(min_row=2, max_row=8)], toolset.files._chart_table(spec(**CROSSING)))
            base, *seen = drawing.series
            self.assertTrue(base.spPr.noFill and base.spPr.ln.noFill)
            self.assertEqual([one.spPr.solidFill.srgbClr for one in seen], [WINDOW[2], WINDOW[1], WINDOW[0], WINDOW[2], WINDOW[1]])   # a rise, a cut, an amount; below zero as above
            self.assertEqual(drawing.legend.position, "b")
            self.assertEqual([(entry.idx, entry.delete) for entry in drawing.legend.legendEntry], [(0, True), (4, True), (5, True)])   # the legend: Increase, Decrease, Total
            self.assertEqual(drawing.x_axis.tickLblPos, "low")                              # the labels under the plot, not across the bars below zero
            _, drawing = sheet_chart(**WALK)
            self.assertEqual((len(drawing.series), [entry.idx for entry in drawing.legend.legendEntry]), (4, [0]))

    def test_an_area_is_filled_in_the_windows_colors_and_several_pile_up(self):
        from openpyxl.chart import AreaChart, BarChart
        with sandbox(approval=RecordingApproval(default=True)):
            _, drawing = sheet_chart(type="area", title="Spend", labels=MONTHS, values=[10, 25, 45, 70, 82, 100])
            self.assertIsInstance(drawing, AreaChart)
            self.assertEqual((drawing.grouping, drawing.legend), ("standard", None))
            self.assertIn('<crossBetween val="midCat"/></valAx>', sheet_xml())              # from the first label to the last, with no margin
            self.assertEqual(drawing.series[0].spPr.solidFill.srgbClr, WINDOW[0])
            _, drawing = sheet_chart(type="area", title="Issues", labels=MONTHS, series=[{"name": name, "values": [1, 2, 3, 4, 5, 6]} for name in ("Low", "Medium", "High")])
            self.assertEqual((drawing.grouping, drawing.legend.position), ("stacked", "b"))
            self.assertEqual([one.spPr.solidFill.srgbClr for one in drawing.series], WINDOW[:3])
            _, drawing = sheet_chart(type="area", title="One month", labels=["Jan"], values=[42])
            self.assertIsInstance(drawing, BarChart)                                        # an area of one point has no width: it is the one column
            self.assertEqual(drawing.type, "col")

    def test_a_combo_is_columns_and_lines_on_one_pair_of_axes(self):
        with sandbox(approval=RecordingApproval(default=True)):
            sheet_chart(type="combo", title="Hours", labels=MONTHS, unit="hrs", series=PLANS)
            xml = sheet_xml()
            self.assertEqual((xml.count("<barChart>"), xml.count("<lineChart>"), xml.count("<valAx>"), xml.count("<catAx>")), (1, 1, 1, 1))   # one scale: no second axis
            columns, lines = xml.split("<lineChart>")[0], xml.split("<lineChart>")[1].split("</lineChart>")[0]
            self.assertEqual((columns.count("<ser>"), lines.count("<ser>")), (1, 3))        # the first series as columns, the rest as lines
            self.assertEqual(xml.split("<barChart>")[1].split("</barChart>")[0].count("<axId"), lines.count("<axId"))
            self.assertEqual(sorted(set(part.split('"')[1] for part in xml.split("<axId val=")[1:])), ["10", "100"])
            self.assertIn(f'srgbClr val="{WINDOW[0]}"', columns)
            for n in (1, 2, 3):
                self.assertIn(f'w="28575"><a:solidFill><a:srgbClr val="{WINDOW[n]}"', lines)
            self.assertIn('<legendPos val="b"', xml)
            self.assertIn("'Chart data'!E2<", lines)                                                # the fourth series is drawn too

    def test_a_donut_is_a_ring_with_a_color_and_a_percent_for_each_part(self):
        from openpyxl.chart import DoughnutChart
        with sandbox(approval=RecordingApproval(default=True)):
            ws, drawing = sheet_chart(**TWELVE)
            self.assertIsInstance(drawing, DoughnutChart)
            parts = drawing.series[0].dPt
            self.assertEqual([part.spPr.solidFill.srgbClr for part in parts], WINDOW)       # eight parts, the last the smallest added up
            self.assertEqual(ws["A10"].value, "Other (5)")
            self.assertEqual((drawing.dataLabels.showPercent, drawing.dataLabels.showVal, drawing.legend.position), (True, False, "b"))
            self.assertGreaterEqual(drawing.holeSize, 40)

    def test_what_is_approved_for_a_waterfall_shows_the_columns_the_sheet_gets(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            toolset.office.update_excel("walk.xlsx", chart=WALK)
            shown = approval.calls[0][1]
            self.assertIn("Chart to add: waterfall", shown)
            self.assertIn("|  | Base | Increase | Decrease | Total |", shown)
            self.assertIn("| Savings | 105000 |  | 45000 |  |", shown)
            self.assertIn("| Total |  |  |  | 105000 |", shown)


TRACKER_HEAD = ["ID", "Task", "Owner", "Status", "Start", "ECD", "Percent", "Notes"]
EVERY_KIND = (
    QUOTE, dict(type="stacked", title="By phase", labels=MONTHS, series=PLANS[:3]), STATUS,
    dict(type="pie", title="Where it goes", labels=["Cable", "Labor"], values=[3, 1]), TWELVE,
    dict(type="column", title="Count", labels=MONTHS, values=[1, 2, 3, 4, 5, 6]), dict(type="column", title="Hours", labels=MONTHS, series=PLANS),
    dict(type="stacked_column", title="Spend", labels=MONTHS, series=PLANS[:2]), WALK, CROSSING,
    dict(type="line", title="Burn-down", labels=MONTHS, series=PLANS[:2]), dict(type="area", title="Spent", labels=MONTHS, values=[1, 2, 3, 4, 5, 6]),
    dict(type="combo", title="Against plan", labels=MONTHS, series=PLANS), dict(type="spark", title="Weekly", values=[3, 5, 4, 8]),
    dict(type="scatter", title="Runs", series=[{"name": "A", "values": [[1, 2], [2, 3], [2, 5]]}, {"name": "B", "values": [[1, 1], [4, 4]]}]),
    dict(type="scatter", title="One x", series=[{"name": "A", "values": [[1, 2], [2, 3]]}, {"name": "B", "values": [[1, 1], [4, 4]]}]),
    dict(type="gantt", title="Plan", labels=["Design", "Build"], start=["2027-01-13", "2027-02-01"], end=["2027-01-29", "2027-03-10"]),
)


def tracker(name, columns=8, rows=30):
    """A workbook whose sheet "Tracker" has a header row and rows of tasks; inside a sandbox."""
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.title = "Tracker"
    wb.active.append((TRACKER_HEAD * 8)[:columns])
    for n in range(rows):
        wb.active.append([n + 1, f"Task {n + 1}"] + ["x"] * (columns - 2))
    wb.save(name)


def references(drawing):
    """Every range a chart draws from, as the workbook keeps it."""
    out = []
    for part in getattr(drawing, "_charts", None) or [drawing]:
        for one in part.series:
            for held in (one.tx, one.cat, one.val, one.xVal, one.yVal):
                out += [ref.f for ref in (getattr(held, "strRef", None), getattr(held, "numRef", None)) if ref is not None]
    return out


def cells(wb, ref):
    """The values of the cells a chart's range names."""
    sheet, _, area = ref.rpartition("!")
    found = wb[sheet.strip("'")][area.replace("$", "")]
    return [c.value for row in found for c in row] if isinstance(found, tuple) else [found.value]


class ChartDataSheetTests(unittest.TestCase):
    """A chart's numbers go on a sheet of their own. On the sheet asked for, a table of them under the rows was in the
    way of every row added later, and of the sheet's filters and totals."""

    def test_a_chart_on_a_tracker_writes_no_cell_there_and_sits_beside_its_rows(self):
        import openpyxl
        with sandbox(approval=RecordingApproval(default=True)):
            tracker("t.xlsx")
            said = toolset.office.update_excel("t.xlsx", chart=QUOTE)
            self.assertIn('chart added: numbers on the sheet "Chart data" at A2:B6, chart on "Tracker" at J2)', said)
            wb = openpyxl.load_workbook("t.xlsx")
            self.assertEqual(wb.sheetnames, ["Tracker", "Chart data"])                     # the new sheet is the last, and the tracker still opens first
            self.assertEqual(wb.active.title, "Tracker")
            self.assertEqual((wb["Tracker"].max_row, wb["Tracker"].max_column), (31, 8))   # the tracker holds what it held
            self.assertEqual([[c.value for c in row] for row in wb["Chart data"].iter_rows()],
                             [["Quote by line item", None], [None, "Quote by line item"], ["Cable", 21400], ["Labor", 17250], ["Testing", 4600], ["Travel", 2300]])
            self.assertTrue(wb["Chart data"]["A1"].font.bold)
            self.assertEqual(wb["Chart data"]._charts, [])
            toolset.office.update_excel("t.xlsx", append_rows=[[31, "A row added later"]])
            wb = openpyxl.load_workbook("t.xlsx")
            self.assertEqual(wb["Tracker"]["B32"].value, "A row added later")              # straight under the table, not under a chart's numbers
            self.assertEqual(len(wb["Tracker"]._charts), 1)

    def test_every_kind_draws_from_the_chart_data_sheet_and_from_cells_that_hold_its_numbers(self):
        import openpyxl
        with sandbox(approval=RecordingApproval(default=True)):
            tracker("all.xlsx")
            for fields in EVERY_KIND:
                self.assertTrue(toolset.office.update_excel("all.xlsx", chart=fields).startswith("Success"), fields["title"])
            wb = openpyxl.load_workbook("all.xlsx")
            data, drawings = wb["Chart data"], wb["Tracker"]._charts
            self.assertEqual(len(drawings), len(EVERY_KIND))
            self.assertEqual((wb["Tracker"].max_row, wb["Tracker"].max_column), (31, 8))
            headings = [c.row for c in data["A"] if c.font.bold]
            self.assertEqual([data.cell(row=r, column=1).value for r in headings], [fields["title"] for fields in EVERY_KIND])   # each chart's numbers under its title
            for r in headings[1:]:
                self.assertFalse(any(c.value is not None for c in data[r - 1]), r)         # a blank row between two charts' numbers
            for fields, drawing, top in zip(EVERY_KIND, drawings, headings):
                table = toolset.files._chart_table(spec(**fields))
                refs = references(drawing)
                self.assertTrue(refs and all(ref.startswith("'Chart data'!") for ref in refs), (fields["title"], refs))
                for ref in refs:
                    rows = [int(n) for n in ref.split("!")[1].replace("$", " ").replace(":", " ").split() if n.isdigit()] or [int("".join(ch for ch in ref.split("!")[1] if ch.isdigit()))]
                    self.assertTrue(top < min(rows) and max(rows) <= top + len(table), (fields["title"], ref, top))   # inside its own table
                    self.assertTrue(any(v is not None for v in cells(wb, ref)), (fields["title"], ref))
                if fields["type"] != "gantt":
                    drawn = len(table[0]) // 2 if fields["title"] == "Runs" else 1 if fields["type"] in ("pie", "donut") else len(table[0]) - 1
                    self.assertEqual(sum(len(part.series) for part in (getattr(drawing, "_charts", None) or [drawing])), drawn, fields["title"])
            with zipfile.ZipFile("all.xlsx") as z:
                xml = "".join(z.read(n).decode() for n in z.namelist() if n.startswith("xl/charts/chart"))
            self.assertIn("<f>'Chart data'!$A$3:$A$6</f>", xml)                             # quoted in the file itself: the name has a space
            self.assertNotIn("<f>Chart data!", xml)
            self.assertNotIn("Tracker'!", xml)

    def test_a_gantt_chart_keeps_real_dates_and_a_days_formula_that_names_its_own_rows(self):
        import openpyxl
        plan = EVERY_KIND[-1]
        with sandbox(approval=RecordingApproval(default=True)):
            tracker("g.xlsx")
            toolset.office.update_excel("g.xlsx", chart=QUOTE)
            said = toolset.office.update_excel("g.xlsx", chart=plan)
            self.assertIn('numbers on the sheet "Chart data" at A9:D11', said)
            wb = openpyxl.load_workbook("g.xlsx")
            data = wb["Chart data"]
            self.assertEqual([c.value for c in data[8]][:1] + [c.value for c in data[9]], ["Plan", "Step", "Start", "Days", "End"])
            self.assertEqual([c.value for c in data[10]], ["Design", datetime.datetime(2027, 1, 13), "=D10-B10+1", datetime.datetime(2027, 1, 29)])
            self.assertEqual([c.value for c in data[11]], ["Build", datetime.datetime(2027, 2, 1), "=D11-B11+1", datetime.datetime(2027, 3, 10)])
            self.assertEqual(references(wb["Tracker"]._charts[1]), ["'Chart data'!B9", "'Chart data'!$A$10:$A$11", "'Chart data'!$B$10:$B$11",
                                                                    "'Chart data'!C9", "'Chart data'!$A$10:$A$11", "'Chart data'!$C$10:$C$11"])
            self.assertGreaterEqual(data.column_dimensions["B"].width, 13)

    def test_a_chart_on_an_empty_sheet_is_at_its_top_left(self):
        import openpyxl
        with sandbox(approval=RecordingApproval(default=True)):
            said = toolset.office.update_excel("new.xlsx", chart=QUOTE)
            self.assertIn('numbers on the sheet "Chart data" at A2:B6, chart on "Sheet" at A1)', said)
            tracker("t.xlsx")
            said = toolset.office.update_excel("t.xlsx", sheet_name="Charts", chart=QUOTE)
            self.assertIn('chart on "Charts" at A1)', said)
            wb = openpyxl.load_workbook("t.xlsx")
            self.assertEqual(wb.sheetnames, ["Tracker", "Charts", "Chart data"])
            self.assertFalse(any(c.value is not None for row in wb["Charts"].iter_rows() for c in row))

    def test_charts_stack_down_beside_the_rows_and_never_lie_on_a_cell_or_on_each_other(self):
        import openpyxl
        from openpyxl.chart import BarChart, LineChart, Reference
        with sandbox(approval=RecordingApproval(default=True)):
            tracker("two.xlsx")
            wb = openpyxl.load_workbook("two.xlsx")
            for kind, at in ((BarChart, "J2"), (LineChart, "A34")):                         # the user's own two charts
                own = kind()
                own.add_data(Reference(wb.active, min_col=1, min_row=1, max_row=31), titles_from_data=True)
                wb.active.add_chart(own, at)
            wb.save("two.xlsx")
            for fields in (QUOTE, EVERY_KIND[-1], WALK):
                toolset.office.update_excel("two.xlsx", chart=fields)
            sheet = openpyxl.load_workbook("two.xlsx")["Tracker"]
            boxes = toolset.files._xl_drawing_boxes(sheet)
            self.assertEqual(len(boxes), 5)
            for box in boxes[2:]:
                self.assertTrue(box[1] > 8 or box[0] > 31, box)                             # right of the last column, or under the last row
            for n, one in enumerate(boxes):
                for other in boxes[n + 1:]:
                    self.assertFalse(one[0] <= other[2] and other[0] <= one[2] and one[1] <= other[3] and other[1] <= one[3], (one, other))
            self.assertEqual([box[1] for box in boxes[2:]], [10, 10, 10])                    # down the side of the table, in the order they were added

    def test_a_sheet_too_wide_to_show_a_chart_beside_it_gets_the_chart_under_its_rows_and_says_so(self):
        import openpyxl
        with sandbox(approval=RecordingApproval(default=True)):
            tracker("wide.xlsx", columns=40, rows=5)
            said = toolset.office.update_excel("wide.xlsx", chart=QUOTE)
            self.assertIn('chart on "Tracker" at A8, under the sheet\'s rows)', said)
            self.assertIn("rows appended later run behind it; sheet_name gives a chart a sheet of its own", said)
            self.assertEqual(openpyxl.load_workbook("wide.xlsx")["Tracker"].max_row, 6)
            tracker("narrow.xlsx")
            self.assertNotIn("appended later", toolset.office.update_excel("narrow.xlsx", chart=QUOTE))

    def test_a_chart_data_sheet_of_the_users_own_is_left_alone(self):
        import openpyxl
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            wb = openpyxl.Workbook()
            wb.active.append(["Task", "ECD"])
            own = wb.create_sheet("chart data")                                             # Excel reads a sheet's name without regard to case
            for row in (["Month", "Spend"], ["Jan", 5], ["Feb", 7]):
                own.append(row)
            wb.save("own.xlsx")
            said = toolset.office.update_excel("own.xlsx", sheet_name="Sheet", chart=QUOTE)   # two sheets of the user's own: which one must be said
            self.assertIn('numbers on the sheet "Chart data 2" at A2:B6, chart on "Sheet" at D2)', said)
            self.assertIn('Its numbers go on the sheet "Chart data 2", which is new:', approval.calls[0][1])
            said = toolset.office.update_excel("own.xlsx", sheet_name="Sheet", chart=WALK)
            self.assertIn('numbers on the sheet "Chart data 2" at A9:E13', said)             # its own sheet is used again
            self.assertIn('Its numbers go on the sheet "Chart data 2", under the numbers of the charts already there:', approval.calls[1][1])
            wb = openpyxl.load_workbook("own.xlsx")
            self.assertEqual(wb.sheetnames, ["Sheet", "chart data", "Chart data 2"])
            self.assertEqual([[c.value for c in row] for row in wb["chart data"].iter_rows()], [["Month", "Spend"], ["Jan", 5], ["Feb", 7]])

    def test_the_same_title_twice_is_two_charts_each_with_its_own_numbers(self):
        import openpyxl
        with sandbox(approval=RecordingApproval(default=True)):
            tracker("t.xlsx")
            toolset.office.update_excel("t.xlsx", chart=QUOTE)
            said = toolset.office.update_excel("t.xlsx", chart=dict(QUOTE, values=[1, 2, 3, 4]))
            self.assertIn('numbers on the sheet "Chart data" at A9:B13, chart on "Tracker" at J20)', said)
            wb = openpyxl.load_workbook("t.xlsx")
            self.assertEqual([c.value for c in wb["Chart data"]["B"]][2:6] + [c.value for c in wb["Chart data"]["B"]][9:13], [21400, 17250, 4600, 2300, 1, 2, 3, 4])   # the first chart's numbers are not written over
            self.assertEqual([references(c)[-1] for c in wb["Tracker"]._charts], ["'Chart data'!$B$3:$B$6", "'Chart data'!$B$10:$B$13"])

    def test_a_chart_beside_a_table_that_ends_with_a_banner_is_welcome_and_rows_under_it_are_not(self):
        import openpyxl
        with sandbox(approval=RecordingApproval(default=True)):
            wb = openpyxl.Workbook()
            for row in (["CUI"], ["Task", "ECD"], ["Survey", "1 Dec"], [], ["CUI"]):
                wb.active.append(row)
            wb.save("banner.xlsx")
            self.assertIn('chart on "Sheet" at D2)', toolset.office.update_excel("banner.xlsx", chart=QUOTE))
            self.assertEqual(openpyxl.load_workbook("banner.xlsx").active.max_row, 5)        # the banner is still the last row
            self.assertIn("ends with a footer row", toolset.office.update_excel("banner.xlsx", append_rows=[["x"]], chart=QUOTE))

    def test_what_is_approved_names_the_sheet_of_the_chart_and_the_sheet_of_its_numbers(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            tracker("t.xlsx")
            toolset.office.update_excel("t.xlsx", chart=QUOTE)
            toolset.office.update_excel("fresh.xlsx", sheet_name="Costs", chart=QUOTE)
            self.assertIn('Chart to add: bar, "Quote by line item", on the sheet "Tracker", clear of its rows. No cell of that sheet changes for it.', approval.calls[0][1])
            self.assertIn('Its numbers go on the sheet "Chart data", which is new:\n  |  | Quote by line item |\n  | Cable | 21400 |', approval.calls[0][1])
            self.assertIn('on the sheet "Costs"', approval.calls[1][1])
            toolset.office.update_excel("same.xlsx", sheet_name="Chart data", chart=QUOTE)   # the sheet asked for is the sheet of the numbers
            self.assertNotIn("No cell of that sheet changes", approval.calls[2][1])
            self.assertNotIn("under the sheet's rows", approval.calls[0][1])
            self.assertIn("written on a sheet of their own named Chart data", next(t["function"] for t in toolset.registry.TOOLS if t["function"]["name"] == "update_excel")["parameters"]["properties"]["chart"]["description"])


class NewKindSlideTests(unittest.TestCase):
    def test_each_new_kind_is_one_of_powerpoints_own_charts(self):
        from pptx.enum.chart import XL_CHART_TYPE as XL, XL_LEGEND_POSITION
        several = [{"name": name, "values": [1, 2, 3, 4, 5, 6]} for name in ("Low", "Medium", "High")]
        with sandbox(approval=RecordingApproval(default=True)):
            _, shapes = slide_charts([{"title": "t", "chart": chart} for chart in (
                dict(type="column", labels=MONTHS, series=several), dict(type="stacked_column", labels=MONTHS, series=several), STATUS,
                dict(type="area", labels=MONTHS, values=[1, 2, 3, 4, 5, 6], unit="$"), dict(type="area", labels=MONTHS, series=several),
                dict(type="area", labels=["Jan"], values=[42]), TWELVE)])
            self.assertEqual([s.chart.chart_type for s in shapes],
                             [XL.COLUMN_CLUSTERED, XL.COLUMN_STACKED, XL.BAR_STACKED_100, XL.AREA, XL.AREA_STACKED, XL.COLUMN_CLUSTERED, XL.DOUGHNUT])
            self.assertEqual([s.chart.has_legend for s in shapes], [True, True, True, False, True, False, True])
            self.assertEqual({s.chart.legend.position for s in shapes if s.chart.has_legend}, {XL_LEGEND_POSITION.BOTTOM})
            heads = [toolset.slides._pptx_chart_lines(s.chart)[0] for s in shapes]
            self.assertEqual(heads, ["column chart", "stacked column chart", "100% stacked bar chart: Status", "area chart", "stacked area chart", "column chart", "donut chart: Parts"])

    def test_percent_stacked_bars_run_from_0_to_100_percent_with_the_first_label_at_the_top(self):
        with sandbox(approval=RecordingApproval(default=True)):
            _, (shape,) = slide_charts([{"title": "t", "chart": STATUS}])
            drawing = shape.chart
            self.assertEqual((drawing.value_axis.tick_labels.number_format, drawing.value_axis.tick_labels.number_format_is_linked), ("0%", False))
            self.assertEqual((drawing.value_axis.minimum_scale, drawing.value_axis.maximum_scale), (0, 1))
            self.assertTrue(drawing.category_axis.reverse_order)
            self.assertEqual(drawing.value_axis._element.find(C + "crosses").get("val"), "max")
            self.assertEqual(toolset.slides._pptx_chart_lines(drawing)[1:], [" | Done | In progress | Late", "North | 12 | 6 | 2", "South | 30 | 10 | 0", "Nothing yet | 0 | 0 | 0"])

    def test_an_area_has_its_unit_on_the_axis_and_runs_from_edge_to_edge(self):
        with sandbox(approval=RecordingApproval(default=True)):
            _, (shape,) = slide_charts([{"title": "t", "chart": dict(type="area", labels=MONTHS, values=[1, 2.5, 3, 4, 5, 6], unit="$")}])
            axis = shape.chart.value_axis
            self.assertEqual((axis.tick_labels.number_format, axis.tick_labels.number_format_is_linked), ('"$"#,##0.0', False))
            self.assertEqual(axis._element.find(C + "crossBetween").get("val"), "midCat")

    def test_a_waterfall_on_a_slide_hides_its_base_and_reads_back_as_it_was_asked_for(self):
        from pptx.enum.chart import XL_CHART_TYPE as XL
        from pptx.enum.dml import MSO_FILL, MSO_THEME_COLOR as THEME
        with sandbox(approval=RecordingApproval(default=True)):
            _, (shape, plain) = slide_charts([{"title": "t", "chart": CROSSING}, {"title": "t", "chart": WALK}])
            drawing = shape.chart
            self.assertEqual((drawing.chart_type, drawing.plots[0].overlap), (XL.COLUMN_STACKED, 100))
            base, *seen = drawing.plots[0].series
            self.assertEqual([one.name for one in drawing.plots[0].series], ["Base", "Increase", "Decrease", "Total", "Increase below zero", "Decrease below zero"])
            self.assertEqual(base.format.fill.type, MSO_FILL.BACKGROUND)
            self.assertEqual([one.format.fill.fore_color.theme_color for one in seen], [THEME.ACCENT_3, THEME.ACCENT_2, THEME.ACCENT_1, THEME.ACCENT_3, THEME.ACCENT_2])
            hidden = drawing._chartSpace.xpath("//c:legend/c:legendEntry[c:delete/@val='1']/c:idx/@val")
            self.assertEqual(hidden, ["0", "4", "5"])                                       # the legend: Increase, Decrease, Total
            self.assertEqual(drawing._chartSpace.xpath("name(//c:legend/*[1])"), "c:legendPos")   # in the order PowerPoint reads a legend
            self.assertEqual(toolset.slides._pptx_chart_lines(drawing),
                             ["waterfall chart: Cash", " | Value", "Opening | 40", "Payroll | -65", "Supplier | -30", "Grant | 120", "Tax | -85.5", "Total | -20.5"])
            self.assertEqual(toolset.slides._pptx_chart_lines(plain.chart)[2:], ["Approved | 120,000", "Change order | 30,000", "Savings | -45,000", "Total | 105,000"])
            self.assertEqual(plain.chart._chartSpace.xpath("//c:ser/c:val//c:formatCode")[0].text, '"$"#,##0')

    def test_a_combo_on_a_slide_is_columns_and_lines_on_one_pair_of_axes_and_the_deck_opens_again(self):
        from pptx import Presentation
        with sandbox(approval=RecordingApproval(default=True)):
            _, (shape, two) = slide_charts([{"title": "t", "chart": dict(type="combo", title="Hours", labels=MONTHS, unit="hrs", series=PLANS)},
                                            {"title": "t", "chart": dict(type="combo", labels=MONTHS, series=PLANS[:2])}])
            space = shape.chart._chartSpace
            self.assertEqual([el.tag.split("}")[1] for el in space.xpath("//c:plotArea/*")], ["barChart", "lineChart", "catAx", "valAx"])   # one scale: no second axis
            self.assertEqual((len(space.xpath("//c:barChart/c:ser")), len(space.xpath("//c:lineChart/c:ser"))), (1, 3))
            self.assertEqual(space.xpath("//c:barChart/c:axId/@val"), space.xpath("//c:lineChart/c:axId/@val"))
            self.assertEqual(space.xpath("//c:ser/c:idx/@val"), ["0", "1", "2", "3"])       # each series keeps its own color of the deck
            self.assertEqual(space.xpath("count(//c:lineChart/c:ser/c:invertIfNegative)"), 0)   # a column's, which a line does not have
            self.assertEqual([el.tag.split("}")[1] for el in space.xpath("//c:lineChart/*")][-4:], ["ser", "marker", "axId", "axId"])
            self.assertEqual(len(two.chart._chartSpace.xpath("//c:lineChart/c:ser")), 1)
            self.assertTrue(shape.chart.has_legend)
            again = next(s.chart for s in Presentation("deck.pptx").slides[0].shapes if s.has_chart)
            self.assertEqual(toolset.slides._pptx_chart_lines(again),
                             ["combo chart: Hours", " | Actual | Plan | Stretch | Floor", "Jan | 10 | 12 | 15 | 8", "Feb | 14 | 13 | 16 | 9", "Mar | 18 | 17 | 20 | ",
                              "Apr | 16 | 19 | 22 | 12", "May | 22 | 21 | 24 | 14", "Jun | 25 | 24 | 28 | 16"])

    def test_a_donut_on_a_slide_folds_its_smallest_parts_and_says_percents(self):
        with sandbox(approval=RecordingApproval(default=True)):
            _, (shape,) = slide_charts([{"title": "t", "chart": TWELVE}])
            plot = shape.chart.plots[0]
            labels = list(plot.categories)
            self.assertEqual((len(labels), labels[-1]), (toolset.charts.MAX_CHART_PARTS, "Other (5)"))
            self.assertEqual((plot.data_labels.show_percentage, plot.data_labels.show_value, plot.data_labels.number_format), (True, False, "0%"))
            self.assertEqual(len(plot.series), 1)

    def test_a_chart_with_no_type_is_told_every_kind_a_file_takes(self):
        said = toolset.files._office_chart({"labels": ["a"], "values": [1]}, "chart")[1]
        for kind in ("stacked100", "donut", "stacked_column", "waterfall", "area", "combo"):
            self.assertIn(kind, said)
            self.assertIn(kind, toolset.files._CHART_PARAM["description"])


if __name__ == "__main__":
    unittest.main()
