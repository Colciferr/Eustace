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
    """(the sheet, its one chart) after update_excel wrote the chart into a new workbook; inside a sandbox."""
    import openpyxl
    name = f"sheet{len(os.listdir('.'))}.xlsx"   # a new workbook each time
    said = toolset.office.update_excel(name, chart=fields)
    assert said.startswith("Success"), said
    ws = openpyxl.load_workbook(name).active
    return ws, ws._charts[0]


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
                self.assertEqual(openpyxl.load_workbook(f"u{n}.xlsx").active["B2"].value, 1.5)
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
            top = int(said.split("data in A")[1].split(":")[0])
            self.assertGreater(top, 6 + 15 * 360000 // toolset.files._XL_ROW_EMU, said)     # its numbers are not under the chart
            many = dict(type="gantt", title="Steps", labels=[f"Step {n}" for n in range(40)], start=["2027-01-04"] * 40, end=["2027-02-01"] * 40)
            toolset.office.update_excel("two.xlsx", chart=many)
            said = toolset.office.update_excel("two.xlsx", chart=QUOTE)
            self.assertGreater(int(said.split("data in A")[1].split(":")[0]), 24 * 360000 // toolset.files._XL_ROW_EMU, said)

    def test_a_scatter_chart_draws_every_point_in_filled_circles(self):
        with sandbox(approval=RecordingApproval(default=True)):
            ws, drawing = sheet_chart(type="scatter", title="Runs", unit="$", series=[{"name": "A", "values": [[1, 2], [2, 3], [2, 5.5]]}, {"name": "B", "values": [[1, 1], [4, 4]]}])
            self.assertEqual([[c.value for c in row] for row in ws.iter_rows(max_row=4)], [["A x", "A", "B x", "B"], [1, 2, 1, 1], [2, 3, 4, 4], [2, 5.5, None, None]])
            self.assertEqual([(one.xVal.numRef.f, one.yVal.numRef.f) for one in drawing.series],
                             [("'Sheet'!$A$2:$A$4", "'Sheet'!$B$2:$B$4"), ("'Sheet'!$C$2:$C$3", "'Sheet'!$D$2:$D$3")])
            self.assertEqual((ws["A2"].number_format, ws["B2"].number_format, ws["C2"].number_format), ("General", '"$"#,##0.0', "General"))   # the unit is the y's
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

    def test_a_chart_under_a_sheets_rows_says_where_rows_appended_later_will_go(self):
        with sandbox(approval=RecordingApproval(default=True)):
            alone = toolset.office.update_excel("new.xlsx", chart=QUOTE)
            self.assertNotIn("appended later", alone)
            under = toolset.office.update_excel("rows.xlsx", append_rows=[["Item", "Cost"], ["a", 1]], chart=QUOTE)
            self.assertIn("rows appended later go below them; sheet_name gives a chart a sheet of its own", under)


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


if __name__ == "__main__":
    unittest.main()
