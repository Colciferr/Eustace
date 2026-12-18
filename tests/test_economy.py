"""2.8.0: what keeps a day of use cheap. Reading a file in parts, searching by pattern, counting what is sent,
clearing old tool results, and summarizing the conversation before it grows too large."""
import json
import os
import unittest
from types import SimpleNamespace as NS

from _harness import ScriptedClient, RecordingApproval, sandbox, text, call, output, program_source
from eustace import agent, core, security, toolset, ui


def usage_chunk(prompt, completion, cached=None):
    """The last chunk of a stream that was asked for counts: no choices, only usage. cached: what a service that
    reports its cache adds (usage.prompt_tokens_details.cached_tokens)."""
    details = {} if cached is None else {"prompt_tokens_details": NS(cached_tokens=cached)}
    return NS(choices=[], usage=NS(prompt_tokens=prompt, completion_tokens=completion, **details))


class ApiRefusal(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status_code = status
        self.body = {"error": {"message": message}}


def write(ws, name, content, mode="w"):
    path = os.path.join(ws, name)
    with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8", "newline": ""})) as f:
        f.write(content)
    return path


def make_pdf(path, pages):
    """A real PDF with one line of text per page, built by hand (pypdf can read text but not write it)."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for words in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({words}) Tj ET"
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objects)} 0 R "
                       "/Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    with open(path, "wb") as f:
        f.write(out)


class Base(unittest.TestCase):
    def setUp(self):
        self.saved_usage = dict(agent.cost._USAGE)
        agent.cost._USAGE.update(requests=0, prompt=0, completion=0, turn_requests=0, turn_prompt=0, turn_completion=0,
                          real=False, cached=None, anchor_tokens=0, anchor_chars=0)
        self.saved_turn = dict(security.checkpoints._TURN)

    def tearDown(self):
        agent.cost._USAGE.clear()
        agent.cost._USAGE.update(self.saved_usage)
        security.checkpoints._TURN.clear()
        security.checkpoints._TURN.update(self.saved_turn)


class PagedReadTests(Base):
    LINES = [f"line {n} " + "x" * 40 for n in range(1, 1001)]   # 1,000 lines, about 50 characters each

    def test_a_short_file_comes_back_as_it_is(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            write(ws, "a.txt", "one\ntwo\n")
            self.assertEqual(toolset.files.read_file("a.txt"), "one\ntwo\n")
            write(ws, "empty.txt", "")
            self.assertEqual(toolset.files.read_file("empty.txt"), "")

    def test_a_long_file_stops_at_a_whole_line_and_says_how_to_go_on(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            write(ws, "big.txt", "\n".join(self.LINES) + "\n")
            first = toolset.files.read_file("big.txt")
        body, _, note = first.partition("\n... [")
        self.assertLessEqual(len(body), toolset.files.READ_DEFAULT_CHARS)
        shown = body.split("\n")
        self.assertEqual(shown, self.LINES[:len(shown)])            # whole lines only, no numbers
        self.assertIn(f"Showing lines 1-{len(shown)} of 1,000", note)
        self.assertIn(f"start_line={len(shown) + 1}", note)
        self.assertIn("only the part above was read", note)

    def test_whole_brings_a_long_file_in_one_call(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            write(ws, "mid.txt", "\n".join(self.LINES[:500]))          # about 25,000 characters
            self.assertIn("start_line=", toolset.files.read_file("mid.txt"))
            self.assertEqual(toolset.files.read_file("mid.txt", whole=True), "\n".join(self.LINES[:500]))
            write(ws, "big.txt", "\n".join(self.LINES))               # about 50,000: still in parts, larger ones
            part = toolset.files.read_file("big.txt", whole=True)
            self.assertIn("start_line=", part)
            self.assertLessEqual(len(part), agent.calls.MAX_TOOL_RESULT_CHARS)   # the loop must not cut the note off
            self.assertGreater(len(part), 2 * toolset.files.READ_DEFAULT_CHARS)

    def test_reading_on_by_line_reaches_every_line_exactly_once(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            write(ws, "big.txt", "\n".join(self.LINES))
            seen, start = [], 1
            for _ in range(20):
                part = toolset.files.read_file("big.txt", start_line=start)
                rows = [r for r in part.split("\n") if "│" in r]
                seen += [r.split("│ ", 1)[1] for r in rows]
                self.assertEqual(int(rows[0].split("│")[0]), start)   # numbered from where it was asked to start
                if "start_line=" not in part:
                    break
                start = int(part.split("start_line=")[1].split(" ")[0])
        self.assertEqual(seen, self.LINES)

    def test_a_range_is_numbered_and_says_what_it_is_part_of(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            write(ws, "big.txt", "\n".join(self.LINES))
            part = toolset.files.read_file("big.txt", start_line=812, end_line=814)
        self.assertEqual(part, " 812│ " + self.LINES[811] + "\n 813│ " + self.LINES[812] + "\n 814│ " + self.LINES[813]
                         + "\n[Lines 812-814 of 1,000.]")

    def test_lines_that_are_not_there_are_named(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            write(ws, "a.txt", "one\ntwo\n")
            self.assertIn("start_line 9 is past the end: there are 2 lines", toolset.files.read_file("a.txt", start_line=9))
            self.assertIn("end_line 1 is before start_line 2", toolset.files.read_file("a.txt", start_line=2, end_line=1))
            self.assertEqual(toolset.files.read_file("a.txt", start_line=2, end_line=99), "   2│ two\n[Lines 2-2 of 2.]")

    def test_one_line_longer_than_a_read_is_cut_and_says_so(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            write(ws, "wide.csv", "y" * 50_000)
            part = toolset.files.read_file("wide.csv")
        self.assertTrue(part.startswith("y" * toolset.files.READ_DEFAULT_CHARS + "\n... [Line 1 is longer than one read"))
        self.assertNotIn("start_line", part)
        with sandbox(approval=RecordingApproval()) as (ws, _):
            write(ws, "wide2.csv", "y" * 50_000 + "\nsecond\n")
            self.assertIn("The lines after it: start_line=2.", toolset.files.read_file("wide2.csv"))

    def test_page_and_sheet_parameters_are_refused_for_other_files(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            write(ws, "a.txt", "one\n")
            self.assertIn("'pages' is for PDF files", toolset.files.read_file("a.txt", pages="1"))
            self.assertIn("'sheet' and 'range' are for Excel files", toolset.files.read_file("a.txt", sheet="Data"))
            self.assertIn("'sheet' and 'range' are for Excel files", toolset.files.read_file("a.txt", range="A1:B2"))

    def test_the_phi_block_covers_a_read_by_lines(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            write(ws, "notes.txt", "\n".join(["fine"] * 50 + ["Patient Diagnosis: x"]))
            self.assertIn("Security Policy Block", toolset.files.read_file("notes.txt", start_line=1, end_line=2))

    def test_page_ranges(self):
        self.assertEqual(toolset.files._parse_pages("3-7", 30), [3, 4, 5, 6, 7])
        self.assertEqual(toolset.files._parse_pages("12", 30), [12])
        self.assertEqual(toolset.files._parse_pages("1-2, 9, 2", 30), [1, 2, 9])
        self.assertEqual(toolset.files._parse_pages("28-99", 30), [28, 29, 30])     # past the end: as far as it goes
        for bad in ("x", "3-", "7-3", "0", "1;2"):
            with self.assertRaises(ValueError):
                toolset.files._parse_pages(bad, 30)
        with self.assertRaisesRegex(ValueError, "30 pages; there is no page 31"):
            toolset.files._parse_pages("31", 30)
        self.assertEqual(toolset.files._page_spans([1, 2, 3, 9, 11, 12]), "1-3,9,11-12")

    def test_a_pdf_is_read_by_page(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            make_pdf(os.path.join(ws, "reg.pdf"), [f"words of page {n}" for n in range(1, 7)])
            whole = toolset.files.read_file("reg.pdf")
            self.assertIn("PDF Pages: 6", whole)
            for n in range(1, 7):
                self.assertIn(f"--- Page {n} ---\nwords of page {n}", whole)
            some = toolset.files.read_file("reg.pdf", pages="2-3")
            self.assertIn("words of page 2", some)
            self.assertIn("words of page 3", some)
            self.assertNotIn("words of page 1", some)
            self.assertNotIn("words of page 4", some)
            self.assertIn("there is no page 9", toolset.files.read_file("reg.pdf", pages="9"))
            self.assertIn("is not a page range", toolset.files.read_file("reg.pdf", pages="two"))

    def test_a_long_pdf_stops_at_a_page_and_names_the_pages_left(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            make_pdf(os.path.join(ws, "reg.pdf"), [f"page {n} " + "w" * 60 for n in range(1, 11)])
            part = toolset.files.read_file("reg.pdf", max_chars=260)
            self.assertIn("--- Page 2 ---", part)
            self.assertNotIn("--- Page 4 ---", part)
            left = part.split('pages="')[1].split('"')[0]
            self.assertIn(f"of 10: only the part above was read", part)
            rest = toolset.files.read_file("reg.pdf", pages=left, max_chars=100_000)
            shown = [n for n in range(1, 11) if f"--- Page {n} ---" in part] + [n for n in range(1, 11) if f"--- Page {n} ---" in rest]
            self.assertEqual(shown, list(range(1, 11)))                 # every page once, across the two reads

    def test_excel_by_sheet_and_range(self):
        import openpyxl
        with sandbox(approval=RecordingApproval()) as (ws, _):
            wb = openpyxl.Workbook()
            first = wb.active
            first.title = "Summary"
            first.append(["total", 3])
            data = wb.create_sheet("Data")
            for n in range(1, 801):
                data.append([f"item {n}", n, n * 2])
            wb.save(os.path.join(ws, "t.xlsx"))
            overview = toolset.files.read_file("t.xlsx", max_chars=1_000_000)
            self.assertIn("### Sheet: Summary", overview)
            self.assertIn("item 500 | 500 | 1000", overview)
            self.assertNotIn("item 501", overview)                      # the overview stops at 500 rows a sheet
            self.assertIn('sheet="Data"', overview)                     # and says how to read further
            part = toolset.files.read_file("t.xlsx", sheet="data", range="A600:B602")
            self.assertEqual(part, "### Sheet: Data (range A600:B602)\nR600: item 600 | 600\nR601: item 601 | 601\nR602: item 602 | 602")
            self.assertIn("R1: total | 3", toolset.files.read_file("t.xlsx", range="A1:B1"))   # no sheet named: the first
            self.assertIn("item 800", toolset.files.read_file("t.xlsx", sheet="Data", max_chars=1_000_000))
            self.assertIn("no sheet named 'Nope'. Sheets: Summary, Data", toolset.files.read_file("t.xlsx", sheet="Nope"))
            self.assertIn("is not a cell range", toolset.files.read_file("t.xlsx", sheet="Data", range="what"))
            cut = toolset.files.read_file("t.xlsx", sheet="Data")
            self.assertIn('start_line=', cut)
            self.assertIn('and sheet="Data"', cut)                      # the next call must name the sheet again

    def test_edit_file_ignores_line_numbers_copied_from_a_numbered_read(self):
        with sandbox(approval=RecordingApproval(True, True)) as (ws, _):
            path = write(ws, "a.txt", "alpha\nbeta\ngamma\n")
            shown = toolset.files.read_file("a.txt", start_line=2, end_line=3)
            old = "\n".join(shown.split("\n")[:2])                      # "   2│ beta\n   3│ gamma"
            self.assertIn("│", old)
            self.assertIn("Success", toolset.textio.edit_file("a.txt", old_text=old, new_text="   2│ BETA\n   3│ gamma"))
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "alpha\nBETA\ngamma\n")
            # text that really has such a prefix is still found as it is
            write(ws, "b.txt", "  12│ kept\n")
            self.assertIn("Success", toolset.textio.edit_file("b.txt", old_text="  12│ kept", new_text="x"))


class SearchTests(Base):
    def files(self, ws):
        write(ws, "a.txt", "alpha\nTicket AB-1234 opened\nbeta\ngamma\nticket ab-9 closed\ndelta\n")
        write(ws, "b.txt", "nothing here\n")

    def test_a_pattern_finds_what_plain_text_cannot(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            self.files(ws)
            found = toolset.search.search_files(query=r"AB-\d{4}", regex=True)
        self.assertIn("Match: a.txt", found)
        self.assertIn("L2: Ticket AB-1234 opened", found)
        self.assertNotIn("L5", found)
        self.assertNotIn("b.txt", found)

    def test_a_pattern_that_is_not_valid_is_explained_to_the_model(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            self.files(ws)
            self.assertIn("is not a valid regular expression", toolset.search.search_files(query="(unclosed", regex=True))
            self.assertIn("No matches found", toolset.search.search_files(query="(unclosed"))   # as plain text it is just text

    def test_case_is_ignored_unless_asked(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            self.files(ws)
            loose = toolset.search.search_files(query="ticket")
            exact = toolset.search.search_files(query="ticket", case_sensitive=True)
            pattern = toolset.search.search_files(query="^ticket", regex=True, case_sensitive=True)
        self.assertIn("L2:", loose)
        self.assertIn("L5:", loose)
        self.assertNotIn("L2:", exact)
        self.assertIn("L5: ticket ab-9 closed", exact)
        self.assertNotIn("L2:", pattern)
        self.assertIn("L5:", pattern)

    def test_context_lines_surround_a_hit_and_are_not_repeated(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            self.files(ws)
            found = toolset.search.search_files(query="beta", context_lines=1)
            both = toolset.search.search_files(query="ticket", context_lines=2)
            many = toolset.search.search_files(query="beta", context_lines=99)
        self.assertIn("  L2- Ticket AB-1234 opened\n  L3: beta\n  L4- gamma", found)
        rows = [r for r in both.split("\n") if r.startswith("  L")]
        self.assertEqual([r.split(" ")[2][:3] for r in rows], ["L1-", "L2:", "L3-", "L4-", "L5:", "L6-"][:len(rows)])
        self.assertEqual(len(rows), len(set(rows)))
        self.assertNotIn("L9", many)
        self.assertEqual(len([r for r in many.split("\n") if r.startswith("  L")]), 6)   # 5 either side at most, 6 lines exist

    def test_hits_carry_the_line_numbers_read_file_counts(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            write(ws, "log.txt", "\n".join(f"row {n}" for n in range(1, 301)) + "\nNEEDLE here\n")
            found = toolset.search.search_files(query="needle")
            n = int(found.split("  L")[1].split(":")[0])
            self.assertIn("NEEDLE here", toolset.files.read_file("log.txt", start_line=n, end_line=n))

    def test_a_very_long_line_is_matched_as_plain_text_only(self):
        with sandbox(approval=RecordingApproval()) as (ws, _):
            write(ws, "wide.txt", "a" * (toolset.search.REGEX_MAX_LINE_CHARS + 1) + " AB-1234\n")
            self.assertIn("No matches found", toolset.search.search_files(query=r"AB-\d{4}", regex=True))
            self.assertIn("Match: wide.txt", toolset.search.search_files(query="AB-1234", regex=True))

    def test_a_search_that_runs_too_long_returns_what_it_has_and_says_so(self):
        saved = toolset.search.SEARCH_DEADLINE_SECONDS
        with sandbox(approval=RecordingApproval()) as (ws, _):
            self.files(ws)
            try:
                toolset.search.SEARCH_DEADLINE_SECONDS = -1
                found = toolset.search.search_files(query="ticket")
            finally:
                toolset.search.SEARCH_DEADLINE_SECONDS = saved
        self.assertIn("the search was stopped after", found)
        self.assertIn("not complete", found)


class UsageTests(Base):
    def turn(self, client, home_config=None):
        with sandbox(client=client, approval=RecordingApproval()) as (ws, home):
            if home_config:
                with open(os.path.join(home, "config.json"), "w", encoding="utf-8") as f:
                    json.dump(home_config, f)
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]
            agent.loop.run_agent_turn(messages)
            try:
                with open(os.path.join(home, "config.json"), encoding="utf-8") as f:
                    config = json.load(f)
            except OSError:
                config = {}
            return messages, config, output()

    def test_the_services_counts_are_asked_for_kept_and_remembered(self):
        client = ScriptedClient([text("Hello"), usage_chunk(5200, 12)])
        messages, config, _ = self.turn(client)
        self.assertEqual(client.requests[0]["stream_options"], {"include_usage": True})
        self.assertEqual(messages[-1]["content"], "Hello")              # the count chunk is not part of the reply
        self.assertEqual((agent.cost._USAGE["prompt"], agent.cost._USAGE["completion"], agent.cost._USAGE["requests"]), (5200, 12, 1))
        self.assertTrue(agent.cost._USAGE["real"])
        self.assertEqual(config["usage_counts"], {core.models.MODEL: True})

    def test_a_service_that_sends_no_counts_is_not_asked_again(self):
        client = ScriptedClient([text("Hello")], [text("again")])
        with sandbox(client=client, approval=RecordingApproval()) as (ws, home):
            messages = [{"role": "system", "content": "s" * 400}, {"role": "user", "content": "hi"}]
            agent.loop.run_agent_turn(messages)
            messages.append({"role": "user", "content": "more"})
            agent.loop.run_agent_turn(messages)
            with open(os.path.join(home, "config.json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f)["usage_counts"], {core.models.MODEL: False})
        self.assertIn("stream_options", client.requests[0])
        self.assertNotIn("stream_options", client.requests[1])
        self.assertFalse(agent.cost._USAGE["real"])
        self.assertEqual(agent.cost._USAGE["requests"], 2)
        self.assertGreater(agent.cost._USAGE["prompt"], 2 * agent.cost._tools_tokens(agent.groups.tools_for(messages)))   # estimated, tool list included

    def test_a_service_that_refuses_the_ask_gets_the_request_again_without_it(self):
        client = ScriptedClient(ApiRefusal(400, "Unknown field: stream_options"), [text("Hello")])
        messages, config, shown = self.turn(client)
        self.assertEqual(messages[-1]["content"], "Hello")
        self.assertNotIn("Error", shown)
        self.assertIn("stream_options", client.requests[0])
        self.assertNotIn("stream_options", client.requests[1])
        self.assertEqual(config["usage_counts"], {core.models.MODEL: False})
        self.assertEqual(agent.cost._USAGE["requests"], 2)

    def test_a_locked_key_or_a_used_up_quota_is_never_retried(self):
        for status in (401, 403, 429):
            client = ScriptedClient(ApiRefusal(status, "no"))
            messages, config, shown = self.turn(client)
            self.assertEqual(len(client.requests), 1, status)
            self.assertNotIn("usage_counts", config)

    def test_a_reply_stopped_partway_still_counts_what_was_sent(self):
        def stop():
            yield text("Hel")
            raise KeyboardInterrupt
        client = ScriptedClient(stop)
        with sandbox(client=client, approval=RecordingApproval()):
            messages = [{"role": "system", "content": "s" * 4000}, {"role": "user", "content": "hi"}]
            agent.loop.run_agent_turn(messages)
        self.assertEqual(agent.cost._USAGE["requests"], 1)
        self.assertGreater(agent.cost._USAGE["prompt"], 1000)

    def test_a_refusal_for_another_reason_is_not_blamed_on_the_ask(self):
        client = ScriptedClient(ApiRefusal(400, "bad history"), ApiRefusal(400, "bad history"))
        messages, config, shown = self.turn(client)
        self.assertIn("bad history", shown)
        self.assertNotIn("usage_counts", config)                        # still not known: asked again next time

    def test_once_known_a_refusal_is_not_retried(self):
        client = ScriptedClient(ApiRefusal(400, "bad history"))
        messages, config, shown = self.turn(client, {"usage_counts": {core.models.MODEL: True}})
        self.assertEqual(len(client.requests), 1)
        self.assertIn("bad history", shown)

    def test_the_size_shown_starts_from_the_services_count(self):
        client = ScriptedClient([text("Hello"), usage_chunk(40_000, 10)])
        with sandbox(client=client, approval=RecordingApproval()):
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]
            self.assertLess(ui.commands._estimate_tokens(messages), 5)         # a few characters: nothing measured yet
            agent.loop.run_agent_turn(messages)
            after = ui.commands._estimate_tokens(messages)
            self.assertTrue(40_000 <= after <= 40_010, after)          # the count, plus the short reply
            messages.append({"role": "user", "content": "x" * 4000})
            self.assertAlmostEqual(ui.commands._estimate_tokens(messages), after + 1000, delta=2)
            self.assertEqual(ui.commands._tokens_label(84_000), "~84.0k / 100k tokens")

    def test_cost_says_what_was_used_and_what_takes_up_room(self):
        big = "z" * 1500
        client = ScriptedClient([call("read_file", '{"path": "a.txt"}', id="c1")], [text("done"), usage_chunk(900, 4)])
        with sandbox(client=client, approval=RecordingApproval()) as (ws, home):
            write(ws, "a.txt", big)
            with open(os.path.join(home, "config.json"), "w", encoding="utf-8") as f:
                json.dump({"usage_counts": {core.models.MODEL: True}}, f)
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "read it"}]
            agent.loop.run_agent_turn(messages)
            ui.commands._cmd_cost({"messages": messages}, "")
            shown = " ".join(output().split())
        self.assertIn("Last request you made: 2 requests to the model", shown)
        self.assertIn("Since Eustace started: 2 requests to the model", shown)
        self.assertIn("1.5k characters result of read_file(a.txt)", shown)
        self.assertIn("Token counts are the service's own", shown)
        self.assertIn("/cost", ui.tips.COMMANDS)


    def cost_after(self, *usages):
        client = ScriptedClient(*[[text("ok"), u] for u in usages])
        with sandbox(client=client, approval=RecordingApproval()):
            for _ in usages:
                agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}])
            ui.commands._cmd_cost({"messages": [{"role": "system", "content": "s"}]}, "")
            return " ".join(output().split())

    def test_cost_shows_what_the_service_read_from_its_cache(self):
        shown = self.cost_after(usage_chunk(1000, 5, cached=0), usage_chunk(3000, 5, cached=3000))
        self.assertIn("The service read 3.0k of the tokens sent since Eustace started from its cache (75%).", shown)
        self.assertEqual(agent.cost._USAGE["cached"], 3000)

    def test_a_service_that_says_nothing_of_a_cache_is_named_as_such(self):
        shown = self.cost_after(usage_chunk(1000, 5), usage_chunk(1000, 5))
        self.assertIn("The service has not said whether it reads any of this from its cache.", shown)
        self.assertIsNone(agent.cost._USAGE["cached"])

    def test_a_cache_count_of_zero_is_an_answer_and_a_wrong_one_is_not(self):
        self.assertIn("read 0 of the tokens sent", self.cost_after(usage_chunk(1000, 5, cached=0)))
        for wrong in (-1, "900", True, 2.5):
            with self.subTest(wrong=wrong):
                agent.cost._USAGE.update(cached=None, prompt=0)
                self.assertIn("has not said", self.cost_after(usage_chunk(1000, 5, cached=wrong)))
        agent.cost._USAGE.update(cached=None, prompt=0)
        self.cost_after(usage_chunk(1000, 5, cached=5000))
        self.assertEqual(agent.cost._USAGE["cached"], 1000)                     # never more than was sent

    def test_the_cache_count_is_read_from_a_plain_dict_too(self):
        self.assertEqual(agent.cost._cached_tokens(NS(prompt_tokens_details={"cached_tokens": 7})), 7)
        self.assertIsNone(agent.cost._cached_tokens(NS(prompt_tokens_details=None)))
        self.assertIsNone(agent.cost._cached_tokens(None))

    def test_estimated_counts_say_nothing_about_a_cache(self):
        client = ScriptedClient([text("ok")])
        with sandbox(client=client, approval=RecordingApproval()):
            agent.loop.run_agent_turn([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}])
            ui.commands._cmd_cost({"messages": []}, "")
            self.assertNotIn("cache", output())


class ClearingTests(Base):
    BIG = "\n".join(f"row {n} " + "q" * 30 for n in range(200))        # about 7,500 characters

    def test_a_large_result_is_cleared_once_the_request_is_answered_but_not_before(self):
        client = ScriptedClient([call("read_file", '{"path": "big.txt"}', id="c1")], [text("It has 200 rows.")])
        with sandbox(client=client, approval=RecordingApproval()) as (ws, home):
            write(ws, "big.txt", self.BIG)
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "how many rows"}]
            agent.loop.run_agent_turn(messages)
            # while the request was being answered, the model had the whole result
            self.assertEqual(client.requests[1]["messages"][-1]["content"], self.BIG)
            note = messages[3]["content"]
            self.assertLess(len(note), 300)
            self.assertIn("read_file(big.txt)", note)
            self.assertIn(f"{len(self.BIG):,} characters", note)
            self.assertIn("Call it again if you need what it said", note)
            self.assertEqual(messages[-1]["content"], "It has 200 rows.")
            with open(os.path.join(home, "sessions", agent.sessions.AUTOSAVE_NAME + ".results.jsonl"), encoding="utf-8") as f:
                kept = [json.loads(line) for line in f]
            self.assertEqual([(k["tool"], k["result"]) for k in kept], [("read_file", self.BIG)])   # nothing is lost
            self.assertEqual(agent.trim.clear_old_results(messages, 9), 0)     # and nothing is cleared twice

    def test_small_results_and_skill_instructions_stay(self):
        messages = [
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "a", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "s.txt"}'}},
                {"id": "b", "type": "function", "function": {"name": "load_skill", "arguments": '{"name": "memo"}'}}]},
            {"role": "tool", "tool_call_id": "a", "content": "x" * agent.trim.CLEAR_RESULT_CHARS},
            {"role": "tool", "tool_call_id": "b", "content": "y" * 9000},
        ]
        with sandbox():
            self.assertEqual(agent.trim.clear_old_results(messages, 1), 0)
        self.assertEqual(len(messages[2]["content"]), 9000)

    def test_what_cannot_be_fetched_again_keeps_its_start_and_end(self):
        out = "START" + "m" * 19000 + "END"
        messages = [
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "a", "type": "function", "function": {"name": "run_powershell", "arguments": '{"command": "Get-ChildItem"}'}}]},
            {"role": "tool", "tool_call_id": "a", "content": out},
        ]
        with sandbox():
            saved = agent.trim.clear_old_results(messages, 4)
            again = agent.trim.clear_old_results(messages, 5)
        kept = messages[1]["content"]
        self.assertTrue(kept.startswith("START") and kept.endswith("END"))
        self.assertIn("cleared after request 4", kept)
        self.assertLessEqual(len(kept), agent.trim.CLEAR_ONCE_CHARS)
        self.assertEqual(saved, len(out) - len(kept))
        self.assertEqual(again, 0)

    def test_a_pasted_email_or_a_drafted_one_stays_whole(self):
        """Neither can be fetched again: the clipboard changes, and a draft's text cannot be read back from Outlook."""
        email, draft = "e" * 6000, json.dumps({"subject": "Re: plan", "body": "d" * 6000})
        messages = [
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "a", "type": "function", "function": {"name": "read_clipboard", "arguments": "{}"}},
                {"id": "b", "type": "function", "function": {"name": "create_draft_email", "arguments": draft}}]},
            {"role": "tool", "tool_call_id": "a", "content": email},
            {"role": "tool", "tool_call_id": "b", "content": "Draft opened"},
        ]
        with sandbox():
            self.assertEqual(agent.trim.clear_old_results(messages, 1), 0)
        self.assertEqual(messages[1]["content"], email)
        self.assertEqual(messages[0]["tool_calls"][1]["function"]["arguments"], draft)

    def test_text_a_call_wrote_is_cleared_from_the_call_and_the_call_stays_valid(self):
        body = "p" * 6000
        args = json.dumps({"path": "memo.txt", "content": body})
        signed = {"id": "s", "type": "function", "function": {"name": "write_file", "arguments": args},
                  "extra_content": {"google": {"thought_signature": "abc"}}}
        messages = [
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "w", "type": "function", "function": {"name": "write_file", "arguments": args}}, signed]},
            {"role": "tool", "tool_call_id": "w", "content": "Success"},
            {"role": "tool", "tool_call_id": "s", "content": "Success"},
        ]
        with sandbox():
            saved = agent.trim.clear_old_results(messages, 2)
        cleared = json.loads(messages[0]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(cleared["path"], "memo.txt")
        self.assertIn("6,000 characters, cleared after request 2", cleared["content"])
        self.assertGreater(saved, 5800)
        self.assertEqual(messages[0]["tool_calls"][1]["function"]["arguments"], args)   # a signed call is not touched
        self.assertEqual(agent.calls._parse_tool_args("write_file", messages[0]["tool_calls"][0]["function"]["arguments"])[1], None)

    def test_a_request_that_was_stopped_or_paused_keeps_what_it_read(self):
        def stop():
            raise KeyboardInterrupt
            yield
        client = ScriptedClient([call("read_file", '{"path": "big.txt"}', id="c1")], stop)
        with sandbox(client=client, approval=RecordingApproval()) as (ws, _):
            write(ws, "big.txt", self.BIG)
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "read"}]
            agent.loop.run_agent_turn(messages)
            self.assertEqual(messages[3]["content"], self.BIG)
            # ... and it is cleared when a later request is answered
            core.key.client = ScriptedClient([text("ok")])
            messages.append({"role": "user", "content": "thanks"})
            agent.loop.run_agent_turn(messages)
            self.assertIn("cleared after request", messages[3]["content"])

    def test_a_saved_session_holds_the_cleared_conversation(self):
        client = ScriptedClient([call("read_file", '{"path": "big.txt"}', id="c1")], [text("ok")])
        with sandbox(client=client, approval=RecordingApproval()) as (ws, _):
            write(ws, "big.txt", self.BIG)
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "read"}]
            agent.loop.run_agent_turn(messages)
            agent.sessions.save_session(messages, name="kept", quiet=True)
            restored = agent.sessions.load_session("kept")
        self.assertEqual(restored[1:], messages[1:])
        self.assertNotIn(self.BIG, json.dumps(restored))

    def test_clearing_can_be_switched_off(self):
        client = ScriptedClient([call("read_file", '{"path": "big.txt"}', id="c1")], [text("ok")])
        with sandbox(client=client, approval=RecordingApproval()) as (ws, home):
            write(ws, "big.txt", self.BIG)
            with open(os.path.join(home, "config.json"), "w", encoding="utf-8") as f:
                json.dump({"keep_tool_results": True}, f)
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "read"}]
            agent.loop.run_agent_turn(messages)
        self.assertEqual(messages[3]["content"], self.BIG)

    def test_the_next_request_is_smaller_for_it(self):
        client = ScriptedClient([call("read_file", '{"path": "big.txt"}', id="c1")], [text("ok")], [text("sure")])
        with sandbox(client=client, approval=RecordingApproval()) as (ws, _):
            write(ws, "big.txt", self.BIG)
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "read"}]
            agent.loop.run_agent_turn(messages)
            messages.append({"role": "user", "content": "and then?"})
            agent.loop.run_agent_turn(messages)
        sizes = [len(json.dumps(r["messages"])) for r in client.requests]
        self.assertGreater(sizes[1], 7000)
        self.assertLess(sizes[2], 1500)

    def test_results_kept_beside_an_autosave_are_pruned_with_it(self):
        with sandbox() as (_, home):
            os.makedirs(agent.sessions.SESSIONS_DIR)
            names = [f"auto_202611{d:02d}_090000" for d in range(1, agent.sessions.MAX_AUTOSAVES + 4)]
            for name in names:
                for ext in (".json", ".results.jsonl"):
                    write(agent.sessions.SESSIONS_DIR, name + ext, "{}")
            write(agent.sessions.SESSIONS_DIR, "mine.results.jsonl", "{}")
            agent.sessions._prune_autosaves()
            left = sorted(os.listdir(agent.sessions.SESSIONS_DIR))
        kept = names[-agent.sessions.MAX_AUTOSAVES:]
        self.assertEqual(left, sorted([n + ".json" for n in kept] + [n + ".results.jsonl" for n in kept] + ["mine.results.jsonl"]))


class CompactionTests(Base):
    def long_history(self):
        return ([{"role": "system", "content": "s"}]
                + [{"role": "user" if n % 2 == 0 else "assistant", "content": "w" * 4000} for n in range(10)]
                + [{"role": "user", "content": "the new request"}])    # about 10k tokens

    def config(self, home, **values):
        with open(os.path.join(home, "config.json"), "w", encoding="utf-8") as f:
            json.dump(values, f)

    def test_the_default_and_the_ways_to_set_it(self):
        with sandbox() as (_, home):
            self.assertEqual(agent.trim.get_compact_threshold(), 100_000)
            self.config(home, auto_compact_tokens=250000)
            self.assertEqual(agent.trim.get_compact_threshold(), 250_000)
            self.config(home, auto_compact_tokens={core.models.MODEL: 900000, "default": 50000})
            self.assertEqual(agent.trim.get_compact_threshold(), 900_000)
            self.assertEqual(agent.trim.get_compact_threshold("another-model"), 50_000)
            self.config(home, auto_compact_tokens=0)
            self.assertEqual(agent.trim.get_compact_threshold(), 0)
            for typo in ("lots", -5, True, None):
                self.config(home, auto_compact_tokens=typo)
                self.assertEqual(agent.trim.get_compact_threshold(), 100_000)

    def test_a_conversation_past_the_limit_is_saved_and_summarized_before_the_request(self):
        client = ScriptedClient([text("SUMMARY OF IT ALL")], [text("answer")])
        with sandbox(client=client, approval=RecordingApproval()) as (_, home):
            self.config(home, auto_compact_tokens=5000)
            messages = self.long_history()
            agent.loop.run_agent_turn(messages)
            saved = [f for f in os.listdir(agent.sessions.SESSIONS_DIR) if f.endswith(".json")]
            with open(os.path.join(agent.sessions.SESSIONS_DIR, saved[0]), encoding="utf-8") as f:
                self.assertEqual(len(json.load(f)["messages"]), 10)     # the full conversation, without the new request
            shown = output()
        self.assertEqual(client.requests[0]["tool_choice"], "none")     # first the summary
        self.assertIn("Summarize this entire conversation", client.requests[0]["messages"][-1]["content"])
        self.assertNotIn("the new request", json.dumps(client.requests[0]["messages"]))
        sent = client.requests[1]["messages"]                           # then the request, on top of the summary
        self.assertEqual([m["role"] for m in sent], ["system", "user", "assistant", "user"])
        self.assertIn("SUMMARY OF IT ALL", sent[1]["content"])
        self.assertEqual(sent[3]["content"], "the new request")
        self.assertEqual(messages[-1], {"role": "assistant", "content": "answer"})
        self.assertIn("was summarized to keep requests small", " ".join(shown.split()))

    def test_under_the_limit_or_switched_off_nothing_is_summarized(self):
        for value in (50_000, 0):
            client = ScriptedClient([text("answer")])
            with sandbox(client=client, approval=RecordingApproval()) as (_, home):
                self.config(home, auto_compact_tokens=value)
                messages = self.long_history()
                agent.loop.run_agent_turn(messages)
            self.assertEqual(len(client.requests), 1)
            self.assertEqual(len(messages), 13)

    def test_a_summary_that_fails_leaves_the_conversation_and_the_request_is_still_answered(self):
        client = ScriptedClient(ApiRefusal(500, "down"), [text("answer")])
        with sandbox(client=client, approval=RecordingApproval()) as (_, home):
            self.config(home, auto_compact_tokens=5000, usage_counts={core.models.MODEL: False})
            messages = self.long_history()
            agent.loop.run_agent_turn(messages)
            shown = output()
        self.assertEqual(len(messages), 13)
        self.assertEqual(messages[-2]["content"], "the new request")
        self.assertEqual(messages[-1]["content"], "answer")
        self.assertIn("could not be summarized", " ".join(shown.split()))

    def test_a_summary_stopped_with_esc_leaves_the_conversation_and_the_request_is_still_answered(self):
        def stop():
            raise KeyboardInterrupt
            yield
        client = ScriptedClient(stop, [text("answer")])
        with sandbox(client=client, approval=RecordingApproval()) as (_, home):
            self.config(home, auto_compact_tokens=5000)
            messages = self.long_history()
            agent.loop.run_agent_turn(messages)
            shown = output()
        self.assertEqual(len(messages), 13)
        self.assertEqual(messages[-1]["content"], "answer")
        self.assertIn("Summarizing was cancelled", shown)

    def test_an_empty_reply_does_not_settle_whether_the_service_sends_counts(self):
        client = ScriptedClient([], [text("Hello"), usage_chunk(50, 2)])
        with sandbox(client=client, approval=RecordingApproval()) as (_, home):
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]
            agent.loop.run_agent_turn(messages)
            with open(os.path.join(home, "config.json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f)["usage_counts"], {core.models.MODEL: True})

    def test_a_refusal_for_size_mid_request_is_met_by_summarizing_once(self):
        too_long = ApiRefusal(400, "The input token count (2000000) exceeds the maximum number of tokens allowed (1048576).")
        client = ScriptedClient([call("read_file", '{"path": "big.txt"}', id="c1")], too_long,
                                [text("SUMMARY SO FAR")], [text("finished")])
        with sandbox(client=client, approval=RecordingApproval()) as (ws, home):
            self.config(home, usage_counts={core.models.MODEL: False})
            write(ws, "big.txt", ClearingTests.BIG)
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "read big.txt and count"}]
            agent.loop.run_agent_turn(messages)
            shown = output()
        self.assertEqual(len(client.requests), 4)
        summary_request = client.requests[2]["messages"]
        self.assertNotIn(ClearingTests.BIG, json.dumps(summary_request))   # the large result was cleared before summarizing
        self.assertIn("cleared after request", summary_request[3]["content"])
        final = client.requests[3]["messages"]
        self.assertIn("SUMMARY SO FAR", final[1]["content"])
        self.assertIn("read big.txt and count", final[-1]["content"])
        self.assertIn("Carry on with this request", final[-1]["content"])
        self.assertEqual(messages[-1]["content"], "finished")
        self.assertNotIn(agent.loop.FAILED_HEADING, shown)

    def test_a_second_refusal_for_size_is_an_error_not_a_loop(self):
        too_long = ApiRefusal(400, "This model's maximum context length is 8192 tokens.")
        client = ScriptedClient(too_long, [text("SUMMARY")], too_long)
        with sandbox(client=client, approval=RecordingApproval()) as (_, home):
            self.config(home, usage_counts={core.models.MODEL: False})
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "a"},
                        {"role": "assistant", "content": "b"}, {"role": "user", "content": "go"}]
            agent.loop.run_agent_turn(messages)
            shown = output()
        self.assertEqual(len(client.requests), 3)
        self.assertIn(agent.loop.FAILED_HEADING, shown)
        self.assertIn("maximum context length", shown)

    def test_which_refusals_are_about_size(self):
        yes = ["The input token count (5) exceeds the maximum number of tokens allowed (4).",
               "This model's maximum context length is 8192 tokens.", "Request too large", "prompt is too long: 250000 tokens"]
        for message in yes:
            self.assertTrue(agent.cost._is_context_error(ApiRefusal(400, message)), message)
        self.assertFalse(agent.cost._is_context_error(ApiRefusal(400, "Invalid tool call id")))
        self.assertFalse(agent.cost._is_context_error(ApiRefusal(429, "Quota exceeded for input token count")))   # a limit on use, not on size
        self.assertFalse(agent.cost._is_context_error(ValueError("maximum context length")))


class PrefixTests(Base):
    def test_the_prefix_is_stable(self):
        """The instructions and the tool list must be the same bytes from one request to the next, so a service
        that caches the start of a request can. (The list grows when a group of tools is first called for, and
        only then: test_tool_groups.)"""
        client = ScriptedClient([call("list_directory", '{"path": "."}', id="c1")], [text("one")], [text("two")])
        with sandbox(client=client, approval=RecordingApproval()):
            messages = [{"role": "system", "content": agent.trim.build_system_prompt()}, {"role": "user", "content": "ls"}]
            agent.loop.run_agent_turn(messages)
            messages.append({"role": "user", "content": "again"})
            agent.loop.run_agent_turn(messages)
            again = agent.trim.build_system_prompt()
        heads = {json.dumps([r["messages"][0], r["tools"]], sort_keys=True) for r in client.requests}
        self.assertEqual(len(client.requests), 3)
        self.assertEqual(len(heads), 1)
        self.assertEqual(again, messages[0]["content"])

    def test_the_instructions_do_not_repeat_the_tool_list_and_say_how_to_work_cheaply(self):
        with sandbox():
            prompt = agent.trim.build_system_prompt()
        self.assertNotIn("Available Tools", prompt)
        self.assertNotIn("`manage_outlook_rules`, `", prompt)
        for phrase in ("Working Economically", "together, in one reply", "search first and read only that part", "read it whole in one call"):
            self.assertIn(phrase, prompt)
        # how the reading tools are called is said once, by the tools, and a cleared result says what it is itself
        described = {t["function"]["name"]: json.dumps(t["function"]) for t in toolset.registry.TOOLS}
        for phrase in ("start_line", "`whole`", "not part of the file"):
            self.assertIn(phrase.strip("`"), described["read_file"])
            self.assertNotIn(phrase, prompt)
        self.assertIn("Call it again if you need what it said", program_source())


if __name__ == "__main__":
    unittest.main()
