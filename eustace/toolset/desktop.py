"""The clipboard and open_file."""

import ctypes
from ctypes import wintypes
import os
from rich.markup import escape

import eustace.toolset.textio  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, security, toolset

# =====================================================================
# WIN32 CLIPBOARD AND OPEN_FILE LAUNCHER
# =====================================================================

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)

_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.argtypes = []
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.EmptyClipboard.argtypes = []
_user32.EmptyClipboard.restype = wintypes.BOOL
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user32.SetClipboardData.restype = wintypes.HANDLE

_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = wintypes.LPVOID
_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalUnlock.restype = wintypes.BOOL
_kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalFree.restype = wintypes.HGLOBAL

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002


def _clipboard_text_raw() -> str | None:
    """The clipboard's text exactly as stored ("" when it holds no text), or None if it could not be read."""
    if not _user32.OpenClipboard(None):
        return None
    try:
        handle = _user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            _kernel32.GlobalUnlock(handle)
    finally:
        _user32.CloseClipboard()


def _clipboard_holds_other(text: str | None) -> bool:
    """Whether the clipboard holds something that putting `text` (what _clipboard_text_raw gave) back would
    lose: a picture, copied files, anything with no text to it, or a clipboard that could not be read."""
    if text is None:
        return True
    if text:
        return False
    try:
        return int(_user32.CountClipboardFormats()) > 0
    except Exception:
        return False


@toolset.registry.tool("Reading clipboard")
def read_clipboard(max_chars: int = 30000) -> str:
    """Read the text currently copied to the user's Windows clipboard. Use it when the user says they
    copied an email, paragraph, table, or snippet for you to summarize, fix, or act on."""
    text = _clipboard_text_raw()
    if text is None:
        return "Error: Could not read the Windows clipboard (it may be locked by another application)."
    if not text:
        return "(Clipboard is empty or does not contain text)"

    phi_err = security.paths._check_phi_guardrail("clipboard", text)
    if phi_err:
        return phi_err

    # The clipboard often holds something copied for another purpose (a password, a private message), so
    # the user sees what is about to be sent before the model does.
    lines = text.splitlines()
    peek = [ln[:80] + ("..." if len(ln) > 80 else "") for ln in lines[:3]]
    if len(lines) > 3:
        peek.append(f"... (+{len(lines) - 3} more lines)")
    if not security.permissions._permission(
        "clipboard_read",
        "Send clipboard text to the model",
        f"[dim]{len(text)} characters:[/dim]\n[cyan]" + escape(security.paths._visible_controls("\n".join(peek))) + "[/cyan]",
    ):
        return "Operation aborted: User did NOT approve reading the clipboard."

    security.permissions._OUTSIDE_TEXT["returned"] = True
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n... [Clipboard truncated at {max_chars} chars]"
    return text if text.strip() else "(Clipboard contains only whitespace)"


def _set_clipboard_text(text: str) -> str | None:
    """Puts text on the Windows clipboard. None when it worked, otherwise what went wrong."""
    data = text.encode("utf-16-le") + b"\x00\x00"
    h_mem = _kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
    if not h_mem:
        return "GlobalAlloc failed for clipboard."
    ptr = _kernel32.GlobalLock(h_mem)
    if not ptr:
        _kernel32.GlobalFree(h_mem)
        return "GlobalLock failed for clipboard."
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        _kernel32.GlobalUnlock(h_mem)
    if not _user32.OpenClipboard(None):
        _kernel32.GlobalFree(h_mem)
        return "Could not open Windows clipboard (another program may be using it)."
    try:
        _user32.EmptyClipboard()
        if not _user32.SetClipboardData(_CF_UNICODETEXT, h_mem):
            _kernel32.GlobalFree(h_mem)
            return "SetClipboardData failed."
    finally:
        _user32.CloseClipboard()
    return None


def _give_clipboard_back(text: str | None) -> None:
    """Leaves a clipboard that was borrowed holding what it held before: its text, or nothing when it held none
    (`text` is what _clipboard_text_raw gave). Nothing is not the same as "": Windows keeps "" as a text entry
    with no characters, and _clipboard_holds_other then takes the clipboard for one that cannot be borrowed."""
    if text:
        _set_clipboard_text(text)
    elif _user32.OpenClipboard(None):
        try:
            _user32.EmptyClipboard()
        finally:
            _user32.CloseClipboard()


@toolset.registry.tool("Copying to clipboard", text="The text to place onto the Windows clipboard.")
def write_clipboard(text: str) -> str:
    """Copy text directly onto the user's Windows clipboard so they can immediately Ctrl+V paste it into
    Outlook, Word, or Teams."""
    try:
        # What lands on the clipboard gets pasted somewhere later, possibly into a terminal
        if not security.permissions._permission(
            "clipboard_write",
            "Copy to clipboard",
            "[cyan]" + escape(security.paths._visible_controls(security.paths._head_lines(text, 40))) + "[/cyan]",
        ):
            return "Operation aborted: User did NOT approve writing to the clipboard."
        failure = _set_clipboard_text(text)
        if failure:
            return f"Error: {failure}"
        core.term.console.print(f"  [bold green]✓ Copied {len(text)} chars to clipboard[/bold green]")
        return f"Success: Copied {len(text)} characters to the Windows clipboard."
    except Exception as e:
        return f"Error writing to clipboard: {e}"


# Only non-executing document, image and folder types may be handed to os.startfile. A denylist cannot
# keep up with every registered handler that executes content (.hta, .pif, .msc, .reg, .url, .xll, ...).
ALLOWED_OPEN_EXTENSIONS = {
    ".txt", ".md", ".csv", ".log", ".json", ".xml",
    ".pdf", ".docx", ".xlsx", ".pptx",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff",
}


@toolset.registry.tool("Opening file", path="Relative or absolute path to the document or folder to open.")
def open_file(path: str) -> str:
    """Launch/open a document or folder in its default Windows application (e.g., Word, Excel, PDF reader, File
    Explorer). Use it when the user asks to open or see a document or folder."""
    try:
        target, err = security.paths._resolve_model_path(path)
        if err:
            return err
        if not os.path.exists(target):
            return f"Error: Path does not exist: {path}"
        if not os.path.isdir(target):
            # Windows ignores trailing dots/spaces when resolving, so strip them before reading the extension.
            ext = os.path.splitext(target.rstrip(" ."))[1].lower()
            if ext not in ALLOWED_OPEN_EXTENSIONS:
                return f"Security Error: open_file only launches known document types; '{ext or '(none)'}' is not allowed."
        if security.paths._is_sensitive_canon(target):
            return f"Security Error: Cannot open protected file '{path}'."

        # Opening is not a write, so a document under Program Files may be opened
        err = security.paths._approve_and_recheck(target, f"Open in default Windows app: {target}", writing=False)
        if err:
            return err
        os.startfile(target)
        core.term.console.print(f"[bold green]✓ Launched: {escape(target)}[/bold green]")
        return f"Success: Opened '{target}' in its default application."
    except Exception as e:
        return f"Error opening '{path}': {e}"
