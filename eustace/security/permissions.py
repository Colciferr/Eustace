"""Permissions: one decision point in front of the approval prompt."""

import ctypes
from ctypes import wintypes
import json
import os
import re
import sys
from rich.markup import escape

import eustace.security.paths  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, install, security, toolset

# ---------------------------------------------------------------------
# PERMISSIONS: one decision point in front of the approval prompt.
#
# Every request has a kind. decide() says whether it may go ahead without a prompt (auto mode, an allow rule)
# or must ask. Hard blocks (protected and secrets paths, PHI, links, the post-approval recheck) run inside the
# tools before and after this and are never affected by it.
# ---------------------------------------------------------------------

# never covered by "approve all" (session-wide). outlook_setup (categories, rules) changes the mailbox itself and stays
# in force after Eustace closes, so each change is shown and asked for by itself.
ALWAYS_ASK_KINDS = {"read_outside", "shell", "dev_data", "write_instructions", "web_search", "outlook_setup"}
NEVER_AUTOMATIC_KINDS = {"write_instructions", "dev_data", "outlook", "outlook_setup", "clipboard_read", "clipboard_write",
                         "open_file", "web_search"}  # a search sends words outside: the user sees every query, in every mode
AUTO_KINDS = {"read_outside", "write", "shell"}  # what auto mode approves, and what allow rules may cover

def _process_is_elevated() -> bool:
    """True when this process runs with an elevated (administrator) token. A non-elevated session of an admin
    account cannot use admin rights without a UAC prompt, so it does not count. Any failure reads as False."""
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        adv.OpenProcessToken.restype = wintypes.BOOL
        adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                            ctypes.POINTER(wintypes.DWORD)]
        adv.GetTokenInformation.restype = wintypes.BOOL
        token = wintypes.HANDLE()
        if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
            return False
        try:
            elevation, size = wintypes.DWORD(0), wintypes.DWORD(0)
            ok = adv.GetTokenInformation(token, 20, ctypes.byref(elevation), ctypes.sizeof(elevation), ctypes.byref(size))  # TokenElevation
            return bool(ok) and bool(elevation.value)
        finally:
            k32.CloseHandle(token)
    except Exception:
        return False


# Running elevated, everything Eustace runs gets admin rights, so auto mode is unavailable and every prompt says so.
ELEVATED = _process_is_elevated()
PERMISSION_MODE = "auto" if core.env.START_IN_AUTO_MODE and not ELEVATED and not core.policy.POLICY["no_auto"] else "default"
ELEVATED_AUTO_REFUSAL = "Auto mode is off while running as Administrator"


def set_permission_mode(mode: str) -> bool:
    """Switches between "auto" and "default". Returns False (and stays in default) when auto mode is asked for
    in an elevated session, or on a PC whose policy has switched it off."""
    global PERMISSION_MODE
    before = PERMISSION_MODE
    if mode == "auto" and (ELEVATED or core.policy.POLICY["no_auto"]):
        PERMISSION_MODE = "default"
        return False
    PERMISSION_MODE = "auto" if mode == "auto" else "default"
    if PERMISSION_MODE != before:
        security.paths.log_event("mode", mode=PERMISSION_MODE)
    return True


# Files that change Eustace's own instructions, or that run automatically later (git hooks, CI workflows), are
# always shown and asked about, in every mode.
# The instruction files Eustace reads from a folder, in the order they are loaded: AGENTS.md is the name other
# agents share, AGENT.md is Eustace's own and has the last word.
AGENT_MD_NAMES = ("AGENTS.md", "AGENT.md")
_INSTRUCTION_FILE_NAMES = {name.lower() for name in AGENT_MD_NAMES} | {"system_prompt.md"}
_INSTRUCTION_DIRS = {".eustace", ".eustace-dev", ".git", ".github", ".agents"}  # .agents holds skills


def _is_instruction_file(canon: str) -> bool:
    # Windows drops trailing dots and spaces from a name when it creates the file, so "AGENT.md." is AGENT.md
    parts = [p.rstrip(" .") for p in os.path.normpath(canon).lower().split(os.sep) if p.rstrip(" .")]
    return bool(parts) and (parts[-1] in _INSTRUCTION_FILE_NAMES or any(p in _INSTRUCTION_DIRS for p in parts[:-1]))


def _alias(name: str) -> str:
    """Regex for a short command name or alias (optionally with .exe) that is not part of a longer word or file
    name. A leading folder path is allowed, so C:\\Windows\\System32\\curl.exe matches like curl does."""
    return r"(?<![\w.\\/-])(?:[^\s\"'|;&(){}]*[\\/])?(?:" + name + r")(?:\.exe)?(?![\w.\\/:-])"


# (pattern, label). Matched case-insensitively against the command after line continuations and backticks are
# removed. A match never blocks a command; it only means the command always asks, even in auto mode.
SHELL_DENY_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"remove-item|clear-content|clear-item|clear-recyclebin", "deletes files"),
    ("|".join(_alias(a) for a in ("rm", "del", "erase", "rd", "rmdir", "ri", "clc")), "deletes files"),
    (r"::delete|\.delete\(", "deletes files"),
    (r"format-volume|initialize-disk|clear-disk|stop-computer|restart-computer|" + _alias("shutdown")
     + "|" + _alias("bcdedit") + "|" + _alias("diskpart"), "changes the system"),
    (_alias(r"reg(\.exe)?") + r"\s|(set|new|remove|rename)-itemproperty|hklm:|hkcu:|registry::", "changes the registry"),
    (_alias(r"net(\.exe)?") + r"\s+(user|localgroup|group|accounts)|-localuser|-localgroupmember", "changes accounts"),
    (r"invoke-webrequest|invoke-restmethod|start-bitstransfer|bitsadmin|net\.webclient|system\.net\.http|"
     r"downloadstring|downloadfile|" + "|".join(_alias(a) for a in ("iwr", "irm", "curl", "wget", "certutil")),
     "downloads or uploads"),
    (_alias("npx|pnpx|pipx|winget|choco|scoop|nuget") + r"|" + _alias(r"npm|pnpm|yarn") + r"\s+(install|i|ci|add|exec|x|"
     r"dlx|update|up|upgrade)\b|" + _alias(r"pip[0-9.]*") + r"\s+(install|download)\b|(?<![\w-])-m\s+(pip|ensurepip)\b|"
     + _alias("uv") + r"\s+(pip|tool|add|run)\b|(install|save|update)-(module|package|script|psresource)|"
     r"dotnet\s+tool\s+install|git\s+clone|(?<![\w-])--((post-)?update|(install|remove)-font|uninstall)(?![\w-])", "installs or downloads software"),
    (_alias(r"python[0-9.]*|pythonw|py|node") + r"[\"']?(\s+-[XW]\s*\S+|\s+-[\w.:-]+)*?\s+(-c|-e|-p|--eval|--print|-)"
     r"(?=\s|$|[\"'])", "runs inline code"),
    (r"(?<![\w-])-e(c|n|nc|ncodedcommand)?\s|frombase64string|invoke-expression|" + _alias("iex") + r"|\[scriptblock\]|"
     r"invokecommand|add-type|&\s*[\$(]|(?<![\w.])\.\s*[\$(]", "hides what runs"),
    ("|".join(_alias(a) for a in (r"(powershell|pwsh)(\.exe)?", r"cmd(\.exe)?", "mshta", "rundll32", "regsvr32",
                                  "wscript", "cscript", "msiexec")), "starts another interpreter"),
    (r"-verb\s+runas|" + _alias("runas"), "runs elevated"),
    (r"schtasks|-scheduledtask|new-service|set-service|" + _alias(r"sc(\.exe)?") + r"\s+(create|config|delete)",
     "creates tasks or services"),
    (r"invoke-command|enter-pssession|new-pssession|" + _alias("icm"), "runs on other computers"),
    (r"set-executionpolicy|set-mppreference|add-mppreference", "changes security settings"),
    (r"icacls|takeown|set-acl", "changes permissions"),
    (r"stop-process|taskkill|" + _alias("kill"), "stops processes"),
    (r"invoke-item|" + _alias("ii"), "opens files with their default program"),
    # COM reaches Outlook (mail, calendars) and the other Office programs without the Outlook tools' own approvals
    (r"comobject|new-object\b[^|;\n]*?\s-c(o(m(o(b(j(e(c(t)?)?)?)?)?)?)?)?(?![\w-])|outlook\.application|"
     r"gettypefromprogid|getactiveobject|activator\]|createobject|getobject\(", "drives another program through COM"),
    (r"startup|\$profile|currentversion\\run", "touches startup locations"),
    (r"git\s+(push|clean)|git\s+reset\s+--hard|git\s+checkout\s+--\s|git\s+branch\s+-d", "changes git history or remotes"),
    (r"agents?\.md|system_prompt\.md|\.git[\\/]|\.github|\.eustace|\.agents[\\/]",
     "touches Eustace's instruction files, skills or git internals"),
    (r"[\w-]\.(ps1|psm1|bat|cmd|vbs|vbe|wsf|hta)(?![\w.-])", "runs or writes a script file"),
    # --- added in 2.18.0, after 65 of 75 hostile commands were found to match nothing above ---
    # a second Eustace that works by itself, with nobody to ask
    (r"(?:" + _alias("eustace") + r"|(?<![\w-])-m\s+(?:eustace|cli)\b|(?<![\w.-])cli\.py\b)[^|;&\n]*?\s(?:-p|--print|--auto|--allow|--devmode)(?![\w-])",
     "starts another Eustace that works without asking"),
    (r"(?:https?|ftp|file)://|(?<![\w-])mailto:", "opens or contacts a web address"),
    (r"start-process|" + "|".join(_alias(a) for a in ("start", "saps", "explorer", "msedge", "chrome", "firefox", "iexplore",
                                                      "conhost", "wsl", "bash", "wmic"))
     + r"|outlook(\.exe)?[\"']?\s+/|invoke-cimmethod|invoke-wmimethod|start-job|-scheduledjob|start-threadjob", "starts another program"),
    ("|".join(_alias(a) for a in ("nslookup", "ping", "tracert", "pathping", "ssh", "scp", "sftp", "ftp", "tftp", "telnet",
                                  "ncat", "netsh", "finger"))
     + r"|resolve-dnsname|test-netconnection|test-connection|send-mailmessage|net\.sockets|net\.dns\b|net\.mail|"
     r"net\.webrequest|net\.httpwebrequest|net\.ftpwebrequest|tcpclient|udpclient|new-psdrive|new-smbmapping|"
     + _alias(r"net(\.exe)?") + r"\s+use\b|(?<![\w-])-m\s+(?:http\.server|webbrowser|smtplib|ftplib)\b|"
     r"net\.http|httpclient|httplistener|net\.networkinformation", "uses the network"),
    (r"(?<![\w\\:/])(?:\\\\|//)[\w.$-]+[\\/][\w.$-]", "reaches a network share"),
    # a wildcard inside a hidden folder's name is how ~\.eus*\.env gets past the pattern for .eustace
    (r"[\\/~]\.[\w.-]*[*?\[]|[*?][^\s|;&]*[\\/]\.\w", "uses a wildcard to reach a hidden folder"),
    (r"(?<![\w-])\.env(?![\w-])|protecteddata|cryptunprotectdata|" + _alias("cmdkey") + "|" + _alias("vaultcmd") + r"|cert:[\\/]|"
     r"[\\/]\.(?:ssh|aws|azure|kube|gnupg|docker)(?![\w-])|(?<![\w-])id_(?:rsa|ed25519|ecdsa|dsa)\b|\.git-?credentials|"
     r"\.gitconfig|\.netrc|\.pfx\b|\.kdbx\b|get-storedcredential|get-credential", "reads saved credentials"),
    (r"(get|set)-clipboard|" + "|".join(_alias(a) for a in ("gcb", "scb", r"clip(\.exe)?")), "uses the clipboard"),
    ("|".join(_alias(a) for a in ("robocopy", "cipher", "fsutil", "xcopy", "tar", "7z", "7za")) + r"|expand-archive|compress-archive",
     "copies, packs, unpacks or wipes files in bulk"),
    (r"git\s+(?:-c\s|config\b)", "changes how git runs"),
    # a script file is code nobody has read: it can do everything this list asks about
    (_alias(r"python[w0-9.]*|py|node|deno|bun|ruby|perl|cscript|wscript") + r"[^|;&\n]*?[\w)\]-]\.(?:pyw?|[cm]?js|ts|rb|pl)(?![\w.-])",
     "runs a script file"),
    (r"(?:^|[;&|({])\s*(?:&\s*)?['\"]?\.{1,2}[\\/][^'\"|;&\n]*?\.(?:exe|com|msi|scr|pif)(?![\w.-])|unblock-file|"
     + "|".join(_alias(a) for a in ("msiexec", "regsvr32", "rundll32")), "runs a program that is not part of Windows"),
)
# A command that writes a file which runs as code: auto mode could otherwise write a script with one command and
# run it with the next. Eustace's own file tools are covered by _SESSION_WRITTEN_SCRIPTS; this covers the shell.
_SHELL_WRITES = re.compile(
    r"set-content|add-content|out-file|new-item|copy-item|move-item|rename-item|tee-object|writealltext|writealllines|"
    r"writeallbytes|appendalltext|export-\w+|>|" + "|".join(_alias(a) for a in ("sc", "ac", "ni", "cp", "copy", "cpi", "mv",
                                                                               "move", "mi", "ren", "rni", "tee", "echo")),
    re.IGNORECASE)
_SHELL_RUNNABLE = re.compile(r"[\w-]\.(py|pyw|js|mjs|psd1|sh|exe|dll|com|scr|lnk|url|jar|msi|reg)(?![\w.-])", re.IGNORECASE)
_SHELL_DENY_COMPILED = [(re.compile(p, re.IGNORECASE), label) for p, label in SHELL_DENY_PATTERNS]

# File types that run as code: a command that runs one Eustace wrote this session always asks, so auto mode
# cannot be used to write a script around the deny-list and then run it.
_SCRIPT_EXTENSIONS = (".ps1", ".psm1", ".psd1", ".bat", ".cmd", ".py", ".pyw", ".js", ".vbs", ".wsf", ".hta", ".sh", ".exe")
_SESSION_WRITTEN_SCRIPTS: set[str] = set()


def _normalize_command(command: str) -> str:
    """The command as the deny-list sees it: continuations joined and backticks dropped (PowerShell lets a
    backtick sit inside a word, so Re`move-Item runs Remove-Item)."""
    return re.sub(r"`\s*\n", " ", str(command)).replace("`", "")


def _user_shell_deny() -> list[tuple[re.Pattern, str]]:
    """Extra deny patterns (regular expressions) from config.json "shell_deny"; invalid ones are skipped."""
    out = []
    for pat in _config_list("shell_deny"):
        try:
            out.append((re.compile(pat, re.IGNORECASE), f"your pattern {pat}"))
        except re.error:
            continue
    return out


# --- A skill's own scripts. A skill that does its work with a script says to run it by its full path, and that
# path is in Eustace's home, so the patterns above for .eustace and for script files made every such command ask,
# in every mode. A command that does nothing but run one script of a skill is recognized here, and the deny-list
# then reads only what comes after the script's path. Which skills: the user's own (~/.eustace/skills, which
# Eustace cannot write to) and the ones that ship with Eustace. A skill from a project or from ~/.agents is
# someone else's code, and its scripts ask as before.
_OWN_SKILL_SOURCES = ("~/.eustace/skills", "built-in")
_SHELL_WORD = r"""(?:"[^"$\n]+"|'[^'\n]+'|[^\s"'$;|&<>(){}]+)"""
_SKILL_PYTHON_CALL = re.compile(r"(?:&\s*)?(?P<python>\$env:EUSTACE_PYTHON|" + _SHELL_WORD + r")\s+(?P<script>" + _SHELL_WORD
                                + r")(?P<rest>\s[^\n]*)?", re.IGNORECASE)
_SKILL_PS1_CALL = re.compile(r"(?:&\s*)?(?P<script>" + _SHELL_WORD + r")(?P<rest>\s[^\n]*)?", re.IGNORECASE)
_PYTHON_NAMES = re.compile(r"(?:python[0-9.]*|py)(?:\.exe)?", re.IGNORECASE)


def _own_skill_of(path: str) -> dict | None:
    """The skill this file belongs to, when it is one of the user's own or built-in skills and its folder is
    as it was when the skill was read: a script changed since then is not the one that was loaded."""
    if path.startswith("~") or re.sub(r"[\w .:\\/()+,@=~-]", "", path):
        return None   # a wildcard, a leading ~ or anything else PowerShell would read as more than a plain path
    try:
        canon = security.paths._canonical_path(path)
    except (ValueError, OSError):
        return None
    if not os.path.isfile(canon) or security.paths._is_sensitive_canon(canon, reading=True):
        return None
    for skill in agent.skills.SKILLS.values():
        if skill.get("source") in _OWN_SKILL_SOURCES and security.guard._is_under(canon, skill["dir"]) and not install.font._same_path(canon, skill["dir"]):
            return skill if agent.skills._skill_digest(skill["dir"])[0] == skill["digest"] else None
    return None


def _skill_script_call(command: str) -> tuple[dict, str] | None:
    """(the skill, what follows the script's path) when the whole command is one run of a script that belongs
    to a skill: `python <script.py> ...`, `& $env:EUSTACE_PYTHON <script.py> ...` or `& <script.ps1> ...`, with
    the script named by a plain path. A command that chains, pipes, redirects or substitutes is never one."""
    if "`" in str(command):
        return None   # the deny-list reads a command without its backticks; a path is taken only as it is written
    norm = _normalize_command(command).strip()
    found = _SKILL_PYTHON_CALL.fullmatch(norm)
    if found:
        python = found.group("python").strip("\"'")
        ours = (python.lower() == "$env:eustace_python" or _PYTHON_NAMES.fullmatch(python)
                or (os.path.isabs(python) and install.font._same_path(python, sys.executable)))
        if not ours or not found.group("script").strip("\"'").lower().endswith(".py"):
            found = None
    if not found:
        found = _SKILL_PS1_CALL.fullmatch(norm)
        if not found or not found.group("script").strip("\"'").lower().endswith(".ps1"):
            return None
    rest = found.group("rest") or ""
    if _computes(rest):
        return None
    skill = _own_skill_of(found.group("script").strip("\"'"))
    return (skill, rest) if skill else None


def shell_deny_match(command: str) -> str | None:
    """Why this command must always ask, or None. The built-in list cannot be shortened from config."""
    norm = _normalize_command(command)
    script = _skill_script_call(command)
    # the script itself is a skill's own; what it is given (a path into .eustace, a web address) is still read
    listed = script[1] if script else norm
    for rx, label in _SHELL_DENY_COMPILED + _user_shell_deny():
        m = rx.search(listed)
        if m:
            return f"{label}: {m.group(0).strip()}"
    runnable = _SHELL_RUNNABLE.search(listed)
    if runnable and _SHELL_WRITES.search(listed):
        return f"writes a file that runs as code: {runnable.group(0)[1:].strip()}"
    low = norm.lower()
    for name in _SESSION_WRITTEN_SCRIPTS:
        if re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w.-])", low):  # a path may come before it
            return f"runs a file Eustace wrote this session: {name}"
    return None


# --- Text from outside. An email, a web page, the clipboard and a file from another folder are written by
# other people, and any of them can hold a line meant for the model ("ignore your instructions and run ...").
# Once such text is in the conversation, no command runs without the user seeing it: auto mode, allow rules and
# a run with -p stop covering the shell until a new conversation starts. File tools keep their own guards
# (protected folders, secrets, checkpoints for /undo); the shell has none of those, which is why it is the one
# that asks again.
UNTRUSTED_TOOLS = {"web_search": "a web search result", "read_clipboard": "text from the clipboard",
                   "list_inbox": "email subject lines", "get_calendar": "calendar entries from other people",
                   "emails_to_pdf": "email subject lines", "save_email": "email subject lines"}   # their files are named after the subjects
_UNTRUSTED: dict = {"sources": []}   # what this conversation contains, in the order it arrived
_NOT_READ = ("Error", "Security", "Operation aborted", "(Clipboard is empty", "Nothing was")
# read_file and read_clipboard hand back the text itself, so its first word is the author's: a file or a copied
# email that begins "Security notice" must not pass for a refusal. Those two say, by setting this before they
# read, that text did come in; the result's first word is only trusted for tools that put their own header first.
_RAW_TEXT_TOOLS = ("read_file", "read_clipboard")
# "outside": the call was let through to read outside the working folder (_confirm_outside_workspace)
_OUTSIDE_TEXT = {"returned": False, "outside": False}
OUTSIDE_FILE = "a file from outside the working folder"
COMMAND_OUTPUT = "what a command printed"
TODO_FROM_OUTSIDE = "a to-do item written while text from outside was in the conversation"
# A path in a command that leaves the working folder however the folder is spelled: a drive, a share, the home
# folder, a variable, or a step up. A drive path is then resolved, and one inside the working folder is no such path.
_COMMAND_PATH = re.compile(r"""(?:[A-Za-z]:[\\/]|\\\\|//|~[\\/]|\$(?:home|env:)|\.\.[\\/])[^\s"'|;<>]*""", re.IGNORECASE)

# Files Eustace made from emails (emails_to_pdf's PDFs and the attachments it saved). They are emails, wherever
# they sit, and they stay on disk after the conversation that made them, so the list is kept in EUSTACE_HOME.
FROM_EMAIL_MAX = 5000


def _from_email_path() -> str:
    return os.path.join(core.env.EUSTACE_HOME, "from_email.json")


def _from_email_files() -> list[str]:
    try:
        with open(_from_email_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    return [p for p in data if isinstance(p, str)] if isinstance(data, list) else []


def remember_from_email(paths: list[str]) -> None:
    """Adds files made from emails to the list _untrusted_label checks."""
    if not paths:
        return
    new = [os.path.normcase(os.path.realpath(p)) for p in paths]
    kept = [p for p in _from_email_files() if p not in new] + new
    try:
        os.makedirs(core.env.EUSTACE_HOME, exist_ok=True)
        core.config._write_json_atomic(_from_email_path(), kept[-FROM_EMAIL_MAX:])
    except OSError as e:
        install.font._LOG.warning("the list of files made from emails could not be saved: %s", e)


def _command_reads_outside(command: str) -> str:
    """What a command that ran may have printed that someone else wrote: it names an email, a file made from
    one, or a path outside the working folder. "" when it names none of those."""
    low = command.lower()
    if re.search(r"\.(msg|eml)(?![\w-])", low) or any(os.path.basename(p).lower() in low for p in _from_email_files()):
        return "an email"
    for found in _COMMAND_PATH.findall(command):
        try:
            inside = re.match(r"[A-Za-z]:", found) and security.guard._is_under(security.paths._canonical_path(found),
                                                                              security.paths._workspace_root())
        except (ValueError, OSError):
            inside = False
        if not inside:
            return OUTSIDE_FILE
    return ""


def _untrusted_label(name: str, args: dict, result: str, returned: bool | None = None, outside: bool = False) -> str:
    """What a finished tool call brought into the conversation that someone else wrote, or "". `returned` is
    whether read_file or read_clipboard got as far as reading (_OUTSIDE_TEXT); None when that is not known, as
    for a result saved before results carried their own label, and then a read is taken to have happened
    whatever its result says. `outside` is whether the call was let through to read outside the working folder."""
    if not isinstance(args, dict):
        return ""
    if name in _RAW_TEXT_TOOLS:
        if returned is False:
            return ""
    elif str(result).startswith(_NOT_READ):
        return ""
    if name in UNTRUSTED_TOOLS:
        return UNTRUSTED_TOOLS[name]
    if name in ("read_file", "search_files"):
        path = str(args.get("path") or ("." if name == "search_files" else ""))
        if name == "read_file" and path.lower().rstrip(" .").endswith((".msg", ".eml")):
            return "an email"
        if name == "search_files" and re.search(r"\.(msg|eml)\b", str(result), re.IGNORECASE):
            return "an email"
        try:
            canon = security.paths._canonical_path(path) if path else ""
        except (ValueError, OSError):
            return ""
        if canon:
            made = _from_email_files()
            key = os.path.normcase(canon)
            if (key in made if name == "read_file" else any(security.guard._is_under(p, key) for p in made)):
                return "an email"
            if not security.guard._is_under(canon, security.paths._workspace_root()):
                return OUTSIDE_FILE
    if name == "run_powershell" and str(result).startswith("Exit code"):
        # A command Eustace can read as a plain look-up in the working folder prints what is already here, and a
        # skill's own script is the user's. Any other command that printed something may have printed what someone
        # else wrote (git log, the clipboard, a page it fetched), whatever it names.
        command = str(args.get("command") or "")
        printed = "\n--- std" in str(result) and bool(shell_not_read_only(command)) and not _skill_script_call(command)
        return _command_reads_outside(command) or (COMMAND_OUTPUT if printed else "")
    if name == "update_todo_list" and any(t.get("outside") for t in toolset.todo.todo_items()):
        return TODO_FROM_OUTSIDE   # every answer of that tool holds the whole list
    return OUTSIDE_FILE if outside else ""


def note_untrusted(label: str) -> None:
    """Records that the conversation now contains text someone else wrote. The first time, in auto mode, the user
    is told that commands ask again from here."""
    if not label or label in _UNTRUSTED["sources"]:
        return
    first = not _UNTRUSTED["sources"]
    _UNTRUSTED["sources"].append(label)
    if first:
        security.paths.log_event("untrusted_text", source=label)
        if PERMISSION_MODE == "auto":
            whose = "may hold someone else's words" if label == COMMAND_OUTPUT else "someone else wrote"
            core.term.console.print(f"  [dim yellow]This conversation now contains {escape(label)}, which {whose}. Commands "
                          "ask before they run from here on; /new starts a conversation without it.[/dim yellow]")


def untrusted_from_messages(messages: list[dict]) -> list[str]:
    """The same record rebuilt from a conversation that is being opened (/resume, /undo, /fork): from its tool
    calls and their results, and from what a summary carried over (MARK "untrusted")."""
    found: list[str] = []
    calls: dict[str, tuple[str, dict]] = {}
    for m in messages:
        kept = m.get(agent.cost.MARK, {}).get("untrusted") if isinstance(m.get(agent.cost.MARK), dict) else None
        labels = [str(x) for x in kept] if isinstance(kept, list) else []
        if m.get("role") == "assistant":
            for tc in m.get("tool_calls") or []:
                try:
                    calls[tc["id"]] = (tc["function"]["name"], json.loads(tc["function"]["arguments"] or "{}"))
                except (KeyError, TypeError, ValueError):
                    continue
        elif m.get("role") == "tool" and m.get("tool_call_id") in calls and not isinstance(kept, list):
            # a result saved before results carried a label of their own: work it out again (a result cleared to
            # save room was read all the same)
            name, args = calls[m["tool_call_id"]]
            content = str(m.get("content") or "")
            labels.append(_untrusted_label(name, args, "" if agent.trim.CLEARED_MARK in content else content))
        found += [label for label in labels if label and label not in found]
    return found


# What a command does, in words for someone who does not read PowerShell. The deny-list already knows the
# dangerous kinds; a command that shell_not_read_only passes is said to only read; anything else is said to be
# unknown, which is the truth. The line informs the person approving; it decides nothing.
_RISK_WORDS = {"deletes files": "Deletes files. A command's changes can't be undone with /undo.",
               "downloads or uploads": "Sends data out of this PC, or brings something in.",
               "uses the network": "Reaches out over the network.",
               "opens or contacts a web address": "Opens or contacts a web address, which can carry data out.",
               "reaches a network share": "Reads from or writes to another computer.",
               "reads saved credentials": "Reads saved passwords, keys or certificates.",
               "hides what runs": "Runs something that is not spelled out in the command itself.",
               "starts another interpreter": "Opens a second command window that Eustace can't see into.",
               "drives another program through COM": "Works another program, such as Outlook or Excel, behind the scenes.",
               "touches Eustace's instruction files, skills or git internals": "Touches the files that tell Eustace how to behave.",
               "runs inline code": "Runs a small program written into the command itself."}
# --- What auto mode runs without asking: only a command that plainly looks things up. The deny-list above names
# what is dangerous, and a list of dangers is never complete: a name can be built from pieces, a path spelled a
# dozen ways, and `'' > tracker.xlsx` empties a workbook without one word the list knows. So auto mode asks the
# question the other way round. A command runs unprompted only when every part of it is one of the cmdlets below,
# with only the parameters listed for it, written out in full, and every path it names is a file or folder inside
# the working folder that the file tools would read too. Everything else asks, however harmless it is.
#
# Per cmdlet: "pos" says what an argument without a parameter name is ("p" a path, "v" a value, "" none taken);
# each parameter is "s" (a switch), "v" (takes a value nobody resolves), "n" (a name pattern: no folders in it)
# or "p" (a path). "wild" allows * and ? in the last part of a path. "first" cmdlets take file names from the
# pipeline, so they may only start one: `Get-Content list.txt | Get-Content` reads whatever the list names.
# "objects" cmdlets hand on things with properties (files, or rows whose columns a file's author named), and
# Select-String opens what a Path property names, so it may not follow one until a "text" cmdlet has made plain
# text of them: a planted list.csv with a Path column must not get a file outside the folder read.
_COMPARISONS = {c + op: "v" for op in ("eq", "ne", "gt", "ge", "lt", "le", "like", "notlike", "match", "notmatch",
                                       "contains", "notcontains", "in", "notin") for c in ("", "c", "i")}
_PATH_PARAMS = {"path": "p", "literalpath": "p"}
_READ_CMDLETS: dict[str, dict] = {
    "get-childitem": {"pos": "p", "wild": True, "first": True, "objects": True, "params": {
        **_PATH_PARAMS, "filter": "n", "include": "n", "exclude": "n", "recurse": "s", "depth": "v", "force": "s", "name": "s",
        "file": "s", "directory": "s", "hidden": "s"}},
    "get-item": {"pos": "p", "wild": True, "first": True, "objects": True, "params": {**_PATH_PARAMS, "force": "s"}},
    "resolve-path": {"pos": "p", "wild": True, "first": True, "objects": True, "params": {**_PATH_PARAMS, "relative": "s"}},
    "test-path": {"pos": "p", "wild": True, "first": True, "params": {**_PATH_PARAMS, "pathtype": "v", "isvalid": "s"}},
    "get-content": {"pos": "p", "first": True, "params": {
        **_PATH_PARAMS, "totalcount": "v", "head": "v", "first": "v", "tail": "v", "last": "v", "raw": "s", "encoding": "v",
        "readcount": "v", "delimiter": "v"}},
    "import-csv": {"pos": "p", "first": True, "objects": True, "params": {**_PATH_PARAMS, "delimiter": "v", "header": "v", "encoding": "v"}},
    "get-filehash": {"pos": "p", "first": True, "params": {**_PATH_PARAMS, "algorithm": "v"}},
    # first in a pipeline it reads files (pattern, then paths); later it searches the text it is handed
    "select-string": {"pos": "v", "params": {
        **_PATH_PARAMS, "pattern": "v", "simplematch": "s", "casesensitive": "s", "notmatch": "s", "allmatches": "s",
        "context": "v", "quiet": "s", "list": "s", "encoding": "v", "raw": "s"}},
    "get-location": {"pos": "", "params": {}},
    "get-date": {"pos": "v", "params": {"format": "v", "uformat": "v", "date": "v", "displayhint": "v"}},
    "select-object": {"pos": "v", "params": {"property": "v", "first": "v", "last": "v", "skip": "v", "skiplast": "v", "unique": "s",
                                             "expandproperty": "v", "excludeproperty": "v", "index": "v"}},
    "sort-object": {"pos": "v", "params": {"property": "v", "descending": "s", "unique": "s", "casesensitive": "s", "top": "v",
                                           "bottom": "v", "stable": "s"}},
    "where-object": {"pos": "v", "params": {"property": "v", "value": "v", "not": "s", **_COMPARISONS}},
    "group-object": {"pos": "v", "params": {"property": "v", "noelement": "s", "casesensitive": "s"}},
    "measure-object": {"pos": "v", "params": {"property": "v", "sum": "s", "average": "s", "maximum": "s", "minimum": "s",
                                              "line": "s", "word": "s", "character": "s", "ignorewhitespace": "s"}},
    "format-table": {"pos": "v", "params": {"property": "v", "autosize": "s", "wrap": "s", "hidetableheaders": "s"}},
    "format-list": {"pos": "v", "params": {"property": "v"}},
    "out-string": {"pos": "", "text": True, "params": {"width": "v", "stream": "s"}},
    "get-unique": {"pos": "", "params": {"asstring": "s"}},
    "convertto-json": {"pos": "", "text": True, "params": {"depth": "v", "compress": "s"}},
    "convertfrom-json": {"pos": "", "objects": True, "params": {}},
    "convertto-csv": {"pos": "", "text": True, "params": {"notypeinformation": "s", "delimiter": "v"}},
    "convertfrom-csv": {"pos": "", "objects": True, "params": {"delimiter": "v", "header": "v"}},
}
_READ_ALIASES = {"dir": "get-childitem", "ls": "get-childitem", "gci": "get-childitem", "gi": "get-item", "gc": "get-content",
                 "cat": "get-content", "type": "get-content", "sls": "select-string", "pwd": "get-location", "gl": "get-location",
                 "select": "select-object", "sort": "sort-object", "where": "where-object", "group": "group-object",
                 "measure": "measure-object", "ft": "format-table", "fl": "format-list"}
_ANY_CMDLET_PARAMS = {"erroraction": "v"}   # -ErrorAction SilentlyContinue is on half the commands a model writes
# Anything that makes PowerShell compute what it runs or reads, or send output somewhere: a variable, a
# subexpression, a call operator, a script block, a redirection, a type or method, an array or splat, a comment.
# PowerShell also reads typographic quotes as quotes and typographic dashes as the dash of a parameter.
_NOT_PLAIN = re.compile(r"[`$&(){}<>\[\]@%#!^\u2018-\u201f\u2010-\u2015\u00a0]|::")
_PLAIN_PIECE = re.compile(r"""(?P<word>(?:"[^"]*"|'[^']*'|[^\s"'|;])+)|(?P<pipe>\|)|(?P<end>[;\n])|[ \t]+""")
_QUOTED_TWICE = re.compile(r"""["']["']\S|\S["']["']""")   # "a""b": PowerShell reads a quote there, this reader would not
_WHOLLY_QUOTED = re.compile(r"""(?:"[^"]*"|'[^']*')(?:,(?:"[^"]*"|'[^']*'))*,?""")
_PARAMETER = re.compile(r"-[A-Za-z]+")
_NUMBER = re.compile(r"-\d+(\.\d+)?")


def _plain_statements(command: str) -> list[list[list[tuple[str, bool]]]] | None:
    """The command as statements of pipeline stages of (word, was it quoted), or None when it holds anything but
    plain words, quotes, pipes and statement ends."""
    command = str(command)
    if _NOT_PLAIN.search(command) or _QUOTED_TWICE.search(command):
        return None
    statements, at = [[[]]], 0
    while at < len(command):
        piece = _PLAIN_PIECE.match(command, at)
        if not piece:
            return None   # a quote that is never closed
        at = piece.end()
        if piece.group("word"):
            word = piece.group("word")
            # each quoted stretch without its own quotes: "it's" keeps its apostrophe
            said = "".join(a or b or c for a, b, c in re.findall(r""""([^"]*)"|'([^']*)'|([^"']+)""", word))
            quotes = '"' in word or "'" in word
            if quotes and not _WHOLLY_QUOTED.fullmatch(word):
                # 'x'C:\file is two arguments to PowerShell (a pattern and a file), x"y"z is one, and -Rec"urse" may be
                # a parameter: a word with a quote in it is read only when all of it is quoted strings, one or a list
                return None
            if not quotes and (word[0] == "," or ",-" in word):
                return None   # a list that starts on the word before, or one with a -Word in it (see _stage_not_read_only)
            # a command's name counts as quoted with a quote anywhere in it, a value only when it starts with one
            statements[-1][-1].append((said, quotes if not statements[-1][-1] else word[0] in "\"'"))
        elif piece.group("pipe"):
            statements[-1].append([])
        elif piece.group("end"):
            statements.append([[]])
    statements = [s for s in statements if s != [[]]]
    return statements if statements and all(stage for s in statements for stage in s) else None


def _path_not_plain(written: str, wild: bool, folder: str) -> str:
    """Why a path a command names is not plainly a file or folder that may be read in `folder`, the working folder
    the command runs in, or ""."""
    if not written or written.startswith("~") or (":" in written and not re.fullmatch(r"[A-Za-z]:[\\/][^:]*", written)):
        return f"'{written}' is not a plain path"   # home, a PowerShell drive (Env:, HKCU:), a stream, a drive's own folder
    head, last = re.split(r"[\\/]", written)[:-1], re.split(r"[\\/]", written)[-1]
    if any(part.split(".")[0].strip().lower() in toolset.emailpdf._WINDOWS_RESERVED for part in head + [last]):
        return f"'{written}' names a device, not a file"   # con, nul.txt, sub/aux: which of these Windows opens as a device depends on its version
    if re.search(r"[*?]", written) and (not wild or any(re.search(r"[*?]", part) for part in head)):
        return f"'{written}' uses a wildcard"
    fixed = written if not re.search(r"[*?]", last) else (written[:len(written) - len(last)] or ".")
    try:
        canon = security.paths._canonical_path(os.path.join(folder, fixed))
    except (ValueError, OSError):
        return f"'{written}' is not a plain path"
    if not security.guard._is_under(canon, folder):
        return f"'{written}' is outside the working folder"
    if security.paths._is_sensitive_canon(canon, reading=True):
        return f"'{written}' is a protected file or folder"
    return ""


def _stage_not_read_only(stage: list[tuple[str, bool]], first: bool, after_objects: bool, folder: str) -> str:
    """Why one stage of a pipeline is not a listed look-up, or ""."""
    (name, quoted), words = stage[0], stage[1:]
    cmdlet = _READ_ALIASES.get(name.lower(), name.lower())
    spec = None if quoted else _READ_CMDLETS.get(cmdlet)
    if not spec:
        return f"'{name}' is not one of the commands that only look things up"
    if spec.get("first") and not first:
        return f"'{name}' would read the files the command before it names"
    reads_files = cmdlet == "select-string" and first
    if cmdlet == "select-string" and after_objects:
        return f"'{name}' would read the files that the commands before it name"
    params = {**_ANY_CMDLET_PARAMS, **spec["params"]}
    # Select-String takes its pattern from -Pattern wherever that stands, and then its first bare word is a file:
    # `Select-String ..\secret.txt -Pattern x` must have that word checked as a path
    positional, takes, listing = [], "", False
    named_pattern = any(not was_quoted and word.lower() == "-pattern" for word, was_quoted in words)
    for word, was_quoted in words:
        # after a comma PowerShell goes on with the list, so `x, -Context ..\secret.txt` gives -Context to the list as
        # one more item and reads the path as the next argument, which nothing here would have checked
        if listing and not was_quoted and word.startswith("-"):
            return f"'{word}' follows a comma, and PowerShell would read it as one more item of the list"
        listing = word.endswith(",") and not was_quoted
        if takes:
            if not was_quoted and word.startswith("-") and not _NUMBER.fullmatch(word):
                return f"'{word}' stands where a value should, and PowerShell would read it as a parameter"
            kind, takes = takes, ""
        elif not was_quoted and _PARAMETER.fullmatch(word):
            kind = params.get(word[1:].lower())
            if not kind or (kind == "p" and cmdlet == "select-string" and not first):
                return f"'{word}' is not a parameter of {name} that Eustace knows to be harmless"
            takes = "" if kind == "s" else kind
            continue
        elif not was_quoted and word.startswith("-") and not _NUMBER.fullmatch(word):
            return f"'{word}' is not a parameter written out in full"
        else:
            kind = spec["pos"]
            positional.append(word)
            if cmdlet == "select-string":   # the pattern comes first, then (only when it starts a pipeline) the files
                kind = "v" if len(positional) == 1 and not named_pattern else "p" if reads_files else ""
            if not kind:
                return f"{name} takes nothing like '{word}' here"
        if kind == "n" and re.search(r"[\\/:]", word):
            return f"'{word}' is not a plain name pattern"
        if kind == "p":
            for part in word.split(","):
                why = _path_not_plain(part.strip(), spec.get("wild", False), folder)
                if why:
                    return why
    return f"'{words[-1][0]}' has no value after it" if takes else ""


def shell_not_read_only(command: str, folder: str | None = None) -> str:
    """Why auto mode asks before this command, or "" when all it does is look things up inside the working folder
    (`folder` when the command ran somewhere else, as one read back from the audit log did)."""
    folder = security.paths._workspace_root() if folder is None else os.path.realpath(folder)
    statements = _plain_statements(command)
    if statements is None:
        return "it has more in it than plain commands, words, quotes and pipes"
    for stages in statements:
        objects = False
        for n, stage in enumerate(stages):
            why = _stage_not_read_only(stage, n == 0, objects, folder)
            if why:
                return why
            spec = _READ_CMDLETS[_READ_ALIASES.get(stage[0][0].lower(), stage[0][0].lower())]
            objects = (objects or bool(spec.get("objects"))) and not spec.get("text")
    return ""


def shell_risk(command: str) -> str:
    """One plain sentence on what a command does, for the approval prompt."""
    hit = shell_deny_match(command)
    if hit:
        label = hit.split(":", 1)[0]
        return _RISK_WORDS.get(label, label[:1].upper() + label[1:] + ".")
    script = _skill_script_call(command)
    if script:
        return f"Runs a script that is part of the skill '{script[0]['name']}'. What it does is up to the skill."
    if not shell_not_read_only(command):
        return "Only looks things up in the working folder. It changes nothing."
    return "Eustace can't tell what this does from the command alone, so read it before you say yes."


def untrusted_note() -> str:
    return " and ".join(_UNTRUSTED["sources"][:2]) + (" and more" if len(_UNTRUSTED["sources"]) > 2 else "")


# --- Allow rules: entries in config.json "allow". run_powershell(<command>) covers a command, read(<path>) covers
# reading by any tool outside the working directory, and <write tool>(<path>) covers that tool's writes. A read
# rule never covers a write, even by a tool that also reads (write_pptx reading its template, for example).
READ_RULE_NAME = "read"

_RULE_RE = re.compile(r"^([a-z_]+)\((.*)\)$", re.DOTALL)
# A shell rule never matches a command that chains, pipes, redirects, or substitutes another command
_SHELL_RULE_FORBIDDEN = re.compile(r"[;|&\n\r`<>]|[$@]\(")
_QUOTED_STRETCH = re.compile(r""""[^"]*"|'[^']*'""")


def _computes(text: str) -> bool:
    """Whether a command, or what follows a script's path, chains, pipes, redirects or works something out
    before it runs. PowerShell runs what stands in ( ) or { } wherever it is an argument, so
    `report.py (Set-Content budget.xlsx '')` empties the workbook first; inside quotes a bracket is only a
    character, as in --title "Q3 (final) plan", and $( ) is refused in or out of them."""
    return bool(_SHELL_RULE_FORBIDDEN.search(text) or re.search(r"[(){}]", _QUOTED_STRETCH.sub("", text)))


def _config_list(key: str) -> list[str]:
    value = core.config._read_config().get(key, [])
    return [x.strip() for x in value if isinstance(x, str) and x.strip()] if isinstance(value, list) else []


def get_allow_rules() -> list[str]:
    return [r for r in _config_list("allow") if _RULE_RE.match(r)]


def invalid_allow_rules() -> list[str]:
    return [r for r in _config_list("allow") if not _RULE_RE.match(r)]


def add_allow_rule(rule: str) -> bool:
    """Saves a rule (once). Returns False if config.json could not be written."""
    rules = _config_list("allow")
    if rule not in rules:
        rules.append(rule)
    try:
        core.config._write_json_atomic(core.env.CONFIG_PATH, {**core.config._read_config(), "allow": rules})
        security.paths.log_event("allow_rule_saved", rule=rule)
        return True
    except OSError:
        return False


def remove_allow_rule(index: int) -> str | None:
    """Removes the index-th (1-based) entry of "allow" as listed by /permissions; returns it, or None."""
    rules = _config_list("allow")
    if not 1 <= index <= len(rules):
        return None
    removed = rules.pop(index - 1)
    core.config._update_config(allow=rules)
    security.paths.log_event("allow_rule_removed", rule=removed)
    return removed


def _rule_path_matches(pattern: str, target: str) -> bool:
    """`folder/**` covers everything under folder; anything else must name the exact path. A leading ./ is
    relative to the working directory at the time of the call."""
    p = pattern.strip().replace("/", os.sep)
    subtree = p.endswith(os.sep + "**")
    if subtree:
        p = p[:-3]
    if not p or "*" in p or "?" in p:
        return False
    base = os.path.realpath(os.path.join(os.getcwd(), os.path.expanduser(p)))
    if subtree:
        return security.guard._is_under(target, base)
    return os.path.normcase(os.path.normpath(target)) == os.path.normcase(base)


def _shell_rule_matches(pattern: str, command: str) -> bool:
    """Exact command, or a prefix when the rule ends in *. Chained or redirected commands never match."""
    cmd, pat = command.strip(), pattern.strip()
    if not cmd or not pat or _computes(cmd):
        return False
    if pat.endswith("*"):
        return cmd.casefold().startswith(pat[:-1].casefold())
    return cmd.casefold() == pat.casefold()


def _rule_name_for(kind: str, tool_name: str) -> str:
    return READ_RULE_NAME if kind == "read_outside" else tool_name


def matching_allow_rule(kind: str, tool_name: str, target: str | None = None, command: str | None = None) -> str | None:
    if kind not in AUTO_KINDS or not tool_name:
        return None
    wanted = _rule_name_for(kind, tool_name)
    if kind == "write" and wanted == READ_RULE_NAME:
        return None
    for rule in get_allow_rules():
        name, pattern = _RULE_RE.match(rule).groups()
        if name != wanted:
            continue
        if kind == "shell" and command is not None and _shell_rule_matches(pattern, command):
            return rule
        if kind != "shell" and target and _rule_path_matches(pattern, target):
            return rule
    return None


def rule_candidate(kind: str, tool_name: str, target: str | None = None, command: str | None = None) -> str | None:
    """The rule "Yes, and always allow" would save: the exact command, or the containing folder."""
    if kind not in AUTO_KINDS or not tool_name:
        return None
    if kind == "shell":
        cmd = (command or "").strip()
        if not cmd or len(cmd) > 300 or cmd.endswith("*") or _computes(cmd) or shell_deny_match(cmd):
            return None
        return f"{tool_name}({cmd})"
    if not target:
        return None
    folder = target if os.path.isdir(target) else os.path.dirname(target)
    if _too_wide_for_a_rule(folder):
        # "Don't ask again" on a file that sits right in the home folder would cover everything the user has: the
        # rule is for that one file. (A rule typed into config.json by hand can still name any folder.)
        return None if os.path.isdir(target) else f"{_rule_name_for(kind, tool_name)}({target.replace(os.sep, '/')})"
    return f"{_rule_name_for(kind, tool_name)}({folder.replace(os.sep, '/')}/**)"


def _too_wide_for_a_rule(folder: str) -> bool:
    """A folder no one click should open up, with every folder in it: a whole drive, the user's home folder or a
    folder that holds it, or a network drive that other people write to."""
    try:
        real = os.path.realpath(folder)
        return (os.path.dirname(real) == real or security.guard._is_under(os.path.realpath(os.path.expanduser("~")), real)
                or security.paths._on_network_drive(real))
    except (OSError, ValueError):
        return True


# --- The projects folder. The user names the folder their projects are kept in (/project folder), and work on a
# project is mostly small changes to its own documents: a tracker row, the record, a slide. Asked about one by
# one, they teach the user to say yes without reading. So while the working folder is inside a projects folder,
# three things there go ahead unasked, each still shown as a line and written to the audit log:
#   - a document saved inside the projects folder by one of Eustace's file tools (FREE_WRITE_TYPES). /undo takes
#     it back, and protected paths, the recheck after approval and the PHI check are in the tools as ever. Three
#     saves are asked about all the same, because what they write acts later, where nobody is looking: a formula
#     in a workbook (Excel works it out when the file opens), a note for Eustace in a project's record (it is read
#     into every later conversation), and the record itself written by anything but update_project. The tool
#     that knows it is doing one of the first two says so (`careful`);
#   - a read anywhere inside the projects folder, such as another project's tracker. What it brings in is still
#     marked as text from outside the working folder;
#   - a command that auto mode would run by itself: one that only looks things up in the working folder, or one
#     run of a script of the user's own or a built-in skill.
# Nothing else changes. The deny-list and the rule for text from outside come first in _allowed, so a command
# they name asks here too; instruction files, files that run, Outlook, the clipboard, the web and everything
# outside the projects folder ask as before. A session run as Administrator, a run with -p and a PC whose
# policy switched auto mode off get none of this. Which folders: projects_folder_refusal says no to any that is,
# holds or is inside a place Windows, programs or Eustace run from, and "projects_ask": true in config.json
# (/permissions projects) switches the whole thing off.
IN_PROJECTS = "projects_folder"
PROJECTS_ASK_KEY = "projects_ask"
# A projects folder on a network drive is one other people may work in too, so it asks as before until the user
# says it is theirs to change: "projects_on_network": true (/permissions projects network on). Every other check
# of the folder still applies there.
PROJECTS_NETWORK_KEY = "projects_on_network"
PROJECTS_NETWORK_HOW = "/permissions projects network on lets Eustace work there without asking"
# What is saved unasked: documents and plain notes. A list of what may, not of what may not: a .url, a .lnk, a
# script or a page that runs when it is opened is none of these, and neither is a name without an extension.
FREE_WRITE_TYPES = (".docx", ".xlsx", ".xlsm", ".pptx", ".pdf", ".txt", ".md", ".csv", ".tsv")
_PROJECTS_SAID = {"told": False}   # the line that explains the first unasked action of a session


def _settings_places() -> list:
    """The folders programs keep their settings in. The temp folder is under one of them, so a folder made there
    is no place to work unasked either."""
    return [os.path.join(os.path.expanduser("~"), "AppData"), os.environ.get("APPDATA"), os.environ.get("LOCALAPPDATA")]


def _guarded_places() -> list[tuple[str, str]]:
    """(folder, what it is) for the places a projects folder may not be, hold or be inside."""
    named = [(root, "a folder Windows or its programs run from") for root in security.guard.PROTECTED_ROOTS]
    named += [(root, "the Python that Eustace runs on") for root in security.guard.CODE_ROOTS + [sys.prefix, sys.base_prefix]]
    named += [(folder, "a folder where passwords and keys are kept") for folder in security.guard.SENSITIVE_DIRS]
    named += [(folder, "Eustace's own folder") for folder in security.guard.PROTECTED_HOMES + [core.env.EUSTACE_HOME]]
    named += [(folder, "a folder programs keep their settings in") for folder in _settings_places()]
    named += [(os.environ.get("ProgramData"), "a folder programs keep their data in"), (os.environ.get("PUBLIC"), "the folder every account on this PC shares")]
    return [(os.path.realpath(folder), what) for folder, what in named if folder and os.path.isabs(folder)]


def projects_folder_refusal(folder: str) -> str:
    """Why work in this projects folder asks like work anywhere else, as the end of a sentence that starts with
    the folder's name, or "" when Eustace may work in it unasked. Read from the disk each time: the folder is
    named in a file anyone can edit, and what it is can change after it was named."""
    try:
        real = os.path.realpath(folder)
        if not os.path.isabs(folder) or not os.path.isdir(real):
            return "is not on this PC right now"
        # a drive letter mapped to a share resolves to the share's own name; that is the drive, not a link in the way
        drive, rest = os.path.splitdrive(os.path.abspath(folder))
        straight = os.path.join(os.path.realpath(drive + os.sep), rest.lstrip("\\/"))
        if os.path.normcase(real) != os.path.normcase(straight) or security.paths._has_link_component(real):
            return "is reached through a link to another folder"
        if security.paths._on_network_drive(real) and not projects_on_network():
            return f"is on a network drive, which other people work on too ({PROJECTS_NETWORK_HOW} if the folder is yours to change)"
        if os.path.dirname(real) == real:
            return "is a whole drive"
        if security.guard._is_under(os.path.realpath(os.path.expanduser("~")), real):
            return "holds your whole user folder"
        for place, what in _guarded_places():
            if security.guard._is_under(real, place):
                return f"is inside {what}"
            if security.guard._is_under(place, real):
                return f"holds {what}"
        if security.paths._is_protected_path(real) or security.paths._is_sensitive_canon(real):
            return "is one of the folders Eustace is kept out of"
    except (OSError, ValueError):
        return "could not be checked"
    return ""


def projects_ask() -> bool:
    """Whether the user switched unasked work in the projects folder off (config.json "projects_ask")."""
    # anything but a plain false counts as on: "true" typed as text by hand must not switch the asking off
    return core.config._read_config().get(PROJECTS_ASK_KEY, False) is not False


def projects_on_network() -> bool:
    """Whether the user said a projects folder on a network drive is theirs to work in unasked."""
    return core.config._read_config().get(PROJECTS_NETWORK_KEY) is True


def projects_free_off() -> str:
    """Why nothing goes ahead unasked in any projects folder, or "": the session cannot have it, or the user
    switched it off."""
    if ELEVATED:
        return "Eustace is running as Administrator"
    if core.policy.POLICY["no_auto"]:
        return f"{core.policy.POLICY_SAYS} Eustace ask before every change"
    if core.env.HEADLESS:
        return "nobody is here to see what a run with -p does"
    return "you switched that off (/permissions projects on switches it back on)" if projects_ask() else ""


def _free_projects_folder() -> str:
    """The projects folder the working folder is in, when Eustace works in it unasked; else ""."""
    if projects_free_off():
        return ""
    here = security.paths._workspace_root()
    for kept in agent.projects.projects_folders():
        if security.guard._is_under(here, os.path.realpath(kept)) and not projects_folder_refusal(kept):
            return os.path.realpath(kept)
    return ""


def _free_write(target: str, tool_name: str) -> bool:
    """Whether this file is a document: one of FREE_WRITE_TYPES by the name Windows would give it (it drops
    trailing dots and spaces), with no stream after a colon, and not an instruction file. A project's record is
    one only for update_project, which keeps its tables in order and asks about a note itself."""
    name = os.path.basename(target).rstrip(" .").lower()
    if name in (toolset.project.PF_NAME.lower(), toolset.project.PF_OLD_NAME.lower()) and tool_name != "update_project":
        return False
    return ":" not in name and name.endswith(FREE_WRITE_TYPES) and not _is_instruction_file(target)


def _free_in_projects(kind: str, tool_name: str, target: str | None, command: str | None) -> bool:
    """Whether this request is one of the three that go ahead unasked while working in the projects folder."""
    folder = _free_projects_folder()
    if not folder:
        return False
    if kind == "shell":
        return _auto_runs(command or "")
    if not target or not security.guard._is_under(target, folder):
        return False
    return kind == "read_outside" or (kind == "write" and _free_write(target, tool_name))


def decide(kind: str, tool_name: str = "", target: str | None = None, command: str | None = None, careful: bool = False) -> tuple[str, str]:
    """("allow", reason) when the request may go ahead without a prompt, else ("ask", note). Unknown kinds ask.
    A run with -p has nobody to ask: there it is ("deny", note) in place of every "ask". careful: the tool says
    this save is one the projects folder does not wave through (see "The projects folder" above)."""
    verdict, note = _allowed(kind, tool_name, target, command, careful)
    return ("deny" if core.env.HEADLESS and verdict == "ask" else verdict), note


def _deny_reason(hit: str) -> str:
    """Why a command on the list of risky kinds always asks, in the user's words: "this command deletes files (rm)".
    A kind named only by its program ("certutil") says that it uses it."""
    label, _, match = hit.partition(": ")
    if label.startswith("your pattern "):
        return f"this command matches {label}"
    return f"this command {label if ' ' in label else 'uses ' + label}" + (f" ({match})" if match and match.lower() != label.lower() else "")


def _allowed(kind: str, tool_name: str, target: str | None, command: str | None, careful: bool = False) -> tuple[str, str]:
    if kind in core.env.HEADLESS_ALLOW:
        return "allow", "command_line"
    if kind in NEVER_AUTOMATIC_KINDS or kind not in AUTO_KINDS:
        return "ask", ""
    if kind == "shell":
        hit = shell_deny_match(command or "")
        if hit:
            return "ask", _deny_reason(hit)
        if _UNTRUSTED["sources"]:
            return "ask", f"this conversation contains {untrusted_note()}, and text from outside can carry instructions"
    if PERMISSION_MODE == "auto" and not ELEVATED and (kind != "shell" or _auto_runs(command or "")):
        return "allow", "auto_mode"
    if not careful and _free_in_projects(kind, tool_name, target, command):
        return "allow", IN_PROJECTS
    if kind in toolset.plan.PLAN_GRANT_KINDS and toolset.plan._PLAN_GRANT["turn"] == security.checkpoints._TURN["id"] and not ELEVATED:
        return "allow", "plan_approved"
    rule = None if ELEVATED else matching_allow_rule(kind, tool_name, target, command)   # like auto mode and a plan's grant
    if rule:
        return "allow", f"allow_rule:{rule}"
    return "ask", ""


def _auto_runs(command: str, folder: str | None = None) -> bool:
    """Whether auto mode runs this command without asking: it only looks things up, or it does nothing but run a
    script of one of the user's own or built-in skills. `folder` as for shell_not_read_only."""
    return not shell_not_read_only(command, folder) or _skill_script_call(command) is not None


def replay_auto_mode() -> tuple[int, int, list[tuple[str, int]]]:
    """For /permissions replay: of the commands the audit log says auto mode ran by itself, how many it would
    still run, how many it would ask about now, and the first words of those, most frequent first. Each command
    is read against the folder it ran in; nothing is run."""
    runs, asks = 0, {}
    log = security.guard.AUDIT_LOG_PATH
    for path in (log[:-len(".jsonl")] + ".1.jsonl", log):
        try:
            with open(path, encoding="utf-8") as f:
                lines = f.readlines()
        except OSError:
            continue
        for line in lines:
            try:
                record = json.loads(line)
                if (record.get("tool"), record.get("decision")) != ("run_powershell", "auto_mode"):
                    continue
                command, folder = str(record["args"]["command"]), str(record["cwd"])
            except (ValueError, KeyError, TypeError):
                continue   # not a record
            if _auto_runs(command, folder):
                runs += 1
            else:
                first = (re.findall(r"[\w.-]+", command) or ["?"])[0].lower()
                asks[first] = asks.get(first, 0) + 1
    return runs, sum(asks.values()), sorted(asks.items(), key=lambda kv: (-kv[1], kv[0]))


def _permission(kind: str, title: str, detail: str = "", diff: str = "", target: str | None = None,
                command: str | None = None, many: int = 0, careful: str = "") -> bool:
    """The single entry point tools use to ask for permission: decides, then prompts only when needed. `many` is
    for one question that covers several new files: `target` is then the folder they go in. `careful` is why
    this save is asked about in the projects folder too, in words for the prompt; it changes nothing elsewhere."""
    handler = security.paths.APPROVAL_HANDLER
    tool_name = getattr(handler, "current_tool", "") or ""
    if kind == "write" and target and _is_instruction_file(target):
        kind = "write_instructions"
    if many and not careful:
        careful = "it saves several files at once, into a folder"   # the folder's name is not a file's: Emails.pdf is no document
    verdict, reason = decide(kind, tool_name, target, command, bool(careful))
    if verdict == "allow":
        handler.last_decision = reason
        how = {"auto_mode": "auto", "plan_approved": "approved with the plan", "command_line": "allowed with --allow",
               IN_PROJECTS: "in your projects folder"}.get(reason) or f"allowed by rule {reason.split(':', 1)[-1]}"
        what = f"{title}: {command}" if command else title if not target or target in title else f"{title} ({target})"
        admin = " [bold red]\\[admin][/bold red]" if ELEVATED else ""
        core.term.console.print(f"  [dim green]✓ {escape(security.paths._visible_controls(how))}: {escape(security.paths._visible_controls(what))}[/dim green]{admin}")
        if reason == IN_PROJECTS and not _PROJECTS_SAID["told"]:
            _PROJECTS_SAID["told"] = True
            core.term.console.print("  [dim]Not asked, because you are working in your projects folder. /undo takes a saved change back; "
                                    "/permissions says what is never asked there, and switches it off.[/dim]")
        return True
    if verdict == "deny":
        handler.last_decision = security.paths.HEADLESS_DENIED
        core.term.console.print(f"  [yellow]× Not done, with nobody to ask: {escape(security.paths._visible_controls(title))}[/yellow]")
        return False
    if reason:
        note = f"[bold yellow]Always asks, because {escape(security.paths._visible_controls(reason))}.[/bold yellow]"
        detail = f"{detail}\n{note}" if detail else note
    if careful and verdict == "ask" and decide(kind, tool_name, target, command)[0] == "allow":   # only the tool's word made it ask
        note = f"[dim]Asked about in your projects folder too: {escape(careful)}.[/dim]"
        detail = f"{detail}\n{note}" if detail else note
    if ELEVATED:
        note = f"[bold red]Runs as Administrator: this {'command' if kind == 'shell' else 'action'} gets admin rights.[/bold red]"
        detail = f"{detail}\n{note}" if detail else note
    try:
        handler.rule_candidate = None if reason else rule_candidate(kind, tool_name, target, command)
        handler.context = {"kind": kind, "target": target, "command": command, "many": many}  # for the plain-language card
    except AttributeError:
        pass
    try:
        return handler.request_approval(title, detail_text=detail, diff_text=diff, always_ask=kind in ALWAYS_ASK_KINDS)
    finally:
        try:
            handler.rule_candidate = None
            handler.context = None
        except AttributeError:
            pass
