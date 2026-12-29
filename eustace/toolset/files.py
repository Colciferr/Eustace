"""Tools for local files: listing, reading, and writing."""

import datetime
import importlib
import importlib.util
import io
import os
import re
import zipfile

import eustace.toolset.registry  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import security, toolset

# =====================================================================
# LOCAL FILE SYSTEM TOOLS (plaintext, Excel, PDF, Word, PowerPoint)
# =====================================================================

@toolset.registry.tool("Listing folder", path="Relative or absolute directory path to list (default is '.').")
def list_directory(path: str = ".") -> str:
    """List files and folders in a directory on the user's local PC. Defaults to current working directory '.'.
    Use it when the user asks what is in a folder, or to find a file they named."""
    try:
        target, err = security.paths._resolve_model_path(path)
        if err:
            return err
        if not os.path.exists(target):
            return f"Error: Path does not exist: {path}"
        if not os.path.isdir(target):
            return f"Error: Path is not a directory: {path}"
        if security.paths._is_sensitive_canon(target, reading=True):
            return f"Security Error: '{path}' is a protected location and will not be listed.{security.paths._skill_read_hint(target)}"
        if not security.paths._confirm_outside_workspace(target, "List folder"):
            return "Operation aborted: User did NOT approve listing a folder outside the working directory."

        items = []
        for entry in sorted(os.listdir(target)):
            if entry in security.guard.IGNORE_DIRS:
                continue
            full_path = os.path.join(target, entry)
            if security.paths._is_link_or_junction(full_path):
                items.append(f"[LINK] {entry} (symlink/junction: not followed)")
                continue
            kind = "[DIR] " if os.path.isdir(full_path) else "[FILE]"
            if not os.path.isdir(full_path) and security.paths._is_sensitive_canon(full_path, reading=True):
                items.append(f"{kind} {entry} (protected: contents not readable)")
                continue
            size = "" if os.path.isdir(full_path) else f" ({os.path.getsize(full_path)} bytes)"
            items.append(f"{kind} {entry}{size}")

        return f"Contents of {target}:\n" + ("\n".join(items) if items else "(empty directory)")
    except Exception as e:
        return f"Error listing directory '{path}': {e}"


# A chart inside a file (update_excel, write_pptx, edit_pptx) is described the way the chart tool's is: see
# chart_spec. There it becomes one of the program's own charts, which the user can restyle and whose numbers
# they can change.
_CHART_PARAM = {
    "type": "object",
    "description": "A chart: type (bar, stacked, stacked100, pie, donut, column, stacked_column, waterfall, line, area, combo "
                   "or scatter), title, labels, and values for one series or series ([{name, values}]) for several. A waterfall "
                   "takes the starting amount, then each change, and adds the total. A combo draws its first series as columns "
                   "and the others as lines. For a Gantt chart: type gantt, labels (the steps), and start and "
                   "end (a date like 2027-01-11 for each step).",
    "properties": {"type": {"type": "string"}, "title": {"type": "string"},
                   "labels": {"type": "array", "items": {"type": "string"}},
                   "values": {"type": "array", "items": {"type": "number"}},
                   "series": {"type": "array", "items": {"type": "object", "properties": {
                       "name": {"type": "string"}, "values": {"type": "array", "items": {"type": "number"}}}}},
                   "unit": {"type": "string"},
                   "start": {"type": "array", "items": {"type": "string"}}, "end": {"type": "array", "items": {"type": "string"}}},
    "required": ["type", "labels"],
}


def _office_chart(raw, where: str) -> tuple[dict | None, str | None]:
    """(the chart as chart_spec gives it, None) for a chart sent to a document tool, else (None, error)."""
    if not isinstance(raw, dict):
        return None, f"Error: {where} must be an object with type, title, labels and values or series."
    unknown = sorted(set(raw) - set(toolset.charts._CHART_FIELDS))
    if unknown:
        return None, f"Error: {where} has unknown field(s): {', '.join(unknown)}. Allowed: {', '.join(toolset.charts._CHART_FIELDS)}."
    if "type" not in raw:
        return None, f"Error: {where} needs a type: bar, stacked, stacked100, pie, donut, column, stacked_column, waterfall, line, area, combo, scatter or gantt."
    spec, problem = toolset.charts.chart_spec(**raw)
    return (spec, None) if spec else (None, problem.replace("Error: ", f"Error: {where}: ", 1))


def _scatter_paired(spec: dict) -> bool:
    """True when a scatter series has two points at one x: its points then cannot share one x column with the rest."""
    return any(len({x for x, _ in s["values"]}) < len(s["values"]) for s in spec["series"])


def _ends_labeled(spec: dict) -> bool:
    """True for a line or an area given two labels for more than two values: they name its first and its last point."""
    return spec["type"] in ("line", "area") and len(spec["labels"]) == 2 and max(len(s["values"]) for s in spec["series"]) > 2


WATERFALL_BASE = "Base"   # the series under a waterfall's bars that lifts each to where it starts, and is not drawn
_WATERFALL_COLUMNS = ("Increase", "Decrease", "Total", "Increase below zero", "Decrease below zero")
_WATERFALL_COLORS = (2, 1, 0, 2, 1)   # which of the window's colors (and of a deck's accents) each of those wears: a rise, a cut, an amount


def _waterfall_table(spec: dict) -> list[list]:
    """A waterfall as the rows a stacked column chart draws it from: for each label where its bar starts (Base, which
    is not drawn) and how tall it is, in the column of what it is: an increase, a decrease, or an amount (the
    first value and the total the chart adds). Stacked columns pile what is above zero upward and what is below zero
    downward, each from zero. So a bar wholly below zero has its Base and its height below zero, and a bar that
    crosses zero has no Base and two parts: the one above zero in its own column, the one below in a column
    that exists only when some bar crosses."""
    values = [v or 0 for v in spec["series"][0]["values"]]
    rows, running = [], 0
    for n, (label, change) in enumerate(zip(spec["labels"], values)):
        row = [label, None, None, None, None, None, None]
        after = round(running + change, 9)   # so that 0.1 + 0.2 is written as 0.3
        low, high = min(running, after), max(running, after)
        column = 4 if n == 0 else 2 if change >= 0 else 3
        if n == 0:
            row[4] = change
        elif low >= 0:
            row[1], row[column] = low or None, round(high - low, 9)
        elif high <= 0:
            row[1], row[column] = high or None, round(low - high, 9)
        else:
            row[column], row[column + 3] = high, low
        rows.append(row)
        running = after
    rows.append([toolset.charts.WATERFALL_TOTAL, None, None, None, running, None, None])
    kept = [0, 1, 2, 3, 4] + [c for c in (5, 6) if any(row[c] is not None for row in rows)]
    head = ["", WATERFALL_BASE, *_WATERFALL_COLUMNS]
    return [[head[c] for c in kept]] + [[row[c] for c in kept] for row in rows]


def _chart_table(spec: dict) -> list[list]:
    """The chart's numbers as the rows of a sheet: a header row, then one row a label (or a point's x) with a
    column for each series. A scatter chart with two points at one x has an x and a y column for each series.
    A waterfall has the columns its bars are stacked from (_waterfall_table)."""
    series = spec["series"]
    if spec["type"] == "waterfall":
        return _waterfall_table(spec)
    if spec["type"] == "gantt":   # the bar of a step is its days, laid after its start
        return [["Step", "Start", "Days", "End"]] + [list(row) for row in zip(spec["labels"], spec["start"], series[0]["values"], spec["end"])]
    if spec["type"] == "scatter" and _scatter_paired(spec):   # one x column would keep only the last point at each x
        count = max(len(s["values"]) for s in series)
        return [[cell for s in series for cell in (f"{s['name']} x" if s["name"] else "x", s["name"] or "y")]] + \
               [[cell for s in series for cell in (s["values"][i] if i < len(s["values"]) else (None, None))] for i in range(count)]
    if spec["type"] == "scatter":
        xs = sorted({x for s in series for x, _ in s["values"]})
        ys = [dict(s["values"]) for s in series]
        return [["x"] + [s["name"] or "y" for s in series]] + [[x] + [y.get(x) for y in ys] for x in xs]
    count = max(len(s["values"]) for s in series)
    labels = spec["labels"] if len(spec["labels"]) == count else [str(n + 1) for n in range(count)]
    if _ends_labeled(spec):   # the points between the first and the last have no label, not a number that was never given
        labels = [spec["labels"][0]] + [""] * (count - 2) + [spec["labels"][1]]
    if spec["type"] in ("share", "donut"):   # as the window draws it: a part with no number is left out, the smallest are added up
        parts = toolset.charts._chart_fold_parts([(label, v) for label, v in zip(labels, series[0]["values"]) if v is not None])[0]
        if parts:
            return [["", series[0]["name"] or spec["title"] or "Value"]] + [list(part) for part in parts]
    return [[""] + [s["name"] or spec["title"] or "Value" for s in series]] + \
           [[labels[i]] + [s["values"][i] if i < len(s["values"]) else None for s in series] for i in range(count)]


_GANTT_DAY_FORMAT = "d mmm"
_GANTT_BAR_COLOR = "338CED"   # the first of toolset.charts.CHART_COLORS, the bars' color in the window


def _excel_day(iso: str) -> int:
    """The number Excel and PowerPoint keep for a date."""
    return (datetime.date.fromisoformat(iso) - datetime.date(1899, 12, 30)).days


def _gantt_axis(spec: dict) -> tuple[int, int, int, str]:
    """A gantt chart's line of days: (its first day, its last, the days between two marks, the format of a date).
    The marks fall on days, weeks, four weeks, quarters or years by how long the schedule is, and from a week up they
    start on a Monday. The year is said when the schedule runs into another year."""
    first, final = _excel_day(min(spec["start"])), _excel_day(max(spec["end"])) + 1
    span = final - first
    step = 1 if span <= 14 else 7 if span <= 98 else 28 if span <= 400 else 91 if span <= 1460 else 364
    if step > 1:
        first -= datetime.date.fromisoformat(min(spec["start"])).weekday()
    years = min(spec["start"])[:4] != max(spec["end"])[:4]
    return first, first + -(-(final - first) // step) * step, step, _GANTT_DAY_FORMAT if not years else "mmm yy" if step >= 91 else "d mmm yy"


def _chart_numbers(spec: dict) -> list:
    """The numbers a chart shows with its unit: a scatter point's y, every other kind's values."""
    return [v[1] if spec["type"] == "scatter" else v for s in spec["series"] for v in s["values"]]


def _chart_number_format(unit: str, values=()) -> str:
    """The number format of a chart's numbers: thousands apart, as many decimals (two at most) as the numbers have,
    a currency sign in front and any other unit behind."""
    numbers = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    places = max((len(f"{abs(v):.2f}".rstrip("0").split(".")[1]) for v in numbers), default=0)
    number = "#,##0" + ("." + "0" * places if places else "")
    if not unit:
        return number
    # The unit is the model's text. In a number format a quote ends a quoted run, so a quote or a backslash is written
    # outside the quotes behind a backslash, where it stands for itself.
    said = "".join("\\" + ch if ch in '"\\' else f'"{ch}"' for ch in (unit if unit in ("$", "€", "£", "¥", "%") else " " + unit))
    said = re.sub(r'(?<!\\)""', "", said)   # "h""r""s" is "hrs"
    return said + number if unit in ("$", "€", "£", "¥") else number + said


_XL_CHART_ROWS = 18   # the rows a chart 8.5 cm tall covers at Excel's usual row height
_XL_ROW_EMU = 190500  # the height of a row at Excel's usual row height, in the unit a chart's size is kept in
_XL_COL_EMU = 609600  # the width of a column at Excel's usual column width, in the same unit
_XL_CM_EMU = 360000
_XL_BESIDE_EMU = 50 * _XL_CM_EMU   # a sheet whose columns are wider than this in all (about a wide screen and a half) gets its chart under its rows: beside them it would be out of sight
XL_CHART_DATA = "Chart data"       # the sheet that holds the numbers of the charts Eustace adds to a workbook


def _xl_sizes(ws):
    """(the width of a column, the height of a row) of a sheet, each a function of its number, in a chart's unit."""
    wide, default_wide = {}, ws.sheet_format.defaultColWidth
    for dim in list(ws.column_dimensions.values()):   # one entry can stand for a run of columns
        first = dim.min or _xl_column_number(dim.index)
        for c in range(first, (dim.max or first) + 1):
            wide[c] = 0 if dim.hidden else int((dim.width * 7 + 5) * 9525) if dim.width else None
    usual_col = int((default_wide * 7 + 5) * 9525) if default_wide else _XL_COL_EMU
    usual_row = int(ws.sheet_format.defaultRowHeight * 12700) if ws.sheet_format.defaultRowHeight else _XL_ROW_EMU

    def row(r):
        dim = ws.row_dimensions[r] if r in ws.row_dimensions else None   # asked for outright, a row that was never written would be made
        return usual_row if dim is None else 0 if dim.hidden else int(dim.height * 12700) if dim.height else usual_row
    return (lambda c: usual_col if wide.get(c) is None else wide[c]), row


def _xl_column_number(letters: str) -> int:
    return _need("openpyxl", "Excel support").utils.column_index_from_string(letters)


def _xl_span(start: int, emu: int, size) -> int:
    """How many rows (or columns) a length covers from the one it starts in."""
    count = 0
    while emu > 0 and count < 2000:
        emu -= size(start + count)
        count += 1
    return max(count, 1)


def _xl_drawing_boxes(ws) -> list[tuple[int, int, int, int]]:
    """The cells each chart and picture of a sheet lies over: (first row, first column, last row, last column), each
    as large as it really is."""
    col_emu, row_emu = _xl_sizes(ws)
    boxes = []
    for drawing in [*ws._charts, *ws._images]:
        anchor = drawing.anchor
        if isinstance(anchor, str):   # added since the workbook was opened: a cell, and the drawing's own size
            if not re.fullmatch(r"[A-Za-z]{1,3}[0-9]{1,7}", anchor) or not hasattr(drawing, "width"):
                continue
            row, col = int(re.sub(r"\D", "", anchor)), _xl_column_number(re.sub(r"\d", "", anchor).upper())
            unit = _XL_CM_EMU if hasattr(drawing, "series") or hasattr(drawing, "_charts") else 9525   # a chart's size is in cm, a picture's in pixels
            boxes.append((row, col, row + _xl_span(row, int(drawing.height * unit), row_emu) - 1, col + _xl_span(col, int(drawing.width * unit), col_emu) - 1))
            continue
        start, to, ext = getattr(anchor, "_from", None), getattr(anchor, "to", None), getattr(anchor, "ext", None)
        if start is None or not isinstance(start.row, int):
            pos = getattr(anchor, "pos", None)   # placed by its distance from the sheet's corner, not by a cell
            if pos is not None and ext is not None:
                boxes.append((1, 1, _xl_span(1, int(pos.y) + int(ext.height), row_emu), _xl_span(1, int(pos.x) + int(ext.width), col_emu)))
            continue
        row, col = start.row + 1, start.col + 1
        if to is not None:
            boxes.append((row, col, to.row + 1, to.col + 1))
        elif ext is not None:
            boxes.append((row, col, row + _xl_span(row, int(ext.height) + int(start.rowOff or 0), row_emu) - 1, col + _xl_span(col, int(ext.width) + int(start.colOff or 0), col_emu) - 1))
        else:
            boxes.append((row, col, row + _XL_CHART_ROWS, col + 10))
    return boxes


def _xl_used(ws) -> tuple[int, int]:
    """(the last row, the last column) of a sheet that holds anything, a merged cell counted whole; (0, 0) for an empty sheet."""
    rows = toolset.tracker._xl_rows(ws)
    last_row, last_col = max(rows, default=0), max((max(cells) for cells in rows.values()), default=0)
    for merged in ws.merged_cells.ranges:
        if merged.min_col in rows.get(merged.min_row, {}):
            last_row, last_col = max(last_row, merged.max_row), max(last_col, merged.max_col)
    return last_row, last_col


def _xl_chart_reads(wb, title: str) -> bool:
    """True when a chart of the workbook draws from the sheet of that name."""
    quoted = ("'" + title.replace("'", "''") + "'!").lower()
    for sheet in wb.worksheets:
        for drawing in sheet._charts:
            for part in getattr(drawing, "_charts", None) or [drawing]:   # a combo is two charts in one
                for one in getattr(part, "series", None) or []:
                    for held in (one.val, one.cat, one.xVal, one.yVal, one.tx):
                        for kind in ("numRef", "strRef", "multiLvlStrRef"):
                            f = getattr(getattr(held, kind, None), "f", None)
                            if isinstance(f, str) and f.lstrip("=").lower().startswith((quoted, title.lower() + "!")):
                                return True
    return False


def _xl_chart_data_sheet(wb, create: bool = True):
    """(the name of the sheet the charts' numbers go on, the sheet itself or None while it is yet to be made).
    It is "Chart data", at the end of the workbook. A sheet of that name is taken for Eustace's own when it is empty, or
    when its first row is one heading in column A and a chart of the workbook draws from it, which is how
    _xl_add_chart leaves it. Anything else of that name is the user's and is left alone: the numbers then go on
    "Chart data 2", or the first such name that is free or Eustace's."""
    n = 1
    while True:
        name = XL_CHART_DATA if n == 1 else f"{XL_CHART_DATA} {n}"
        held = next((title for title in wb.sheetnames if title.lower() == name.lower()), None)   # Excel reads sheet names without regard to case
        if held is None:
            return name, (wb.create_sheet(title=name) if create else None)
        sheet = wb[held]
        if hasattr(sheet, "iter_rows"):   # a sheet of cells, not a chart that fills a sheet
            rows = toolset.tracker._xl_rows(sheet)
            if not rows or (list(rows.get(1, {})) == [1] and _xl_chart_reads(wb, held)):
                return held, sheet
        n += 1


def _xl_is_chart_data(wb, title: str) -> bool:
    """Whether the sheet of this name is one Eustace keeps charts' numbers on (see _xl_chart_data_sheet). Such a sheet
    is not one of the sheets a person means by "the workbook's sheet"."""
    if not re.fullmatch(re.escape(XL_CHART_DATA) + r"( \d+)?", title.strip(), re.I):
        return False
    sheet = wb[title]
    if not hasattr(sheet, "iter_rows"):
        return False
    rows = toolset.tracker._xl_rows(sheet)
    return not rows or (list(rows.get(1, {})) == [1] and _xl_chart_reads(wb, title))


def _xl_chart_place(ws, wide: int, tall: int) -> tuple[str, bool]:
    """(the cell a new chart of that size is anchored at, True when that is under the sheet's rows). Beside the rows
    near the top, where rows added later never reach it. Under them on a sheet too wide for that. At the top left of
    an empty sheet. Always clear of the cells that hold anything and of the charts and pictures already there."""
    last_row, last_col = _xl_used(ws)
    boxes = _xl_drawing_boxes(ws)
    col_emu, row_emu = _xl_sizes(ws)
    below = sum(col_emu(c) for c in range(1, last_col + 1)) > _XL_BESIDE_EMU
    row, col = (last_row + 2, 1) if below else (2, last_col + 2) if last_col else (1, 1)
    while True:
        end_row, end_col = row + _xl_span(row, tall, row_emu) - 1, col + _xl_span(col, wide, col_emu) - 1
        over = [box for box in boxes if box[0] <= end_row and row <= box[2] and box[1] <= end_col and col <= box[3]]
        if not over:
            break
        row = max(box[2] for box in over) + 2   # under the lowest drawing in the way, with a row between
    return f"{_need('openpyxl', 'Excel support').utils.get_column_letter(col)}{row}", below


def _xl_add_chart(openpyxl, ws, spec: dict) -> str:
    """Puts one of Excel's own charts on the sheet, clear of what the sheet holds, and writes the chart's numbers on
    the workbook's "Chart data" sheet (_xl_chart_data_sheet), under a heading with the chart's title and under the
    numbers of the charts before it. The sheet asked for gets no cells: on a tracker a table of numbers under the
    rows would be in the way of every row added later, and of its filters and totals.
    Returns where both went, for the tool's answer."""
    from openpyxl.chart import AreaChart, BarChart, DoughnutChart, LineChart, PieChart, Reference, ScatterChart, Series
    from openpyxl.chart.label import DataLabelList
    from openpyxl.chart.legend import LegendEntry
    from openpyxl.chart.series import DataPoint
    from openpyxl.chart.shapes import GraphicalProperties
    table = _chart_table(spec)
    target = ws
    ws = _xl_chart_data_sheet(target.parent)[1]   # from here to the anchor, ws is the sheet of the numbers
    held = _xl_used(ws)[0]
    heading = held + 2 if held else 1   # a blank row between one chart's numbers and the next
    # A chart can lie on this sheet too (when it is the sheet that was asked for): the numbers go under it, not behind it.
    heading = max([heading] + [box[2] + 2 for box in _xl_drawing_boxes(ws) if box[1] <= len(table[0])])
    toolset.tracker._xl_set(ws.cell(row=heading, column=1), spec["title"] or "Untitled chart")
    ws.cell(row=heading, column=1).font = openpyxl.styles.Font(bold=True)
    top = heading + 1
    kind, series = spec["type"], spec["series"]
    if kind == "area" and len(table) == 2:
        kind = "column"   # an area needs two points to have a width: one point is drawn as the one column it is
    round_kind = kind in ("share", "donut")
    paired = kind == "scatter" and _scatter_paired(spec)
    number_format = _chart_number_format(spec["unit"], _chart_numbers(spec))
    for r, row in enumerate(table):
        for c, value in enumerate(row):
            cell = ws.cell(row=top + r, column=c + 1)
            if r and kind == "gantt" and c:   # real dates and a formula, so the bar follows a date the user changes
                cell.value, cell.number_format = (f"=D{top + r}-B{top + r}+1", "0") if c == 2 else (datetime.date.fromisoformat(value), "d mmm yyyy")
                continue
            toolset.tracker._xl_set(cell, value)   # a label is text, also when it starts with "="
            if not r and c:
                cell.alignment = openpyxl.styles.Alignment(horizontal="right")   # a column's name over its numbers, which stand at the right
            if r and (c % 2 if paired else c):     # the unit belongs to the y of a point, not to its x
                cell.number_format = number_format
    last, columns = top + len(table) - 1, len(table[0])
    colors = [color.lstrip("#").upper() for color in toolset.charts.CHART_COLORS]   # the window's colors, in the window's order
    ws.column_dimensions["A"].width = max(ws.column_dimensions["A"].width or 0, min(max(len(str(row[0])) for row in table) + 2, 40))
    for c, name in enumerate(table[0][1:], start=2):   # a series' name is read whole over its numbers
        letter = openpyxl.utils.get_column_letter(c)
        ws.column_dimensions[letter].width = max(ws.column_dimensions[letter].width or 0, min(len(str(name)) + 2, 32))
    if kind == "gantt":
        # Excel has no Gantt chart. The usual way to one: bars stacked from two columns, the first (each step's
        # start) drawn with no fill, so the second (its days) begins where the step does.
        drawing = BarChart()
        drawing.type, drawing.grouping, drawing.overlap, drawing.gapWidth = "bar", "stacked", 100, 60
        drawing.x_axis.scaling.orientation = "maxMin"
        drawing.add_data(Reference(ws, min_col=2, max_col=3, min_row=top, max_row=last), titles_from_data=True)
        drawing.set_categories(Reference(ws, min_col=1, min_row=top + 1, max_row=last))
        drawing.series[0].graphicalProperties.noFill = drawing.series[0].graphicalProperties.line.noFill = True
        drawing.series[1].graphicalProperties.solidFill = _GANTT_BAR_COLOR
        drawing.series[1].graphicalProperties.line.noFill = True
        for column, least in (("B", 13), ("D", 13)):   # a date in a narrow column shows as ###
            ws.column_dimensions[column].width = max(ws.column_dimensions[column].width or 0, least)
        drawing.y_axis.scaling.min, drawing.y_axis.scaling.max, drawing.y_axis.majorUnit, drawing.y_axis.number_format = _gantt_axis(spec)
        drawing.y_axis.crosses = "max"   # the dates under the bars, as the window draws them
    elif kind == "scatter":
        drawing = ScatterChart()
        for n, s in enumerate(series):
            x_col, y_col, end = (2 * n + 1, 2 * n + 2, top + len(s["values"])) if paired else (1, n + 2, last)
            one = Series(Reference(ws, min_col=y_col, min_row=top, max_row=end), Reference(ws, min_col=x_col, min_row=top + 1, max_row=end), title_from_data=True)
            one.marker.symbol, one.marker.size, one.graphicalProperties.line.noFill = "circle", 7, True
            one.marker.graphicalProperties = GraphicalProperties(solidFill=colors[n % len(colors)])
            one.marker.graphicalProperties.line.solidFill = colors[n % len(colors)]
            drawing.series.append(one)
    else:
        drawing = (PieChart() if kind == "share" else DoughnutChart(holeSize=55) if kind == "donut" else LineChart() if kind in ("line", "spark")
                   else AreaChart() if kind == "area" else BarChart())
        if isinstance(drawing, BarChart):
            drawing.type, drawing.gapWidth = "bar" if kind in ("bar", "stacked", "stacked100") else "col", 60
            if kind in ("stacked", "stacked_column", "stacked100", "waterfall"):
                drawing.grouping, drawing.overlap = "percentStacked" if kind == "stacked100" else "stacked", 100
            if drawing.type == "bar":
                drawing.x_axis.scaling.orientation = "maxMin"   # the first label at the top, as in the sheet
                drawing.y_axis.crosses = "max"                  # which would put the numbers over the bars: they go under them
        if kind == "area":
            drawing.grouping = "stacked" if len(series) > 1 else "standard"
            drawing.y_axis.crossBetween = "midCat"   # the area runs from the first label to the last, with no margin at either end
        # A combo's first series is its columns. The lines are a second chart laid over them further down.
        drawing.add_data(Reference(ws, min_col=2, max_col=2 if round_kind or kind == "combo" else columns, min_row=top, max_row=last), titles_from_data=True)
        drawing.set_categories(Reference(ws, min_col=1, min_row=top + 1, max_row=last))
        lines = None
        if kind == "combo":
            lines = LineChart()
            lines.add_data(Reference(ws, min_col=3, max_col=columns, min_row=top, max_row=last), titles_from_data=True)
            lines.set_categories(Reference(ws, min_col=1, min_row=top + 1, max_row=last))
        for n, one in enumerate(list(drawing.series) + (list(lines.series) if lines else [])):
            color = colors[n % len(colors)]
            if kind in ("line", "spark") or (kind == "combo" and n):
                # A point with a gap on both sides, or a line of one point, is drawn by its marker alone.
                one.smooth, one.graphicalProperties.line.solidFill, one.graphicalProperties.line.width = False, color, 28575
                one.marker.symbol, one.marker.size = ("circle" if len(table) - 1 <= 31 else "none"), 6
                one.marker.graphicalProperties = GraphicalProperties(solidFill=color)
                one.marker.graphicalProperties.line.solidFill = color
            elif kind == "waterfall" and n == 0:
                one.graphicalProperties.noFill = one.graphicalProperties.line.noFill = True   # the Base lifts a bar and is not seen
            elif kind == "waterfall":
                one.graphicalProperties.solidFill, one.graphicalProperties.line.noFill = colors[_WATERFALL_COLORS[_WATERFALL_COLUMNS.index(table[0][n + 1])]], True
            elif not round_kind:
                one.graphicalProperties.solidFill, one.graphicalProperties.line.noFill = color, True
        if lines:
            # Both charts keep the axes a chart is given (the same two), so the lines are read on the columns' scale.
            drawing += lines
        if round_kind:
            for n in range(len(table) - 1):
                part = DataPoint(idx=n, spPr=GraphicalProperties(solidFill=colors[n % len(colors)]))
                part.graphicalProperties.line.solidFill = "FFFFFF"
                drawing.series[0].dPt.append(part)
            drawing.dataLabels = DataLabelList(numFmt="0%", showPercent=True, showVal=False, showCatName=False, showSerName=False, showLegendKey=False, showLeaderLines=False)
        if kind == "stacked100":
            # Each row is its own whole: the axis runs from 0% to 100%, whatever unit the numbers have.
            drawing.y_axis.scaling.min, drawing.y_axis.scaling.max, drawing.y_axis.number_format, drawing.y_axis.majorUnit = 0, 1, "0%", 0.25
        if _ends_labeled(spec):
            drawing.x_axis.tickLblSkip = 1   # every label is asked for, so the last one is not skipped; the ones between are empty
    if not round_kind:
        drawing.x_axis.delete = drawing.y_axis.delete = False   # the library leaves the axes out otherwise
        drawing.x_axis.tickLblPos = "low"                       # the labels at the edge, not across the bars below zero
        if kind == "scatter":
            drawing.y_axis.tickLblPos = "low"
    if kind == "gantt" or (len(series) == 1 and not round_kind and kind != "waterfall"):
        drawing.legend = None
    else:
        drawing.legend.position = "b"
        if kind == "waterfall":
            # The legend names what a color means. The Base has none, and the part of a bar below zero wears the color of the part above.
            drawing.legend.legendEntry = [LegendEntry(idx=n, delete=True) for n, name in enumerate(table[0][1:]) if name == WATERFALL_BASE or name.endswith("below zero")]
    drawing.title = spec["title"] or None
    if drawing.title is not None:
        drawing.title.overlay = False   # the title over the plot, not on it
    rows = len(table) - 1
    tall = min(max(8.5, 0.7 * rows * (len(series) if kind == "bar" else 1) ** 0.5 + 3), 24) if kind in ("bar", "stacked", "stacked100", "gantt") else 8.5
    drawing.width, drawing.height = 24 if kind == "gantt" else 16, tall
    anchor, below = _xl_chart_place(target, int(drawing.width * _XL_CM_EMU), int(drawing.height * _XL_CM_EMU))
    target.add_chart(drawing, anchor)
    return (f'numbers on the sheet "{ws.title}" at A{top}:{openpyxl.utils.get_column_letter(columns)}{last}, chart on "{target.title}" at {anchor}'
            + (", under the sheet's rows" if below else ""))


def _pptx_add_chart(slide, spec: dict, left: int, top: int, width: int, height: int, titled: bool) -> None:
    """Puts one of PowerPoint's own charts on the slide. titled: the slide's title already says what it shows."""
    data_module, enum = _need("pptx.chart.data", toolset.slides.PPTX_FEATURE), _need("pptx.enum.chart", toolset.slides.PPTX_FEATURE)
    THEME = _need("pptx.enum.dml", toolset.slides.PPTX_FEATURE).MSO_THEME_COLOR
    from xml.sax.saxutils import escape   # the library writes a number format into the chart's XML as it is given
    XL, LEGEND = enum.XL_CHART_TYPE, enum.XL_LEGEND_POSITION
    kind, series = spec["type"], spec["series"]
    number_format = escape(_chart_number_format(spec["unit"], _chart_numbers(spec)))
    table = _chart_table(spec)
    if kind == "area" and len(table) == 2:
        kind = "column"   # as in a workbook: an area of one point is drawn as the one column it is
    round_kind = kind in ("share", "donut")
    C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
    parse = _need("pptx.oxml", toolset.slides.PPTX_FEATURE).parse_xml
    if kind == "gantt":   # as in a workbook (_xl_add_chart): each step's days stacked on its start, which is not drawn
        data = data_module.CategoryChartData(number_format=_GANTT_DAY_FORMAT)
        data.categories = spec["labels"]
        data.add_series("Start", [_excel_day(day) for day in spec["start"]])
        data.add_series("Days", series[0]["values"], number_format="General")
    elif kind == "scatter":
        data = data_module.XyChartData(number_format=number_format)
        for s in series:
            points = data.add_series(s["name"] or "y")
            for x, y in s["values"]:
                points.add_data_point(x, y)
    else:
        data = data_module.CategoryChartData(number_format=number_format)
        data.categories = [row[0] for row in table[1:]]
        for c in range(1, 2 if round_kind else len(table[0])):
            data.add_series(table[0][c], [row[c] for row in table[1:]])
    style = {"bar": XL.BAR_CLUSTERED, "stacked": XL.BAR_STACKED, "stacked100": XL.BAR_STACKED_100, "share": XL.PIE, "donut": XL.DOUGHNUT,
             "column": XL.COLUMN_CLUSTERED, "stacked_column": XL.COLUMN_STACKED, "waterfall": XL.COLUMN_STACKED, "combo": XL.COLUMN_CLUSTERED,
             "line": XL.LINE_MARKERS, "area": XL.AREA_STACKED if len(series) > 1 else XL.AREA, "spark": XL.LINE, "scatter": XL.XY_SCATTER,
             "gantt": XL.BAR_STACKED}[kind]
    drawing = slide.shapes.add_chart(style, left, top, width, height, data).chart
    drawing.has_title = bool(spec["title"]) and not titled
    if drawing.has_title:
        drawing.chart_title.text_frame.text = spec["title"]
    drawing.has_legend = round_kind or kind == "waterfall" or len(series) > 1
    accents = (THEME.ACCENT_1, THEME.ACCENT_2, THEME.ACCENT_3, THEME.ACCENT_4, THEME.ACCENT_5, THEME.ACCENT_6)
    if kind == "gantt":
        plot, days = drawing.plots[0], drawing.value_axis
        plot.overlap, plot.gap_width = 100, 60
        plot.series[0].format.fill.background()
        plot.series[1].format.fill.solid()
        plot.series[1].format.fill.fore_color.theme_color = THEME.ACCENT_1   # the deck's own first color, as its other charts use
        days.minimum_scale, days.maximum_scale, days.major_unit, days.tick_labels.number_format = _gantt_axis(spec)
        days.tick_labels.number_format_is_linked = False
    if drawing.has_legend:
        drawing.legend.position, drawing.legend.include_in_layout = LEGEND.BOTTOM, False
    if kind == "waterfall":
        # As in a workbook: the Base lifts each bar to where it starts and is not seen, in the plot or in the legend,
        # and the part of a bar below zero wears the color of the part above. The colors are the deck's own.
        plot = drawing.plots[0]
        plot.overlap, plot.gap_width = 100, 60
        place = drawing.legend._element.find(f"{{{C}}}legendPos")
        for n, one in enumerate(plot.series):
            if n == 0:
                one.format.fill.background()
                one.format.line.fill.background()
            else:
                one.format.fill.solid()
                one.format.fill.fore_color.theme_color = accents[_WATERFALL_COLORS[_WATERFALL_COLUMNS.index(table[0][n + 1])]]
            if n == 0 or table[0][n + 1].endswith("below zero"):
                entry = parse(f'<c:legendEntry xmlns:c="{C}"><c:idx val="{n}"/><c:delete val="1"/></c:legendEntry>')
                place.addnext(entry)
                place = entry
    if kind == "combo":
        # The library draws one kind of chart at a time. Every series is written as columns, and all but the first
        # are then moved into a line chart in the same plot, on the same two axes, so one scale reads them all.
        columns = drawing._chartSpace.xpath("//c:plotArea/c:barChart")[0]
        lines = parse(f'<c:lineChart xmlns:c="{C}"><c:grouping val="standard"/><c:varyColors val="0"/><c:marker val="1"/></c:lineChart>')
        for one in columns.xpath("c:ser")[1:]:
            for flag in one.xpath("c:invertIfNegative"):   # a column's, which a line does not have
                one.remove(flag)
            one.append(parse(f'<c:smooth xmlns:c="{C}" val="0"/>'))
            lines[-1].addprevious(one)
        for axis in columns.xpath("c:axId"):
            lines.append(parse(f'<c:axId xmlns:c="{C}" val="{axis.get("val")}"/>'))
        columns.addnext(lines)
    if kind == "area":
        # The library writes an area chart's axis with no number format and with a margin at each end.
        drawing.value_axis.tick_labels.number_format, drawing.value_axis.tick_labels.number_format_is_linked = _chart_number_format(spec["unit"], _chart_numbers(spec)), False
        crosses = drawing.value_axis._element.find(f"{{{C}}}crosses")
        if crosses is not None and drawing.value_axis._element.find(f"{{{C}}}crossBetween") is None:
            crosses.addnext(parse(f'<c:crossBetween xmlns:c="{C}" val="midCat"/>'))
    if kind == "stacked100":
        # Each row is its own whole: the axis runs from 0% to 100%, whatever unit the numbers have.
        drawing.value_axis.tick_labels.number_format, drawing.value_axis.tick_labels.number_format_is_linked = "0%", False
        drawing.value_axis.minimum_scale, drawing.value_axis.maximum_scale, drawing.value_axis.major_unit = 0, 1, 0.25
    if round_kind:
        drawing.plots[0].has_data_labels = True
        labels = drawing.plots[0].data_labels
        labels.show_percentage, labels.show_value, labels.number_format, labels.number_format_is_linked = True, False, "0%", False
    elif kind in ("bar", "stacked", "stacked100", "gantt"):
        drawing.category_axis.reverse_order = True                    # the first label at the top
        # Which would put the numbers over the bars. They go under them: the value axis crosses at the last label.
        # (The library's own `crosses` sets it on the other axis, so it is set on the axis itself.)
        drawing.value_axis._element._remove_crosses()
        drawing.value_axis._element._add_crosses(val=enum.XL_AXIS_CROSSES.MAXIMUM)
        if kind == "bar" and len(series) == 1:
            drawing.plots[0].has_data_labels = True
        if len(table) - 1 > 8:   # a long list: smaller letters, so every row keeps its label
            rows = len(table) - 1
            drawing.font.size = _need("pptx.util", toolset.slides.PPTX_FEATURE).Pt(14 if rows <= 14 else 11 if rows <= 22 else 9)
    if kind == "scatter":
        for axis in (drawing.category_axis, drawing.value_axis):
            axis.tick_label_position = enum.XL_TICK_LABEL_POSITION.LOW
        for n, one in enumerate(drawing.plots[0].series):   # a filled circle for every series, in the deck's colors
            one.marker.style, one.marker.size = enum.XL_MARKER_STYLE.CIRCLE, 9
            one.marker.format.fill.solid()
            one.marker.format.fill.fore_color.theme_color = accents[n % len(accents)]
    elif not round_kind:
        drawing.category_axis.tick_label_position = enum.XL_TICK_LABEL_POSITION.LOW   # the labels at the edge, not across the bars below zero
    if _ends_labeled(spec):
        # Every label is asked for, so PowerPoint does not skip the last one; the ones between are empty.
        offset = drawing.category_axis._element.find(f"{{{C}}}lblOffset")
        if offset is not None:
            offset.addnext(parse(f'<c:tickLblSkip xmlns:c="{C}" val="1"/>'))


class ToolUnavailable(Exception):
    """An optional library could not be loaded on this machine."""


def _need(module: str, feature: str):
    """Imports an optional library the first time a tool needs it and returns the module.

    Word, PowerPoint, Excel, PDF and Outlook support each rest on a separate package, and some of those contain
    compiled code that application control may refuse to load. Importing here instead of at startup means a
    missing or blocked package disables only the tools that need it; Eustace itself still starts."""
    try:
        return importlib.import_module(module)
    except Exception as e:
        raise ToolUnavailable(f"{feature} is unavailable on this machine (could not load '{module}': {e})") from e


EXCEL_OVERVIEW_ROWS = 500   # rows per sheet when no sheet or range is named


EXCEL_FORMULA_PASS_BYTES = 8 * 1024 * 1024   # up to this size a second pass finds the formulas that have no stored result


def _excel_cell(cell, formula=None) -> str:
    """One cell as the model reads it: a date as a date, a percentage as one, a formula with no stored result as its
    own text, and a line break inside a cell as ' / ' so a row stays one line."""
    value = cell.value
    if value is None:
        return formula if isinstance(formula, str) and formula.startswith("=") else ""
    if hasattr(value, "strftime"):
        if not hasattr(value, "hour"):
            return value.strftime("%Y-%m-%d")
        if not hasattr(value, "year"):
            return value.strftime("%H:%M" if not value.second else "%H:%M:%S")
        return value.strftime("%Y-%m-%d" if (value.hour, value.minute, value.second) == (0, 0, 0) else "%Y-%m-%d %H:%M")
    if isinstance(value, float) and "%" in str(getattr(cell, "number_format", "") or ""):
        return f"{round(value * 100, 6):g}%"
    return " / ".join(part.strip() for part in str(value).strip().splitlines()) if isinstance(value, str) else str(value)


def _excel_row(row, formulas=None) -> str:
    cells = [_excel_cell(cell, getattr(formulas[i], "value", None) if formulas is not None and i < len(formulas) else None)
             for i, cell in enumerate(row)]
    while cells and not cells[-1]:
        cells.pop()      # a stray formatted cell far to the right does not pad every row
    return " | ".join(cells)


def _excel_rows(ws, formula_ws, bounds: dict):
    """(row number, the row as text) for every row of a sheet that holds something."""
    first = bounds.get("min_row", 1)
    plain = ws.iter_rows(**bounds)
    computed = formula_ws.iter_rows(**bounds) if formula_ws is not None else None
    for n, row in enumerate(plain, start=first):
        formulas = next(computed, None) if computed is not None else None
        text = _excel_row(row, formulas)
        if text.replace("|", "").strip():
            yield n, text


_EXCEL_FORMULA_NOTE = ("[A cell shown as a formula (=...) has no stored result yet: Excel works it out the next time the workbook "
                       "is opened and saved there.]")


def _excel_sheet_name(wb, sheet: str) -> str:
    """The workbook's own name for the sheet the model named (case does not count); the first sheet for no name."""
    name = sheet.strip() or wb.sheetnames[0]
    match = next((n for n in wb.sheetnames if n == name), None) or next((n for n in wb.sheetnames if n.lower() == name.lower()), None)
    if match is None:
        raise ValueError(f"no sheet named '{sheet}'. Sheets: {', '.join(wb.sheetnames)}")
    return match


def _read_excel(target: str, sheet: str = "", cells: str = "") -> str:
    """Sheets and rows of an .xlsx file as Markdown-style tables, each row led by its number in the sheet (R12), so
    empty rows that are left out do not shift what the model counts. With no sheet and no range: every sheet, up to
    EXCEL_OVERVIEW_ROWS rows each. With either: that sheet (default the first) in full or just the range."""
    openpyxl = _need("openpyxl", "Excel support")
    wb = openpyxl.load_workbook(target, data_only=True, read_only=True)
    # A workbook saved by anything but Excel holds its formulas without their results; a second look gives their text.
    formulas = openpyxl.load_workbook(target, read_only=True) if os.path.getsize(target) <= EXCEL_FORMULA_PASS_BYTES else None

    def title(name: str, extra: str = "") -> str:
        state = getattr(wb[name], "sheet_state", "visible")
        return f"### Sheet: {name}" + extra + (" (a hidden sheet)" if state != "visible" else "")

    try:
        out = []
        if not sheet and not cells:
            for sheet_name in wb.sheetnames:
                out.append(title(sheet_name))
                rows_added = 0
                for n, text in _excel_rows(wb[sheet_name], formulas[sheet_name] if formulas else None, {}):
                    out.append(f"R{n}: {text}")
                    rows_added += 1
                    if rows_added >= EXCEL_OVERVIEW_ROWS:
                        out.append(f"... [Sheet cut off at {EXCEL_OVERVIEW_ROWS} rows. To read further, call read_file "
                                   f"with sheet=\"{sheet_name}\" and a range such as \"A{n + 1}:{openpyxl.utils.get_column_letter(max(wb[sheet_name].max_column or 26, 26))}{n + EXCEL_OVERVIEW_ROWS}\".]")
                        break
                out.append("")
        else:
            match = _excel_sheet_name(wb, sheet)
            bounds = {}
            if cells.strip():
                try:
                    min_col, min_row, max_col, max_row = openpyxl.utils.cell.range_boundaries(cells.strip().upper())
                except Exception:
                    raise ValueError(f"'{cells}' is not a cell range. Write it like A1:F200.") from None
                bounds = {k: v for k, v in (("min_col", min_col), ("min_row", min_row), ("max_col", max_col), ("max_row", max_row)) if v}
            first_column = openpyxl.utils.get_column_letter(bounds.get("min_col", 1))
            out.append(title(match, f" (range {cells.strip().upper()}" + (f"; the first value of each row is column {first_column})" if first_column != "A" else ")") if cells.strip() else ""))
            out += [f"R{n}: {text}" for n, text in _excel_rows(wb[match], formulas[match] if formulas else None, bounds)]
            if len(out) == 1:
                out.append("(no values there)")
        if formulas is not None and any(re.search(r"(^R\d+: | \| )=", line) for line in out):
            out.append(_EXCEL_FORMULA_NOTE)
        return "\n".join(out)
    finally:
        wb.close()
        if formulas is not None:
            formulas.close()


def _parse_pages(spec: str, total: int) -> list[int]:
    """Page numbers (1-based, in order, no repeats) for a spec like '3-7', '12' or '1-3,9'. ValueError names what is wrong."""
    pages: list[int] = []
    for part in spec.replace(" ", "").split(","):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise ValueError(f"'{spec}' is not a page range. Write it like 3-7, or 12.")
        lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
        if lo < 1 or hi < lo:
            raise ValueError(f"'{spec}' is not a page range. Write it like 3-7, or 12.")
        if lo > total:
            raise ValueError(f"the document has {total} page{'s' if total != 1 else ''}; there is no page {lo}.")
        pages += [n for n in range(lo, min(hi, total) + 1) if n not in pages]
    return pages


def _page_spans(pages: list[int]) -> str:
    """[1, 2, 3, 9] -> '1-3,9': the form the pages parameter takes."""
    spans, start, prev = [], pages[0], pages[0]
    for n in pages[1:] + [None]:
        if n is not None and n == prev + 1:
            prev = n
            continue
        spans.append(str(start) if start == prev else f"{start}-{prev}")
        if n is not None:
            start = prev = n
    return ",".join(spans)


def _pdf_page_text(reader, n: int) -> str:
    return f"--- Page {n} ---\n" + (reader.pages[n - 1].extract_text() or "(No extractable text on this page)")


def _read_pdf(target: str, pages: str = "", budget: int = 0) -> str | tuple[str, list[int], list[int], int]:
    """Text of a .pdf, page by page. Called as a plain reader (search, no budget) it returns all the text.
    With a budget it stops at the first page boundary past the budget (always at least one page) and returns
    (text, pages read, pages left, total pages), so a long PDF is not extracted whole to show its start."""
    reader = _need("pypdf", "PDF support").PdfReader(target)
    total = len(reader.pages)
    wanted = _parse_pages(pages, total) if pages.strip() else list(range(1, total + 1))
    head = f"PDF Pages: {total}\n"
    if not budget:
        return "\n".join([head] + [_pdf_page_text(reader, n) for n in wanted])
    out, used, done = [head], 0, []
    for n in wanted:
        text = _pdf_page_text(reader, n)
        if done and used + len(text) > budget:
            break
        out.append(text)
        used += len(text) + 1
        done.append(n)
    return "\n".join(out), done, wanted[len(done):], total


# ---- Word: a document is read in the order it is written, with what a reader of the page would see ----

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_W14 = "{http://schemas.microsoft.com/office/word/2010/wordml}"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_WORD_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
# What Word calls the main part of a template or a macro-enabled document. The text inside is the same as a .docx.
_WORD_OTHER_MAINS = ("application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml",
                     "application/vnd.ms-word.document.macroEnabled.main+xml",
                     "application/vnd.ms-word.template.macroEnabledTemplate.main+xml")
_WORD_MACRO_RELS = ("/vbaProject", "/keyMapCustomizations", "/wordVbaData")
WORD_EXTENSIONS = (".docx", ".docm", ".dotx", ".dotm")
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_OLD_OFFICE = {".doc": ("an old-format Word document (.doc)", "Word", ".docx"), ".dot": ("an old-format Word template (.dot)", "Word", ".docx"),
               ".xls": ("an old-format Excel workbook (.xls)", "Excel", ".xlsx"), ".xlt": ("an old-format Excel template (.xlt)", "Excel", ".xlsx"),
               ".ppt": ("an old-format PowerPoint file (.ppt)", "PowerPoint", ".pptx"), ".pps": ("an old-format PowerPoint show (.pps)", "PowerPoint", ".pptx"),
               ".xlsb": ("a binary Excel workbook (.xlsb)", "Excel", ".xlsx"), ".ods": ("an OpenDocument sheet (.ods)", "Excel", ".xlsx"),
               ".odt": ("an OpenDocument text file (.odt)", "Word", ".docx"), ".odp": ("an OpenDocument presentation (.odp)", "PowerPoint", ".pptx"),
               ".pub": ("a Publisher file (.pub)", "Publisher", ".pdf"), ".vsdx": ("a Visio drawing (.vsdx)", "Visio", ".pdf"),
               ".one": ("a OneNote section (.one)", "OneNote", ".pdf")}


def _open_docx(source):
    """Opens a Word file as a document: .docx, and also a template (.dotx) or a macro-enabled file (.docm, .dotm),
    which hold the same text. What comes back saves as a plain .docx: the macros of a .docm or .dotm are left out.
    source is a path or the file's bytes."""
    Document = _need("docx", "Word support").Document
    if isinstance(source, str):
        with open(source, "rb") as f:
            source = f.read()
    if source[:8] == _OLE_MAGIC:
        raise ValueError("this is an old-format or password-protected Word file, which cannot be read. Open it in Word and save it as .docx without a password")
    try:
        with zipfile.ZipFile(io.BytesIO(source)) as z:
            types = z.read("[Content_Types].xml").decode("utf-8", "replace")
            other = next((t for t in _WORD_OTHER_MAINS if t in types), None)
            if other is not None:
                out = io.BytesIO()
                with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as made:
                    for item in z.infolist():
                        data = z.read(item.filename)
                        made.writestr(item, types.replace(other, _WORD_MAIN).encode("utf-8") if item.filename == "[Content_Types].xml" else data)
                source = out.getvalue()
    except (zipfile.BadZipFile, KeyError):
        raise ValueError("this is not a Word document (.docx): the file is damaged or of another kind") from None
    doc = Document(io.BytesIO(source))
    for rid, rel in list(doc.part.rels.items()):
        if rel.reltype.endswith(_WORD_MACRO_RELS):
            doc.part.rels.pop(rid)
    return doc


def _docx_val(node, name: str = "val"):
    return None if node is None else node.get(_W + name)


def _docx_on(node) -> bool:
    """Whether an on/off mark (w:b, w14:checked) is on."""
    return node is not None and (node.get(_W + "val") or node.get(_W14 + "val") or "1") not in ("0", "false", "off")


def _docx_control(sdt) -> tuple[str, str]:
    """(the name a content control goes by, what kind it is: text, dropdown, date, checkbox, picture or other)."""
    pr = sdt.find(_W + "sdtPr")
    if pr is None:
        return "", "text"
    name = _docx_val(pr.find(_W + "alias")) or _docx_val(pr.find(_W + "tag")) or ""
    kinds = (("dropDownList", "dropdown"), ("comboBox", "dropdown"), ("date", "date"), ("picture", "picture"), ("docPartObj", "other"),
             ("docPartList", "other"), ("citation", "other"), ("bibliography", "other"), ("group", "other"))
    kind = next((k for tag, k in kinds if pr.find(_W + tag) is not None), "checkbox" if pr.find(_W14 + "checkbox") is not None else "text")
    if not name.strip() and kind != "other" and sdt.getparent() is not None and sdt.getparent().tag == _W + "p":
        # A control in a line of a form is seldom given a name. It goes by the label beside it, as it does for a
        # person filling the form: the words since the control before it, or for a checkbox the words after it.
        def words(nodes) -> str:
            found = []
            for node in nodes:
                if node.tag == _W + "sdt":
                    break
                found.append("".join(t.text or "" for t in node.iter(_W + "t")))
            return found

        before = " ".join("".join(reversed(words(sdt.itersiblings(preceding=True)))).split()).strip(" :\t")
        after = " ".join("".join(words(sdt.itersiblings())).split()).strip(" :\t")
        name = next((label for label in ((before, after) if kind == "checkbox" else (before,)) if 0 < len(label) <= 40), "")
    return name.strip(), kind


def _docx_form_field(begin):
    """An old-style form field, from the mark it begins with: (its name, 'text', None), (name, 'checkbox', whether it
    is checked) or (name, 'dropdown', (the choice shown, every choice))."""
    data = begin.find(_W + "ffData")
    name = (_docx_val(data.find(_W + "name")) or "").strip()
    box, picks = data.find(_W + "checkBox"), data.find(_W + "ddList")
    if box is not None:
        mark = box.find(_W + "checked") if box.find(_W + "checked") is not None else box.find(_W + "default")
        return name, "checkbox", mark is not None and _docx_on(mark)
    if picks is not None:
        choices = [_docx_val(entry) or "" for entry in picks.findall(_W + "listEntry")]
        at = int(_docx_val(picks.find(_W + "result")) or _docx_val(picks.find(_W + "default")) or 0)
        return name, "dropdown", (choices[at] if at < len(choices) else "", choices)
    return name, "text", None


class _DocxReader:
    """Turns the XML of a Word document into the text read_file returns."""

    def __init__(self, doc):
        self.doc = doc
        self.styles = {}
        for style in doc.styles.element.findall(_W + "style"):
            name = _docx_val(style.find(_W + "name")) or ""
            num = style.find(f"{_W}pPr/{_W}numPr")
            self.styles[style.get(_W + "styleId")] = (name, num)
        self.formats = self._list_formats()
        self.counts: dict = {}      # (list, level) -> the number the next item of a numbered list gets
        self.tables = 0
        self.inserted = self.deleted = 0
        self.open_field = self.skip = False     # inside an old-style form field: its text is being collected, or passed over

    def _list_formats(self) -> dict:
        """{list id: {level: 'bullet', 'decimal', 'lowerLetter', ...}} from the document's numbering part."""
        try:
            numbering = self.doc.part.numbering_part.element
        except Exception:
            return {}
        abstract = {a.get(_W + "abstractNumId"): {lvl.get(_W + "ilvl"): _docx_val(lvl.find(_W + "numFmt")) or "decimal" for lvl in a.findall(_W + "lvl")}
                    for a in numbering.findall(_W + "abstractNum")}
        return {num.get(_W + "numId"): abstract.get(_docx_val(num.find(_W + "abstractNumId")), {}) for num in numbering.findall(_W + "num")}

    def inline(self, node, part, boxes: list) -> str:
        out = []
        for child in node:
            tag = child.tag
            if not isinstance(tag, str):
                continue
            if tag == _W + "r":
                for item in child:
                    if item.tag == _W + "t":
                        out.append("" if self.skip else item.text or "")
                    elif item.tag == _W + "tab":
                        out.append("\t")
                    elif item.tag in (_W + "br", _W + "cr"):
                        out.append(" ")
                    elif item.tag == _W + "noBreakHyphen":
                        out.append("-")
                    elif item.tag in (_W + "footnoteReference", _W + "endnoteReference"):
                        out.append(f"[{'end' if 'endnote' in item.tag else 'foot'}note {_docx_val(item, 'id')}]")
                    elif item.tag == _W + "commentReference":
                        out.append(f"[comment {_docx_val(item, 'id')}]")
                    elif item.tag == _W + "fldChar" and item.find(_W + "ffData") is not None:
                        name, kind, held = _docx_form_field(item)
                        if kind == "checkbox":
                            out.append(f'[field "{name}": {"checked" if held else "not checked"}]' if name else ("[x] " if held else "[ ] "))
                        elif kind == "dropdown" and name:
                            out.append(f'[field "{name}": {held[0] or "empty"}; choices: {" / ".join(held[1][:20])}]')
                            self.skip = True             # the field's own text repeats the choice
                        elif name:
                            out.append(f'[field "{name}": ')
                            self.open_field = True
                    elif item.tag == _W + "fldChar" and item.get(_W + "fldCharType") == "end" and (self.open_field or self.skip):
                        if self.open_field:
                            shown = "".join(out[self._last_field(out) + 1:]).strip()
                            del out[self._last_field(out) + 1:]
                            out.append((shown or "empty") + "]")
                        self.open_field = self.skip = False
                    elif self.skip:
                        continue
                    elif item.tag.endswith("}drawing") or item.tag.endswith("}pict") or item.tag.endswith("}AlternateContent"):
                        for described in item.iter("{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr"):
                            if described.get("descr") and next(described.iterancestors(_MC_FALLBACK), None) is None:
                                out.append(f"[picture: {' '.join(described.get('descr').split())}]")
                        boxes += [box for box in item.iter(_W + "txbxContent") if next(box.iterancestors(_MC_FALLBACK), None) is None]
            elif tag == _W + "hyperlink":
                text, rel = self.inline(child, part, boxes), part.rels.get(child.get(_R_ID)) if child.get(_R_ID) else None
                url = rel.target_ref if rel is not None and rel.is_external else ""
                out.append(f"{text} ({url})" if url and url.removeprefix("mailto:") not in text else text)
            elif tag in (_W + "ins", _W + "moveTo"):
                self.inserted += 1
                out.append(self.inline(child, part, boxes))
            elif tag in (_W + "del", _W + "moveFrom"):
                self.deleted += 1
            elif tag == _W + "sdt":
                content = child.find(_W + "sdtContent")
                out.append(self.control(child, self.inline(content, part, boxes) if content is not None else ""))
            elif tag in (_W + "fldSimple", _W + "smartTag", _W + "customXml"):
                out.append(self.inline(child, part, boxes))
            elif tag.endswith("}oMath") or tag.endswith("}oMathPara"):
                out.append("[equation: " + "".join(child.itertext()).strip() + "]")
        return "".join(out)

    @staticmethod
    def _last_field(out: list) -> int:
        return max(i for i, piece in enumerate(out) if piece.startswith('[field "') and piece.endswith(": "))

    def control(self, sdt, text: str) -> str:
        """A content control as the text shows it: by the name fill_docx_template fills it by."""
        name, kind = _docx_control(sdt)
        pr = sdt.find(_W + "sdtPr")
        if not name or kind in ("other", "picture"):
            return text
        text = " ".join(text.split())
        if kind == "checkbox":
            return f'[field "{name}": {"checked" if _docx_on(pr.find(f"{_W14}checkbox/{_W14}checked")) else "not checked"}]'
        if pr.find(_W + "showingPlcHdr") is not None:
            text = "empty"
        if kind == "dropdown":
            choices = [item.get(_W + "displayText") or item.get(_W + "value") or "" for item in pr.iter(_W + "listItem")]
            text += "; choices: " + " / ".join(c for c in choices[:20] if c)
        return f'[field "{name}": {text}]'

    def lead(self, paragraph) -> str:
        """What stands in front of a paragraph's text: '# ' for a heading, '- ' or '1. ' for a list item."""
        ppr = paragraph.find(_W + "pPr")
        name, num = self.styles.get(_docx_val(ppr.find(_W + "pStyle")) if ppr is not None else None, ("", None))
        heading = re.fullmatch(r"(?i)heading (\d)", name)
        if heading:
            return "#" * int(heading.group(1)) + " "
        if ppr is not None and ppr.find(_W + "numPr") is not None:
            num = ppr.find(_W + "numPr")
        list_id = _docx_val(num.find(_W + "numId")) if num is not None else None
        if not list_id or list_id == "0":
            return ""
        level = int(_docx_val(num.find(_W + "ilvl")) or 0)
        if self.formats.get(list_id, {}).get(str(level), "bullet") in ("bullet", "none"):
            return "  " * level + "- "
        for key in [k for k in self.counts if k[0] == list_id and k[1] > level]:
            del self.counts[key]         # a deeper level starts over under each item
        self.counts[(list_id, level)] = self.counts.get((list_id, level), 0) + 1
        return "  " * level + f"{self.counts[(list_id, level)]}. "

    def blocks(self, parent, part, out: list, depth: int = 0) -> None:
        for child in parent:
            if child.tag == _W + "p":
                boxes: list = []
                text = self.inline(child, part, boxes).strip()
                if text:
                    out.append("  " * depth + self.lead(child) + text)
                for box in boxes:
                    inside: list = []
                    self.blocks(box, part, inside, depth)
                    if inside:
                        out.append("  " * depth + "[Text box] " + inside[0].strip())
                        out.extend(inside[1:])
            elif child.tag == _W + "tbl":
                self.tables += 1
                out.append(f"\n[Table {self.tables}]")
                for row in child.iterchildren(_W + "tr"):
                    cells = []
                    for cell in row.iter(_W + "tc"):
                        if next(cell.iterancestors(_W + "tr")) is not row:
                            continue                     # a cell of a table inside this one: read with the cell it is in
                        merge = cell.find(f"{_W}tcPr/{_W}vMerge")
                        inside = []
                        if merge is None or _docx_val(merge) == "restart":      # a cell merged with the one above says it once
                            self.cell(cell, part, inside)
                        cells.append(" / ".join(line.strip() for line in inside if line.strip()))
                    out.append(" | ".join(cells))
                out.append("")
            elif child.tag == _W + "sdt":
                content = child.find(_W + "sdtContent")
                if content is None:
                    continue
                name, kind = _docx_control(child)
                if name and kind not in ("other", "picture") and content.find(_W + "tbl") is None:
                    inside = []
                    self.blocks(content, part, inside, 0)
                    out.append("  " * depth + self.control(child, " / ".join(line.strip() for line in inside)))
                else:
                    self.blocks(content, part, out, depth)
            elif child.tag in (_W + "ins", _W + "moveTo", _W + "customXml", _W + "smartTag"):
                self.blocks(child, part, out, depth)

    def cell(self, cell, part, out: list) -> None:
        """A table cell's text; a table inside it is read flat, its cells apart by ' ; '."""
        for child in cell:
            if child.tag == _W + "tbl":
                flat = []
                for inner in child.iterchildren(_W + "tr"):
                    for held in inner.iterchildren(_W + "tc"):
                        lines: list = []
                        self.cell(held, part, lines)
                        flat += [" ".join(line.split()) for line in lines if line.strip()]
                out.append("; ".join(flat))
            elif child.tag == _W + "sdt" and child.find(_W + "sdtContent") is not None and child.find(f"{_W}sdtContent/{_W}tc") is None:
                self.blocks([child], part, out)
            elif child.tag == _W + "p":
                self.blocks([child], part, out)

    def story(self, label: str, root, part, out: list) -> None:
        inside: list = []
        self.blocks(root, part, inside)
        text = " / ".join(line.strip() for line in inside if line.strip())
        if text:
            out.append(f"[{label}] {text}")

    def read(self) -> str:
        from lxml import etree
        doc, out, seen = self.doc, [], set()
        for n, section in enumerate(doc.sections):
            for label, held in (("Header", section.header), ("Header, first page", section.first_page_header), ("Header, even pages", section.even_page_header)):
                if not held.is_linked_to_previous and id(held.part) not in seen:
                    seen.add(id(held.part))
                    self.story(label, held._element, held.part, out)
        self.blocks(doc.element.body, doc.part, out)
        for section in doc.sections:
            for label, held in (("Footer", section.footer), ("Footer, first page", section.first_page_footer), ("Footer, even pages", section.even_page_footer)):
                if not held.is_linked_to_previous and id(held.part) not in seen:
                    seen.add(id(held.part))
                    self.story(label, held._element, held.part, out)
        for rel in doc.part.rels.values():
            for end, tag, label in (("/footnotes", "footnote", "Footnote"), ("/endnotes", "endnote", "Endnote"), ("/comments", "comment", "Comment")):
                if rel.is_external or not rel.reltype.endswith(end):
                    continue
                part = rel.target_part
                root = part.element if hasattr(part, "element") else etree.fromstring(part.blob)
                for note in root.findall(_W + tag):
                    if _docx_val(note, "type") in ("separator", "continuationSeparator", "continuationNotice"):
                        continue
                    who = f" by {_docx_val(note, 'author')}" if _docx_val(note, "author") else ""
                    self.story(f"{label} {_docx_val(note, 'id')}{who}", note, part, out)
        if self.inserted or self.deleted:
            out.append(f"[Tracked changes that nobody has accepted yet: {self.inserted} insertion{'' if self.inserted == 1 else 's'} (shown above as part of "
                       f"the text) and {self.deleted} deletion{'' if self.deleted == 1 else 's'} (not shown).]")
        return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip("\n")


def _read_docx(target: str) -> str:
    """The text of a Word document in the order it is written: headings, lists, tables where they stand, headers
    and footers, footnotes, comments, text boxes and the fields of a form."""
    return _DocxReader(_open_docx(target)).read()


def _old_office_error(target: str, ext: str) -> str | None:
    """What to say about a file of a kind that cannot be read as text, or None."""
    kind = _OLD_OFFICE.get(ext)
    if kind is None:
        with open(target, "rb") as f:
            if f.read(8) != _OLE_MAGIC:
                return None
        return ("Error: this file is in an old or password-protected Office format that cannot be read. Open it in its program and "
                "save it in the current format without a password.")
    what, program, wanted = kind
    return f"Error: this is {what}, which cannot be read. Open it in {program} and save it as {wanted}, then read that file."


_DOC_READERS = {".xlsx": _read_excel, ".xlsm": _read_excel, ".pdf": _read_pdf, **{ext: _read_docx for ext in WORD_EXTENSIONS},
                ".pptx": lambda target: toolset.slides._read_pptx(target),  # defined with the PowerPoint tools below
                ".msg": lambda target: toolset.emailpdf._read_email_file(target)}  # defined with the email tools below

READ_DEFAULT_CHARS = 10_000              # one read_file call; the rest of a file is reached with start_line or pages
READ_WHOLE_CHARS = 28_000                # one call that asks for the whole file (the note it may end with still fits a result)
MAX_READ_FILE_BYTES = 50 * 1024 * 1024   # a text file is read whole to count its lines; larger ones are refused
LINE_NUMBER_PREFIX = re.compile(r"^ *\d+│ ?", re.MULTILINE)   # what a numbered read puts in front of each line


def _number_lines(lines: list[str], first: int) -> str:
    width = max(len(str(first + len(lines) - 1)), 4)
    return "\n".join(f"{n:>{width}}│ {line}" for n, line in enumerate(lines, start=first))


def _slice_lines(text: str, start_line: int, end_line: int, max_chars: int, again: str = "") -> str:
    """The part of text a read returns: whole lines from start_line (1-based) to end_line, cut at max_chars.
    A read that names lines is numbered. A read that stops short says where, and how to ask for what follows;
    `again` is what else to repeat in that call (pages, sheet)."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()   # a final newline is not one more line
    total = len(lines)
    numbered = bool(start_line or end_line)
    first = max(start_line, 1)
    if not total and not numbered:
        return ""
    if first > total:
        return f"Error: start_line {first} is past the end: there {'is' if total == 1 else 'are'} {total:,} line{'' if total == 1 else 's'}."
    last = min(end_line, total) if end_line else total
    if last < first:
        return f"Error: end_line {end_line} is before start_line {first}."
    taken, used = [], 0
    for line in lines[first - 1:last]:
        cost = len(line) + 1
        if taken and used + cost > max_chars:
            break
        taken.append(line)
        used += cost
    shown_last = first + len(taken) - 1
    cut_inside = len(taken) == 1 and len(taken[0]) > max_chars   # one line longer than a whole read
    if cut_inside:
        taken[0] = taken[0][:max_chars]
    body = _number_lines(taken, first) if numbered else "\n".join(taken)
    if cut_inside:
        return body + (f"\n... [Line {first} is longer than one read ({max_chars:,} characters): only the part above was read. "
                       + (f"The lines after it: start_line={first + 1}{again}. " if first < last else "")
                       + "Tell the user which part you used.]")
    if shown_last < last:
        return body + (f"\n... [Showing lines {first:,}-{shown_last:,} of {total:,}: only the part above was read. Call read_file "
                       f"again with start_line={shown_last + 1}{again} for what follows. Tell the user which part you used.]")
    if numbered and (first > 1 or last < total):
        return body + f"\n[Lines {first:,}-{last:,} of {total:,}.]"
    return body if numbered or not text.endswith("\n") else body + "\n"   # a whole file comes back as it is


@toolset.registry.tool(
    "Reading file",
    path="Relative or absolute path to the file to read.",
    start_line="First line to read (1 is the first). Use it to go on where an earlier read stopped, or to read around a search hit.",
    end_line="Last line to read. Leave out to read as far as one call allows.",
    pages="PDF only: pages to read, like '3-7' or '12'.",
    sheet="Excel only: the sheet to read (default: the first, when range is given).",
    range="Excel only: the cells to read, like 'A1:F200'.",
    whole="True when you need all of a long file at once (to summarize or rewrite it): one call then returns up to "
          "28,000 characters. Leave it out when you are looking for something in the file.",
)
def read_file(path: str, start_line: int = 0, end_line: int = 0, pages: str = "", sheet: str = "", range: str = "",
              whole: bool = False, max_chars: int = 0) -> str:
    """Read a file on the user's local PC: plaintext, code, CSV, Excel (.xlsx/.xlsm), PDF, Word (.docx, .dotx, .docm), PowerPoint
    (.pptx), and saved Outlook emails (.msg). One call returns about the first 10,000 characters of a long file
    and says how to read on. A read that names lines shows line numbers; they are not part of the file."""
    try:
        target, err = security.paths._resolve_model_path(path)
        if err:
            return err
        if not os.path.exists(target):
            return f"Error: File not found: {path}"
        if not os.path.isfile(target):
            return f"Error: Path is not a file: {path}.{security.paths._skill_read_hint(target)}"
        if security.paths._is_sensitive_canon(target, reading=True):
            return (f"Security Error: '{path}' matches a protected secrets or deny-list pattern and will not be read."
                    f"{security.paths._skill_read_hint(target)}")
        phi_err = security.paths._check_phi_guardrail(target)
        if phi_err:
            return phi_err
        if not security.paths._confirm_outside_workspace(target, "Read file"):
            return "Operation aborted: User did NOT approve reading a file outside the working directory."
        ext = os.path.splitext(target)[1].lower()
        gate = toolset.outlook._dev_mode_gate("the text of a saved email") if ext == ".msg" else toolset.outlook._dev_mode_file_gate()
        if gate:
            return gate
        try:
            start_line, end_line = max(int(start_line or 0), 0), max(int(end_line or 0), 0)
            max_chars = max(int(max_chars), 1) if max_chars else (READ_WHOLE_CHARS if whole is True else READ_DEFAULT_CHARS)
        except (TypeError, ValueError):
            return "Error: start_line and end_line must be whole numbers."
        pages, sheet, cells = str(pages or "").strip(), str(sheet or "").strip(), str(range or "").strip()
        if pages and ext != ".pdf":
            return "Error: 'pages' is for PDF files. For this file use start_line and end_line."
        if (sheet or cells) and ext not in (".xlsx", ".xlsm"):
            return "Error: 'sheet' and 'range' are for Excel files. For this file use start_line and end_line."

        security.permissions._OUTSIDE_TEXT["returned"] = True   # from here on, what comes back may be the file's own words
        again = ""
        try:
            if ext == ".pdf" and not (start_line or end_line):
                # page by page, stopping once one call's worth is read: the usual way through a long PDF
                content, done, left, total = _read_pdf(target, pages, budget=max_chars)
                phi_err = security.paths._check_phi_guardrail(target, content)
                if phi_err:
                    return phi_err
                if len(content) > max_chars + 200:   # a single page longer than one read: fall back to lines
                    return _slice_lines(content, 0, 0, max_chars, f' and pages="{_page_spans(done)}"') + (
                        f"\n[The pages after that: pages=\"{_page_spans(left)}\".]" if left else "")
                if left:
                    content += (f"\n... [Showing page{'s' if len(done) != 1 else ''} {_page_spans(done)} of {total}: only the part above "
                                f"was read. Call read_file again with pages=\"{_page_spans(left)}\" for what follows. "
                                "Tell the user which part you used.]")
                return content
            if ext == ".pdf":
                content = _read_pdf(target, pages)
                again = f' and pages="{pages}"' if pages else ""
            elif ext in (".xlsx", ".xlsm"):
                content = _read_excel(target, sheet, cells)
                again = "".join(f' and {k}="{v}"' for k, v in (("sheet", sheet), ("range", cells)) if v)
            elif ext in _DOC_READERS:
                content = _DOC_READERS[ext](target)
            else:
                unreadable = _old_office_error(target, ext)
                if unreadable:
                    return unreadable
                if os.path.getsize(target) > MAX_READ_FILE_BYTES:
                    return (f"Error: '{path}' is larger than {MAX_READ_FILE_BYTES // (1024 * 1024)} MB, too large to read. "
                            "Use search_files to find the part you need.")
                with toolset.textio._open_text_lenient(target) as f:
                    content = f.read()
        except ValueError as e:
            return f"Error: {e}"

        phi_err = security.paths._check_phi_guardrail(target, content)
        if phi_err:
            return phi_err
        return _slice_lines(content, start_line, end_line, max_chars, again)
    except Exception as e:
        return f"Error reading file '{path}': {e}"
