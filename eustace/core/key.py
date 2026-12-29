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
    """Sets KEY=value in a dotenv file, keeping every other line in place. The file holds the service's address
    and the key together, so it is replaced whole (core.config._write_atomic): a write that is interrupted
    leaves both as they were."""
    lines: list[str] = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            lines = [ln for ln in f.read().splitlines() if not ln.startswith(f"{key}=")]
    lines.append(f"{key}={value}")
    core.config._write_atomic(path, lambda f: f.write("\n".join(lines) + "\n"))


def _clean_api_key(raw: str | None) -> str:
    """Keeps only printable, non-space ASCII; anything else (control codes, stray whitespace) cannot be part of a key."""
    return "".join(c for c in (raw or "") if 32 < ord(c) < 127)


def ensure_api_url() -> str:
    """Returns the service's address, asking for it and saving it to <EUSTACE_HOME>/.env when none usable is set.
    Dev mode has a fixed address and never asks."""
    pass  # (its names live in other modules now)
    if core.backend.BACKEND_BASE_URL:
        return core.backend.BACKEND_BASE_URL
    if core.env.HEADLESS:
        raise SystemExit("Eustace has no AI service set up yet. Start it once with: eustace")
    if core.backend.API_URL_WARNING:
        core.term.console.print(f"[yellow]{escape(core.backend.API_URL_WARNING)}[/yellow]")
        core.backend.API_URL_WARNING = ""
    core.term.console.print("[bold yellow]Eustace needs the address of your AI service.[/bold yellow] Paste its API address "
                  f"({core.backend.API_URL_ENV}). It starts with https:// and usually ends in /v1.\n"
                  "[dim]For GenAI.mil, it is the API address shown on the GenAI.mil site where you got your key.[/dim]")
    url = ""
    for _ in range(3):
        typed = core.term.console.input("> ")
        if "\x16" in typed:   # the legacy console host delivers Ctrl+V as a literal 0x16 (see ensure_api_key)
            typed = toolset.desktop._clipboard_text_raw()
            if typed is None:
                core.term.console.print("[yellow]Could not read the clipboard. Right-click to paste, or type the address.[/yellow]")
                continue
        url, warning = core.backend._endpoint_setting(typed)
        if url:
            break
        core.term.console.print("[yellow]" + escape(warning or "That was empty. Try again.") + "[/yellow]")
    if not url:
        raise SystemExit("The address of an AI service is required.")
    _merge_env_line(core.env.global_env_path, core.backend.API_URL_ENV, url)
    core.term.console.print(f"[dim]Saved to {escape(core.env.global_env_path)}[/dim]")
    security.paths.log_event("service_address_set", host=urlsplit(url).hostname or "")
    core.backend.BACKEND_BASE_URL, core.backend.BACKEND_NAME = url, core.backend._backend_name(url)
    _remember_service_host(url)   # typed here just now: nothing to ask about
    return url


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
    if core.env.DEV_MODE or host == before:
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
        return stored
    if core.env.HEADLESS:
        raise SystemExit("Eustace has no valid API key saved. Start it once with: eustace")

    core.term.console.print(f"[bold yellow]No valid API key found.[/bold yellow] Paste your {core.backend.BACKEND_NAME} key ({core.backend.API_KEY_ENV}, input hidden):")
    key = ""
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
        if key:
            break
        core.term.console.print("[yellow]That was empty. Try again.[/yellow]")
    if not key:
        raise SystemExit("An API key is required.")

    _merge_env_line(core.env.global_env_path, core.backend.API_KEY_ENV, _wrap_key(key))
    core.term.console.print(f"[dim]Saved to {escape(core.env.global_env_path)}[/dim]")
    security.paths.log_event("api_key_set", kept=key_at_rest())
    return key



def replace_api_key(raw: str) -> tuple[bool, str]:
    """Puts a new API key in the place of the one in use, for the Settings screen: (whether it was replaced, one
    sentence for the user). The new key is tried on the service first, and only a key the service accepts is
    saved (the same protected way as at the first start) and used from then on. The key is never printed, logged
    or kept anywhere else."""
    from eustace import service   # loaded after this module (eustace/__init__.py)
    key = _clean_api_key(raw)
    if not key or key != (raw or "").strip() or len(key) > 512:
        return False, "That is not a key: a key is one run of letters, digits and signs with no spaces. Nothing was changed."
    if client is None:
        return False, "Eustace is not connected to the AI service yet. Nothing was changed."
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
