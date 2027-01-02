"""The service's address and the API key, including how the key is kept on disk."""

import base64
import ctypes
from ctypes import wintypes
import os
from urllib.parse import urlsplit
from rich.markup import escape

import eustace.core.term  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install, security, toolset


def _merge_env_line(path: str, key: str, value: str) -> None:
    """Sets KEY=value in a dotenv file, keeping every other line in place."""
    _merge_env_lines(path, {key: value})


def _merge_env_lines(path: str, values: dict[str, str]) -> None:
    """Sets each KEY=value in a dotenv file, keeping every other line in place. The file holds the service's
    address and the key together, so it is replaced whole (core.config._write_atomic): a write that is
    interrupted leaves both as they were, and a new address never lands without its key."""
    lines: list[str] = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            lines = [ln for ln in f.read().splitlines() if not any(ln.startswith(f"{key}=") for key in values)]
    lines += [f"{key}={value}" for key, value in values.items()]
    core.config._write_atomic(path, lambda f: f.write("\n".join(lines) + "\n"))


def _clean_api_key(raw: str | None) -> str:
    """Keeps only printable, non-space ASCII; anything else (control codes, stray whitespace) cannot be part of a key."""
    return "".join(c for c in (raw or "") if 32 < ord(c) < 127)


# The service chosen at this start and not saved yet. It is written to <EUSTACE_HOME>/.env together with its key,
# once the service has accepted the key (ensure_api_key): a service picked by mistake is never the one a later
# start is stuck with, asking for a key the person does not have.
_CHOSEN = {"url": ""}


def _use_chosen(url: str) -> None:
    _CHOSEN["url"] = url
    core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = url, core.backend._backend_name(url)


def _save_chosen(key: str = "") -> None:
    """Writes the service chosen at this start, and its key when it has one, in one write."""
    values = {core.backend.API_URL_ENV: _CHOSEN["url"]} if _CHOSEN["url"] else {}
    if key:
        values[core.backend.API_KEY_ENV] = _wrap_key(key)
    if not values:
        return
    _merge_env_lines(core.env.global_env_path, values)
    if _CHOSEN["url"]:
        security.paths.log_event("service_address_set", host=urlsplit(_CHOSEN["url"]).hostname or "")
        _remember_service_host(_CHOSEN["url"])   # chosen here just now: nothing to ask about at the next start
    if key:
        security.paths.log_event("api_key_set", kept=key_at_rest())


def ensure_api_url() -> str:
    """Returns the service's address, asking for it when none usable is set. The answer is saved with its key, not
    here (_save_chosen). Dev mode has a fixed address and never asks."""
    _CHOSEN["url"] = ""
    if core.backend.BACKEND_BASE_URL:
        return core.backend.BACKEND_BASE_URL
    if core.env.HEADLESS:
        raise SystemExit("Eustace has no AI service set up yet. Start it once with: eustace")
    if core.backend.API_URL_WARNING:
        core.term.console.print(f"[yellow]{escape(core.backend.API_URL_WARNING)}[/yellow]")
        core.backend.API_URL_WARNING = ""
    url = _choose_service()
    if not url:
        raise SystemExit("Eustace needs an AI service to work with. Start it again to choose one.")
    _use_chosen(url)
    return url


def _choose_service() -> str:
    """The first start's question: which AI service, by number, from the ones Eustace knows the address of. The
    last number is any other service, whose address is then typed. "" when no usable answer came."""
    listed = core.backend.providers()
    core.term.console.print("[bold yellow]Which AI service do you use?[/bold yellow] Type its number and press Enter.")
    for n, (name, _) in enumerate(listed, start=1):
        core.term.console.print(f"  [bold]{n:>2}[/bold]  {escape(name)}")
    other = len(listed) + 1
    core.term.console.print(f"  [bold]{other:>2}[/bold]  Another service (you type its address)")
    core.term.forget_typed_ahead()   # an Enter pressed before the list was on the screen answers nothing
    for _ in range(6):
        typed = core.term.console.input("> ").strip()
        if "\x16" in typed:   # Ctrl+V in the legacy console host (see ensure_api_key): what was copied is the answer
            typed = (toolset.desktop._clipboard_text_raw() or "").strip()
        if typed.isdigit() and 1 <= int(typed) <= len(listed):
            return listed[int(typed) - 1][1]
        if typed.isdigit() and int(typed) == other:
            return _type_service_address()
        if "://" in typed:   # an address pasted where the number goes is an answer too
            url, warning = core.backend._endpoint_setting(typed)
            if url:
                return url
            core.term.console.print("[yellow]" + escape(warning) + "[/yellow]")
            continue
        core.term.console.print(f"[yellow]Type a number from 1 to {other}.[/yellow]")
    return ""


def _type_service_address() -> str:
    core.term.console.print("Paste the service's API address. It starts with https:// and usually ends in /v1.")
    for _ in range(3):
        typed = core.term.console.input("> ")
        if "\x16" in typed:   # the legacy console host delivers Ctrl+V as a literal 0x16 (see ensure_api_key)
            typed = toolset.desktop._clipboard_text_raw()
            if typed is None:
                core.term.console.print("[yellow]Could not read the clipboard. Right-click to paste, or type the address.[/yellow]")
                continue
        url, warning = core.backend._endpoint_setting(typed)
        if url:
            return url
        core.term.console.print("[yellow]" + escape(warning or "That was empty. Try again.") + "[/yellow]")
    return ""


# --- The key goes with every request to whatever address is set, and the address can come from a place Eustace
# does not own: an environment variable set for the account outranks Eustace's own file. So Eustace remembers the
# host it last used (config.json "service_host"), and when the address names another one it says both and asks
# before anything is sent there. Dev mode has one fixed address and is not asked about.
def _service_host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _remember_service_host(url: str) -> None:
    core.config._update_config(service_host=_service_host(url))


def confirm_service_host(url: str) -> None:
    """Returns when the key may go to `url`: the host is the one used last time, there was none before, or the
    user has just said yes to the new one. Otherwise the run ends, with nothing sent."""
    host, before = _service_host(url), str(core.config._read_config().get("service_host") or "").lower()
    if core.env.DEV_MODE or host == before or url == _CHOSEN["url"]:
        return
    if not before:
        _remember_service_host(url)
        return
    shown, shown_before = (escape(core.term.visible_controls(h)) for h in (host, before))
    held = _env_file_value(core.env.global_env_path, core.backend.API_URL_ENV)
    source = (f"Eustace's own file ({core.env.global_env_path})" if held is not None and _service_host(held.strip("\"'")) == host
              else f"the {core.backend.API_URL_ENV} environment variable, not Eustace's own file")
    if core.env.HEADLESS:
        raise SystemExit(f"The AI service's address has changed from {before} to {host} (set in {source}). "
                         "Start Eustace once in a window to confirm it: eustace")
    core.term.console.print(f"[bold yellow]The AI service's address has changed.[/bold yellow]\n"
                            f"  Last time Eustace talked to [bold]{shown_before}[/bold]. Now it is set to [bold]{shown}[/bold],\n"
                            f"  in {escape(source)}.\n"
                            f"  Your API key and everything you ask would be sent to {shown}.")
    core.term.forget_typed_ahead()
    answer = core.term.console.input(f"Use {shown}? Type yes to go on, anything else to stop: ").strip().lower()
    if answer not in ("y", "yes"):
        security.paths.log_event("service_address_refused", host=host, before=before)
        raise SystemExit(f"Nothing was sent. To go back to {before}, remove {core.backend.API_URL_ENV} from where it is set "
                         f"({source}) and start Eustace again.")
    security.paths.log_event("service_address_changed", host=host, before=before)
    _remember_service_host(url)


# --- The key at rest. In <EUSTACE_HOME>/.env the key is kept as "dpapi:<base64>": encrypted by Windows for this
# account on this PC (CryptProtectData), so a copy of the file is useless anywhere else, and a command that
# prints the file prints nothing a service accepts. Decrypting it takes a call a command would have to spell out
# (the deny-list asks for those). A key found in plain text there is encrypted the next time Eustace starts.
# "protect_key": false in config.json keeps it in plain text, for going back to a version older than 2.18.
KEY_WRAP = "dpapi:"
_KEY_ENTROPY = b"Eustace API key"
_KEY_STATE = {"refused": ""}   # why Windows would not encrypt the key this run, when it would not


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    """CryptProtectData or CryptUnprotectData for this account, without any window. OSError when Windows refuses."""
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    call = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    call.argtypes = [ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.POINTER(_DataBlob), ctypes.c_void_p,
                     ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    call.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    def blob(raw: bytes):
        buffer = ctypes.create_string_buffer(raw, len(raw))
        return buffer, _DataBlob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))

    held_in, given = blob(data)
    held_entropy, entropy = blob(_KEY_ENTROPY)
    out = _DataBlob()
    if not call(ctypes.byref(given), None, ctypes.byref(entropy), None, None, 0x1, ctypes.byref(out)):  # CRYPTPROTECT_UI_FORBIDDEN
        raise OSError(f"Windows could not {'protect' if protect else 'read'} the key (error {ctypes.get_last_error()})")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def _key_protection_wanted() -> bool:
    return install.startcmd._on_windows() and core.config._read_config().get("protect_key") is not False


def _wrap_key(key: str) -> str:
    """The key as it is written to .env: encrypted for this account, or as it is where that cannot be done."""
    if not key or not _key_protection_wanted():
        return key
    try:
        wrapped = KEY_WRAP + base64.b64encode(_dpapi(key.encode("ascii"), True)).decode("ascii")
        _KEY_STATE["refused"] = ""
        return wrapped
    except Exception as e:
        _KEY_STATE["refused"] = f"{type(e).__name__}: {e}"
        install.font._LOG.warning("the API key is stored in plain text: %s", e)
        core.term.console.print("[yellow]Windows could not encrypt your API key, so it is kept in plain text in "
                                f"{escape(core.env.global_env_path)}. Eustace works as usual.[/yellow]")
        return key


def _unwrap_key(stored: str) -> str:
    """The key itself from what .env holds. "" when it was encrypted and Windows will not give it back (another
    account or PC, or a password reset by an administrator): the key is then asked for again."""
    if not stored.startswith(KEY_WRAP):
        return stored
    try:
        return _dpapi(base64.b64decode(stored[len(KEY_WRAP):], validate=True), False).decode("ascii")
    except Exception as e:
        install.font._LOG.warning("the saved API key could not be read: %s", e)
        return ""


def _env_file_value(path: str, key: str) -> str | None:
    """KEY's value as the dotenv file spells it, or None when the file does not set it."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f.read().splitlines():
                if line.startswith(f"{key}="):
                    return line[len(key) + 1:].strip()
    except OSError:
        pass
    return None


def key_at_rest() -> str:
    """How the key is kept, in words, for /status and the support file."""
    held = _env_file_value(core.env.global_env_path, core.backend.API_KEY_ENV)
    if held is None:
        return "not in Eustace's own file (it came from the environment)"
    if held.startswith(KEY_WRAP):
        return "encrypted for your Windows account"
    return f"plain text, not encrypted ({_plain_key_reason()})"


def key_in_plain_text() -> bool:
    """Whether Eustace's own file holds the key unencrypted: anyone or anything that can read the file can use it."""
    held = _env_file_value(core.env.global_env_path, core.backend.API_KEY_ENV)
    return bool(held) and not held.startswith(KEY_WRAP)


def _plain_key_reason() -> str:
    """Why the key in Eustace's own file is not encrypted, and what would change that."""
    if not install.startcmd._on_windows():
        return "encrypting it takes Windows"
    if core.config._read_config().get("protect_key") is False:
        return f'"protect_key" is false in {core.env.CONFIG_PATH}; remove that line and start Eustace again to encrypt it'
    if _KEY_STATE["refused"]:
        return f"Windows could not encrypt it: {_KEY_STATE['refused']}; Eustace tries again at each start"
    return "Eustace encrypts it at the next start that uses this key"


def ensure_api_key() -> str:
    """Returns the backend API key, prompting and saving it to <EUSTACE_HOME>/.env if it is missing or malformed."""
    raw = (os.environ.get(core.backend.API_KEY_ENV) or "").strip()
    stored = _unwrap_key(raw)
    if stored and _clean_api_key(stored) == stored:
        if raw == stored and _env_file_value(core.env.global_env_path, core.backend.API_KEY_ENV) == raw:
            wrapped = _wrap_key(stored)   # a key saved by an earlier version, still in plain text
            if wrapped != stored:
                try:
                    _merge_env_line(core.env.global_env_path, core.backend.API_KEY_ENV, wrapped)
                    security.paths.log_event("api_key_protected")
                except OSError as e:
                    install.font._LOG.warning("the API key could not be rewritten: %s", e)
        _save_chosen()   # a key that was already there (set for the account): the service chosen just now is saved beside it
        return stored
    if not raw and core.backend.needs_no_key(core.backend.BACKEND_BASE_URL):
        _save_chosen()
        return LOCAL_KEY   # a model server on this PC asks for none; something has to be sent in its place
    if core.env.HEADLESS:
        raise SystemExit("Eustace has no valid API key saved. Start it once with: eustace")

    if raw:
        core.term.console.print("[yellow]The saved API key cannot be read.[/yellow]")
    refused = 0
    while True:
        key = _ask_for_key()
        if key is BACK:
            url = _choose_service()
            if not url:
                raise SystemExit("Eustace needs an AI service to work with. Start it again to choose one.")
            _use_chosen(url)
            if core.backend.needs_no_key(url):
                _save_chosen()
                return LOCAL_KEY
            continue
        if not _key_refused(key):
            break
        refused += 1
        if refused >= KEY_TRIES:
            # Not asked for ever: a service can refuse a good key for a while (GenAI.mil locks keys until they are
            # unlocked on its site). With the key saved the window opens, says the key was not accepted, and
            # Settings can replace the key or the service.
            core.term.console.print("[yellow]Eustace will start with this key. You can replace it in Settings.[/yellow]")
            break
    _save_chosen(key)
    return key


BACK = object()   # the answer to the key prompt that means "show the list of services again"
KEY_TRIES = 3     # how many times a service may refuse the key before Eustace starts with it anyway


def _can_go_back() -> bool:
    """Whether the key prompt offers the list of services: not when the address is set outside Eustace or by dev mode."""
    return bool(_CHOSEN["url"]) or not service_fixed()


def _ask_for_key():
    """One key typed at the first start's prompt, or BACK. The run ends after three empty answers."""
    service_name = escape(core.backend.BACKEND_NAME)
    back = _can_go_back()
    core.term.console.print(f"[bold yellow]Paste your {service_name} API key[/bold yellow] and press Enter. "
                            "[dim]What you paste is not shown.[/dim]"
                            + ("\nTo choose a different service, type [bold]back[/bold] and press Enter." if back else ""))
    core.term.forget_typed_ahead()
    for _ in range(3):
        typed = core.term.console.input("> ", password=True)
        if "\x16" in typed:
            # The legacy console host delivers Ctrl+V as a literal 0x16 instead of pasting; fetch the clipboard
            # ourselves. The raw reader returns None on failure, so an error message can never be saved as a key.
            typed = toolset.desktop._clipboard_text_raw()
            if typed is None:
                core.term.console.print("[yellow]Could not read the clipboard. Right-click to paste, or type the key.[/yellow]")
                continue
        key = _clean_api_key(typed)
        if back and key.lower() in ("back", "b"):
            return BACK
        if key:
            return key
        core.term.console.print("[yellow]The key is empty. Paste it and press Enter.[/yellow]")
    raise SystemExit("An API key is required.")


def _key_refused(key: str) -> bool:
    """Whether the service answered that it does not take this key, said to the person when it did. A service that
    cannot be reached, or whose answer says nothing about the key, is not a refusal: the key is kept, and the
    window shows the state of the service."""
    from eustace import service   # loaded after this module (eustace/__init__.py)
    core.term.console.print(f"[dim]Checking the key with {escape(core.backend.BACKEND_NAME)}...[/dim]")
    try:
        state, _ = service.keystatus.check_api_key(service.client.new_client(core.backend.BACKEND_BASE_URL, key))
    except Exception as e:
        install.font._LOG.warning("the first key could not be tried: %s", type(e).__name__)
        return False
    if state != "locked":
        return False
    why = ("GenAI.mil keys lock themselves every few days: unlock yours on the GenAI.mil site first."
           if core.backend._on_genai_mil() else "Check that the key is correct and has not expired.")
    core.term.console.print(f"[yellow]{escape(core.backend.BACKEND_NAME)} did not accept that key. {why}[/yellow]")
    return True



def service_fixed() -> str:
    """Why the service cannot be changed in Settings, as a sentence, or "" when it can."""
    if core.env.DEV_MODE:
        return "Dev mode has one fixed service."
    held = (_env_file_value(core.env.global_env_path, core.backend.API_URL_ENV) or "").strip("\"'")
    if held.rstrip("/") != core.backend.BACKEND_BASE_URL.rstrip("/"):   # a change saved in Eustace's file would not be the one read
        return (f"The service's address is set outside Eustace, in the {core.backend.API_URL_ENV} environment variable, "
                "so it cannot be changed here.")
    return ""


LOCAL_KEY = "local"   # what is sent as the key to a model server on this PC, which asks for none


class _AboutKey(str):
    """A sentence for the user that is about the key typed, not the address: the Settings box shows it under that field."""
    field = "key"


def replace_service(address: str, raw_key: str) -> tuple[bool, str]:
    """Moves Eustace to another AI service, for the Settings screen: (whether it moved, one sentence for the user).
    The address and the key are tried together first, and saved together only when the service accepts them."""
    from eustace import service   # loaded after this module (eustace/__init__.py)
    if service_fixed():
        return False, service_fixed() + ""
    if client is None:
        return False, "Eustace is not connected to an AI service yet."
    url, warning = core.backend._endpoint_setting(address)
    if not url:
        return False, (warning or "That is not an address Eustace can use: it starts with https://.") + ""
    key = _clean_api_key(raw_key)
    if not key and core.backend.needs_no_key(url):
        key = LOCAL_KEY
    if not key or (raw_key or "").strip() not in (key, "") or len(key) > 512:
        return False, _AboutKey("That is not a key: a key is one run of letters, digits and signs with no spaces.")
    name = core.backend._backend_name(url)
    try:
        fresh = service.client.with_key(client, key, url)
        state, _ = service.keystatus.check_api_key(fresh)
    except Exception as e:
        install.font._LOG.warning("another AI service could not be tried: %s", type(e).__name__)
        state = "unknown"
    if state == "locked":
        return False, _AboutKey(f"{name} did not accept that key. Eustace is still using {core.backend.BACKEND_NAME}.")
    if state != "ok":
        return False, f"{name} could not be reached. Eustace is still using {core.backend.BACKEND_NAME}."
    try:
        _merge_env_lines(core.env.global_env_path, {core.backend.API_URL_ENV: url, core.backend.API_KEY_ENV: _wrap_key(key)})
    except OSError as e:
        install.font._LOG.warning("another AI service could not be saved: %s", e)
        return False, f"{name} works, but it could not be saved on this PC. Eustace is still using {core.backend.BACKEND_NAME}."
    before = _service_host(core.backend.BACKEND_BASE_URL)
    os.environ[core.backend.API_URL_ENV] = url
    core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = url, name
    _remember_service_host(url)   # chosen here just now: nothing to ask about at the next start
    globals()["client"] = fresh
    service.limits.SERVICE.clear()   # the credits and the key's dates were the other service's
    service.keystatus._set_api_status("ok")
    security.paths.log_event("service_address_changed", host=_service_host(url), before=before, where="settings")
    listed = [m for m, _ in service.keystatus._live_models()]
    known = listed or [m for m, _ in core.backend.builtin_models()]   # this service's models, as far as Eustace can tell
    if core.models.MODEL not in known and (known or core.models.MODEL in [m for m, _ in core.backend.AVAILABLE_MODELS]):
        # the model in use was the other service's: one of GenAI.mil's own is never kept for another service
        core.models.MODEL = core.backend.default_model() if core.backend.default_model() in known else ""
        service.keystatus.settle_model(listed)
        core.config._update_config(model=core.models.MODEL)   # "" reads as none saved
        if core.models.MODEL:
            return True, f"Eustace now uses {name}, with the model {core.models.MODEL}."
        return True, f"Eustace now uses {name}. Select a model in the Model box."
    return True, f"Eustace now uses {name}."


def replace_api_key(raw: str) -> tuple[bool, str]:
    """Puts a new API key in the place of the one in use, for the Settings screen: (whether it was replaced, one
    sentence for the user). The new key is tried on the service first, and only a key the service accepts is
    saved (the same protected way as at the first start) and used from then on. The key is never printed, logged
    or kept anywhere else."""
    from eustace import service   # loaded after this module (eustace/__init__.py)
    key = _clean_api_key(raw)
    if not key or key != (raw or "").strip() or len(key) > 512:
        return False, "That is not a key: a key is one run of letters, digits and signs with no spaces."
    if client is None:
        return False, "Eustace is not connected to the AI service yet."
    try:
        fresh = service.client.with_key(client, key)
        state, _ = service.keystatus.check_api_key(fresh)
    except Exception as e:
        install.font._LOG.warning("a new API key could not be tried: %s", type(e).__name__)
        state = "unknown"
    if state == "locked":
        return False, "The AI service did not accept that key. The key you had is still in use."
    if state != "ok":
        return False, "The AI service could not be reached to try the new key. The key you had is still in use."
    try:
        _merge_env_line(core.env.global_env_path, core.backend.API_KEY_ENV, _wrap_key(key))
    except OSError as e:
        install.font._LOG.warning("a new API key could not be saved: %s", e)
        return False, "The new key works, but it could not be saved on this PC. The key you had is still in use."
    globals()["client"] = fresh
    service.limits.SERVICE["unlock_url"] = ""
    service.keystatus._set_api_status("ok")
    security.paths.log_event("api_key_set", kept=key_at_rest(), where="settings")
    return True, "The new key works and is saved."


# The client is created lazily in main() so that importing this module (tests, --help) needs no key.
client = None


# A stalled connection must not hang the prompt for long, and on Windows a blocking socket read also swallows
# Ctrl+C, so every request has its patience spelled out.
API_CONNECT_TIMEOUT_SECONDS = 20.0
API_READ_TIMEOUT_SECONDS = 180.0   # between bytes; "thinking" models can take a while before the first token
API_MAX_RETRIES = 1
