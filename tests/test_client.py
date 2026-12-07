"""ServiceClient: Eustace's own HTTPS client for its AI service, which took the OpenAI SDK's place in 2.13.0 (the
SDK's compiled parts are refused by application control on some PCs). Everything here runs the real client
against a stand-in gateway on this machine. The streams under tests/fixtures are replayed byte for byte; they
are written from the documented formats of GenAI.mil's gateway and of Gemini's OpenAI-compatible address, not
recorded from them."""
import http.server
import json
import os
import socket
import threading
import time
import unittest
from unittest import mock

from _harness import cli

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def fixture(name: str) -> bytes:
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return f.read()


def event(obj) -> bytes:
    return b"data: " + json.dumps(obj).encode() + b"\n\n"


class Gateway(http.server.BaseHTTPRequestHandler):
    """Plays a script: each request takes the next (status, headers, pieces). A piece is bytes to send, a number
    of seconds to wait, or "drop" to cut the connection where it stands. The body is sent in chunks, so the
    client can tell an answer that ended from one that was cut."""
    protocol_version = "HTTP/1.1"
    script: list = []
    seen: list = []

    def log_message(self, *args):
        pass

    def _play(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        type(self).seen.append({"method": self.command, "path": self.path, "headers": dict(self.headers.items()),
                                "body": json.loads(body) if body else None})
        status, headers, pieces = type(self).script.pop(0)
        self.send_response(status)
        for k, v in {"Content-Type": "text/event-stream", "Transfer-Encoding": "chunked", "Connection": "close", **headers}.items():
            self.send_header(k, v)
        self.end_headers()
        self.close_connection = True
        try:
            for piece in pieces:
                if piece == "drop":
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                if isinstance(piece, (int, float)):
                    threading.Event().wait(piece)   # not time.sleep: the tests put their own in its place
                    continue
                self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            pass   # the client went away first, as it does when a stream is cancelled

    do_GET = do_POST = do_CONNECT = _play


class Base(unittest.TestCase):
    def setUp(self):
        Gateway.script, Gateway.seen = [], []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]
        # no proxy, whatever this machine is set to use; the proxy tests say otherwise themselves
        for name, value in (("getproxies", lambda: {}), ("proxy_bypass", lambda host: True)):
            patch = mock.patch.object(cli.urllib.request, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        sleep = mock.patch.object(cli.time, "sleep", lambda s: self.slept.append(s))
        self.slept: list = []
        sleep.start()
        self.addCleanup(sleep.stop)
        self.noted: list = []

    def client(self, **kw):
        options = dict(base_url=f"http://127.0.0.1:{self.port}/v1/", api_key="KEY-123", connect_timeout=5, read_timeout=5,
                       max_retries=0, on_response=self.noted.append)
        return cli.ServiceClient(**{**options, **kw})

    def stream(self, *pieces, client=None, status=200, headers=None, **body):
        Gateway.script.append((status, headers or {}, list(pieces)))
        return (client or self.client()).chat.completions.create(model="m", messages=[{"role": "user", "content": "hi"}],
                                                                 stream=True, **body)

    @staticmethod
    def text(chunks) -> str:
        return "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)

    @staticmethod
    def calls(chunks) -> list[dict]:
        buffer: dict = {}
        for c in chunks:
            for tc in (c.choices[0].delta.tool_calls or []) if c.choices else []:
                cli._accumulate_tool_call(buffer, tc)
        return [buffer[i] for i in sorted(buffer)]


class RequestTests(Base):
    def test_what_is_sent(self):
        chunks = list(self.stream(fixture("stark_text.sse"), tools=[{"type": "function"}], tool_choice="auto",
                                  stream_options={"include_usage": True}, extra_body={"web_search_options": {}}))
        self.assertEqual(self.text(chunks), "Good morning.")
        sent = Gateway.seen[0]
        self.assertEqual((sent["method"], sent["path"]), ("POST", "/v1/chat/completions"))   # one slash, whatever the address ends in
        self.assertEqual(sent["headers"]["Authorization"], "Bearer KEY-123")
        self.assertEqual(sent["headers"]["Content-Type"], "application/json")
        self.assertEqual(sent["headers"]["Accept"], "text/event-stream")
        self.assertEqual(sent["headers"]["User-Agent"], f"Eustace/{cli.VERSION}")
        self.assertEqual(sent["body"], {"model": "m", "messages": [{"role": "user", "content": "hi"}], "stream": True,
                                        "tools": [{"type": "function"}], "tool_choice": "auto",
                                        "stream_options": {"include_usage": True}, "web_search_options": {}})
        self.assertNotIn("extra_body", sent["body"])

    def test_an_answer_that_is_not_streamed_and_the_model_list(self):
        reply = {"choices": [{"message": {"role": "assistant", "content": "Found.", "annotations": [
            {"type": "url_citation", "url_citation": {"url": "https://example.com/a", "title": "A"}}]}}]}
        models = {"object": "list", "data": [{"id": "models/g", "capabilities": {"tools": True}, "credit_weights": {"input": 1, "output": 2}}]}
        Gateway.script = [(200, {"X-RateLimit-Remaining-Credits-Day": "7"}, [json.dumps(reply).encode()]),
                          (200, {}, [json.dumps(models).encode()])]
        client = self.client()
        got = client.chat.completions.create(model="m", messages=[], extra_body={"web_search_options": {}})
        self.assertEqual(got.choices[0].message.content, "Found.")
        self.assertEqual(cli._search_sources(got.choices[0].message), [("A", "https://example.com/a")])
        self.assertEqual(Gateway.seen[0]["headers"]["Accept"], "application/json")
        self.assertEqual(cli._headers_of(self.noted[0])["x-ratelimit-remaining-credits-day"], "7")   # every answer is noted
        listed = client.models.list()
        self.assertEqual((Gateway.seen[1]["method"], Gateway.seen[1]["path"]), ("GET", "/v1/models"))
        with mock.patch.dict(cli.MODEL_INFO, {}, clear=True):
            self.assertEqual([cli._remember_model(m) for m in listed.data], ["g"])
            self.assertEqual(cli.MODEL_INFO["g"], {"tools": True, "weights": (1.0, 2.0)})

    def test_with_options_keeps_everything_but_the_patience(self):
        client = self.client(max_retries=1)
        quick = client.with_options(timeout=2, max_retries=0)
        self.assertEqual((quick.connect_timeout, quick.read_timeout, quick.max_retries), (2, 2, 0))
        self.assertEqual((client.connect_timeout, client.read_timeout, client.max_retries), (5, 5, 1))
        long = client.with_options(timeout=60)
        self.assertEqual((long.connect_timeout, long.read_timeout, long.max_retries), (5, 60, 1))
        Gateway.script = [(200, {}, [b'{"data": []}'])]
        quick.models.list()
        self.assertEqual(Gateway.seen[0]["headers"]["Authorization"], "Bearer KEY-123")
        self.assertEqual(len(self.noted), 1)
        client.close()   # callers close the client; there is nothing kept open


class StreamTests(Base):
    def test_tool_call_arguments_arrive_in_pieces(self):
        chunks = list(self.stream(fixture("stark_tool_call_split.sse")))
        self.assertEqual(self.calls(chunks), [{"id": "call_a1", "type": "function",
                                               "function": {"name": "read_file", "arguments": '{"path": "notes\\\\plan.md"}'}}])
        self.assertEqual(json.loads(self.calls(chunks)[0]["function"]["arguments"]), {"path": "notes\\plan.md"})
        self.assertEqual(chunks[-1].choices[0].finish_reason, "tool_calls")

    def test_two_tool_calls_are_kept_apart_by_their_indexes(self):
        calls = self.calls(self.stream(fixture("stark_two_tool_calls.sse")))
        self.assertEqual([(c["id"], c["function"]["name"], json.loads(c["function"]["arguments"])) for c in calls],
                         [("call_a1", "read_file", {"path": "a.txt"}), ("call_b2", "list_files", {"path": "."})])

    def test_the_usage_chunk_has_no_choices(self):
        chunks = list(self.stream(fixture("stark_usage_chunk.sse")))
        self.assertEqual(self.text(chunks), "Done.")
        last = chunks[-1]
        self.assertEqual(last.choices, [])
        self.assertEqual((last.usage.prompt_tokens, last.usage.completion_tokens), (1200, 34))
        self.assertIsNone(chunks[0].usage)   # a field that was not sent reads as None

    def test_gemini_tool_calls_without_an_index_and_with_a_signature_to_send_back(self):
        chunks = list(self.stream(fixture("gemini_tool_call_no_index.sse")))   # this stream ends without [DONE]
        calls = self.calls(chunks)
        self.assertEqual([c["function"]["name"] for c in calls], ["read_file", "list_files"])
        self.assertEqual(calls[0]["extra_content"], {"google": {"thought_signature": "CsQBAdHtim9Zc2lnbmF0dXJl"}})
        self.assertNotIn("extra_content", calls[1])
        # the signature goes back to the service inside the next request, so it has to survive JSON as it came
        self.assertEqual(json.loads(json.dumps(calls[0]))["extra_content"]["google"]["thought_signature"], "CsQBAdHtim9Zc2lnbmF0dXJl")
        self.assertEqual(chunks[-1].usage.total_tokens, 59)

    def test_keep_alive_lines_other_fields_and_windows_line_ends(self):
        self.assertEqual(self.text(self.stream(fixture("keepalive_crlf.sse"))), "One two.")

    def test_the_parser_does_not_depend_on_where_the_bytes_are_cut(self):
        whole = fixture("stark_tool_call_split.sse")
        want = self.calls(self.stream(whole))
        for size in (1, 7, 64):
            pieces = [whole[i:i + size] for i in range(0, len(whole), size)]
            self.assertEqual(self.calls(self.stream(*pieces)), want, size)
        utf8 = event({"choices": [{"delta": {"content": "café ✓"}}]})
        self.assertEqual(self.text(self.stream(utf8[:30], utf8[30:41], utf8[41:])), "café ✓")

    def test_an_error_sent_inside_the_stream_is_raised_with_its_message(self):
        got = []
        with self.assertRaises(cli.APIStatusError) as caught:
            for chunk in self.stream(fixture("error_mid_stream.sse")):
                got.append(chunk)
        self.assertEqual(self.text(got), "Partial ")
        self.assertIn("upstream model overloaded", str(caught.exception))
        self.assertIsNone(caught.exception.status_code)
        self.assertEqual(cli._error_body(caught.exception)["type"], "server_error")

    def test_a_connection_cut_mid_stream_is_a_connection_failure(self):
        got = []
        with self.assertRaises(cli.APIConnectionError):
            for chunk in self.stream(event({"choices": [{"delta": {"content": "Half"}}]}), "drop"):
                got.append(chunk)
        self.assertEqual(self.text(got), "Half")

    def test_silence_longer_than_the_timeout_is_a_timeout(self):
        stream = self.stream(event({"choices": [{"delta": {"content": "x"}}]}), 3, client=self.client(read_timeout=0.4))
        started = time.monotonic()
        with self.assertRaises(cli.APITimeoutError) as caught:
            list(stream)
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertIsInstance(caught.exception, cli.APIConnectionError)   # what the key's status reads as unreachable
        self.assertEqual(cli._api_state_for(caught.exception)[0], "unreachable")

    def test_closing_from_another_thread_stops_a_read_that_is_waiting(self):
        stream = self.stream(event({"choices": [{"delta": {"content": "x"}}]}), 30)
        ended: list = []

        def read():
            try:
                for _ in stream:
                    pass
                ended.append("done")
            except cli.APIConnectionError:
                ended.append("broken")

        worker = threading.Thread(target=read, daemon=True)
        worker.start()
        threading.Event().wait(0.5)
        started = time.monotonic()
        stream.close()
        self.assertLess(time.monotonic() - started, 1)   # the thread that closes (Esc was pressed) is never held up
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertLess(time.monotonic() - started, 3)   # and the read that was waiting ends, well before its timeout
        self.assertEqual(len(ended), 1)
        stream.close()   # a second close is harmless

    def test_through_the_worker_eustace_uses_esc_stops_at_once(self):
        Gateway.script.append((200, {}, [event({"choices": [{"delta": {"content": "x"}}]}), 30]))
        with mock.patch.object(cli, "client", self.client()):
            worker = cli._StreamWorker(model="m", messages=[], stream=True)
            threading.Event().wait(0.5)
            started = time.monotonic()
            worker.cancel()
            self.assertLess(time.monotonic() - started, 1)
            worker._thread.join(5)
            self.assertFalse(worker._thread.is_alive())
            self.assertLess(time.monotonic() - started, 3)


class FailureTests(Base):
    def ask(self, client=None):
        return (client or self.client()).chat.completions.create(model="m", messages=[], stream=True)

    def test_a_refusal_carries_its_status_headers_text_and_body(self):
        body = {"error": {"type": "forbidden", "code": "key_locked", "message": "Key locked", "unlock_url": "https://genai.mil/unlock"}}
        Gateway.script = [(403, {"Content-Type": "application/json", "X-Stark-Key-Expiring-Soon": "true"}, [json.dumps(body).encode()])]
        with self.assertRaises(cli.APIStatusError) as caught:
            self.ask()
        e = caught.exception
        self.assertEqual(e.status_code, 403)
        self.assertEqual(e.body, body)
        self.assertEqual(cli._error_body(e)["code"], "key_locked")
        self.assertEqual(cli._headers_of(e)["x-stark-key-expiring-soon"], "true")
        self.assertEqual(json.loads(e.response.text), body)
        self.assertTrue(e.response.url.endswith("/v1/chat/completions"))
        self.assertIn("Key locked", cli._format_api_error(e))
        self.assertEqual(cli._api_state_for(e)[0], "locked")
        self.assertEqual([a.status_code for a in self.noted], [403])   # a refusal's headers are noted too

    def test_gemini_sends_its_error_as_a_list(self):
        body = [{"error": {"code": 400, "message": "The input token count exceeds the maximum number of tokens allowed", "status": "INVALID_ARGUMENT"}}]
        Gateway.script = [(400, {"Content-Type": "application/json"}, [json.dumps(body).encode()])]
        with self.assertRaises(cli.APIStatusError) as caught:
            self.ask()
        self.assertEqual(cli._error_body(caught.exception)["status"], "INVALID_ARGUMENT")
        self.assertTrue(cli._is_context_error(caught.exception))

    def test_a_web_page_from_a_proxy_is_named_by_its_title(self):
        page = b"<html><head><title>Access Denied - Web Gateway</title></head><body><h1>Blocked</h1></body></html>"
        Gateway.script = [(403, {"Content-Type": "text/html"}, [page])]
        with self.assertRaises(cli.APIStatusError) as caught:
            self.ask()
        self.assertIsNone(caught.exception.body)
        self.assertIn("web page titled: Access Denied - Web Gateway", cli._format_api_error(caught.exception))

    def test_nothing_listening_is_a_connection_failure(self):
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        closed.close()
        with self.assertRaises(cli.APIConnectionError) as caught:
            self.ask(self.client(base_url=f"http://127.0.0.1:{port}/v1", max_retries=1))
        self.assertNotIsInstance(caught.exception, cli.APITimeoutError)
        self.assertEqual(self.slept, [0.5])   # asked twice, as the SDK did with one retry
        self.assertEqual(cli._api_state_for(caught.exception)[0], "unreachable")

    def test_a_fault_that_may_pass_is_asked_once_more(self):
        Gateway.script = [(500, {}, [b"oops"]), (200, {}, [fixture("stark_text.sse")])]
        self.assertEqual(self.text(self.ask(self.client(max_retries=1))), "Good morning.")
        self.assertEqual((len(Gateway.seen), self.slept), (2, [0.5]))
        self.assertEqual([a.status_code for a in self.noted], [500, 200])

    def test_the_wait_the_service_names_is_kept_when_it_is_short(self):
        Gateway.script = [(429, {"Retry-After": "2"}, [b"{}"]), (200, {}, [fixture("stark_text.sse")])]
        self.assertEqual(self.text(self.ask(self.client(max_retries=1))), "Good morning.")
        self.assertEqual(self.slept, [2.0])

    def test_a_wait_of_hours_is_not_waited_or_asked_again(self):
        Gateway.script = [(429, {"Retry-After": "57840", "Content-Type": "application/json"}, [b'{"error": {"code": "credit_quota_exhausted"}}'])]
        with self.assertRaises(cli.APIStatusError) as caught:
            self.ask(self.client(max_retries=1))
        self.assertEqual((caught.exception.status_code, len(Gateway.seen), self.slept), (429, 1, []))

    def test_no_more_tries_than_asked_for_and_none_for_a_plain_refusal(self):
        Gateway.script = [(503, {}, [b"a"]), (503, {}, [b"b"])]
        with self.assertRaises(cli.APIStatusError) as caught:
            self.ask(self.client(max_retries=1))
        self.assertEqual((caught.exception.status_code, len(Gateway.seen)), (503, 2))
        Gateway.script, Gateway.seen = [(400, {}, [b"{}"])], []
        with self.assertRaises(cli.APIStatusError):
            self.ask(self.client(max_retries=1))
        self.assertEqual(len(Gateway.seen), 1)

    def test_an_answer_that_is_not_json(self):
        Gateway.script = [(200, {}, [b"<html>signed in elsewhere</html>"])]
        with self.assertRaises(cli.APIStatusError):
            self.client().models.list()


class RedirectTests(Base):
    def test_a_redirect_that_keeps_the_request_is_followed_on_the_same_host(self):
        Gateway.script = [(308, {"Location": "/gateway/v1/chat/completions"}, []), (200, {}, [fixture("stark_text.sse")])]
        chunks = self.client().chat.completions.create(model="m", messages=[], stream=True)
        self.assertEqual(self.text(chunks), "Good morning.")
        self.assertEqual([s["path"] for s in Gateway.seen], ["/v1/chat/completions", "/gateway/v1/chat/completions"])
        self.assertEqual(Gateway.seen[1]["method"], "POST")
        self.assertEqual(Gateway.seen[1]["body"], Gateway.seen[0]["body"])

    def test_the_key_is_never_sent_to_another_host(self):
        Gateway.script = [(307, {"Location": "http://localhost:1/v1/chat/completions"}, [])]
        with self.assertRaises(cli.APIStatusError) as caught:
            self.client().chat.completions.create(model="m", messages=[], stream=True)
        self.assertEqual((caught.exception.status_code, len(Gateway.seen)), (307, 1))

    def test_a_redirect_that_never_ends_does(self):
        Gateway.script = [(307, {"Location": f"/hop{i}"}, []) for i in range(10)]
        with self.assertRaises(cli.APIStatusError):
            self.client().models.list()
        self.assertEqual(len(Gateway.seen), cli._MAX_REDIRECTS + 1)


class ProxyTests(Base):
    """The proxy Windows is set to use for an address is where the request goes, as with the SDK's client."""

    def via(self, proxies: dict, bypass: bool):
        for name, value in (("getproxies", lambda: proxies), ("proxy_bypass", lambda host: bypass)):
            patch = mock.patch.object(cli.urllib.request, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_plain_request_goes_to_the_proxy_with_the_whole_address(self):
        self.via({"http": f"http://user:p%40ss@127.0.0.1:{self.port}"}, bypass=False)
        Gateway.script = [(200, {}, [b'{"data": []}'])]
        self.client(base_url="http://service.invalid/v1").models.list()
        sent = Gateway.seen[0]
        self.assertEqual(sent["path"], "http://service.invalid/v1/models")
        self.assertEqual(sent["headers"]["Host"], "service.invalid")
        self.assertEqual(sent["headers"]["Proxy-Authorization"], "Basic dXNlcjpwQHNz")   # user:p@ss
        self.assertEqual(sent["headers"]["Authorization"], "Bearer KEY-123")

    def test_a_secure_request_asks_the_proxy_for_a_tunnel_and_the_key_stays_out_of_that(self):
        self.via({"https": f"http://127.0.0.1:{self.port}"}, bypass=False)
        Gateway.script = [(502, {}, [b"no tunnel today"])]
        with self.assertRaises(cli.APIConnectionError):
            self.client(base_url="https://service.invalid/v1").models.list()
        sent = Gateway.seen[0]
        self.assertEqual((sent["method"], sent["path"]), ("CONNECT", "service.invalid:443"))
        self.assertNotIn("Authorization", sent["headers"])

    def test_an_address_windows_says_to_reach_directly_skips_the_proxy(self):
        self.via({"http": "http://127.0.0.1:1"}, bypass=True)
        Gateway.script = [(200, {}, [b'{"data": []}'])]
        self.client().models.list()
        self.assertEqual(Gateway.seen[0]["path"], "/v1/models")

    def test_proxy_settings_that_cannot_be_read_mean_no_proxy(self):
        def broken():
            raise OSError("registry")
        self.via({}, bypass=False)
        with mock.patch.object(cli.urllib.request, "getproxies", broken):
            Gateway.script = [(200, {}, [b'{"data": []}'])]
            self.client().models.list()
        self.assertEqual(len(Gateway.seen), 1)


class TunnelProxy:
    """A proxy that does what a company's does for a secure address: on CONNECT it opens the connection and
    passes bytes both ways without reading them. asked holds the CONNECT lines it was sent."""

    def __init__(self):
        self.asked: list = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        self._listener.close()

    def _serve(self):
        while True:
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        head = b""
        while b"\r\n\r\n" not in head:
            more = conn.recv(4096)
            if not more:
                return
            head += more
        lines = head.decode("latin-1").split("\r\n")
        self.asked.append(lines)
        host, port = lines[0].split()[1].rsplit(":", 1)
        try:
            # every name leads to the stand-in gateway on this machine
            there = socket.create_connection(("127.0.0.1", int(port)))
        except OSError:
            conn.close()
            return
        conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")

        def pump(a, b):
            try:
                while data := a.recv(65536):
                    b.sendall(data)
            except OSError:
                pass
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        threading.Thread(target=pump, args=(conn, there), daemon=True).start()
        pump(there, conn)


class SecureTests(Base):
    """The same over TLS, which is how the real service is reached. The certificate is one made for these tests
    (tests/fixtures/test_only_*.pem, for localhost and 127.0.0.1); its key protects nothing."""

    def setUp(self):
        super().setUp()
        import ssl
        import truststore
        # Eustace hands certificate checks to the Windows store (truststore). Here the plain kind is wanted: a
        # serving side, and a client side that trusts exactly one certificate.
        truststore.extract_from_ssl()
        self.addCleanup(truststore.inject_into_ssl)
        serving = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        serving.load_cert_chain(os.path.join(FIXTURES, "test_only_cert.pem"), os.path.join(FIXTURES, "test_only_key.pem"))
        self.server.socket = serving.wrap_socket(self.server.socket, server_side=True)
        self.trusting = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.trusting.load_verify_locations(os.path.join(FIXTURES, "test_only_cert.pem"))
        self.url = f"https://localhost:{self.port}/v1"

    def trust(self):
        patch = mock.patch.object(cli.ssl, "create_default_context", lambda: self.trusting)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_stream_over_tls(self):
        self.trust()
        chunks = list(self.stream(fixture("stark_tool_call_split.sse"), client=self.client(base_url=self.url)))
        self.assertEqual(self.calls(chunks)[0]["function"]["name"], "read_file")
        self.assertEqual(Gateway.seen[0]["headers"]["Authorization"], "Bearer KEY-123")

    def test_a_certificate_nobody_vouches_for_is_refused_and_said_so(self):
        Gateway.script = [(200, {}, [b'{"data": []}'])]
        with self.assertRaises(cli.APIConnectionError) as caught:
            self.client(base_url=self.url).models.list()
        self.assertIn("certificate", str(caught.exception).lower())
        self.assertEqual(Gateway.seen, [])   # the key was not sent

    def test_silence_and_closing_over_tls(self):
        self.trust()
        with self.assertRaises(cli.APITimeoutError):
            list(self.stream(event({"choices": [{"delta": {"content": "x"}}]}), 3, client=self.client(base_url=self.url, read_timeout=0.4)))
        stream = self.stream(event({"choices": [{"delta": {"content": "x"}}]}), 30, client=self.client(base_url=self.url))
        ended: list = []

        def read():
            try:
                ended.append([c for c in stream] and "done")
            except cli.APIConnectionError:
                ended.append("broken")

        worker = threading.Thread(target=read, daemon=True)
        worker.start()
        threading.Event().wait(0.5)
        started = time.monotonic()
        stream.close()
        self.assertLess(time.monotonic() - started, 1)   # the thread that closes (Esc was pressed) is never held up
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertLess(time.monotonic() - started, 3)   # and the read that was waiting ends, well before its timeout
        self.assertEqual(len(ended), 1)

    def test_through_a_proxy_the_tls_runs_end_to_end_inside_the_tunnel(self):
        self.trust()
        proxy = TunnelProxy()
        self.addCleanup(proxy.close)
        for name, value in (("getproxies", lambda: {"https": f"http://me:pw@127.0.0.1:{proxy.port}"}), ("proxy_bypass", lambda host: False)):
            patch = mock.patch.object(cli.urllib.request, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        chunks = list(self.stream(fixture("stark_usage_chunk.sse"), client=self.client(base_url=self.url)))
        self.assertEqual(self.text(chunks), "Done.")
        asked = proxy.asked[0]
        self.assertRegex(asked[0], rf"^CONNECT localhost:{self.port} HTTP/1\.[01]$")   # 1.0 from Python 3.11
        self.assertIn("Proxy-Authorization: Basic bWU6cHc=", asked)   # me:pw, for the proxy
        self.assertFalse([line for line in asked if "KEY-123" in line or line.lower().startswith("authorization")])
        self.assertEqual(Gateway.seen[0]["path"], "/v1/chat/completions")   # the service sees an ordinary request


class FallbackTests(Base):
    def init(self, env: dict):
        saved = cli.client
        self.addCleanup(lambda: setattr(cli, "client", saved))
        with mock.patch.object(cli, "ensure_api_url", lambda: f"http://127.0.0.1:{self.port}/v1"), \
                mock.patch.object(cli, "ensure_api_key", lambda: "KEY-123"), mock.patch.dict(cli.os.environ, env):
            cli._init_client()
        return cli.client

    def test_eustaces_own_client_is_the_one_used(self):
        self.assertIsInstance(self.init({cli.SDK_FALLBACK_ENV: ""}), cli.ServiceClient)
        self.assertIsInstance(self.init({cli.SDK_FALLBACK_ENV: "0"}), cli.ServiceClient)

    def test_asking_for_the_sdk_without_having_it_says_so_and_carries_on(self):
        with mock.patch.object(cli.importlib, "import_module", side_effect=ImportError("No module named 'openai'")), \
                mock.patch.object(cli.console, "print") as said:
            self.assertIsInstance(self.init({cli.SDK_FALLBACK_ENV: "1"}), cli.ServiceClient)
        self.assertIn("could not be loaded", said.call_args[0][0])

    def test_with_the_sdk_installed_the_switch_builds_its_client_with_the_same_settings(self):
        made = {}

        class FakeSDK:
            Timeout = staticmethod(lambda read, connect: ("timeout", read, connect))
            DefaultHttpxClient = staticmethod(lambda **kw: ("http", kw["timeout"], kw["event_hooks"]["response"]))

            @staticmethod
            def OpenAI(**kw):
                made.update(kw)
                return "the SDK's client"

        with mock.patch.object(cli.importlib, "import_module", lambda name: FakeSDK):
            self.assertEqual(self.init({cli.SDK_FALLBACK_ENV: "1"}), "the SDK's client")
        self.assertEqual((made["base_url"], made["api_key"], made["max_retries"]), (f"http://127.0.0.1:{self.port}/v1", "KEY-123", cli.API_MAX_RETRIES))
        self.assertEqual(made["timeout"], ("timeout", cli.API_READ_TIMEOUT_SECONDS, cli.API_CONNECT_TIMEOUT_SECONDS))
        self.assertEqual(made["http_client"][2], [cli.note_response])


class NoCompiledPartsTests(unittest.TestCase):
    """What stopped Eustace on a PC whose application control loads only signed code."""

    def test_the_sdk_and_its_compiled_parts_are_not_asked_for(self):
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo, "pyproject.toml"), encoding="utf-8") as f:
            wanted = [line.strip().strip('",').lower() for line in f if line.startswith('    "')]
        for name in ("openai", "pydantic", "pydantic-core", "pydantic_core", "jiter", "httpx"):
            self.assertFalse([w for w in wanted if w.split("<")[0].split(">")[0].split("!")[0].split("=")[0].strip() == name], name)
        with open(os.path.join(repo, "cli.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertNotRegex(source, r"(?m)^\s*(from|import) (openai|pydantic|httpx|jiter)\b")


if __name__ == "__main__":
    unittest.main()
