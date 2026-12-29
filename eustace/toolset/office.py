"""Word and Excel: write_docx, fill_docx_template, update_excel."""

import copy
import io
import os
import re
from rich.markup import escape

import eustace.toolset.desktop  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, security, toolset

# =====================================================================
# OFFICE DOCUMENT GENERATION AND EDITING (.docx, .xlsx)
# =====================================================================

_MD_INLINE_RE = re.compile(
    r"\\(?P<escaped>[\\`*_{}\[\]()#+\-.!|~>])"
    r"|`(?P<code>[^`\n]+)`"
    r"|\[(?P<label>[^\]\n]+)\]\((?P<url>(?:https?://|mailto:)[^\s)]+)\)"
    r"|\*\*\*(?P<both>\S(?:.*?\S)?)\*\*\*"
    r"|\*\*(?P<bold>\S(?:.*?\S)?)\*\*|__(?P<bold2>\S(?:.*?\S)?)__(?!\w)"
    r"|~~(?P<strike>\S(?:.*?\S)?)~~"
    r"|(?<![\w*])\*(?P<italic>[^\s*](?:[^*\n]*?[^\s*])?)\*(?![\w*])|(?<![\w_])_(?P<italic2>[^\s_](?:[^_\n]*?[^\s_])?)_(?![\w_])")
_MD_HEADING_RE = re.compile(r"(#{1,6})\s+(.*?)\s*#*$")
_MD_ITEM_RE = re.compile(r"(?P<indent>\s*)(?:(?P<bullet>[-*+])|(?P<number>\d{1,9})[.)])\s+(?P<text>.*)")
_MD_RULE_RE = re.compile(r"(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,}")
_MD_TABLE_RULE_RE = re.compile(r":?-{1,}:?")
_DOCX_CODE_FONT = "Consolas"
_DOCX_LINK_BLUE = "0563C1"


def _docx_link(paragraph, text: str, url: str, look: dict) -> None:
    """A link a reader can click, in Word's own blue and underlined."""
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.shared import RGBColor
    link = paragraph._p.makeelement(_W + "hyperlink")
    link.set("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id",
             paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
    run = paragraph.add_run(text)
    for name, on in look.items():
        setattr(run.font, name, on)
    run.font.underline, run.font.color.rgb = True, RGBColor.from_string(_DOCX_LINK_BLUE)
    paragraph._p.remove(run._r)
    link.append(run._r)
    paragraph._p.append(link)


def _add_formatted_runs(paragraph, text: str, look: dict | None = None, base=None):
    """Writes a line of Markdown into a Word paragraph: **bold**, *italic*, ***both***, `code`, ~~struck~~ and
    [links](https://...). A mark that is never closed, or stands alone, stays as typed. base is the run formatting
    (a w:rPr) every new run starts from: the look of the text it replaces or stands beside."""
    look = look or {}

    def plain(piece: str, **more) -> None:
        if piece:
            run = paragraph.add_run(piece)
            if base is not None:
                run._r.insert(0, copy.deepcopy(base))
            for name, on in {**look, **more}.items():
                setattr(run.font, name, on)

    at = 0
    for m in _MD_INLINE_RE.finditer(text):
        plain(text[at:m.start()])
        at = m.end()
        kind = m.lastgroup if m.lastgroup != "url" else "label"
        if kind == "escaped":
            plain(m.group("escaped"))
        elif kind == "code":
            plain(m.group("code"), name=_DOCX_CODE_FONT)
        elif kind == "label":
            _docx_link(paragraph, m.group("label"), m.group("url"), look)
        elif kind == "both":
            _add_formatted_runs(paragraph, m.group("both"), {**look, "bold": True, "italic": True}, base)
        elif kind in ("bold", "bold2"):
            _add_formatted_runs(paragraph, m.group(kind), {**look, "bold": True}, base)
        elif kind == "strike":
            _add_formatted_runs(paragraph, m.group("strike"), {**look, "strike": True}, base)
        else:
            _add_formatted_runs(paragraph, m.group(kind), {**look, "italic": True}, base)
    plain(text[at:])


def _docx_fresh_list(doc, style_name: str):
    """A numbering of its own for one numbered list, so that it starts at 1. Without it every numbered list in the
    document counts on from the one before. None when the style has no numbering to copy."""
    try:
        style_num = doc.styles[style_name].element.find(f"{_W}pPr/{_W}numPr/{_W}numId")
        numbering = doc.part.numbering_part.numbering_definitions._numbering
        abstract = numbering.num_having_numId(int(style_num.get(_W + "val"))).abstractNumId.val
        num = numbering.add_num(abstract)
        num.add_lvlOverride(ilvl=0).add_startOverride(1)
        return num.numId
    except Exception:
        return None


def _docx_rule(paragraph) -> None:
    """A line across the page: a paragraph with nothing in it but a border below."""
    pPr = paragraph._p.get_or_add_pPr()
    borders = pPr.makeelement(_W + "pBdr")
    bottom = borders.makeelement(_W + "bottom")
    for name, value in (("val", "single"), ("sz", "6"), ("space", "1"), ("color", "auto")):
        bottom.set(_W + name, value)
    borders.append(bottom)
    pPr.append(borders)


def _docx_from_markdown(doc, content: str) -> None:
    """Writes Markdown into an open document: headings, lists (nested, numbered lists each from 1), tables, quotes,
    code blocks, rules and inline formatting."""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt
    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    numbers: dict = {}      # level -> the numbering of the numbered list now open at that level
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        item = _MD_ITEM_RE.fullmatch(line) if not _MD_RULE_RE.fullmatch(stripped) else None
        if item is None:
            numbers.clear()                 # anything but a list item ends the lists

        if stripped.startswith("```") or stripped.startswith("~~~"):
            fence, block = stripped[:3], []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(fence):
                block.append(lines[i].rstrip("\n"))
                i += 1
            i += 1
            paragraph = doc.add_paragraph()
            for n, text in enumerate(block):
                run = paragraph.add_run(text)
                run.font.name, run.font.size = _DOCX_CODE_FONT, Pt(9.5)
                if n < len(block) - 1:
                    run.add_break()
            continue

        cells_of = lambda text: [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", text.strip()[1:-1])]   # noqa: E731
        if stripped.startswith("|") and stripped.endswith("|") and len(stripped) > 1:
            rows, align = [], []
            while i < len(lines) and (row := lines[i].strip()).startswith("|") and row.endswith("|") and len(row) > 1:
                cells = cells_of(row)
                if rows and not align and len(rows) == 1 and all(_MD_TABLE_RULE_RE.fullmatch(c) for c in cells if c) and any(cells):
                    align = [("center" if c.startswith(":") and c.endswith(":") else "right" if c.endswith(":") else "") for c in cells]
                elif not (all(_MD_TABLE_RULE_RE.fullmatch(c) for c in cells if c) and any(cells)):
                    rows.append(cells)
                i += 1
            if rows:
                table = doc.add_table(rows=len(rows), cols=max(len(r) for r in rows))
                table.style = "Table Grid"
                for r, row in enumerate(rows):
                    for c, value in enumerate(row):
                        paragraph = table.cell(r, c).paragraphs[0]
                        _add_formatted_runs(paragraph, value, {"bold": True} if r == 0 and len(rows) > 1 else None)
                        if c < len(align) and align[c]:
                            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER if align[c] == "center" else WD_ALIGN_PARAGRAPH.RIGHT
                if len(rows) > 1:           # the header row repeats when the table runs over a page
                    trPr = table.rows[0]._tr.get_or_add_trPr()
                    trPr.append(trPr.makeelement(_W + "tblHeader"))
                doc.add_paragraph()         # two tables in a row would otherwise run together into one
            continue

        heading = _MD_HEADING_RE.fullmatch(stripped)
        if heading:
            _add_formatted_runs(doc.add_heading("", level=len(heading.group(1))), heading.group(2))
        elif _MD_RULE_RE.fullmatch(stripped):
            _docx_rule(doc.add_paragraph())
        elif item:
            level = min(len(item.group("indent").replace("\t", "    ")) // 2, 2)
            for deeper in [k for k in numbers if k > level]:
                del numbers[deeper]         # a list inside an item starts over under the next item
            style = ("List Number" if item.group("number") else "List Bullet") + ("" if level == 0 else f" {level + 1}")
            paragraph = doc.add_paragraph(style=style)
            if item.group("number"):
                if level not in numbers:
                    numbers[level] = _docx_fresh_list(doc, style)
                if numbers[level] is not None:
                    numPr = paragraph._p.get_or_add_pPr().get_or_add_numPr()
                    numPr.get_or_add_ilvl().val, numPr.get_or_add_numId().val = 0, numbers[level]
            else:
                numbers.pop(level, None)
            _add_formatted_runs(paragraph, item.group("text").strip())
        elif stripped.startswith(">"):
            _add_formatted_runs(doc.add_paragraph(style="Quote"), stripped.lstrip("> ").strip())
        else:
            # Lines that follow one another are one paragraph, as in Markdown; two spaces or a backslash at the end
            # of a line is a line break inside it.
            paragraph = doc.add_paragraph()
            while True:
                hard = lines[i].endswith("  ") or stripped.endswith("\\")
                _add_formatted_runs(paragraph, stripped.rstrip("\\").rstrip() if hard else stripped)
                following = lines[i + 1].strip() if i + 1 < len(lines) else ""
                if (not following or following.startswith(("#", "|", ">", "```", "~~~")) or _MD_ITEM_RE.fullmatch(lines[i + 1])
                        or _MD_RULE_RE.fullmatch(following)):
                    break
                paragraph.add_run().add_break() if hard else paragraph.add_run(" ")
                i += 1
                stripped = lines[i].strip()
        i += 1


@toolset.registry.tool(
    "Creating Word document",
    path="Output path for the .docx file.",
    title="Optional document title heading at the top of the page.",
    content="Markdown-formatted body content to render into the Word document.",
)
def write_docx(path: str, content: str, title: str = "") -> str:
    """Create a Microsoft Word (.docx) document from Markdown-formatted text (to change part of an existing
    document, use edit_docx). Supports # to ######
    headings, bullet and numbered lists (nested by indenting two spaces; each numbered list starts at 1),
    **bold**, *italic*, `code`, ~~struck~~, [links](https://...), > quotes, ``` code blocks, --- rules and Markdown
    tables (| col | col |). Overwriting replaces the whole document: nothing of the old one is kept."""
    try:
        Document = toolset.files._need("docx", "Word support").Document  # before any prompt: do not ask for what cannot be done
        target, err = security.paths._guard_write(path, ext=(".docx",))
        if err:
            return err
        content, title = str(content or ""), str(title or "")

        action = f"Overwrite Word document: {target}" if os.path.exists(target) else f"Create Word document: {target}"
        detail = ""
        if os.path.isfile(target):
            # What is there now goes away whole, with its formatting: the user is told what that is.
            try:
                old = toolset.files._open_docx(target)
                held = [p.text.strip() for p in old.paragraphs if p.text.strip()]
                detail = (f"Replaces the whole document that is there now ({len(held)} paragraph{'' if len(held) == 1 else 's'}"
                          + (f", {len(old.tables)} table{'' if len(old.tables) == 1 else 's'}" if old.tables else "")
                          + (f"; it begins: {held[0][:80]}" if held else "") + "). Its text and formatting are not kept.")
            except Exception:
                detail = "Replaces the file that is there now, which is not a readable Word document."
        # The approved preview must contain every model-controlled element that will be written, title included.
        preview_body = f"# {title.strip()}\n\n{content}" if title.strip() else content
        preview_diff = security.paths.build_unified_diff("", preview_body, target)
        err = security.paths._approve_and_recheck(target, action, detail="[yellow]" + escape(detail) + "[/yellow]" if detail else "", diff=preview_diff)
        if err:
            return err

        doc = Document()
        if title.strip():
            doc.add_heading(title.strip(), 0)
        _docx_from_markdown(doc, content)

        data = io.BytesIO()
        doc.save(data)
        try:
            toolset.textio._swap_in(data.getvalue(), target)
        except PermissionError:
            return _DOCX_LOCKED.format(path=target)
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


def _docx_fill_tree(root, pattern, values: list, counts: dict) -> bool:
    """Replaces every placeholder under root (body, tables inside tables, text boxes, content controls, links).
    pattern has one group per entry of values, named k0, k1 and so on; values holds (key, text) for each. counts
    gets one for each placeholder replaced, under its key. True when anything changed."""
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
                key, text = values[int(m.lastgroup[1:])]
                out[owner[m.start()]].append(text)
                at = m.end()
                if counted:
                    counts[key] = counts.get(key, 0) + 1
            for k in range(at, len(full)):
                out[owner[k]].append(full[k])
            controls = {id(sdt): sdt for node in atoms for sdt in node.iterancestors(_W + "sdt")}
            for node, old, new in zip(atoms, texts, out):
                if "".join(new) != old:
                    _docx_set_text(node, "".join(new))
            for sdt in controls.values():
                _docx_control_filled(sdt)
    return changed


_W14 = "{http://schemas.microsoft.com/office/word/2010/wordml}"
_DOCX_PLAIN_KEY = re.compile(r"\w[\w ]*")      # a key with no brackets or other marks around it: an ordinary word
_DOCX_YES = {"true", "yes", "y", "x", "checked", "1", "on"}
_DOCX_NO = {"false", "no", "n", "", "unchecked", "0", "off"}
_DOCX_LOCKED = ("Error: '{path}' could not be saved because it is open in Word or marked read-only. Nothing was changed. "
                "Ask the user to close it in Word, then try again.")


def _docx_control_filled(sdt) -> None:
    """A content control that now holds real text stops being marked as showing its prompt. Left marked, Word shows
    the text in the grey prompt style and clears all of it at the first keystroke."""
    pr = sdt.find(_W + "sdtPr")
    if pr is not None:
        for mark in pr.findall(_W + "showingPlcHdr"):
            pr.remove(mark)
    content = sdt.find(_W + "sdtContent")
    for style in ([] if content is None else list(content.iter(_W + "rStyle"))):
        if style.get(_W + "val") == "PlaceholderText" and next(style.iterancestors(_W + "sdt")) is sdt:
            style.getparent().remove(style)


def _docx_controls(root) -> dict:
    """{name as compared: [content controls]} for the controls under root that have a name and take text."""
    found: dict = {}
    for sdt in root.iter(_W + "sdt"):
        if next(sdt.iterancestors(_MC_FALLBACK), None) is not None:
            continue
        name, kind = toolset.files._docx_control(sdt)
        if name and kind not in ("other", "picture"):
            found.setdefault(name.casefold(), []).append(sdt)
    return found


def _docx_form_fields(root) -> dict:
    """{name as compared: [the mark each old-style form field of that name begins with]}."""
    found: dict = {}
    for begin in root.iter(_W + "fldChar"):
        if begin.find(_W + "ffData") is not None and next(begin.iterancestors(_MC_FALLBACK), None) is None:
            name = toolset.files._docx_form_field(begin)[0]
            if name:
                found.setdefault(name.casefold(), []).append(begin)
    return found


def _docx_fill_form_field(begin, value: str) -> str | None:
    """Puts a value into an old-style form field (a text box, a checkbox or a dropdown of a protected form).
    Returns what is wrong with the value for this field, or None."""
    name, kind, held = toolset.files._docx_form_field(begin)
    data = begin.find(_W + "ffData")
    if kind == "checkbox":
        if value.strip().casefold() not in _DOCX_YES | _DOCX_NO:
            return f"the field '{name}' is a checkbox: give it 'yes' or 'no', not {value!r}"
        box = data.find(_W + "checkBox")
        mark = box.find(_W + "checked")
        if mark is None:
            mark = box.makeelement(_W + "checked")
            box.append(mark)
        mark.set(_W + "val", "1" if value.strip().casefold() in _DOCX_YES else "0")
        return None
    if kind == "dropdown":
        at = next((i for i, choice in enumerate(held[1]) if choice.strip().casefold() == value.strip().casefold()), None)
        if at is None:
            return f"the field '{name}' is a dropdown and {value!r} is not one of its choices ({' / '.join(held[1][:30])})"
        picks = data.find(_W + "ddList")
        result = picks.find(_W + "result")
        if result is None:
            result = picks.makeelement(_W + "result")
            picks.insert(0, result)
        result.set(_W + "val", str(at))
        return None
    # A text field: the runs between the field's 'separate' and 'end' marks are what it shows.
    runs, state, end = [], "code", None
    for run in begin.getparent().itersiblings(_W + "r"):
        mark = run.find(_W + "fldChar")
        if mark is not None and mark.get(_W + "fldCharType") == "separate":
            state = "shown"
        elif mark is not None and mark.get(_W + "fldCharType") == "end":
            end = run
            break
        elif state == "shown":
            runs.append(run)
    if end is None or state != "shown":
        return f"the field '{name}' is laid out in a way that cannot be filled safely"
    if runs:
        run = runs[0]
        for other in runs[1:]:
            other.getparent().remove(other)
        for child in list(run):
            if child.tag != _W + "rPr":
                run.remove(child)
    else:
        run = end.makeelement(_W + "r")
        end.addprevious(run)
    text = run.makeelement(_W + "t")
    run.append(text)
    _docx_set_text(text, value or "\u2002" * 5)          # an empty text field shows five en spaces, as Word leaves it
    return None


def _docx_fill_control(sdt, value: str) -> str | None:
    """Puts a value into a content control the way typing or picking it in Word does. Returns what is wrong with
    the value for this control, or None."""
    name, kind = toolset.files._docx_control(sdt)
    pr, content = sdt.find(_W + "sdtPr"), sdt.find(_W + "sdtContent")
    if content is None:
        return f"the field '{name}' has no place for text"
    if kind == "checkbox":
        box = pr.find(_W14 + "checkbox")
        if value.strip().casefold() not in _DOCX_YES | _DOCX_NO:
            return f"the field '{name}' is a checkbox: give it 'yes' or 'no', not {value!r}"
        on = value.strip().casefold() in _DOCX_YES
        mark = box.find(_W14 + "checked")
        if mark is None:
            mark = box.makeelement(_W14 + "checked")
            box.insert(0, mark)
        mark.set(_W14 + "val", "1" if on else "0")
        state = box.find(_W14 + ("checkedState" if on else "uncheckedState"))
        code = state.get(_W14 + "val") if state is not None else None
        value = chr(int(code, 16)) if code else ("\u2612" if on else "\u2610")
    elif kind == "dropdown":
        items = list(pr.iter(_W + "listItem"))
        match = next((i for i in items if value.strip().casefold() in ((i.get(_W + "displayText") or "").strip().casefold(),
                                                                       (i.get(_W + "value") or "").strip().casefold())), None)
        if match is not None:
            value = match.get(_W + "displayText") or match.get(_W + "value") or value
        elif pr.find(_W + "dropDownList") is not None and value.strip():
            choices = " / ".join(i.get(_W + "displayText") or i.get(_W + "value") or "" for i in items[:30])
            return f"the field '{name}' is a dropdown and {value!r} is not one of its choices ({choices})"
    elif kind == "date":
        day = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", value.strip())
        date = pr.find(_W + "date")
        if day:
            date.set(_W + "fullDate", f"{day.group()}T00:00:00Z")
        else:
            date.attrib.pop(_W + "fullDate", None)       # the date behind the text is no longer known

    runs = [r for r in content.iter(_W + "r") if next(r.iterancestors(_W + "sdt")) is sdt and next(r.iterancestors(_MC_FALLBACK), None) is None]
    if runs:
        run = runs[0]
        for other in runs[1:]:
            other.getparent().remove(other)
        for child in list(run):
            if child.tag != _W + "rPr":
                run.remove(child)
    else:
        home = content.find(".//" + _W + "p")
        home = content if home is None else home
        run = home.makeelement(_W + "r")
        look = pr.find(_W + "rPr") if pr is not None else None
        if look is not None:
            run.append(copy.deepcopy(look))
        home.append(run)
    first = run.getparent() if run.getparent().tag == _W + "p" else None
    for paragraph in [p for p in content.iterchildren(_W + "p") if p is not first and first is not None]:
        content.remove(paragraph)                        # the prompt's other paragraphs
    text = run.makeelement(_W + "t")
    run.append(text)
    _docx_set_text(text, value) if value else run.remove(text)
    _docx_control_filled(sdt)
    return None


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


def _fill_docx(doc, replacements: dict, fields: dict | None = None, problems: list | None = None) -> tuple[dict, list[str]]:
    """Fills the open document. Returns how often each placeholder was replaced, and text that still looks like a
    placeholder afterwards (with where it is, when not in the body). A key that is the name of a content control
    fills that control and nothing else; fields gets {key: how many controls}. A key that is an ordinary word
    ('Name') is replaced only where it stands as a whole word. problems gets what could not be filled as asked."""
    from lxml import etree
    values = {}
    for key, val in (replacements or {}).items():
        if isinstance(key, str) and key:
            text = "" if val is None else str(val).replace("\r\n", "\n").replace("\r", "\n")
            values[key] = _XML_FORBIDDEN.sub("", text)
    counts, left = {}, []
    stories = list(_docx_stories(doc))
    named = set()
    for name, part, root in stories:
        controls, old_fields, touched = _docx_controls(root), _docx_form_fields(root), False
        for key, value in values.items():
            wanted = key.strip().casefold()
            for field, put in [(c, _docx_fill_control) for c in controls.get(wanted, [])] + [(f, _docx_fill_form_field) for f in old_fields.get(wanted, [])]:
                named.add(key)
                problem = put(field, value)
                if problem is None:
                    counts[key], touched = counts.get(key, 0) + 1, True
                    if fields is not None:
                        fields[key] = fields.get(key, 0) + 1
                elif problems is not None and problem not in problems:
                    problems.append(problem)
        if touched and not hasattr(part, "element"):
            part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    # A key with no marks around it. 'Name' the field is not 'Name' the word. Where the template writes the blank
    # with marks ({{ Name }}, «Name», [NAME]), those are what the key means. A single everyday word that is neither
    # is part of the template's wording, and replacing it would rewrite sentences: it is refused. What is left
    # ('NOMINEE', 'ACCT_NO', 'Insert name here') is replaced where it stands as a whole word.
    written = "\n".join("".join(_docx_atom_text(a) for a in atoms) for _, _, root in stories
                        for paragraph in root.iter(_W + "p") for atoms in _docx_segments(paragraph))
    spelled = []
    for key in sorted(values, key=len, reverse=True):
        if not _DOCX_PLAIN_KEY.fullmatch(key):
            spelled.append((key, re.escape(key)))
            continue
        if key in named:
            continue
        inner = r"\s*" + re.escape(key.strip()) + r"\s*"
        marked = rf"(?i:\{{\{{{inner}\}}\}}|«{inner}»|<<{inner}>>|\[{inner}\]|\{{{inner}\}}|<{inner}>)"
        whole = rf"(?<!\w){re.escape(key)}(?!\w)"
        if re.search(marked, written):
            spelled.append((key, marked))
        elif key.isupper() or " " in key.strip() or re.search(r"[\d_]", key):
            spelled.append((key, whole))
        elif re.search(whole, written) and problems is not None:
            problems.append(f"'{key}' is not a blank or a field of this template: it is an ordinary word of its text, and replacing it would "
                            "rewrite the wording. Give each blank exactly as read_file shows it")
    # One pass, longest placeholder first: "[NAME]" never eats part of "[NAME] [RANK]", and a value that happens to
    # contain another placeholder is not filled a second time.
    pattern = re.compile("|".join(f"(?P<k{i}>{regex})" for i, (_, regex) in enumerate(spelled))) if spelled else None
    filling = [(key, values[key]) for key, _ in spelled]
    for name, part, root in stories:
        if pattern is not None and _docx_fill_tree(root, pattern, filling, counts) and not hasattr(part, "element"):
            part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        for text in _docx_left_placeholders(root):
            note = text if name == "the body" else f"{text} (in {name})"
            if note not in left:
                left.append(note)
    return counts, left


@toolset.registry.tool(
    "Filling Word template",
    template_path="Path to the existing Word template: .docx, .dotx, .docm or .dotm.",
    output_path="Path where the filled .docx file should be saved.",
    replacements="Key-value dictionary. Each key is a placeholder exactly as written in the template, or the name of a "
                 "form field as read_file shows it ([field \"Name\": ...]); each value is the text to put there.",
)
def fill_docx_template(template_path: str, output_path: str, replacements: dict) -> str:
    """Fill an existing Word template and save the result as a new .docx file. Fills placeholders (such as
    '{{DATE}}', '{{SUBJECT}}', '[NAME]') everywhere in the document (body, tables, headers, footers, footnotes,
    text boxes) and form fields by name (text, dropdown, date, checkbox: 'yes' or 'no'); all formatting is kept.
    The user sees where each value goes before anything is saved; the result names what was not found."""
    try:
        toolset.files._need("docx", "Word support")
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
        ext = os.path.splitext(src)[1].lower()
        if ext not in toolset.files.WORD_EXTENSIONS:
            return toolset.files._old_office_error(src, ext) or f"Error: '{template_path}' is not a Word file (.docx, .dotx, .docm or .dotm)."
        if not isinstance(replacements, dict) or not replacements:
            return "Error: 'replacements' must map at least one placeholder or field name to its text."
        if not security.paths._confirm_outside_workspace(src, "Use Word template"):
            return "Operation aborted: User did NOT approve using a template outside the working directory."

        # Filled in memory first: the user is asked about what will really be saved.
        try:
            doc = toolset.files._open_docx(src)
            before = toolset.files._DocxReader(toolset.files._open_docx(src)).read()
        except ValueError as e:
            return f"Error: '{template_path}': {e}."
        fields, problems = {}, []
        counts, left = _fill_docx(doc, replacements, fields, problems)
        if problems:
            return "Error: " + "; ".join(problems) + ". Nothing was saved."
        count = sum(counts.values())
        missing = [k for k in replacements if k not in counts]
        if not count:
            there = sorted(set(_LEFT_PLACEHOLDER.findall(before)) | {f'field "{n}"' for n in re.findall(r'\[field "([^"]+)":', before)})
            return ("Error: none of these are in the template, so nothing was saved: " + ", ".join(repr(k) for k in missing[:20]) + ". "
                    + ("The template has: " + ", ".join(there[:40]) + "." if there else "Read the template with read_file to see how its blanks are written."))
        data = io.BytesIO()
        doc.save(data)
        after = toolset.files._DocxReader(toolset.files._open_docx(data.getvalue())).read()

        summary_lines = [f"Template: {src}", f"Output:   {dst}" + (" (replaces the file that is there)" if os.path.exists(dst) else ""), "Replacements:"]
        for k, v in replacements.items():
            n = counts.get(k, 0)
            where = "NOT FOUND in the template: not filled" if not n else (
                f"form field{'s' if fields[k] != 1 else ''}" + (f" and {n - fields[k]} more place{'s' if n - fields[k] != 1 else ''}" if n > fields[k] else "")
                if k in fields else f"{n} place{'s' if n != 1 else ''}")
            summary_lines.append(f"  {k}  -->  {v}   ({where})")
        if left:
            summary_lines.append("Still looks like a blank afterwards: " + ", ".join(left[:20]) + (f" and {len(left) - 20} more" if len(left) > 20 else ""))
        if ext in (".docm", ".dotm"):
            summary_lines.append("The template's macros are not copied: the result is a plain .docx.")

        err = security.paths._approve_and_recheck(
            dst, f"Fill Word template -> {dst}",
            detail="[dim]" + escape(security.paths._visible_controls("\n".join(summary_lines))) + "[/dim]",
            diff=security.paths.build_unified_diff(before, after, dst),
        )
        if err:
            return err

        try:
            toolset.textio._swap_in(data.getvalue(), dst)
        except PermissionError:
            return _DOCX_LOCKED.format(path=dst)
        core.term.console.print(f"[bold green]✓ Template filled ({count} replacements): {escape(dst)}[/bold green]\n")
        said = f"Success: Saved filled document to {dst} ({count} replacements made)."
        if missing:
            said += " Not found in the template, so not filled: " + ", ".join(repr(k) for k in missing[:20]) + "."
        if left:
            said += (" Text in the saved document that still looks like a placeholder: " + ", ".join(left[:20])
                     + (f" and {len(left) - 20} more" if len(left) > 20 else "") + ".")
        return said
    except Exception as e:
        return f"Error filling Word template: {e}"

# ---- edit_docx: an existing document is changed where it stands, in its own look ----

_DOCX_OPS = {
    "replace_text": ({"find", "replace"}, {"all"}),
    "set_paragraph": ({"find", "text"}, set()),
    "insert_after": ({"find", "text"}, {"style"}),
    "insert_before": ({"find", "text"}, {"style"}),
    "delete_paragraph": ({"find"}, set()),
    "set_cell": ({"table", "row", "col", "text"}, set()),
    "add_row": ({"table", "values"}, {"after"}),
    "delete_row": ({"table", "row"}, set()),
}


def _docx_squeeze(text) -> str:
    return " ".join(str(text).split())


def _docx_paragraph_text(paragraph) -> str:
    """A paragraph's text as read_file shows it, for finding it: spacing does not count."""
    return _docx_squeeze("".join("".join(_docx_atom_text(a) for a in atoms) for atoms in _docx_segments(paragraph)))


def _docx_paragraphs(doc) -> list:
    """Every paragraph of the document a reader sees, in order: (the paragraph, the part it is in, where that is)."""
    found = []
    for name, part, root in _docx_stories(doc):
        if not hasattr(part, "element"):
            continue                    # footnotes and endnotes are kept as bytes: replace_text reaches them, the rest does not
        found += [(p, part, name) for p in root.iter(_W + "p") if next(p.iterancestors(_MC_FALLBACK), None) is None]
    return found


def _docx_find_paragraph(doc, find) -> tuple:
    """The one paragraph that contains `find`. ValueError says what to change when there is none or more than one."""
    wanted = _docx_squeeze(find)
    if not wanted:
        raise ValueError("'find' is empty: give some of the paragraph's text, as read_file shows it")
    every = [(p, part, name, _docx_paragraph_text(p)) for p, part, name in _docx_paragraphs(doc)]
    hits = [h for h in every if wanted in h[3]] or [h for h in every if wanted.casefold() in h[3].casefold()]
    exact = [h for h in hits if h[3] == wanted]
    if len(exact) == 1:
        hits = exact                    # the whole of one paragraph, though longer ones contain it too
    if not hits:
        raise ValueError(f"no paragraph contains {wanted[:80]!r}. Give text exactly as read_file shows it, without the '# ', '- ' or '1. ' in front")
    if len(hits) > 1:
        shown = "; ".join(repr(h[3][:60]) for h in hits[:4])
        raise ValueError(f"{len(hits)} paragraphs contain {wanted[:80]!r} ({shown}). Give more of the one you mean")
    return hits[0][:3]


def _docx_run_look(paragraph):
    """The run formatting of a paragraph's first text, which new text in it takes; None when it has none."""
    for run in paragraph.iter(_W + "r"):
        if run.find(_W + "t") is not None:
            look = run.find(_W + "rPr")
            if look is None:
                return None
            look = copy.deepcopy(look)
            for mark in look.findall(_W + "rStyle"):
                if mark.get(_W + "val") in ("Hyperlink", "PlaceholderText", "FootnoteReference", "CommentReference"):
                    look.remove(mark)
            return look
    return None


def _docx_write_paragraph(p, part, text: str, look) -> None:
    """Gives a paragraph new text: its style, spacing and numbering stay, the text is written in `look`, and Markdown
    marks in it (**bold**, *italic*, a link) are applied on top. A line break in the text is one in the paragraph."""
    from docx.text.paragraph import Paragraph
    for child in list(p):
        if child.tag != _W + "pPr":
            p.remove(child)
    paragraph = Paragraph(p, part)
    for n, line in enumerate(_XML_FORBIDDEN.sub("", str(text)).replace("\r\n", "\n").replace("\r", "\n").split("\n")):
        if n:
            paragraph.add_run().add_break()
        _add_formatted_runs(paragraph, line, None, look)


def _docx_tables(doc) -> list:
    """The document's tables as read_file numbers them: in the order they stand, a table inside a cell not counted."""
    return [t for t in doc.element.body.iter(_W + "tbl") if next(t.iterancestors(_W + "tbl"), None) is None]


def _docx_table_rows(doc, number) -> list:
    tables = _docx_tables(doc)
    if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= len(tables):
        raise ValueError(f"table {number!r} does not exist: the document has {len(tables)} table{'' if len(tables) == 1 else 's'}, "
                         "numbered as read_file shows them ([Table 1], [Table 2])")
    return [row for row in tables[number - 1].iter(_W + "tr") if next(row.iterancestors(_W + "tbl")) is tables[number - 1]]


def _docx_row_cells(row) -> list:
    return [c for c in row.iter(_W + "tc") if next(c.iterancestors(_W + "tr")) is row]


def _docx_pick(items: list, number, what: str):
    if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= len(items):
        raise ValueError(f"{what} {number!r} does not exist: there {'is' if len(items) == 1 else 'are'} {len(items)}, counted from 1")
    return items[number - 1]


def _docx_write_cell(cell, part, text: str) -> None:
    """Gives a table cell new text in the look of what it held: its first paragraph is kept and rewritten."""
    paragraphs = [p for p in cell.iterchildren(_W + "p")]
    if not paragraphs:
        raise ValueError("this cell holds a table or a form field and no plain text; it cannot be set")
    for extra in paragraphs[1:]:
        cell.remove(extra)
    _docx_write_paragraph(paragraphs[0], part, text, _docx_run_look(paragraphs[0]))


def _docx_apply(doc, operation: dict, n: int) -> str:
    """Applies one edit_docx operation to the open document and returns a line saying what it did. ValueError when
    it cannot be done; the document in memory may then be half changed and must be thrown away."""
    op = operation.get("op")
    if op not in _DOCX_OPS:
        raise ValueError(f"operation {n}: unknown op {op!r}; use one of {', '.join(_DOCX_OPS)}")
    needed, optional = _DOCX_OPS[op]
    missing = sorted(k for k in needed if operation.get(k) is None)
    if missing:
        raise ValueError(f"operation {n} ({op}) needs {', '.join(missing)}")
    extra = sorted(set(operation) - needed - optional - {"op"})
    if extra:
        raise ValueError(f"operation {n} ({op}) does not take {', '.join(extra)}; it takes {', '.join(sorted(needed | optional))}")
    try:
        if op == "replace_text":
            from lxml import etree
            find, new = str(operation["find"]), _XML_FORBIDDEN.sub("", str(operation["replace"]).replace("\r\n", "\n").replace("\r", "\n"))
            if not find.strip():
                raise ValueError("'find' is empty")
            counts: dict = {}
            pattern = re.compile(f"(?P<k0>{re.escape(find)})")
            stories = list(_docx_stories(doc))
            total = sum(len(pattern.findall("".join(_docx_atom_text(a) for a in atoms))) for _, _, root in stories
                        for p in root.iter(_W + "p") if next(p.iterancestors(_MC_FALLBACK), None) is None for atoms in _docx_segments(p))
            if not total:
                raise ValueError(f"{find[:80]!r} is not in the document. Capital letters and spacing count; text split by a picture or a field is not found")
            if total > 1 and operation.get("all") is not True:
                raise ValueError(f"{find[:80]!r} stands in {total} places. Give more of the text around the one you mean, or pass all: true to replace every one")
            for _, part, root in stories:
                if _docx_fill_tree(root, pattern, [("find", new)], counts) and not hasattr(part, "element"):
                    part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            return f"replaced {find[:60]!r} in {total} place{'' if total == 1 else 's'}"
        if op in ("set_paragraph", "delete_paragraph", "insert_after", "insert_before"):
            p, part, where = _docx_find_paragraph(doc, operation["find"])
            was = _docx_paragraph_text(p)[:60]
            if op == "set_paragraph":
                _docx_write_paragraph(p, part, operation["text"], _docx_run_look(p))
                return f"rewrote the paragraph {was!r}"
            if op == "delete_paragraph":
                holder = p.getparent()
                alone = holder.tag == _W + "tc" and len(holder.findall(_W + "p")) == 1
                if alone or p.find(f"{_W}pPr/{_W}sectPr") is not None:      # a cell needs a paragraph; a section break lives in one
                    _docx_write_paragraph(p, part, "", None)
                    return f"emptied the paragraph {was!r} (it has to stay: it is the only one in its table cell, or it carries a section break)"
                holder.remove(p)
                return f"deleted the paragraph {was!r}"
            lines = [line for line in str(operation["text"]).replace("\r\n", "\n").replace("\r", "\n").split("\n") if line.strip()]
            if not lines:
                raise ValueError("'text' is empty")
            style = None
            if operation.get("style"):
                wanted = _docx_squeeze(operation["style"]).casefold()
                style = next((s for s in doc.styles if s.type == 1 and (s.name or "").casefold() == wanted), None)
                if style is None:
                    used = sorted({s.name for s in doc.styles if s.type == 1 and s.name and not s.hidden})
                    raise ValueError(f"this document has no paragraph style named {operation['style']!r}. It has: {', '.join(used[:40])}")
            look, made = _docx_run_look(p), []
            for line in lines:
                new = p.makeelement(_W + "p")
                props = p.find(_W + "pPr")
                if props is not None:
                    props = copy.deepcopy(props)
                    for gone in props.findall(_W + "sectPr") + props.findall(_W + "rPr"):
                        props.remove(gone)              # the section break stays with the paragraph that had it
                    new.append(props)
                made.append(new)
            anchor = p
            for new in (made if op == "insert_after" else reversed(made)):
                anchor.addnext(new) if op == "insert_after" else p.addprevious(new)
                anchor = new if op == "insert_after" else anchor
            from docx.text.paragraph import Paragraph
            for new, line in zip(made, lines):
                if style is not None:
                    Paragraph(new, part).style = style
                    numbered = new.find(f"{_W}pPr/{_W}numPr")
                    if numbered is not None:
                        numbered.getparent().remove(numbered)      # the style's own numbering, not the neighbor's
                _docx_write_paragraph(new, part, line, None if style is not None else look)
            return (f"added {len(made)} paragraph{'' if len(made) == 1 else 's'} {'after' if op == 'insert_after' else 'before'} {was!r}"
                    + (f" in the style '{style.name}'" if style is not None else ", in that paragraph's look"))
        rows = _docx_table_rows(doc, operation["table"])
        if op == "set_cell":
            row = _docx_pick(rows, operation["row"], f"row")
            cell = _docx_pick(_docx_row_cells(row), operation["col"], f"cell in row {operation['row']} number")
            _docx_write_cell(cell, doc.part, operation["text"])
            return f"set table {operation['table']} row {operation['row']} cell {operation['col']}"
        if op == "delete_row":
            row = _docx_pick(rows, operation["row"], "row")
            if len(rows) == 1:
                raise ValueError("it is the table's only row")
            row.getparent().remove(row)
            return f"deleted row {operation['row']} of table {operation['table']}"
        values = operation["values"]
        if not isinstance(values, list) or not values:
            raise ValueError("'values' must be the list of the new row's cell texts, left to right")
        like = _docx_pick(rows, operation.get("after") or len(rows), "row")
        new = copy.deepcopy(like)
        cells = _docx_row_cells(new)
        if len(values) > len(cells):
            raise ValueError(f"'values' has {len(values)} texts and the row it is modeled on has {len(cells)} cells")
        for mark in new.findall(f"{_W}trPr/{_W}tblHeader"):
            mark.getparent().remove(mark)               # a copy of the header row is a data row
        like.addnext(new)
        for at, cell in enumerate(cells):
            merged = cell.find(f"{_W}tcPr/{_W}vMerge")
            if merged is not None:
                merged.getparent().remove(merged)       # the new row's cell is its own, not part of a cell merged downwards
            _docx_write_cell(cell, doc.part, "" if at >= len(values) or values[at] is None else str(values[at]))
        return f"added a row to table {operation['table']} after row {rows.index(like) + 1}"
    except ValueError as e:
        raise ValueError(str(e) if str(e).startswith("operation ") else f"operation {n} ({op}): {e}") from None


@toolset.registry.tool(
    "Editing Word document",
    path="Path to the existing .docx file to change.",
    operations={
        "type": "array",
        "description": (
            "Edits applied in order. Each is an object with 'op' and its fields. A paragraph is named by 'find': some of its "
            "text as read_file shows it, enough to single it out. "
            "replace_text {find, replace, all?} replaces words inside the text, keeping formatting, in the body, tables, headers "
            "and footers; it must stand in one place unless all is true; "
            "set_paragraph {find, text} rewrites one paragraph, keeping its style; "
            "insert_after / insert_before {find, text, style?} adds paragraphs, one per line of text, that look like the "
            "paragraph found (a new bullet beside a bullet), or take a paragraph style of this document by name ('Heading 2'); "
            "delete_paragraph {find}; "
            "set_cell {table, row, col, text}; add_row {table, values, after?} adds a row formatted like the last row or "
            "the row given; delete_row {table, row}. Tables, rows and cells count from 1 as read_file shows them. "
            "Text takes **bold**, *italic* and [links](https://...)."
        ),
        "items": {"type": "object", "properties": {"op": {"type": "string", "enum": list(_DOCX_OPS)}}, "required": ["op"]},
    },
)
def edit_docx(path: str, operations: list[dict]) -> str:
    """Change an existing Word (.docx) document where it stands, keeping everything else as it is: replace words,
    rewrite, add or delete paragraphs, and change table cells and rows. New text takes the look of the text beside
    it. Read the file first with read_file. Use this instead of write_docx whenever the document already exists
    and only part of it changes; write_docx replaces the whole document and loses its formatting."""
    try:
        toolset.files._need("docx", "Word support")
        target, err = security.paths._guard_write(path, ext=(".docx",))
        if err:
            return err
        if not os.path.isfile(target):
            return f"Error: '{path}' does not exist. To create a document, use write_docx."
        if not isinstance(operations, list) or not operations or not all(isinstance(o, dict) for o in operations):
            return "Error: 'operations' must be a non-empty list of objects, each with an 'op'."
        before = toolset.textio._read_bytes_or_none(target)
        try:
            doc = toolset.files._open_docx(before)
            old_text = toolset.files._DocxReader(toolset.files._open_docx(before)).read()
            notes = [_docx_apply(doc, operation, n) for n, operation in enumerate(operations, start=1)]
        except ValueError as e:
            return f"Error: {e}. Nothing was changed."
        data = io.BytesIO()
        doc.save(data)
        new_text = toolset.files._DocxReader(toolset.files._open_docx(data.getvalue())).read()
        tracked = doc.settings.element.find(_W + "trackRevisions") is not None
        detail = [f"Document: {target}", f"Changes ({len(notes)}):", *(f"  {n}. {note}" for n, note in enumerate(notes, start=1))]
        if tracked:
            detail.append("Track Changes is on in this document. These edits are made directly and are not recorded as tracked changes.")
        err = security.paths._approve_and_recheck(target, f"Edit Word document: {target}",
                                                  "[cyan]" + escape(security.paths._visible_controls("\n".join(detail))) + "[/cyan]",
                                                  security.paths.build_unified_diff(old_text, new_text, target))
        if err:
            return err
        if toolset.textio._read_bytes_or_none(target) != before:
            return "Security Error: file changed between preview and write; nothing was saved. Re-run to see the new diff."
        try:
            toolset.textio._swap_in(data.getvalue(), target)
        except PermissionError:
            return _DOCX_LOCKED.format(path=target)
        core.term.console.print(f"[bold green]✓ Word document changed: {escape(target)}[/bold green]\n")
        return (f"Success: Applied {len(notes)} operation(s) to {target}: " + "; ".join(notes) + "."
                + (" Track Changes is on in this document; these edits were not recorded as tracked changes." if tracked else ""))
    except Exception as e:
        return f"Error editing Word document '{path}': {e}"


_XL_CELL_REF_RE = re.compile(r"\$?([A-Z]{1,3})\$?([1-9]\d{0,6})")
_XL_SHEET_NAME_BAD = re.compile(r"[\[\]:*?/\\]")
_XL_CARD_CELLS = 60        # cells listed one by one on the approval; more are summed up by column


def _xl_pick_sheet(wb, sheet_name: str):
    """(worksheet or None for a sheet to make, its name, error). A name is matched the way people mean it: case,
    outer spaces and quotes do not count. With no name the workbook must have one sheet to choose from."""
    wanted = sheet_name.strip().strip("'\"").strip()
    if not wanted:
        shown = [ws for ws in wb.worksheets if ws.sheet_state == "visible"] or wb.worksheets
        own = [ws for ws in shown if not toolset.files._xl_is_chart_data(wb, ws.title)]   # the sheet Eustace keeps charts' numbers on is not a choice
        shown = own if len(own) == 1 else shown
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
        if exists and append_rows and rows and toolset.tracker._xl_is_banner(rows[last]):
            # Appending puts rows after the last row that holds anything, which on a tracker is its footer. A chart
            # alone writes nothing on the sheet (its numbers go on a sheet of their own), so it is welcome beside such a table.
            return (f"Error: the sheet ends with a footer row (row {last}: {toolset.tracker._xl_text(next(iter(rows[last].values())))}), and "
                    "appended rows would land below it. Use insert_tracker_row, which adds rows to the table above the "
                    "footer. No changes were made.")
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
        if drawn:   # what is approved names the sheets the chart and its numbers really go on
            chart_sheet = ws.title
            numbers_sheet, found = toolset.files._xl_chart_data_sheet(wb, create=False)
            numbers_note = ", which is new" if found is None else ", under the numbers of the charts already there" if toolset.tracker._xl_rows(found) else ""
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
            + (" The chart lies under the sheet's rows because the sheet is too wide to show it beside them, so rows appended later run behind it; "
               "sheet_name gives a chart a sheet of its own." if charted.endswith("under the sheet's rows") else "")
            + (f" {as_text} value{'s' if as_text != 1 else ''} starting with '=' {'were' if as_text != 1 else 'was'} stored as text, "
               "not as a formula. If the user asked for formulas, set those cells with cell_updates and name them in formulas."
               if as_text else "")
            + "".join(" " + line for line in toolset.tracker._xl_dropped(risk))
        )
    except toolset.files.ToolUnavailable as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error updating Excel file '{path}': {e}"
