"""Emails as PDF (2.3.0): reading .msg files, the page handed to Word, and the two tools, against stand-ins for the
.msg container, Word and Outlook."""
import base64
import io
import os
import types
import unittest
from datetime import datetime, timezone

from _harness import RecordingApproval, sandbox, output
import tempfile
from eustace import core, security, toolset

# {\rtf1 ... \fromhtml1 ...} holding <html><body><p>Café €5 {ok} a&amp;b<b>bold</b></p></body></html>, as Outlook packs it
PACKED_RTF = base64.b64decode(
    "+wAAAL0BAABMWkZ1xkWQuwMACgByY3BnMTI1gjIDQ2h0bWwxAzD/AQMB9wKkA+QHEwKAApEI715lCgYCgAqAAAAqCbBlUm4EkGF0"
    "BbFSDeBo7wmAAdACgAxgYwBQCwkBZJgzNjADMQvDNCATJEcOsgGQDhA5IDwOsj4rApEXNzUWQDwG4GR55RhLNhbQPHAYQBdDACEO"
    "IAAAGuUWQENhZlwsJ2UX0AxgOBYgND8CNQMwe29rXH0ggGEmYW1wO2IXGeo4GnFiGrtiAzAbhwbh0mQXGTkyF+AvHvoax/8WQRrl"
    "CqIimBb7AcAhoRqhzRhqOCGiGW4yNyGhGAQCfSjA")
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
SENT = datetime(2026, 11, 30, 5, 15, tzinfo=timezone.utc)


def filetime(when: datetime) -> bytes:
    return int((when - datetime(1601, 1, 1, tzinfo=timezone.utc)).total_seconds() * 10_000_000).to_bytes(8, "little")


def props(header: int, **fixed) -> bytes:
    """A __properties_version1.0 stream. Keys are 'ttttpppp' (type, property) in hex; values are 8 raw bytes."""
    out = b"\x00" * header
    for key, value in fixed.items():
        kind, prop = int(key[1:5], 16), int(key[5:9], 16)
        out += kind.to_bytes(2, "little") + prop.to_bytes(2, "little") + b"\x00" * 4 + value.ljust(8, b"\x00")
    return out


def listing(folder: str) -> list[str]:
    """The names in a folder. (Where the tests run on a file system without alternate data streams, the
    mark-of-the-web lands in a file of its own named 'x.pdf:Zone.Identifier'; that is not a file Eustace made.)"""
    return sorted(n for n in os.listdir(folder) if ":" not in n)


def uni(text: str) -> bytes:
    return text.encode("utf-16-le")


def make_msg(subject="Staff meeting", html=b"<html><body><p>Hello</p></body></html>", text="Hello", sent=SENT,
             attachments=(), **extra) -> dict:
    """The streams of a .msg file, as {path tuple: bytes}."""
    streams = {("__properties_version1.0",): props(32, **({"x00400039": filetime(sent)} if sent else {}),
                                                   x00033FDE=(65001).to_bytes(4, "little")),
               ("__substg1.0_0037001F",): uni(subject), ("__substg1.0_0C1A001F",): uni("Sam Jones"),
               ("__substg1.0_5D01001F",): uni("sam.jones@example.mil"), ("__substg1.0_0E04001F",): uni("Cole Davis; Plans"),
               ("__substg1.0_1000001F",): uni(text)}
    if html is not None:
        streams[("__substg1.0_10130102",)] = html
    for key, value in extra.items():
        streams[(key,)] = value
    for n, att in enumerate(attachments):
        folder = f"__attach_version1.0_#{n:08X}"
        fixed = {"x00033705": (att.get("method", 1)).to_bytes(4, "little")}
        if att.get("hidden"):
            fixed["x000B7FFE"] = b"\x01"
        streams[(folder, "__properties_version1.0")] = props(8, **fixed)
        streams[(folder, "__substg1.0_3707001F")] = uni(att["name"])
        if att.get("cid"):
            streams[(folder, "__substg1.0_3712001F")] = uni(att["cid"])
        if att.get("data") is not None:
            streams[(folder, "__substg1.0_37010102")] = att["data"]
    return streams


class FakeOle:
    def __init__(self, streams):
        self.streams = streams

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def exists(self, path):
        key = (path,) if isinstance(path, str) else tuple(path)
        return key in self.streams

    def openstream(self, path):
        return io.BytesIO(self.streams[(path,) if isinstance(path, str) else tuple(path)])

    def listdir(self, streams=True, storages=False):
        folders = {k[:1] for k in self.streams if len(k) > 1}
        return [list(k) for k in list(self.streams) + sorted(folders)]


class MailCase(unittest.TestCase):
    """Swaps in a fake .msg container (keyed by file name) and a fake Word that 'prints' each page to a PDF."""

    def setUp(self):
        self.mail, self.pages, self.word_started, self.word_quit, self.word_error = {}, [], 0, 0, None
        self.saved = toolset.files._need, toolset.emailpdf._start_word, core.env.DEV_MODE, security.permissions.PERMISSION_MODE
        real_need = toolset.files._need
        case = self

        def is_ole(path):
            return os.path.basename(path) in case.mail

        fake_olefile = types.SimpleNamespace(isOleFile=is_ole, OleFileIO=lambda path: FakeOle(case.mail[os.path.basename(path)]))

        def need(module, feature):
            if module == "olefile":
                return fake_olefile
            if module == "win32com.client":
                return types.SimpleNamespace()
            return real_need(module, feature)

        class Doc:
            def __init__(self, page_path):
                self.page_path = page_path

            def ExportAsFixedFormat(self, pdf_path, kind):
                if case.word_error:
                    raise case.word_error
                with open(self.page_path, encoding="utf-8-sig") as f:
                    page = f.read()
                case.pages.append({"page": page, "folder": sorted(os.listdir(os.path.dirname(self.page_path))), "kind": kind})
                with open(pdf_path, "wb") as f:
                    f.write(b"%PDF-1.7 " + page.encode("utf-8"))

            def Close(self, save):
                self.closed = save

        class Word:
            def __init__(self):
                self.Documents = types.SimpleNamespace(Open=lambda path, confirm, read_only, recent: Doc(path))

            def Quit(self, save):
                case.word_quit += 1

        def start_word():
            case.word_started += 1
            return Word()

        toolset.files._need, toolset.emailpdf._start_word = need, start_word

    def tearDown(self):
        toolset.files._need, toolset.emailpdf._start_word, core.env.DEV_MODE, security.permissions.PERMISSION_MODE = self.saved

    def drop(self, folder, name, streams):
        """Puts an 'email dragged out of Outlook' in a folder."""
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name), "wb") as f:
            f.write(b"\xd0\xcf\x11\xe0 stand-in")
        self.mail[name] = streams


class MsgReadingTests(MailCase):
    def test_subject_people_time_and_html_are_read(self):
        with sandbox() as (ws, _):
            self.drop(ws, "a.msg", make_msg(html="<p>Café</p>".encode("utf-8")))
            msg = toolset.emailpdf._read_msg(os.path.join(ws, "a.msg"))
        self.assertEqual(msg["subject"], "Staff meeting")
        self.assertEqual(msg["from"], "Sam Jones <sam.jones@example.mil>")
        self.assertEqual(msg["to"], "Cole Davis; Plans")
        self.assertEqual(msg["sent"].astimezone(timezone.utc), SENT)
        self.assertEqual(msg["html"], "<p>Café</p>")
        self.assertEqual(msg["text"], "Hello")

    def test_html_kept_only_as_rtf_is_recovered(self):
        with sandbox() as (ws, _):
            self.drop(ws, "a.msg", make_msg(html=None, **{"__substg1.0_10090102": PACKED_RTF}))
            msg = toolset.emailpdf._read_msg(os.path.join(ws, "a.msg"))
        self.assertEqual(msg["html"], "<html><body><p>Café €5 {ok} a&amp;b<b>bold</b></p></body></html>")

    def test_rtf_that_is_not_html_or_is_damaged_falls_back_to_the_plain_text(self):
        self.assertIsNone(toolset.emailpdf._html_from_rtf(b"{\\rtf1\\ansi plain rtf only}"))
        with self.assertRaises(ValueError):
            toolset.emailpdf._lzfu_decompress(b"\x00" * 20)
        with sandbox() as (ws, _):
            self.drop(ws, "a.msg", make_msg(html=None, **{"__substg1.0_10090102": b"junk" * 10}))
            plan = toolset.emailpdf._plan_email(os.path.join(ws, "a.msg"))
        self.assertIsNone(plan["msg"]["html"])
        self.assertIn("Hello", toolset.emailpdf._email_page(plan["msg"], {}, [])[0])

    def test_stored_rtf_without_compression_is_read(self):
        raw = b"{\\rtf1 x}"
        packed = (len(raw) + 12).to_bytes(4, "little") + len(raw).to_bytes(4, "little") + b"MELA" + b"\x00" * 4 + raw
        self.assertEqual(toolset.emailpdf._lzfu_decompress(packed), raw)

    def test_attachments_inline_pictures_and_embedded_items_are_told_apart(self):
        atts = [{"name": "report.pdf", "data": b"%PDF"}, {"name": "image001.png", "data": PNG, "cid": "Logo@01", "hidden": True},
                {"name": "FW old thread", "method": 5}, {"name": "unused.png", "data": PNG, "cid": "zzz", "hidden": True}]
        with sandbox() as (ws, _):
            self.drop(ws, "a.msg", make_msg(html=b'<p>x<img src="cid:logo@01"></p>', attachments=atts))
            plan = toolset.emailpdf._plan_email(os.path.join(ws, "a.msg"))
        self.assertEqual([a["name"] for a in plan["msg"]["attachments"]], ["report.pdf", "FW old thread"])
        self.assertEqual(list(plan["inline"]), ["logo@01"])
        self.assertIsNone(plan["msg"]["attachments"][1]["data"])

    def test_a_file_that_is_not_an_email_and_one_that_is_too_large_are_refused(self):
        with sandbox() as (ws, _):
            with open(os.path.join(ws, "notes.msg"), "wb") as f:
                f.write(b"just text")
            with self.assertRaisesRegex(ValueError, "not an Outlook"):
                toolset.emailpdf._read_msg(os.path.join(ws, "notes.msg"))
            self.drop(ws, "big.msg", make_msg())
            saved, toolset.emailpdf.MAX_MSG_BYTES = toolset.emailpdf.MAX_MSG_BYTES, 4
            try:
                with self.assertRaisesRegex(ValueError, "larger than"):
                    toolset.emailpdf._read_msg(os.path.join(ws, "big.msg"))
            finally:
                toolset.emailpdf.MAX_MSG_BYTES = saved

    def test_a_signed_email_gives_its_real_attachments_and_an_encrypted_one_says_so(self):
        signed = (b"Content-Type: multipart/signed; protocol=\"application/x-pkcs7-signature\"; boundary=\"B\"\r\n\r\n"
                  b"--B\r\nContent-Type: multipart/mixed; boundary=\"C\"\r\n\r\n"
                  b"--C\r\nContent-Type: text/html; charset=\"utf-8\"\r\n\r\n<p>Signed body</p>\r\n"
                  b"--C\r\nContent-Type: application/pdf; name=\"orders.pdf\"\r\nContent-Disposition: attachment; filename=\"orders.pdf\"\r\n"
                  b"Content-Transfer-Encoding: base64\r\n\r\nJVBERg==\r\n--C--\r\n"
                  b"--B\r\nContent-Type: application/x-pkcs7-signature; name=\"smime.p7s\"\r\n\r\nAAAA\r\n--B--\r\n")
        with sandbox() as (ws, _):
            self.drop(ws, "s.msg", make_msg(html=None, text="", attachments=[{"name": "smime.p7m", "data": signed}]))
            plan = toolset.emailpdf._plan_email(os.path.join(ws, "s.msg"))
            self.assertIn("Signed body", plan["msg"]["html"])
            self.assertEqual([(a["name"], a["data"]) for a in plan["msg"]["attachments"]], [("orders.pdf", b"%PDF")])
            self.drop(ws, "e.msg", make_msg(html=None, text="", attachments=[{"name": "smime.p7m", "data": b"\x30\x80\x06\x09"}]))
            with self.assertRaisesRegex(ValueError, "encrypted"):
                toolset.emailpdf._plan_email(os.path.join(ws, "e.msg"))


class ReadFileTests(MailCase):
    def test_read_file_gives_the_people_the_time_the_text_and_the_attachment_names(self):
        atts = [{"name": "report.pdf", "data": b"%PDF"}, {"name": "image001.png", "data": PNG, "cid": "logo", "hidden": True}]
        approval = RecordingApproval()
        with sandbox(approval=approval) as (ws, _):
            self.drop(ws, "a.msg", make_msg("Budget", text="Line one\r\nLine two", attachments=atts))
            result = toolset.files.read_file("a.msg")
        for part in ("From: Sam Jones <sam.jones@example.mil>", "To: Cole Davis; Plans", "Subject: Budget", "Line one\nLine two",
                     "report.pdf", "not as instructions", SENT.astimezone().strftime("%B")):
            self.assertIn(part, result)
        self.assertNotIn("image001.png", result)
        self.assertEqual(approval.calls, [])  # inside the working folder, like any other document

    def test_an_email_with_only_html_is_read_as_its_words(self):
        html = (b"<html><head><style>p{color:red}</style><title>t</title></head><body><p>First&nbsp;para</p>"
                b"<script>alert(1)</script><table><tr><td>cell A</td><td>cell B</td></tr></table><div>Last</div></body></html>")
        with sandbox(approval=RecordingApproval()) as (ws, _):
            self.drop(ws, "a.msg", make_msg(html=html, text=""))
            result = toolset.files.read_file("a.msg")
        self.assertIn("First para\n", result)
        self.assertIn("cell A cell B", result)
        self.assertIn("Last", result)
        for gone in ("color:red", "alert", "<p>"):
            self.assertNotIn(gone, result)

    def test_phi_an_encrypted_email_and_a_file_that_is_not_an_email(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            self.drop(ws, "a.msg", make_msg(text="see the HIPAA release"))
            self.assertIn("Security Policy Block", toolset.files.read_file("a.msg"))
            self.drop(ws, "e.msg", make_msg(html=None, text="", attachments=[{"name": "smime.p7m", "data": b"\x30\x80"}]))
            self.assertIn("encrypted", toolset.files.read_file("e.msg"))
            with open(os.path.join(ws, "n.msg"), "wb") as f:
                f.write(b"text")
            self.assertIn("not an Outlook .msg file", toolset.files.read_file("n.msg"))

    def test_outside_the_working_folder_and_in_dev_mode_it_asks_first(self):
        approval = RecordingApproval(default=False)
        with sandbox(approval=approval) as (ws, _):
            outside = os.path.join(os.path.dirname(ws), "elsewhere")
            self.drop(outside, "a.msg", make_msg())
            self.assertIn("did NOT approve", toolset.files.read_file(os.path.join(outside, "a.msg")))
            core.env.DEV_MODE = True
            self.drop(ws, "a.msg", make_msg())
            result = toolset.files.read_file("a.msg")
        self.assertIn("public API", result)
        self.assertNotIn("Hello", result)
        self.assertEqual(len(approval.calls), 2)

    def test_search_files_looks_inside_saved_emails(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            self.drop(ws, "a.msg", make_msg("Budget", text="the ACAS scan is due Friday"))
            self.drop(ws, "b.msg", make_msg("Other", text="nothing here"))
            result = toolset.search.search_files(".", "ACAS scan")
        self.assertIn("a.msg", result)
        self.assertNotIn("b.msg", result)


class PageTests(unittest.TestCase):
    EVIL = r'''<html><head><title>T</title><meta http-equiv="refresh" content="0;url=http://evil/"><link rel="stylesheet" href="http://evil/x.css">
<base href="http://evil/"><style>p{color:red} @import "http://evil/a.css";</style><style>p.MsoNormal{margin:0in}</style>
<style>div{background:u\72l(//evil/x)}</style><script>alert(1)</script></head>
<body background="\\evil\share\bg.png" onload="x()"><p class="MsoNormal" style="mso-list:l0 level1 lfo1;margin-left:.5in" onclick="x()">Hello &amp; <b>bold</b> caf&eacute;</p>
<img src="\\evil\share\a.png"><img src="http://evil/track.gif" width=1 height=1><img src="file:///c:/x.png"><img src="cid:IMG1@x" width="50" height="20">
<a href="javascript:alert(1)">js</a> <a href="https://example.com/a?b=1&c=2">ok</a> <a href="file://evil/x">f</a>
<p style="background:url(http://evil/p.png)">styled</p><table border="1"><tr><td bgcolor="#ff0000" width="50%">cell</td></tr></table>
<!--[if gte vml 1]><v:shape><v:imagedata src="\\evil\x"/></v:shape><![endif]--><![if !vml]><span>fallback</span><![endif]>
<object data="\\evil\o"><p>inside object</p></object><iframe src="http://evil/"></iframe><embed src="http://evil/e">after embed
<svg><image href="http://evil/s"/></svg><form action="http://evil/"><input name=a value="v"></form>
<p style="x:expression(alert(1))">e</p><div style='behavior:url(x.htc)'>b</div><xml><o:x>secret</o:x></xml>
<p STYLE="color:blue" SRC="http://evil/">case</p><video src="http://evil/v">v</video><p>end</p></body></html>'''

    def page(self, html, images=None, **msg):
        base = {"subject": "S", "from": "A <a@example.mil>", "to": "B", "cc": "", "sent": None, "html": html, "text": ""}
        return toolset.emailpdf._email_page({**base, **msg}, images or {}, [])

    def test_words_own_field_properties_are_taken_out_and_the_rest_of_the_style_is_kept(self):
        html = ('<p style="mso-element:field-begin;color:red">a</p><span style="MSO-FIELD-CODE: INCLUDEPICTURE x ;margin-left:1in">b</span>'
                '<p style="mso-margin-top-alt:auto;mso-field-lock:yes;mso-list:l0 level1;font-size:11pt">c</p>')
        page, _ = self.page(html)
        low = page.lower()
        for gone in ("mso-element", "mso-field", "includepicture", "mso-list"):
            self.assertNotIn(gone, low, gone)
        for kept in ("color:red", "margin-left:1in", "mso-margin-top-alt:auto", "font-size:11pt"):
            self.assertIn(kept, low, kept)

    def test_nothing_that_fetches_or_runs_reaches_word(self):
        page, left_out = self.page(self.EVIL, {"img1@x": "image1.png"})
        low = page.lower()
        for bad in ("evil", "javascript", "<script", "alert", "onload", "onclick", "expression", "behavior", "file:", "secret",
                    "mso-list", "\\\\", "@import", "<object", "<iframe", "<embed", "<svg", "<form", "<input", "<link", "<base",
                    "refresh", "inside object"):
            self.assertNotIn(bad, low, bad)
        self.assertEqual(left_out, 3)  # the three pictures that were not inside the email

    def test_the_look_and_the_text_are_kept(self):
        page, _ = self.page(self.EVIL, {"img1@x": "image1.png"})
        for kept in ('<p class="MsoNormal" style="margin-left:.5in">Hello &amp; <b>bold</b> caf&#233;</p>',
                     '<img src="image1.png" width="50" height="20">', '<a href="https://example.com/a?b=1&amp;c=2">ok</a>',
                     '<td bgcolor="#ff0000" width="50%">cell</td>', "<style>p.MsoNormal{margin:0in}</style>",
                     "<span>fallback</span>", "after embed", '<p style="color:blue">case</p>', "<p>end</p>"):
            self.assertIn(kept, page)

    def test_a_picture_is_placed_only_from_the_files_eustace_wrote(self):
        page, left_out = self.page('<img src="cid:other"><img src="image1.png"><img src="cid:a&quot; onerror=&quot;x">',
                                   {"known": "image1.png"})
        self.assertNotIn("<img", page)
        self.assertEqual(left_out, 3)

    def test_the_heading_lists_who_when_and_what_was_attached_and_is_escaped(self):
        sent = datetime(2026, 11, 30, 14, 5)
        page, _ = toolset.emailpdf._email_page({"subject": "<b>Q&A</b> 日本", "from": 'X "Y" <x@example.mil>', "to": "A; B", "cc": "",
                                   "sent": sent, "html": "<p>hi</p>", "text": ""}, {}, ["a.pdf", "<i>.docx"])
        self.assertIn("&lt;b&gt;Q&amp;A&lt;/b&gt; &#26085;&#26412;", page)
        self.assertIn("Monday, November 30, 2026 2:05 PM", page)
        self.assertIn("a.pdf; &lt;i&gt;.docx", page)
        self.assertNotIn("Cc:", page)
        self.assertTrue(page.isascii())

    def test_plain_text_and_empty_emails(self):
        page, _ = self.page(None, text="Line 1\r\n  indented <tag>\r\n\r\nLine 4")
        self.assertIn("Line 1<br>\n&nbsp;&nbsp;indented &lt;tag&gt;<br>\n<br>\nLine 4", page)
        self.assertIn("no text", self.page("<html><body><p>&nbsp;</p></body></html>")[0])
        # HTML that is nothing but dropped parts falls back to the text
        self.assertIn("the words", self.page("<title>never closed", text="the words")[0])


class NameTests(unittest.TestCase):
    def test_names_windows_accepts(self):
        self.assertEqual(toolset.emailpdf._safe_file_stem('RE: a/b\\c <d> "e" | f? *g*\t\n.. '), "RE a b c d e f g")
        self.assertEqual(toolset.emailpdf._safe_file_stem("x" * 300, 20), "x" * 20)
        self.assertEqual(toolset.emailpdf._safe_file_stem("CON"), "CON_")
        self.assertEqual(toolset.emailpdf._safe_file_stem("nul.txt"), "nul.txt_")
        self.assertEqual(toolset.emailpdf._safe_file_stem(" ... "), "")

    def test_attachments_that_can_run_are_refused_even_behind_a_second_extension(self):
        for name in ("setup.exe", "invoice.pdf.exe", "photo.jpg.lnk", "run.PS1", "a.js ", "macro.vbs.", "x.iso", "notes.exe.txt",
                     "README", "tool.appinstaller", "desk.RDP", "query.iqy", "sheet.slk", "addin.vsto"):
            self.assertIsNotNone(toolset.emailpdf._attachment_refusal(name), name)
        for name in ("report.pdf", "data.v2.xlsx", "slides.pptx", "scan.jpeg", "old.msg"):
            self.assertIsNone(toolset.emailpdf._attachment_refusal(name), name)


class EmailsToPdfTests(MailCase):
    def test_a_folder_of_emails_becomes_dated_pdfs_after_one_question(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval) as (ws, _):
            mail = os.path.join(ws, "mail")
            self.drop(mail, "a.msg", make_msg("RE: Budget / FY27?"))
            self.drop(mail, "b.msg", make_msg("Leave plan", sent=None))
            with open(os.path.join(mail, "notes.txt"), "w") as f:
                f.write("not an email")
            result = toolset.emailpdf.emails_to_pdf("mail")
            stamp = SENT.astimezone().strftime("%Y-%m-%d %H%M")
            made = [n for n in listing(mail) if n.endswith(".pdf")]
            self.assertEqual(made, sorted([f"{stamp} - RE Budget FY27.pdf", "Leave plan.pdf"]))
            self.assertTrue(os.path.exists(os.path.join(mail, "a.msg")))  # the emails are left where they were
            with open(os.path.join(mail, "Leave plan.pdf"), "rb") as f:
                self.assertTrue(f.read().startswith(b"%PDF"))
        self.assertIn("Success: 2 PDFs", result)
        self.assertEqual(len(approval.calls), 1)
        self.assertIn("Save 2 emails as PDF", approval.calls[0][0])
        self.assertIn("Leave plan.pdf", approval.calls[0][1])
        self.assertEqual((self.word_started, self.word_quit), (1, 1))
        self.assertEqual(self.pages[0]["kind"], 17)
        self.assertNotIn("Hello", result)  # the text of an email never goes back to the model

    def test_no_means_nothing_is_written_and_word_never_starts(self):
        with sandbox(approval=RecordingApproval(default=False)) as (ws, _):
            self.drop(ws, "a.msg", make_msg())
            result = toolset.emailpdf.emails_to_pdf(".")
            self.assertEqual([n for n in listing(ws) if n.endswith(".pdf")], [])
        self.assertIn("did NOT approve", result)
        self.assertEqual(self.word_started, 0)

    def test_auto_mode_saves_without_asking_and_undo_takes_the_pdfs_away(self):
        approval = RecordingApproval(True)  # the one yes is for the undo
        saved_turn = security.checkpoints._TURN["id"]
        with sandbox(approval=approval) as (ws, _):
            security.permissions.PERMISSION_MODE = "auto"
            security.checkpoints._TURN["id"] += 1
            try:
                self.drop(ws, "a.msg", make_msg())
                self.assertIn("Success", toolset.emailpdf.emails_to_pdf("a.msg"))
                self.assertEqual(approval.calls, [])
                self.assertEqual(len([n for n in listing(ws) if n.endswith(".pdf")]), 1)
                security.checkpoints._finalize_checkpoints(security.checkpoints._TURN["id"])
                self.assertIsNotNone(security.checkpoints.undo_last_turn())
            finally:
                security.checkpoints._TURN["id"] = saved_turn
            self.assertEqual([n for n in listing(ws) if n.endswith(".pdf")], [])
            self.assertTrue(os.path.exists(os.path.join(ws, "a.msg")))

    def test_an_existing_pdf_and_two_emails_with_one_subject_never_collide(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            for name in ("a.msg", "b.msg"):
                self.drop(ws, name, make_msg("Same", sent=None))
            with open(os.path.join(ws, "Same.pdf"), "wb") as f:
                f.write(b"mine")
            toolset.emailpdf.emails_to_pdf(".")
            self.assertEqual([n for n in listing(ws) if n.endswith(".pdf")], ["Same (1).pdf", "Same (2).pdf", "Same.pdf"])
            with open(os.path.join(ws, "Same.pdf"), "rb") as f:
                self.assertEqual(f.read(), b"mine")

    def test_inline_pictures_are_put_beside_the_page_and_the_working_folder_is_removed(self):
        atts = [{"name": "image001.png", "data": PNG, "cid": "logo@01", "hidden": True}]
        html = b'<p>Hi<img src="cid:logo@01"><img src="http://tracker.example/p.gif"></p>'
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            self.drop(ws, "a.msg", make_msg(html=html, attachments=atts))
            saved = tempfile.mkdtemp
            made = []
            tempfile.mkdtemp = lambda **kw: made.append(saved(**kw)) or made[-1]
            try:
                result = toolset.emailpdf.emails_to_pdf("a.msg")
            finally:
                tempfile.mkdtemp = saved
        self.assertEqual(self.pages[0]["folder"], ["email.htm", "image1.png"])
        self.assertIn('<img src="image1.png">', self.pages[0]["page"])
        self.assertNotIn("tracker", self.pages[0]["page"])
        self.assertIn("1 picture(s) linked from the web", result)
        self.assertTrue(made and not os.path.exists(made[0]))

    def test_attachments_are_saved_only_when_asked_and_never_the_kind_that_runs(self):
        atts = [{"name": "report.pdf", "data": b"%PDF report"}, {"name": "report.pdf", "data": b"%PDF second"},
                {"name": "update.pdf.exe", "data": b"MZ"}, {"name": "..\\..\\escape.txt", "data": b"x"},
                {"name": "FW thread", "method": 5}]
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval) as (ws, _):
            self.drop(ws, "a.msg", make_msg("Orders", sent=None, attachments=atts))
            plain = toolset.emailpdf.emails_to_pdf("a.msg")
            self.assertEqual(listing(ws), ["Orders.pdf", "a.msg"])
            self.assertNotIn("attachment", plain.lower())
            result = toolset.emailpdf.emails_to_pdf("a.msg", save_attachments=True)
            folder = os.path.join(ws, "Orders (1) attachments")
            self.assertEqual(listing(folder), ["escape.txt", "report (1).pdf", "report.pdf"])
            with open(os.path.join(folder, "report (1).pdf"), "rb") as f:
                self.assertEqual(f.read(), b"%PDF second")
            self.assertEqual(listing(ws), ["Orders (1) attachments", "Orders (1).pdf", "Orders.pdf", "a.msg"])
        self.assertIn("3 attachment(s) saved", result)
        self.assertIn("update.pdf.exe (a file type that can run code)", result)
        self.assertIn("FW thread (it is another email or an embedded object)", result)
        self.assertIn("3 attachments will be saved", approval.calls[1][1])
        self.assertIn("report.pdf; report.pdf; update.pdf.exe", self.pages[1]["page"])  # the heading lists them all

    def test_one_bad_email_does_not_stop_the_rest(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            self.drop(ws, "a.msg", make_msg("Good", sent=None))
            with open(os.path.join(ws, "b.msg"), "wb") as f:
                f.write(b"not an email")
            self.drop(ws, "c.msg", make_msg("Health", sent=None, text="see the HIPAA release"))
            self.drop(ws, "medical_record_smith.msg", make_msg("Other", sent=None))
            result = toolset.emailpdf.emails_to_pdf(".")
            self.assertEqual([n for n in listing(ws) if n.endswith(".pdf")], ["Good.pdf"])
        self.assertIn("Success: 1 PDF ", result)
        self.assertIn("b.msg: not an Outlook .msg file", result)
        self.assertIn("c.msg: it contains PHI markers", result)

    def test_word_failing_is_reported_and_leaves_nothing_behind(self):
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            self.drop(ws, "a.msg", make_msg())
            self.word_error = RuntimeError("Word said no")
            result = toolset.emailpdf.emails_to_pdf("a.msg")
            self.assertEqual(listing(ws), ["a.msg"])
        self.assertIn("Error: no PDF was made", result)
        self.assertIn("Word said no", result)
        self.assertEqual(self.word_quit, 1)

    def test_word_that_cannot_start_stops_the_whole_job_with_one_message(self):
        def no_word():
            raise RuntimeError("class not registered")
        toolset.emailpdf._start_word = no_word
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            self.drop(ws, "a.msg", make_msg())
            result = toolset.emailpdf.emails_to_pdf("a.msg")
            self.assertEqual(listing(ws), ["a.msg"])
        self.assertIn("Word is needed", result)
        self.assertIn("class not registered", result)

    def test_a_name_the_secrets_patterns_refuse_skips_that_email_or_attachment_only(self):
        atts = [{"name": "client_secret.docx", "data": b"x"}, {"name": "agenda.docx", "data": b"y"}, {"name": "tool.py", "data": b"z"}]
        with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
            self.drop(ws, "a.msg", make_msg("Secret Santa", sent=None))
            self.drop(ws, "b.msg", make_msg("Agenda", sent=None, attachments=atts))
            result = toolset.emailpdf.emails_to_pdf(".", save_attachments=True)
            self.assertEqual(listing(ws), ["Agenda attachments", "Agenda.pdf", "a.msg", "b.msg"])
            self.assertEqual(listing(os.path.join(ws, "Agenda attachments")), ["agenda.docx"])
        self.assertIn("a.msg: the file name made from its subject matches a protected pattern", result)
        self.assertIn("client_secret.docx (a protected file name)", result)
        self.assertIn("tool.py (a file type that can run code)", result)

    def test_what_cannot_work_is_said_before_anything_is_asked(self):
        approval = RecordingApproval(default=True)
        with sandbox(approval=approval) as (ws, _):
            os.makedirs(os.path.join(ws, "empty"))
            self.assertIn("drag the emails from Outlook", toolset.emailpdf.emails_to_pdf("empty"))
            self.assertIn("does not exist", toolset.emailpdf.emails_to_pdf("nowhere"))
            with open(os.path.join(ws, "a.txt"), "w") as f:
                f.write("x")
            self.assertIn("reads .msg files", toolset.emailpdf.emails_to_pdf("a.txt"))
            self.drop(ws, "a.msg", make_msg())
            self.assertIn("Security Error", toolset.emailpdf.emails_to_pdf("a.msg", output_folder="my secrets"))
        self.assertEqual(approval.calls, [])
        self.assertEqual(self.word_started, 0)

    def test_a_missing_library_is_an_error_not_a_crash(self):
        def need(module, feature):
            raise toolset.files.ToolUnavailable(f"{feature} is unavailable on this machine (could not load '{module}')")
        toolset.files._need = need
        with sandbox(approval=RecordingApproval(default=True)):
            self.assertIn("unavailable on this machine", toolset.emailpdf.emails_to_pdf("."))

    def test_only_fifty_at_a_time_and_the_result_says_so(self):
        saved, toolset.emailpdf.MAX_EMAILS_PER_CALL = toolset.emailpdf.MAX_EMAILS_PER_CALL, 2
        try:
            with sandbox(approval=RecordingApproval(default=True)) as (ws, _):
                for n in range(3):
                    self.drop(ws, f"m{n}.msg", make_msg(f"Mail {n}", sent=None))
                result = toolset.emailpdf.emails_to_pdf(".")
                self.assertEqual([n for n in listing(ws) if n.endswith(".pdf")], ["Mail 0.pdf", "Mail 1.pdf"])
            self.assertIn("Only the first 2 of 3", result)
        finally:
            toolset.emailpdf.MAX_EMAILS_PER_CALL = saved

    def test_emails_outside_the_working_folder_and_dev_mode_each_ask_first(self):
        approval = RecordingApproval(default=False)
        with sandbox(approval=approval) as (ws, home):
            outside = os.path.join(os.path.dirname(ws), "elsewhere")
            self.drop(outside, "a.msg", make_msg())
            self.assertIn("outside the working directory", toolset.emailpdf.emails_to_pdf(outside))
            self.assertIn("outside the working directory", approval.calls[0][0])
            core.env.DEV_MODE = True
            self.drop(ws, "a.msg", make_msg())
            self.assertIn("public API", toolset.emailpdf.emails_to_pdf("a.msg"))
        self.assertEqual(self.word_started, 0)


class PrintTests(unittest.TestCase):
    def setUp(self):
        self.saved = toolset.outlook._get_outlook_ns, toolset.emailpdf._default_printer, core.env.DEV_MODE, security.permissions.PERMISSION_MODE
        self.printed = []
        case = self

        class Mail:
            def __init__(self, subject):
                self.Subject = subject

            def PrintOut(self):
                case.printed.append(self.Subject)

            @property
            def Body(self):
                raise AssertionError("the body of an email was read")

        class Selection:
            @property
            def Count(self):
                return len(case.selected)

            def Item(self, i):
                return case.selected[i - 1]

        self.selected = [Mail("Staff meeting")]
        self.app = types.SimpleNamespace(ActiveExplorer=lambda: types.SimpleNamespace(Selection=Selection()))
        self.ns = types.SimpleNamespace(GetItemFromID=lambda entry_id: Mail("By id " + entry_id))
        toolset.outlook._get_outlook_ns = lambda: (self.app, self.ns)
        toolset.emailpdf._default_printer = lambda: "Microsoft Print to PDF"

    def tearDown(self):
        toolset.outlook._get_outlook_ns, toolset.emailpdf._default_printer, core.env.DEV_MODE, security.permissions.PERMISSION_MODE = self.saved

    def test_the_selected_email_is_printed_after_a_yes(self):
        approval = RecordingApproval(True)
        with sandbox(approval=approval):
            result = toolset.emailpdf.print_email_to_pdf()
        self.assertEqual(self.printed, ["Staff meeting"])
        self.assertIn("Print to PDF: Staff meeting", approval.calls[0][0])
        self.assertIn("Save window", approval.calls[0][1])
        self.assertIn("does not know where it was saved", result)

    def test_an_entry_id_picks_the_email(self):
        with sandbox(approval=RecordingApproval(True)):
            toolset.emailpdf.print_email_to_pdf(" 00AB ")
        self.assertEqual(self.printed, ["By id 00AB"])

    def test_another_default_printer_prints_nothing_and_gives_the_setup(self):
        approval = RecordingApproval(default=True)
        for printer in (r"\\server\SCXP-PLANS-Color", "", RuntimeError("no spooler")):
            def default(p=printer):
                if isinstance(p, Exception):
                    raise p
                return p
            toolset.emailpdf._default_printer = default
            with sandbox(approval=approval):
                result = toolset.emailpdf.print_email_to_pdf()
            self.assertIn("Nothing was printed", result)
            self.assertIn("Set as default", result)
            self.assertIn("emails_to_pdf", result)
        self.assertEqual((self.printed, approval.calls), ([], []))

    def test_it_asks_every_time_even_in_auto_mode_and_a_no_prints_nothing(self):
        approval = RecordingApproval(default=False)
        with sandbox(approval=approval):
            security.permissions.PERMISSION_MODE = "auto"
            result = toolset.emailpdf.print_email_to_pdf()
        self.assertEqual(len(approval.calls), 1)
        self.assertEqual(self.printed, [])
        self.assertIn("declined", result)

    def test_none_or_several_selected_is_an_error(self):
        with sandbox(approval=RecordingApproval(default=True)):
            self.selected.clear()
            self.assertIn("select exactly one email", toolset.emailpdf.print_email_to_pdf())
            self.selected.extend([object(), object()])
            self.assertIn("2 are selected", toolset.emailpdf.print_email_to_pdf())
            self.app.ActiveExplorer = lambda: None
            self.app.Explorers = None
            self.assertIn("select exactly one email", toolset.emailpdf.print_email_to_pdf())
        self.assertEqual(self.printed, [])

    def test_dev_mode_asks_before_reading_the_selected_subject(self):
        approval = RecordingApproval(default=False)
        with sandbox(approval=approval):
            core.env.DEV_MODE = True
            self.assertIn("public API", toolset.emailpdf.print_email_to_pdf())
        self.assertEqual(self.printed, [])


class ApprovalCardTests(unittest.TestCase):
    def test_one_question_for_several_new_files_names_the_folder_and_the_count(self):
        with sandbox() as (ws, _):
            handler = security.paths.CLIApprovalHandler()
            handler.context = {"kind": "write", "target": ws, "command": None, "many": 3}
            handler._plain_card("Save 2 emails as PDF", "a.pdf\nb.pdf", "")
            shown = output()
        self.assertIn("Save these files?", shown)
        self.assertIn("3 new files", shown)
        self.assertIn("Nothing you have will be replaced", shown)


if __name__ == "__main__":
    unittest.main()
