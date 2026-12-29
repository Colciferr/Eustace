"""The preview pane: the workbook, deck or document Eustace is working on, drawn beside the conversation.

Nothing here is a tool and nothing here is sent to the model: the pane is for the person watching. It follows
the files the request changes (security.checkpoints tells it, through watch, as each write is cleared), reads the
file again whenever it changes on disk, and marks what the request changed against the copy /undo keeps. A file
Eustace only reads does not bring the pane up: /preview and its name does.

The file is only ever read: its bytes are taken in one short read and the handle is closed before anything is
parsed, so the preview never holds the file open and never writes to it. Excel, PowerPoint and Eustace's own
tools can save over it at any moment.

This module knows nothing of the view's library. It has three parts: reading a file into a Shot (load), a Feed
that does the reading on a thread of its own, and a Pane that draws a Shot as rows of text and says what a click
on each row means. The full-screen view built with Textual puts the one Pane (PANE) on the screen. The view in an
Edge window (eustace/ui/window_view.py) uses the same Feed and the same Pane for which sheet or slide is shown, and
draws the Shot itself, as a table, a slide or paragraphs."""

import atexit
import csv
import datetime
import difflib
import io
import os
import re
import stat
import threading
import time
import unicodedata
import zipfile
from rich.cells import cell_len, set_cell_size
from rich.style import Style
from rich.text import Text

import eustace.ui.theme  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, security, toolset, ui

KINDS = {".xlsx": "sheet", ".xlsm": "sheet", ".csv": "sheet", ".tsv": "sheet", ".pptx": "slides", ".docx": "text"}
MAX_PREVIEW_BYTES = 30 * 1024 * 1024       # a larger file is named, not drawn
MAX_UNPACKED_BYTES = 200 * 1024 * 1024     # what an Office file may unpack to; past this it is not opened at all
FULL_UNPACKED_BYTES = 4 * 1024 * 1024      # up to here a workbook is read with its fills, bold and frozen rows
MAX_ROWS, MAX_COLS = 3000, 60              # of each sheet
MAX_SLIDES, MAX_PARAGRAPHS = 200, 3000
MAX_CELL_CHARS = 200
COLUMN_WIDTHS = (3, 24)                    # of a column in cells, when the workbook does not say (it may say up to 30)
MIN_PANE_WIDTH = 40
SETTLE_SECONDS = 2.0    # a file that cannot be read this soon after it changed is probably still being saved

_C = ui.theme.THEME    # the pane is drawn in the dark theme's colors; the view turns them into the light one's
CHANGED = Style(color="#b9f0c0", bgcolor="#12361a")
_HEAD = Style(color=_C["dim"], bgcolor=_C["panel"])
_DIM, _STRONG, _LINE = Style(color=_C["dim"]), Style(color=_C["strong"], bold=True), Style(color=_C["line"])
_TAB = Style(color=_C["strong"], bgcolor="#27414f", bold=True)
_LINK = Style(color=_C["blue"])


GONE_SECONDS = 3.0    # a watched file away for this long is said to be gone


class PreviewError(Exception):
    """Why a file cannot be drawn, in words for the person looking at the pane."""


def kind_of(path: str) -> str | None:
    """"sheet", "slides" or "text" for a file the pane can draw, else None."""
    return KINDS.get(os.path.splitext(str(path).rstrip(" ."))[1].lower())


# ---------------------------------------------------------------------
# WHICH FILE: the newest one the request changed, or the one the user named with /preview
# ---------------------------------------------------------------------

_WATCH: dict = {"path": None, "serial": 0}
_BEFORE: dict = {}   # normcased path -> the copy /undo keeps of it from before this request ("" for a new file)


_WANTED: dict = {"on": True, "config": None}   # config.json's "preview", read once for each config file


def preview_wanted() -> bool:
    """config.json "preview": false keeps the pane away until /preview on or Ctrl+P."""
    if _WANTED["config"] != core.env.CONFIG_PATH:
        _WANTED.update(on=core.config._read_config().get("preview", True) is not False, config=core.env.CONFIG_PATH)
    return _WANTED["on"]


def set_wanted(on: bool) -> None:
    core.config._update_config(preview=bool(on))
    _WANTED.update(on=bool(on), config=core.env.CONFIG_PATH)
    if ui.view.SCREEN is not None:
        ui.view.SCREEN.invalidate()


def watch(path: str, before: str | None = None) -> bool:
    """Makes path the file the pane shows, if it is of a kind the pane draws. before is where the file's bytes
    from before the request's first change are kept ("" when the request created it): what changed is marked
    against them. Called from the session's thread; the view is only told to draw again."""
    if kind_of(path) is None:
        return False
    if before is not None:
        _BEFORE[os.path.normcase(path)] = before
        while len(_BEFORE) > 16:
            _BEFORE.pop(next(iter(_BEFORE)))
    _WATCH.update(path=path, serial=_WATCH["serial"] + 1)
    if ui.view.SCREEN is not None:
        ui.view.SCREEN.invalidate()
    return True


def forget() -> None:
    """Another conversation: the pane starts empty."""
    _BEFORE.clear()
    _WATCH.update(path=None, serial=_WATCH["serial"] + 1)


# ---------------------------------------------------------------------
# READING A FILE INTO A SHOT
# ---------------------------------------------------------------------

class Cell:
    __slots__ = ("text", "right", "bold", "fill", "formula", "source")

    def __init__(self, text: str, right: bool = False, bold: bool = False, fill: str | None = None, formula: bool = False,
                 source: str | None = None):
        self.text, self.right, self.bold, self.fill, self.formula = text, right, bold, fill, formula
        self.source = source      # the formula as typed, for a cell that holds one, whether or not its result is known


class Sheet:
    def __init__(self, name: str):
        self.name = name
        self.cells: dict[tuple[int, int], Cell] = {}
        self.hidden_rows: set[int] = set()
        self.hidden_cols: set[int] = set()
        self.frozen = 0        # rows kept at the top (the workbook's own frozen panes)
        self.set_widths: dict[int, int] = {}   # the widths the workbook gives its columns, in characters
        self.cut = False       # the sheet goes on past MAX_ROWS or MAX_COLS

    def finish(self) -> None:
        self.max_row = max((r for r, _ in self.cells), default=1)
        self.max_col = max((c for _, c in self.cells), default=1)
        self.rows = [r for r in range(1, self.max_row + 1) if r not in self.hidden_rows]
        self.cols = [c for c in range(1, self.max_col + 1) if c not in self.hidden_cols]
        widest: dict[int, int] = {}    # what each column's cells ask for
        numbers: dict[int, int] = {}   # and its numbers and dates alone, which are never cut
        for (r, c), cell in self.cells.items():
            wide = cell_len(cell.text)
            if cell.right:
                numbers[c] = max(numbers.get(c, 0), wide)
            elif (r, c + 1) not in self.cells:
                wide = 0   # text with nothing to its right runs on past its column, so it asks nothing of it
            if wide > widest.get(c, 0):
                widest[c] = wide
        self.widths = {}
        for c in self.cols:
            wanted = max(min(self.set_widths[c], 30), min(numbers.get(c, 0), COLUMN_WIDTHS[1])) if c in self.set_widths else min(widest.get(c, 0), COLUMN_WIDTHS[1])
            self.widths[c] = max(COLUMN_WIDTHS[0], wanted, len(_letters(c)))
        self.frozen = min(self.frozen, 5, max(len(self.rows) - 1, 0))


class Shape:
    __slots__ = ("id", "kind", "box", "lines", "rows", "bullets", "centered")

    def __init__(self, id, kind: str, box, lines=(), rows=(), bullets: bool = False, centered: bool = False):
        self.id, self.kind, self.box, self.lines, self.rows, self.bullets, self.centered = id, kind, box, list(lines), list(rows), bullets, centered

    def said(self) -> tuple:
        return (self.kind, tuple(self.lines), tuple(tuple(r) for r in self.rows))


class Slide:
    def __init__(self, shapes: list, notes: str = ""):
        self.shapes, self.notes = shapes, notes

    def said(self) -> tuple:
        return (tuple(s.said() for s in self.shapes), self.notes)

    def title(self) -> str:
        return next((s.lines[0][1] for s in self.shapes if s.kind == "title" and s.lines), "")


class Shot:
    """One reading of a file. kind says which of sheets, slides and paragraphs is filled in."""

    def __init__(self, kind: str):
        self.kind = kind
        self.sheets: list[Sheet] = []
        self.slides: list[Slide] = []
        self.ratio = 9 / 16                                # a slide's height over its width
        self.paragraphs: list[tuple[str, str]] = []        # (what it is: title, h1..h3, bullet, table, body; its text)
        self.left_out = ""                                 # what the pane does not show of the file, said under it


def _letters(col: int) -> str:
    out = ""
    while col:
        col, rest = divmod(col - 1, 26)
        out = chr(65 + rest) + out
    return out


def _plain(text: str) -> str:
    """Text from a file as it may be drawn: control characters made visible, and the characters that are not
    drawn themselves but change how the rest is (right-to-left overrides, zero-width marks) left out."""
    return "".join(ch for ch in security.paths._visible_controls(text) if unicodedata.category(ch) != "Cf")


def _clean(text: str) -> str:
    """Cell or paragraph text on one row: line breaks become a mark, tabs a space."""
    text = str(text).replace("\r\n", "\n").replace("\r", "\n").replace("\x0b", "\n").strip()
    return _plain(text[:MAX_CELL_CHARS * 2].replace("\n", " / ").replace("\t", " "))[:MAX_CELL_CHARS]


def read_bytes(path: str) -> bytes:
    """The file's bytes, read at once and let go of. A file another program holds shut, or one too large to
    draw, is said so."""
    try:
        if os.path.isdir(path):
            raise PreviewError("It could not be read (it is a folder).")
        size = os.path.getsize(path)
        if size > MAX_PREVIEW_BYTES:
            raise PreviewError(f"It is {size / 1048576:.0f} MB, more than the preview draws ({MAX_PREVIEW_BYTES // 1048576} MB).")
        with open(path, "rb") as f:
            return f.read(MAX_PREVIEW_BYTES + 1)
    except PermissionError:
        raise PreviewError("Another program has it locked just now. The preview comes back when it is let go.") from None
    except OSError as e:
        raise PreviewError(f"It could not be read ({e.strerror or type(e).__name__}).") from None


def _unpacked_size(data: bytes) -> int:
    """What an Office file (a zip) unpacks to, by its own table of contents. Raises PreviewError for a file that
    is not one: an older format, a password-protected one, or one saved half way."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            total = sum(info.file_size for info in z.infolist())
    except (zipfile.BadZipFile, OSError, ValueError):
        raise PreviewError("It is not a file the preview can open: it may be protected with a password, in an "
                           "older format, or still being saved.") from None
    if total > MAX_UNPACKED_BYTES:
        raise PreviewError("It is too large to draw here.")
    return total


_DATE_TOKEN = re.compile(r"yyyy|yy|mmmm|mmm|mm|m|dddd|ddd|dd|d|hh|h|ss|s|AM/PM|am/pm|A/P", re.I)
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _show_date(value, number_format: str) -> str:
    """A date the way its cell's format writes it, for the common formats; year-month-day otherwise."""
    code = re.sub(r"\[[^\]]*\]|\\|\"[^\"]*\"", "", (number_format or "").split(";")[0])
    has_time = isinstance(value, (datetime.datetime, datetime.time))
    has_date = isinstance(value, (datetime.datetime, datetime.date))
    if not _DATE_TOKEN.search(code) or code.lower() == "general":
        if not has_date:
            return value.strftime("%H:%M")
        return value.strftime("%Y-%m-%d %H:%M") if has_time and (value.hour or value.minute) else value.strftime("%Y-%m-%d")
    twelve = bool(re.search(r"AM/PM|A/P", code, re.I))
    tokens = [(found.start(), found.group(0).lower()) for found in _DATE_TOKEN.finditer(code)]

    def one(match) -> str:
        token = match.group(0).lower()
        at = tokens.index((match.start(), token))
        if token in ("m", "mm"):   # minutes after an hour or before seconds, else the month
            near_hour = at > 0 and tokens[at - 1][1] in ("h", "hh")
            near_second = at + 1 < len(tokens) and tokens[at + 1][1] in ("s", "ss")
            if (near_hour or near_second or not has_date) and has_time:
                return f"{value.minute:02d}" if token == "mm" else str(value.minute)
        if token[0] in "ymd" and not has_date:
            return ""
        if token[0] in "hs" or token in ("am/pm", "a/p"):
            if not has_time:
                return {"h": "0", "hh": "00", "s": "0", "ss": "00"}.get(token, "AM" if token == "am/pm" else "A")
            hour = (value.hour % 12 or 12) if twelve else value.hour
            return {"h": str(hour), "hh": f"{hour:02d}", "s": str(value.second), "ss": f"{value.second:02d}",
                    "am/pm": "AM" if value.hour < 12 else "PM", "a/p": "A" if value.hour < 12 else "P"}[token]
        return {"yyyy": f"{value.year:04d}", "yy": f"{value.year % 100:02d}", "mmmm": _MONTHS[value.month - 1],
                "mmm": _MONTHS[value.month - 1][:3], "mm": f"{value.month:02d}", "m": str(value.month),
                "dddd": _DAYS[value.weekday()], "ddd": _DAYS[value.weekday()][:3], "dd": f"{value.day:02d}", "d": str(value.day)}[token]
    return _DATE_TOKEN.sub(one, code).strip()


def _show_number(value, number_format: str) -> str:
    """A number the way its cell's format writes it: percent, thousands, decimals and a currency sign."""
    code = (number_format or "General").split(";")[0]
    sign = next((s for s in ("$", "€", "£", "¥") if s in code), "")
    code = re.sub(r"\[[^\]]*\]|\"[^\"]*\"|\\.|_.|\*.", "", code)
    if "0" not in code and "#" not in code:
        if isinstance(value, int):
            return str(value)
        text = f"{value:.10g}"
        return text if "e" not in text else f"{value:g}"
    percent = "%" in code
    if percent:
        value = value * 100
    decimals = len(re.sub(r"[^0#]", "", code.split(".", 1)[1])) if "." in code else 0
    try:
        text = f"{value:,.{decimals}f}" if "," in code else f"{value:.{decimals}f}"
    except (ValueError, OverflowError):
        return str(value)
    digits = code.split(".")[0].count("0")   # 0000 pads with zeros
    if digits > 1 and "," not in code:
        whole, dot, rest = text.lstrip("-").partition(".")
        text = ("-" if text.startswith("-") else "") + whole.zfill(digits) + dot + rest
    if sign and text.startswith("-"):
        return "-" + sign + text[1:] + ("%" if percent else "")
    return sign + text + ("%" if percent else "")


def _show(value, number_format: str = "General") -> tuple[str, bool]:
    """(a cell's value as text, whether it sits at the right of its cell as numbers and dates do)."""
    if value is None:
        return "", False
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE", False
    try:
        if isinstance(value, (int, float)):
            return _show_number(value, number_format), True
        if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
            return _show_date(value, number_format), True
    except Exception:   # a format this does not know how to follow: the value as it is
        return _clean(value), True
    if isinstance(value, datetime.timedelta):
        return str(value), True
    return _clean(value), False


_THEME_ORDER = ("lt1", "dk1", "lt2", "dk2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6")


def _theme_colors(wb) -> list[str]:
    """The workbook's ten theme colors as rrggbb, in the order cells number them ([] when it has no theme)."""
    try:
        xml = wb.loaded_theme.decode("utf-8", "replace") if isinstance(wb.loaded_theme, bytes) else str(wb.loaded_theme or "")
        out = []
        for name in _THEME_ORDER:
            found = re.search(rf"<a:{name}>\s*<a:(?:srgbClr val|sysClr [^>]*?lastClr)=\"([0-9A-Fa-f]{{6}})\"", xml)
            if not found:
                return []
            out.append(found.group(1).lower())
        return out
    except Exception:
        return []


def _fill_color(fill, theme: list[str]) -> str | None:
    """A solid fill as #rrggbb, or None for no fill, a pattern, or a fill so near white that it is the page."""
    try:
        if fill is None or fill.fill_type != "solid":
            return None
        color = fill.fgColor
        if color.type == "rgb" and isinstance(color.rgb, str) and len(color.rgb) in (6, 8):
            if len(color.rgb) == 8 and color.rgb[:2] == "00" and color.rgb[2:] == "000000":
                return None   # "no color"
            rgb = color.rgb[-6:].lower()
        elif color.type == "theme" and theme and 0 <= color.theme < len(theme):
            rgb = theme[color.theme]
        elif color.type == "indexed" and 0 <= color.indexed < 64:
            from openpyxl.styles.colors import COLOR_INDEX
            rgb = COLOR_INDEX[color.indexed][-6:].lower()
        else:
            return None
        parts = [int(rgb[i:i + 2], 16) for i in (0, 2, 4)]
        tint = float(color.tint or 0) if color.type == "theme" else 0.0
        parts = [round(p * (1 + tint)) if tint < 0 else round(p + (255 - p) * tint) for p in parts]
        if min(parts) >= 236:
            return None
        return "#" + "".join(f"{max(0, min(p, 255)):02x}" for p in parts)
    except Exception:
        return None


def _sheet_shot(data: bytes) -> Shot:
    openpyxl = toolset.files._need("openpyxl", "Excel support")
    full = _unpacked_size(data) <= FULL_UNPACKED_BYTES
    shot = Shot("sheet")
    try:
        if not full:
            return _sheet_shot_large(openpyxl, data, shot)
        book = openpyxl.load_workbook(io.BytesIO(data))                      # what is typed in each cell: formulas as written
        try:
            values = openpyxl.load_workbook(io.BytesIO(data), data_only=True)   # what Excel last worked each formula out to
        except Exception:
            values = None
        theme, styles = _theme_colors(book), {}
        hidden_sheets = 0
        for ws in book.worksheets:
            if ws.sheet_state != "visible":
                hidden_sheets += 1
                continue
            sheet = Sheet(ws.title)
            worked = values[ws.title]._cells if values is not None and ws.title in values.sheetnames else {}
            for (r, c), cell in ws._cells.items():
                if r > MAX_ROWS or c > MAX_COLS:
                    sheet.cut = sheet.cut or cell.value is not None
                    continue
                look = styles.get(cell._style)
                if look is None:
                    try:
                        look = styles[cell._style] = (bool(cell.font.b), _fill_color(cell.fill, theme), cell.number_format)
                    except Exception:
                        look = styles[cell._style] = (False, None, "General")
                value, formula, source = cell.value, False, None
                if cell.data_type == "f" or (isinstance(value, str) and value.startswith("=")):
                    source = str(getattr(value, "text", value))
                    known = worked.get((r, c))
                    known = known.value if known is not None else None
                    if known is not None:
                        value = known
                    else:   # saved by a program that does not work formulas out (Eustace's own tools): show the formula
                        value, formula = str(getattr(value, "text", value)), True
                if value is None and look[1] is None:
                    continue
                text, right = _show(value, look[2])
                sheet.cells[(r, c)] = Cell(text, right and not formula, look[0], look[1], formula, source)
            for r, dim in ws.row_dimensions.items():
                if dim.hidden:
                    sheet.hidden_rows.add(r)
            for dim in ws.column_dimensions.values():
                if not (dim.min and dim.max):
                    continue
                if dim.hidden:
                    sheet.hidden_cols.update(range(dim.min, min(dim.max, MAX_COLS) + 1))
                elif dim.customWidth and dim.width:
                    sheet.set_widths.update((c, round(dim.width)) for c in range(dim.min, min(dim.max, MAX_COLS) + 1))
            try:
                pane = ws.freeze_panes
                sheet.frozen = max(openpyxl.utils.cell.coordinate_to_tuple(pane)[0] - 1, 0) if pane else 0
            except Exception:
                sheet.frozen = 0
            sheet.finish()
            shot.sheets.append(sheet)
        if hidden_sheets:
            shot.left_out = f"{hidden_sheets} hidden sheet{'s' if hidden_sheets != 1 else ''} not shown"
    except PreviewError:
        raise
    except Exception as e:
        raise PreviewError(f"The workbook could not be read ({type(e).__name__}).") from None
    if not shot.sheets:
        raise PreviewError("The workbook has no sheet to show.")
    return shot


def _sheet_shot_large(openpyxl, data: bytes, shot: Shot) -> Shot:
    """A large workbook: values only, read row by row, without its fills and frozen rows."""
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    try:
        for ws in book.worksheets:
            if getattr(ws, "sheet_state", "visible") != "visible":
                continue
            sheet = Sheet(ws.title)
            for r, row in enumerate(ws.iter_rows(max_row=MAX_ROWS + 1, max_col=MAX_COLS), start=1):
                if r > MAX_ROWS:
                    sheet.cut = True
                    break
                for c, cell in enumerate(row, start=1):
                    if cell.value is not None:
                        formula = isinstance(cell.value, str) and cell.value.startswith("=")
                        text, right = _show(cell.value, getattr(cell, "number_format", "General") or "General")
                        sheet.cells[(r, c)] = Cell(text, right, formula=formula, source=cell.value if formula else None)
            sheet.finish()
            shot.sheets.append(sheet)
    finally:
        book.close()
    shot.left_out = "a large workbook: colors and frozen rows are not shown"
    if not shot.sheets:
        raise PreviewError("The workbook has no sheet to show.")
    return shot


def _csv_shot(data: bytes, tabs: bool) -> Shot:
    text = None
    for encoding in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeError:
            continue
    if text is None:
        text = data.decode("latin-1")
    sheet, shot = Sheet("Rows"), Shot("sheet")
    number = re.compile(r"-?[$€£]?\d[\d,]*(\.\d+)?%?")
    try:
        for r, row in enumerate(csv.reader(io.StringIO(text, newline=""), delimiter="\t" if tabs else ","), start=1):
            if r > MAX_ROWS:
                sheet.cut = True
                break
            for c, value in enumerate(row[:MAX_COLS], start=1):
                if value.strip():
                    sheet.cells[(r, c)] = Cell(_clean(value), bool(number.fullmatch(value.strip())), r == 1)
    except csv.Error as e:
        raise PreviewError(f"It could not be read as rows ({e}).") from None
    sheet.frozen = 1 if sheet.cells else 0
    sheet.finish()
    shot.sheets.append(sheet)
    return shot


_SKIPPED_PLACEHOLDERS = ("slide number", "footer", "date", "header")


def _slide_shapes(shapes, wide: int, high: int, place=lambda x, y, w, h: (x, y, w, h)):
    """Every shape that says something, as a Shape with its place on the slide in parts of the slide's size. A
    group's shapes are measured in the group's own space, so their places are worked out through it."""
    for shape in shapes:
        try:
            kind = toolset.slides._pptx_shape_kind(shape)
            if any(word in kind for word in _SKIPPED_PLACEHOLDERS):
                continue
            box = None
            if None not in (shape.left, shape.top, shape.width, shape.height) and (shape.width or shape.height) and wide and high:
                x, y, w, h = place(shape.left, shape.top, shape.width, shape.height)
                box = (x / wide, y / high, w / wide, h / high)
            if hasattr(shape, "shapes"):
                inner = place
                try:
                    frame = shape._element.grpSpPr.xfrm
                    ox, oy, ow, oh = frame.chOff.x, frame.chOff.y, frame.chExt.cx, frame.chExt.cy
                    gx, gy, gw, gh = place(shape.left, shape.top, shape.width, shape.height)
                    if ow and oh:
                        inner = lambda x, y, w, h, a=(ox, oy, ow, oh, gx, gy, gw, gh): (
                            a[4] + (x - a[0]) * a[6] / a[2], a[5] + (y - a[1]) * a[7] / a[3], w * a[6] / a[2], h * a[7] / a[3])
                except Exception:
                    pass
                yield from _slide_shapes(shape.shapes, wide, high, inner)
            elif getattr(shape, "has_table", False):
                rows = [[_clean(cell.text) for cell in row.cells] for row in list(shape.table.rows)[:60]]
                yield Shape(shape.shape_id, "table", box, rows=rows)
            elif getattr(shape, "has_chart", False):
                yield Shape(shape.shape_id, "chart", box, lines=[(0, _clean(line)) for line in toolset.slides._pptx_chart_lines(shape.chart)[:12]])
            elif "picture" in kind and not (shape.has_text_frame and shape.text_frame.text.strip()):
                if not shape.is_placeholder or getattr(shape, "image", None) is not None:
                    yield Shape(shape.shape_id, "picture", box)
            elif shape.has_text_frame and shape.text_frame.text.strip():
                lines = [(p.level or 0, _clean(p.text)) for p in shape.text_frame.paragraphs if p.text.strip()][:40]
                what = "title" if kind in ("title", "center title", "vertical title") else "subtitle" if kind == "subtitle" else "text"
                bullets = shape.is_placeholder and kind in ("body", "object", "vertical body", "vertical object")
                yield Shape(shape.shape_id, what, box, lines=lines, bullets=bullets, centered=kind in ("center title", "subtitle"))
        except Exception:
            continue   # one shape the library cannot read does not take the slide with it


def _slides_shot(data: bytes) -> Shot:
    _unpacked_size(data)
    try:
        deck = toolset.slides._open_presentation(data)
        shot = Shot("slides")
        wide, high = deck.slide_width or 12192000, deck.slide_height or 6858000
        shot.ratio = high / wide
        slides = list(deck.slides)
        for slide in slides[:MAX_SLIDES]:
            notes = ""
            try:
                if slide.has_notes_slide:
                    notes = _clean(slide.notes_slide.notes_text_frame.text)
            except Exception:
                pass
            shot.slides.append(Slide(list(_slide_shapes(slide.shapes, wide, high)), notes))
        if len(slides) > MAX_SLIDES:
            shot.left_out = f"the first {MAX_SLIDES} of {len(slides)} slides"
    except PreviewError:
        raise
    except Exception as e:
        raise PreviewError(f"The presentation could not be read ({type(e).__name__}).") from None
    return shot


def _text_shot(data: bytes) -> Shot:
    _unpacked_size(data)
    docx = toolset.files._need("docx", "Word support")
    shot = Shot("text")
    try:
        document = docx.Document(io.BytesIO(data))
        from docx.table import Table
        from docx.text.paragraph import Paragraph
        for child in document.element.body.iterchildren():
            if len(shot.paragraphs) >= MAX_PARAGRAPHS:
                shot.left_out = f"the first {MAX_PARAGRAPHS:,} paragraphs"
                break
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "p":
                paragraph = Paragraph(child, document)
                text = _clean(paragraph.text)
                if not text:
                    continue
                style = (paragraph.style.name if paragraph.style is not None else "").lower()
                level = re.match(r"heading (\d)", style)
                what = "title" if style == "title" else f"h{min(int(level.group(1)), 3)}" if level else "bullet" if "list" in style else "body"
                shot.paragraphs.append((what, text))
            elif tag == "tbl":
                for row in Table(child, document).rows:
                    seen, cells = set(), []
                    for cell in row.cells:   # a merged cell is listed once for each column it covers
                        if id(cell._tc) not in seen:
                            seen.add(id(cell._tc))
                            cells.append(_clean(cell.text))
                    shot.paragraphs.append(("table", " │ ".join(cells)))
    except Exception as e:
        raise PreviewError(f"The document could not be read ({type(e).__name__}).") from None
    return shot


def shot_of(data: bytes, kind: str, path: str = "") -> Shot:
    if kind == "sheet":
        if path.lower().endswith((".csv", ".tsv")):
            return _csv_shot(data, path.lower().endswith(".tsv"))
        return _sheet_shot(data)
    return _slides_shot(data) if kind == "slides" else _text_shot(data)


def load(path: str) -> Shot:
    """Reads path into a Shot. Raises PreviewError, worded for the pane, when it cannot be drawn."""
    kind = kind_of(path)
    if kind is None:
        raise PreviewError("The preview draws Excel workbooks, CSV files, PowerPoint decks and Word documents.")
    try:
        return shot_of(read_bytes(path), kind, path)
    except toolset.files.ToolUnavailable as e:
        raise PreviewError(str(e)) from None
    except MemoryError:
        raise PreviewError("It is too large to draw here.") from None


# ---------------------------------------------------------------------
# WHAT CHANGED
# ---------------------------------------------------------------------

def _moved(before: list, after: list) -> dict[int, int | None]:
    """Which of after's entries are new or different, each with the entry of before it took the place of (None
    for one that was put in). The two lists are lined up first, so that one inserted entry does not make every
    one after it count as changed."""
    out: dict[int, int | None] = {}
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if tag in ("replace", "insert"):
            out.update((j, i1 + (j - j1) if tag == "replace" and i1 + (j - j1) < i2 else None) for j in range(j1, j2))
    return out


def _cell_said(cell: Cell, loose: bool = False):
    """What a cell is compared by: a formula by what was typed, since a save by anything but Excel drops its result
    and the same formula would otherwise look changed; everything else by what it shows. loose: without the row
    numbers in a formula, which move with the row when rows are put in above it."""
    if cell.source is not None:
        return ("=", re.sub(r"\d+", "#", cell.source) if loose else cell.source)
    return cell.text


def _sheet_changes(was: Sheet, now: Sheet) -> tuple[set, int]:
    """(the cells of `now` that differ from `was`, how many rows of `was` are gone). The rows are lined up first, so
    a row put in marks itself and not every row below it."""
    def rows(sheet: Sheet) -> list[tuple]:
        by_row: dict[int, list] = {}
        for (r, c), cell in sheet.cells.items():
            if cell.text or cell.source is not None:
                by_row.setdefault(r, []).append((c, _cell_said(cell, loose=True)))
        return [tuple(sorted(by_row.get(r, ()))) for r in range(1, sheet.max_row + 1)]

    old, new = rows(was), rows(now)
    differ, gone = set(), 0

    def compare(old_row: int, new_row: int) -> None:
        loose = old_row != new_row
        for c in range(1, max(was.max_col, now.max_col) + 1):
            a, b = was.cells.get((old_row, c)), now.cells.get((new_row, c))
            said_a = _cell_said(a, loose) if a is not None and (a.text or a.source is not None) else None
            said_b = _cell_said(b, loose) if b is not None and (b.text or b.source is not None) else None
            if said_a != said_b and c <= now.max_col:
                differ.add((new_row, c))

    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == "equal":
            if i1 == j1:      # in place: the row numbers inside its formulas count too
                for k in range(i2 - i1):
                    compare(i1 + k + 1, j1 + k + 1)
            continue
        paired = min(i2 - i1, j2 - j1)
        for k in range(paired):
            compare(i1 + k + 1, j1 + k + 1)
        for j in range(j1 + paired, j2):      # rows put in: all of each
            differ.update((j + 1, c) for c, _ in new[j])
        gone += sum(1 for i in range(i1 + paired, i2) if old[i])
    return differ, gone


def changes(before: Shot | None, after: Shot) -> dict:
    """What differs between two readings of a file: {"cells": {sheet name: {(row, column)}}} for a workbook,
    {"slides": {index}, "shapes": {index: {shape id: its changed lines, or None for all of it}}} for a deck, {"paragraphs": {index}} for a document;
    and "removed": (how many, of what) when rows, slides or paragraphs are gone, which no mark can show. Empty
    when there is nothing to compare with."""
    if before is None or before.kind != after.kind:
        return {}
    if after.kind == "sheet":
        old = {sheet.name: sheet for sheet in before.sheets}
        cells, gone = {}, 0
        for sheet in after.sheets:
            was = old.get(sheet.name)
            if was is None:
                continue
            differ, lost = _sheet_changes(was, sheet)
            gone += lost
            if differ:
                cells[sheet.name] = differ
        out = {"cells": cells} if cells else {}
        return {**out, "removed": (gone, "row")} if gone else out
    if after.kind == "slides":
        said_before, said_after = [s.said() for s in before.slides], [s.said() for s in after.slides]
        moved = _moved(said_before, said_after)
        gone = sum(i2 - i1 - min(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in
                   difflib.SequenceMatcher(None, said_before, said_after, autojunk=False).get_opcodes() if tag != "equal")
        slides, shapes = set(moved), {}
        for index, old_index in moved.items():
            was = before.slides[old_index] if old_index is not None else None
            known = {s.id: s for s in was.shapes} if was is not None else {}
            marks = shapes[index] = {}
            for shape in after.slides[index].shapes:
                old = known.get(shape.id)
                if old is None or old.kind != shape.kind:
                    marks[shape.id] = None                                             # all of it is new
                elif old.said() != shape.said():
                    was_lines, now_lines = (old.rows, shape.rows) if old.rows or shape.rows else (old.lines, shape.lines)
                    marks[shape.id] = set(_moved([_hashable(x) for x in was_lines], [_hashable(x) for x in now_lines]))   # these of its lines or rows
        out = {"slides": slides, "shapes": shapes} if slides else {}
        return {**out, "removed": (gone, "slide")} if gone else out
    paragraphs = set(_moved(before.paragraphs, after.paragraphs))
    gone = sum(i2 - i1 - min(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in
               difflib.SequenceMatcher(None, before.paragraphs, after.paragraphs, autojunk=False).get_opcodes() if tag != "equal")
    out = {"paragraphs": paragraphs} if paragraphs else {}
    return {**out, "removed": (gone, "paragraph")} if gone else out


def _hashable(entry):
    return tuple(_hashable(x) for x in entry) if isinstance(entry, (list, tuple)) else entry


def count_said(changed: dict) -> str:
    """"3 cells changed", "2 slides changed, 1 slide removed", for the pane's first row ("" for nothing)."""
    said = []
    for key, one in (("cells", "cell"), ("slides", "slide"), ("paragraphs", "paragraph")):
        if key in changed:
            n = sum(len(v) for v in changed[key].values()) if key == "cells" else len(changed[key])
            said.append(f"{n:,} {one}{'s' if n != 1 else ''} changed")
            break
    if changed.get("removed"):
        n, one = changed["removed"]
        said.append(f"{n:,} {one}{'s' if n != 1 else ''} removed")
    return ", ".join(said)


# ---------------------------------------------------------------------
# THE FEED: reads the watched file on a thread of its own, again whenever it changes on disk
# ---------------------------------------------------------------------

def _stamp(path: str):
    try:
        info = os.stat(path)
        return (info.st_mtime_ns, info.st_size) if stat.S_ISREG(info.st_mode) else None
    except OSError:
        return None


class Feed:
    """Keeps the newest reading of the watched file in .state: {"path", "shot" or None, "error", "changed", "new",
    "read" (when)}. poll() is called by the view, about once a second while the pane is up and whenever it is
    told to draw again. It never waits on the file: looking at it and reading it both happen on a thread of
    their own, because a file on a network drive that has gone away can take seconds to say so. wake() is called
    from that thread when .state changed."""

    def __init__(self, wake=lambda: None):
        self.wake = wake
        self.state: dict | None = None
        self.serial = 0            # goes up with every new state
        self._key = None           # (path, stamp, before) of the reading that is shown
        self._busy = False
        self._before: tuple = (None, None)   # (where the earlier bytes are kept, their Shot)
        self._missing = None       # since when the watched file has been away

    def poll(self) -> None:
        path = _WATCH["path"]
        if not path:
            if self.state is not None or self._key is not None:
                self.state, self._key = None, None
                self.serial += 1
            return
        if self._busy:
            return
        self._busy = True
        threading.Thread(target=self._look, args=(path, _BEFORE.get(os.path.normcase(path))), name="eustace-preview", daemon=True).start()

    def _look(self, path: str, before: str | None) -> None:
        told = False
        try:
            stamp = _stamp(path)
            key = (os.path.normcase(path), stamp, before)
            if stamp is not None:
                self._missing = None
            elif self.state is not None and self.state.get("shot") is not None and self._key and self._key[0] == key[0]:
                # Shown a moment ago and now gone. A program that saves by writing a new file and swapping it in leaves
                # a moment with no file, so what is shown stays at first; a file that stays away is said to be gone.
                self._missing = self._missing or time.monotonic()
                if time.monotonic() - self._missing >= GONE_SECONDS:
                    self._key = key
                    self.state = {"path": path, "shot": None, "error": "It is no longer there: it was moved, renamed or deleted.",
                                  "changed": {}, "new": False, "read": time.time()}
                    self.serial += 1
                    told = True
                return
            if stamp is None or key == self._key:
                return   # not saved yet, or as it was: what is shown stays
            state = {"path": path, "shot": None, "error": "", "changed": {}, "new": before == "", "read": time.time()}
            try:
                state["shot"] = load(path)
            except PreviewError as e:
                state["error"] = str(e)
            except Exception as e:
                state["error"] = f"It could not be drawn ({type(e).__name__})."
            if state["shot"] is None and time.time() - stamp[0] / 1e9 < SETTLE_SECONDS:
                return   # probably caught half way through a save: looked at again at the next poll
            if state["shot"] is not None and before:
                if self._before[0] != before:
                    try:
                        self._before = (before, shot_of(read_bytes(before), kind_of(path), path))
                    except Exception:
                        self._before = (before, None)
                try:
                    state["changed"] = changes(self._before[1], state["shot"])
                except Exception:
                    state["changed"] = {}      # the file is still shown as it now is, without marks
            if _WATCH["path"] != path:
                return   # another file was asked for meanwhile
            self._key, self.state = key, state
            self.serial += 1
            told = True
        finally:
            self._busy = False
            if told:
                try:
                    self.wake()
                except Exception:
                    pass


# ---------------------------------------------------------------------
# DRAWING
# ---------------------------------------------------------------------

def _fit(text: str, width: int) -> str:
    """text in at most width cells, ending in an ellipsis when it was cut."""
    if width <= 0:
        return ""
    return text if cell_len(text) <= width else set_cell_size(text, width - 1).rstrip() + "…"


def _pad(text: str, width: int, right: bool = False) -> str:
    text = _fit(text, width)
    room = " " * (width - cell_len(text))
    return room + text if right else text + room


def _wrap(text: str, width: int) -> list[str]:
    """text over rows of at most width cells, broken at spaces; a word longer than a row is cut across rows."""
    width = max(width, 1)
    rows, current = [], ""
    for word in text.split():
        while cell_len(word) > width:
            if current:
                rows.append(current)
                current = ""
            head = set_cell_size(word, width).rstrip() or word[0]
            rows.append(head)
            word = word[len(head):]
        if not word:
            continue
        if current and cell_len(current) + 1 + cell_len(word) > width:
            rows.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        rows.append(current)
    return rows


def _on(fill: str) -> str:
    """The text color that reads on a fill: near black on a light one, near white on a dark one."""
    r, g, b = (int(fill[i:i + 2], 16) for i in (1, 3, 5))
    return "#101010" if (r * 299 + g * 587 + b * 114) / 1000 > 140 else "#f4f4f4"   # neither is a color of the theme: they stay as they are in the light one


def draw_sheet(sheet: Sheet, width: int, height: int, top: int, left: int, changed: set) -> tuple[list[Text], dict]:
    """height rows of the sheet from its top-th row and left-th column: the column letters, the workbook's frozen
    rows, then the rows. Text runs on over empty cells to its right, as in Excel. Also what is shown, for the
    row under the grid: {"rows": (first, last, of), "cols": (first, last, of), "more_right", "more_down"}."""
    gutter = len(str(sheet.max_row)) + 2
    cols, x = [], gutter
    clipped = False
    for c in sheet.cols[left:]:
        w = sheet.widths[c]
        if x + w + 1 > width:   # the last column in sight is shown as far as it goes, when that is far enough to read
            clipped = True
            if cols and width - x - 1 < 6:
                break
            w = max(width - x - 1, 1)
        cols.append((c, w))
        x += w + 1
        if clipped:
            break
    out = [Text(no_wrap=True, overflow="crop", end="")]
    out[0].append(" " * gutter, _HEAD)
    for c, w in cols:
        out[0].append(" " + _pad(_letters(c).center(w), w), _HEAD)
    out[0].append(" " * max(width - cell_len(out[0].plain), 0), _HEAD)
    frozen, body = sheet.rows[:sheet.frozen], sheet.rows[sheet.frozen:]
    room = max(height - 1 - len(frozen), 0)
    shown = body[top:top + room]
    for r in frozen + shown:
        line = Text(no_wrap=True, overflow="crop", end="")
        line.append(_pad(str(r), gutter - 1, right=True) + " ", _HEAD)
        i = 0
        while i < len(cols):
            c, w = cols[i]
            cell = sheet.cells.get((r, c))
            span, i = w, i + 1
            if cell is None:
                line.append(" " * (w + 1))
                continue
            if not cell.right and cell_len(cell.text) > w:   # run on over the empty cells that follow, to the pane's edge
                while i < len(cols) and (r, cols[i][0]) not in sheet.cells and cell_len(cell.text) > span:
                    span += cols[i][1] + 1
                    i += 1
                if i == len(cols) and (r, c + 1) not in sheet.cells:
                    span = max(span, min(cell_len(cell.text), width - cell_len(line.plain) - 1))
            is_changed = (r, c) in changed
            if is_changed:
                style = CHANGED + Style(bold=cell.bold)
            elif cell.fill:
                style = Style(color=_on(cell.fill), bgcolor=cell.fill, bold=cell.bold)
            elif cell.formula:
                style = Style(color=_C["dim"], italic=True)
            else:
                style = Style(color=_C["strong"] if cell.bold or r in frozen else _C["text"], bold=cell.bold)
            text = "#" * w if cell.right and cell_len(cell.text) > w else _pad(cell.text, span, cell.right)
            lead = Style(bgcolor=style.bgcolor) if style.bgcolor else Style()
            line.append(" ", lead)
            line.append(text, style)
        out.append(line)
    if changed:   # a cell that was emptied still shows as changed
        for n, r in enumerate(frozen + shown, start=1):
            x = gutter
            for c, w in cols:
                if (r, c) in changed and (r, c) not in sheet.cells:
                    out[n].stylize(CHANGED, x + 1, x + 1 + w)
                x += w + 1
    out += [Text(end="") for _ in range(height - len(out))]
    last_col = cols[-1][0] if cols else 0
    info = {"rows": (shown[0] if shown else 0, shown[-1] if shown else 0, sheet.max_row),
            "cols": (cols[0][0] if cols else 0, last_col, sheet.max_col),
            "more_right": bool(cols) and (clipped or sheet.cols.index(last_col) < len(sheet.cols) - 1),
            "more_down": top + room < len(body), "room": room, "shown_cols": len(cols)}
    return out[:height], info


class _Canvas:
    """A grid of cells to draw a slide on. A character two cells wide takes its cell and leaves the next empty."""

    def __init__(self, width: int, height: int):
        self.width, self.height = width, height
        self.rows = [[(" ", None)] * width for _ in range(height)]
        self.over = 0   # how many times something was written over something else

    def put(self, x: int, y: int, text: str, style) -> None:
        if not 0 <= y < self.height:
            return
        row = self.rows[y]
        if any(ch != " " for ch, _ in row[max(x, 0):max(x, 0) + cell_len(text.strip())]) and text.strip():
            self.over += 1
        for ch in text:
            wide = cell_len(ch)
            if wide == 0:
                continue
            if x < 0 or x + wide > self.width:
                x += wide
                continue
            if row[x][0] == "" and x > 0:
                row[x - 1] = (" ", row[x - 1][1])
            if wide == 2 or (x + 1 < self.width and row[x + 1][0] == ""):
                row[x + 1] = ("" if wide == 2 else " ", style)
            row[x] = (ch, style)
            x += wide

    def lines(self, edge: Style) -> list[Text]:
        out = [Text("┌" + "─" * self.width + "┐", style=edge, no_wrap=True, end="")]
        for row in self.rows:
            line = Text(no_wrap=True, overflow="crop", end="")
            line.append("│", edge)
            for ch, style in row:
                line.append(ch, style or Style())
            line.append("│", edge)
            out.append(line)
        out.append(Text("└" + "─" * self.width + "┘", style=edge, no_wrap=True, end=""))
        return out


def _bullet() -> str:
    return "-" if ui.star._STAR["plain"] else "•"


def _slide_list(slide: Slide, canvas: "_Canvas", changed: dict) -> None:
    """A slide of many small shapes, which would be written over each other at this size: what they say, as a
    list from the top of the slide to the bottom, inside the same frame. Shapes that sit side by side on the
    slide (a drawn table's row, a timeline's labels) share a line."""
    entries = []   # (the title first, how far down the slide, how far across, text, style)
    for shape in slide.shapes:
        whole, marked = shape.id in changed and changed[shape.id] is None, changed.get(shape.id) or ()
        look = lambda n, plain: CHANGED if whole or n in marked else plain
        down, across = (shape.box[1], shape.box[0]) if shape.box else (2.0, 0.0)
        if shape.kind == "picture":
            lines = [("(picture)", look(-1, _DIM))]
        elif shape.kind == "table":
            lines = [(" │ ".join(row), look(n, _STRONG if n == 0 else Style(color=_C["text"]))) for n, row in enumerate(shape.rows)]
        elif shape.kind == "chart":
            lines = [("chart" + (": " + shape.lines[0][1] if shape.lines else ""), look(0, _STRONG))]
        else:
            lines = [("  " * min(level, 3) + text, look(n, _STRONG if shape.kind == "title" else Style(color=_C["text"])))
                     for n, (level, text) in enumerate(shape.lines)]
        entries += [(shape.kind != "title", down + n * 0.0001, across, text, style) for n, (text, style) in enumerate(lines)]
    entries.sort(key=lambda e: e[:3])
    rows: list[list] = []
    for first, down, across, text, style in entries:
        if rows and first and rows[-1][0][0] and len(rows[-1]) < 12 and abs(rows[-1][0][1] - down) < 0.02 and across > rows[-1][-1][2]:
            rows[-1].append((first, down, across, text, style))
        else:
            rows.append([(first, down, across, text, style)])
    more = len(rows) - canvas.height + 1 if len(rows) > canvas.height else 0
    for n, row in enumerate(rows[:canvas.height - 1] if more else rows):
        x = 1
        for _, _, _, text, style in row:
            text = _fit(text, canvas.width - 1 - x)
            if not text:
                break
            canvas.put(x, n, text, style)
            x += cell_len(text) + 2
    if more:
        canvas.put(1, canvas.height - 1, _fit(f"… and {more} more lines", canvas.width - 2), _DIM)


def draw_slide(slide: Slide, ratio: float, width: int, height: int, changed: dict) -> list[Text]:
    """The slide as a small picture of itself, at most width by height cells: a frame in the slide's shape with
    each text box, table, chart and picture where it is on the slide. A cell is about twice as tall as it is
    wide, so the frame has half as many rows as its shape would say. `changed` says which shapes to mark, by id:
    the lines or rows of each that changed, or None for the whole shape. A slide whose shapes would be written
    over each other at this size is listed instead (_slide_list)."""
    wide = max(width - 2, 16)
    high = max(round(wide * ratio / 2), 5)
    if high > height - 2 >= 5:
        high = height - 2
        wide = max(min(round(high * 2 / ratio), wide), 16)
    canvas = _Canvas(wide, high)
    flow = 0   # the next free row for a shape that does not say where it is
    for shape in slide.shapes:
        mark = shape.id in changed and changed[shape.id] is None
        marked = changed.get(shape.id) or ()
        if shape.box is None:
            x0, y0, w, h = 1, min(flow, high - 1), wide - 2, max(high - flow, 1)
        else:
            x0, y0 = int(shape.box[0] * wide), int(shape.box[1] * high)
            w, h = max(round(shape.box[2] * wide), 6), max(round(shape.box[3] * high), 1)
            x0, y0 = max(min(x0, wide - 4), 0), max(min(y0, high - 1), 0)
            w, h = min(w, wide - x0), min(h, high - y0)
        if shape.kind == "picture":
            for y in range(y0, y0 + h):
                canvas.put(x0, y, "░" * w, CHANGED if mark else _LINE)
            if w >= 9:
                canvas.put(x0 + (w - 9) // 2, y0 + h // 2, " picture ", CHANGED if mark else _DIM)
            used = h
        elif shape.kind == "table":
            columns = max((len(r) for r in shape.rows), default=1)
            each = max((w - (columns - 1)) // columns, 3)
            for n, row in enumerate(shape.rows[:h]):
                text = "│".join(_pad(cell, each) for cell in row)
                if n == h - 1 and len(shape.rows) > h:
                    text = _pad(f"… {len(shape.rows) - h + 1} more rows", w)
                canvas.put(x0, y0 + n, _fit(text, w), CHANGED if mark or n in marked else _STRONG if n == 0 else Style(color=_C["text"]))
            used = min(len(shape.rows), h)
        else:
            rows = []
            if shape.kind == "chart":
                rows.append(("chart" + (": " + shape.lines[0][1] if shape.lines else ""), CHANGED if marked else _STRONG))
                rows += [(text, CHANGED if n in marked else _DIM) for n, (_, text) in enumerate(shape.lines[1:], start=1)]
            else:
                plain = _STRONG if shape.kind == "title" else Style(color=_C["text"])
                for n, (level, text) in enumerate(shape.lines):
                    lead = "  " * min(level, 3) + (_bullet() + " " if shape.bullets else "")
                    wrapped = _wrap(text, w - cell_len(lead))
                    style = CHANGED if n in marked else plain
                    rows += [((lead if i == 0 else " " * cell_len(lead)) + part, style) for i, part in enumerate(wrapped)]
            room = max(high - y0, 1)   # text that is too long for its box runs on below it, as it does on the slide
            if len(rows) > room:
                rows = rows[:room]
                rows[-1] = (_fit(rows[-1][0], max(w - 2, 1)) + " …", rows[-1][1])
            start = y0 + (max(h - len(rows), 0) // 2 if shape.kind in ("title", "subtitle") and shape.box is not None else 0)
            for n, (text, style) in enumerate(rows):
                text = _fit(text, w)
                canvas.put(x0 + ((w - cell_len(text)) // 2 if shape.centered else 0), start + n, text, CHANGED if mark else style)
            used = len(rows)
        if shape.box is None:
            flow += used + 1
    if not slide.shapes:
        canvas.put(max((wide - 13) // 2, 0), high // 2, "(empty slide)", _DIM)
    if canvas.over > 2:   # a drawing made of many small shapes: a picture of it this small cannot be read
        canvas = _Canvas(wide, high)
        _slide_list(slide, canvas, changed)
    lines = canvas.lines(_LINE)
    lead = " " * max((width - wide - 2) // 2, 0)
    return [Text(lead, end="").append_text(line) for line in lines]


_TEXT_LOOK = {"title": ("", _STRONG), "h1": ("", _STRONG), "h2": ("", Style(color=_C["blue"], bold=True)),
              "h3": ("", Style(color=_C["blue"])), "bullet": ("• ", Style(color=_C["text"])),
              "table": ("", Style(color=_C["text"])), "body": ("", Style(color=_C["text"]))}


def draw_text(paragraphs: list, width: int, changed: set) -> tuple[list[Text], dict[int, int]]:
    """Every paragraph wrapped to width, with a bar beside the changed ones. Also the row each paragraph starts on."""
    out, starts = [], {}
    before = None
    for n, (what, text) in enumerate(paragraphs):
        lead, style = _TEXT_LOOK.get(what, _TEXT_LOOK["body"])
        if lead and ui.star._STAR["plain"]:
            lead = "- "
        if out and (what in ("title", "h1", "h2", "h3") or (what != before and "table" in (what, before)) or what == before == "body"):
            out.append(Text(end=""))
        starts[n] = len(out)
        parts = _wrap(text, width - 2 - cell_len(lead)) if what != "table" else [_fit(text, width - 2)]
        for i, part in enumerate(parts):
            line = Text(no_wrap=True, overflow="crop", end="")
            line.append("▌ " if n in changed else "  ", Style(color=CHANGED.color))
            line.append((lead if i == 0 else " " * cell_len(lead)) + part, CHANGED if n in changed else style)
            out.append(line)
        before = what
    return out, starts


class Pane:
    """What the pane shows and where in the file it is: which sheet or slide, scrolled how far. draw() gives the
    rows; a click on one is answered by click(). The view owns one Pane and gives it each new state of the Feed."""

    def __init__(self):
        self.state: dict | None = None
        self.tab = 0            # which sheet or slide
        self.top = self.left = 0
        self._spots: list[list[tuple[int, int, tuple]]] = []   # for each drawn row: (from, to, what a click there does)
        self._info: dict = {}
        self._starts: dict = {}
        self._seen_changes = None
        self._want: tuple | None = None
        self._wrapped: tuple = (None, None)
        self._drawn: list[Text] = []   # the rows as last drawn: _spots says what a click on each does
        self.version = 0        # goes up whenever what the pane shows may have changed

    # ---- what there is ------------------------------------------------------------------------------

    def show(self, state: dict | None) -> None:
        """Takes a new reading. A different file starts at its beginning; new changes bring the first of them
        into sight; the same file read again stays where the person scrolled it."""
        same = state is not None and self.state is not None and os.path.normcase(state["path"]) == os.path.normcase(self.state["path"])
        self.state = state
        self.version += 1
        if state is None or state["shot"] is None:
            return
        if not same:
            self.tab = self.top = self.left = 0
            self._seen_changes = None
        self.tab = max(0, min(self.tab, self.count() - 1))
        if state["changed"] and state["changed"] != self._seen_changes:
            self.to_change()
        self._seen_changes = state["changed"]

    def count(self) -> int:
        shot = self.state["shot"] if self.state else None
        if shot is None:
            return 0
        return len(shot.sheets) if shot.kind == "sheet" else len(shot.slides) if shot.kind == "slides" else 1

    def to_change(self) -> None:
        """Puts the first thing the request changed in sight."""
        self.version += 1
        shot, changed = self.state["shot"], self.state["changed"]
        if shot.kind == "sheet" and changed.get("cells"):
            for i, sheet in enumerate(shot.sheets):
                cells = changed["cells"].get(sheet.name)
                if cells:
                    self.tab, self.top, self.left = i, 0, 0
                    self._want = (min(cells)[0], min(c for _, c in cells), max(c for _, c in cells))   # brought into sight at the next draw
                    return
        elif shot.kind == "slides" and changed.get("slides"):
            self.tab = min(changed["slides"])
        elif shot.kind == "text" and changed.get("paragraphs"):
            self.top = -1 - min(changed["paragraphs"])   # a paragraph, turned into its row when the text is next drawn

    def _bring(self, sheet: Sheet, width: int) -> None:
        """Scrolls the sheet so the cells to_change asked for are in sight: a few rows kept above the first, and
        no further right than it takes to see the last changed column (the first one wins when both cannot be)."""
        row, first, last = self._want
        self._want = None
        body = sheet.rows[sheet.frozen:]
        self.top = max(next((n for n, r in enumerate(body) if r >= row), 0) - 3, 0)
        gutter = len(str(sheet.max_row)) + 2

        def seen(left: int) -> list[int]:
            out, x = [], gutter
            for c in sheet.cols[left:]:
                if out and x + sheet.widths[c] + 1 > width:
                    break
                out.append(c)
                x += sheet.widths[c] + 1
            return out
        at = next((n for n, c in enumerate(sheet.cols) if c >= first), 0)
        self.left = next((left for left in range(at + 1) if any(c >= last for c in seen(left))), at)

    # ---- moving about -------------------------------------------------------------------------------

    def go(self, tab: int) -> bool:
        """Shows another sheet or slide (counted from 0). False when there is no such one."""
        if not 0 <= tab < self.count():
            return False
        self.version += 1
        if tab != self.tab:
            self.tab, self.top, self.left, self._want = tab, 0, 0, None
        return True

    def step(self, by: int) -> bool:
        return self.go(self.tab + by)

    def scroll(self, down: int = 0, right: int = 0) -> None:
        shot = self.state["shot"] if self.state else None
        if shot is None:
            return
        self.version += 1
        if shot.kind == "slides":
            if down:
                self.step(1 if down > 0 else -1)
            return
        self._want = None
        self.top = max(self.top + down, 0)
        self.left = max(self.left + right, 0)

    def click(self, x: int, y: int) -> bool:
        """Does what the drawn row y says about a click at column x. False when that is nothing."""
        if not 0 <= y < len(self._spots):
            return False
        for start, end, what in self._spots[y]:
            if start <= x < end:
                if what[0] == "tab":
                    return self.go(what[1])
                if what[0] == "scroll":
                    self.scroll(what[1], what[2])
                    return True
                if what[0] == "change":
                    self.to_change()
                    return True
        return False

    # ---- drawing ------------------------------------------------------------------------------------

    def _first_row(self, width: int) -> Text:
        state = self.state
        name = _plain(os.path.basename(state["path"]))
        said = "new file" if state.get("new") else count_said(state["changed"])
        line = Text(no_wrap=True, overflow="crop", end="")
        line.append(" PREVIEW ", _DIM)
        room = width - 10 - (cell_len(said) + 2 if said else 0)
        line.append(_fit(name, max(room, 8)), _STRONG)
        if said and cell_len(line.plain) + cell_len(said) + 2 <= width:
            line.append(" " * (width - cell_len(line.plain) - cell_len(said) - 1))
            line.append(said, Style(color=_C["green"]))
        return line

    def draw(self, width: int, height: int) -> list[Text]:
        """The pane as exactly height rows of at most width cells (never fewer than 4 rows or 20 cells)."""
        self._drawn = self._draw(width, height)
        for row in self._drawn:
            row.truncate(max(width, 20), overflow="crop")   # whatever a row was made of, it ends at the pane's edge
        return self._drawn

    def _draw(self, width: int, height: int) -> list[Text]:
        width, height = max(width, 20), max(height, 4)
        self._spots = [[] for _ in range(height)]
        self._info = {}
        state = self.state
        if state is None:
            out = [Text(" PREVIEW", style=_DIM, end=""), Text(end="")]
            out += [Text(" " + row, style=_DIM, end="") for row in _wrap(
                "A workbook, deck or document shows here while Eustace works on it. /preview and a file's name shows that file.", width - 2)]
            return (out + [Text(end="") for _ in range(height)])[:height]
        out = [self._first_row(width)]
        shot = state["shot"]
        if shot is None:
            out += [Text(end="")] + [Text(" " + row, style=Style(color=_C["yellow"]), end="") for row in _wrap(state["error"], width - 2)]
            return (out + [Text(end="") for _ in range(height)])[:height]
        body = height - 3   # under the first row and the row of sheets or slides, above the last row
        if shot.kind == "sheet":
            out.append(self._tabs_row([sheet.name for sheet in shot.sheets], set(state["changed"].get("cells", {})), width))
            sheet = shot.sheets[self.tab]
            if self._want is not None:
                self._bring(sheet, width)
            self.left = max(0, min(self.left, len(sheet.cols) - 1))
            self.top = max(0, min(self.top, max(len(sheet.rows) - sheet.frozen - max(body - 1 - sheet.frozen, 1), 0)))
            rows, info = draw_sheet(sheet, width, body, self.top, self.left, state["changed"].get("cells", {}).get(sheet.name, set()))
            out += rows
            self._info.update(info)
            foot = " No rows below" if sheet.frozen else " An empty sheet"
            if info["rows"][0]:
                foot = f" Rows {info['rows'][0]}-{info['rows'][1]} of {info['rows'][2]}" if info["rows"][0] != info["rows"][1] else f" Row {info['rows'][0]} of {info['rows'][2]}"
            if info["cols"][0] and (self.left or info["more_right"]):
                first, last = _letters(info["cols"][0]), _letters(info["cols"][1])
                foot += (f" · columns {first}-{last}" if first != last else f" · column {first}") + f" of {_letters(info['cols'][2])}"
            if sheet.cut:
                foot += " · more not shown"
            out.append(self._last_row(foot, width, height - 1, rows_more=(self.top > 0, info["more_down"]), cols_more=(self.left > 0, info["more_right"])))
        elif shot.kind == "slides":
            count = len(shot.slides)
            line = Text(no_wrap=True, overflow="crop", end="")
            if not count:
                out += [Text(end=""), Text(" The deck has no slides.", style=_DIM, end="")]
                return (out + [Text(end="") for _ in range(height)])[:height]
            self._button(line, 1, " < ", ("tab", self.tab - 1), self.tab > 0)
            line.append(f" Slide {self.tab + 1} of {count} ", _TAB if self.tab in state["changed"].get("slides", ()) else _STRONG)
            self._button(line, 1, " > ", ("tab", self.tab + 1), self.tab < count - 1)
            others = sorted(i for i in state["changed"].get("slides", ()) if i != self.tab)
            if others:
                line.append("  changed: ", _DIM)
                for i in others[:8]:
                    self._button(line, 1, f" {i + 1} ", ("tab", i), True, Style(color=CHANGED.color))
            out.append(line)
            slide = shot.slides[self.tab]
            picture = draw_slide(slide, shot.ratio, width, body, state["changed"].get("shapes", {}).get(self.tab, {}))
            out += picture
            left = body - len(picture)
            if slide.notes and left >= 2:
                notes = _wrap("Notes: " + slide.notes, width - 2)
                if len(notes) > left:
                    notes = notes[:left]
                    notes[-1] = _fit(notes[-1], width - 4) + " …"
                out += [Text(" " + row, style=_DIM, end="") for row in notes]
            out += [Text(end="") for _ in range(height - 1 - len(out))]
            title = slide.title()
            out = out[:height - 1] + [self._last_row(" " + (_fit(title, width - 28) if title else "Wheel or < > for other slides"), width, height - 1)]
        else:
            out.append(Text(f" {len(shot.paragraphs):,} paragraph{'s' if len(shot.paragraphs) != 1 else ''} of text", style=_DIM, end=""))
            if self._wrapped[0] != (id(shot), width, ui.star._STAR["plain"]):   # wrapping a long document again at every scroll is slow
                self._wrapped = ((id(shot), width, ui.star._STAR["plain"]), draw_text(shot.paragraphs, width, state["changed"].get("paragraphs", set())))
            rows, self._starts = self._wrapped[1]
            if self.top < 0:   # asked to show a paragraph (to_change)
                self.top = max(self._starts.get(-1 - self.top, 0) - 2, 0)
            self.top = max(0, min(self.top, max(len(rows) - body, 0)))
            shown = rows[self.top:self.top + body]
            out += shown + [Text(end="") for _ in range(body - len(shown))]
            foot = f" Rows {self.top + 1}-{self.top + len(shown)} of {len(rows)}" if rows else " No text"
            out.append(self._last_row(foot, width, height - 1, rows_more=(self.top > 0, self.top + body < len(rows))))
        return (out + [Text(end="") for _ in range(height)])[:height]

    def _button(self, line: Text, row: int, label: str, what: tuple, live: bool, style: Style = _LINK) -> None:
        start = cell_len(line.plain)
        line.append(label, style if live else _LINE)
        if live and row < len(self._spots):
            self._spots[row].append((start, start + cell_len(label), what))

    def _tabs_row(self, names: list[str], changed: set, width: int) -> Text:
        """The workbook's sheets, the one shown picked out. When they do not all fit, the row starts further
        along so the one shown is always on it."""
        labels = [f" {_fit(_plain(name).replace(chr(10), ' ').replace(chr(9), ' '), 20)}{'*' if name in changed else ''} " for name in names]
        first = 0
        while first < self.tab and sum(cell_len(label) for label in labels[first:self.tab + 1]) + (2 if first else 0) + 2 > width:
            first += 1
        line = Text(no_wrap=True, overflow="crop", end="")
        if first:
            self._button(line, 1, "< ", ("tab", self.tab - 1), True)
        for i in range(first, len(labels)):
            if cell_len(line.plain) + cell_len(labels[i]) > width - 2 and i > self.tab:
                self._button(line, 1, " >", ("tab", self.tab + 1), True)
                break
            self._button(line, 1, labels[i], ("tab", i), True, _TAB if i == self.tab else Style(color=CHANGED.color if names[i] in changed else _C["dim"]))
        return line

    def _last_row(self, said: str, width: int, row: int, rows_more=(False, False), cols_more=(False, False)) -> Text:
        """What part of the file is in sight, then arrows that scroll it (they are there to click; the wheel
        does the same) and, when the request changed something, a way back to it."""
        line = Text(no_wrap=True, overflow="crop", end="")
        buttons = []
        if self.state and self.state["changed"]:
            buttons.append((" changes ", ("change",), True))
        if any(cols_more):
            buttons += [(" < ", ("scroll", 0, -3), cols_more[0]), (" > ", ("scroll", 0, 3), cols_more[1])]
        if any(rows_more):
            buttons += [(" ^ ", ("scroll", -8, 0), rows_more[0]), (" v ", ("scroll", 8, 0), rows_more[1])]
        room = width - sum(cell_len(label) for label, _, _ in buttons) - 1
        left_out = self.state["shot"].left_out if self.state and self.state["shot"] is not None else ""
        if left_out and cell_len(said) + cell_len(left_out) + 3 <= room:
            said += " · " + left_out
        line.append(_pad(said, max(room, 0)), _DIM)
        for label, what, live in buttons:
            self._button(line, row, label, what, live)
        return line


FEED = Feed()   # the one reading and the one pane: the view draws them, and /preview moves the pane about
PANE = Pane()


def reset() -> None:
    """Another conversation: nothing is watched, and the pane is empty."""
    forget()
    FEED.state, FEED._key, FEED._before = None, None, (None, None)
    FEED.serial += 1
    PANE.show(None)


# ---------------------------------------------------------------------
# A COPY TO LOOK AT IN THE REAL PROGRAM (/preview open)
# ---------------------------------------------------------------------

def _copies_folder() -> str:
    return os.path.join(core.env.EUSTACE_HOME, "preview")


def clear_copies() -> None:
    """Deletes the copies /preview open made. One that is still open in its program stays until the next time."""
    folder = _copies_folder()
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        try:
            os.chmod(os.path.join(folder, name), stat.S_IWRITE | stat.S_IREAD)
            os.remove(os.path.join(folder, name))
        except OSError:
            pass
    try:
        os.rmdir(folder)
    except OSError:
        pass


atexit.register(clear_copies)


def open_copy(path: str) -> tuple[bool, str]:
    """Opens a read-only copy of path in the program Windows uses for it, so the real file stays free for Eustace
    to save over while the person looks. Returns (whether it opened, what to tell them)."""
    name = os.path.basename(path)
    shown = security.paths._visible_controls(name)
    ext = os.path.splitext(path.rstrip(" ."))[1].lower()
    if ext not in toolset.desktop.ALLOWED_OPEN_EXTENSIONS or security.paths._is_sensitive_canon(path) or security.paths._has_link_component(path):
        return False, f"Eustace only opens documents, and {shown} isn't one it can open."
    try:
        data = read_bytes(path)
    except PreviewError as e:
        return False, f"{shown}: {e}"
    clear_copies()
    folder = _copies_folder()
    stem, _ = os.path.splitext(name)
    copy = os.path.join(folder, f"{stem} (copy to look at){ext}")
    try:
        os.makedirs(folder, exist_ok=True)
        if os.path.exists(copy):   # the earlier copy is still open in its program
            copy = os.path.join(folder, f"{stem} (copy to look at {time.strftime('%H%M%S')}){ext}")
        with open(copy, "wb") as f:
            f.write(data)
        os.chmod(copy, stat.S_IREAD)
        os.startfile(copy)
    except OSError as e:
        return False, f"Could not open a copy of {shown} ({e.strerror or e})."
    return True, (f"Opened a read-only copy of {shown}. It is a picture of the file as it is now: changes made after this "
                  "are not in it, and nothing typed into it reaches the real file.")
