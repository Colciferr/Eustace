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
        self.assertIn("(0 replacements made)", said)
        self.assertIn("Not found in the template, so not filled: '[NAME]'", said)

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

    def test_nothing_to_fill_saves_an_unchanged_copy_and_says_what_was_missing(self):
        doc = docx.Document()
        doc.add_paragraph("Dear {{NAME}}, see [REF NO] and «Unit» and <<Date>> and [1] and [sic]")
        said, out, _ = fill(doc, {"{{DATE}}": "1 Jan"})
        self.assertIn("(0 replacements made)", said)
        self.assertIn("Not found in the template, so not filled: '{{DATE}}'", said)
        self.assertIn("still looks like a placeholder: {{NAME}}, [REF NO], «Unit», <<Date>>.", said)
        said, _, _ = fill(doc, {})
        self.assertIn("(0 replacements made)", said)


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


if __name__ == "__main__":
    unittest.main()
