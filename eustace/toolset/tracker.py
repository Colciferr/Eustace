"""Excel tables inside a layout: insert_tracker_row, update_tracker_row."""

import copy
from datetime import datetime
import importlib.util
import io
import json
import math
import os
import re
import typing
import warnings
import zipfile
from rich.markup import escape

import eustace.toolset.office  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, security, toolset

# =====================================================================
# EXCEL TABLES INSIDE A LAYOUT: insert_tracker_row, update_tracker_row
#
# A project tracker sheet is a table inside a layout: often a banner in row 1, a row of column headers, the data
# rows, sometimes a totals row, a blank spacer row and a merged banner at the bottom, sometimes with a second table
# under the first.
# Appending to such a sheet lands below the footer, and a row number counted from a listing that leaves blank
# rows out lands on the wrong row. These two tools take no row numbers. They find the table by its column
# headers and a row by what is in it, move whatever is below a new row down intact, and compare the workbook
# they are about to save with the one they opened before the file on disk is touched.
# =====================================================================

XL_FEATURE = "Excel support"
XL_MAX_ROW = 1048576
XL_MAX_COLUMN = 16384
XL_MAX_SCAN_ROWS = 20000      # a sheet longer than this is not a tracker; reading every cell of it would take minutes
XL_MAX_CHANGES = 50           # rows per call
XL_MAX_CELL_CHARS = 32767     # Excel's limit; the library cuts longer text off without saying so
_XL_BANNER_RE = re.compile(r"(cui|controlled unclassified information|unclassified|for official use only|fouo)(\s*//.*)?")
_XL_A1_RE = re.compile(r"\$?[A-Za-z]{1,3}\$?\d{1,7}(:\$?[A-Za-z]{1,3}\$?\d{1,7})?|\$?\d{1,7}:\$?\d{1,7}")
_XL_RELATIVE_ROW_RE = re.compile(r"(?<![$\w])\$?[A-Za-z]{1,3}\d")
_XL_FORMULA = object()        # stands for any formula when two versions of a workbook are compared
_XL_MONTHS = {m: n for n, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), start=1)}
_XL_SLASH_DATE_RE = re.compile(r"(?P<m>\d{1,2})[/.](?P<d>\d{1,2})[/.](?P<y>\d{4}|\d{2})(?!\d)")    # 11/5/2026, 25.12.2026
_XL_DATE_RES = [_XL_SLASH_DATE_RE if p is None else re.compile(p) for p in (
    r"(?P<y>\d{4})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})(?!\d)",                    # 2026-11-05
    r"(?P<y>\d{4})(?P<m>\d{2})(?P<d>\d{2})(?!\d)",                                  # 20261105
    r"(?P<d>\d{1,2})[-\s]*(?P<mon>[A-Za-z]{3,9})\.?[-\s,]*(?P<y>\d{4}|\d{2})(?!\d)",  # 5 Nov 2026, 05-Nov-26
    r"(?P<mon>[A-Za-z]{3,9})\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<y>\d{4})(?!\d)",  # Nov 5, 2026
    None,
    r"(?P<mon>[A-Za-z]{3,9})\.?,?\s+(?P<y>\d{4})(?!\d)",                            # Nov 2026
)]


class _XlTable(typing.NamedTuple):
    header: int             # the row of column headers
    last: int               # the last data row; the header row itself when the table is empty
    cols: dict              # header text as compared (_xl_norm) -> column number
    names: dict             # column number -> header text as written
    totals: int = 0         # rows right under the last data row that add the table up


def _xl_norm(value) -> str:
    """Text as these tools compare it: case and spacing do not count."""
    return " ".join(str(value).split()).casefold()


def _xl_text(value) -> str:
    """A cell value as shown to the model and the user."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d" if (value.hour, value.minute, value.second) == (0, 0, 0) else "%Y-%m-%d %H:%M")
    return "" if value is None else " ".join(str(value).split())


def _xl_date(value, day_first: bool = False) -> datetime | None:
    """The date a cell or a value from the model stands for, however it is written, or None. 3/4/2026 is March 4th,
    or April 3rd with day_first (the column shows its dates that way); 25/12/2026 is read the only way it can be."""
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    text = re.sub(r"^[A-Za-z]{3,9}\.?,\s*", "", value.strip())     # "Mon, 5 Nov 2026"
    for pattern in _XL_DATE_RES:
        m = pattern.match(text)
        if not m:
            continue
        parts = m.groupdict()
        month = _XL_MONTHS.get(parts["mon"][:3].lower()) if "mon" in parts else int(parts["m"])
        year = int(parts["y"]) + (2000 if len(parts["y"]) == 2 else 0)
        clock = re.match(r"[\sT,@]*(\d{1,2}):?(\d{2})(?!\d)", text[m.end():])
        day = int(parts.get("d") or 1)
        ways = [(month, day)]
        if pattern is _XL_SLASH_DATE_RE:
            ways = [(day, month), (month, day)] if day_first else [(month, day), (day, month)]
        for month, day in ways:
            try:
                return datetime(year, month, day, *(map(int, clock.groups()) if clock else ()))
            except (TypeError, ValueError):   # not a month name, or the 31st of a short month: try the next way of reading it
                continue
    return None


_XL_PLAIN_NUMBER_RE = re.compile(r"-?(0|[1-9]\d{0,14})(\.\d+)?")           # no leading zeros ("00123" is an ID) and no more digits than Excel keeps
_XL_MONEY_RE = re.compile(r"(-?)\(?[$€£¥]?\s?(-?)(\d{1,3}(,\d{3})+|\d+)(\.\d+)?\s?(%?)\)?")
_XL_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}([ T]\d{1,2}:\d{2}(:\d{2})?)?")


def _xl_number(text: str):
    """The number a person means by '1,200', '$1,200.50', '45%' or '(300)', or None."""
    m = _XL_MONEY_RE.fullmatch(text.strip())
    if not m:
        return None
    digits = m.group(3).replace(",", "") + (m.group(5) or "")
    value = float(digits) if m.group(5) else int(digits)
    if m.group(1) or m.group(2) or (text.strip().startswith("(") and text.strip().endswith(")")):
        value = -value
    return value / 100 if m.group(6) else value


def _xl_value(new, like=None, day_first: bool = False):
    """What to store for a value the model sent, the way Excel takes what a person types: a date where the cell it
    replaces or sits under holds a date, a number where that one holds a number ('$1,200' and '45%' included),
    and text where it holds text. Where there is nothing to go by, a plain number is a number and a date written
    2026-12-07 is a date; '00123' and everything else stays text. Empty text is an empty cell."""
    if new is None or isinstance(new, (bool, int, float)):
        return new
    text = new if isinstance(new, str) else json.dumps(new, ensure_ascii=False)
    text = toolset.files._need("openpyxl.cell.cell", XL_FEATURE).ILLEGAL_CHARACTERS_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    if not text.strip():
        return None
    if len(text) > XL_MAX_CELL_CHARS:
        raise ValueError(f"a cell holds at most {XL_MAX_CELL_CHARS} characters; one value has {len(text)}")
    if isinstance(like, datetime) and _xl_date(text, day_first):
        return _xl_date(text, day_first)
    if isinstance(like, (int, float)) and not isinstance(like, bool) and _xl_number(text) is not None:
        return _xl_number(text)
    if like is None and _XL_PLAIN_NUMBER_RE.fullmatch(text.strip()):
        return float(text) if "." in text else int(text)
    if like is None and _XL_ISO_DATE_RE.fullmatch(text.strip()) and _xl_date(text.strip()):
        return _xl_date(text.strip())
    return text


def _xl_same(held, wanted) -> bool:
    """Whether a cell holds what the model named, for finding a row: text without regard to case and spacing, a date
    however it is written, a number by its value."""
    if _xl_norm(_xl_text(held)) == _xl_norm(wanted):
        return True
    if isinstance(held, datetime):
        return _xl_date(str(wanted)) == held
    if isinstance(held, (int, float)) and not isinstance(held, bool):
        try:
            return float(wanted) == held
        except (TypeError, ValueError):
            return False
    return False


def _xl_rows(ws) -> dict:
    """{row: {column: value}} for every cell of a sheet that holds something. Only the cells the file has are looked
    at: a sheet formatted down to its last row costs no more than its values do."""
    rows: dict = {}
    for (row, column), cell in sorted(ws._cells.items()):
        if cell.value is not None and str(cell.value).strip():
            rows.setdefault(row, {})[column] = cell.value
    return rows


def _xl_banner(rows: dict) -> str:
    """The text of the sheet's first row when that row holds one thing only (a banner), as compared."""
    top = rows.get(1, {})
    return _xl_norm(next(iter(top.values()))) if len(top) == 1 else ""


def _xl_is_banner(cells: dict, banner: str = "") -> bool:
    """A row that holds nothing but a marking, or nothing but the text of the sheet's first row."""
    if len(cells) != 1:
        return False
    text = _xl_norm(next(iter(cells.values())))
    return bool(_XL_BANNER_RE.fullmatch(text)) or (bool(banner) and text == banner)


_XL_TOTAL_WORD_RE = re.compile(r"(grand |sub)?totals?\b|sum\b", re.IGNORECASE)
_XL_TOTAL_FORMULA_RE = re.compile(r"\b(SUM|SUBTOTAL|AGGREGATE|COUNT[A-Z]*|AVERAGE[A-Z]*)\(", re.IGNORECASE)


def _xl_is_totals(cells: dict) -> bool:
    """A row that sums up the rows above it: it adds them up with a formula, and is not itself one of them."""
    texts = [v for _, v in sorted(cells.items()) if isinstance(v, str)]
    adds_up = any(v.startswith("=") and _XL_TOTAL_FORMULA_RE.search(v) for v in texts)
    return adds_up and (len(cells) <= 2 or any(_XL_TOTAL_WORD_RE.match(v.strip()) for v in texts if not v.startswith("=")) or
                        sum(v.startswith("=") and bool(_XL_TOTAL_FORMULA_RE.search(v)) for v in texts) >= 2)


_XL_TALL_RANGE_RE = re.compile(r"\$?[A-Za-z]{1,3}\$?(\d{1,7}):\$?[A-Za-z]{1,3}\$?(\d{1,7})")
_XL_WHOLE_COLUMN_RE = re.compile(r"\w\[(?!@|\[?#)[^\]@]*\]")      # Actions[Budget]: a whole column of an Excel table, not this row's cell


def _xl_sums_above(cells: dict, row: int, top: int) -> bool:
    """Whether a formula in this row takes in rows above it, from row `top` on: what makes a totals row the total of
    the table and not a data row that adds up its own cells."""
    for value in cells.values():
        if isinstance(value, str) and value.startswith("="):
            if _XL_WHOLE_COLUMN_RE.search(value):
                return True
            for m in _XL_TALL_RANGE_RE.finditer(value):
                first, last = sorted(map(int, m.groups()))
                if first < last and top <= last < row:
                    return True
    return False


def _xl_line(table: _XlTable, cells: dict) -> str:
    """One row of a table the way read_file shows it."""
    return " | ".join(_xl_text(cells.get(c)) for c in range(min(table.names), max(table.names) + 1))


def _xl_find_table(rows: dict, wanted: list[str], section: str = "") -> _XlTable:
    """The table whose header row has every column in `wanted`; below the first cell containing `section` when
    one is given. ValueError says what the model has to change when there is no such table, or more than one."""
    start = 0
    if section.strip():
        start = next((r for r in sorted(rows) if any(_xl_norm(section) in _xl_norm(v) for v in rows[r].values())), None)
        if start is None:
            raise ValueError(f"no cell on this sheet contains the section title '{section}'")
    keys = {_xl_norm(w): w for w in wanted}
    found, closest = [], (0, 0)
    for r in sorted(rows):
        heads = [_xl_norm(v) for v in rows[r].values()]
        hits = sum(k in heads for k in keys)
        if r > start and hits == len(keys):
            found.append(r)
        elif r > start:
            closest = max(closest, (hits, -r))
    if not found:
        r = -closest[1]
        if not closest[0]:
            raise ValueError("no row of column headers on this sheet has " + ", ".join(f"'{w}'" for w in wanted))
        heads = [_xl_norm(v) for v in rows[r].values()]
        missing = ", ".join(f"'{w}'" for k, w in keys.items() if k not in heads)
        raise ValueError(f"no header row has all of these columns. Row {r} has: {' | '.join(_xl_text(v) for _, v in sorted(rows[r].items()))}; it has no column {missing}")
    if len(found) > 1 and not section.strip():
        raise ValueError(f"{len(found)} tables on this sheet have these columns (header rows {', '.join(map(str, found))}). "
                         "Pass 'section' with the title written above the one you mean")
    header = found[0]
    names = {c: _xl_text(v) for c, v in sorted(rows[header].items())}
    # A header row can hold more than this table: another table or a figure beside it, past a column with no header.
    # The table is the unbroken run of headers around the columns asked for.
    asked = [c for c, name in names.items() if _xl_norm(name) in keys]
    left, right = min(asked), max(asked)
    while left - 1 in names:
        left -= 1
    while right + 1 in names:
        right += 1
    names = {c: name for c, name in names.items() if left <= c <= right}
    cols: dict = {}
    for c, name in names.items():
        if _xl_norm(name) in cols and _xl_norm(name) in keys:
            raise ValueError(f"the header row ({header}) has two columns named '{name}'")
        cols.setdefault(_xl_norm(name), c)
    # The data rows run to the first row that is blank under these headers (a note out to the side of the spacer
    # row does not make it a data row) or holds a banner.
    banner, last = _xl_banner(rows), header
    while (under := {c: v for c, v in rows.get(last + 1, {}).items() if min(names) <= c <= max(names)}) and not _xl_is_banner(under, banner):
        last += 1
    # Rows at the foot of the table that add it up are not data: a new row goes above them.
    totals = 0
    while last > header and _xl_is_totals(under := {c: v for c, v in rows[last].items() if min(names) <= c <= max(names)}) \
            and _xl_sums_above(under, last, header + 1):
        last, totals = last - 1, totals + 1
    return _XlTable(header, last, cols, names, totals)


def _xl_layout_notes(rows: dict, table: _XlTable) -> list[str]:
    """Where the table and the banners now are, and anything about the layout a person should look at."""
    banner = _xl_banner(rows)
    banners = [r for r in sorted(rows) if _xl_is_banner(rows[r], banner)]
    data = f"data rows {table.header + 1} to {table.last}" if table.last > table.header else "no data rows"
    notes = [f"Table: header row {table.header}, {data}."]
    end = table.last + table.totals
    if table.totals:
        notes.append(f"Totals row: row {end}." if table.totals == 1 else f"Totals rows: {table.last + 1} to {end}.")

    def under(r: int) -> dict:
        return {c: v for c, v in rows.get(r, {}).items() if min(table.names) <= c <= max(table.names)}

    # A blank row inside the data ends the table as far as these tools can tell. Say so when more entries follow it.
    more = under(end + 2)
    if not under(end + 1) and len(more) >= 2 and not _xl_is_banner(more, banner) and \
            not {_xl_norm(v) for v in more.values()} <= {_xl_norm(n) for n in table.names.values()}:
        stop = end + 2
        while len(under(stop + 1)) >= 1 and not _xl_is_banner(under(stop + 1), banner):
            stop += 1
        notes.append(f"Check the layout: row {end + 1} is blank and rows {end + 2} to {stop} below it hold more entries under these "
                     f"columns. The table was taken to end at row {end}; if those rows belong to it, remove the blank row in Excel.")
    footer = next((r for r in banners if r > end), None)
    if footer is None:
        return notes
    below = [r for r in rows if r > footer and r not in banners]
    between = [r for r in rows if end < r < footer and under(r)]
    notes.append(f"Footer banner: row {footer}.")
    if not between and footer - end != 2:
        notes.append(f"Check the layout: {footer - end - 1} blank rows between the table and the footer banner (one is usual).")
    if footer != banners[-1]:
        notes.append(f"Check the layout: more than one banner row below the table (rows {', '.join(str(r) for r in banners if r > table.last)}).")
    if below:
        notes.append(f"Check the layout: rows {min(below)} to {max(below)} hold content below the footer banner.")
    return notes


def _xl_shift_coord(coord: str, idx: int, n: int, grow: int = 0) -> str:
    """A cell range as it is after n rows are inserted before row idx: moved down when it starts at or below idx,
    stretched when idx falls inside it. grow is a row next to the new ones, numbered as before the insert; a range
    that ends or starts on that row stretches over the new rows as well, which is how a new row gets the dropdowns
    and conditional formats of its neighbor. Whole-column ranges come back as they are."""
    try:
        cr = toolset.files._need("openpyxl.worksheet.cell_range", XL_FEATURE).CellRange(coord)
    except Exception:
        return coord
    first, last = cr.min_row, cr.max_row
    if first >= idx:
        first, last = (first if grow == first == idx else first + n), last + n
    elif last >= idx or grow == last:
        last += n
    cr.min_row, cr.max_row = first, min(last, XL_MAX_ROW)
    return cr.coord


def _xl_shift_formula(formula: str, home: bool, title: str, idx: int, n: int, grow: int = 0, own: int = 0,
                      stretched: list | None = None) -> str:
    """A formula with every reference to row idx or below of sheet `title` moved down n rows, which is what Excel
    does to formulas when rows are inserted. home: the formula sits on that sheet, so a bare A5 means that sheet.
    grow is the row next to the new ones (see _xl_shift_coord): a range of several rows that ends or starts on it
    is stretched over the new rows, which Excel does not do and a person then does by hand, so that a total under
    the table takes in the row added above it. A range that ends on the formula's own row (own) is left alone: a
    running total. Each range stretched is added to `stretched`. ValueError for a formula that cannot be read
    reliably."""
    named = title.replace("'", "''").casefold()      # the sheet's name as a formula spells it
    if not home and named not in formula.casefold():
        return formula
    tokenizer = toolset.files._need("openpyxl.formula.tokenizer", XL_FEATURE)
    lead = "" if formula.startswith("=") else "="    # validations, conditional formats and names are stored without it
    try:
        parsed = tokenizer.Tokenizer(lead + formula)
    except tokenizer.TokenizerError as e:
        raise ValueError(f"cannot read the formula {formula!r} ({e})") from None

    def moved(reference: str) -> str:
        sheet, bang, ref = reference.rpartition("!")
        if bang:
            quoted = sheet.startswith("'")
            if "!" in sheet or (":" in sheet and not quoted):      # Sheet2!A5:Sheet2!A9, Sheet1:Sheet3!A5
                if named in reference.casefold():
                    raise ValueError(f"cannot follow the reference {reference} in the formula {formula!r}")
                return reference
            if (sheet[1:-1] if quoted else sheet).casefold() != named:
                return reference
        elif not home:
            return reference
        columns = re.findall(r"[A-Za-z]+", ref)
        if _XL_A1_RE.fullmatch(ref) and all(toolset.files._need("openpyxl.utils", XL_FEATURE).column_index_from_string(c) <= XL_MAX_COLUMN for c in columns):
            numbers = [int(x) for x in re.findall(r"\d+", ref)]
            keep = add = -1         # which of the two row numbers stays although it is at idx, or moves although above it
            if grow and len(numbers) == 2 and numbers[0] < numbers[1]:
                if grow == numbers[1] == idx - 1 and own != grow:
                    add = 1
                elif grow == numbers[0] == idx and own != grow:
                    keep = 0
            was, count = ref, iter(range(2))

            def shifted(m):
                i, row = next(count), int(m[0])
                return str(min(row + n, XL_MAX_ROW)) if (row >= idx and i != keep) or i == add else m[0]

            ref = re.sub(r"\d+", shifted, ref)
            if (keep >= 0 or add >= 0) and stretched is not None:
                stretched.append((sheet + bang + was, sheet + bang + ref))
        return sheet + bang + ref

    for token in parsed.items:
        if token.type == tokenizer.Token.OPERAND and token.subtype == tokenizer.Token.RANGE:
            token.value = moved(token.value)
        elif token.type == tokenizer.Token.FUNC and ":" in token.value:      # A5:INDEX( arrives as one token
            start, colon, call = token.value.rpartition(":")
            token.value = moved(start) + colon + call
    return parsed.render()[len(lead):]


def _xl_insert_rows(wb, ws, idx: int, n: int, grow: int = 0, stretched: list | None = None) -> None:
    """Inserts n empty rows before row idx of a sheet the way Excel does. The library's own insert_rows moves the
    cells and nothing else; this also moves or stretches merged cells, row heights, dropdowns, conditional formats,
    tables, the filter, the print area, page breaks, pictures and hyperlinks, and rewrites the row numbers in
    every formula, defined name, dropdown, conditional format and chart of the workbook that points at a moved row.
    grow: see _xl_shift_coord and _xl_shift_formula; stretched collects (where, range before, range after) for each
    range that was stretched over the new rows.
    ValueError when a formula cannot be moved reliably; the workbook in memory is then half changed and must be
    thrown away."""
    formulas = toolset.files._need("openpyxl.worksheet.formula", XL_FEATURE)
    formatting = toolset.files._need("openpyxl.formatting.formatting", XL_FEATURE)
    multi = toolset.files._need("openpyxl.worksheet.cell_range", XL_FEATURE).MultiCellRange
    title = ws.title

    def formula(text, home=True, own=0, where=""):
        if not (isinstance(text, str) and text):
            return text
        grown: list = []
        text = _xl_shift_formula(text, home, title, idx, n, grow, own, grown)
        if stretched is not None:
            stretched.extend((where, *pair) for pair in grown)
        return text

    def coords(ranges, grow_to=grow) -> str:
        return " ".join(_xl_shift_coord(r.coord, idx, n, grow_to) for r in ranges)

    def grow_for(texts) -> int:
        # Stretching a range up over new rows moves its first cell, and a formula with a relative row number is read
        # from that cell: stretched, it would point n rows too low. Such a rule stays off the new rows instead.
        return 0 if grow == idx and any(_XL_RELATIVE_ROW_RE.search(t) for t in texts if isinstance(t, str)) else grow

    # 1. Formulas and defined names anywhere in the workbook.
    for sheet in wb.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if cell.data_type != "f":
                    continue
                value, home = cell.value, sheet is ws
                where = cell.coordinate if home else f"'{sheet.title}'!{cell.coordinate}"
                try:
                    if isinstance(value, str):
                        cell.value = formula(value, home, cell.row if home else 0, where)
                    elif isinstance(value, formulas.ArrayFormula):
                        value.text = formula(value.text, home, cell.row if home else 0, where)
                        value.ref = _xl_shift_coord(value.ref, idx, n) if home else value.ref
                    else:
                        raise ValueError("it is a data table formula")
                except ValueError as e:
                    raise ValueError(f"rows cannot be inserted safely because of the formula in '{sheet.title}'!{cell.coordinate}: {e}. "
                                     "Add the row in Excel instead") from None
    for holder in [wb, *wb.worksheets]:
        for name in holder.defined_names.values():
            name.attr_text = formula(name.attr_text, False, where=f"the name '{name.name}'")

    # 2. The cells. Merged ranges are taken apart first and put back where they belong afterwards.
    merged = [m.coord for m in ws.merged_cells.ranges if m.max_row >= idx]
    for coord in merged:
        ws.unmerge_cells(coord)
    ws.insert_rows(idx, n)
    for coord in merged:
        ws.merge_cells(_xl_shift_coord(coord, idx, n))
    for row in ws.iter_rows(min_row=idx + n):
        for cell in row:
            if cell.hyperlink is not None:
                cell.hyperlink.ref = cell.coordinate
    for r in sorted((r for r in ws.row_dimensions if r >= idx), reverse=True):
        dim = ws.row_dimensions.pop(r)
        dim.index = r + n
        ws.row_dimensions[r + n] = dim

    # 3. Everything else that names rows of this sheet: dropdowns and conditional formats on every sheet (a list of
    # choices often lives on another sheet than the cells that use it), then what belongs to this sheet alone.
    for sheet in wb.worksheets:
        home = sheet is ws
        for dv in sheet.data_validations.dataValidation:
            if home:
                dv.sqref = multi(coords(dv.sqref.ranges, grow_for([dv.formula1, dv.formula2])))
            dv.formula1 = formula(dv.formula1, home, where=f"a dropdown on '{sheet.title}'")
            dv.formula2 = formula(dv.formula2, home, where=f"a dropdown on '{sheet.title}'")
        rules = formatting.ConditionalFormattingList()
        for cf in sheet.conditional_formatting:
            sqref = coords(cf.sqref.ranges, grow_for([f for rule in cf.rules for f in rule.formula])) if home else str(cf.sqref)
            for rule in cf.rules:
                rule.formula = [formula(f, home) for f in rule.formula]
                rules.add(formatting.ConditionalFormatting(sqref=sqref, pivot=cf.pivot), rule)
        sheet.conditional_formatting = rules
    for sheet in [*wb.worksheets, *wb.chartsheets]:
        for chart in _xl_charts(sheet):
            for series in chart.series:
                for source in (series.tx, series.cat, series.val, series.xVal, series.yVal, series.bubbleSize):
                    for kind in ("strRef", "numRef", "multiLvlStrRef"):
                        ref = getattr(source, kind, None)
                        if ref is not None and ref.f:
                            ref.f = formula(ref.f, False, where=f"a chart on '{sheet.title}'")
    for table in ws.tables.values():
        table.ref = _xl_shift_coord(table.ref, idx, n, grow)
        if table.autoFilter is not None and table.autoFilter.ref:
            table.autoFilter.ref = _xl_shift_coord(table.autoFilter.ref, idx, n, grow)
    if ws.auto_filter.ref:
        ws.auto_filter.ref = _xl_shift_coord(ws.auto_filter.ref, idx, n, grow)
    if ws.print_area:
        ws.print_area = [_xl_shift_coord(r.coord, idx, n, grow) for r in ws._print_area.ranges]
    for brk in ws.row_breaks.brk:
        if brk.id >= idx:
            brk.id += n
    for drawing in [*ws._images, *ws._charts]:
        for marker in (getattr(drawing.anchor, "_from", None), getattr(drawing.anchor, "to", None)):
            if marker is not None and marker.row >= idx - 1:     # anchors count rows from 0
                marker.row += n


def _xl_charts(sheet) -> list:
    """Every chart of a sheet, with the charts that share its plot area (a line over bars)."""
    found = list(getattr(sheet, "_charts", []))
    for chart in found:
        found.extend(getattr(chart, "_charts", [])[1:])
    return found


def _xl_day_first(number_format) -> bool:
    """Whether a cell shows its dates day first (dd/mm/yyyy), going by its number format."""
    shown = re.sub(r"\[[^\]]*\]|\"[^\"]*\"", "", str(number_format or "")).lower()
    return "d" in shown and "m" in shown and shown.index("d") < shown.index("m")


def _xl_choices(wb, ws, cell):
    """(the choices of the dropdown a cell has, whether Excel refuses anything else there), or (None, False) when the
    cell has no dropdown or its list cannot be read."""
    for dv in ws.data_validations.dataValidation:
        if dv.type != "list" or not dv.formula1 or cell.coordinate not in dv.sqref:
            continue
        source = dv.formula1.strip()
        if source.startswith('"') and source.endswith('"'):
            return [part.strip() for part in source[1:-1].split(",") if part.strip()], bool(dv.showErrorMessage)
        source = source.lstrip("=")
        if source in wb.defined_names:
            source = wb.defined_names[source].attr_text
        sheet, bang, area = source.rpartition("!")
        try:
            held = (wb[sheet.strip("'").replace("''", "'")] if bang else ws)[area.replace("$", "")]
        except Exception:
            return None, False
        cells = [c for row in (held if isinstance(held, tuple) else ((held,),)) for c in (row if isinstance(row, tuple) else (row,))]
        if len(cells) > 500:
            return None, False
        return [_xl_text(c.value) for c in cells if c.value is not None and str(c.value).strip()], bool(dv.showErrorMessage)
    return None, False


def _xl_fit_choice(wb, ws, cell, value, header: str, notes: list):
    """A value for a cell with a dropdown: the choice as the list spells it when it is one of them; ValueError when
    it is not and Excel would refuse it; a note when Excel would take it anyway."""
    if value is None:
        return value
    choices, strict = _xl_choices(wb, ws, cell)
    if not choices:
        return value
    match = next((c for c in choices if _xl_norm(c) == _xl_norm(_xl_text(value))), None)
    if match is not None:
        return match if isinstance(value, str) else value
    listed = "; ".join(choices[:30])
    if strict:
        raise ValueError(f"'{header}' has a dropdown in this table and '{_xl_text(value)}' is not on its list. Use one of: {listed}")
    notes.append(f"'{header}' has a dropdown ({listed}); '{_xl_text(value)}' is not on its list.")
    return value


def _xl_cell(ws, row: int, col: int):
    """The cell to write for (row, col): the cell itself, or the first cell of the merge it belongs to when that
    merge lies inside the row."""
    cell = ws.cell(row, col)
    if type(cell).__name__ != "MergedCell":
        return cell
    held = next(m for m in ws.merged_cells.ranges if m.min_row <= row <= m.max_row and m.min_col <= col <= m.max_col)
    if held.min_row != held.max_row:
        raise ValueError(f"cell {cell.coordinate} is inside {held.coord}, which is merged across rows")
    return ws.cell(row, held.min_col)


def _xl_set(cell, value) -> None:
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"    # text that starts with "=" stays text: what a model writes into a tracker is never a formula


def _xl_fit_height(ws, row: int, at_least: float = 0.0) -> None:
    """Sets a row's height to fit its text. Excel fits a row by itself only while the row has no height of its
    own, and the rows of a formatted tracker all have one, so a new row would otherwise show the first line of a
    long entry and hide the rest. An estimate from the column widths: generous rather than tight."""
    widths = {}
    for dim in ws.column_dimensions.values():
        if dim.width:
            first = dim.min or toolset.files._need("openpyxl.utils", XL_FEATURE).column_index_from_string(dim.index)
            widths.update({c: dim.width for c in range(first, (dim.max or first) + 1)})
    spans = {(m.min_row, m.min_col): m.max_col for m in ws.merged_cells.ranges if m.min_row == m.max_row == row}
    height = max(at_least, ws.sheet_format.defaultRowHeight or 15.0)
    for cell in next(ws.iter_rows(min_row=row, max_row=row)):
        if not isinstance(cell.value, str):
            continue
        size = cell.font.sz or 11
        width = sum(widths.get(c, 8.43) for c in range(cell.column, spans.get((row, cell.column), cell.column) + 1))
        per_line = max(1, int(width * 11 / size)) if cell.alignment.wrap_text else XL_MAX_CELL_CHARS
        lines = sum(max(1, math.ceil(len(part) / per_line)) for part in cell.value.split("\n"))
        height = max(height, lines * size * 15 / 11 + 2)
    ws.row_dimensions[row].height = min(round(height, 2), 409.0)   # Excel's tallest row


def _xl_snapshot(wb) -> dict:
    """{sheet: ({(row, column): value}, {merged ranges})} for a whole workbook. A formula is recorded as being
    there, not by its text, because inserting rows rewrites the row numbers in it."""
    return {ws.title: ({(c.row, c.column): _XL_FORMULA if c.data_type == "f" else c.value
                        for row in ws.iter_rows() for c in row if c.value is not None},
                       {m.coord for m in ws.merged_cells.ranges})
            for ws in wb.worksheets}


def _xl_sheet_text(cells: dict) -> str:
    """One sheet of a snapshot as lines of text, blank rows included, for the diff the user approves."""
    width = max((c for _, c in cells), default=0)
    return "\n".join(" | ".join("(formula)" if cells.get((r, c)) is _XL_FORMULA else _xl_text(cells.get((r, c)))
                                for c in range(1, width + 1))
                     for r in range(1, max((r for r, _ in cells), default=0) + 1))


def _xl_problems(old: dict, new: dict, changes: dict) -> list[str]:
    """Every way the workbook about to be saved (new) differs from the one that was opened (old), other than what
    was asked for. changes is {sheet title: (expect, moved)}: the cells in expect ({(row, column): value}) on that
    sheet, and the old rows of that sheet now being at moved(row). Empty when the change did exactly what it was
    meant to and nothing else."""
    cell_range = toolset.files._need("openpyxl.worksheet.cell_range", XL_FEATURE).CellRange
    if list(old) != list(new):
        return ["the list of sheets changed"]
    problems = []
    for name, (cells, merges) in old.items():
        if name in changes:
            expect, moved = changes[name]
            cells = {(moved(r), c): v for (r, c), v in cells.items()} | expect
            merges = {cell_range(min_col=m.min_col, max_col=m.max_col, min_row=moved(m.min_row), max_row=moved(m.max_row)).coord
                      for m in map(cell_range, merges)}
        now, now_merges = new[name]
        wrong = sorted(k for k in cells.keys() | now.keys() if cells.get(k) != now.get(k))
        if wrong:
            problems.append(f"sheet '{name}': {len(wrong)} cell(s) are not as expected, the first at row {wrong[0][0]}, column {wrong[0][1]}")
        if not merges <= now_merges:
            problems.append(f"sheet '{name}': merged cells lost ({', '.join(sorted(merges - now_merges)[:3])})")
    return problems


_XL_WRONG_TYPE = {".xls": "an old-format Excel file (.xls)", ".xlsb": "a binary Excel file (.xlsb)", ".ods": "an OpenDocument sheet (.ods)",
                  ".xltx": "an Excel template (.xltx)", ".xltm": "an Excel template (.xltm)", ".csv": "a text file (.csv)",
                  ".tsv": "a text file (.tsv)"}


def _xl_wrong_type(path: str) -> str | None:
    """The error for a path that names a file these tools cannot change (they would otherwise make 'x.xls.xlsx')."""
    kind = _XL_WRONG_TYPE.get(os.path.splitext(str(path).strip())[1].lower())
    if kind is None:
        return None
    if kind.startswith("a text file"):
        return f"Error: '{path}' is {kind}, not a workbook. Change it with edit_file or write_file, or name an .xlsx file to make a workbook."
    return (f"Error: '{path}' is {kind}, which this tool cannot change. Ask the user to open it in Excel and save it as "
            "an Excel Workbook (.xlsx) with File > Save As, then work on that copy. No changes were made.")


def _xl_at_risk(data: bytes, warned: list[str]) -> list[str]:
    """What in this workbook a save by the library drops, in the user's words: from what the library said as it
    loaded the file, and from a look at the file's parts. Empty for a workbook that loses nothing."""
    said = " ".join(warned).lower()
    risk = [what for mark, what in (("slicer", "slicers"), ("sparkline", "sparklines"),
                                    ("data validation extension", "dropdown lists that take their choices from another sheet"),
                                    ("conditional formatting extension", "icon sets and some data bars (conditional formatting)"))
            if mark in said]
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
            drawings = b"".join(z.read(n) for n in names if n.startswith("xl/drawings/drawing") and n.endswith(".xml"))
            strings = z.read("xl/sharedStrings.xml") if "xl/sharedStrings.xml" in names else b""
    except Exception:
        return risk
    if b"<xdr:sp>" in drawings or b"<xdr:sp " in drawings or b"<xdr:cxnSp" in drawings or b"<xdr:grpSp" in drawings:
        risk.append("text boxes and drawn shapes")
    if any(n.startswith("xl/media/") for n in names) and importlib.util.find_spec("PIL") is None:
        risk.append("pictures")
    if any(n.startswith("xl/ctrlProps/") for n in names):
        risk.append("buttons, check boxes and other form controls")
    if any(n.startswith("xl/threadedComments/") for n in names):
        risk.append("comment threads (their text stays as plain notes)")
    if b"<r>" in strings:
        risk.append("mixed formatting inside a cell, such as one bold word in a sentence (the text stays)")
    if any(n.startswith("docMetadata/") for n in names):
        risk.append("the sensitivity label")
    return risk


def _xl_dropped(risk: list[str]) -> list[str]:
    """The same for the model, after the save: so it can tell the user."""
    return ["The save dropped these from the workbook, as the user was told before approving: " + "; ".join(risk) + "."] if risk else []


def _xl_risk_notes(risk: list[str]) -> list[str]:
    """The line for the approval card: only for a workbook that would really lose something, and naming it."""
    return ["Note:     saving will drop these from the workbook: " + "; ".join(risk) + ". Everything else is kept. "
            "Keep a copy if they matter."] if risk else []


def _xl_open(path: str, sheet: str | None, limit: bool = True):
    """Opens an existing workbook for one of the Excel tools: (target, the file's bytes, workbook, worksheet,
    what a save would drop from it (_xl_at_risk)), or the error to hand to the model. With sheet None the worksheet
    is None and every sheet has to pass the size check (limit)."""
    openpyxl = toolset.files._need("openpyxl", XL_FEATURE)
    if _xl_wrong_type(path):
        return _xl_wrong_type(path)
    target, err = security.paths._guard_write(path, ext=(".xlsx", ".xlsm"))
    if err:
        return err
    if not os.path.isfile(target):
        return f"Error: File not found: {path}"
    try:
        with open(target, "r+b") as f:    # Excel holds an open workbook against writing; find out before asking the user anything
            before = f.read()
    except PermissionError:
        return f"Error: '{target}' cannot be written. It is open in Excel or marked read-only: close it there and try again."
    if not before.startswith(b"PK"):
        return (f"Error: '{target}' is not a workbook this tool can open: it is protected with a password, or it is an old-format "
                "file with a new name. Ask the user to save an unprotected .xlsx copy from Excel (File > Save As).")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        wb = openpyxl.load_workbook(io.BytesIO(before), keep_vba=target.lower().endswith(".xlsm"))
    if wb.vba_archive is not None:
        # The library keeps the macro parts in an archive it leaves open for writing; when Python later discards it,
        # that prints an error. Finish it and hold the same bytes read-only.
        held = wb.vba_archive.fp
        wb.vba_archive.close()
        wb.vba_archive = zipfile.ZipFile(held)
    try:
        ws = None if sheet is None else wb[toolset.files._excel_sheet_name(wb, sheet)]
    except ValueError as e:
        return f"Error: {e}"
    for each in (wb.worksheets if ws is None else [ws]) if limit else []:
        if max((r for r, _ in each._cells), default=0) > XL_MAX_SCAN_ROWS and each.max_row > XL_MAX_SCAN_ROWS:
            return f"Error: sheet '{each.title}' has {each.max_row} rows, more than this tool handles ({XL_MAX_SCAN_ROWS})."
    return target, before, wb, ws, _xl_at_risk(before, [str(w.message) for w in caught])


def _xl_checked(wb, old: dict, changes: dict) -> tuple[bytes, dict]:
    """Serializes a changed workbook in memory, loads that back and compares it with the workbook that was opened
    (old, a snapshot). Returns (the bytes to save, their snapshot) when nothing but `changes` (see _xl_problems)
    differs; ValueError otherwise."""
    buf = io.BytesIO()
    wb.save(buf)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        new = _xl_snapshot(toolset.files._need("openpyxl", XL_FEATURE).load_workbook(io.BytesIO(buf.getvalue())))
    problems = _xl_problems(old, new, changes)
    if problems:
        raise ValueError("the changed workbook failed its check, so nothing was saved (" + "; ".join(problems) + ")")
    return buf.getvalue(), new


def _xl_approve_and_save(wb, ws, target: str, before: bytes, old: dict, expect: dict, moved, action: str, detail: list[str],
                         lost: list[str]) -> str | None:
    """Shared tail of the tracker tools: checks the changed workbook (_xl_checked); only when nothing but the
    requested change differs is the user asked, with a diff of the sheet, and the file swapped in. Returns an
    error or abort message, or None on success."""
    try:
        data, new = _xl_checked(wb, old, {ws.title: (expect, moved)})
    except ValueError as e:
        return f"Error: {e}. No changes were made."
    detail = [f"Workbook: {target}", f"Sheet:    {ws.title}", *detail, *_xl_risk_notes(lost)]
    err = security.paths._approve_and_recheck(target, action, "[cyan]" + escape(security.paths._visible_controls("\n".join(detail))) + "[/cyan]",
                               security.paths.build_unified_diff(_xl_sheet_text(old[ws.title][0]), _xl_sheet_text(new[ws.title][0]), target))
    if err:
        return err
    if toolset.textio._read_bytes_or_none(target) != before:
        return "Security Error: file changed between preview and write; nothing was saved. Re-run to see the new diff."
    toolset.textio._swap_in(data, target)
    return None


def _xl_add_rows(wb, ws, grid: dict, table: _XlTable, rows: list[dict], order_by: str = "", notes: list | None = None):
    """Inserts rows ({column header: value} each) into a table of a sheet: at the end of the table or in date
    order (order_by as insert_tracker_row documents it), above whatever is below the table, formatted like the
    row beside them. grid is _xl_rows(ws) from before the insert. Returns (the row number each new row ends up
    on, in the order given by where they went; the cells written as {(row, column): value}; where an old row
    number now is; the header of the date column that set the order, or ""; whether that column was out of
    order to begin with; the row number of each new row in the order the rows were given). notes collects what a
    person should know: totals stretched over the new rows, values that are not on a dropdown's list. ValueError
    when a row cannot go in; the workbook in memory may then be half changed."""
    notes = [] if notes is None else notes
    stretched: list = []
    ordered = _xl_norm(order_by) not in ("", "none")
    # Where each new row goes: after which existing row, counted before anything moves.
    key = None if _xl_norm(order_by) == "none" else table.cols.get(_xl_norm(order_by or "date"))
    dated = [(r, d) for r in range(table.header + 1, table.last + 1) if (d := _xl_date(grid[r].get(key)))] if key else []
    days = [d for _, d in dated]
    rising, falling = days == sorted(days), days == sorted(days, reverse=True)
    if not ordered and not (rising or falling):
        key = None      # nobody asked for date order and the table is not in it
    newest_first = falling and not rising
    plan = []
    first_row = next(ws.iter_rows(min_row=table.header + 1, max_row=table.header + 1)) if table.last > table.header else ()
    day_first = {c.column: _xl_day_first(c.number_format) for c in first_row if isinstance(c.value, datetime)}
    for n, row in enumerate(rows):
        values = {table.cols[_xl_norm(k)]: v for k, v in row.items()}
        when = _xl_date(values.get(key), day_first.get(key, False)) if key else None
        if ordered and when is None:
            raise ValueError(f"row {n + 1} has no date in '{table.names[key]}', the column to keep in order")
        after = table.last
        if when is not None and dated:
            before_it = [r for r, d in dated if (d >= when if newest_first else d <= when)]
            after = before_it[-1] if before_it else dated[0][0] - 1
        rank = (when - datetime(2000, 1, 1)).total_seconds() * (-1 if newest_first else 1) if when is not None else math.inf
        plan.append((after, rank, n, values))
    plan.sort(key=lambda p: p[:3])

    # A whole sheet row is inserted. Where something else sits beside the table and runs on past its end, or stops
    # short of it, that row would cut through it, and no formatting check can put that right.
    letter = toolset.files._need("openpyxl.utils", XL_FEATURE).get_column_letter
    end = table.last + table.totals

    def beside(r: int) -> list:
        return [c for c in grid.get(r, {}) if not min(table.names) <= c <= max(table.names)]

    for after in sorted({p[0] for p in plan}):
        if beside(after) and beside(after + 1):
            stop = after + 1
            while beside(stop + 1):
                stop += 1
            if stop != end:
                columns = sorted({c for r in range(after, stop + 1) for c in beside(r)})
                raise ValueError(f"columns {letter(columns[0])} to {letter(columns[-1])} hold something else beside this table down to row {stop}, "
                                 f"and a new sheet row at row {after + 1} would cut through it. If the cells under the table are "
                                 "empty, write them with update_excel; otherwise add the row in Excel")

    final = [after + 1 + i for i, (after, *_) in enumerate(plan)]     # where each row ends up
    translate = toolset.files._need("openpyxl.formula.translate", XL_FEATURE).Translator
    # Rows with a height of their own do not grow to fit their text in Excel, so a new row among them is given
    # one: enough for its text, and no less than the shortest of them.
    heights = {ws.row_dimensions[r].height for r in range(table.header + 1, table.last + 1)} or {None}
    floor = 0.0 if None in heights else min(heights)
    expect = {}
    for after in sorted({p[0] for p in plan}, reverse=True):          # bottom up: rows above an insert keep their numbers
        group = [(i, p[3]) for i, p in enumerate(plan) if p[0] == after]
        like_row = after if after > table.header else (table.header + 1 if table.last > table.header else 0)
        like = list(next(ws.iter_rows(min_row=like_row, max_row=like_row))) if like_row else []
        styles = [(c.column, c._style) for c in like if c.has_style]
        kinds = {c.column: c.value for c in like}
        computed = [(c.column, c.value, c.coordinate) for c in like if c.data_type == "f" and isinstance(c.value, str)]
        spans = [(m.min_col, m.max_col) for m in ws.merged_cells.ranges if m.min_row == m.max_row == like_row]
        _xl_insert_rows(wb, ws, after + 1, len(group), grow=like_row, stretched=stretched)
        for r, (i, values) in enumerate(group, start=after + 1):
            for col, style in styles:
                ws.cell(r, col)._style = copy.copy(style)
            for first, last in spans:
                # The row beside it has cells merged across columns. Two values for one merged cell would leave only
                # the last of them, so there the new row keeps its cells apart.
                if sum(first <= col <= last for col in values) <= 1:
                    ws.merge_cells(start_row=r, end_row=r, start_column=first, end_column=last)
            for col, text, origin in computed:      # a computed column carries on down, as when a row is filled down in Excel
                ws.cell(r, col).value = translate(text, origin).translate_formula(ws.cell(r, col).coordinate)
                expect[(final[i], col)] = _XL_FORMULA
            for col, raw in values.items():
                cell = _xl_cell(ws, r, col)
                value = _xl_value(raw, kinds.get(col), day_first.get(col, False))
                _xl_set(cell, _xl_fit_choice(wb, ws, cell, value, table.names[col], notes))
                expect[(final[i], cell.column)] = cell.value
            if None not in heights:
                _xl_fit_height(ws, r, at_least=floor)
    grown: dict = {}      # range as it now is -> what it was to begin with
    for _, was, now in stretched:
        grown[now] = grown.pop(was, was)
    if grown:
        shown = [f"{now} (was {was})" for now, was in list(grown.items())[:6]]
        notes.append("Stretched to take in the new rows: " + ", ".join(shown) + (f" and {len(grown) - 6} more" if len(grown) > 6 else "") + ".")
    afters = sorted(p[0] for p in plan)
    at = [row for _, row in sorted((p[2], row) for p, row in zip(plan, final))]
    return (final, expect, (lambda r: r + sum(a < r for a in afters)), table.names[key] if key and dated else "",
            bool(key and dated and not (rising or falling)), at)


@toolset.registry.tool(
    "Adding tracker rows",
    path="Path to the existing .xlsx workbook.",
    sheet="Name of the worksheet, for example 'Timeline & History'.",
    rows={"type": "array", "items": {"type": "object"},
          "description": "The rows to add. Each is an object that maps a column header, exactly as written in the sheet, to "
                         "the value for that column, for example {\"Date\": \"2026-12-07\", \"Milestone / Event\": \"Site survey\"}. "
                         "Columns left out stay empty."},
    order_by="Optional header of a date column to keep in order, for example 'Date'. Left empty, a column named 'Date' is "
             "used when the table has one and its rows are already in date order; otherwise new rows go at the end of the "
             "table. Pass 'none' to always add at the end.",
    section="Optional title written above the table, needed only when a sheet has several tables with the same column headers.",
)
def insert_tracker_row(path: str, sheet: str, rows: list[dict], order_by: str = "", section: str = "") -> str:
    """Add one or more rows to a table in an existing Excel workbook, such as a project tracker, without disturbing
    what is around the table. No row numbers are needed: the table is found by its column headers. New rows go at
    the end of the table or in date order, above any totals row, blank spacer row and footer banner, and take the
    formatting of the row beside them; everything below moves down intact. The result lists the exact row numbers
    written, and totals that add up the table are stretched over the new rows. Use this instead of update_excel
    whenever a sheet has a totals row, a banner, a footer or anything else below the table."""
    try:
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) and r for r in rows):
            return "Error: 'rows' must be a non-empty list of objects that each map a column header to a value."
        if len(rows) > XL_MAX_CHANGES:
            return f"Error: more than {XL_MAX_CHANGES} rows in one call."
        opened = _xl_open(path, sheet)
        if isinstance(opened, str):
            return opened
        target, before, wb, ws, lost = opened
        try:
            old, grid = _xl_snapshot(wb), _xl_rows(ws)
            ordered = _xl_norm(order_by) not in ("", "none")
            table = _xl_find_table(grid, list(dict.fromkeys([k for r in rows for k in r] + ([order_by] if ordered else []))), section)

            said: list = []
            final, expect, moved, by, unordered, _ = _xl_add_rows(wb, ws, grid, table, rows, order_by, said)
        except ValueError as e:
            return f"Error: {e}. No changes were made."

        now = _xl_rows(ws)
        table = table._replace(last=table.last + len(rows))
        lines = [f"R{r}: {_xl_line(table, now.get(r, {}))}" for r in final]
        how = f"in date order by '{by}'" if by else "at the end of the table"
        notes = [*_xl_layout_notes(now, table), *said]
        if unordered:
            notes.append(f"The existing rows are not in order by '{by}'; each new row went after the last earlier date.")
        err = _xl_approve_and_save(wb, ws, target, before, old, expect, moved,
                                   f"Add {len(rows)} row{'s' if len(rows) != 1 else ''} to sheet '{ws.title}': {target}",
                                   [f"Table:    header row {table.header}: {' | '.join(table.names.values())}",
                                    f"\nNew rows ({len(rows)}), {how}:", *("  + " + line for line in lines),
                                    *(["", *said, *(n for n in notes if n.startswith("Check the layout: row"))] if said or notes else [])], lost)
        if err:
            return err
        core.term.console.print(f"[bold green]✓ {len(rows)} row{'s' if len(rows) != 1 else ''} added to '{escape(ws.title)}': {escape(target)}[/bold green]\n")
        return "\n".join([f"Success: added {len(rows)} row(s) to sheet '{ws.title}' of {target}, {how}.", *lines,
                          *notes,
                          "Checked before saving: every other row, the merged cells and the other sheets are as they were.",
                          *_xl_dropped(lost)])
    except toolset.files.ToolUnavailable as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error adding rows to '{path}': {e}"


@toolset.registry.tool(
    "Updating tracker rows",
    path="Path to the existing .xlsx workbook.",
    sheet="Name of the worksheet, for example 'Action Tracker'.",
    updates={"type": "array",
             "items": {"type": "object",
                       "properties": {"find": {"type": "object", "description": "Column header and the value that identifies the row, for example {\"Action ID\": \"A-07\"}. Give two columns when one is not enough to single out the row."},
                                      "set": {"type": "object", "description": "Column header and new value for each cell to change in that row, for example {\"Status\": \"Closed\"}. An empty string clears the cell."}},
                       "required": ["find", "set"]},
             "description": "The rows to change, each found by what it contains."},
    section="Optional title written above the table, needed only when a sheet has several tables with the same column headers.",
)
def update_tracker_row(path: str, sheet: str, updates: list[dict], section: str = "") -> str:
    """Change cells in existing rows of a table in an Excel workbook, such as a project tracker, finding each row
    by what it contains (its Action ID, its Field name, a POC's name) instead of by row number. Column headers
    are matched as written in the sheet. Exactly one row must match each 'find'; nothing else in the workbook is
    touched, and the result lists the rows as they now read."""
    try:
        if not isinstance(updates, list) or not updates or not all(
                isinstance(u, dict) and isinstance(u.get("find"), dict) and u["find"] and isinstance(u.get("set"), dict) and u["set"]
                for u in updates):
            return "Error: 'updates' must be a non-empty list of objects with a 'find' object and a 'set' object."
        if len(updates) > XL_MAX_CHANGES:
            return f"Error: more than {XL_MAX_CHANGES} updates in one call."
        opened = _xl_open(path, sheet)
        if isinstance(opened, str):
            return opened
        target, before, wb, ws, lost = opened
        try:
            old, grid = _xl_snapshot(wb), _xl_rows(ws)
            table = _xl_find_table(grid, list(dict.fromkeys(k for u in updates for part in ("find", "set") for k in u[part])), section)
            data = range(table.header + 1, table.last + 1)
            expect, touched, said = {}, [], []
            for n, update in enumerate(updates, start=1):
                find = {table.cols[_xl_norm(k)]: v for k, v in update["find"].items()}
                rows = [r for r in data if all(_xl_same(grid[r].get(col), v) for col, v in find.items())]
                if len(rows) != 1:
                    wanted = ", ".join(f"'{table.names[col]}' = '{v}'" for col, v in find.items())
                    if rows:
                        raise ValueError(f"update {n}: rows {', '.join(map(str, rows))} all have {wanted}. Add another column to 'find' to single one out")
                    col = next(iter(find))
                    held = list(dict.fromkeys(_xl_text(grid[r][col]) for r in data if col in grid[r]))
                    raise ValueError(f"update {n}: no row has {wanted}. '{table.names[col]}' holds: {'; '.join(held[:40]) or '(nothing)'}")
                into: dict = {}
                for header, raw in update["set"].items():
                    cell = _xl_cell(ws, rows[0], table.cols[_xl_norm(header)])
                    if cell.data_type == "f":
                        raise ValueError(f"update {n}: '{table.names[cell.column]}' in row {cell.row} holds a formula, which this tool does not replace")
                    if cell.coordinate in into:
                        raise ValueError(f"update {n}: '{into[cell.coordinate]}' and '{header}' are one merged cell in row {cell.row} "
                                         f"({cell.coordinate}); give it one value")
                    into[cell.coordinate] = header
                    value = _xl_value(raw, cell.value, _xl_day_first(cell.number_format))
                    try:
                        value = _xl_fit_choice(wb, ws, cell, value, table.names[table.cols[_xl_norm(header)]], said)
                    except ValueError as e:
                        raise ValueError(f"update {n}: {e}") from None
                    if value != cell.value:
                        expect[(cell.row, cell.column)] = value
                        _xl_set(cell, value)
                touched += [r for r in rows if r not in touched]
            if not expect:
                raise ValueError("the sheet already holds these values")
            for r in touched:
                if ws.row_dimensions[r].height is not None:
                    _xl_fit_height(ws, r, at_least=ws.row_dimensions[r].height)
        except ValueError as e:
            return f"Error: {e}. No changes were made."

        now = _xl_rows(ws)
        lines = [f"R{r}: {_xl_line(table, now.get(r, {}))}" for r in touched]
        count = f"{len(touched)} row{'s' if len(touched) != 1 else ''}"
        err = _xl_approve_and_save(wb, ws, target, before, old, expect, lambda r: r,
                                   f"Update {count} on sheet '{ws.title}': {target}",
                                   [f"Table:    header row {table.header}: {' | '.join(table.names.values())}",
                                    f"\nRows after the change ({len(touched)}, {len(expect)} cells):", *("  ~ " + line for line in lines),
                                    *(["", *said] if said else [])], lost)
        if err:
            return err
        core.term.console.print(f"[bold green]✓ {count} updated on '{escape(ws.title)}': {escape(target)}[/bold green]\n")
        return "\n".join([f"Success: updated {count} ({len(expect)} cells) on sheet '{ws.title}' of {target}.", *lines, *said,
                          "Checked before saving: every other cell, the merged cells and the other sheets are as they were.",
                          *_xl_dropped(lost)])
    except toolset.files.ToolUnavailable as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error updating rows in '{path}': {e}"
