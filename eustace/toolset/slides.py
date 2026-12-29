"""PowerPoint: the outline reader, write_pptx, edit_pptx."""

import copy
import datetime
import difflib
import io
import os
import re
import zipfile
from rich.markup import escape

import eustace.toolset.project  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, security, toolset

# =====================================================================
# POWERPOINT (.pptx): outline reader, write_pptx, edit_pptx
# =====================================================================

PPTX_FEATURE = "PowerPoint support"
MAX_PPTX_SLIDES = 200
_PPTX_LOCKED = ("Error: '{path}' could not be saved because it is open in PowerPoint or marked read-only. Nothing was "
                "changed. Ask the user to close it there, then try again.")
_PPTX_SLIDE_KEYS = {"layout", "title", "subtitle", "bullets", "notes", "table", "image_path", "chart"}
_PPTX_SLIDE_SCHEMA = {
    "type": "object",
    "properties": {
        "layout": {"type": "string", "description": "Slide layout name from the deck or template, e.g. 'Title Slide', 'Title and Content', 'Title Only'. Omit to choose automatically."},
        "title": {"type": "string", "description": "Slide title."},
        "subtitle": {"type": "string", "description": "Subtitle (title slides)."},
        "bullets": {"type": "array", "items": {"type": "string"}, "description": "Body text, one entry per paragraph. Indent an entry with two leading spaces per level for sub-bullets."},
        "notes": {"type": "string", "description": "Speaker notes."},
        "table": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}, "description": "Table rows; the first row is the header."},
        "image_path": {"type": "string", "description": "Path to a .png or .jpg file to place on the slide."},
        "chart": {**toolset.files._CHART_PARAM, "description": "One of PowerPoint's own charts, in place of a table. " + toolset.files._CHART_PARAM["description"][9:]},
    },
}


def _potx_as_pptx(data: bytes) -> bytes:
    """A PowerPoint template (.potx) is a normal deck whose main part is declared as a template, which the
    library refuses to open. Re-declare it as a presentation in an in-memory copy."""
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            blob = src.read(item.filename)
            if item.filename == "[Content_Types].xml":
                blob = blob.replace(b"presentationml.template.main+xml", b"presentationml.presentation.main+xml")
            dst.writestr(item, blob)
    return out.getvalue()


def _pptx_make_widescreen(prs) -> None:
    """The library's built-in blank deck is 4:3. Widen it to 16:9 and stretch the master and layout
    placeholders to match, so new decks fill a modern slide."""
    ratio = (prs.slide_height * 16 / 9) / prs.slide_width
    prs.slide_width = int(prs.slide_height * 16 / 9)
    for holder in [prs.slide_master, *prs.slide_layouts]:
        for shape in holder.shapes:
            if shape._element.xpath("./p:spPr/a:xfrm"):
                shape.left, shape.width = int(shape.left * ratio), int(shape.width * ratio)


def _open_presentation(source=None):
    """Opens a deck from a path or bytes (.pptx or .potx), or a blank widescreen deck when source is None."""
    pptx = toolset.files._need("pptx", PPTX_FEATURE)
    if source is None:
        prs = pptx.Presentation()
        _pptx_make_widescreen(prs)
        return prs
    if isinstance(source, str):
        with open(source, "rb") as f:
            data = f.read()
        if source.lower().endswith(".potx"):
            data = _potx_as_pptx(data)
    else:
        data = source
    return pptx.Presentation(io.BytesIO(data))


def _pptx_iter_shapes(shapes, depth: int = 0):
    """Yields (shape, depth) for every shape, descending into groups."""
    for shape in shapes:
        yield shape, depth
        if hasattr(shape, "shapes"):
            yield from _pptx_iter_shapes(shape.shapes, depth + 1)


def _pptx_shape_kind(shape) -> str:
    try:
        if shape.is_placeholder:
            return shape.placeholder_format.type.name.lower().replace("_", " ")
        if getattr(shape, "has_table", False):
            return "table"
        return shape.shape_type.name.lower().replace("_", " ")
    except Exception:
        return "shape"


def _pptx_text_lines(text_frame) -> list[str]:
    """Non-empty paragraphs, indented two spaces per bullet level; in-paragraph line breaks shown as ' / '."""
    return [("  " * (p.level or 0)) + p.text.replace("\v", " / ").replace("\n", " / ")
            for p in text_frame.paragraphs if p.text.strip()]


_PPTX_CHART_KINDS = (("BAR_STACKED_100", "100% stacked bar"), ("COLUMN_STACKED_100", "100% stacked column"), ("AREA_STACKED_100", "100% stacked area"),
                     ("BAR_STACKED", "stacked bar"), ("COLUMN_STACKED", "stacked column"), ("AREA_STACKED", "stacked area"), ("BAR", "bar"), ("COLUMN", "column"), ("LINE", "line"),
                     ("PIE", "pie"), ("DOUGHNUT", "donut"), ("XY_SCATTER", "scatter"), ("AREA", "area"), ("BUBBLE", "bubble"), ("RADAR", "radar"))


def _pptx_chart_kind(drawing) -> str:
    """What kind of chart it is, in a word or two, or "" when the library cannot say."""
    try:
        name = drawing.chart_type.name
    except Exception:
        return ""
    return next((word for start, word in _PPTX_CHART_KINDS if name.startswith(start)), name.lower().replace("_", " "))


def _pptx_chart_lines(drawing) -> list[str]:
    """A chart on a slide as text: its kind and title, then its numbers, one row a category (or one a series, when
    the chart keeps no categories; a scatter chart's series is said as its points)."""
    try:
        title = drawing.chart_title.text_frame.text.strip() if drawing.has_title and drawing.chart_title.has_text_frame else ""
        series = [s for plot in drawing.plots for s in plot.series]
        # A label left empty (a line's points between its first and last) is read by the library as the word "None".
        labels = ["" if getattr(getattr(c, "_pt", None), "v", None) is not None and c._pt.v.text is None else str(c)
                  for c in drawing.plots[0].categories] if len(drawing.plots) else []
        show = lambda v: "" if v is None else toolset.charts._chart_num(v) if isinstance(v, (int, float)) else str(v)
        kind = _pptx_chart_kind(drawing)
        gantt = bool(labels) and [s.name for s in series] == ["Start", "Days"] and all(len(s.values) == len(labels) for s in series)
        # A waterfall as Eustace writes one (_pptx_add_chart): stacked columns on a Base that is not drawn.
        waterfall = bool(labels) and kind == "stacked column" and [s.name for s in series][:4] == [toolset.files.WATERFALL_BASE, *toolset.files._WATERFALL_COLUMNS[:3]] \
            and all(len(s.values) == len(labels) for s in series)
        drawn_as = {type(plot).__name__ for plot in drawing.plots}
        kind = "gantt" if gantt else "waterfall" if waterfall else "combo" if drawn_as == {"BarPlot", "LinePlot"} else kind
        lines = [f"{kind} chart: {title}" if kind and title else f"{kind} chart" if kind else title] if kind or title else []
        if gantt:
            # a gantt chart as Eustace writes one (_pptx_add_chart): said in dates, the way it was asked for
            day = lambda number: (datetime.date(1899, 12, 30) + datetime.timedelta(days=int(number))).isoformat()
            lines.append(" | Start | End")
            lines += [f"{label} | {day(series[0].values[i])} | {day(series[0].values[i] + series[1].values[i] - 1)}" for i, label in enumerate(labels[:200])]
        elif waterfall:
            # Said as it was asked for: the starting amount, each change (a cut below zero), and the total. A bar's
            # height is the sum of its parts, and the column it stands in says which way it went.
            lines.append(" | Value")
            for i, label in enumerate(labels[:200]):
                parts = {s.name: s.values[i] for s in series[1:] if s.values[i] is not None}
                size = sum(abs(v) for v in parts.values())
                lines.append(f"{label} | {show(sum(parts.values()) if 'Total' in parts else -size if any(name.startswith('Decrease') for name in parts) else size)}")
        elif kind == "scatter":
            for s in series:   # the library gives a point's y; its x is read from the chart itself
                at = lambda tag, s=s: {int(pt.get("idx")): float(pt.xpath("c:v")[0].text) for pt in s._element.xpath(f"c:{tag}//c:pt[c:v]")}
                xs, ys = at("xVal"), at("yVal")
                lines.append(f"{s.name}: " + ", ".join(f"({show(xs[i])}, {show(ys[i])})" for i in sorted(set(xs) & set(ys))[:200]))
        elif labels and all(len(s.values) == len(labels) for s in series):
            lines.append(" | ".join([""] + [s.name for s in series]))
            lines += [" | ".join([label] + [show(s.values[i]) for s in series]) for i, label in enumerate(labels[:200])]
        else:
            lines += [f"{s.name}: " + ", ".join(show(v) for v in list(s.values)[:200]) for s in series]
        return lines
    except Exception:   # a chart of a kind the library does not read
        return ["(chart: its numbers could not be read)"]


def _pptx_outline(prs) -> str:
    """Text outline of a deck: every slide's layout, each shape as '[id] name (kind): text', tables row by row,
    grouped shapes nested, and speaker notes. read_file returns it, and the before/after diff of this outline is
    what the user approves for write_pptx and edit_pptx."""
    slides = list(prs.slides)
    out = [f"Presentation: {len(slides)} slide(s)"]
    for n, slide in enumerate(slides, start=1):
        hidden = ", hidden" if slide._element.get("show") in ("0", "false") else ""
        out.append(f"--- Slide {n} (layout: {slide.slide_layout.name}{hidden}) ---")
        for shape, depth in _pptx_iter_shapes(slide.shapes):
            pad = "    " * depth
            head = f"{pad}[{shape.shape_id}] {shape.name} ({_pptx_shape_kind(shape)})"
            if getattr(shape, "has_table", False):
                out.append(head + ":")
                for row in shape.table.rows:
                    out.append(pad + "    " + " | ".join(" / ".join(c.text.split("\n")).strip() for c in row.cells))
            elif getattr(shape, "has_chart", False):
                out.append(head + ":")
                out.extend(pad + "    " + line for line in _pptx_chart_lines(shape.chart))
            elif shape.has_text_frame and shape.text_frame.text.strip():
                lines = _pptx_text_lines(shape.text_frame)
                if len(lines) == 1:
                    out.append(f"{head}: {lines[0].strip()}")
                else:
                    out.append(head + ":")
                    out.extend(pad + "    " + line for line in lines)
            else:
                out.append(head)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            out.append("[Speaker Notes]: " + slide.notes_slide.notes_text_frame.text.strip().replace("\n", " / "))
    return "\n".join(out)


def _read_pptx(target: str) -> str:
    """Outline of a .pptx PowerPoint file (see _pptx_outline)."""
    return _pptx_outline(_open_presentation(target))


_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def _pptx_line(raw) -> tuple[str, int]:
    """(text, indent level) of one line given to a text frame: two leading spaces mean one level, and a leading
    '- ' or '* ' marker is dropped, since the layout supplies the bullet."""
    raw = str(raw)
    stripped = raw.lstrip(" ")
    return re.sub(r"^[-*•]\s+", "", stripped), min((len(raw) - len(stripped)) // 2, 8)


def _pptx_paragraph_text(p) -> str:
    """A paragraph's text as the outline shows it, without the indent."""
    return "".join((c.findtext(_A + "t") or "") if c.tag in (_A + "r", _A + "fld") else " / " if c.tag == _A + "br" else ""
                   for c in p).strip()


def _pptx_restyle(p, text: str, level: int) -> None:
    """Gives a paragraph new text and keeps its look: its own settings (alignment, bullet or number, spacing) and
    the character formatting of the run that held most of its old text."""
    runs = [c for c in p if c.tag in (_A + "r", _A + "fld")]
    look = max(runs, key=lambda r: len(r.findtext(_A + "t") or ""), default=None)
    look = look.find(_A + "rPr") if look is not None else p.find(_A + "endParaRPr")
    for child in [c for c in p if c.tag in (_A + "r", _A + "fld", _A + "br")]:
        p.remove(child)
    run = p.makeelement(_A + "r")
    if look is not None:
        kept = copy.deepcopy(look)
        kept.tag = _A + "rPr"
        for link in kept.findall(_A + "hlinkClick") + kept.findall(_A + "hlinkMouseOver"):
            kept.remove(link)             # a link belongs to the words it was on
        run.append(kept)
    words = run.makeelement(_A + "t")
    words.text = text
    run.append(words)
    end = p.find(_A + "endParaRPr")
    if end is not None:
        end.addprevious(run)
    else:
        p.append(run)
    _pptx_set_level(p, level)


def _pptx_retext(p, text: str, level: int) -> None:
    """Changes a paragraph's text to `text`, word by word: the words that stay keep their runs (a bold word stays
    bold, a link stays a link), and a changed word takes the look of the word it replaces. A paragraph that is
    mostly new, or holds a line break or a field, is restyled as a whole instead (_pptx_restyle)."""
    nodes = [r.find(_A + "t") for r in p.findall(_A + "r")]
    if not nodes or any(n is None for n in nodes) or any(c.tag in (_A + "br", _A + "fld") for c in p):
        return _pptx_restyle(p, text, level)
    texts = [n.text or "" for n in nodes]
    whole = "".join(texts)
    cut = lambda t: re.findall(r"\s+|\w+|[^\w\s]", t)
    old_words, new_words = cut(whole), cut(text)
    matcher = difflib.SequenceMatcher(None, old_words, new_words, autojunk=False)
    if len(nodes) == 1 or matcher.ratio() < 0.5:
        return _pptx_restyle(p, text, level)
    starts = [0]
    for word in old_words:
        starts.append(starts[-1] + len(word))
    owner = [i for i, t in enumerate(texts) for _ in t]
    out = [[] for _ in nodes]
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(starts[i1], starts[i2]):
                out[owner[k]].append(whole[k])
        elif j2 > j1:
            at = starts[i1] if i2 > i1 else max(starts[i1] - 1, 0)      # new words with nothing to replace join the word before them
            out[owner[min(at, len(owner) - 1)]].append("".join(new_words[j1:j2]))
    for node, new in zip(nodes, out):
        node.text = "".join(new)
        if not node.text and len(p.findall(_A + "r")) > 1:
            p.remove(node.getparent())
    _pptx_set_level(p, level)


def _pptx_set_level(p, level: int) -> None:
    ppr = p.find(_A + "pPr")
    if int((ppr.get("lvl") if ppr is not None else None) or 0) == level:
        return
    if ppr is None:
        ppr = p.makeelement(_A + "pPr")
        p.insert(0, ppr)
    if level:
        ppr.set("lvl", str(level))
    else:
        ppr.attrib.pop("lvl", None)


def _pptx_set_paragraphs(text_frame, lines: list[str]) -> None:
    """Sets a text frame's content to one paragraph per line, keeping the formatting that is there. A line that
    reads as an existing paragraph does leaves that paragraph untouched (bold words, links and all); a changed line
    keeps its paragraph's alignment, bullet and font; an added line looks like the paragraph beside it."""
    body = text_frame._txBody
    wanted = [_pptx_line(raw) for raw in (lines or [""])]
    old = [p for p in body.findall(_A + "p")]
    held = [p for p in old if _pptx_paragraph_text(p)]          # the outline leaves empty paragraphs out, so lines never name them
    if not old:
        old = held = [body.makeelement(_A + "p")]
        body.append(old[0])
    spacers, pending = {}, []                                  # empty paragraphs stay in front of the one they led
    for p in old:
        if p in held:
            spacers[id(p)], pending = pending, []
        else:
            pending.append(p)
    result = []

    def keep(p, text=None, level=0):
        result.extend(spacers.get(id(p), []))
        if text is not None:
            _pptx_retext(p, text, level)
        result.append(p)

    def like(model, text, level):
        p = copy.deepcopy(model)
        _pptx_restyle(p, text, level)
        result.append(p)

    matcher = difflib.SequenceMatcher(None, [_pptx_paragraph_text(p) for p in held], [text.strip() for text, _ in wanted], autojunk=False)
    last = None
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for p, (_, level) in zip(held[i1:i2], wanted[j1:j2]):
                _pptx_set_level(p, level)
                keep(p)
                last = p
        else:
            for n, (text, level) in enumerate(wanted[j1:j2]):
                if i1 + n < i2:
                    last = held[i1 + n]
                    keep(last, text, level)
                else:
                    like(last if last is not None else (held or old)[0], text, level)
    if not result:
        like(old[0], "", 0)
    for p in old:
        body.remove(p)
    for p in result:
        body.append(p)


def _pptx_validate_slide(spec, where: str) -> str | None:
    """Checks one slide description; returns an error for the model or None."""
    if not isinstance(spec, dict):
        return f"Error: {where} must be an object."
    unknown = sorted(set(spec) - _PPTX_SLIDE_KEYS)
    if unknown:
        return f"Error: {where} has unknown field(s): {', '.join(unknown)}. Allowed: {', '.join(sorted(_PPTX_SLIDE_KEYS))}."
    for key in ("layout", "title", "subtitle", "notes", "image_path"):
        if key in spec and not isinstance(spec[key], str):
            return f"Error: {where} field '{key}' must be text."
    if "bullets" in spec and not (isinstance(spec["bullets"], list) and all(isinstance(b, str) for b in spec["bullets"])):
        return f"Error: {where} field 'bullets' must be a list of text entries."
    if "table" in spec:
        rows = spec["table"]
        if not (isinstance(rows, list) and rows and all(isinstance(r, list) and r for r in rows)):
            return f"Error: {where} field 'table' must be a non-empty list of non-empty rows."
        if len(rows) > 50 or max(len(r) for r in rows) > 20:
            return f"Error: {where} table is larger than 50 rows by 20 columns."
    if "chart" in spec:
        if "table" in spec:
            return f"Error: {where} has a table and a chart, and there is room for one. Put the other on its own slide."
        drawn, err = toolset.files._office_chart(spec["chart"], f"{where} chart")
        if err:
            return err
        if max(len(s["values"]) for s in drawn["series"]) > 200:
            return f"Error: {where} chart has more than 200 values in a series."
    return None


def _pptx_readable(raw: str, exts: tuple[str, ...], what: str) -> tuple[str | None, str | None]:
    """(canonical path, None) for a template or image the model may have read into a deck, else (None, error).
    Same rules as read_file: canonical path, never a protected file, ask before leaving the workspace."""
    canon, err = security.paths._resolve_model_path(raw)
    if err:
        return None, err
    if security.paths._is_sensitive_canon(canon, reading=True):  # first, so a protected path gets the same answer whether or not it exists
        return None, f"Security Error: {what} '{raw}' is a protected file."
    if not os.path.isfile(canon):
        return None, f"Error: {what} not found: {raw}"
    if not canon.lower().endswith(exts):
        return None, f"Error: {what} must be one of: {', '.join(exts)}"
    if os.path.getsize(canon) > 50 * 1024 * 1024:
        return None, f"Error: {what} is larger than 50 MB."
    if not security.paths._confirm_outside_workspace(canon, f"Use {what}"):
        return None, f"Operation aborted: User did NOT approve using a {what} outside the working directory."
    return canon, None


def _pptx_pick_layout(prs, spec: dict, where: str):
    layouts = [layout for master in prs.slide_masters for layout in master.slide_layouts]   # a template can have several masters
    by_name = {}
    for layout in layouts:
        by_name.setdefault(layout.name.strip().lower(), layout)                            # the first master's wins a shared name
    wanted = spec.get("layout", "").strip()
    if wanted:
        if wanted.lower() in by_name:
            return by_name[wanted.lower()]
        raise ValueError(f"{where}: no layout named '{wanted}'. Available: {', '.join(layout.name for layout in layouts)}")
    content = bool(spec.get("bullets"))
    extras = bool(spec.get("table") or spec.get("chart") or spec.get("image_path"))
    if not content and not extras:
        prefer = ("title slide",) if spec.get("subtitle") or len(prs.slides) == 0 else ("title only", "section header")
    else:
        prefer = ("title and content",) if content else ("title only", "title and content")
    for name in prefer:
        if name in by_name:
            return by_name[name]
    # Template with its own layout names: fall back on structure (a title plus a body area), then on the first layout
    PH = toolset.files._need("pptx.enum.shapes", PPTX_FEATURE).PP_PLACEHOLDER
    for layout in layouts:
        kinds = {p.placeholder_format.type for p in layout.placeholders}
        if (content or extras) and kinds & {PH.BODY, PH.OBJECT} and kinds & {PH.TITLE, PH.CENTER_TITLE}:
            return layout
    if not content and not extras and not (spec.get("subtitle") or len(prs.slides) == 0):
        for layout in layouts:      # a slide with a title and nothing else: a layout that has a title and no body
            kinds = {p.placeholder_format.type for p in layout.placeholders}
            if PH.TITLE in kinds and not kinds & {PH.BODY, PH.OBJECT, PH.SUBTITLE, PH.CENTER_TITLE, PH.PICTURE}:
                return layout
    return layouts[0]


def _pptx_add_slide(prs, spec: dict, where: str, image: str | None = None):
    """Appends one slide built from a validated slide description and returns it."""
    PH = toolset.files._need("pptx.enum.shapes", PPTX_FEATURE).PP_PLACEHOLDER
    slide = prs.slides.add_slide(_pptx_pick_layout(prs, spec, where))
    width, height = prs.slide_width, prs.slide_height

    title = spec.get("title", "").strip()
    if title:
        if slide.shapes.title is not None:
            slide.shapes.title.text_frame.text = title
        else:
            box = slide.shapes.add_textbox(int(width * 0.06), int(height * 0.06), int(width * 0.88), int(height * 0.14))
            box.text_frame.text = title

    text_holders = [p for p in slide.placeholders
                    if p.placeholder_format.type in (PH.SUBTITLE, PH.BODY, PH.OBJECT) and p.has_text_frame]
    subtitle = spec.get("subtitle", "").strip()
    if subtitle:
        holder = next((p for p in text_holders if p.placeholder_format.type == PH.SUBTITLE), None) or (text_holders[0] if text_holders else None)
        if holder is None:
            raise ValueError(f"{where}: layout '{slide.slide_layout.name}' has no place for a subtitle")
        holder.text_frame.text = subtitle
        text_holders.remove(holder)

    # The main area: the layout's body placeholder if it has one, otherwise a default box under the title
    body = next((p for p in text_holders if p.placeholder_format.type in (PH.BODY, PH.OBJECT)), None) or (text_holders[0] if text_holders else None)
    if body is not None:
        left, top, w, h = body.left, body.top, body.width, body.height
        text_holders.remove(body)
    else:
        left, top, w, h = int(width * 0.06), int(height * 0.24), int(width * 0.88), int(height * 0.64)

    bullets, table = spec.get("bullets") or [], spec.get("table")
    drawn = toolset.files._office_chart(spec["chart"], where)[0] if "chart" in spec else None
    if image:  # picture takes the right-hand side whenever it shares the slide
        shares = bool(bullets or table or drawn)
        img_left, img_w = (left + int(w * 0.58), int(w * 0.42)) if shares else (left, w)
        if shares:
            w = int(w * 0.55)
        pic = slide.shapes.add_picture(image, img_left, top)
        scale = min(img_w / pic.width, h / pic.height)
        pic.width, pic.height = int(pic.width * scale), int(pic.height * scale)
        pic.left, pic.top = img_left + (img_w - pic.width) // 2, top + (h - pic.height) // 2
    # Text over a chart gets the height its bullets need, up to three of them. More than that goes beside the chart,
    # as text goes beside a picture (a slide with a picture too has no room for that, and keeps the text on top).
    beside = bool(drawn and len(bullets) > 3 and not image)
    text_h = int(h * 0.45) if (bullets and table) else int(h * min(0.14 * len(bullets) + 0.04, 0.46)) if (bullets and drawn and not beside) else h
    c_left, c_w = (left + int(w * 0.45), int(w * 0.55)) if beside else (left, w)
    if beside:
        w = int(w * 0.42)
    if bullets:
        if body is None:
            body = slide.shapes.add_textbox(left, top, w, text_h)
            body.text_frame.word_wrap = True
        else:
            body.left, body.top, body.width, body.height = left, top, w, text_h
        _pptx_set_paragraphs(body.text_frame, bullets)
    elif body is not None:
        body._element.getparent().remove(body._element)  # an empty "Click to add text" box helps nobody
    if table:
        cols = max(len(r) for r in table)
        t_top, t_h = (top + int(h * 0.5), int(h * 0.5)) if bullets else (top, min(h, int(height * 0.08) * len(table)))
        frame = slide.shapes.add_table(len(table), cols, left, t_top, w, t_h)
        for r, row in enumerate(table):
            for c in range(cols):
                frame.table.cell(r, c).text = str(row[c]) if c < len(row) else ""
    if drawn:
        c_top = top + text_h if bullets and not beside else top
        if not title and slide.shapes.title is not None:   # no title was asked for: its empty box goes, and a chart alone starts where it stood
            holder = slide.shapes.title
            if not bullets and holder.top is not None and holder.top < c_top:
                c_top = holder.top
            holder._element.getparent().remove(holder._element)
        # The chart says its own title unless the slide's title says the same.
        toolset.files._pptx_add_chart(slide, drawn, c_left, c_top, c_w, top + h - c_top, not drawn["title"] or drawn["title"].lower() == title.lower())
    for leftover in text_holders:
        leftover._element.getparent().remove(leftover._element)

    if spec.get("notes", "").strip():
        slide.notes_slide.notes_text_frame.text = spec["notes"].strip()
    return slide


_P14 = "{http://schemas.microsoft.com/office/powerpoint/2010/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _pptx_delete_slide(prs, index: int) -> None:
    """Removes the slide at a zero-based position (the library has no public call for this). A custom show that
    lists the slide would keep the whole slide in the file, text, notes and comments, so it is taken out of those
    first; a show left with no slides goes too."""
    id_list = prs.slides._sldIdLst
    entry = id_list[index]
    for listed in [sld for sld in prs.part._element.xpath("//p:custShowLst/p:custShow/p:sldLst/p:sld") if sld.get(_R_ID) == entry.rId]:
        show = listed.getparent().getparent()
        listed.getparent().remove(listed)
        if not show.findall(".//" + _P + "sld"):
            shows = show.getparent()
            shows.remove(show)
            if not len(shows):
                shows.getparent().remove(shows)
    id_list.remove(entry)
    prs.part.drop_rel(entry.rId)


_R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PPTX_OWN_RELS = ("/slideLayout", "/notesSlide", "/comments")      # a copy gets its own layout link and notes, and no review comments


def _pptx_duplicate_slide(prs, index: int) -> None:
    """Adds a copy of the slide at a zero-based position to the end of the deck (the library has no call for this):
    everything on it, its background, transition and animations, and its speaker notes. Pictures and media are
    shared with the original, as PowerPoint does; a chart gets its own copy with its own data, so that changing
    one slide's chart leaves the other alone."""
    from pptx.opc.package import Part
    from pptx.opc.packuri import PackURI
    source = prs.slides[index]
    new = prs.slides.add_slide(source.slide_layout)
    package = prs.part.package

    def own_copy(part):
        """A chart with its embedded workbook, as parts of their own."""
        name = PackURI(package.next_partname(re.sub(r"\d*(\.\w+)$", r"%d\1", part.partname)))
        copied = part.__class__.load(name, part.content_type, package, part.blob) if hasattr(part, "_element") else Part(name, part.content_type, package, part.blob)
        for rel in part.rels.values():
            if rel.is_external:
                copied.rels.get_or_add_ext_rel(rel.reltype, rel.target_ref)
            else:
                inner = rel._target
                copied.rels._add_relationship(rel.reltype, own_copy(inner) if rel.reltype.endswith("/package") else inner)
        return copied

    renamed = {}
    for rid, rel in source.part.rels.items():
        if rel.reltype.endswith(_PPTX_OWN_RELS):
            continue
        if rel.is_external:
            renamed[rid] = new.part.relate_to(rel.target_ref, rel.reltype, is_external=True)
        else:
            renamed[rid] = new.part.relate_to(own_copy(rel._target) if rel.reltype.endswith("/chart") else rel._target, rel.reltype)
    element = new._element
    for child in list(element):
        element.remove(child)
    for child in source._element:
        element.append(copy.deepcopy(child))
    for node in element.iter():
        for name, value in list(node.attrib.items()):
            if name.startswith(_R_NS) and value in renamed:
                node.set(name, renamed[value])
    if source.has_notes_slide and source.notes_slide.notes_text_frame is not None and source.notes_slide.notes_text_frame.text.strip():
        new.notes_slide.notes_text_frame.text = source.notes_slide.notes_text_frame.text


def _pptx_table_rows(shape) -> list:
    return list(shape._element.iter(_A + "tr"))


def _pptx_resize_table(prs, shape, by: int) -> str:
    """Makes a table's frame taller or shorter by a row's height, and says so when the table now runs off the slide."""
    shape.height = max(shape.height + by, 0)
    over = shape.top + shape.height - prs.slide_height
    return (f" The table now ends {over / 914400:.1f} in below the bottom edge of the slide: shorten it, make its rows less tall, "
            "or put the rest on another slide.") if over > 0 else ""


def _pptx_move_slide(prs, index: int, to: int) -> None:
    id_list = prs.slides._sldIdLst
    entry = id_list[index]
    id_list.remove(entry)
    id_list.insert(to, entry)


def _pptx_tidy(prs) -> None:
    """Puts the deck's bookkeeping in line with its slides before it is written.

    The library names a new slide's file by the count of slides, so after a slide is deleted the next new one gets
    the name of a slide that is still there and replaces it in the saved file: the files are numbered afresh, in
    slide order. And a deck's sections list their slides by id: a deleted slide is taken off, an added one joins
    the section of the slide before it, and a moved one the section it now stands in."""
    ids = [entry for entry in prs.slides._sldIdLst]
    prs.part.rename_slide_parts([entry.rId for entry in ids])
    for sections in prs.part._element.iter(_P14 + "sectionLst"):
        lists = [section.find(_P14 + "sldIdLst") for section in sections.findall(_P14 + "section")]
        if not lists or any(one is None for one in lists):
            continue
        home = {entry.get("id"): n for n, one in enumerate(lists) for entry in one}
        order = [str(entry.id) for entry in ids]
        known = [(i, home[sid]) for i, sid in enumerate(order) if sid in home]
        # The slides that are still in section order stay where they are (the longest run that never steps back);
        # every other slide belongs with the slide before it.
        best = [1] * len(known)
        prev = [-1] * len(known)
        for a in range(len(known)):
            for b in range(a):
                if known[b][1] <= known[a][1] and (best[b] + 1 > best[a] or (best[b] + 1 == best[a] and known[b][1] < known[prev[a]][1])):
                    best[a], prev[a] = best[b] + 1, b
        steady, at = {}, max(range(len(known)), key=best.__getitem__, default=-1)
        while at >= 0:
            steady[known[at][0]] = known[at][1]
            at = prev[at]
        current = min(steady.values(), default=0)
        placed = []
        for i in range(len(order)):
            current = steady.get(i, current)
            placed.append(current)
        for one in lists:
            for entry in list(one):
                one.remove(entry)
        for sid, section in zip(order, placed):
            entry = lists[section].makeelement(_P14 + "sldId")
            entry.set("id", sid)
            lists[section].append(entry)


def _pptx_save(prs, target: str) -> None:
    """Serializes fully in memory first, so a deck the library cannot write never reaches the disk."""
    _pptx_tidy(prs)
    buf = io.BytesIO()
    prs.save(buf)
    names = zipfile.ZipFile(io.BytesIO(buf.getvalue())).namelist()
    if len(names) != len(set(names)):
        raise ValueError("the deck could not be written correctly (two of its parts got the same name), so nothing was saved")
    toolset.textio._swap_in(buf.getvalue(), target)


def _pptx_approve_and_save(prs, target: str, before: bytes | None, old_outline: str, action: str, detail: str = "") -> str | None:
    """Shared tail of write_pptx and edit_pptx: show the outline diff, re-validate, confirm the file on disk is
    still the one previewed, save. Returns an error/abort message or None on success."""
    _pptx_tidy(prs)
    diff = security.paths.build_unified_diff(old_outline, _pptx_outline(prs), target)
    err = security.paths._approve_and_recheck(target, action, detail, diff)
    if err:
        return err
    if (toolset.textio._read_bytes_or_none(target) if os.path.isfile(target) else None) != before:
        return "Security Error: file changed between preview and write; nothing was saved. Re-run to see the new diff."
    _pptx_save(prs, target)
    return None


toolset.registry.OWN_SHAPES.add("write_pptx.slides.chart")   # read by toolset.files._office_chart, as loosely as the chart tool reads its own
@toolset.registry.tool(
    "Building presentation",
    path="Relative or absolute path for the .pptx file to create or overwrite.",
    slides={"type": "array", "items": _PPTX_SLIDE_SCHEMA, "description": "The slides, in order."},
    template_path="Optional .pptx or .potx file whose theme, master and layouts the new deck should use.",
    keep_template_slides="Keep the slides already in the template and add the new ones after them (default false: start empty).",
)
def write_pptx(path: str, slides: list[dict], template_path: str = "", keep_template_slides: bool = False) -> str:
    """Create or overwrite a PowerPoint (.pptx) presentation from a list of slides. Each slide can have a title,
    subtitle, bullets, speaker notes, a table or a chart, and an image. Pass template_path to build on an existing deck or
    template so the result uses its theme and layouts. To change an existing deck, use edit_pptx instead."""
    try:
        toolset.files._need("pptx", PPTX_FEATURE)
        target, err = security.paths._guard_write(path, ext=(".pptx",))
        if err:
            return err
        if not isinstance(slides, list) or not slides:
            return "Error: 'slides' must be a non-empty list."
        if len(slides) > MAX_PPTX_SLIDES:
            return f"Error: more than {MAX_PPTX_SLIDES} slides in one call."
        for n, spec in enumerate(slides, start=1):
            err = _pptx_validate_slide(spec, f"slide {n}")
            if err:
                return err

        template = None
        if template_path.strip():
            template, err = _pptx_readable(template_path, (".pptx", ".potx"), "template")
            if err:
                return err
        images = {}
        for n, spec in enumerate(slides, start=1):
            if spec.get("image_path", "").strip():
                images[n], err = _pptx_readable(spec["image_path"], (".png", ".jpg", ".jpeg"), "image")
                if err:
                    return err

        before = toolset.textio._read_bytes_or_none(target) if os.path.isfile(target) else None
        old_outline = ""
        if before is not None:
            try:
                old_outline = _pptx_outline(_open_presentation(before))
            except Exception:
                old_outline = "(the existing file is not a readable presentation; all of it will be replaced)"

        # Build the whole deck in memory before asking, so the approved outline is the deck that gets saved
        prs = _open_presentation(template)
        if template and not keep_template_slides:
            for _ in range(len(prs.slides)):
                _pptx_delete_slide(prs, 0)
        for n, spec in enumerate(slides, start=1):
            _pptx_add_slide(prs, spec, f"slide {n}", images.get(n))

        detail = [f"Template: {template}"] if template else []
        detail += [f"Image on slide {n}: {p}" for n, p in sorted(images.items())]
        action = f"Overwrite presentation: {target}" if before is not None else f"Create presentation: {target}"
        err = _pptx_approve_and_save(prs, target, before, old_outline, action,
                                     "[dim]" + escape(security.paths._visible_controls("\n".join(detail))) + "[/dim]" if detail else "")
        if err:
            return err
        core.term.console.print(f"[bold green]✓ Presentation saved ({len(prs.slides)} slides): {escape(target)}[/bold green]\n")
        return f"Success: Presentation with {len(prs.slides)} slide(s) written to {target}"
    except toolset.files.ToolUnavailable as e:
        return f"Error: {e}"
    except PermissionError:
        return _PPTX_LOCKED.format(path=path)
    except Exception as e:
        return f"Error writing presentation '{path}': {e}"


def _pptx_replace_in_frame(text_frame, find: str, replacement: str) -> int:
    """Replaces text paragraph by paragraph and returns how many places changed. What replaces a match is written
    into the run that held the match's first character and takes that run's look, as PowerPoint's own Replace does;
    every other run keeps its text and formatting, also when the match ran across several runs. A line break or a
    field (slide number, date) ends a match's reach."""
    count = 0
    for para in text_frame._txBody.findall(_A + "p"):
        stretches = [[]]
        for child in para:
            if child.tag == _A + "r" and child.find(_A + "t") is not None:
                stretches[-1].append(child.find(_A + "t"))
            elif child.tag in (_A + "br", _A + "fld"):
                stretches.append([])
        for nodes in stretches:
            texts = [node.text or "" for node in nodes]
            whole = "".join(texts)
            if find not in whole:
                continue
            owner = [i for i, t in enumerate(texts) for _ in t]
            out, at = [[] for _ in nodes], 0
            while (start := whole.find(find, at)) >= 0:
                for k in range(at, start):
                    out[owner[k]].append(whole[k])
                out[owner[start]].append(replacement)
                at = start + len(find)
                count += 1
            for k in range(at, len(whole)):
                out[owner[k]].append(whole[k])
            for node, new in zip(nodes, out):
                node.text = "".join(new)
            for node in nodes:      # a run left with no text at all is taken out, unless it is the paragraph's only one
                run = node.getparent()
                if not node.text and len(para.findall(_A + "r")) > 1:
                    para.remove(run)
    return count


def _pptx_text_frames(slide):
    """Every text frame on a slide: shapes (inside groups too), table cells, and the notes."""
    for shape, _ in _pptx_iter_shapes(slide.shapes):
        if getattr(shape, "has_table", False):
            for row in shape.table.rows:
                for cell in row.cells:
                    yield cell.text_frame
        elif shape.has_text_frame:
            yield shape.text_frame
    if slide.has_notes_slide:
        yield slide.notes_slide.notes_text_frame


_PPTX_OPS = {
    "replace_text": ({"find", "replace"}, {"slide"}),
    "set_text": ({"slide", "shape", "text"}, {"row", "col"}),
    "set_notes": ({"slide", "text"}, set()),
    "add_slide": (set(), {"at"} | _PPTX_SLIDE_KEYS),
    "duplicate_slide": ({"slide"}, {"to"}),
    "delete_slide": ({"slide"}, set()),
    "move_slide": ({"slide", "to"}, set()),
    "add_row": ({"slide", "shape", "values"}, {"after"}),
    "delete_row": ({"slide", "shape", "row"}, set()),
}


def _pptx_apply(prs, op, image: str | None) -> str:
    """Applies one edit operation in place and returns what to tell the model about it ("" for nothing). Raises
    ValueError with a message for the model when it cannot."""
    if not isinstance(op, dict) or op.get("op") not in _PPTX_OPS:
        raise ValueError(f"'op' must be one of: {', '.join(_PPTX_OPS)}")
    kind = op["op"]
    required, optional = _PPTX_OPS[kind]
    fields = set(op) - {"op"}
    if required - fields or fields - required - optional:
        raise ValueError(f"{kind} takes {sorted(required)} plus optional {sorted(optional)}; got {sorted(fields)}")
    slides = list(prs.slides)

    def position(key: str, upper: int) -> int:
        value = op[key]
        if isinstance(value, str) and value.strip().isdigit():  # models sometimes quote numbers
            value = int(value)
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= upper:
            raise ValueError(f"'{key}' must be a whole number from 1 to {upper}")
        return value - 1

    if kind == "replace_text":
        find, replacement = op["find"], op["replace"]
        if not isinstance(find, str) or not find or not isinstance(replacement, str):
            raise ValueError("'find' must be non-empty text and 'replace' must be text")
        if "\n" in replacement or "\v" in replacement:
            raise ValueError("'replace' cannot hold a line break; use set_text to give a shape several paragraphs")
        scope = [(position("slide", len(slides)) + 1, slides[position("slide", len(slides))])] if "slide" in op else list(enumerate(slides, start=1))
        hits = {n: sum(_pptx_replace_in_frame(frame, find, replacement) for frame in _pptx_text_frames(s)) for n, s in scope}
        hits = {n: count for n, count in hits.items() if count}
        if not hits:
            raise ValueError(f"text not found: {find!r} (capital letters count; text inside a chart or a diagram is not reached)")
        total = sum(hits.values())
        return (f"replace_text {find!r}: {total} place{'s' if total != 1 else ''} changed, on slide{'s' if len(hits) != 1 else ''} "
                + ", ".join(f"{n} ({count})" if count > 1 else str(n) for n, count in hits.items()) + " (speaker notes included).")
    elif kind == "set_text":
        slide = slides[position("slide", len(slides))]
        shape = next((s for s, _ in _pptx_iter_shapes(slide.shapes) if str(s.shape_id) == str(op["shape"]).strip().strip("[]")), None)
        if shape is None:
            raise ValueError(f"no shape with id {op['shape']!r} on that slide (ids are the [numbers] in the outline)")
        lines = str(op["text"]).split("\n")
        if getattr(shape, "has_table", False):
            if "row" not in op or "col" not in op:
                raise ValueError("that shape is a table: give 'row' and 'col' (both starting at 1)")
            table = shape.table
            cell = table.cell(position("row", len(table.rows)), position("col", len(table.columns)))
            if cell.is_spanned:
                raise ValueError(f"row {op['row']}, col {op['col']} is covered by a merged cell and shows no text of its own; "
                                 "set the cell the merge starts in (the first cell to its left or above it)")
            _pptx_set_paragraphs(cell.text_frame, lines)
        elif shape.has_text_frame:
            _pptx_set_paragraphs(shape.text_frame, lines)
        else:
            raise ValueError("that shape cannot hold text")
    elif kind == "set_notes":
        slides[position("slide", len(slides))].notes_slide.notes_text_frame.text = str(op["text"])
    elif kind == "add_slide":
        spec = {k: v for k, v in op.items() if k in _PPTX_SLIDE_KEYS}
        err = _pptx_validate_slide(spec, "the new slide")
        if err:
            raise ValueError(err.removeprefix("Error: "))
        at = position("at", len(slides) + 1) if "at" in op else len(slides)
        _pptx_add_slide(prs, spec, "the new slide", image)
        _pptx_move_slide(prs, len(slides), at)
    elif kind == "duplicate_slide":
        source = position("slide", len(slides))
        to = position("to", len(slides) + 1) if "to" in op else source + 1
        _pptx_duplicate_slide(prs, source)
        _pptx_move_slide(prs, len(slides), to)
        return f"duplicate_slide: slide {source + 1} copied; the copy is slide {to + 1}."
    elif kind in ("add_row", "delete_row"):
        slide = slides[position("slide", len(slides))]
        shape = next((s for s, _ in _pptx_iter_shapes(slide.shapes) if str(s.shape_id) == str(op["shape"]).strip().strip("[]")), None)
        if shape is None or not getattr(shape, "has_table", False):
            raise ValueError(f"no table with id {op['shape']!r} on that slide (ids are the [numbers] in the outline)")
        rows = _pptx_table_rows(shape)
        if kind == "delete_row":
            row = rows[position("row", len(rows))]
            if len(rows) == 1:
                raise ValueError("that is the table's only row; delete the slide's table by editing it in PowerPoint")
            if any(cell.get("vMerge") or int(cell.get("rowSpan", "1")) > 1 for cell in row.findall(_A + "tc")):
                raise ValueError(f"row {op['row']} has a cell merged with the row above or below it; change that table in PowerPoint")
            row.getparent().remove(row)
            return f"delete_row: row {op['row']} removed." + _pptx_resize_table(prs, shape, -int(row.get("h", "0")))
        values = op["values"]
        if not isinstance(values, list) or not values:
            raise ValueError("'values' must be the list of the new row's cell texts, left to right")
        like = rows[position("after", len(rows)) if "after" in op else len(rows) - 1]
        new = copy.deepcopy(like)
        cells = [cell for cell in new.findall(_A + "tc") if not cell.get("hMerge")]
        if len(values) > len(cells):
            raise ValueError(f"'values' has {len(values)} texts and the row it is modeled on has {len(cells)} cells")
        like.addnext(new)
        for cell in new.findall(_A + "tc"):
            for merged in ("rowSpan", "vMerge"):
                cell.attrib.pop(merged, None)       # the new row's cells are their own
        from pptx.table import _Cell
        for at, cell in enumerate(cells):
            text = "" if at >= len(values) or values[at] is None else str(values[at])
            _pptx_set_paragraphs(_Cell(cell, new).text_frame, text.split("\n"))
        return f"add_row: added as row {rows.index(like) + 2}." + _pptx_resize_table(prs, shape, int(new.get("h", "0")))
    elif kind == "delete_slide":
        _pptx_delete_slide(prs, position("slide", len(slides)))
    elif kind == "move_slide":
        _pptx_move_slide(prs, position("slide", len(slides)), position("to", len(slides)))
    return ""


@toolset.registry.tool(
    "Editing presentation",
    path="Path to the existing .pptx file to change.",
    operations={
        "type": "array",
        "description": (
            "Edits applied in order; slide numbers refer to the deck as it stands at that step. Each is an object "
            "with 'op' and its fields: "
            "replace_text {find, replace, slide?} replaces text everywhere, speaker notes included (or on one slide), keeping formatting; capital letters count; "
            "set_text {slide, shape, text, row?, col?} sets a shape's text by the [id] shown in the outline "
            "(row and col for a table cell; one paragraph per line, two leading spaces per indent level; lines left as they are keep "
            "their formatting, so repeat the lines that stay and change only the ones that change); "
            "set_notes {slide, text}; "
            "add_slide {at?, layout?, title?, subtitle?, bullets?, notes?, table?, image_path?, chart?}; "
            "duplicate_slide {slide, to?} copies a slide with everything on it (the copy goes right after it, or to position 'to'), "
            "the way to add a slide that looks like an existing one; "
            "delete_slide {slide}; move_slide {slide, to}; "
            "add_row {slide, shape, values, after?} adds a table row formatted like the last row (or the row given); "
            "delete_row {slide, shape, row}."
        ),
        "items": {"type": "object", "properties": {"op": {"type": "string", "enum": list(_PPTX_OPS)}}, "required": ["op"]},
    },
)
def edit_pptx(path: str, operations: list[dict]) -> str:
    """Change an existing PowerPoint (.pptx) presentation: replace text, set a shape's or table cell's text, set
    speaker notes, add, copy, delete or reorder slides, and add or remove table rows. Read the file first:
    read_file shows each slide's layout and every shape's [id]."""
    try:
        toolset.files._need("pptx", PPTX_FEATURE)
        target, err = security.paths._guard_write(path, ext=(".pptx",))
        if err:
            return err
        if not os.path.isfile(target):
            return f"Error: File not found: {path}"
        if not isinstance(operations, list) or not operations:
            return "Error: 'operations' must be a non-empty list."
        if len(operations) > 100:
            return "Error: more than 100 operations in one call."

        before = toolset.textio._read_bytes_or_none(target)
        prs = _open_presentation(before)
        old_outline = _pptx_outline(prs)
        images, told = [], []
        for n, op in enumerate(operations, start=1):
            image = None
            if isinstance(op, dict) and op.get("op") == "add_slide" and str(op.get("image_path", "")).strip():
                image, err = _pptx_readable(op["image_path"], (".png", ".jpg", ".jpeg"), "image")
                if err:
                    return err
                images.append(f"Image (operation {n}): {image}")
            try:
                told.append(_pptx_apply(prs, op, image))
            except ValueError as e:
                return f"Error in operation {n}: {e}. No changes were made."
        if _pptx_outline(prs) == old_outline:
            return "Error: the operations did not change anything. No changes were made."

        err = _pptx_approve_and_save(prs, target, before, old_outline, f"Edit presentation: {target}",
                                     "[dim]" + escape(security.paths._visible_controls("\n".join(images))) + "[/dim]" if images else "")
        if err:
            return err
        core.term.console.print(f"[bold green]✓ Presentation edited ({len(operations)} operations): {escape(target)}[/bold green]\n")
        return " ".join([f"Success: Applied {len(operations)} operation(s) to {target}.", *filter(None, told)])
    except toolset.files.ToolUnavailable as e:
        return f"Error: {e}"
    except PermissionError:
        return _PPTX_LOCKED.format(path=path)
    except Exception as e:
        return f"Error editing presentation '{path}': {e}"
