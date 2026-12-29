"""Path canonicalization, the audit log, and the approval prompt."""

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import difflib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import socket
import stat
from rich.markup import escape
from rich.panel import Panel
from rich.text import Text

import eustace.security.guard  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, install, security, toolset, ui

# ---------------------------------------------------------------------
# Path canonicalization: every model-supplied path is reduced to the single
# identity the filesystem call will use before any guard looks at it.
# ---------------------------------------------------------------------

_DEVICE_PREFIXES = ("\\\\?\\", "\\\\.\\", "//?/", "//./")


def _canonical_path(raw: str) -> str:
    """Returns the real, resolved path for a model-supplied spelling, or raises ValueError.

    Rejects NT device prefixes (\\\\?\\, \\\\.\\), every UNC spelling (\\\\server\\share, incl. loopback admin
    shares and \\\\.\\pipe\\), and NTFS alternate data streams (':' after the drive). realpath then
    re-anchors 8.3 short names, directory junctions and symlinks. A result that still carries a device
    prefix (reserved names such as 'nul', or paths too long to canonicalize) is rejected. A result on a
    UNC share is accepted only when the caller used a mapped drive letter and the result stays under
    that drive's real root.
    """
    s = str(raw)
    if not s.strip():
        raise ValueError("empty path")
    if s.startswith(("\\\\", "//")) or s.startswith(_DEVICE_PREFIXES):
        raise ValueError("UNC and device-namespace paths (\\\\server\\share, \\\\?\\, \\\\.\\) are not permitted")
    absolute = os.path.abspath(s)
    drive, rest = os.path.splitdrive(absolute)
    if ":" in rest:
        raise ValueError("NTFS alternate data streams (':' inside the path) are not permitted")
    canon = os.path.realpath(absolute)
    if canon.startswith(("\\\\?\\", "\\\\.\\")):
        raise ValueError("path is unsupported (reserved device name, or too long to canonicalize)")
    if canon.startswith("\\\\"):
        # Mapped network drive (H:\x resolves to \\server\share\x). Stay within the drive the caller used.
        if not (len(drive) == 2 and drive[1] == ":"):
            raise ValueError("path resolves to a network location")
        drive_root = os.path.realpath(drive + "\\")
        if not drive_root.startswith("\\\\") or not security.guard._is_under(canon, drive_root):
            raise ValueError("path resolves to a network location outside the mapped drive")
    return canon


def _resolve_model_path(raw: str) -> tuple[str | None, str | None]:
    """(canonical_path, None) or (None, 'Security Error: ...') for a model-supplied path."""
    try:
        return _canonical_path(raw), None
    except ValueError as e:
        return None, f"Security Error: path '{raw}' rejected: {e}."


def _on_network_drive(path: str) -> bool:
    """True when the path is on a network share: a \\\\server\\share path, or a drive letter mapped to one. Anyone
    who can write to the share can change what is there, so instructions are not taken from it unasked."""
    real = os.path.realpath(path)
    if real.replace("/", "\\").startswith("\\\\") and not real.startswith("\\\\?\\") or real.upper().startswith("\\\\?\\UNC\\"):
        return True
    drive = os.path.splitdrive(real[4:] if real.startswith("\\\\?\\") else real)[0]
    try:
        return bool(drive) and toolset.desktop._kernel32.GetDriveTypeW(drive + "\\") == 4   # DRIVE_REMOTE
    except Exception:
        return False


def network_instructions_allowed() -> bool:
    """Whether instruction files and skills may be loaded from a network share: this PC's policy says so, or
    the user set "allow_network_instructions": true in config.json."""
    return bool(core.policy.POLICY["network_instructions"] or core.config._read_config().get("allow_network_instructions") is True)


_NETWORK_SKIP_SAID: set[str] = set()


def _skip_on_network_drive(path: str, what: str) -> bool:
    """True, having said why once, when this instruction file or skills folder is on a network share and those
    are not allowed."""
    if network_instructions_allowed() or not _on_network_drive(path):
        return False
    key = os.path.normcase(path)
    if key not in _NETWORK_SKIP_SAID:
        _NETWORK_SKIP_SAID.add(key)
        log_event("network_instructions_skipped", path=path)
        core.term.console.print(f"  [dim yellow]Skipped {what} {escape(path)}: it is on a network drive, where other people can "
                      "change it. /status says how to allow it.[/dim yellow]")
    return True


def _is_link_or_junction(path: str) -> bool:
    """True only for NTFS symlinks and directory junctions (not OneDrive placeholders or AppExecLink stubs)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return getattr(st, "st_reparse_tag", 0) in (stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT)


def _has_link_component(canon: str) -> bool:
    """True if the path or any ancestor (down to the drive root) is a symlink or junction."""
    curr = canon
    while True:
        if _is_link_or_junction(curr):
            return True
        parent = os.path.dirname(curr)
        if parent == curr:
            return False
        curr = parent


def _workspace_root() -> str:
    return os.path.realpath(os.getcwd())


def folder_refusal(folder: str) -> str:
    """Why Eustace cannot work in this folder (an absolute path); "" when it can."""
    if folder.replace("/", "\\").startswith("\\\\"):
        return ("is a network path written with the server's name, which Eustace's file tools do not open. "
                "Use the drive letter it is mapped to")
    if os.path.isfile(folder):
        return "is a file, not a folder"
    if not os.path.isdir(folder):
        return "is not a folder on this PC"
    if _is_sensitive_canon(os.path.realpath(folder)):
        return "is one of the folders Eustace is kept out of"
    return ""


def set_working_folder(folder: str) -> None:
    """Moves Eustace to another working folder. Only /cd calls this, and only the user can type /cd: no tool
    reaches it, and a cd inside run_powershell changes that command's own process, never Eustace's. Everything
    that asks where Eustace is (reads without asking, allow rules that start with ./, what counts as a file from
    outside) asks the process, so it follows; the list of Python folders that are protected because the working
    folder is not inside them is worked out again here. Raises OSError when Windows will not go there."""
    before = os.getcwd()
    os.chdir(folder)
    security.guard.CODE_ROOTS = security.guard._code_roots()
    log_event("folder_changed", before=before, after=os.getcwd())


def _visible_controls(text: str) -> str:
    """Makes every control, unseen and reordering character except newline and tab visible, so what is shown is what runs."""
    return core.term.visible_controls(text)


def _sanitize_for_display(text: str) -> str:
    """Normalizes CRLF then exposes any remaining control/escape characters before rendering model or tool text."""
    return _visible_controls(str(text).replace("\r\n", "\n"))


def _mark_of_the_web(path: str) -> None:
    """Best-effort Zone.Identifier (ZoneId=3) so Office opens model-authored documents in Protected View."""
    try:
        with open(path + ":Zone.Identifier", "wb") as f:
            f.write(b"[ZoneTransfer]\r\nZoneId=3\r\n")
    except OSError:
        pass


def _has_mark_of_the_web(path: str) -> bool:
    """Whether a file carries the mark that makes Office open it in Protected View (any zone but this computer)."""
    try:
        with open(path + ":Zone.Identifier", "rb") as f:
            zone = re.search(rb"ZoneId\s*=\s*(\d+)", f.read(512))
        return zone is not None and int(zone.group(1)) >= 3
    except OSError:
        return False


def _head_lines(text: str, limit: int) -> str:
    """The first `limit` lines of text, with an explicit count of what was left out. Approval previews use
    this so a cut-off preview never looks like the whole content."""
    lines = str(text).replace("\r\n", "\n").split("\n")
    if len(lines) <= limit:
        return "\n".join(lines)
    return "\n".join(lines[:limit]) + f"\n... (+{len(lines) - limit} more lines not shown)"


def _trusted_powershell() -> str | None:
    """Locates a PowerShell host by absolute path, never from the current directory."""
    candidates = []
    pf = os.environ.get("ProgramFiles")
    if pf:
        candidates.append(os.path.join(pf, "PowerShell", "7", "pwsh.exe"))
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    candidates.append(os.path.join(sysroot, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"))
    for c in candidates:
        if os.path.isabs(c) and os.path.isfile(c):
            return c
    # Last resort: PATH lookup. shutil.which on Windows searches the cwd first unless
    # NoDefaultCurrentDirectoryInExePath is set, so refuse anything relative or inside the workspace.
    ws = _workspace_root()
    for name in ("pwsh", "powershell"):
        found = shutil.which(name)
        if found and os.path.isabs(found) and not security.guard._is_under(os.path.realpath(found), ws):
            return found
    return None


_deny_cache: tuple = (None, None, frozenset())  # (path, mtime, patterns)


def _load_custom_deny_patterns() -> frozenset[str]:
    """Optional user/unit-defined deny patterns from ~/.eustace/deny_paths.txt. Called for every path checked
    (thousands of times per search), so the parsed file is reused until its modification time changes."""
    global _deny_cache
    try:
        mtime = os.stat(security.guard.DENY_LIST_PATH).st_mtime_ns
    except OSError:
        return frozenset()
    if _deny_cache[:2] != (security.guard.DENY_LIST_PATH, mtime):
        try:
            with open(security.guard.DENY_LIST_PATH, "r", encoding="utf-8-sig") as f:
                lines = (line.strip() for line in f)
                patterns = frozenset(line for line in lines if line and not line.startswith("#"))
        except OSError:
            return frozenset()
        _deny_cache = (security.guard.DENY_LIST_PATH, mtime, patterns)
    return _deny_cache[2]


def _in_loaded_skill(canon: str) -> bool:
    """True for the folder of a skill loaded in this session, and for anything inside it."""
    return any(security.guard._is_under(canon, s["dir"]) for s in agent.skills.SKILLS.values())


def _skills_root_of(canon: str) -> str | None:
    """The skills folder (~/.eustace/skills and the like) that a path is in, if any."""
    return next((root for root, _, _ in agent.skills._skill_roots(os.getcwd()) if security.guard._is_under(canon, root)), None)


def _skill_read_hint(canon: str) -> str:
    """What to say in place of a bare refusal when a read tool is pointed into a skills folder it may not
    read: the skill there is not loaded, and looking for another way in only wastes the user's credits."""
    root = _skills_root_of(canon)
    if root is None or _in_loaded_skill(canon):
        return ""
    rel = os.path.relpath(canon, root)
    folder = "" if rel in (".", "") else rel.split(os.sep)[0]
    if not folder:
        return (" Skills are not browsed as files: the Skills list in your instructions names the ones loaded, "
                "and load_skill reads one.")
    return (f" The skill in '{folder}' is not loaded in this session, so its files are not read. Call "
            f"load_skill(\"{folder}\"): it looks for the skill again and says why if it cannot be loaded. Do "
            "not look for another way to read it.")


def _is_sensitive_canon(canon: str, reading: bool = False) -> bool:
    """Lexical guard for an ALREADY canonical path: secrets patterns, deny list, credential dirs, Eustace homes.
    `reading` is for the tools that only read: the files of a skill loaded in this session are then allowed
    although they are in Eustace's home, because a skill's scripts, templates and reference files are there to
    be used. Secrets patterns and the deny list apply to them all the same, and nothing may write there."""
    name = os.path.basename(canon)
    norm_target = os.path.normcase(os.path.normpath(canon))
    all_patterns = security.guard.SENSITIVE_PATTERNS | _load_custom_deny_patterns()
    for pat in all_patterns:
        if fnmatch.fnmatch(name.lower(), pat.lower()) or fnmatch.fnmatch(norm_target, pat.lower()):
            return True
    if any(security.guard._is_under(canon, d) for d in security.guard.SENSITIVE_DIRS):
        return True
    if reading and _in_loaded_skill(canon):
        return False
    return any(security.guard._is_under(canon, h) for h in security.guard.PROTECTED_HOMES)


def _is_protected_path(target: str) -> bool:
    """True if the model must never write here: the Windows and Program Files trees, the Startup folders,
    PowerShell profile scripts (the last two run code automatically at logon or shell start), and the code
    Eustace itself runs from (CODE_ROOTS, _OWN_CODE): a write there would run at the next start, before any check."""
    if any(security.guard._is_under(target, root) for root in security.guard.PROTECTED_ROOTS + security.guard.CODE_ROOTS):
        return True
    if any(security.guard._is_under(target, own) for own in security.guard._OWN_CODE):
        return True
    folder, name = os.path.split(os.path.normpath(target).lower())
    if fnmatch.fnmatch(name, "*profile.ps1") and os.path.basename(folder) in ("windowspowershell", "powershell"):
        return True
    # Two more places whose files run by themselves, found by name because Documents and AppData can be anywhere:
    # a PowerShell module folder (a module there can take the place of Get-Content in every later command), and
    # Windows Terminal's settings and fragments (a profile's command line runs when its tab opens).
    parts = folder.split(os.sep) + [name]
    pairs = set(zip(parts, parts[1:]))
    return (("windowspowershell", "modules") in pairs or ("powershell", "modules") in pairs or ("microsoft", "windows terminal") in pairs
            or any(a.startswith("microsoft.windowsterminal") and b == "localstate" for a, b in pairs))


def _recheck_after_approval(canon: str, writing: bool = True) -> str | None:
    """Re-validates an approved destination immediately before the sink; returns an error string to abort."""
    try:
        again = _canonical_path(canon)
    except ValueError as e:
        return f"Security Error: destination no longer canonicalizes after approval ({e}); operation aborted."
    if os.path.normcase(again) != os.path.normcase(canon):
        return "Security Error: destination changed between approval and execution; operation aborted."
    if (writing and _is_protected_path(canon)) or _is_sensitive_canon(canon):
        return "Security Error: destination became protected after approval; operation aborted."
    if _has_link_component(canon):
        return "Security Error: destination passes through a symlink or junction; operation aborted."
    return None


def _guard_write(path: str, ext: tuple[str, ...] = ()) -> tuple[str | None, str | None]:
    """(canonical target, None) when the model may write to `path`, else (None, error for the model).
    `ext` lists the accepted extensions; the first is appended when the path has none of them. Every tool
    that writes goes through here, so they all apply the same checks to the same canonical path."""
    target, err = _resolve_model_path(path)
    if not err and ext and not target.lower().endswith(ext):
        target, err = _resolve_model_path(target + ext[0])  # resolve again: the final name may be a link
    if err:
        return None, err
    if _is_protected_path(target):
        return None, "Security Error: Writing to system folders is strictly prohibited."
    if _is_sensitive_canon(target):
        return None, f"Security Error: Writing to protected path '{path}' is prohibited."
    return target, None


def _approve_and_recheck(target: str, title: str, detail: str = "", diff: str = "", writing: bool = True, careful: str = "") -> str | None:
    """Asks for permission, then re-validates the target right before the caller acts on it. A write is
    checkpointed for /undo once it is cleared. Returns None to go ahead or the message to hand back to the model.
    careful: why this save is asked about in the projects folder too (security.permissions._permission)."""
    if not security.permissions._permission("write" if writing else "open_file", title, detail, diff, target=target, careful=careful):
        return "Operation aborted: User did NOT approve this action."
    err = _recheck_after_approval(target, writing)
    if err is None and writing:
        security.checkpoints._checkpoint(target)
    return err


_DROPPED: set[str] = set()   # files the user dragged into this conversation, as canonical paths in one case


def note_dropped(paths: list[str]) -> None:
    """The user dragged these into Eustace and sent them with a request. Pointing at a file is saying Eustace may
    read it, so reading one of them is not asked about again in this conversation. Files only: a dropped folder
    is named to the model like any other path, and reading in it still asks. A protected file stays refused, a
    path through a link is left out, and changing any file asks as it always does."""
    for path in paths:
        try:
            canon = _canonical_path(path)
        except (ValueError, OSError):
            continue
        if os.path.isfile(canon) and not _is_sensitive_canon(canon, reading=True) and not _has_link_component(canon):
            if os.path.normcase(canon) not in _DROPPED:
                _DROPPED.add(os.path.normcase(canon))
                log_event("file_dropped", path=canon)


def _confirm_outside_workspace(canon: str, action: str) -> bool:
    """Reads inside the working directory stay approval-free; anything else needs permission like a write."""
    ws = _workspace_root()
    if security.guard._is_under(canon, ws) or _in_loaded_skill(canon):   # a loaded skill's own files are part of its instructions
        return True
    if os.path.normcase(canon) in _DROPPED and os.path.isfile(canon):   # the user handed Eustace this file (note_dropped)
        # No question, but its words are still another folder's: marked as below, so auto mode asks before a command.
        security.permissions._OUTSIDE_TEXT["outside"] = True
        return True
    allowed = security.permissions._permission(
        "read_outside",
        f"{action} outside the working directory",
        f"[dim]Path:      {escape(_visible_controls(canon))}\nWorkspace: {escape(ws)}[/dim]",
        target=canon,
    )
    # Whatever tool asked, what it hands back now holds names or text from another folder. Said here, where the
    # read is let through, so a tool added later is covered without anyone remembering to list it.
    security.permissions._OUTSIDE_TEXT["outside"] = security.permissions._OUTSIDE_TEXT["outside"] or allowed
    return allowed


def _check_phi_guardrail(target: str, content: str = "") -> str | None:
    """Returns a security error string if the filename or content appears to contain PHI."""
    name = os.path.basename(target).lower()
    if any(fnmatch.fnmatch(name, pat) for pat in security.guard.PHI_FILENAME_PATTERNS):
        return (
            f"Security Policy Block: '{name}' matches a Protected Health Information (PHI) "
            "filename pattern. Processing PHI (such as medical records) is strictly prohibited."
        )
    if content and security.guard.PHI_CONTENT_REGEX.search(content):
        return (
            f"Security Policy Block: '{name}' contains Protected Health Information (PHI) "
            "markers. While CUI and PII are authorized, processing PHI is strictly prohibited."
        )
    return None


_AUDIT_CONTENT_KEYS = {"content", "old_text", "new_text", "text", "html_body", "body"}


def _audit_digest(value) -> str:
    """Size and short hash of a value: enough to correlate log entries without storing the data itself."""
    if isinstance(value, str):
        blob, size = value, f"{len(value)} chars"
    else:
        blob, size = json.dumps(value, sort_keys=True, default=str), f"{type(value).__name__}, {len(value)} items"
    return f"<{size}, sha256:{hashlib.sha256(blob.encode('utf-8', errors='replace')).hexdigest()[:12]}>"


AUDIT_MAX_BYTES = 5_000_000   # past this the file is set aside as audit.1.jsonl before the next record (see _rotate_audit_log)
EVENT_LOG_SOURCE = "Eustace"  # the name the records carry in the Windows Application log
_AUDIT_STATE = {"warned": False, "event_log": None}


def _audit_who() -> dict:
    """What every record says about where it was written: the account, the PC, the Eustace that wrote it, and the
    conversation and request it belongs to."""
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "user": os.environ.get("USERNAME") or os.environ.get("USER") or "",
        "pc": os.environ.get("COMPUTERNAME") or socket.gethostname(),
        "version": core.base.VERSION,
        "conversation": agent.sessions.AUTOSAVE_NAME,
        "turn": security.checkpoints._TURN["id"],
        "mode": ("headless-" if core.env.HEADLESS else "") + security.permissions.PERMISSION_MODE,
        "backend": core.backend.BACKEND_NAME,
        "model": core.models.MODEL,
        "cwd": os.getcwd(),
    }


def _event_log_wanted() -> bool:
    return install.startcmd._on_windows() and core.config._read_config().get("event_log") is True


def _to_event_log(line: str) -> None:
    """The same record in the Windows Application log, for a PC whose logs are collected centrally. Off unless
    config.json has "event_log": true. The source is not registered (that takes an administrator), so Event
    Viewer shows a line about a missing description above the record; the record itself is whole."""
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.RegisterEventSourceW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    advapi.RegisterEventSourceW.restype = wintypes.HANDLE
    advapi.ReportEventW.argtypes = [wintypes.HANDLE, wintypes.WORD, wintypes.WORD, wintypes.DWORD, ctypes.c_void_p,
                                    wintypes.WORD, wintypes.DWORD, ctypes.POINTER(wintypes.LPCWSTR), ctypes.c_void_p]
    advapi.ReportEventW.restype = wintypes.BOOL
    advapi.DeregisterEventSource.argtypes = [wintypes.HANDLE]
    handle = advapi.RegisterEventSourceW(None, EVENT_LOG_SOURCE)
    if not handle:
        raise OSError(f"the Windows event log could not be opened (error {ctypes.get_last_error()})")
    try:
        strings = (wintypes.LPCWSTR * 1)(line[:30000])   # one string of an event holds at most 31,839 characters
        if not advapi.ReportEventW(handle, 0x0004, 0, 1, None, 1, 0, strings, None):   # EVENTLOG_INFORMATION_TYPE
            raise OSError(f"the Windows event log refused the record (error {ctypes.get_last_error()})")
    finally:
        advapi.DeregisterEventSource(handle)


def _write_audit(record: dict) -> None:
    """One record to the audit file and, on Windows, to the Application event log. A record that cannot be
    written is said on screen once per run: work goes on, and the user knows it is not being recorded."""
    line = json.dumps(record, ensure_ascii=False, default=str)
    problem = ""
    try:
        os.makedirs(core.env.EUSTACE_HOME, exist_ok=True)
        _rotate_audit_log()   # here and not only at the start: one long sitting can fill the file many times over
        with open(security.guard.AUDIT_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception as e:
        problem = f"{security.guard.AUDIT_LOG_PATH}: {e}"
    try:
        if _event_log_wanted() and _AUDIT_STATE["event_log"] is not False:
            _to_event_log(line)
            _AUDIT_STATE["event_log"] = True
    except Exception as e:
        _AUDIT_STATE["event_log"] = False   # not tried again this run; the file still gets every record
        install.font._LOG.warning("audit: %s", e)
    if problem and not _AUDIT_STATE["warned"]:
        _AUDIT_STATE["warned"] = True
        install.font._LOG.warning("audit: %s", problem)
        try:
            core.term.console.print(f"  [bold yellow]The audit log could not be written ({escape(problem)}). Eustace keeps "
                          "working, but what it does is not being recorded.[/bold yellow]")
        except Exception:
            pass


def _rotate_audit_log() -> None:
    """A full audit log becomes audit.1.jsonl (taking the place of the one before it) and a new one is started,
    so the file never grows without limit and no record goes before a whole newer file has been written."""
    try:
        if os.path.getsize(security.guard.AUDIT_LOG_PATH) > AUDIT_MAX_BYTES:
            os.replace(security.guard.AUDIT_LOG_PATH, security.guard.AUDIT_LOG_PATH[:-len(".jsonl")] + ".1.jsonl")
    except OSError:
        pass


def log_event(event: str, **details) -> None:
    """A record of something other than a tool call: Eustace starting, a mode switched, a file or skill trusted,
    a rule saved or removed, the service's address or key changed, a request received, an update. Text the user
    typed or a file contains appears as size + hash, like everywhere else in the log."""
    try:
        _write_audit({**_audit_who(), "event": event, **{k: v for k, v in details.items() if v not in (None, "")}})
    except Exception:
        pass


def log_audit_event(tool_name: str, args: dict, decision: str, result: str):
    """Appends a structured audit record to ~/.eustace/audit.jsonl.

    The log records what was done, not the data it touched: file contents, document values and tool output
    appear only as size + hash. Paths, commands, and error text are kept verbatim."""
    try:
        safe_args = {}
        for k, v in args.items():
            if isinstance(v, (dict, list)) or (isinstance(v, str) and (k in _AUDIT_CONTENT_KEYS or (len(v) > 200 and k != "command"))):
                safe_args[k] = _audit_digest(v)
            else:
                safe_args[k] = v

        res_str = str(result)
        failed = res_str.startswith(("Error", "Security", "Operation aborted"))
        _write_audit({
            **_audit_who(),
            "event": "tool",
            "tool": tool_name,
            "args": safe_args,
            "decision": decision,
            "status": "error" if failed else "ok",
            "result_preview": res_str[:200] if failed or res_str.startswith("Success") else _audit_digest(res_str),
        })
    except Exception:
        pass


def build_unified_diff(old_text: str, new_text: str, path: str) -> str:
    """Generates a unified diff string between old_text and new_text."""
    lines = list(difflib.unified_diff(
        old_text.splitlines(),
        new_text.splitlines(),
        fromfile=f"a/{os.path.basename(path)}",
        tofile=f"b/{os.path.basename(path)}",
        n=3,
        lineterm="",
    ))
    # Lines are compared without their endings (joining them with endings ran the last two together when the
    # text had no final newline), so say explicitly when the only difference left is that final newline.
    if old_text and new_text and old_text.endswith("\n") != new_text.endswith("\n"):
        lines.append("\\ Final newline " + ("removed" if old_text.endswith("\n") else "added"))
    return "\n".join(lines)


class CLIApprovalHandler:
    """Approval prompt with a diff preview: an arrow-key menu on a real console, a typed letter otherwise.
    "Approve all" covers further calls of the *same tool* for the rest of the session (until Eustace closes, /new, or
    /resume); requests marked always_ask (shell commands, access outside the working directory, dev-mode data
    warnings, instruction files) are never covered by it. Callers go through _permission(), which decides first
    whether the prompt is needed at all (auto mode, allow rules)."""

    def __init__(self):
        self.approved_tools: set[str] = set()
        self.current_tool = ""   # set by the agent loop before each tool runs
        self.last_decision = "auto"
        self.last_feedback = ""  # what the user typed when denying with "tell Eustace what to do instead"
        self.rule_candidate = None  # set by _permission(): the allow rule "Yes, and always allow" would save
        self.context = None         # set by _permission(): {"kind", "target", "command"} of the request

    def reset_turn(self):
        self.last_decision = "auto"

    def reset_session(self):
        """A new conversation (/new, /resume) forgets what was approved for the old one."""
        self.approved_tools.clear()
        self.last_decision = "auto"

    def request_approval(self, action_title: str, detail_text: str = "", diff_text: str = "", always_ask: bool = False) -> bool:
        # Bind the display to the bytes that will act: control characters (CR, ESC, VT, FF...) that rich
        # would silently drop or the terminal would interpret are made visible before anything is rendered.
        action_title = _visible_controls(action_title)
        if not always_ask and self.current_tool in self.approved_tools:
            self.last_decision = "approved_all_session"
            how = ("Not asked, because you said yes to this kind of change for this session" if ui.view.SCREEN is not None
                   else f"Auto-approved ({self.current_tool} this session)")
            core.term.console.print(f"  [dim green]✓ {escape(how)}: {escape(action_title)}[/dim green]")
            return True

        self.last_feedback = ""
        rows = ui.widgets._diff_rows(_visible_controls(diff_text.replace("\r\n", "\n"))) if diff_text else []
        hidden = len(rows) - DIFF_PREVIEW_LINES
        width = max(core.term.console.width - 4, 40)
        if rows:
            body = ui.widgets._render_diff(rows[:DIFF_PREVIEW_LINES], width)
            if hidden > 0:
                body.append(f"\n... ({hidden} more diff lines; press V to view all of them)", style="dim")
        else:
            body = detail_text or escape(action_title)

        can_approve_all = not always_ask and bool(self.current_tool)
        rule = self.rule_candidate
        interactive = ui.view.SCREEN is not None
        keys = "[bold yellow]\\[Y][/bold yellow] Approve   [bold yellow]\\[N][/bold yellow] Deny"
        if can_approve_all:
            keys += f"   [bold yellow]\\[A][/bold yellow] Approve all {escape(self.current_tool)} this session"
        if rule:
            keys += f"   [bold yellow]\\[R][/bold yellow] Always allow {escape(_visible_controls(rule))}"
        if hidden > 0:
            keys += "   [bold yellow]\\[V][/bold yellow] View Full Diff"

        cut = False
        core.term.console.print()
        if ui.view.SCREEN is not None and self.context:
            cut = self._plain_card(action_title, detail_text, diff_text)
        else:
            if rows and detail_text:
                core.term.console.print(f"  {detail_text}")
            core.term.console.print(
                Panel(
                    body,
                    title=f"[bold yellow]! Approval Required: {escape(action_title)}[/bold yellow]",
                    subtitle=None if interactive else keys,
                    border_style="yellow",
                    box=ui.status._panel_box(),
                    padding=(0, 1),
                )
            )

        while True:
            choice = (self._ask_menu(can_approve_all, hidden > 0 or cut, rule) if interactive
                      else self._ask_typed(can_approve_all, hidden > 0 or cut, rule))
            if choice != "view":
                break
            core.term.console.print(ui.widgets._render_diff(rows, max(core.term.console.width, 40)))

        if choice == "rule":
            saved = security.permissions.add_allow_rule(rule)
            core.term.console.print(f"  [dim green]✓ Approved, and {'saved' if saved else 'could not save'} the rule "
                          f"{escape(_visible_controls(rule))}[/dim green]")
            self.last_decision = "approved_rule_saved" if saved else "approved_user"
            return True
        if choice == "all":
            self.approved_tools.add(self.current_tool)
            self.last_decision = "approved_all_session"
            return True
        if choice == "yes":
            self.last_decision = "approved_user"
            return True

        self.last_decision = "denied_user"
        return False

    PLAIN_PREVIEW_LINES = 6
    PLAIN_PREVIEW_CHARS = 200

    def _plain_card(self, action_title: str, detail_text: str, diff_text: str) -> bool:
        """The full-screen view's approval card: what will happen, in plain words, with a short preview. Nothing
        is left out that the plain prompt's panel shows: the file's folder is named, a command is shown whole, every
        warning in detail_text is printed, and V shows every changed line. Returns whether the preview was cut."""
        more = 0
        kind, target, command = (self.context.get(k) for k in ("kind", "target", "command"))
        name = _visible_controls(os.path.basename(target or "")) or _visible_controls(target or "")
        where = _visible_controls(security.checkpoints._friendly_folder(os.path.dirname(target))) if target else ""
        body = Text()
        if kind == "write" and target and self.context.get("many"):
            many = self.context["many"]
            head = "Save these files?" if many != 1 else "Save this file?"
            body.append(f"Eustace wants to save {many} new file{'s' if many != 1 else ''} in ")
            body.append(_visible_controls(security.checkpoints._friendly_folder(target)), style="bold")
            body.append(".\n")
            body.append("Nothing you have will be replaced. You can undo it afterwards.", style="dim")
        elif kind in ("write", "write_instructions") and target:
            exists = os.path.isfile(target)
            head = "Change this file?" if exists else "Save this file?"
            body.append(f"Eustace wants to {'change' if exists else 'create'} ")
            body.append(name, style="bold")
            body.append(f" in {where}.\n")
            body.append("You can put it back afterwards with /undo." if exists else
                        "It's a new file, so nothing you have will be replaced. You can undo it afterwards.", style="dim")
            if kind == "write_instructions":
                body.append("\nThis file changes how Eustace behaves or runs by itself later, so it always asks.", style="yellow")
        elif kind == "shell":
            head = "Run this command?"
            body.append(_visible_controls(command or action_title), style="bold")
            body.append("\nWhat a command changes can't be put back with /undo.", style="dim")
        elif kind == "read_outside":
            head = "Look outside your working folder?"
            body.append(f"{action_title.replace(' outside the working directory', '')}: ")
            body.append(name, style="bold")
            body.append(f" in {where}." if where else ".")
        elif kind == "web_search":
            head = "Search the web?"
            body.append("Eustace wants to search for:\n")
            body.append(_visible_controls(command or ""), style="bold")
            body.append("\nThese words leave this PC for a public web search. Check that they hold nothing sensitive.", style="dim")
        elif kind == "open_file":
            head = "Open this?"
            body.append("Eustace wants to open ")
            body.append(name, style="bold")
            body.append(f" in {where}, in the program Windows uses for it.")
        elif kind == "outlook_setup":
            head = "Change your Outlook setup?"
            body.append("Eustace wants to: ")
            body.append(_visible_controls(action_title), style="bold")
        elif kind == "outlook":
            head = "Do this in Outlook?"
            body.append("Eustace wants to: ")
            body.append(_visible_controls(action_title), style="bold")
            body.append("\nEustace never sends mail itself: a draft waits in Outlook for you to check and send.", style="dim")
        elif kind == "clipboard_read":
            head = "Read what you copied?"
            body.append("Eustace wants to read the text you last copied (the clipboard).\n")
            body.append("It goes to the AI service with your request, like anything else Eustace reads.", style="dim")
        elif kind == "clipboard_write":
            head = "Put this on your clipboard?"
            body.append("Eustace wants to copy the text below, ready for you to paste with Ctrl+V.\n")
            body.append("It takes the place of what you last copied.", style="dim")
        elif kind == "undo":
            head = "Undo this?"
            body.append(action_title.rstrip(".") + ".")
            lost = self.context.get("lost") or 0
            if lost:
                body.append(f"\n{lost} file{'s were' if lost != 1 else ' was'} edited after Eustace changed {'them' if lost != 1 else 'it'}. Those edits will be lost.", style="yellow")
        else:
            head = "Allow this?"
            body.append(action_title)
        # From the same rows V shows: a line of the file that itself begins "++" or "--" reads like a diff's header
        # when the diff's text is searched for them, and was left out of the preview.
        rows = ui.widgets._diff_rows(_visible_controls(diff_text.replace("\r\n", "\n"))) if diff_text else []
        added = [new for kind, _, _, _, new in rows if kind == "chg" and new is not None]
        removed = [old for kind, _, old, _, _ in rows if kind == "chg" and old is not None]
        clipped = False
        said = body.plain   # what will happen, before the preview of the change is put under it
        if added or removed:
            if removed:
                body.append(f"\n\n{len(added)} line{'s' if len(added) != 1 else ''} added, {len(removed)} removed:", style="dim")
            else:
                body.append("\n\nIt starts like this:" if len(added) > self.PLAIN_PREVIEW_LINES else "\n\nWhat it will say:", style="dim")
            shown = ([("- ", ln, "red") for ln in removed] + [("+ ", ln, "green") for ln in added]) if removed \
                else [("", ln, "") for ln in added]
            for mark, ln, style in shown[:self.PLAIN_PREVIEW_LINES]:
                body.append("\n  " + mark + ln[:self.PLAIN_PREVIEW_CHARS], style=style)
                if len(ln) > self.PLAIN_PREVIEW_CHARS:
                    clipped = True
                    body.append(f" ... ({len(ln) - self.PLAIN_PREVIEW_CHARS:,} more characters on this line; press V)", style="dim")
            more = len(shown) - self.PLAIN_PREVIEW_LINES
            if more > 0:
                body.append(f"\n  ... and {more} more line{'s' if more != 1 else ''} (press V to see every change)", style="dim")
        card = {"head": head, "said": said, "cells": _changed_cells(removed, added, detail_text),
                "lines": [[mark.strip(), ln[:self.PLAIN_PREVIEW_CHARS]] for mark, ln, _ in shown[:self.PLAIN_PREVIEW_LINES]] if added or removed else [],
                "counts": [len(added), len(removed)], "more": max(more, 0),
                # what the card does not already say: the tool's own account and the whole change. (The sentence above
                # is on the card, and its "press V" belongs to the terminal view.)
                "details": "\n".join(part for part in (Text.from_markup(detail_text).plain if detail_text else "", _diff_plain(rows)) if part)}
        if kind == "undo":   # each file by name with what happens to it; the full paths are under Show details
            card["lines"] = [["", f"{_visible_controls(name)}: {what}"] for name, what in self.context.get("files") or []]
        left = max(len(removed), len(added)) and _changed_cells(removed, added, detail_text, whole=True)
        if left and len(left) > len(card["cells"]):   # a long table is cut: said under it, never left to be assumed whole
            card["cells_more"] = len(left) - len(card["cells"])
        if ui.view.SCREEN is not None and ui.view.SCREEN.show_card("approval", card):
            # a view that draws the card itself (the window): the printed card and its warnings stay in the
            # conversation, one click away, and the card shows all of it under "Show details"
            ui.view._detail("  " + escape(body.plain).replace("\n", "\n  "))
            if detail_text:
                ui.view._detail(f"  {detail_text}")
        else:
            core.term.console.print(Panel(body, title=f"[bold yellow]{head}[/bold yellow]", title_align="left", border_style="yellow",
                                box=ui.status._panel_box(), padding=(0, 1)))
            if detail_text:
                core.term.console.print(f"  {detail_text}")
        if target:
            ui.view._detail(f"  [dim]{escape(_visible_controls(action_title))}[/dim]")
        return more > 0 or clipped

    def _rule_in_words(self, rule: str) -> str:
        """The choice that saves an allow rule, in the full-screen view: what the rule covers, said the way a
        person would. The rule itself is shown under the list while the choice is highlighted."""
        kind, target = (self.context or {}).get("kind"), (self.context or {}).get("target")
        if kind == "shell" or not target:
            return "Yes, and never ask again for this exact command" if kind == "shell" else f"Yes, and always allow {_visible_controls(rule)}"
        if not rule.endswith("/**)"):   # too wide a folder to open up with one click (the home folder, a drive): this file only
            return "Yes, and never ask again " + ("before reading this file" if kind == "read_outside" else "for changes like this to this file")
        folder = _visible_controls(security.checkpoints._friendly_folder(target if os.path.isdir(target) else os.path.dirname(target)))
        # write_file and edit_file save whatever they are given: the rule covers a script as much as a note
        what = ("before reading" if kind == "read_outside" else "before saving a file of any type" if self.current_tool in ("write_file", "edit_file")
                else "for changes like this")
        return f"Yes, and never ask again {what} in {folder} or the folders in it"

    def _ask_typed(self, can_approve_all: bool, can_view: bool, rule: str | None = None) -> str:
        """Plain typed prompt (no real console, EUSTACE_PLAIN=1, or no view could start)."""
        options = ["y", "n"] + (["a"] if can_approve_all else []) + (["r"] if rule else []) + (["v"] if can_view else [])
        core.term.console.print(f"  [bold yellow]Choice ({'/'.join(options)}) \\[default: N]:[/bold yellow] ", end="")
        # Whole-word answers only: stray typed-ahead text that merely starts with "y" must not approve
        answer = ui.view._typed().strip().lower()
        if answer in ("v", "view") and can_view:
            return "view"
        if answer in ("a", "all") and can_approve_all:
            return "all"
        if answer in ("r", "rule") and rule:
            return "rule"
        return "yes" if answer in ("y", "yes") else "no"

    @staticmethod
    def _not_done(kind) -> str:
        """What is left in the conversation after a no, in the words of the question that was asked."""
        return {"write": "Not saved", "write_many": "Not saved", "write_instructions": "Not saved", "shell": "Not run",
                "web_search": "Not searched", "open_file": "Not opened", "clipboard_write": "Not copied"}.get(kind, "Not allowed")

    def _ask_menu(self, can_approve_all: bool, can_view: bool, rule: str | None = None) -> str:
        """Arrow-key menu. Choosing "tell Eustace what to do instead" denies the action and records the user's
        words in last_feedback, which the agent loop passes to the model with the tool result."""
        plain = ui.view.SCREEN is not None and bool(self.context)
        kind = (self.context or {}).get("kind")
        yes = {"write": "Yes, save it", "write_instructions": "Yes, save it", "shell": "Yes, run it",
               "web_search": "Yes, search"}.get(kind, "Yes") if plain else "Yes"
        if kind == "undo":
            yes = "Yes, undo it"
        options = [("yes", yes)]
        if can_approve_all:
            options.append(("all", "Yes, and don't ask again for this kind of change this session" if plain
                            else f"Yes, and don't ask again for {self.current_tool} this session"))
        if kind == "undo":   # nothing reads what would be typed: an undo is the person's own, not a step of Eustace's to steer
            options.append(("no", "No, keep everything"))
        else:
            options.append(("tell", "No, and tell Eustace what to do instead"))
        notes = None
        if rule:  # last, so the numbers of the existing choices never move (3 stays "No" where it was)
            options.append(("rule", self._rule_in_words(rule) if plain else f"Yes, and always allow {_visible_controls(rule)}"))
            notes = {"rule": f"Saves the rule {_visible_controls(rule)}\nIt holds in every later conversation too. "
                             "/permissions lists the saved rules and removes them."} if plain else None
        choice = ui.widgets._ask_menu("Do you want to proceed?", options, allow_view=can_view, notes=notes)
        if choice == "tell":
            self.last_feedback = ui.widgets._ask_line("What should Eustace do instead? ")
            said = self._not_done(kind) if plain else "Denied"
            core.term.console.print(f"  [dim]× {said}{'. You said: ' + escape(_sanitize_for_display(self.last_feedback)) if self.last_feedback else ''}[/dim]")
            return "no"
        every = "this kind of change for the rest of this session" if plain else f"further {self.current_tool} calls this session"
        core.term.console.print({"yes": "  [dim green]✓ Approved[/dim green]", "all": f"  [dim green]✓ Approved, and for {escape(every)}[/dim green]",
                       "view": "", "no": "", None: "" if kind == "undo" else f"  [dim]× {self._not_done(kind) if plain else 'Denied'}[/dim]"}.get(choice, ""))
        if choice == "no":
            return "no"
        return choice or "no"


CARD_DIFF_LINES = 400   # of a change, under an approval card's "Show details"


def _diff_plain(rows: list[tuple]) -> str:
    """A diff's rows (ui.widgets._diff_rows) as plain lines: "- " before a removed line, "+ " before an added one."""
    out = []
    for kind, _, old, _, new in rows:
        if kind == "chg":
            out += ([f"- {old}"] if old is not None else []) + ([f"+ {new}"] if new is not None else [])
        elif kind == "sep":
            out.append("...")
        elif old is not None:
            out.append(f"  {old}")
    more = len(out) - CARD_DIFF_LINES
    return "\n".join(out[:CARD_DIFF_LINES] + ([f"... and {more} more lines"] if more > 0 else []))


def _changed_cells(removed: list[str], added: list[str], detail_text: str = "", whole: bool = False) -> list[list[str]]:
    """Only what changed in a table's rows, for an approval card: [column, before, after] for each cell that
    differs. A row of a tracker is shown in a diff as its cells joined by " | "; when every removed line has an
    added line with as many cells, the cells are compared one by one. The column's heading comes from the
    "header row" line of the tool's own description when it has as many cells. [] when the change is not rows
    of a table, and the caller shows the lines instead."""
    if not removed or len(removed) != len(added):
        return []
    split = lambda line: [cell.strip() for cell in line.split(" | ")]
    pairs = [(split(old), split(new)) for old, new in zip(removed, added)]
    if any(len(old) != len(new) or len(old) < 2 for old, new in pairs):
        return []
    heads = []
    for line in (Text.from_markup(detail_text).plain if detail_text else "").splitlines():
        found = re.search(r"header row \d+:\s*(.+)$", line)
        if found:
            heads = split(found.group(1))
            break
    cells = []
    for old, new in pairs:
        row = old[0] if old[0] == new[0] else ""   # the row's first cell names it (an action's number) when it did not change
        for at, (before, after) in enumerate(zip(old, new)):
            if before != after:
                column = heads[at] if len(heads) == len(old) else f"Column {at + 1}"
                cells.append([f"{row}  {column}".strip() if len(pairs) > 1 else column, before, after])
    return cells if whole else cells[:40]


DIFF_PREVIEW_LINES = 100
# A run with -p has nobody to ask. What would have asked is refused, and the model is told why, so it finishes
# what it can and says what it left undone instead of trying another way in.
HEADLESS_DENIED = "denied_nobody_to_ask"
HEADLESS_DENIAL_NOTE = (
    "Nobody is here to approve this: Eustace is carrying out one request by itself, with no window. Do not try "
    "it again or look for another way to do the same thing. Finish what needs no approval, and say in your "
    "answer what was left undone and that it needed approval.")
HEADLESS_NO_ANSWER = (
    "Nobody is here to answer: Eustace is carrying out one request by itself, with no window. Use your best "
    "judgment, and say in your answer what you assumed.")

APPROVAL_HANDLER = CLIApprovalHandler()
