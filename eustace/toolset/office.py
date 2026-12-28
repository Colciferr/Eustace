"""Word and Excel: write_docx, fill_docx_template, update_excel."""

import io
import os
import re
from rich.markup import escape

import eustace.toolset.desktop  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, security, toolset

# =====================================================================
# OFFICE DOCUMENT GENERATION AND EDITING (.docx, .xlsx)
# =====================================================================

def _add_formatted_runs(paragraph, text: str):
    """Parses basic **bold** markdown spans into Word paragraph runs."""
    parts = re.split(r"(\*\*.*?\*\*)", text)
    for part in parts:
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            run = paragraph.add_run(part[2:-2])
            run.bold = True
        elif part:
            paragraph.add_run(part)


@toolset.registry.tool(
    "Creating Word document",
    path="Output path for the .docx file.",
    title="Optional document title heading at the top of the page.",
    content="Markdown-formatted body content to render into the Word document.",
)
def write_docx(path: str, content: str, title: str = "") -> str:
    """Create or overwrite a Microsoft Word (.docx) document from Markdown-formatted text. Supports #/##/###
    headings, bullet lists (- ), numbered lists (1. ), **bold** text, and Markdown tables (| col | col |)."""
    try:
        Document = toolset.files._need("docx", "Word support").Document  # before any prompt: do not ask for what cannot be done
        target, err = security.paths._guard_write(path, ext=(".docx",))
        if err:
            return err

        action = f"Overwrite Word document: {target}" if os.path.exists(target) else f"Create Word document: {target}"
        # The approved preview must contain every model-controlled element that will be written, title included.
        preview_body = f"# {title.strip()}\n\n{content}" if title.strip() else content
        preview_diff = security.paths.build_unified_diff("", preview_body, target)
        err = security.paths._approve_and_recheck(target, action, diff=preview_diff)
        if err:
            return err

        doc = Document()
        if title.strip():
            doc.add_heading(title.strip(), 0)

        lines = content.splitlines()
        i = 0
        while i < len(lines):
            line = lines[i].rstrip()
            stripped = line.strip()

            if not stripped:
                i += 1
                continue

            # Markdown Table block detection
            if stripped.startswith("|") and stripped.endswith("|"):
                table_rows = []
                while i < len(lines) and lines[i].strip().startswith("|") and lines[i].strip().endswith("|"):
                    row_line = lines[i].strip()[1:-1]
                    cells = [c.strip() for c in row_line.split("|")]
                    # Skip markdown separator row like |---|---|
                    if not all(re.match(r"^:?-{2,}:?$", c) for c in cells if c):
                        table_rows.append(cells)
                    i += 1
                if table_rows:
                    cols = max(len(r) for r in table_rows)
                    tbl = doc.add_table(rows=len(table_rows), cols=cols)
                    tbl.style = "Table Grid"
                    for r_idx, r_data in enumerate(table_rows):
                        for c_idx, val in enumerate(r_data):
                            cell_p = tbl.cell(r_idx, c_idx).paragraphs[0]
                            _add_formatted_runs(cell_p, val)
                            if r_idx == 0:
                                for run in cell_p.runs:
                                    run.bold = True
                continue

            # Headings
            if stripped.startswith("### "):
                doc.add_heading(stripped[4:].strip(), level=3)
            elif stripped.startswith("## "):
                doc.add_heading(stripped[3:].strip(), level=2)
            elif stripped.startswith("# "):
                doc.add_heading(stripped[2:].strip(), level=1)
            # Bullet lists
            elif stripped.startswith(("- ", "* ")):
                p = doc.add_paragraph(style="List Bullet")
                _add_formatted_runs(p, stripped[2:].strip())
            # Numbered lists
            elif re.match(r"^\d+\.\s+", stripped):
                clean_item = re.sub(r"^\d+\.\s+", "", stripped)
                p = doc.add_paragraph(style="List Number")
                _add_formatted_runs(p, clean_item)
            else:
                p = doc.add_paragraph()
                _add_formatted_runs(p, stripped)

            i += 1

        os.makedirs(os.path.dirname(target), exist_ok=True)
        doc.save(target)
        security.paths._mark_of_the_web(target)
        core.term.console.print(f"[bold green]✓ Word document saved: {escape(target)}[/bold green]\n")
        return f"Success: Word document written to {target}"
    except Exception as e:
        return f"Error writing Word document '{path}': {e}"


# ---- fill_docx_template: placeholders are replaced in the document's XML, so nothing around them changes ----
#
# Word splits text into runs wherever it likes (the spelling checker alone can cut "{{NAME}}" into three), so a
# placeholder is looked for in the text of neighbouring runs joined together. What replaces it is written into the
# run that held the placeholder's first character and takes that run's look, as Word's own Replace does; every
# other run, picture, link and field in the paragraph is left as it was.

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_DOCX_TEXT_MARKS = {_W + "tab": "\t", _W + "br": "\n", _W + "cr": "\n", _W + "noBreakHyphen": "-"}
_DOCX_NOT_TEXT = {_W + "rPr", _W + "lastRenderedPageBreak", _W + "softHyphen"}   # in a run, and no break in its text
_DOCX_SKIPPED = {_W + "pPr", _W + "del", _W + "moveFrom"}       # deleted or moved-away text (tracked changes) is not there
# The parts of a .docx that hold text besides the body, by the ending of their relationship type.
_DOCX_STORIES = {"/header": "a header", "/footer": "a footer", "/footnotes": "a footnote", "/endnotes": "an endnote",
                 "/comments": "a comment"}
_XML_FORBIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_LEFT_PLACEHOLDER = re.compile(r"\{\{[^{}\n]{1,60}\}\}|«[^«»\n]{1,60}»|<<[^<>\n]{1,60}>>|\[[A-Z][A-Z0-9_ /-]{2,40}\]")


def _docx_atom_text(node) -> str:
    return node.text or "" if node.tag == _W + "t" else _DOCX_TEXT_MARKS[node.tag]


def _docx_segments(paragraph) -> list[list]:
    """The paragraph's text as lists of nodes (w:t, tabs, line breaks) that read as one unbroken string. A picture,
    a field mark, a footnote number, a page break or an equation ends a list: no placeholder spans one."""
    segments = [[]]

    def walk(parent):
        for child in parent:
            if child.tag == _W + "r":
                for item in child:
                    if item.tag == _W + "t" or (item.tag in _DOCX_TEXT_MARKS and item.get(_W + "type") in (None, "textWrapping")):
                        segments[-1].append(item)
                    elif item.tag not in _DOCX_NOT_TEXT:
                        segments.append([])
            elif not isinstance(child.tag, str) or child.tag in _DOCX_SKIPPED:
                continue
            elif not child.tag.startswith(_W):
                segments.append([])              # an equation (m:oMath) or anything else that is not Word's own text
            elif child.tag != _W + "p":
                walk(child)                      # a link, a content control, a tracked insertion: runs inside

    walk(paragraph)
    return [s for s in segments if s]


def _docx_set_text(node, text: str) -> None:
    """Gives one text node its new text. Line breaks and tabs in it become Word's own (w:br, w:tab) in the same run."""
    run = node.getparent()
    if node.tag == _W + "t" and text and "\n" not in text and "\t" not in text:
        node.text = text
        node.set(_XML_SPACE, "preserve")
        return
    for piece in re.split(r"([\n\t])", text):
        if piece:
            new = run.makeelement(_W + {"\n": "br", "\t": "tab"}.get(piece, "t"))
            if new.tag == _W + "t":
                new.text = piece
                new.set(_XML_SPACE, "preserve")
            node.addprevious(new)
    run.remove(node)
    if all(child.tag == _W + "rPr" for child in run) and run.getparent() is not None:
        run.getparent().remove(run)              # a run left with no content at all


def _docx_fill_tree(root, pattern, values: dict, counts: dict) -> bool:
    """Replaces every placeholder under root (body, tables inside tables, text boxes, content controls, links).
    counts gets one for each placeholder replaced. True when anything changed."""
    changed = False
    for paragraph in list(root.iter(_W + "p")):
        counted = next(paragraph.iterancestors(_MC_FALLBACK), None) is None   # a text box is stored twice; count it once
        for atoms in _docx_segments(paragraph):
            texts = [_docx_atom_text(a) for a in atoms]
            full = "".join(texts)
            matches = list(pattern.finditer(full))
            if not matches:
                continue
            changed = True
            owner = [i for i, t in enumerate(texts) for _ in t]
            out = [[] for _ in atoms]
            at = 0
            for m in matches:
                for k in range(at, m.start()):
                    out[owner[k]].append(full[k])
                out[owner[m.start()]].append(values[m.group()])
                at = m.end()
                if counted:
                    counts[m.group()] = counts.get(m.group(), 0) + 1
            for k in range(at, len(full)):
                out[owner[k]].append(full[k])
            for node, old, new in zip(atoms, texts, out):
                if "".join(new) != old:
                    _docx_set_text(node, "".join(new))
    return changed


def _docx_left_placeholders(root) -> list[str]:
    found = []
    for paragraph in root.iter(_W + "p"):
        for atoms in _docx_segments(paragraph):
            found += _LEFT_PLACEHOLDER.findall("".join(_docx_atom_text(a) for a in atoms))
    return found


def _docx_stories(doc):
    """Every part of the document that holds text: (what to call it, the part, its XML root)."""
    from lxml import etree
    yield "the body", doc.part, doc.part.element
    seen = set()
    for rel in doc.part.rels.values():
        name = next((n for end, n in _DOCX_STORIES.items() if rel.reltype.endswith(end)), None)
        if name is None or rel.is_external or id(rel.target_part) in seen:
            continue
        seen.add(id(rel.target_part))
        part = rel.target_part
        # python-docx reads headers, footers and comments as XML; footnotes and endnotes it keeps as bytes
        yield name, part, part.element if hasattr(part, "element") else etree.fromstring(part.blob)


def _fill_docx(doc, replacements: dict) -> tuple[dict, list[str]]:
    """Fills the open document. Returns how often each placeholder was replaced, and text that still looks like a
    placeholder afterwards (with where it is, when not in the body)."""
    from lxml import etree
    values = {}
    for key, val in (replacements or {}).items():
        if isinstance(key, str) and key:
            text = "" if val is None else str(val).replace("\r\n", "\n").replace("\r", "\n")
            values[key] = _XML_FORBIDDEN.sub("", text)
    counts, left = {}, []
    # One pass, longest placeholder first: "[NAME]" never eats part of "[NAME] [RANK]", and a value that happens to
    # contain another placeholder is not filled a second time.
    pattern = re.compile("|".join(re.escape(k) for k in sorted(values, key=len, reverse=True))) if values else None
    for name, part, root in _docx_stories(doc):
        if pattern is not None and _docx_fill_tree(root, pattern, values, counts) and not hasattr(part, "element"):
            part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        for text in _docx_left_placeholders(root):
            note = text if name == "the body" else f"{text} (in {name})"
            if note not in left:
                left.append(note)
    return counts, left


@toolset.registry.tool(
    "Filling Word template",
    template_path="Path to the existing .docx template file.",
    output_path="Path where the filled .docx file should be saved.",
    replacements="Key-value dictionary mapping exact placeholder strings to their replacement text.",
)
def fill_docx_template(template_path: str, output_path: str, replacements: dict) -> str:
    """Fill placeholders (such as '{{DATE}}', '{{SUBJECT}}', '[NAME]') inside an existing Word (.docx) template
    and save to a new .docx file. Everywhere in the document is filled (body, tables, headers, footers, footnotes,
    text boxes) and all formatting is kept; the result names any placeholder that was not found."""
    try:
        Document = toolset.files._need("docx", "Word support").Document
        src, err = security.paths._resolve_model_path(template_path)
        if err:
            return err
        dst, err = security.paths._guard_write(output_path, ext=(".docx",))
        if err:
            return err
        if not os.path.isfile(src):
            return f"Error: Template file not found: {template_path}"
        if security.paths._is_sensitive_canon(src, reading=True):
            return f"Security Error: Template '{template_path}' is a protected file."
        if not security.paths._confirm_outside_workspace(src, "Use Word template"):
            return "Operation aborted: User did NOT approve using a template outside the working directory."

        summary_lines = [f"Template: {src}", f"Output:   {dst}", "Replacements:"]
        for k, v in replacements.items():
            summary_lines.append(f"  {k}  -->  {v}")

        err = security.paths._approve_and_recheck(
            dst, f"Fill Word template -> {dst}",
            detail="[dim]" + escape(security.paths._visible_controls("\n".join(summary_lines))) + "[/dim]",
        )
        if err:
            return err

        doc = Document(src)
        counts, left = _fill_docx(doc, replacements)
        count = sum(counts.values())

        os.makedirs(os.path.dirname(dst), exist_ok=True)
        doc.save(dst)
        security.paths._mark_of_the_web(dst)
        core.term.console.print(f"[bold green]✓ Template filled ({count} replacements): {escape(dst)}[/bold green]\n")
        said = f"Success: Saved filled document to {dst} ({count} replacements made)."
        missing = [k for k in replacements if k not in counts]
        if missing:
            said += " Not found in the template, so not filled: " + ", ".join(repr(k) for k in missing[:20]) + "."
        if left:
            said += (" Text in the saved document that still looks like a placeholder: " + ", ".join(left[:20])
                     + (f" and {len(left) - 20} more" if len(left) > 20 else "") + ".")
        return said
    except Exception as e:
        return f"Error filling Word template: {e}"

_XL_CELL_REF_RE = re.compile(r"\$?([A-Z]{1,3})\$?([1-9]\d{0,6})")
_XL_SHEET_NAME_BAD = re.compile(r"[\[\]:*?/\\]")
_XL_CARD_CELLS = 60        # cells listed one by one on the approval; more are summed up by column


def _xl_pick_sheet(wb, sheet_name: str):
    """(worksheet or None for a sheet to make, its name, error). A name is matched the way people mean it: case,
    outer spaces and quotes do not count. With no name the workbook must have one sheet to choose from."""
    wanted = sheet_name.strip().strip("'\"").strip()
    if not wanted:
        shown = [ws for ws in wb.worksheets if ws.sheet_state == "visible"] or wb.worksheets
        if len(shown) == 1:
            return shown[0], shown[0].title, None
        return None, "", ("Error: this workbook has several sheets (" + ", ".join(wb.sheetnames) + "). Pass sheet_name to say which "
                          "one to change. No changes were made.")
    match = next((n for n in wb.sheetnames if n == wanted), None) or next((n for n in wb.sheetnames if n.strip().casefold() == wanted.casefold()), None)
    if match:
        return wb[match], match, None
    if len(wanted) > 31 or _XL_SHEET_NAME_BAD.search(wanted):
        return None, "", (f"Error: '{wanted}' cannot be a sheet name: Excel allows 31 characters and none of [ ] : * ? / \\. "
                          f"The workbook's sheets: {', '.join(wb.sheetnames)}. No changes were made.")
    return None, wanted, None


def _xl_like(rows: dict, column: int, above: int):
    """A value that shows what the column holds (a date, a number or text), from the rows above `above` without the
    top one, which is the header; and the row it stands in. (None, 0) for a column with nothing to go by."""
    filled = [r for r in sorted(rows) if r < above and column in rows[r]]
    kinds = {}
    for r in filled[1:][-12:]:
        value = rows[r][column]
        kind = "date" if hasattr(value, "strftime") else "number" if isinstance(value, (int, float)) and not isinstance(value, bool) else "text"
        kinds.setdefault(kind, []).append(r)
    if not kinds:
        return None, 0
    row = max(kinds.values(), key=len)[-1]
    return rows[row][column], row


toolset.registry.OWN_SHAPES.add("update_excel.chart")   # read by toolset.files._office_chart, as loosely as the chart tool reads its own
@toolset.registry.tool(
    "Updating Excel workbook",
    path="Path to the .xlsx file (created automatically if it does not exist).",
    sheet_name="The worksheet to change, by its name (needed when the workbook has several sheets; a name the workbook does not have makes a new sheet).",
    append_rows="Optional list of rows (each row is a list of cell values) to add under the last row that holds anything. "
                "Numbers may be sent as numbers; write dates as YYYY-MM-DD.",
    cell_updates="Optional dictionary mapping single cell coordinates (like 'A1', 'C5') to new values. Send numbers as numbers and dates as YYYY-MM-DD.",
    formulas={"type": "array", "items": {"type": "string"},
              "description": "Only when the user asks for a formula: the coordinates in cell_updates whose values are Excel "
                             "formulas (each starts with '='). Text in every other cell stays text, also when it starts with '='."},
    chart={**toolset.files._CHART_PARAM, "description": "Optional chart to add: its numbers are written under the sheet's rows and one of "
                                          "Excel's own charts is placed beside them. " + toolset.files._CHART_PARAM["description"][9:]},
)
def update_excel(
    path: str,
    sheet_name: str = "",
    append_rows: list[list[str]] | None = None,
    cell_updates: dict | None = None,
    chart: dict | None = None,
    formulas: list[str] | None = None,
) -> str:
    """Create a new Excel (.xlsx) workbook or update an existing one by appending rows to a sheet, setting
    specific cell coordinates (e.g. {'B4': 'Complete', 'C4': 100}), and/or adding a chart. A value is stored the
    way its column holds values: a number in a number column, a date in a date column. For a table with a title
    row, a totals row, a footer or anything else below it, such as a project tracker, use insert_tracker_row and
    update_tracker_row instead."""
    try:
        openpyxl = toolset.files._need("openpyxl", "Excel support")
        wrong = toolset.tracker._xl_wrong_type(path)
        if wrong:
            return wrong
        target, err = security.paths._guard_write(path, ext=(".xlsx", ".xlsm"))
        if err:
            return err

        # Everything that can be wrong with the call is found before the user is asked anything.
        sheet_name, append_rows = str(sheet_name or ""), [list(row) for row in append_rows or []]
        cells_in = {str(ref).strip().upper().replace("$", ""): val for ref, val in (cell_updates or {}).items()}
        bad = [ref for ref in cells_in if not _XL_CELL_REF_RE.fullmatch(ref)
               or openpyxl.utils.column_index_from_string(_XL_CELL_REF_RE.fullmatch(ref).group(1)) > toolset.tracker.XL_MAX_COLUMN
               or int(_XL_CELL_REF_RE.fullmatch(ref).group(2)) > toolset.tracker.XL_MAX_ROW]
        if bad:
            return (f"Error: cell_updates takes single cells such as 'B4'; {', '.join(repr(ref) for ref in bad[:10])} "
                    f"{'is' if len(bad) == 1 else 'are'} not. Name each cell of a range on its own. No changes were made.")
        # Text is stored as text. A formula is one only where the call says so, cell by cell, and those cells lead
        # the approval: a value that merely starts with "=" (copied from an email, say) never becomes a live one.
        formula_cells = list(dict.fromkeys(str(ref).strip().upper().replace("$", "") for ref in formulas or []))
        wrong = [ref for ref in formula_cells if not str(cells_in.get(ref, "")).startswith("=") or not isinstance(cells_in[ref], str)]
        if wrong:
            return (f"Error: formulas names {', '.join(wrong)}, but cell_updates gives no value starting with '=' for "
                    f"{'it' if len(wrong) == 1 else 'them'}. No changes were made.")
        exists = os.path.exists(target)
        is_macro = target.lower().endswith(".xlsm")
        if is_macro and not exists:
            return (
                "Error: a new macro-enabled workbook (.xlsm) cannot be created by this tool; use .xlsx. "
                "Existing .xlsm workbooks can be updated."
            )
        drawn = None
        if chart:
            drawn, err = toolset.files._office_chart(chart, "chart")
            if err:
                return err
        if exists and not (append_rows or cells_in or drawn):
            return "Error: nothing to change: give append_rows, cell_updates or a chart. No changes were made."

        before, risk, made_sheet = None, [], False
        if exists:
            opened = toolset.tracker._xl_open(target, None, limit=False)
            if isinstance(opened, str):
                return opened
            _, before, wb, _, risk = opened
            ws, title, err = _xl_pick_sheet(wb, sheet_name)
            if err:
                return err
            if ws is None:
                ws, made_sheet = wb.create_sheet(title=title), True
        else:
            wb = openpyxl.Workbook()
            ws = wb.active
            wanted = sheet_name.strip().strip("'\"").strip()
            if wanted:
                if len(wanted) > 31 or _XL_SHEET_NAME_BAD.search(wanted):
                    return f"Error: '{wanted}' cannot be a sheet name: Excel allows 31 characters and none of [ ] : * ? / \\. No changes were made."
                ws.title = wanted

        rows = toolset.tracker._xl_rows(ws)
        last = max(rows, default=0)
        if exists and (append_rows or drawn) and rows and toolset.tracker._xl_is_banner(rows[last]):
            # Appending puts rows after the last row that holds anything, which on a tracker is its footer.
            return (f"Error: the sheet ends with a footer row (row {last}: {toolset.tracker._xl_text(next(iter(rows[last].values())))}), and "
                    "appended rows would land below it. Use insert_tracker_row, which adds rows to the table above the "
                    "footer" + (", and put the chart on a sheet of its own with sheet_name" if drawn else "") + ". No changes were made.")
        if append_rows and rows and toolset.tracker._xl_is_totals(rows[last]):
            return (f"Error: the sheet ends with a totals row (row {last}), and appended rows would land below it and stay out of the "
                    "totals. Use insert_tracker_row, which adds rows to the table above it. No changes were made.")
        tables = [t for t in ws.tables.values() if openpyxl.worksheet.cell_range.CellRange(t.ref).max_row == last] if append_rows else []
        if any(t.totalsRowCount for t in tables):
            return (f"Error: the table on this sheet ends with a totals row (row {last}), and appended rows would land below it, outside "
                    "the table. Use insert_tracker_row, which adds rows inside the table. No changes were made.")

        # The cells to write: (row, column) -> (value as stored, whether it is a formula).
        try:
            writes, olds = {}, {}
            for n, row in enumerate(append_rows, start=last + 1):
                for column, raw in enumerate(row, start=1):
                    like, like_row = _xl_like(rows, column, last + 1)
                    writes[(n, column)] = (toolset.tracker._xl_value(raw, like), False, like_row)
            for ref, raw in cells_in.items():
                column, row = openpyxl.utils.column_index_from_string(_XL_CELL_REF_RE.fullmatch(ref).group(1)), int(_XL_CELL_REF_RE.fullmatch(ref).group(2))
                held = next((m for m in ws.merged_cells.ranges if m.min_row <= row <= m.max_row and m.min_col <= column <= m.max_col), None)
                if held is not None:
                    row, column = held.min_row, held.min_col      # a merged block keeps its value in its first cell
                old = rows.get(row, {}).get(column)
                olds[(row, column)] = old
                if ref in formula_cells:
                    writes[(row, column)] = (raw, True, 0)
                    continue
                like, like_row = (old, 0) if old is not None and not (isinstance(old, str) and old.startswith("=")) else _xl_like(rows, column, row)
                writes[(row, column)] = (toolset.tracker._xl_value(raw, like), False, like_row)
        except ValueError as e:
            return f"Error: {e}. No changes were made."

        show = toolset.tracker._xl_text
        where = lambda key: f"{openpyxl.utils.get_column_letter(key[1])}{key[0]}"
        preview = [f"Workbook: {target} ({'existing' if exists else 'new file'})",
                   f"Sheet:    {ws.title}" + (" (a new sheet)" if made_sheet else "")]
        preview += toolset.tracker._xl_risk_notes(risk)
        if append_rows:
            span = f"row {last + 1}" if len(append_rows) == 1 else f"rows {last + 1} to {last + len(append_rows)}"
            preview.append(f"\nRows to add ({len(append_rows)}), as {span}:")
            for n in range(last + 1, last + 1 + min(len(append_rows), 15)):
                preview.append("  + | " + " | ".join(show(writes[(n, c)][0]) for c in range(1, len(append_rows[n - last - 1]) + 1)) + " |")
            if len(append_rows) > 15:
                preview.append(f"  ... (+{len(append_rows) - 15} more rows)")
        formula_keys = [key for key in olds if writes[key][1]]
        if formula_keys:
            preview.append(f"\nFormulas, which Excel works out when the workbook opens ({len(formula_keys)}):")
            preview += [f"  {where(key)}: {show(olds[key]) or '(empty)'}  ->  {writes[key][0]}" for key in formula_keys[:25]]
            if len(formula_keys) > 25:
                preview.append(f"  ... (+{len(formula_keys) - 25} more formulas)")
        cell_keys = [key for key in olds if not writes[key][1]]
        if cell_keys:
            preview.append(f"\nCells to change ({len(cell_keys)}), old value -> new value:")
            preview += [f"  {where(key)}: {show(olds[key]) or '(empty)'}  ->  {show(writes[key][0]) or '(empty)'}" for key in cell_keys[:_XL_CARD_CELLS]]
            rest = cell_keys[_XL_CARD_CELLS:]
            if rest:
                by_column = {}
                for key in rest:
                    by_column.setdefault(key[1], []).append(key)
                preview.append(f"  ... and {len(rest)} more: " + "; ".join(
                    f"{len(keys)} in column {openpyxl.utils.get_column_letter(column)} (rows {min(k[0] for k in keys)} to {max(k[0] for k in keys)})"
                    for column, keys in sorted(by_column.items())))
            overwritten = [where(key) for key in cell_keys if isinstance(olds[key], str) and olds[key].startswith("=")]
            if overwritten:
                preview.append(f"  Replaces the formula in: {', '.join(overwritten[:20])}")
        if drawn:
            preview.append(f"\nChart to add: {drawn['type']}, \"{drawn['title']}\", with its numbers under the sheet's rows:")
            preview += ["  | " + " | ".join("" if c is None else str(c) for c in row) + " |" for row in toolset.files._chart_table(drawn)[:15]]

        err = security.paths._approve_and_recheck(
            target, f"Update Excel workbook: {target}",
            detail="[cyan]" + escape(security.paths._visible_controls("\n".join(preview))) + "[/cyan]",
        )
        if err:
            return err
        if exists and toolset.textio._read_bytes_or_none(target) != before:
            return "Security Error: file changed between preview and write; nothing was saved. Re-run to see the new diff."

        for (row, column), (value, is_formula, like_row) in writes.items():
            cell = ws.cell(row, column)
            plain = not cell.has_style or cell.number_format == "General"
            if is_formula:
                cell.value = value
            else:
                toolset.tracker._xl_set(cell, value)
                if like_row and plain and ws.cell(like_row, column).has_style:
                    cell.number_format = ws.cell(like_row, column).number_format      # a date shows as the dates above it do
                elif hasattr(value, "strftime") and plain:
                    cell.number_format = "yyyy-mm-dd" if (value.hour, value.minute, value.second) == (0, 0, 0) else "yyyy-mm-dd hh:mm"
        for table in tables:      # a table that ended on the last row takes the new rows in, as it does when typed under in Excel
            grown = openpyxl.worksheet.cell_range.CellRange(table.ref)
            if max((len(row) for row in append_rows), default=0) <= grown.max_col:
                grown.max_row = last + len(append_rows)
                table.ref = grown.coord
                if table.autoFilter is not None and table.autoFilter.ref:
                    table.autoFilter.ref = grown.coord
        if not exists and append_rows:
            # A new workbook is handed over the way a person would leave it: a bold header that stays in view, columns wide enough to read.
            for cell in ws[1]:
                cell.font = openpyxl.styles.Font(bold=True)
            ws.freeze_panes = "A2"
            for column in range(1, max(len(row) for row in append_rows) + 1):
                longest = max((len(show(writes[(n, column)][0])) for n in range(1, len(append_rows) + 1) if (n, column) in writes), default=0)
                ws.column_dimensions[openpyxl.utils.get_column_letter(column)].width = min(max(longest + 2, 9), 60)
        rows_added, cells_changed = len(append_rows), len(olds)
        as_text = sum(isinstance(value, str) and value.startswith("=") and not is_formula for value, is_formula, _ in writes.values())

        charted = toolset.files._xl_add_chart(openpyxl, ws, drawn) if drawn else ""

        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        try:
            toolset.textio._swap_in(buf.getvalue(), target)
        except PermissionError:
            return (f"Error: '{target}' could not be saved because it is open in Excel or marked read-only. Nothing was changed. "
                    "Ask the user to close it there, then try again.")

        core.term.console.print(
            f"[bold green]✓ Excel updated ({rows_added} rows appended, {cells_changed} cells set"
            f"{', 1 chart added' if charted else ''}): {escape(target)}[/bold green]\n"
        )
        placed = "" if not rows_added else f" as row {last + 1}" if rows_added == 1 else f" as rows {last + 1} to {last + rows_added}"
        return (
            f"Success: Workbook '{target}' (sheet '{ws.title}'{', a new sheet' if made_sheet else ''}) updated "
            f"({rows_added} rows appended{placed}, {cells_changed} cells updated{'; chart added: ' + charted if charted else ''})."
            + (f" {as_text} value{'s' if as_text != 1 else ''} starting with '=' {'were' if as_text != 1 else 'was'} stored as text, "
               "not as a formula. If the user asked for formulas, set those cells with cell_updates and name them in formulas."
               if as_text else "")
            + "".join(" " + line for line in toolset.tracker._xl_dropped(risk))
        )
    except toolset.files.ToolUnavailable as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error updating Excel file '{path}': {e}"
