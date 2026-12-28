"""3.6.3: fill_docx_template replaces placeholders in the document's XML. A placeholder that Word has split across
runs is still found, nothing around it loses its formatting, and every place a document keeps text is filled:
tables inside tables, every kind of header and footer, footnotes, endnotes, text boxes, links, content controls."""
import io
import os
import unittest
import zipfile

import docx
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from lxml import etree

from _harness import RecordingApproval, sandbox
from eustace import toolset

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = (f'xmlns:w="{W}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
      'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
      'xmlns:v="urn:schemas-microsoft-com:vml" xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"')
FOOTNOTES_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"
FOOTNOTES_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes"


def para(inner: str):
    return parse_xml(f"<w:p {NS}>{inner}</w:p>")


def run(text: str, props: str = "") -> str:
    return f'<w:r><w:rPr>{props}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>'


def add(doc, inner: str):
    doc.element.body.insert(len(doc.element.body) - 1, para(inner))   # before the section properties


def with_footnotes(data: bytes, footnotes_xml: str) -> bytes:
    """python-docx cannot make footnotes, so the part is put into the saved file by hand, as Word stores it."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            blob = src.read(name)
            if name == "[Content_Types].xml":
                blob = blob.replace(b"</Types>", f'<Override PartName="/word/footnotes.xml" ContentType="{FOOTNOTES_TYPE}"/></Types>'.encode())
            if name == "word/_rels/document.xml.rels":
                blob = blob.replace(b"</Relationships>", f'<Relationship Id="rId900" Type="{FOOTNOTES_REL}" Target="footnotes.xml"/></Relationships>'.encode())
            dst.writestr(name, blob)
        dst.writestr("word/footnotes.xml", footnotes_xml)
    return out.getvalue()


def fill(doc, replacements, footnotes_xml=None):
    """Saves doc as the template, fills it, and returns (what the tool said, the filled document, its raw parts)."""
    with sandbox(approval=RecordingApproval(default=True)):
        buf = io.BytesIO()
        doc.save(buf)
        data = with_footnotes(buf.getvalue(), footnotes_xml) if footnotes_xml else buf.getvalue()
        with open("t.docx", "wb") as f:
            f.write(data)
        said = toolset.office.fill_docx_template("t.docx", "out.docx", replacements)
        if not os.path.exists("out.docx"):
            return said, None, {}
        with zipfile.ZipFile("out.docx") as z:
            parts = {n: z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith(".xml")}
        return said, docx.Document("out.docx"), parts


def looks(paragraph):
    """[(text, bold, italic, colour)] for each run, the way a reader would see the paragraph."""
    return [(r.text, bool(r.bold), bool(r.italic), str(r.font.color.rgb) if r.font.color.rgb else None) for r in paragraph.runs]


class SplitRunTests(unittest.TestCase):
    def test_a_placeholder_cut_into_runs_is_filled_and_the_rest_keeps_its_look(self):
        doc = docx.Document()
        add(doc, run("Dear ", "<w:i/>") + run("{{", "<w:b/>") + '<w:proofErr w:type="spellStart"/>' + run("NAME", "<w:b/>")
            + '<w:proofErr w:type="spellEnd"/>' + run("}}", "<w:b/>") + run(", your leave is ", "") + run("approved", '<w:color w:val="FF0000"/>') + run(".", ""))
        said, out, _ = fill(doc, {"{{NAME}}": "Sgt Pat Lee"})
        self.assertIn("(1 replacements made)", said)
        self.assertEqual(looks(out.paragraphs[-1]), [("Dear ", False, True, None), ("Sgt Pat Lee", True, False, None),
                                                     (", your leave is ", False, False, None), ("approved", False, False, "FF0000"), (".", False, False, None)])

    def test_the_new_text_takes_the_look_of_the_placeholders_first_character(self):
        doc = docx.Document()
        add(doc, run("Total: [AM", "<w:b/>") + run("OUNT] due", "<w:i/>"))
        _, out, _ = fill(doc, {"[AMOUNT]": "$48,750"})
        self.assertEqual(looks(out.paragraphs[-1]), [("Total: $48,750", True, False, None), (" due", False, True, None)])

    def test_several_placeholders_in_one_paragraph_some_whole_some_split(self):
        doc = docx.Document()
        add(doc, run("[A] and [", "<w:b/>") + run("B", "") + run("] and [A][", "<w:i/>") + run("B]", "<w:b/>"))
        said, out, _ = fill(doc, {"[A]": "one", "[B]": "two"})
        self.assertIn("(4 replacements made)", said)
        self.assertEqual(out.paragraphs[-1].text, "one and two and onetwo")
        self.assertEqual(looks(out.paragraphs[-1]), [("one and two", True, False, None), (" and onetwo", False, True, None)])

    def test_a_picture_field_and_link_beside_a_placeholder_survive(self):
        """Before 3.6.3 a split placeholder made the tool rewrite the whole paragraph as one run, which dropped these."""
        doc = docx.Document()
        add(doc, run("Page ", "") + '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>PAGE [X]</w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r>' + run("1", "") + '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
            + run(" for [", "") + run("X]", "<w:b/>") + '<w:hyperlink w:anchor="top">' + run("see [X] here", "<w:u w:val=\"single\"/>") + "</w:hyperlink>"
            + '<w:r><w:drawing><placeholder xmlns="urn:test"/></w:drawing></w:r>')
        said, out, _ = fill(doc, {"[X]": "Bldg 1220"})
        p = out.paragraphs[-1]._p
        self.assertIn("(2 replacements made)", said)
        self.assertEqual(len(p.findall(".//" + qn("w:fldChar"))), 3)
        self.assertEqual(p.find(".//" + qn("w:instrText")).text, "PAGE [X]")                  # a field's code is not text
        self.assertIsNotNone(p.find(".//" + qn("w:drawing")))
        self.assertEqual("".join(t.text for t in p.find(qn("w:hyperlink")).iter(qn("w:t"))), "see Bldg 1220 here")
        self.assertEqual(out.paragraphs[-1].text, "Page 1 for Bldg 1220see Bldg 1220 here")

    def test_a_placeholder_does_not_reach_across_a_picture_or_a_page_break(self):
        doc = docx.Document()
        add(doc, run("[N", "") + "<w:r><w:drawing/></w:r>" + run("AME]", ""))
        add(doc, run("[N", "") + '<w:r><w:br w:type="page"/></w:r>' + run("AME]", ""))
        said, out, _ = fill(doc, {"[NAME]": "Pat"})
        self.assertIn("none of these are in the template, so nothing was saved: '[NAME]'", said)
        self.assertIsNone(out)

    def test_tracked_changes_deleted_text_is_skipped_and_inserted_text_is_filled(self):
        doc = docx.Document()
        add(doc, run("[NA", "") + '<w:del w:id="1" w:author="a"><w:r><w:delText>gone</w:delText></w:r></w:del>'
            + '<w:ins w:id="2" w:author="a">' + run("ME]", "") + "</w:ins>" + run(" ok", ""))
        said, out, _ = fill(doc, {"[NAME]": "Pat"})
        self.assertIn("(1 replacements made)", said)
        self.assertEqual(out.paragraphs[-1]._p.find(".//" + qn("w:delText")).text, "gone")
        self.assertEqual("".join(t.text for t in out.paragraphs[-1]._p.iter(qn("w:t"))), "Pat ok")


class ValueTests(unittest.TestCase):
    def test_line_breaks_and_tabs_in_the_new_text_become_words_own(self):
        doc = docx.Document()
        add(doc, run("To: ", "") + run("[ADDR]", "<w:b/>") + run(" end", ""))
        _, out, _ = fill(doc, {"[ADDR]": "1 Main St\r\nSuite 2\tRear"})
        r = out.paragraphs[-1].runs[1]
        self.assertEqual([etree.QName(c).localname for c in r._r], ["rPr", "t", "br", "t", "tab", "t"])
        self.assertTrue(r.bold)
        self.assertEqual(out.paragraphs[-1].text, "To: 1 Main St\nSuite 2\tRear end")

    def test_a_placeholder_holding_a_tab_or_line_break_is_found(self):
        doc = docx.Document()
        add(doc, '<w:r><w:t>Name:</w:t><w:tab/><w:t>[NAME]</w:t><w:br/><w:t>x</w:t></w:r>')
        _, out, _ = fill(doc, {"Name:\t[NAME]\n": "Pat, "})
        self.assertEqual(out.paragraphs[-1].text, "Pat, x")
        _, out, _ = fill(doc, {"\t[NAME]": " Pat"})
        self.assertEqual(out.paragraphs[-1].text, "Name: Pat\nx")

    def test_one_pass_longest_first_and_a_value_is_not_filled_again(self):
        doc = docx.Document()
        doc.add_paragraph("[NAME] [NAME2] [A] [B]")
        said, out, _ = fill(doc, {"[NAME]": "Pat", "[NAME2]": "Lee", "[A]": "[B]", "[B]": "[A]", "[NAME": "wrong"})
        self.assertEqual(out.paragraphs[-1].text, "Pat Lee [B] [A]")
        self.assertIn("(4 replacements made)", said)
        self.assertIn("Not found in the template, so not filled: '[NAME'", said)

    def test_spaces_blank_values_and_odd_values(self):
        doc = docx.Document()
        doc.add_paragraph("a[X]b[Y]c[Z]d[N]e")
        said, out, parts = fill(doc, {"[X]": "  ", "[Y]": "", "[Z]": None, "[N]": 7, "": "never", "[CTRL]": "x"})
        self.assertEqual(out.paragraphs[-1].text, "a  bcd7e")
        self.assertIn('xml:space="preserve"', parts["word/document.xml"])
        doc = docx.Document()
        doc.add_paragraph("[C]")
        said, out, _ = fill(doc, {"[C]": "bell\x07 form\x0cfeed <tag> & \"q\" \U0001F600"})
        self.assertIn("Success", said)
        self.assertEqual(out.paragraphs[-1].text, "bell formfeed <tag> & \"q\" \U0001F600")

    def test_a_paragraph_that_was_only_the_placeholder_keeps_its_style_when_emptied(self):
        doc = docx.Document()
        doc.add_paragraph("[OPTIONAL]", style="Heading 2")
        doc.add_paragraph("after")
        _, out, _ = fill(doc, {"[OPTIONAL]": ""})
        self.assertEqual([(p.text, p.style.name) for p in out.paragraphs], [("", "Heading 2"), ("after", "Normal")])

    def test_nothing_to_fill_saves_nothing_and_says_what_the_template_has(self):
        doc = docx.Document()
        doc.add_paragraph("Dear {{NAME}}, see [REF NO] and «Unit» and <<Date>> and [1] and [sic]")
        said, out, _ = fill(doc, {"{{DATE}}": "1 Jan"})
        self.assertIsNone(out)
        self.assertIn("none of these are in the template, so nothing was saved: '{{DATE}}'.", said)
        self.assertIn("The template has: <<Date>>, [REF NO], {{NAME}}, «Unit».", said)
        said, out, _ = fill(doc, {"{{DATE}}": "1 Jan", "{{NAME}}": "Pat"})
        self.assertIn("(1 replacements made)", said)
        self.assertIn("Not found in the template, so not filled: '{{DATE}}'", said)
        self.assertIn("still looks like a placeholder: [REF NO], «Unit», <<Date>>.", said)
        said, out, _ = fill(doc, {})
        self.assertIn("'replacements' must map at least one", said)


class EveryPlaceTests(unittest.TestCase):
    def test_tables_inside_tables_and_merged_cells(self):
        doc = docx.Document()
        outer = doc.add_table(rows=2, cols=2)
        outer.cell(0, 0).text = "[A] outer"
        outer.cell(1, 0).merge(outer.cell(1, 1)).text = "[A] merged"
        inner = outer.cell(0, 1).add_table(rows=1, cols=1)
        inner.cell(0, 0).text = "[A] inner"
        deepest = inner.cell(0, 0).add_table(rows=1, cols=1)
        deepest.cell(0, 0).paragraphs[0]._p.append(para(run("[", "<w:b/>") + run("A] deepest", ""))[0])
        deepest.cell(0, 0).paragraphs[0]._p.append(para(run("[", "<w:b/>") + run("A] deepest", ""))[1])
        said, out, _ = fill(doc, {"[A]": "ok"})
        self.assertIn("(4 replacements made)", said)
        inner = out.tables[0].cell(0, 1).tables[0]
        self.assertEqual(out.tables[0].cell(0, 0).text, "ok outer")
        self.assertEqual(out.tables[0].cell(1, 1).text, "ok merged")
        self.assertEqual(inner.cell(0, 0).paragraphs[0].text, "ok inner")
        self.assertEqual(looks(inner.cell(0, 0).tables[0].cell(0, 0).paragraphs[0]), [("ok", True, False, None), (" deepest", False, False, None)])

    def test_every_header_and_footer_of_every_section(self):
        doc = docx.Document()
        first = doc.sections[0]
        first.different_first_page_header_footer = True
        doc.settings.odd_and_even_pages_header_footer = True
        first.header.paragraphs[0].text = "[U] header"
        first.first_page_header.paragraphs[0].text = "[U] first header"
        first.even_page_header.paragraphs[0].text = "[U] even header"
        first.footer.paragraphs[0].text = "[U] footer"
        first.first_page_footer.paragraphs[0].text = "[U] first footer"
        first.even_page_footer.add_table(1, 1, 1000).cell(0, 0).text = "[U] even footer table"
        second = doc.add_section()
        second.header.is_linked_to_previous = False
        second.header.paragraphs[0].text = "[U] second header"
        said, out, _ = fill(doc, {"[U]": "ok"})
        self.assertIn("(7 replacements made)", said)
        a, b = out.sections
        self.assertEqual([a.header.paragraphs[0].text, a.first_page_header.paragraphs[0].text, a.even_page_header.paragraphs[0].text,
                          a.footer.paragraphs[0].text, a.first_page_footer.paragraphs[0].text, a.even_page_footer.tables[0].cell(0, 0).text,
                          b.header.paragraphs[0].text],
                         ["ok header", "ok first header", "ok even header", "ok footer", "ok first footer", "ok even footer table", "ok second header"])

    def test_footnotes(self):
        doc = docx.Document()
        add(doc, run("Body [REF]", "") + '<w:r><w:footnoteReference w:id="2"/></w:r>')
        notes = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:footnotes {NS}>'
                 '<w:footnote w:type="separator" w:id="0"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
                 '<w:footnote w:id="2"><w:p><w:r><w:footnoteRef/></w:r>' + run(" Source: [R", "<w:i/>") + run("EF], dated ", "") + run("{{DATE}}", "<w:b/>")
                 + run(" [LEFT]", "") + "</w:p></w:footnote></w:footnotes>")
        said, out, parts = fill(doc, {"[REF]": "AFI 33-150", "{{DATE}}": "1 Jan 2027"}, footnotes_xml=notes)
        self.assertIn("(3 replacements made)", said)
        self.assertIn("still looks like a placeholder: [LEFT] (in a footnote).", said)
        root = etree.fromstring(parts["word/footnotes.xml"].encode())
        note = root.findall(qn("w:footnote"))[1]
        self.assertEqual("".join(t.text for t in note.iter(qn("w:t"))), " Source: AFI 33-150, dated 1 Jan 2027 [LEFT]")
        self.assertIsNotNone(note.find(".//" + qn("w:footnoteRef")))
        self.assertIsNotNone(note.findall(qn("w:p") + "/" + qn("w:r"))[1].find(qn("w:rPr") + "/" + qn("w:i")))
        self.assertTrue(parts["word/footnotes.xml"].startswith("<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"))
        self.assertEqual(out.paragraphs[-1].text, "Body AFI 33-150")

    def test_a_footnotes_part_with_nothing_to_fill_is_saved_byte_for_byte(self):
        doc = docx.Document()
        doc.add_paragraph("[A]")
        notes = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:footnotes {NS}><w:footnote w:id="2"><w:p><w:r><w:t>plain</w:t></w:r></w:p></w:footnote></w:footnotes>'
        _, _, parts = fill(doc, {"[A]": "x"}, footnotes_xml=notes)
        self.assertEqual(parts["word/footnotes.xml"], notes)

    def test_text_boxes_are_filled_and_counted_once_though_stored_twice(self):
        box = '<w:txbxContent><w:p>' + run("[B", "<w:b/>") + run("OX] text", "") + "</w:p></w:txbxContent>"
        doc = docx.Document()
        add(doc, run("before [BOX] ", "") + "<w:r><mc:AlternateContent><mc:Choice Requires=\"wps\"><w:drawing><wps:txbx>" + box
            + "</wps:txbx></w:drawing></mc:Choice><mc:Fallback><w:pict><v:textbox>" + box + "</v:textbox></w:pict></mc:Fallback></mc:AlternateContent></w:r>"
            + run(" after", ""))
        said, _, parts = fill(doc, {"[BOX]": "ok"})
        self.assertIn("(2 replacements made)", said)
        self.assertNotIn("[B", parts["word/document.xml"])
        self.assertEqual(parts["word/document.xml"].count(">ok<"), 2)

    def test_content_controls_links_and_comments(self):
        doc = docx.Document()
        add(doc, "<w:sdt><w:sdtPr><w:alias w:val=\"[S]\"/></w:sdtPr><w:sdtContent>" + run("[", "") + run("S] inline", "") + "</w:sdtContent></w:sdt>")
        doc.element.body.insert(0, parse_xml(f"<w:sdt {NS}><w:sdtContent><w:p>" + run("[S] block", "") + "</w:p></w:sdtContent></w:sdt>"))
        commented = doc.add_paragraph("commented")
        doc.add_comment(commented.runs[0], text="check [S]", author="a")
        said, out, parts = fill(doc, {"[S]": "ok"})
        self.assertIn("(3 replacements made)", said)
        self.assertIn("ok block", parts["word/document.xml"])
        self.assertIn('w:alias w:val="[S]"', parts["word/document.xml"])
        self.assertIn(">ok<", parts["word/document.xml"])
        self.assertIn("check ok", parts["word/comments.xml"])

    def test_an_equation_is_left_alone_and_ends_a_placeholders_reach(self):
        doc = docx.Document()
        add(doc, run("[E", "") + "<m:oMath><m:r><m:t>[E]</m:t></m:r></m:oMath>" + run("] [E]", ""))
        said, _, parts = fill(doc, {"[E]": "ok"})
        self.assertIn("(1 replacements made)", said)
        self.assertIn("<m:t>[E]</m:t>", parts["word/document.xml"])

W14 = 'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"'
PROMPT = "Click or tap here to enter text."


def control(name: str, kind: str = "<w:text/>", shown: str = PROMPT) -> str:
    """A content control the way Word makes one that nobody has typed into yet."""
    return (f'<w:sdt><w:sdtPr><w:alias w:val="{name}"/><w:tag w:val="{name}"/><w:showingPlcHdr/>{kind}</w:sdtPr><w:sdtContent>'
            + run(shown, '<w:rStyle w:val="PlaceholderText"/>') + "</w:sdtContent></w:sdt>")


def form_field(name: str, kind: str = "<w:textInput/>", shown: str = "\u2002" * 5) -> str:
    """An old-style form field, as in a protected form."""
    return (f'<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:name w:val="{name}"/><w:enabled/>{kind}</w:ffData></w:fldChar></w:r>'
            '<w:r><w:instrText xml:space="preserve"> FORMTEXT </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            + run(shown) + '<w:r><w:fldChar w:fldCharType="end"/></w:r>')


def a_form():
    doc = docx.Document()
    add(doc, run("Name: ") + control("Name"))
    add(doc, run("Status: ") + control("Status", '<w:dropDownList><w:listItem w:displayText="On track" w:value="1"/>'
                                                 '<w:listItem w:displayText="Late" w:value="2"/></w:dropDownList>', "Choose an item."))
    add(doc, run("Due: ") + control("Due", '<w:date><w:dateFormat w:val="d MMM yyyy"/></w:date>', "Click to enter a date."))
    add(doc, run("Phone: ") + form_field("Phone"))
    add(doc, run("Remote: ") + form_field("Remote", "<w:checkBox><w:default w:val=\"0\"/></w:checkBox>", ""))
    doc.element.body.insert(len(doc.element.body) - 1, parse_xml(
        f'<w:p {NS} {W14}>' + run("Approved ") + '<w:sdt><w:sdtPr><w14:checkbox><w14:checked w14:val="0"/><w14:checkedState w14:val="2612"/>'
        '<w14:uncheckedState w14:val="2610"/></w14:checkbox></w:sdtPr><w:sdtContent>' + run("\u2610") + "</w:sdtContent></w:sdt></w:p>"))
    add(doc, run("The Name on this form must match payroll. Ref {{REF}}."))
    return doc


class FormFieldTests(unittest.TestCase):
    """A form's fields are filled by the names read_file shows, the way a person fills them in Word."""

    def test_read_file_names_each_field_and_says_what_it_holds(self):
        with sandbox(approval=RecordingApproval(default=True)):
            a_form().save("form.docx")
            self.assertEqual(toolset.files.read_file("form.docx").split("\n"), [
                'Name: [field "Name": empty]', 'Status: [field "Status": empty; choices: On track / Late]', 'Due: [field "Due": empty]',
                'Phone: [field "Phone": empty]', 'Remote: [field "Remote": not checked]', 'Approved [field "Approved": not checked]',
                "The Name on this form must match payroll. Ref {{REF}}."])

    def test_fields_are_filled_by_name_and_the_word_in_the_text_is_left_alone(self):
        said, out, parts = fill(a_form(), {"name": "Dana Reyes", "Status": "late", "Due": "2027-01-15", "Phone": "555-0100", "Remote": "yes",
                                           "Approved": "yes", "{{REF}}": "R-7"})
        self.assertIn("(7 replacements made)", said)
        xml = parts["word/document.xml"]
        self.assertNotIn("showingPlcHdr", xml)              # left in, Word shows the answer in grey and wipes it at the first key
        self.assertNotIn("PlaceholderText", xml)
        self.assertNotIn(PROMPT, xml)
        self.assertIn('w:fullDate="2027-01-15T00:00:00Z"', xml)
        self.assertIn('w14:checked w14:val="1"', xml)
        self.assertIn("\u2612", xml)
        self.assertRegex(xml, r'<w:checkBox><w:default w:val="0"/><w:checked w:val="1"/></w:checkBox>')
        with sandbox(approval=RecordingApproval(default=True)):
            out.save("filled.docx")
            self.assertEqual(toolset.files.read_file("filled.docx").split("\n"), [
                'Name: [field "Name": Dana Reyes]', 'Status: [field "Status": Late; choices: On track / Late]', 'Due: [field "Due": 2027-01-15]',
                'Phone: [field "Phone": 555-0100]', 'Remote: [field "Remote": checked]', 'Approved [field "Approved": checked]',
                "The Name on this form must match payroll. Ref R-7."])

    def test_a_value_a_field_cannot_take_saves_nothing(self):
        for values, problem in (({"Status": "Done"}, "the field 'Status' is a dropdown and 'Done' is not one of its choices (On track / Late)"),
                                ({"Approved": "maybe"}, "the field 'Approved' is a checkbox: give it 'yes' or 'no', not 'maybe'")):
            said, out, _ = fill(a_form(), values)
            self.assertIn(problem, said)
            self.assertIsNone(out)

    def test_an_everyday_word_is_not_a_blank(self):
        doc = docx.Document()
        doc.add_paragraph("Rank and Grade apply to the Grade shown. NOMINEE signs. Dear «Rank», {{ rank }}:")
        said, out, _ = fill(doc, {"Grade": "E-5"})
        self.assertIn("'Grade' is not a blank or a field of this template: it is an ordinary word of its text", said)
        self.assertIsNone(out)
        said, out, _ = fill(doc, {"Rank": "TSgt", "NOMINEE": "Dana"})     # written with marks: those are the blanks; a token in capitals is one
        self.assertIn("(3 replacements made)", said)
        self.assertEqual(out.paragraphs[0].text, "Rank and Grade apply to the Grade shown. Dana signs. Dear TSgt, TSgt:")

    def test_the_user_is_shown_where_each_value_goes_before_anything_is_saved(self):
        approval = RecordingApproval(default=False)
        with sandbox(approval=approval):
            a_form().save("form.docx")
            said = toolset.office.fill_docx_template("form.docx", "out.docx", {"Name": "Dana", "{{REF}}": "R-7", "{{NONE}}": "x"})
            self.assertIn("did NOT approve", said)
            self.assertFalse(os.path.exists("out.docx"))
            title, detail, diff = approval.calls[0]
            self.assertIn("Name  -->  Dana   (form field)", detail)
            self.assertIn("{{REF}}  -->  R-7   (1 place)", detail)
            self.assertIn("{{NONE}}  -->  x   (NOT FOUND in the template: not filled)", detail)
            self.assertIn('-Name: [field "Name": empty]', diff)
            self.assertIn('+Name: [field "Name": Dana]', diff)


def as_other_kind(data: bytes, content_type: str, macros: bool) -> bytes:
    """The same document stored the way Word stores a template or a macro-enabled file."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            blob = src.read(name)
            if name == "[Content_Types].xml":
                blob = blob.replace(b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml", content_type.encode())
                if macros:
                    blob = blob.replace(b"</Types>", b'<Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/></Types>')
            if name == "word/_rels/document.xml.rels" and macros:
                blob = blob.replace(b"</Relationships>", b'<Relationship Id="rId901" Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" '
                                                         b'Target="vbaProject.bin"/></Relationships>')
            dst.writestr(name, blob)
        if macros:
            dst.writestr("word/vbaProject.bin", b"\xd0\xcf\x11\xe0 macros")
    return out.getvalue()


class OtherWordFilesTests(unittest.TestCase):
    def test_templates_and_macro_files_are_read_and_filled_and_the_result_is_a_plain_docx(self):
        doc = docx.Document()
        doc.add_paragraph("Dear {{NAME}},")
        buf = io.BytesIO()
        doc.save(buf)
        kinds = {"t.dotx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml", False),
                 "t.docm": ("application/vnd.ms-word.document.macroEnabled.main+xml", True),
                 "t.dotm": ("application/vnd.ms-word.template.macroEnabledTemplate.main+xml", True)}
        for name, (content_type, macros) in kinds.items():
            with self.subTest(name=name), sandbox(approval=RecordingApproval(default=True)) as (ws, _):
                with open(name, "wb") as f:
                    f.write(as_other_kind(buf.getvalue(), content_type, macros))
                self.assertEqual(toolset.files.read_file(name), "Dear {{NAME}},")
                self.assertIn("(1 replacements made)", toolset.office.fill_docx_template(name, "out.docx", {"{{NAME}}": "Pat"}))
                self.assertEqual(docx.Document("out.docx").paragraphs[0].text, "Dear Pat,")     # opens as an ordinary document
                with zipfile.ZipFile("out.docx") as z:
                    self.assertEqual([n for n in z.namelist() if "vba" in n.lower()], [])
                    self.assertNotIn("macro", z.read("[Content_Types].xml").decode())

    def test_an_old_format_file_is_named_for_what_it_is_instead_of_read_as_noise(self):
        with sandbox(approval=RecordingApproval(default=True)):
            for name in ("old.doc", "old.xls", "old.ppt", "mystery.dat"):
                with open(name, "wb") as f:
                    f.write(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600))
            self.assertIn("an old-format Word document (.doc), which cannot be read. Open it in Word and save it as .docx", toolset.files.read_file("old.doc"))
            self.assertIn("an old-format Excel workbook (.xls)", toolset.files.read_file("old.xls"))
            self.assertIn("an old-format PowerPoint file (.ppt)", toolset.files.read_file("old.ppt"))
            self.assertIn("old or password-protected Office format", toolset.files.read_file("mystery.dat"))
            self.assertIn("an old-format Word document (.doc)", toolset.office.fill_docx_template("old.doc", "x.docx", {"a": "b"}))
            with open("notes.txt", "w") as f:
                f.write("plain")
            self.assertEqual(toolset.files.read_file("notes.txt"), "plain")
            self.assertIn("is not a Word file", toolset.office.fill_docx_template("notes.txt", "x.docx", {"a": "b"}))


class ReadInOrderTests(unittest.TestCase):
    def test_a_document_reads_in_the_order_it_is_written_with_its_structure(self):
        doc = docx.Document()
        doc.sections[0].header.paragraphs[0].text = "Form 12"
        doc.sections[0].footer.paragraphs[0].text = "Page footer"
        doc.add_heading("Review", 1)
        doc.add_paragraph("Before the table.")
        table = doc.add_table(rows=2, cols=3)
        for r, row in enumerate([["Goal", "Result", "Score"], ["Uptime", "99.9%", "5"]]):
            for c, text in enumerate(row):
                table.cell(r, c).text = text
        table.cell(0, 0).merge(table.cell(0, 1))                      # one cell across two columns says its text once
        doc.add_paragraph("After the table.")
        doc.add_paragraph("first", style="List Number")
        doc.add_paragraph("second", style="List Number")
        doc.add_paragraph("dot", style="List Bullet")
        add(doc, run("kept ") + '<w:ins w:id="1" w:author="a">' + run("added") + '</w:ins><w:del w:id="2" w:author="a"><w:r><w:delText>removed</w:delText></w:r></w:del>')
        noted = doc.add_paragraph("noted")
        doc.add_comment(noted.runs[0], text="check this", author="Lee")
        with sandbox(approval=RecordingApproval(default=True)):
            doc.save("d.docx")
            self.assertEqual(toolset.files.read_file("d.docx").split("\n"), [
                "[Header] Form 12", "# Review", "Before the table.", "", "[Table 1]", "Goal / Result | Score", "Uptime | 99.9% | 5", "",
                "After the table.", "1. first", "2. second", "- dot", "kept added", "noted[comment 0]", "[Footer] Page footer",
                "[Comment 0 by Lee] check this",
                "[Tracked changes that nobody has accepted yet: 1 insertion (shown above as part of the text) and 1 deletion (not shown).]"])


class WriteDocxTests(unittest.TestCase):
    def write(self, content, title=""):
        self.assertIn("Success", toolset.office.write_docx("w.docx", content, title))
        return docx.Document("w.docx")

    def test_each_numbered_list_starts_at_one_and_a_list_inside_an_item_starts_over(self):
        with sandbox(approval=RecordingApproval(default=True)):
            self.write("1. a\n2. b\n   1. inner\n3. c\n   1. again\n\nText.\n\n1. new\n2. list\n\n- dot\n  - deeper")
            self.assertEqual(toolset.files.read_file("w.docx").split("\n"),
                             ["1. a", "2. b", "1. inner", "3. c", "1. again", "Text.", "1. new", "2. list", "- dot", "- deeper"])
            doc = docx.Document("w.docx")
            self.assertEqual([p.style.name for p in doc.paragraphs], ["List Number", "List Number", "List Number 2", "List Number", "List Number 2",
                                                                      "Normal", "List Number", "List Number", "List Bullet", "List Bullet 2"])

    def test_markdown_becomes_formatting_and_stray_marks_stay_as_typed(self):
        with sandbox(approval=RecordingApproval(default=True)):
            doc = self.write("A **bold** *it* ***both*** `code` ~~gone~~ [site](https://example.com/a_b) 2 * 3 * 4, snake_case_name, **open\nsame paragraph\n\n"
                             "#### Four *deep*\n\n> quoted\n\n---\n\n```\nx = 1\n  y = 2\n```\n\n| A | B |\n|---|--:|\n| 1 | **2** |")
            first = doc.paragraphs[0]
            self.assertEqual(first.text, "A bold it both code gone site 2 * 3 * 4, snake_case_name, **open same paragraph")
            looks = {r.text: (bool(r.bold), bool(r.italic), bool(r.font.strike), r.font.name) for r in first.runs}
            self.assertEqual([looks[t] for t in ("bold", "it", "both", "code", "gone")],
                             [(True, False, False, None), (False, True, False, None), (True, True, False, None), (False, False, False, "Consolas"),
                              (False, False, True, None)])
            link = first._p.find(qn("w:hyperlink"))
            self.assertEqual(("".join(t.text for t in link.iter(qn("w:t"))), doc.part.rels[link.get(qn("r:id"))].target_ref), ("site", "https://example.com/a_b"))
            self.assertEqual([(p.text, p.style.name) for p in doc.paragraphs[1:3]], [("Four deep", "Heading 4"), ("quoted", "Quote")])
            self.assertIsNotNone(doc.paragraphs[3]._p.find(".//" + qn("w:pBdr")))
            self.assertEqual(doc.paragraphs[4].text, "x = 1\n  y = 2")
            table = doc.tables[0]
            self.assertEqual([[c.text for c in row.cells] for row in table.rows], [["A", "B"], ["1", "2"]])
            self.assertTrue(table.cell(0, 0).paragraphs[0].runs[0].bold and table.cell(1, 1).paragraphs[0].runs[0].bold)
            self.assertIsNotNone(table.rows[0]._tr.find(".//" + qn("w:tblHeader")))

    def test_overwriting_says_what_goes_away(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval):
            self.write("# First\n\nOld text.\n\n| a |\n|---|\n| b |")
            self.write("New")
            self.assertEqual(approval.calls[0][1], "")
            self.assertIn("Replaces the whole document that is there now (2 paragraphs, 1 table; it begins: First). Its text and formatting are not kept.",
                          approval.calls[1][1])

REPORT = ("# Status report\n\nThe project is **on track** for FY26 delivery.\n\n## Risks\n\n- Permit delay\n- Vendor capacity\n\n1. First step\n2. Second step\n\n"
          "| Item | Owner | Due |\n|---|---|---|\n| Survey | Lee | 5 Jan |\n| Permit | Ortiz | 9 Jan |\n\nClosing line for FY26.")


class EditDocxTests(unittest.TestCase):
    """An existing document is changed where it stands: what is not named stays as it was, and new text takes the
    look of the text beside it."""

    def setUp(self):
        self.approval = RecordingApproval(default=True)
        ctx = sandbox(approval=self.approval)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.assertIn("Success", toolset.office.write_docx("r.docx", REPORT))
        doc = docx.Document("r.docx")
        doc.paragraphs[1].runs[0].font.name = "Georgia"
        doc.sections[0].header.paragraphs[0].text = "FY26 plan"
        doc.save("r.docx")

    def edit(self, *operations):
        return toolset.office.edit_docx("r.docx", list(operations))

    def test_words_paragraphs_and_table_rows_change_and_the_rest_keeps_its_look(self):
        said = self.edit({"op": "replace_text", "find": "FY26", "replace": "FY27", "all": True},
                         {"op": "replace_text", "find": "on track", "replace": "two weeks late"},
                         {"op": "set_paragraph", "find": "Closing line", "text": "Next review: *12 Jan*.\nSee [the plan](https://example.com/plan)."},
                         {"op": "insert_after", "find": "Vendor capacity", "text": "Weather window\nFunding gap"},
                         {"op": "insert_before", "find": "Risks", "text": "Schedule", "style": "heading 2"},
                         {"op": "insert_after", "find": "Second step", "text": "Third step"},
                         {"op": "delete_paragraph", "find": "Permit delay"},
                         {"op": "set_cell", "table": 1, "row": 2, "col": 3, "text": "12 Jan"},
                         {"op": "add_row", "table": 1, "values": ["Trench", "Lee"]},
                         {"op": "delete_row", "table": 1, "row": 3})
        self.assertIn("Success: Applied 10 operation(s)", said)
        self.assertIn("replaced 'FY26' in 3 places", said)
        self.assertEqual(toolset.files.read_file("r.docx").split("\n"), [
            "[Header] FY27 plan", "# Status report", "The project is two weeks late for FY27 delivery.", "## Schedule", "## Risks", "- Vendor capacity",
            "- Weather window", "- Funding gap", "1. First step", "2. Second step", "3. Third step", "", "[Table 1]", "Item | Owner | Due",
            "Survey | Lee | 12 Jan", "Trench | Lee | ", "", "Next review: 12 Jan. See the plan (https://example.com/plan)."])
        doc = docx.Document("r.docx")
        self.assertEqual([(r.text, bool(r.bold), r.font.name) for r in doc.paragraphs[1].runs],
                         [("The project is ", False, "Georgia"), ("two weeks late", True, None), (" for FY27 delivery.", False, None)])
        self.assertEqual([p.style.name for p in doc.paragraphs[2:10]], ["Heading 2", "Heading 2", "List Bullet", "List Bullet", "List Bullet",
                                                                        "List Number", "List Number", "List Number"])
        self.assertTrue(doc.paragraphs[-1].runs[1].italic)
        title, detail, diff = self.approval.calls[-1]
        self.assertIn("  7. deleted the paragraph 'Permit delay'", detail)
        self.assertIn("-- Permit delay", diff)
        self.assertIn("+3. Third step", diff)

    def test_what_cannot_be_done_changes_nothing_and_says_what_to_give(self):
        with open("r.docx", "rb") as f:
            before = f.read()
        calls = len(self.approval.calls)
        for operation, problem in (
                ({"op": "replace_text", "find": "Jan", "replace": "Feb"}, "'Jan' stands in 2 places. Give more of the text around the one you mean, or pass all: true"),
                ({"op": "replace_text", "find": "lee", "replace": "Kim"}, "'lee' is not in the document"),
                ({"op": "set_paragraph", "find": "step", "text": "x"}, "2 paragraphs contain 'step' ('First step'; 'Second step'). Give more of the one you mean"),
                ({"op": "delete_paragraph", "find": "nowhere"}, "no paragraph contains 'nowhere'"),
                ({"op": "insert_after", "find": "Risks", "text": "x", "style": "Fancy"}, "this document has no paragraph style named 'Fancy'. It has: "),
                ({"op": "set_cell", "table": 2, "row": 1, "col": 1, "text": "x"}, "table 2 does not exist: the document has 1 table"),
                ({"op": "set_cell", "table": 1, "row": 9, "col": 1, "text": "x"}, "row 9 does not exist: there are 3"),
                ({"op": "add_row", "table": 1, "values": ["a", "b", "c", "d"]}, "'values' has 4 texts and the row it is modeled on has 3 cells"),
                ({"op": "delete_row", "table": 1}, "operation 1 (delete_row) needs row"),
                ({"op": "shred"}, "unknown op 'shred'")):
            with self.subTest(operation=operation):
                said = self.edit(operation)
                self.assertIn(problem, said)
                self.assertIn("Nothing was changed.", said)
        self.assertIn("operation 2 (set_paragraph)", self.edit({"op": "replace_text", "find": "on track", "replace": "late"}, {"op": "set_paragraph", "find": "zzz", "text": "x"}))
        self.assertIn("does not exist. To create a document, use write_docx", toolset.office.edit_docx("none.docx", [{"op": "delete_row", "table": 1, "row": 1}]))
        self.assertEqual(len(self.approval.calls), calls)
        with open("r.docx", "rb") as f:
            self.assertEqual(f.read(), before)

    def test_a_refusal_on_the_card_saves_nothing_and_track_changes_is_said(self):
        doc = docx.Document("r.docx")
        doc.settings.element.append(parse_xml(f"<w:trackRevisions {NS}/>"))
        doc.save("r.docx")
        with open("r.docx", "rb") as f:
            before = f.read()
        self.approval.default = False
        self.assertIn("did NOT approve", self.edit({"op": "delete_paragraph", "find": "Closing line"}))
        self.assertIn("Track Changes is on in this document. These edits are made directly", self.approval.calls[-1][1])
        with open("r.docx", "rb") as f:
            self.assertEqual(f.read(), before)

    def test_the_only_paragraph_of_a_table_cell_is_emptied_not_removed(self):
        said = self.edit({"op": "delete_paragraph", "find": "Ortiz"})
        self.assertIn("emptied the paragraph 'Ortiz'", said)
        self.assertEqual([c.text for c in docx.Document("r.docx").tables[0].rows[2].cells], ["Permit", "", "9 Jan"])


if __name__ == "__main__":
    unittest.main()
