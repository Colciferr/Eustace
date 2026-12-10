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


@toolset.registry.tool(
    "Filling Word template",
    template_path="Path to the existing .docx template file.",
    output_path="Path where the filled .docx file should be saved.",
    replacements="Key-value dictionary mapping exact placeholder strings to their replacement text.",
)
def fill_docx_template(template_path: str, output_path: str, replacements: dict) -> str:
    """Fill placeholders (such as '{{DATE}}', '{{SUBJECT}}', '[NAME]') inside an existing Word (.docx) template
    (preserving headers, footers, tables, and formatting) and save to a new .docx file."""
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
        count = 0

        def _replace_in_paragraphs(paragraphs):
            nonlocal count
            for p in paragraphs:
                for key, val in replacements.items():
                    if key in p.text:
                        count += p.text.count(key)
                        # Try run-level replacement first to preserve styling; fallback to paragraph text
                        replaced_in_run = False
                        for run in p.runs:
                            if key in run.text:
                                run.text = run.text.replace(key, str(val))
                                replaced_in_run = True
                        if not replaced_in_run:
                            p.text = p.text.replace(key, str(val))

        _replace_in_paragraphs(doc.paragraphs)
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    _replace_in_paragraphs(cell.paragraphs)
        for section in doc.sections:
            _replace_in_paragraphs(section.header.paragraphs)
            _replace_in_paragraphs(section.footer.paragraphs)

        os.makedirs(os.path.dirname(dst), exist_ok=True)
        doc.save(dst)
        security.paths._mark_of_the_web(dst)
        core.term.console.print(f"[bold green]✓ Template filled ({count} replacements): {escape(dst)}[/bold green]\n")
        return f"Success: Saved filled document to {dst} ({count} replacements made)."
    except Exception as e:
        return f"Error filling Word template: {e}"

@toolset.registry.tool(
    "Updating Excel workbook",
    path="Path to the .xlsx file (created automatically if it does not exist).",
    sheet_name="Optional target worksheet name (defaults to active sheet, or creates sheet if missing).",
    append_rows="Optional list of rows (each row is a list of cell values) to append to the bottom of the sheet.",
    cell_updates="Optional dictionary mapping cell coordinates (like 'A1', 'C5') to new values.",
    chart={**toolset.files._CHART_PARAM, "description": "Optional chart to add: its numbers are written under the sheet's rows and one of "
                                          "Excel's own charts is placed beside them. " + toolset.files._CHART_PARAM["description"][9:]},
)
def update_excel(
    path: str,
    sheet_name: str = "",
    append_rows: list[list[str]] | None = None,
    cell_updates: dict | None = None,
    chart: dict | None = None,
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
        if exists and (append_rows or drawn):
            # Appending puts rows after the last row that holds anything, which on a tracker is the CUI footer.
            peek = openpyxl.load_workbook(target)
            last_sheet = peek[sheet_name] if sheet_name in peek.sheetnames else None if sheet_name else peek.active
            rows = toolset.tracker._xl_rows(last_sheet) if last_sheet is not None else {}
            if rows and toolset.tracker._xl_is_banner(rows[max(rows)]):
                return (f"Error: the sheet ends with a banner row (row {max(rows)}: {toolset.tracker._xl_text(next(iter(rows[max(rows)].values())))}), and "
                        "appended rows would land below it. Use insert_tracker_row, which adds rows to the table above the "
                        "banner" + (", and put the chart on a sheet of its own with sheet_name" if drawn else "") + ". No changes were made.")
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
        if cell_updates:
            cell_items = list(cell_updates.items())
            preview.append(f"\nCell updates ({len(cell_items)}):")
            for cell_ref, val in cell_items[:25]:
                preview.append(f"  {cell_ref} := {val}")
            if len(cell_items) > 25:
                preview.append(f"  ... (+{len(cell_items) - 25} more cells)")
        if drawn:
            preview.append(f"\nChart to add: {drawn['type']}, \"{drawn['title']}\", with its numbers under the sheet's rows:")
            preview += ["  | " + " | ".join("" if c is None else str(c) for c in row) + " |" for row in toolset.files._chart_table(drawn)[:15]]

        err = security.paths._approve_and_recheck(
            target, f"Update Excel workbook: {target}",
            detail="[cyan]" + escape(security.paths._visible_controls("\n".join(preview))) + "[/cyan]",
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
                rows_added += 1

        cells_changed = 0
        if cell_updates:
            for cell_ref, val in cell_updates.items():
                ws[cell_ref.upper()] = val
                cells_changed += 1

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
        )
    except Exception as e:
        return f"Error updating Excel file '{path}': {e}"
