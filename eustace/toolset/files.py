"""Tools for local files: listing, reading, and writing."""

import datetime
import importlib
import importlib.util
import os
import re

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
    "description": "A chart: type (bar, stacked, pie, column, line or scatter), title, labels, and values for one series "
                   "or series ([{name, values}]) for several. For a Gantt chart: type gantt, labels (the steps), and start and "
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
        return None, f"Error: {where} needs a type: bar, stacked, pie, column, line, scatter or gantt."
    spec, problem = toolset.charts.chart_spec(**raw)
    return (spec, None) if spec else (None, problem.replace("Error: ", f"Error: {where}: ", 1))


def _chart_table(spec: dict) -> list[list]:
    """The chart's numbers as the rows of a sheet: a header row, then one row a label (or a point's x) with a
    column for each series."""
    series = spec["series"]
    if spec["type"] == "gantt":   # the bar of a step is its days, laid after its start
        return [["Step", "Start", "Days", "End"]] + [list(row) for row in zip(spec["labels"], spec["start"], series[0]["values"], spec["end"])]
    if spec["type"] == "scatter":
        xs = sorted({x for s in series for x, _ in s["values"]})
        ys = [dict(s["values"]) for s in series]
        return [["x"] + [s["name"] or "y" for s in series]] + [[x] + [y.get(x) for y in ys] for x in xs]
    count = max(len(s["values"]) for s in series)
    labels = spec["labels"] if len(spec["labels"]) == count else [str(n + 1) for n in range(count)]
    return [[""] + [s["name"] or spec["title"] or "Value" for s in series]] + \
           [[labels[i]] + [s["values"][i] if i < len(s["values"]) else None for s in series] for i in range(count)]


_GANTT_DAY_FORMAT = "d mmm"
_GANTT_BAR_COLOR = "338CED"   # the first of toolset.charts.CHART_COLORS, the bars' color in the window


def _excel_day(iso: str) -> int:
    """The number Excel and PowerPoint keep for a date."""
    return (datetime.date.fromisoformat(iso) - datetime.date(1899, 12, 30)).days


def _chart_number_format(unit: str) -> str:
    return {"$": '"$"#,##0', "€": '"€"#,##0', "£": '"£"#,##0', "¥": '"¥"#,##0', "%": '0"%"'}.get(unit, "General")


_XL_CHART_ROWS = 18   # the rows a chart 8.5 cm tall covers at Excel's usual row height


def _xl_add_chart(openpyxl, ws, spec: dict) -> str:
    """Writes the chart's numbers under whatever the sheet holds and puts one of Excel's own charts beside them.
    Returns where, for the tool's answer."""
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference, ScatterChart, Series
    table = _chart_table(spec)
    top = ws.max_row + 2 if any(c.value is not None for row in ws.iter_rows() for c in row) else 1
    for earlier in ws._charts:   # clear of the charts already on the sheet, each about _XL_CHART_ROWS rows tall
        start = getattr(getattr(earlier.anchor, "_from", None), "row", None)
        if isinstance(start, int):
            top = max(top, start + 1 + _XL_CHART_ROWS + 1)
    for r, row in enumerate(table):
        for c, value in enumerate(row):
            cell = ws.cell(row=top + r, column=c + 1)
            if r and spec["type"] == "gantt" and c:   # real dates and a formula, so the bar follows a date the user changes
                cell.value, cell.number_format = (f"=D{top + r}-B{top + r}+1", "0") if c == 2 else (datetime.date.fromisoformat(value), "d mmm yyyy")
                continue
            toolset.tracker._xl_set(cell, value)   # a label is text, also when it starts with "="
            if r and c:
                cell.number_format = _chart_number_format(spec["unit"])
    last, columns, kind = top + len(table) - 1, len(table[0]), spec["type"]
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
        for column, least in (("A", min(max(len(label) for label in spec["labels"]) + 2, 40)), ("B", 13), ("D", 13)):   # a date in a narrow column shows as ###
            ws.column_dimensions[column].width = max(ws.column_dimensions[column].width or 0, least)
        drawing.y_axis.scaling.min, drawing.y_axis.scaling.max = _excel_day(min(spec["start"])), _excel_day(max(spec["end"])) + 1
        drawing.y_axis.number_format, drawing.legend = _GANTT_DAY_FORMAT, None
        drawing.height = min(max(8.5, 0.7 * (len(table) - 1) + 3), 20)
    elif kind == "scatter":
        drawing = ScatterChart()
        drawing.style = 13
        xs = Reference(ws, min_col=1, min_row=top + 1, max_row=last)
        for c in range(2, columns + 1):
            one = Series(Reference(ws, min_col=c, min_row=top, max_row=last), xs, title_from_data=True)
            one.marker.symbol, one.graphicalProperties.line.noFill = "circle", True
            drawing.series.append(one)
    else:
        drawing = PieChart() if kind == "share" else LineChart() if kind in ("line", "spark") else BarChart()
        if isinstance(drawing, BarChart):
            drawing.type = "col" if kind == "column" else "bar"
            if kind == "stacked":
                drawing.grouping, drawing.overlap = "stacked", 100
            if drawing.type == "bar":
                drawing.x_axis.scaling.orientation = "maxMin"   # the first label at the top, as in the sheet
        drawing.add_data(Reference(ws, min_col=2, max_col=2 if kind == "share" else columns, min_row=top, max_row=last), titles_from_data=True)
        drawing.set_categories(Reference(ws, min_col=1, min_row=top + 1, max_row=last))
    if kind != "share":
        drawing.x_axis.delete = drawing.y_axis.delete = False   # the library leaves the axes out otherwise
    if columns == 2 and kind != "share":
        drawing.legend = None
    drawing.title = spec["title"] or None
    drawing.width, drawing.height = (24, drawing.height) if kind == "gantt" else (16, 8.5)
    anchor = f"{openpyxl.utils.get_column_letter(columns + 2)}{top}"
    ws.add_chart(drawing, anchor)
    return f"data in A{top}:{openpyxl.utils.get_column_letter(columns)}{last}, chart at {anchor}"


def _pptx_add_chart(slide, spec: dict, left: int, top: int, width: int, height: int, titled: bool) -> None:
    """Puts one of PowerPoint's own charts on the slide. titled: the slide's title already says what it shows."""
    data_module, XL, LEGEND = _need("pptx.chart.data", toolset.slides.PPTX_FEATURE), _need("pptx.enum.chart", toolset.slides.PPTX_FEATURE).XL_CHART_TYPE, \
        _need("pptx.enum.chart", toolset.slides.PPTX_FEATURE).XL_LEGEND_POSITION
    kind, series = spec["type"], spec["series"]
    if kind == "gantt":   # as in a workbook (_xl_add_chart): each step's days stacked on its start, which is not drawn
        data = data_module.CategoryChartData(number_format=_GANTT_DAY_FORMAT)
        data.categories = spec["labels"]
        data.add_series("Start", [_excel_day(day) for day in spec["start"]])
        data.add_series("Days", series[0]["values"], number_format="General")
    elif kind == "scatter":
        data = data_module.XyChartData()
        for s in series:
            points = data.add_series(s["name"] or "y")
            for x, y in s["values"]:
                points.add_data_point(x, y)
    else:
        table = _chart_table(spec)
        data = data_module.CategoryChartData(number_format=_chart_number_format(spec["unit"]))
        data.categories = [row[0] for row in table[1:]]
        for c in range(1, 2 if kind == "share" else len(table[0])):
            data.add_series(table[0][c], [row[c] for row in table[1:]])
    style = {"bar": XL.BAR_CLUSTERED, "stacked": XL.BAR_STACKED, "share": XL.PIE, "column": XL.COLUMN_CLUSTERED,
             "line": XL.LINE_MARKERS, "spark": XL.LINE, "scatter": XL.XY_SCATTER, "gantt": XL.BAR_STACKED}[kind]
    drawing = slide.shapes.add_chart(style, left, top, width, height, data).chart
    drawing.has_title = bool(spec["title"]) and not titled
    if drawing.has_title:
        drawing.chart_title.text_frame.text = spec["title"]
    drawing.has_legend = kind == "share" or len(series) > 1
    if kind == "gantt":
        plot, days = drawing.plots[0], drawing.value_axis
        plot.overlap, plot.gap_width = 100, 60
        plot.series[0].format.fill.background()
        plot.series[1].format.fill.solid()
        plot.series[1].format.fill.fore_color.rgb = _need("pptx.dml.color", toolset.slides.PPTX_FEATURE).RGBColor.from_string(_GANTT_BAR_COLOR)
        days.minimum_scale, days.maximum_scale = _excel_day(min(spec["start"])), _excel_day(max(spec["end"])) + 1
        days.tick_labels.number_format, days.tick_labels.number_format_is_linked = _GANTT_DAY_FORMAT, False
        drawing.category_axis.reverse_order = True
    if drawing.has_legend:
        drawing.legend.position, drawing.legend.include_in_layout = LEGEND.BOTTOM, False
    if kind == "share":
        drawing.plots[0].has_data_labels = True
        labels = drawing.plots[0].data_labels
        labels.show_percentage, labels.show_value, labels.number_format, labels.number_format_is_linked = True, False, "0%", False
    elif kind in ("bar", "stacked"):
        drawing.category_axis.reverse_order = True   # the first label at the top
        if kind == "bar" and len(series) == 1:
            drawing.plots[0].has_data_labels = True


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


def _excel_row(row) -> str:
    return " | ".join("" if cell is None else str(cell).strip() for cell in row)


def _excel_sheet_name(wb, sheet: str) -> str:
    """The workbook's own name for the sheet the model named (case does not count); the first sheet for no name."""
    name = sheet.strip() or wb.sheetnames[0]
    match = next((n for n in wb.sheetnames if n == name), None) or next((n for n in wb.sheetnames if n.lower() == name.lower()), None)
    if match is None:
        raise ValueError(f"no sheet named '{sheet}'. Sheets: {', '.join(wb.sheetnames)}")
    return match


def _read_excel(target: str, sheet: str = "", cells: str = "") -> str:
    """Sheets and rows of an .xlsx file as Markdown-style tables. With no sheet and no range: every sheet, up to
    EXCEL_OVERVIEW_ROWS rows each. With either: that sheet (default the first) in full or just the range, each row
    led by its number (R12), so empty rows that are left out do not shift what the model counts."""
    openpyxl = _need("openpyxl", "Excel support")
    wb = openpyxl.load_workbook(target, data_only=True, read_only=True)
    try:
        if not sheet and not cells:
            out = []
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                out.append(f"### Sheet: {sheet_name}")
                rows_added = 0
                for row in ws.iter_rows(values_only=True):
                    if any(cell is not None for cell in row):
                        out.append(_excel_row(row))
                        rows_added += 1
                        if rows_added >= EXCEL_OVERVIEW_ROWS:
                            out.append(f"... [Sheet cut off at {EXCEL_OVERVIEW_ROWS} rows. To read further, call read_file "
                                       f"with sheet=\"{sheet_name}\" and a range such as \"A{EXCEL_OVERVIEW_ROWS + 1}:Z{EXCEL_OVERVIEW_ROWS * 2}\".]")
                            break
                out.append("")
            return "\n".join(out)
        match = _excel_sheet_name(wb, sheet)
        ws = wb[match]
        bounds = {}
        if cells.strip():
            try:
                min_col, min_row, max_col, max_row = openpyxl.utils.cell.range_boundaries(cells.strip().upper())
            except Exception:
                raise ValueError(f"'{cells}' is not a cell range. Write it like A1:F200.") from None
            bounds = {k: v for k, v in (("min_col", min_col), ("min_row", min_row), ("max_col", max_col), ("max_row", max_row)) if v}
        first = bounds.get("min_row", 1)
        out = [f"### Sheet: {match}" + (f" (range {cells.strip().upper()})" if cells.strip() else "")]
        for n, row in enumerate(ws.iter_rows(values_only=True, **bounds), start=first):
            if any(cell is not None for cell in row):
                out.append(f"R{n}: {_excel_row(row)}")
        if len(out) == 1:
            out.append("(no values there)")
        return "\n".join(out)
    finally:
        wb.close()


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


def _read_docx(target: str) -> str:
    """Extracts paragraphs and tables from a .docx Word document."""
    doc = _need("docx", "Word support").Document(target)
    out = []
    for p in doc.paragraphs:
        if p.text.strip():
            out.append(p.text)
    for t_idx, table in enumerate(doc.tables, start=1):
        out.append(f"\n[Table {t_idx}]")
        for row in table.rows:
            out.append(" | ".join(cell.text.strip() for cell in row.cells))
    return "\n".join(out)


_DOC_READERS = {".xlsx": _read_excel, ".xlsm": _read_excel, ".pdf": _read_pdf, ".docx": _read_docx,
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
    """Read a file on the user's local PC: plaintext, code, CSV, Excel (.xlsx/.xlsm), PDF, Word (.docx), PowerPoint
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
