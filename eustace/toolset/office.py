"""Word and Excel: write_docx, fill_docx_template, update_excel."""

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

toolset.registry.OWN_SHAPES.add("update_excel.chart")   # read by toolset.files._office_chart, as loosely as the chart tool reads its own
@toolset.registry.tool(
    "Updating Excel workbook",
    path="Path to the .xlsx file (created automatically if it does not exist).",
    sheet_name="Optional target worksheet name (defaults to active sheet, or creates sheet if missing).",
    append_rows="Optional list of rows (each row is a list of cell values) to append to the bottom of the sheet.",
    cell_updates="Optional dictionary mapping cell coordinates (like 'A1', 'C5') to new values.",
    formulas={"type": "array", "items": {"type": "string"},
              "description": "Only when the user asks for a formula: the coordinates in cell_updates whose values are Excel "
                             "formulas (each starts with '='). Text in every other cell stays text, also when it starts with '='."},
    chart={**toolset.files._CHART_PARAM, "description": "Optional chart to add: one of Excel's own charts is placed on the sheet, clear of its rows, "
                                          "and its numbers are written on a sheet of their own named Chart data. " + toolset.files._CHART_PARAM["description"][9:]},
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
    specific cell coordinates (e.g. {'B4': 'Complete', 'C4': 100}), and/or adding a chart. For a table with a
    banner, a footer or anything else below it, such as a project tracker, use insert_tracker_row and
    update_tracker_row instead."""
    try:
        openpyxl = toolset.files._need("openpyxl", "Excel support")
        target, err = security.paths._guard_write(path, ext=(".xlsx", ".xlsm"))
        if err:
            return err

        # Text is stored as text. A formula is one only where the call says so, cell by cell, and those cells lead
        # the approval: a value that merely starts with "=" (copied from an email, say) never becomes a live one.
        cell_updates = {str(ref).strip().upper(): val for ref, val in (cell_updates or {}).items()}
        formula_cells = list(dict.fromkeys(str(ref).strip().upper() for ref in formulas or []))
        wrong = [ref for ref in formula_cells if not str(cell_updates.get(ref, "")).startswith("=") or not isinstance(cell_updates[ref], str)]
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
        chart_sheet, numbers_sheet, numbers_note = sheet_name or "Sheet", toolset.files.XL_CHART_DATA, ", which is new"
        if exists and (append_rows or drawn):
            peek = openpyxl.load_workbook(target)
            last_sheet = peek[sheet_name] if sheet_name in peek.sheetnames else None if sheet_name else peek.active
            rows = toolset.tracker._xl_rows(last_sheet) if last_sheet is not None else {}
            # Appending puts rows after the last row that holds anything, which on a tracker is the CUI footer.
            # A chart alone writes nothing on the sheet, so it is welcome beside such a table.
            if append_rows and rows and toolset.tracker._xl_is_banner(rows[max(rows)]):
                return (f"Error: the sheet ends with a banner row (row {max(rows)}: {toolset.tracker._xl_text(next(iter(rows[max(rows)].values())))}), and "
                        "appended rows would land below it. Use insert_tracker_row, which adds rows to the table above the "
                        "banner. No changes were made.")
            if drawn:   # what is approved names the sheets the chart and its numbers really go on
                chart_sheet = last_sheet.title if last_sheet is not None else sheet_name
                numbers_sheet, found = toolset.files._xl_chart_data_sheet(peek, create=False)
                numbers_note = ", which is new" if found is None else ", under the numbers of the charts already there" if toolset.tracker._xl_rows(found) else ""
            peek.close()
        preview = [f"Workbook: {target} ({'existing' if exists else 'new file'})"]
        if exists:
            preview.append(
                "Note:     the whole workbook is rewritten. Content the library does not model (shapes, form "
                "controls, some formatting) can be lost; keep a copy of anything important."
            )
        if sheet_name:
            preview.append(f"Sheet:    {sheet_name}")
        if append_rows:
            preview.append(f"\nRows to append ({len(append_rows)}):")
            for r in append_rows[:15]:
                preview.append("  + | " + " | ".join(str(c) for c in r) + " |")
            if len(append_rows) > 15:
                preview.append(f"  ... (+{len(append_rows) - 15} more rows)")
        if formula_cells:
            preview.append(f"\nFormulas, which Excel works out when the workbook opens ({len(formula_cells)}):")
            preview += [f"  {ref} := {cell_updates[ref]}" for ref in formula_cells[:25]]
            if len(formula_cells) > 25:
                preview.append(f"  ... (+{len(formula_cells) - 25} more formulas)")
        cell_items = [(ref, val) for ref, val in cell_updates.items() if ref not in formula_cells]
        if cell_items:
            preview.append(f"\nCell updates ({len(cell_items)}):")
            for cell_ref, val in cell_items[:25]:
                preview.append(f"  {cell_ref} := {val}")
            if len(cell_items) > 25:
                preview.append(f"  ... (+{len(cell_items) - 25} more cells)")
        if drawn:
            preview.append(f"\nChart to add: {drawn['type']}, \"{drawn['title']}\", on the sheet \"{chart_sheet}\", clear of its rows."
                           + ("" if chart_sheet.lower() == numbers_sheet.lower() else " No cell of that sheet changes for it."))
            preview.append(f"Its numbers go on the sheet \"{numbers_sheet}\"" + numbers_note + ":")
            rows = toolset.files._chart_table(drawn)
            plain = lambda c: "" if c is None else str(int(c)) if isinstance(c, float) and c.is_integer() else str(c)   # 9, not 9.0: as the sheet shows it
            preview += ["  | " + " | ".join(plain(c) for c in row) + " |" for row in rows[:15]]
            if len(rows) > 15:
                preview.append(f"  ... (+{len(rows) - 15} more rows)")

        err = security.paths._approve_and_recheck(
            target, f"Update Excel workbook: {target}",
            detail="[cyan]" + escape(security.paths._visible_controls("\n".join(preview))) + "[/cyan]",
            careful="it sets formulas, which Excel works out when the workbook opens" if formula_cells else "",
        )
        if err:
            return err

        if exists:
            # Without keep_vba the macro project is dropped and the file is saved as a plain workbook under an
            # .xlsm name, which Excel then refuses to open.
            wb = openpyxl.load_workbook(target, keep_vba=is_macro)
            if sheet_name:
                ws = wb[sheet_name] if sheet_name in wb.sheetnames else wb.create_sheet(title=sheet_name)
            else:
                ws = wb.active
        else:
            wb = openpyxl.Workbook()
            ws = wb.active
            if sheet_name:
                ws.title = sheet_name

        rows_added = 0
        if append_rows:
            for row in append_rows:
                ws.append(list(row))
                for column, value in enumerate(row, start=1):
                    if isinstance(value, str):
                        toolset.tracker._xl_set(ws.cell(row=ws.max_row, column=column), value)
                rows_added += 1

        cells_changed = 0
        for cell_ref, val in cell_updates.items():
            if cell_ref in formula_cells:
                ws[cell_ref] = val
            else:
                toolset.tracker._xl_set(ws[cell_ref], val)
            cells_changed += 1
        as_text = sum(isinstance(v, str) and v.startswith("=") for r in append_rows or [] for v in r) \
            + sum(isinstance(v, str) and v.startswith("=") and ref not in formula_cells for ref, v in cell_updates.items())

        charted = toolset.files._xl_add_chart(openpyxl, ws, drawn) if drawn else ""

        os.makedirs(os.path.dirname(target), exist_ok=True)
        wb.save(target)
        wb.close()
        security.paths._mark_of_the_web(target)

        core.term.console.print(
            f"[bold green]✓ Excel updated ({rows_added} rows appended, {cells_changed} cells set"
            f"{', 1 chart added' if charted else ''}): {escape(target)}[/bold green]\n"
        )
        return (
            f"Success: Workbook '{target}' (sheet '{ws.title}') updated "
            f"({rows_added} rows appended, {cells_changed} cells updated{'; chart added: ' + charted if charted else ''})."
            + (" The chart lies under the sheet's rows because the sheet is too wide to show it beside them, so rows appended later run behind it; "
               "sheet_name gives a chart a sheet of its own." if charted.endswith("under the sheet's rows") else "")
            + (f" {as_text} value{'s' if as_text != 1 else ''} starting with '=' {'were' if as_text != 1 else 'was'} stored as text, "
               "not as a formula. If the user asked for formulas, set those cells with cell_updates and name them in formulas."
               if as_text else "")
        )
    except Exception as e:
        return f"Error updating Excel file '{path}': {e}"
