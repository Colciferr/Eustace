"""The service client: plain HTTPS to an OpenAI-compatible service, with the standard library alone."""

import base64
import http.client
import json
import os
import queue
import re
import socket
import ssl
import threading
import time
import types
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit
import urllib.request

import eustace.core.key  # noqa: F401  (the module before this one: see eustace/__init__.py)
from rich.markup import escape

from eustace import core, service, ui

# ---------------------------------------------------------------------
# THE SERVICE CLIENT: plain HTTPS to an OpenAI-compatible service, with the standard library alone.
# The OpenAI SDK needs two compiled parts (pydantic_core, jiter) that nobody signs, and PCs whose application
# control loads only signed code refuse them, so Eustace could not start there. This client speaks the same
# three requests Eustace makes (chat completions, streamed or whole, and the model list) and hands back the
# same shapes: answers read by attribute, failures that carry status_code, response and body.
# ---------------------------------------------------------------------

class APIConnectionError(Exception):
    """No answer came from the service: it could not be reached, or the connection broke."""


class APITimeoutError(APIConnectionError):
    """No answer came in the time allowed."""


class APIStatusError(Exception):
    """The service answered with a failure. status_code is the HTTP status (None for a failure sent inside a
    stream), response the answer itself (headers, text, url), body its JSON when it was JSON."""

    def __init__(self, message: str, *, response=None, body=None):
        super().__init__(message)
        self.response = response
        self.body = body
        self.status_code = getattr(response, "status_code", None)


class _View(dict):
    """One JSON object of an answer: a dict that can also be read by attribute, as the SDK's objects were. A
    field the service did not send reads as None; model_extra is the object itself, for code that looks fields
    up there by name."""
    __slots__ = ()

    @property
    def model_extra(self) -> dict:
        return self

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        return _view(self.get(name))


def _view(value):
    if isinstance(value, dict):
        return _View(value)
    if isinstance(value, list):
        return [_view(v) for v in value]
    return value


class _Answer:
    """What came back for one request: enough of it for note_response and for describing a failure."""

    def __init__(self, status_code: int, headers: dict, url: str, text: str = ""):
        self.status_code, self.headers, self.url, self.text = status_code, headers, url, text


class _Stream:
    """A streamed answer: yields each chunk as it arrives (server-sent events). close() may be called from
    another thread to stop a read that is waiting."""

    def __init__(self, connection, response):
        self._connection, self._response = connection, response
        self._closed = False

    def _lines(self):
        """The answer's lines as they arrive. Read in pieces here, not with the response's own line reading, which
        ends a chunked answer that was cut short as if it had finished."""
        held = b""
        while True:
            piece = self._response.read1(65536)
            if not piece:
                break
            *lines, held = (held + piece).split(b"\n")
            yield from lines
        yield held
        yield b""   # an answer that ends without its last empty line still gives up its last event

    def __iter__(self):
        try:
            data: list[str] = []
            for raw in self._lines():
                line = raw.decode("utf-8", "replace").rstrip("\r")
                if line.startswith("data:"):
                    data.append(line[5:].lstrip(" "))
                    continue
                if line or not data:   # a comment, another field, or an empty line with nothing gathered
                    continue
                payload, data = "\n".join(data), []
                if payload.strip() == "[DONE]":
                    return
                try:
                    event = json.loads(payload)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("error"):
                    err = event["error"]
                    raise APIStatusError(str(err.get("message") if isinstance(err, dict) else err), body=event)
                if isinstance(event, dict):
                    yield _View(event)
        except (TimeoutError, socket.timeout) as e:
            raise APITimeoutError(f"the service stopped answering ({e})") from e
        except (OSError, http.client.HTTPException, AttributeError, ValueError) as e:
            # a connection closed under a waiting read fails in more than one way, depending on where it was
            raise APIConnectionError(f"the connection to the service broke ({type(e).__name__}: {e})") from e
        finally:
            self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        # A read that another thread is waiting in has to be woken, and nothing here may wait for that thread
        # (closing the response would: it shares a lock with the read). Shutting the socket down wakes the read
        # on most systems; on Windows it takes closing the socket itself. The socket is the one _send kept: the
        # connection lets go of its own when the service says it will close.
        sock = getattr(self._connection, "stream_socket", None)
        for end in (lambda: sock.shutdown(socket.SHUT_RDWR), lambda: socket.close(sock.detach())):
            try:
                end()
            except Exception:
                pass


_RETRY_STATUSES = (408, 409, 429)   # and every 5xx: the SDK's own list
_MAX_RETRY_WAIT_SECONDS = 60.0
_MAX_REDIRECTS = 3


class ServiceClient:
    """The requests Eustace makes of its AI service. chat.completions.create(**body), models.list() and
    with_options(timeout=, max_retries=) keep the SDK's names, so the code that calls them (and the tests'
    stand-ins) did not change."""

    def __init__(self, *, base_url: str, api_key: str, connect_timeout: float, read_timeout: float,
                 max_retries: int = 0, on_response=None):
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.connect_timeout, self.read_timeout = connect_timeout, read_timeout
        self.max_retries = max_retries
        self._on_response = on_response
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._chat))
        self.models = types.SimpleNamespace(list=self._models)

    def with_options(self, *, timeout: float | None = None, max_retries: int | None = None) -> "ServiceClient":
        """The same client with another patience: timeout covers the connection and each wait for bytes."""
        return ServiceClient(
            base_url=self.base_url, api_key=self._api_key,
            connect_timeout=self.connect_timeout if timeout is None else min(self.connect_timeout, timeout),
            read_timeout=self.read_timeout if timeout is None else timeout,
            max_retries=self.max_retries if max_retries is None else max_retries, on_response=self._on_response)

    def close(self) -> None:
        """Nothing is kept open between requests: each has a connection of its own."""

    def _chat(self, *, extra_body: dict | None = None, **body):
        body.update(extra_body or {})
        connection, response = self._request("POST", "/chat/completions", body, stream=bool(body.get("stream")))
        if body.get("stream"):
            return _Stream(connection, response)
        return _View(self._json(connection, response))

    def _models(self):
        return _View(self._json(*self._request("GET", "/models", None)))

    @staticmethod
    def _json(connection, response) -> dict:
        try:
            data = json.loads(response.read().decode("utf-8", "replace"))
        except (OSError, http.client.HTTPException) as e:
            raise APIConnectionError(f"the connection to the service broke ({type(e).__name__}: {e})") from e
        except ValueError as e:
            raise APIStatusError(f"the service's answer was not JSON ({e})") from e
        finally:
            connection.close()
        return data if isinstance(data, dict) else {"data": data}

    def _request(self, method: str, path: str, body: dict | None, stream: bool = False, url: str = "", hops: int = 0):
        """Sends one request, again after a failure that may pass (as many times as max_retries), and returns
        (connection, response) for an answer that succeeded. Every answer passes on_response on its way in."""
        url = url or self.base_url + path
        payload = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Authorization": f"Bearer {self._api_key}", "User-Agent": f"Eustace/{core.base.VERSION}",
                   "Accept": "text/event-stream" if stream else "application/json"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        for attempt in range(self.max_retries + 1):
            last = attempt == self.max_retries
            try:
                connection, response = self._send(method, url, payload, headers)
            except APIConnectionError:
                if last:
                    raise
                time.sleep(min(0.5 * 2 ** attempt, 8.0))
                continue
            answer = _Answer(response.status, {k.lower(): v for k, v in response.getheaders()}, url)
            moved = urljoin(url, answer.headers.get("location") or "")
            # A gateway may answer from another path. The key goes only to the host it was given for, and only
            # the two redirects that keep the request as it is are followed.
            if (response.status in (307, 308) and hops < _MAX_REDIRECTS and moved != url
                    and urlsplit(moved)[:2] == urlsplit(url)[:2]):
                connection.close()
                return self._request(method, path, body, stream=stream, url=moved, hops=hops + 1)
            if 200 <= response.status < 300:
                self._note(answer)
                return connection, response
            try:
                answer.text = response.read(1_000_000).decode("utf-8", "replace")
            except (OSError, http.client.HTTPException):
                pass
            connection.close()
            self._note(answer)
            wait = service.limits._number(answer.headers.get("retry-after"))
            # a service that says to come back in more than a minute is not asked again here: Eustace tells the user
            if (not last and (response.status in _RETRY_STATUSES or response.status >= 500)
                    and (wait is None or wait <= _MAX_RETRY_WAIT_SECONDS)):
                time.sleep(min(0.5 * 2 ** attempt, 8.0) if wait is None else wait)
                continue
            try:
                parsed = json.loads(answer.text)
            except ValueError:
                parsed = None
            raise APIStatusError(f"Error code: {response.status} - {answer.text[:500]}", response=answer, body=parsed)
        raise AssertionError("unreachable")

    def _note(self, answer: _Answer) -> None:
        if self._on_response is not None:
            self._on_response(answer)

    def _send(self, method: str, url: str, payload: bytes | None, headers: dict):
        """One request on a connection of its own, through the proxy Windows is set to use for that address (as
        the SDK's client did). The connection gets connect_timeout; every wait for bytes after it, read_timeout."""
        parts = urlsplit(url)
        secure = parts.scheme == "https"
        host, port = parts.hostname or "", parts.port or (443 if secure else 80)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        proxy = None
        try:
            if not urllib.request.proxy_bypass(host):
                proxy = urlsplit(urllib.request.getproxies().get(parts.scheme) or "")
        except Exception:
            pass
        via = proxy if proxy is not None and proxy.hostname else None
        tunnel_headers = {}
        if via is not None and via.username:
            token = base64.b64encode(f"{unquote(via.username)}:{unquote(via.password or '')}".encode()).decode()
            tunnel_headers["Proxy-Authorization"] = f"Basic {token}"
        try:
            if secure:
                connection = http.client.HTTPSConnection(via.hostname if via else host, (via.port or 8080) if via else port,
                                                         timeout=self.connect_timeout, context=ssl.create_default_context())
                if via:
                    connection.set_tunnel(host, port, headers=tunnel_headers)
            else:
                connection = http.client.HTTPConnection(via.hostname if via else host, (via.port or 8080) if via else port,
                                                        timeout=self.connect_timeout)
                if via:
                    target, headers = url, {**headers, **tunnel_headers}
            connection.connect()
            connection.sock.settimeout(self.read_timeout)
            connection.stream_socket = connection.sock   # for _Stream.close
            connection.request(method, target, body=payload, headers=headers)
            return connection, connection.getresponse()
        except (TimeoutError, socket.timeout) as e:
            raise APITimeoutError(f"no answer from the service in time ({e})") from e
        except (OSError, http.client.HTTPException) as e:
            raise APIConnectionError(f"could not reach the service ({type(e).__name__}: {e})") from e


def with_key(client, api_key: str, base_url: str = ""):
    """A client like this one that signs its requests with another key (core.key.replace_api_key), and sends them
    to another address when one is given (core.key.replace_service)."""
    return ServiceClient(base_url=base_url or client.base_url, api_key=api_key, connect_timeout=client.connect_timeout,
                         read_timeout=client.read_timeout, max_retries=client.max_retries, on_response=client._on_response)


def new_client(base_url: str, api_key: str):
    """A client for this address and key, with Eustace's own patience."""
    return ServiceClient(
        base_url=base_url,
        api_key=api_key,
        connect_timeout=core.key.API_CONNECT_TIMEOUT_SECONDS,
        read_timeout=core.key.API_READ_TIMEOUT_SECONDS,
        max_retries=core.key.API_MAX_RETRIES,
        # every answer from the service, whichever request it is for, passes note_response on its way in
        on_response=service.limits.note_response,
    )


def _init_client() -> None:
    base_url = core.key.ensure_api_url()   # before the key, so the key prompt can name the service
    core.key.confirm_service_host(base_url)
    api_key = core.key.ensure_api_key()
    chosen_now = bool(core.key._CHOSEN["url"])   # a service chosen at this start: its model is chosen after it
    base_url = core.key._CHOSEN["url"] or base_url   # the key prompt can go back to the list: the last one chosen
    core.key.client = new_client(base_url, api_key)
    # The client holds the key from here on. Drop it from the process environment so nothing this process
    # launches (os.startfile handlers, PowerShell) can inherit it.
    for name in ("STARK_API_KEY", "GEMINI_API_KEY"):
        os.environ.pop(name, None)
    if chosen_now:
        _first_model()


FIRST_MODELS_SHOWN = 40


def _first_model() -> None:
    """Right after a service was chosen at the first start: which of its models to use. The model Eustace starts
    with by default is one of GenAI.mil's, and no other service has it. Asked once; /model and Settings change it."""
    if core.backend._models_built_in() or core.config._read_config().get("model"):
        return
    name = escape(core.backend.BACKEND_NAME)
    core.models.MODEL = ""   # GenAI.mil's default until now: never sent to a service that does not have it
    listed = [m for m, _ in service.keystatus._live_models()]
    service.keystatus.settle_model(listed)
    if core.models.MODEL:
        return
    if not listed:
        core.term.console.print(f"[yellow]{name} did not give its list of models (it may not have accepted the key). "
                                "Once Eustace is open, select a model in Settings.[/yellow]")
        return
    shown = listed[:FIRST_MODELS_SHOWN]
    core.term.console.print(f"[bold yellow]Which {name} model?[/bold yellow] Type its number and press Enter.")
    for n, m in enumerate(shown, start=1):
        core.term.console.print(f"  [bold]{n:>2}[/bold]  {escape(m)}")
    if len(listed) > len(shown):
        core.term.console.print(f"  [dim]and {len(listed) - len(shown)} more: type a model's name to use one of those[/dim]")
    core.term.forget_typed_ahead()
    for _ in range(6):
        typed = core.term.console.input("> ").strip()
        chosen = shown[int(typed) - 1] if typed.isdigit() and 1 <= int(typed) <= len(shown) else typed if typed in listed else ""
        if chosen:
            core.config._update_config(model=chosen)
            core.models.MODEL = chosen
            return
        core.term.console.print(f"[yellow]Type a number from 1 to {len(shown)}.[/yellow]")
    core.term.console.print("[yellow]No model was chosen. Once Eustace is open, choose one in Settings.[/yellow]")


class _StreamWorker:
    """Runs a streaming completion on a daemon thread so the main thread can honour ESC / Ctrl+C at once.

    The network call and chunk iteration happen off the main thread and chunks arrive through a queue; the
    main thread polls the queue in 100 ms slices, checking the ESC key between polls. cancel() stops the
    worker and closes the HTTP stream; an orphaned worker can never block process exit because it is a
    daemon thread.
    """

    def __init__(self, **create_kwargs):
        self._q: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._stream = None
        self._kwargs = create_kwargs
        self.started_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="eustace-stream", daemon=True)
        self._thread.start()

    def _run(self):
        try:
            self._stream = core.key.client.chat.completions.create(**self._kwargs)
            for chunk in self._stream:
                if self._stop.is_set():
                    break
                self._q.put(("chunk", chunk))
            self._q.put(("done", None))
        except BaseException as e:  # surfaced on the main thread
            self._q.put(("error", e))
        finally:
            self.close()

    def close(self):
        s, self._stream = self._stream, None
        if s is not None:
            try:
                s.close()
            except Exception:
                pass

    def cancel(self):
        self._stop.set()
        self.close()

    def __iter__(self):
        while True:
            ui.esc.check_user_abort()  # raises KeyboardInterrupt on ESC
            ui.status._star_tick()        # the main thread is already waking every 100 ms; no second thread draws
            try:
                kind, payload = self._q.get(timeout=0.1)  # returns every 100 ms so a pending Ctrl+C is delivered
            except queue.Empty:
                continue
            if kind == "chunk":
                yield payload
            elif kind == "done":
                return
            else:
                raise payload


def _tool_call_extra(tc) -> dict | None:
    """Provider-specific payload attached to a streamed tool call, e.g. Gemini's
    extra_content.google.thought_signature. Gemini 3 rejects the follow-up request (400) unless the
    signature is echoed back verbatim on the assistant tool call, so it is carried through untouched.
    GenAI.mil sends nothing here, in which case this returns None and the message shape is unchanged."""
    extra = getattr(tc, "extra_content", None)
    if extra is None:
        extra = (getattr(tc, "model_extra", None) or {}).get("extra_content")
    return extra if isinstance(extra, dict) and extra else None


def _error_body(e: Exception) -> dict:
    """The service's own account of a failure: the "error" object of its answer, or {} when it sent none."""
    body = getattr(e, "body", None)
    err = {}
    if isinstance(body, list) and body and isinstance(body[0], dict):   # Gemini: [{"error": {...}}]
        err = body[0].get("error") or {}
    elif isinstance(body, dict):                                         # OpenAI-style: {"error": {...}} or {...}
        err = body.get("error") or body
    return err if isinstance(err, dict) else {}


def _format_api_error(e: Exception) -> str:
    """One readable line for an API failure: HTTP status, the provider's message, and (for quota errors)
    the quota id, the retry delay and what to do. Set EUSTACE_DEBUG=1 to append the response (see _debug_dump)."""
    status = getattr(e, "status_code", None)
    err = _error_body(e)
    msg = str(err.get("message") or "").strip()
    for cut in (" For more information", " * Quota exceeded", " Please refer to"):
        msg = msg.split(cut)[0].strip()
    parts = [f"API error {status}" if status else f"API error ({type(e).__name__})"]
    if msg:
        parts.append(msg[:300])
    for d in err.get("details") or []:
        if not isinstance(d, dict):
            continue
        for v in d.get("violations") or []:
            if isinstance(v, dict) and v.get("quotaId"):
                parts.append(f"quota {v['quotaId']} = {v.get('quotaValue', '?')}")
        if d.get("retryDelay"):
            parts.append(f"retry after {d['retryDelay']}")
    if status == 429:
        parts.append(service.limits._limit_advice(e))
    resp = getattr(e, "response", None)
    if not msg:
        # Nothing parseable: show the start of whatever the server actually sent (HTML error page, proxy text...)
        raw = ""
        try:
            raw = (resp.text if resp is not None else "") or ""
        except Exception:
            pass
        page_title = re.search(r"<title[^>]*>(.*?)</title>", raw, re.I | re.S)
        if page_title and page_title.group(1).strip():
            # An HTML error page (a proxy or the service's own): its title says what happened; the markup does not
            parts.append("the service answered with a web page titled: " + " ".join(page_title.group(1).split())[:200])
        else:
            parts.append((raw.strip() or str(e))[:300])
    if resp is not None and os.environ.get("EUSTACE_DEBUG", "").strip() not in ("", "0"):
        try:
            parts.append(_debug_dump(resp))
        except Exception:
            pass
    line = " | ".join(parts)
    key = str(getattr(core.key.client, "_api_key", "") or "")
    return line.replace(key, _REMOVED) if len(key) >= 8 else line   # a service that quotes the key back in its answer


# EUSTACE_DEBUG's dump goes wherever the error line goes: the screen, the conversation, a support file someone
# sends on. So it carries what explains a failure (status headers, the start of the body) and not what signs a
# request: a header or a URL parameter whose name says it holds a credential keeps its name and loses its value.
# (The API key itself is taken out of the whole error line, switch or no switch: see _format_api_error.)
DEBUG_BODY_MAX = 2000
_SECRET_NAME = re.compile(r"auth|cookie|token|secret|session|signature|credential|password|passwd|api[-_]?key|^key$|^sig$", re.I)
_REMOVED = "[removed]"


def _debug_url(url: str) -> str:
    """The URL without a password, and without the value of any parameter that is named like a credential."""
    try:
        parts = urlsplit(url)
        host = parts.netloc.rpartition("@")[2]
        query = "&".join(f"{name}={_REMOVED}" if _SECRET_NAME.search(name) and sep else name + sep + value
                         for name, sep, value in (pair.partition("=") for pair in parts.query.split("&")) if name or sep)
        return urlunsplit((parts.scheme, host, parts.path, query, ""))
    except ValueError:
        return _REMOVED


def _debug_dump(resp) -> str:
    """URL, headers and the start of the body of an answer, for EUSTACE_DEBUG."""
    headers = {str(name): (_REMOVED if _SECRET_NAME.search(str(name)) else value) for name, value in dict(resp.headers).items()}
    body = str(resp.text or "")
    cut = f" [cut: {len(body):,} characters in all]" if len(body) > DEBUG_BODY_MAX else ""
    return f"URL: {_debug_url(str(resp.url))} | Headers: {headers} | Body: {body[:DEBUG_BODY_MAX]!r}{cut}"
