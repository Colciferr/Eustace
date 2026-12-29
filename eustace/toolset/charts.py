"""Charts drawn from a small description."""

import datetime
import math
import re
from rich.cells import cell_len, set_cell_size
from rich.markup import escape
from rich.text import Text

import eustace.toolset.notes  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, toolset, ui

# =====================================================================
# CHARTS. One tool takes a small description of a chart (its type, labels and numbers) and Eustace draws it:
# the model never lays out characters itself, which costs tokens and comes out crooked. The drawing is plain
# text cells, so the same chart goes in the conversation, in the side panel and in a summary. Every series has
# its own fill or line pattern or marker as well as its own color, and every bar its number, so nothing is told
# by color alone. Two sets of characters: the fine one (eighths of a cell's height) for the star font and hosted
# terminals, and one that keeps to what every classic console font has (full, half and shaded blocks, single
# and double lines).
# A chart that fits comfortably in the side panel goes into Eustace's notes; any other is printed in the
# conversation. Eustace decides that from the drawn size, so the model does not have to know the window.
# =====================================================================

CHART_TYPES = ("bar", "stacked", "stacked100", "share", "donut", "column", "stacked_column", "waterfall", "line", "area", "combo", "spark", "scatter", "gantt")
_CHART_ALIASES = {
    "bars": "bar", "hbar": "bar", "horizontal_bar": "bar", "barh": "bar", "grouped": "bar", "grouped_bar": "bar",
    "clustered_bar": "bar",
    "stacked_bar": "stacked", "stack": "stacked",
    "100_stacked": "stacked100", "100%_stacked": "stacked100", "stacked_100": "stacked100", "stacked_100%": "stacked100",
    "percent_stacked": "stacked100", "stacked_percent": "stacked100", "100%_stacked_bar": "stacked100", "100_stacked_bar": "stacked100",
    "pie": "share", "proportion": "share", "percent": "share", "shares": "share",
    "doughnut": "donut", "ring": "donut",
    "columns": "column", "vbar": "column", "vertical_bar": "column", "histogram": "column",
    "clustered_column": "column", "grouped_column": "column",
    "column_stacked": "stacked_column", "stacked_columns": "stacked_column",
    "bridge": "waterfall", "walk": "waterfall",
    "lines": "line", "trend": "line", "time_series": "line", "timeseries": "line",
    "stacked_area": "area", "areas": "area",
    "bar_line": "combo", "column_line": "combo", "line_column": "combo", "combination": "combo", "pareto": "combo",
    "burndown": "line", "burn_down": "line", "burnup": "line", "burn_up": "line",
    "sparkline": "spark", "sparklines": "spark", "sparks": "spark",
    "scatterplot": "scatter", "scatter_plot": "scatter", "points": "scatter", "xy": "scatter",
    "timeline": "gantt", "schedule": "gantt", "roadmap": "gantt",
}
# A name above that loses something on the way is said in the answer. (A histogram of bare values is counted into
# ranges: see _chart_histogram.)
_CHART_DRAWN_AS: dict[str, str] = {}
# Types there are none of yet, and what gives the same answer today. Said with the list of types, so the model's
# second call is the right one.
_CHART_INSTEAD = {
    "dual_axis": "Two scales on one chart mislead. Use combo when the measures share a unit, else one chart for each.",
    "bullet": "For actual against target use bar with two series, Actual and Target.",
    "heatmap": "A grid of numbers reads best as a table in your reply; for the make-up of each row's total use stacked.",
    "bubble": "Use scatter for the two measures and say the third in your reply.",
    "funnel": "Use bar with the stages in order.",
    "milestones": "Use gantt: a step with a start and no end is a one-day milestone.",
}
_CHART_INSTEAD.update({"dual": _CHART_INSTEAD["dual_axis"], "secondary_axis": _CHART_INSTEAD["dual_axis"], "milestone": _CHART_INSTEAD["milestones"]})
# Eight hues in a fixed order, picked for a dark window and checked for people who do not see every color
# (neighbors stay apart). A ninth part is never a new color: the smallest parts are added up as "Other".
CHART_COLORS = ("#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263")
_CHART_FILLS = "█▓▒░"                # a series' fill; with the color, never instead of it
_CHART_MARKS = "•■▲○"                # a series' marker in a scatter chart, and the third and fourth line
_CHART_LINES = ("─│╭╮╰╯", "═║╔╗╚╝")  # level, upright, and the four corners: first and second line
_LEVELS = " ▁▂▃▄▅▆▇█"
_CHART_STACKS = ("stacked", "stacked100", "stacked_column")   # parts piled into each label's total
MAX_CHART_SERIES = 4                 # series told apart by pattern: bar groups, lines, scatter
MAX_CHART_PARTS = 8                  # parts of a whole, and the layers of a stacked bar
MAX_CHART_ROWS = 30                  # labels drawn as rows; the rest are counted
MAX_CHART_VALUES = 2000              # numbers in one series
MAX_GANTT_STEPS = 200                # steps of a schedule: what a chart in a file takes; the window draws MAX_CHART_ROWS
GANTT_DATES_WIDTH = 56               # a schedule this wide has each step's dates in words beside its bar
MAX_GANTT_DAYS = 36600               # a schedule longer than a century has a mistyped year in it
MAX_CHART_TITLE = 80
MAX_CHART_WIDTH = 76
CHART_MIN_WIDTH = 24                 # nothing is drawn narrower than this, whatever is asked
MAX_CHART_BAR = 40                   # cells in the longest bar: longer ones are no easier to compare
CHART_PAD_ROWS = 9                   # a chart no taller than this, with nothing shortened, fits the side panel comfortably
_CHART_MISSING = ("", "-", "–", "—", "n/a", "na", "none", "null", "nan")
Row = list                           # one drawn row: [(key, text)], key a series number, "dim", or None for plain text


def _chart_drawable(number: float) -> float:
    """number, unless it is too large to put on a scale with others (the arithmetic of a scale runs out)."""
    if abs(number) > 1e15:
        raise ValueError(number)
    return number


def _chart_number(value):
    """A number as the model sent it: 48750, "48,750", "$48,750", "45%", "(1,200)". None for a gap; raises
    ValueError for anything else."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(repr(value))
    if isinstance(value, (int, float)):
        return _chart_drawable(float(value)) if math.isfinite(value) else None
    if not isinstance(value, str):
        raise ValueError(repr(value))
    s = value.strip()
    if s.lower() in _CHART_MISSING:
        return None
    negative = s.startswith("(") and s.endswith(")")
    s = re.sub(r"[,$€£¥%\s_]", "", s.strip("()"))
    scale = {"k": 1e3, "m": 1e6, "b": 1e9}.get(s[-1:].lower(), 1) if s[-1:].isalpha() else 1
    number = float(s[:-1] if scale != 1 else s) * scale   # ValueError for text that is not a number
    if not math.isfinite(number):
        return None
    return _chart_drawable(-number if negative else number)


def _chart_num(v: float, short: bool = False) -> str:
    a = abs(v)
    if a >= 1e7 or (short and a >= 1e4):
        for size, letter in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
            if a >= size or round(a * 1000 / size, 1) >= 1000:
                return f"{v / size:.1f}".removesuffix(".0") + letter
    if a >= 1e15:
        return f"{v:.2g}"
    if v == int(v):
        return f"{int(v):,}"
    if short:   # three figures say enough beside an axis or in a narrow column
        return f"{v:,.0f}" if a >= 1000 else f"{float(f'{v:.3g}'):g}"
    text = f"{v:,.1f}" if a >= 100 else f"{v:,.2f}" if a >= 0.1 else f"{v:.2g}"
    return text.rstrip("0").rstrip(".") if "." in text and "e" not in text else text


def _chart_value(v, unit: str = "", short: bool = False) -> str:
    if v is None:
        return "n/a"
    text = _chart_num(v, short)
    if unit in ("$", "€", "£", "¥"):
        return ("-" if text.startswith("-") else "") + unit + text.lstrip("-")
    return text + ("%" if unit == "%" else f" {unit}" if unit else "")


def _chart_fit(text: str, width: int) -> str:
    """text in exactly width cells: padded, or cut with an ellipsis."""
    if cell_len(text) > width:
        text = set_cell_size(text, max(width - 1, 0)).rstrip() + "…" if width > 0 else ""
    return set_cell_size(text, width)


def _chart_split(sizes: list[float], cells: int, least: bool = True) -> list[int]:
    """cells shared out in proportion to sizes, each to a whole number, adding up exactly (largest remainders
    first). least: a part that is more than nothing gets a cell while there are cells to give."""
    total = sum(sizes)
    if total <= 0 or cells <= 0:
        return [0] * len(sizes)
    exact = [s / total * cells for s in sizes]
    out = [int(e) for e in exact]
    for i in sorted(range(len(sizes)), key=lambda i: (out[i] - exact[i], i))[:cells - sum(out)]:
        out[i] += 1
    for i in sorted((i for i, s in enumerate(sizes) if least and s > 0 and out[i] == 0), key=lambda i: -sizes[i]):
        longest = max(range(len(sizes)), key=lambda j: (out[j], out[j] - exact[j]))   # of equals, the one rounded up the most
        if out[longest] <= 1:
            break
        out[longest] -= 1
        out[i] = 1
    return out


def _chart_fill(series: int, fine: bool) -> str:
    """The character a bar of that series is made of. The first series is solid, in a block that stops short of
    the top of its cell (the star font has one an eighth short; every console font has the half block), so the
    bars of two rows never join into one shape. The others are shaded, which tells them apart by itself."""
    return _CHART_FILLS[series % len(_CHART_FILLS)] if series % len(_CHART_FILLS) else "▇" if fine else "▄"


def _chart_bar(cells: float, series: int, fine: bool) -> str:
    """A bar of that many cells, in whole cells: its number stands beside it. A value that is more than nothing
    always shows."""
    return _chart_fill(series, fine) * max(round(cells), 1) if cells > 0 else ""


def _chart_legend(names: list[str], marks: list[str], width: int) -> list[Row]:
    """What each pattern stands for, as many to a row as fit."""
    rows: list[Row] = [[]]
    used = 0
    for n, (name, mark) in enumerate(zip(names, marks)):
        name = _chart_fit(name, min(cell_len(name), max(width - cell_len(mark) - 1, 1)))
        need = cell_len(mark) + 1 + cell_len(name)
        if used and used + 2 + need > width:
            rows.append([])
            used = 0
        if used:
            rows[-1].append((None, "  "))
            used += 2
        rows[-1] += [(n, mark), (None, " " + name)]
        used += need
    return rows


def _chart_bars(spec: dict, width: int, fine: bool, tall: bool) -> tuple[list[Row], bool, list[str]]:
    labels, series, unit = spec["labels"], spec["series"], spec["unit"]
    notes = []
    stacked = spec["type"] == "stacked"
    most = MAX_CHART_ROWS if stacked else max(MAX_CHART_ROWS // len(series), 1)   # side by side, each series is a row
    if len(labels) > most:
        notes.append(f"the first {most} of {len(labels)} labels are drawn")
        labels = labels[:most]
    values = [[s["values"][i] for s in series] for i in range(len(labels))]
    ends = [sum(v or 0 for v in row) for row in values] if stacked else [v for row in values for v in row if v is not None]
    low, high = min([0.0] + ends), max([0.0] + ends)
    span = (high - low) or 1.0
    shown = [[_chart_value(sum(v or 0 for v in row), unit)] if stacked else [_chart_value(v, unit) for v in row] for row in values]
    if max(cell_len(t) for row in shown for t in row) > max(width // 4, 6):
        shown = [[_chart_value(sum(v or 0 for v in row), unit, True)] if stacked else [_chart_value(v, unit, True) for v in row]
                 for row in values]
    value_w = max(cell_len(t) for row in shown for t in row)
    longest = max(cell_len(label) for label in labels)
    label_w = min(longest, max(width - value_w - 2 - max(width // 3, 6), 4))
    room = min(max(width - label_w - value_w - 2, 3), MAX_CHART_BAR)
    tight = label_w < longest
    zero = round(-low / span * room)
    if low < 0 < high:
        zero = min(max(zero, 1), room - 1)
    rows: list[Row] = []
    for i, label in enumerate(labels):
        if stacked:
            sizes = [max(v or 0, 0) for v in values[i]]
            cells = _chart_split(sizes, max(round(sum(sizes) / span * room), 1 if sum(sizes) > 0 else 0))
            bar = [(n, _CHART_FILLS[n % len(_CHART_FILLS)] * c) for n, c in enumerate(cells) if c]
            drawn = sum(cells)
            if i and tall and len(labels) <= MAX_CHART_ROWS // 2:   # layers fill their cells, so only an empty row parts two bars
                rows.append([])
            rows.append([(None, _chart_fit(label, label_w) + " "), *bar, (None, " " * (room - drawn + 1) + shown[i][0].rjust(value_w))])
            continue
        for n, v in enumerate(values[i]):
            bar = _chart_bar(abs(v or 0) / span * room, n, fine)
            bar = bar[-zero:] if (v or 0) < 0 and zero else bar[:room - zero]
            before = zero - len(bar) if (v or 0) < 0 else zero
            rows.append([(None, _chart_fit(label if n == 0 else "", label_w) + " " + " " * before), (n, bar),
                         (None, " " * (room - before - len(bar) + 1) + shown[i][n].rjust(value_w))])
    if len(series) > 1:
        rows += _chart_legend([s["name"] for s in series], [_chart_fill(n, fine) * 2 for n in range(len(series))], width)
    return rows, tight, notes


def _chart_fold_parts(parts: list[tuple[str, float]]) -> tuple[list[tuple[str, float]], int]:
    """At most MAX_CHART_PARTS parts of a whole: the largest as they stand, in their order, and the smallest added up
    as one "Other (n)". Returns the parts and how many were added up. One rule for the window, a sheet and a slide."""
    if len(parts) <= MAX_CHART_PARTS:
        return parts, 0
    keep = sorted(sorted(range(len(parts)), key=lambda i: -parts[i][1])[:MAX_CHART_PARTS - 1])
    rest = [p for i, p in enumerate(parts) if i not in keep]
    return [parts[i] for i in keep] + [(f"Other ({len(rest)})", sum(v for _, v in rest))], len(rest)


def _chart_share(spec: dict, width: int, _fine: bool, tall: bool) -> tuple[list[Row], bool, list[str]]:
    """Parts of one whole: a strip the width of the chart cut into the parts, and under it each part's pattern,
    name, percent and number. It is what a pie is for, in a shape a row of text can show."""
    unit, notes = spec["unit"], []
    parts = [(label, v or 0) for label, v in zip(spec["labels"], spec["series"][0]["values"])]
    parts, folded = _chart_fold_parts(parts)
    if folded:
        notes.append(f"the {folded} smallest parts are added up as Other")
    total = sum(v for _, v in parts)
    strip = _chart_split([v for _, v in parts], min(width, MAX_CHART_BAR + 12))
    rows: list[Row] = [[(n, _CHART_FILLS[n % len(_CHART_FILLS)] * c) for n, c in enumerate(strip) if c]]
    percents = _chart_split([v for _, v in parts], 100, least=False)
    percent = [f"{p}%" if p or not v else "<1%" for p, (_, v) in zip(percents, parts)]
    shown = [_chart_value(v, unit) for _, v in parts]
    if max(map(cell_len, shown)) > max(width // 4, 6):
        shown = [_chart_value(v, unit, True) for _, v in parts]
    value_w = max(map(cell_len, shown))
    longest = max(cell_len(label) for label, _ in parts)
    same = shown == percent   # parts given in percent that add up to 100: the number would say the percent twice
    total_text = _chart_value(total, unit, shown != [_chart_value(v, unit) for _, v in parts])
    value_w = max(value_w, cell_len(total_text))
    with_values = not same and width - 3 - 5 - value_w - 1 >= min(longest, 10)
    label_w = max(min(longest, width - 3 - 5 - (value_w + 1 if with_values else 0)), 2)   # "Total" stands in the label's column and two more cells
    for n, (label, _) in enumerate(parts):
        rows.append([(n, _CHART_FILLS[n % len(_CHART_FILLS)] * 2), (None, " " + _chart_fit(label, label_w) + percent[n].rjust(5)
                                                                   + (" " + shown[n].rjust(value_w) if with_values else ""))])
    if tall or with_values:
        rows.append([("dim", _chart_fit("Total", label_w + 3) + "100%".rjust(5) + (" " + total_text.rjust(value_w) if with_values else ""))])
    return rows, label_w < longest or not (with_values or same), notes


def _chart_buckets(values: list, count: int) -> list:
    """values in count buckets, each the mean of what falls in it (None where nothing does)."""
    out = []
    for b in range(count):
        chunk = [v for v in values[b * len(values) // count:max((b + 1) * len(values) // count, b * len(values) // count + 1)] if v is not None]
        out.append(sum(chunk) / len(chunk) if chunk else None)
    return out


def _chart_stretch(values: list, count: int) -> list:
    """values spread over count columns: fewer columns than values are bucket means, more are straight lines
    between the values. A gap stays a gap."""
    n = len(values)
    if n > count:
        return _chart_buckets(values, count)
    if n == 1:
        return [values[0]] * count
    out = []
    for x in range(count):
        at = x * (n - 1) / (count - 1) if count > 1 else 0
        left = min(int(at), n - 2)
        a, b = values[left], values[left + 1]
        share = at - left
        out.append(a if share < 1e-9 else b if share > 1 - 1e-9 else None if a is None or b is None else a + (b - a) * share)
    for i, v in enumerate(values):   # a value with a gap beside it still has the column it stands over
        if v is not None and count > 1:
            out[round(i * (count - 1) / (n - 1))] = v
    return out


def _chart_axis(texts: list[str], at: list[int], width: int) -> str:
    """One row of axis labels, each starting at (or pulled back to fit by) its column; one that would run into
    the label before it is left out."""
    row, taken = [" "] * width, []
    for text, x in zip(texts, at):
        text = text[:width]
        x = max(min(x, width - len(text)), 0)
        if text and all(x > end + 1 or x + len(text) < start for start, end in taken):
            row[x:x + len(text)] = text
            taken.append((x, x + len(text) - 1))
    return "".join(row).rstrip()


def _chart_x_labels(labels: list[str], columns: list[int], width: int) -> str:
    """The labels under a plot: all of them when they fit, else the first, the last and the ones between that
    have room."""
    labels = [cell_len(label) == len(label) and label or label.encode("ascii", "replace").decode() for label in labels]
    if not labels:
        return ""
    picks = list(range(len(labels)))
    while len(picks) > 2 and sum(len(labels[i]) + 1 for i in picks) > width:
        picks = picks[:-1:2] + [picks[-1]]
    first, last = picks[0], picks[-1]
    row = _chart_axis([labels[i] for i in (first, last) if i in picks] + [labels[i] for i in picks[1:-1]],
                      [columns[i] for i in (first, last) if i in picks] + [columns[i] for i in picks[1:-1]], width)
    return row


def _chart_gutter(top: str, bottom: str, height: int, middle: str = "") -> list[str]:
    """The scale at the left of a plot: its top and bottom values (and the middle one when the plot is tall
    enough), each with a tick."""
    w = max(cell_len(top), cell_len(bottom), cell_len(middle))
    rows = [" " * w + " │"] * height
    rows[0] = top.rjust(w) + " ┤"
    rows[-1] = bottom.rjust(w) + " ┤"
    if middle and height >= 5:
        rows[height // 2] = middle.rjust(w) + " ┤"
    return rows


def _chart_columns(spec: dict, width: int, fine: bool, tall: bool) -> tuple[list[Row], bool, list[str]]:
    values, unit = spec["series"][0]["values"], spec["unit"]
    labels = spec["labels"] or [str(n + 1) for n in range(len(values))]
    height = 7 if tall else 4
    high = max([v for v in values if v is not None] + [0.0]) or 1.0
    gutter = _chart_gutter(_chart_value(high, unit, True), _chart_value(0.0, unit, True), height)
    room = max(width - cell_len(gutter[0]), 4)
    tight = len(values) > room
    if tight:
        values = _chart_buckets(values, room)
        labels = [labels[b * len(labels) // room] for b in range(room)]
    n = len(values)
    wide = max(min((room + 1) // n - 1, 6 if tall else 3), 1)
    gap = 1 if n * (wide + 1) - 1 <= room else 0
    steps = 8 if fine else 2
    glyphs = _LEVELS if fine else " ▄█"
    level = [0 if not v else max(round(v / high * height * steps), 1) for v in values]
    rows: list[Row] = []
    for r in range(height - 1, -1, -1):
        cells = (" " * gap).join(glyphs[min(max(lv - r * steps, 0), steps)] * wide for lv in level)
        rows.append([("dim", gutter[height - 1 - r]), (0, cells.rstrip())])
    lead = " " * cell_len(gutter[0])
    rows.append([("dim", lead + _chart_x_labels(labels, [i * (wide + gap) for i in range(n)], room))])
    return rows, tight, []


def _chart_spark(spec: dict, width: int, fine: bool, _tall: bool) -> tuple[list[Row], bool, list[str]]:
    """One small row a series: its name, its shape from its lowest to its highest value, and where it started
    and ended."""
    unit = spec["unit"]
    names = [s["name"] for s in spec["series"]]
    name_w = min(max(map(cell_len, names)), max(width // 3, 4)) if any(names) else 0
    ends = []
    for s in spec["series"]:
        real = [v for v in s["values"] if v is not None]
        ends.append(f"{_chart_value(real[0], unit, True)}→{_chart_value(real[-1], unit, True)}" if real else "n/a")
    end_w = max(map(cell_len, ends))
    room = min(max(width - (name_w + 1 if name_w else 0) - end_w - 1, 4), MAX_CHART_BAR)
    tight = name_w < max(map(cell_len, names)) or any(len(s["values"]) > room for s in spec["series"])
    steps, height, glyphs = (8, 1, _LEVELS) if fine else (2, 2, " ▄█")
    rows: list[Row] = []
    for n, s in enumerate(spec["series"]):
        values = _chart_buckets(s["values"], room) if len(s["values"]) > room else s["values"]
        real = [v for v in values if v is not None]
        low, high = (min(real), max(real)) if real else (0.0, 1.0)
        span = (high - low) or 1.0
        level = [0 if v is None else 1 + round((v - low) / span * (height * steps - 1)) if high > low else (height * steps + 1) // 2
                 for v in values]
        for r in range(height - 1, -1, -1):
            cells = "".join(glyphs[min(max(lv - r * steps, 0), steps)] for lv in level)
            last = r == 0
            rows.append([(None, (_chart_fit(names[n] if last else "", name_w) + " ") if name_w else ""), (n, cells),
                         (None, " " + ends[n] if last else "")])
    return rows, tight, []


def _chart_plot_size(width: int, gutter: int, tall: bool) -> tuple[int, int]:
    return max(width - gutter, 6), (9 if tall else 5)


def _chart_lines(spec: dict, width: int, _fine: bool, tall: bool) -> tuple[list[Row], bool, list[str]]:
    series, unit = spec["series"], spec["unit"]
    real = [v for s in series for v in s["values"] if v is not None]
    low, high = min(real), max(real)
    if low == high:
        low, high = low - 1, high + 1
    top, bottom, middle = (_chart_value(v, unit, True) for v in (high, low, (high + low) / 2))
    if len({top, bottom, middle}) < 3:   # three figures do not tell them apart: write them out
        top, bottom, middle = (_chart_value(v, unit) for v in (high, low, (high + low) / 2))
    gutter_w = max(map(cell_len, (top, bottom, middle))) + 2
    points = max(len(s["values"]) for s in series)
    room, height = _chart_plot_size(width, gutter_w, tall)
    plot = min(room, 60) if points > 1 else min(room, max([3] + [len(label) for label in spec["labels"][:1]]))
    gutter = _chart_gutter(top, bottom, height, middle)
    grid: list[list[tuple]] = [[(None, " ")] * plot for _ in range(height)]
    for n, s in enumerate(series):
        ys = _chart_stretch(s["values"], plot)
        at = [None if y is None else round((y - low) / (high - low) * (height - 1)) for y in ys]
        for x, r in enumerate(at):
            if r is None:
                continue
            if n >= len(_CHART_LINES):
                grid[height - 1 - r][x] = (n, _CHART_MARKS[n % len(_CHART_MARKS)])
                continue
            flat, up, top_left, top_right, bottom_left, bottom_right = _CHART_LINES[n]
            before = at[x - 1] if x else None
            if before is None or before == r:
                grid[height - 1 - r][x] = (n, flat)
                continue
            rising = r > before
            grid[height - 1 - before][x] = (n, bottom_right if rising else top_right)
            grid[height - 1 - r][x] = (n, top_left if rising else bottom_left)
            for between in range(min(before, r) + 1, max(before, r)):
                grid[height - 1 - between][x] = (n, up)
    rows = [[("dim", gutter[i])] + _chart_runs(grid[i]) for i in range(height)]
    labels = spec["labels"]
    if labels:
        columns = [round(i * (plot - 1) / (len(labels) - 1)) if len(labels) > 1 else 0 for i in range(len(labels))]
        # One point is drawn three cells wide, which is no room for its label: that has the whole row.
        rows.append([("dim", " " * cell_len(gutter[0]) + _chart_x_labels(labels, columns, plot if points > 1 else room))])
    if len(series) > 1:
        marks = [_CHART_LINES[n][0] * 2 if n < len(_CHART_LINES) else _CHART_MARKS[n % len(_CHART_MARKS)] * 2 for n in range(len(series))]
        rows += _chart_legend([s["name"] for s in series], marks, width)
    return rows, points > room, []


def _chart_runs(cells: list[tuple]) -> Row:
    """A row of single cells as runs of the same key, with nothing drawn after the last mark."""
    row: Row = []
    for key, ch in cells:
        if row and row[-1][0] == key:
            row[-1] = (key, row[-1][1] + ch)
        else:
            row.append((key, ch))
    if row and row[-1][0] is None:
        row[-1] = (None, row[-1][1].rstrip())
    return [part for part in row if part[1]]


def _chart_scatter(spec: dict, width: int, _fine: bool, tall: bool) -> tuple[list[Row], bool, list[str]]:
    series, unit = spec["series"], spec["unit"]
    points = [p for s in series for p in s["values"]]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    (x_low, x_high), (y_low, y_high) = ((lo - 1, hi + 1) if lo == hi else (lo, hi) for lo, hi in ((min(xs), max(xs)), (min(ys), max(ys))))
    top, bottom = _chart_value(y_high, unit, True), _chart_value(y_low, unit, True)
    if top == bottom:   # three figures do not tell them apart: write them out
        top, bottom = _chart_value(y_high, unit), _chart_value(y_low, unit)
    room, height = _chart_plot_size(width, max(cell_len(top), cell_len(bottom)) + 2, tall)
    height += 2 if tall else 1
    plot = min(room, 56)
    gutter = _chart_gutter(top, bottom, height)
    grid: list[list[tuple]] = [[(None, " ")] * plot for _ in range(height)]
    for n, s in enumerate(series):
        for x, y in s["values"]:
            col = round((x - x_low) / (x_high - x_low) * (plot - 1))
            row = height - 1 - round((y - y_low) / (y_high - y_low) * (height - 1))
            held = grid[row][col][0]
            grid[row][col] = (n, _CHART_MARKS[n % len(_CHART_MARKS)]) if held in (None, n) else ("dim", "*")
    rows = [[("dim", gutter[i])] + _chart_runs(grid[i]) for i in range(height)]
    low_text, high_text = _chart_num(x_low, True), _chart_num(x_high, True)
    if low_text == high_text:
        low_text, high_text = _chart_num(x_low), _chart_num(x_high)
    rows.append([("dim", " " * cell_len(gutter[0]) + _chart_axis([low_text, high_text], [0, plot - len(high_text)], plot))])
    if len(series) > 1:
        rows += _chart_legend([s["name"] for s in series], [_CHART_MARKS[n % len(_CHART_MARKS)] for n in range(len(series))], width)
    if any(key == "dim" and ch == "*" for line in grid for key, ch in line):
        rows.append([("dim", "* two series meet here")])
    return rows, False, []


def _chart_day(day: datetime.date, year: bool = False) -> str:
    return f"{day.day} {day:%b}" + (f" {day.year}" if year else "")


def _chart_gantt(spec: dict, width: int, _fine: bool, _tall: bool) -> tuple[list[Row], bool, list[str]]:
    """A schedule: one row a step, its bar from the day it starts to the day it ends on a line of days that all
    the rows share, and its dates in words beside it, so nothing has to be read off the line."""
    labels, notes = spec["labels"], []
    starts, ends = ([datetime.date.fromisoformat(day) for day in spec[key]] for key in ("start", "end"))
    first, last = min(starts), max(ends)
    if len(labels) > MAX_CHART_ROWS:
        notes.append(f"the first {MAX_CHART_ROWS} of {len(labels)} steps are drawn")
        labels = labels[:MAX_CHART_ROWS]
    years = first.year != last.year
    dates = [_chart_day(a, years) if a == b else f"{_chart_day(a, years and a.year != b.year)} to {_chart_day(b, years)}"
             for a, b in zip(starts, ends)][:len(labels)]
    date_w = max(cell_len(text) for text in dates)
    longest = max(cell_len(label) for label in labels)
    worded = width >= GANTT_DATES_WIDTH   # narrower, the dates in words would leave no line to draw on
    if not worded:
        dates, date_w = [""] * len(labels), -1
    label_w = min(longest, max(width - date_w - 2 - max(width // 4, 8), 4))
    room = min(max(width - label_w - date_w - 2, 3), MAX_CHART_BAR)
    days = (last - first).days + 1
    rows: list[Row] = []
    for label, a, b, text in zip(labels, starts, ends, dates):
        before = min((a - first).days * room // days, room - 1)
        cells = max(((b - first).days + 1) * room // days - before, 1)
        rows.append([(None, _chart_fit(label, label_w) + " " + " " * before), (0, _CHART_FILLS[0] * cells),
                     (None, " " * (room - before - cells + 1) + text)])
    ends_at = _chart_day(last, True)
    rows.append([("dim", " " * (label_w + 1) + _chart_axis([_chart_day(first, True), ends_at], [0, room - len(ends_at)], room))])
    return rows, label_w < longest or not worded, notes


_CHART_DRAW = {"gantt": _chart_gantt, "bar": _chart_bars, "stacked": _chart_bars, "share": _chart_share, "column": _chart_columns,
               "spark": _chart_spark, "line": _chart_lines, "scatter": _chart_scatter}


def _chart_text_form(spec: dict) -> dict:
    """The chart as the text drawing has it. A view that draws shapes draws every kind as itself (chart_data); in
    text cells the newer kinds are drawn as the nearest of the eight the cells can show, with the same numbers."""
    kind, series, labels = spec["type"], spec["series"], spec["labels"]
    if kind == "column" and len(series) > 1:
        return {**spec, "type": "bar", "labels": labels or [str(n) for n in range(1, len(series[0]["values"]) + 1)]}
    if kind == "stacked_column":
        return {**spec, "type": "stacked"}
    if kind == "stacked100":
        totals = [sum(s["values"][i] or 0 for s in series) for i in range(len(labels))]
        return {**spec, "type": "stacked", "unit": "%",
                "series": [{"name": s["name"], "values": [None if v is None or not t else round(100 * v / t, 1) for v, t in zip(s["values"], totals)]} for s in series]}
    if kind in ("area", "combo"):
        return {**spec, "type": "line"}
    if kind == "donut":
        return {**spec, "type": "share"}
    if kind == "waterfall":
        steps = [v or 0 for v in series[0]["values"]]
        return {**spec, "type": "bar", "labels": labels + [WATERFALL_TOTAL], "series": [{"name": "", "values": steps + [_chart_drawable(sum(steps))]}]}
    return spec


WATERFALL_TOTAL = "Total"            # the last bar of a waterfall, which the chart adds: the first value and every change, added up


def chart_rows(spec: dict, width: int, fine: bool = True, tall: bool = True) -> tuple[list[Row], bool, list[str]]:
    """The chart drawn in rows no wider than width cells. Also: whether anything had to be shortened or thinned
    to make it fit (which keeps it out of the side panel), and what of the data is not shown at all (which the
    model is told). tall: the roomier plot of the conversation, not the side panel's."""
    width = max(width, CHART_MIN_WIDTH)
    spec = _chart_text_form(spec)
    rows, tight, notes = _CHART_DRAW[spec["type"]](spec, width, fine, tall)
    if spec["note"]:
        rows += [[("dim", row)] for row in toolset.notes._pad_rows(spec["note"], width)[:3]]
    out = []
    for row in rows:   # whatever the drawing above did, no row is wider than was asked
        room, kept = width, []
        for key, text in row:
            if cell_len(text) > room:
                text, tight = set_cell_size(text, room).rstrip(), True
            room -= cell_len(text)
            if text:
                kept.append((key, text))
        out.append(kept)
    return out, tight, notes


def chart_text(rows: list[Row]) -> str:
    return "\n".join("".join(text for _, text in row).rstrip() for row in rows)


def _chart_series(raw, scatter: bool, where: str, xs: list = ()) -> list:
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{where} must be a list of numbers.")
    if scatter and not any(isinstance(item, (list, tuple, dict)) for item in raw):   # y values, with the x values as the labels
        if len(xs) != len(raw):
            raise ValueError(f"{where} holds {len(raw)} values and there are {len(xs)} labels. In a scatter chart the labels "
                             "are the x values, one for each y value.")
        raw = [[x, y] for x, y in zip(xs, raw)]
    if len(raw) > MAX_CHART_VALUES:
        raise ValueError(f"{where} holds {len(raw)} values; {MAX_CHART_VALUES} is the most.")
    out = []
    for n, item in enumerate(raw, 1):
        try:
            if scatter:
                if isinstance(item, dict):
                    item = [item.get("x"), item.get("y")]
                if not isinstance(item, (list, tuple)) or len(item) != 2:
                    raise ValueError
                point = (_chart_number(item[0]), _chart_number(item[1]))
                if None not in point:
                    out.append(point)
            else:
                out.append(_chart_number(item))
        except (ValueError, OverflowError):
            raise ValueError(f"{where}: item {n} ({toolset.plan._clean_line(repr(item), 40)}) is not " + (
                "two numbers. In a scatter chart the labels are the x values and the values the y values." if scatter
                else "a number that can be drawn.")) from None
    return out


def _chart_days(raw, where: str, count: int) -> list:
    """The dates of a schedule as the model sent them, one for each step; None where it sent none."""
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(",")]
    if not isinstance(raw, list) or len(raw) != count:
        raise ValueError(f"{where} must be a list of {count} dates, one for each label, written like 2027-01-11.")
    out = []
    for n, item in enumerate(raw, 1):
        day = toolset.tracker._xl_date(item) if isinstance(item, str) else None
        if day is None and not (item is None or isinstance(item, str) and item.strip().lower() in _CHART_MISSING):
            raise ValueError(f"{where}: item {n} ({toolset.plan._clean_line(repr(item), 40)}) is not a date. Write it like 2027-01-11.")
        out.append(day.date() if day else None)
    return out


def _chart_schedule(labels: list, start, end) -> tuple[list[str], list[str], list[float]]:
    """(start days, end days, how many days each step takes with both counted) of a gantt chart. A step with no
    end is one day: a milestone. Raises ValueError with what is wrong."""
    if not labels:
        raise ValueError("a gantt chart needs labels (the steps), and start and end with a date for each.")
    if len(labels) > MAX_GANTT_STEPS:
        raise ValueError(f"a gantt chart takes {MAX_GANTT_STEPS} steps at most, and this has {len(labels)}.")
    starts = _chart_days(start, "start", len(labels))
    ends = _chart_days(end, "end", len(labels)) if end else [None] * len(labels)
    for n, (label, a, b) in enumerate(zip(labels, starts, ends), 1):
        if a is None:
            raise ValueError(f"start: item {n} ({label}) has no date. Every step needs the day it starts.")
        if b is not None and b < a:
            raise ValueError(f"step {n} ({label}) ends on {b} before it starts on {a}. Check both dates against their source.")
    ends = [b or a for a, b in zip(starts, ends)]
    if (max(ends) - min(starts)).days > MAX_GANTT_DAYS:
        raise ValueError(f"the steps run from {min(starts)} to {max(ends)}, which is longer than a chart can show. Check the years.")
    return [a.isoformat() for a in starts], [b.isoformat() for b in ends], [float((b - a).days + 1) for a, b in zip(starts, ends)]


def _chart_asked(type) -> str:
    """The type as it was asked for, in one spelling: "Burn-down chart" is burn_down."""
    asked = re.sub(r"[\s-]+", "_", type.strip().lower()) if isinstance(type, str) else ""
    return asked[:-6] if asked.endswith("_chart") and asked not in _CHART_ALIASES else asked


def _chart_histogram(values: list, unit: str) -> tuple[list[str], list[float]]:
    """(the ranges, how many values fall in each) for a histogram of bare values: 3 to 8 ranges, about the square
    root of how many values there are, each as wide as the others and starting on a round number. A range holds
    its lower end and stops short of its upper one."""
    real = [v for v in values if v is not None]
    low, high = min(real), max(real)
    money = unit if unit in ("$", "€", "£", "¥") else ""
    if high - low <= max(max(abs(low), abs(high)) * 1e-12, 1e-290):   # all one value, or as good as: one range, and no dividing by nothing
        return [_chart_value(low, unit, True)], [float(len(real))]
    aim = min(max(round(math.sqrt(len(real))), 3), 8)
    span, best = high - low, None
    size = 10.0 ** math.floor(math.log10(span / aim))
    for step in (size * m for m in (0.5, 1, 2, 2.5, 5, 10, 20)):
        first = math.floor(low / step + 1e-9) * step
        count = int((high - first) / step + 1e-9) + 1
        if 3 <= count <= 8 and (best is None or abs(count - aim) < abs(best[2] - aim)):
            best = (step, first, count)
    step, first, count = best or (span / aim * (1 + 1e-9), low, aim)   # no round step gives 3 to 8: equal parts of what there is
    counts = [0.0] * count
    for v in real:
        counts[min(int((v - first) / step + 1e-9), count - 1)] += 1
    edge = lambda n: first + n * step
    joined = " to " if first < 0 else "-"   # "-10--5" reads as nothing
    return [f"{_chart_value(edge(n), money, True)}{joined}{_chart_value(edge(n + 1), unit, True)}" for n in range(count)], counts


def chart_drawn_as(type, labels, spec: dict) -> str:
    """What to tell the model when the type it asked for was drawn as something that is not quite it, else ""."""
    asked = _chart_asked(type)
    if asked == "histogram" and not labels and spec["type"] == "column":
        return f"Drawn as a column chart of how many of the values fall in each of {len(spec['labels'])} ranges (a range holds its lower end)."
    return f"Drawn as {_CHART_DRAWN_AS[asked]}." if asked in _CHART_DRAWN_AS else ""


def chart_spec(type, title="", labels=None, values=None, series=None, unit="", note="", start=None, end=None) -> tuple[dict | None, str]:
    """What the model sent, checked and put in one shape: (spec, "") or (None, what is wrong with it). Nothing
    here raises, whatever comes in."""
    asked = _chart_asked(type)
    kind = _CHART_ALIASES.get(asked, asked)
    if kind not in CHART_TYPES:
        instead = _CHART_INSTEAD.get(kind, "")
        return None, f"Error: no chart type {toolset.plan._clean_line(repr(type), 40)}. {instead + ' ' if instead else ''}The types are: {', '.join(CHART_TYPES)}."
    scatter = kind == "scatter"
    if isinstance(labels, str):
        labels = [part.strip() for part in labels.split(",")]
    if labels is not None and not isinstance(labels, list):
        return None, "Error: labels must be a list of short texts."
    xs = labels or []
    labels = [toolset.plan._clean_line(label if isinstance(label, str) else "" if label is None else str(label), 40) for label in xs]
    if kind == "gantt":
        if values or series:
            return None, "Error: a gantt chart takes dates, not numbers: labels (the steps), start and end. Leave values and series out."
        try:
            starts, ends, days = _chart_schedule(labels, start, end)
        except ValueError as e:
            return None, f"Error: {e}"
        return {"type": kind, "title": toolset.plan._clean_line(title if isinstance(title, str) else "", MAX_CHART_TITLE), "labels": labels,
                "series": [{"name": "Days", "values": days}], "start": starts, "end": ends, "unit": "",
                "note": toolset.plan._clean_line(note if isinstance(note, str) else "", 200)}, ""
    if start or end:
        return None, f"Error: start and end are the dates of a gantt chart. A {kind} chart takes labels and values."
    if isinstance(series, dict):
        series = [series] if "values" in series else [{"name": name, "values": vals} for name, vals in series.items()]
    if series is not None and not isinstance(series, list):
        return None, "Error: series must be a list of {name, values}."
    if series and all(not isinstance(s, dict) for s in series):   # the numbers themselves, sent as series
        series, values = None, values if values else series
    try:
        if series:
            if values:
                return None, "Error: give the numbers once: values for one series, or series for several."
            out = []
            for n, s in enumerate(series, 1):
                if not isinstance(s, dict):
                    return None, f"Error: series {n} must be an object with a name and its values."
                name = toolset.plan._clean_line(s.get("name") if isinstance(s.get("name"), str) else "", 30) or f"Series {n}"
                out.append({"name": name, "values": _chart_series(s.get("values", s.get("points")), scatter, f"series {n} ({name})", xs)})
        else:
            out = [{"name": "", "values": _chart_series(values, scatter, "values", xs)}]
    except ValueError as e:
        return None, f"Error: {e}"
    most = (MAX_CHART_PARTS if kind in _CHART_STACKS else 1 if kind in ("share", "donut", "waterfall") else MAX_CHART_SERIES if kind != "spark"
            else toolset.notes.MAX_PAD_LINES)
    if len(out) > most:
        hint = {"share": " Use stacked to compare the make-up of several wholes.", "donut": " Use stacked to compare the make-up of several wholes.",
                "waterfall": " A waterfall walks one total: use column for several series."}.get(kind, "")
        return None, f"Error: a {kind} chart takes {most} series at most, and this has {len(out)}.{hint}"
    if kind == "combo" and len(out) < 2:
        return None, "Error: a combo chart takes two series or more: the first is drawn as columns, the others as lines. For one series use column or line."
    if len({s["name"].lower() for s in out}) < len(out):
        return None, "Error: two series have the same name."
    if asked == "histogram" and not labels and any(v is not None for v in out[0]["values"]):
        # The values of a histogram with no labels are what was measured, not the heights of its columns: drawn
        # as they come they would be one column a value, which says nothing about how they are spread.
        labels, counts = _chart_histogram(out[0]["values"], toolset.plan._clean_line(unit if isinstance(unit, str) else "", 8))
        out, unit = [{"name": "", "values": counts}], ""
    if scatter:
        labels, out = [], [s for s in out if s["values"]]   # a series whose every point has a gap in it is not there
        if not out:
            return None, "Error: there are no points to draw."
    else:
        longest = max(len(s["values"]) for s in out)
        if not any(v is not None for s in out for v in s["values"]):
            return None, "Error: there are no numbers to draw."
        by_label = kind in ("bar", "stacked", "share", "donut", "stacked100", "stacked_column", "waterfall", "combo")
        if by_label and not labels:
            return None, f"Error: a {kind} chart needs labels, one for each value."
        if labels and len(labels) != longest and (by_label or kind == "column"):
            return None, f"Error: there are {len(labels)} labels and {longest} values. They must match one to one."
        if labels and kind in ("line", "area") and len(labels) not in (2, longest):
            return None, (f"Error: there are {len(labels)} labels and {longest} values. Give one label for each value, "
                          "or two: the first and the last.")
        if any(len(s["values"]) != longest for s in out) and kind != "spark":
            return None, "Error: every series needs the same number of values. Use null for a gap."
        piled = kind in _CHART_STACKS or kind in ("share", "donut", "column") or (kind == "area" and len(out) > 1)
        if piled and any(v is not None and v < 0 for s in out for v in s["values"]):
            return None, f"Error: a {kind} chart cannot show values below zero. Use bar" + (" or line." if kind in ("column", "area", "stacked_column") else ".")
        if kind in ("share", "donut") and sum(v or 0 for v in out[0]["values"]) <= 0:
            return None, "Error: the parts add up to nothing, so there is no whole to split."
        if kind == "waterfall":
            total = 0.0
            for v in out[0]["values"]:
                total += v or 0
                if abs(total) > 1e15:
                    return None, "Error: the numbers add up to more than a chart can scale."
        if kind == "spark" and labels:
            labels = []
    unit = toolset.plan._clean_line(unit if isinstance(unit, str) else "", 8)
    return {"type": kind, "title": toolset.plan._clean_line(title if isinstance(title, str) else "", MAX_CHART_TITLE), "labels": labels,
            "series": out, "unit": unit, "note": toolset.plan._clean_line(note if isinstance(note, str) else "", 200)}, ""

CHART_IN_PANEL = "Chart added to the side panel"
_CHART_FIELDS = ("type", "title", "labels", "values", "series", "unit", "note", "start", "end")


def _chart_arguments(args) -> bool:
    """Whether args can be handed to chart_spec as they are (a saved conversation can hold anything)."""
    return isinstance(args, dict) and "type" in args and set(args) <= set(_CHART_FIELDS)


def _chart_call(spec: dict) -> dict:
    """The chart tool's arguments that give this chart again."""
    if spec["type"] == "gantt":
        return {key: spec[key] for key in ("type", "title", "labels", "start", "end", "note")}
    numbers = lambda s: [list(v) for v in s["values"]] if spec["type"] == "scatter" else s["values"]
    one = len(spec["series"]) == 1 and not spec["series"][0]["name"]
    return {"type": spec["type"], "title": spec["title"], "labels": spec["labels"], "unit": spec["unit"], "note": spec["note"],
            **({"values": numbers(spec["series"][0])} if one else {"series": [{"name": s["name"], "values": numbers(s)} for s in spec["series"]]})}
CHART_SHOWN = "Chart shown in the conversation"
# What each type prints as text on the chart, and whether that leaves figures for the model's reply to give. It
# is said in the tool's answer and nowhere else, so this table is the one place to change when a drawing changes.
_CHART_PRINTS = {
    "bar": ("every bar's number", False),
    "stacked": ("each row's total, not its parts", True),
    "share": ("every part's percent and number", False),
    "column": ("the top of its scale and the labels, not each column's number", True),
    "line": ("the top, middle and bottom of its scale, not each point's number", True),
    "spark": ("each row's first and last number", False),
    "scatter": ("the ends of its two scales, not each point's numbers", True),
    "gantt": ("each step's dates", False),
    "stacked100": ("each part's percent of its row", False),
    "donut": ("every part's percent and number", False),
    "stacked_column": ("each column's total, not its parts", True),
    "waterfall": ("the starting amount, every change and the total it adds up to", False),
    "area": ("its scale, not each point's number", True),
    "combo": ("its scale, not each point's number", True),
}


def _chart_reads(spec: dict) -> str:
    printed, more = _CHART_PRINTS[spec["type"]]
    return f"The chart prints {printed}" + (": give the one or two figures that matter in your reply." if more else
                                           ", so your reply gives the finding without listing them again.")


CHART_TAKEN_OUT = "The earlier chart of this title was taken out of the side panel."


class ChartNote(str):
    """A chart among Eustace's notes. It is the chart's text, so everything that reads a section reads this one
    too (a summary, /scratchpad); it also holds what the chart is of, so the panel can draw it in color and in
    the characters the window's font has."""
    spec: dict

    def __new__(cls, spec: dict):
        self = super().__new__(cls, chart_text(chart_rows(spec, CHART_PANEL_WIDTH, True, False)[0]))
        self.spec = spec
        return self


CHART_PANEL_WIDTH = 30               # the side panel's text width (SIDE_PANEL_WIDTH - 2)


def _chart_fine() -> bool:
    """Whether this window's font has the eighths of a cell's height (see _refresh_star)."""
    return not ui.star._STAR["plain"]


def _chart_pad_name(spec: dict) -> str:
    return toolset.plan._clean_line(spec["title"], toolset.notes.MAX_PAD_NAME) or "Chart"


def _chart_into_pad(pad: dict[str, str], spec: dict) -> str:
    """Puts the chart among the notes under its title, in the place of a section of that name if there is one."""
    name = _chart_pad_name(spec)
    held = next((key for key in pad if key.lower() == name.lower()), None)
    if held is not None and held != name:
        items = [(name if key == held else key, value) for key, value in pad.items()]
        pad.clear()
        pad.update(items)
    pad[name] = ChartNote(spec)
    return name


def _chart_fits_panel(spec: dict, pad: dict[str, str]) -> bool:
    """Whether the chart goes in the side panel. Never where the view draws charts in shapes: there every chart is in
    the conversation (Cole, 2026-12-28). Else: the window has room for the panel (a chart brings it up, as a
    note does) with the notes unfolded, the chart drawn at the panel's width loses nothing and is short, and the
    notes have a place and the rows for it."""
    if ui.view.SCREEN is None or getattr(ui.view.SCREEN, "charts", False) or not ui.view.SCREEN.side_fits() or toolset.notes.pad_hidden():
        return False
    rows, tight, left_out = chart_rows(spec, CHART_PANEL_WIDTH, _chart_fine(), False)
    name = _chart_pad_name(spec)
    held = next((key for key in pad if key.lower() == name.lower()), None)
    if tight or left_out or len(rows) > CHART_PAD_ROWS or cell_len(spec["title"]) > CHART_PANEL_WIDTH:
        return False
    if name != spec["title"]:   # a title longer than a note's name would sit under its first words, where the next such chart replaces it
        return False
    if held is None and len(pad) >= toolset.notes.MAX_PAD_SECTIONS:
        return False
    others = sum(1 + len(toolset.notes._pad_rows(text, CHART_PANEL_WIDTH)) for key, text in pad.items() if key != held)
    return others + 1 + len(rows) <= ui.view.SCREEN.side_note_rows()


def _chart_styled(rows: list[Row], indent: str = "") -> Text:
    out = Text()
    for n, row in enumerate(rows):
        out.append(("\n" if n else "") + indent)
        for key, text in row:
            out.append(ui.status._sym(text), style=CHART_COLORS[key % len(CHART_COLORS)] if isinstance(key, int) else "dim" if key else "")
    return out


def chart_data(spec: dict) -> dict:
    """The chart as a view that draws shapes takes it (the window's page): the checked description itself, cut to
    what is drawn (the rows a text drawing would have, a pie's smallest parts added up) and safe to send as JSON.
    The page draws from this alone, so the numbers on the picture are the numbers that were sent."""
    kind, labels, series = spec["type"], list(spec["labels"]), spec["series"]
    out = {"type": kind, "title": spec["title"], "unit": spec["unit"], "note": spec["note"], "more": 0}
    if kind == "gantt":
        shown = min(len(labels), MAX_CHART_ROWS)
        return {**out, "labels": labels[:shown], "start": spec["start"][:shown], "end": spec["end"][:shown], "more": len(labels) - shown,
                "today": datetime.date.today().isoformat()}
    if kind == "scatter":
        return {**out, "series": [{"name": s["name"], "values": [[x, y] for x, y in s["values"]]} for s in series]}
    if kind in ("share", "donut"):
        parts, _ = _chart_fold_parts([(label, v or 0) for label, v in zip(labels, series[0]["values"])])
        return {**out, "labels": [label for label, _ in parts], "series": [{"name": "", "values": [v for _, v in parts]}]}
    if kind in ("bar", "stacked", "stacked100"):
        shown = min(len(labels), MAX_CHART_ROWS if kind != "bar" else max(MAX_CHART_ROWS // len(series), 1))
        return {**out, "labels": labels[:shown], "series": [{"name": s["name"], "values": s["values"][:shown]} for s in series], "more": len(labels) - shown}
    return {**out, "labels": labels, "series": [{"name": s["name"], "values": list(s["values"])} for s in series]}


def _chart_show(spec: dict) -> list[str]:
    """Puts the chart in the conversation: drawn by the view where the view draws charts itself (the window), else
    printed as text. Returns what of the data is not shown."""
    width = max(min(core.term.console.width - 6, MAX_CHART_WIDTH), CHART_PANEL_WIDTH)
    rows, _, left_out = chart_rows(spec, width, _chart_fine(), True)
    card = {"data": chart_data(spec), "text": spec["title"] + "\n" + chart_text(rows)}   # the text is what a copy of the conversation holds
    if ui.view.SCREEN is not None and ui.view.SCREEN.show_card("chart", card):
        return left_out
    core.term.console.print()
    core.term.console.print(Text("  " + spec["title"], style="bold"))
    core.term.console.print(_chart_styled(rows, "  "), no_wrap=True, overflow="crop", highlight=False)
    core.term.console.print()
    return left_out


# chart_spec reads labels sent as one text, series sent as an object or as bare numbers, numbers written "$48,750"
# or "45%", and x-y pairs; it says what is wrong with anything else.
toolset.registry.OWN_SHAPES.update({"chart.labels", "chart.values", "chart.series", "chart.start", "chart.end"})
@toolset.registry.tool(
    "Drawing chart",
    type="By the question. Which is larger, or plan against actual: bar (largest first; up to 4 series). What each "
         "total is made of: stacked, stacked100 (as percents), stacked_column (over time). Parts of one whole, 6 at "
         "most: share or donut. Over time: line (many points, a burn-down), area (a running total; several series "
         "pile up), column (few periods; up to 4 series), combo (first series columns, the rest lines, one unit). What "
         "moved a total: waterfall (first value the starting amount, then each change; the total is added). A trend per "
         "row: spark. Do two measures move together: scatter. When each step happens: gantt.",
    title="The measure and its scope, 24 characters at most: 'Spend vs plan, 2027'. The finding goes in your reply.",
    labels="One label per value: the categories, or the dates along a line. For scatter, the x values.",
    values="The numbers, for one series.",
    series={"type": "array", "description": "For several series, instead of values.",
            "items": {"type": "object", "properties": {"name": {"type": "string"}, "values": {"type": "array", "items": {"type": "number"}}},
                      "required": ["name", "values"]}},
    unit="Unit of the numbers, such as $ or %.",
    note="A one-line caveat or source, shown under the chart.",
    start={"type": "array", "items": {"type": "string"}, "description": "gantt only: each step's first day, like 2027-01-11."},
    end={"type": "array", "items": {"type": "string"}, "description": "gantt only: each step's last day; null for a milestone."},
)
def chart(type: str, title: str, labels: list[str] | None = None, values: list[float] | None = None,
          series: list[dict] | None = None, unit: str = "", note: str = "", start: list[str] | None = None,
          end: list[str] | None = None) -> str:
    """Draw a chart for the user from numbers you already have, asked for or not, when their shape is the answer: a
    ranking, a make-up, a trend, a link between two measures, a schedule. One or two numbers read better in a
    sentence, and figures to look up one by one in a table. Send the data only. The answer says where Eustace drew
    it and which numbers the chart prints: your reply gives the finding, and only figures the chart does not
    print. The same title replaces the earlier chart in the side panel. Inside an Excel or PowerPoint file, give
    the same fields to update_excel or write_pptx, never a script. Needs no approval."""
    spec, problem = chart_spec(type, title, labels, values, series, unit, note, start, end)
    if spec is None:
        return problem
    if not spec["title"]:
        return "Error: the chart needs a title that says what it shows."
    said = " ".join(filter(None, (_chart_reads(spec), chart_drawn_as(type, labels, spec))))
    if _chart_fits_panel(spec, toolset.notes._PAD):
        name = _chart_into_pad(toolset.notes._PAD, spec)
        core.term.console.print(f"  [dim green]✓ Chart in the side panel: {escape(name)}[/dim green]")
        return f"{CHART_IN_PANEL}, under {name}. It stays there until a chart or note of that name replaces it. {said}"
    held = next((key for key in toolset.notes._PAD if key.lower() == _chart_pad_name(spec).lower()), None)
    if held is not None and isinstance(toolset.notes._PAD[held], ChartNote):   # the earlier chart of this title would show old numbers beside the new ones
        del toolset.notes._PAD[held]
        said += " " + CHART_TAKEN_OUT
    left_out = _chart_show(spec)
    return CHART_SHOWN + ". It is the user's to read there: do not draw it again in a note. " + said + (f" Not all of it fits: {'; '.join(left_out)}." if left_out else "")
