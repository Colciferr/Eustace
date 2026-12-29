"""Exact text I/O (edit_file) and run_powershell."""

import importlib
import importlib.util
import os
import re
import subprocess
import sys
from rich.markup import escape

import eustace.toolset.com  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install, security, toolset, ui

# ---------------------------------------------------------------------
# Exact text I/O: an edit must change only the bytes shown in the approved diff.
# Text-mode open() would rewrite every line ending and turn undecodable bytes into U+FFFD.
# ---------------------------------------------------------------------

def _decode_exact(raw: bytes) -> tuple[str, str] | None:
    """(text, encoding) such that text.encode(encoding) == raw, or None when the bytes are not UTF-8 or
    BOM-marked UTF-16. A BOM stays in the text as U+FEFF so it survives the round trip."""
    enc = "utf-16-le" if raw.startswith(b"\xff\xfe") else "utf-16-be" if raw.startswith(b"\xfe\xff") else "utf-8"
    try:
        return raw.decode(enc), enc
    except UnicodeDecodeError:
        return None


def _dominant_newline(text: str) -> str:
    """The line ending a file mostly uses; the platform default when it has none."""
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    if not crlf and not lf:
        return os.linesep
    return "\r\n" if crlf > lf else "\n"


def _raw_index(text: str, norm_index: int) -> int:
    """Index in text that corresponds to norm_index in text.replace('\r\n', '\n')."""
    i = n = 0
    while n < norm_index:
        i += 2 if text.startswith("\r\n", i) else 1
        n += 1
    return i


def _read_bytes_or_none(path: str) -> bytes | None:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _swap_in(data: bytes, target: str) -> None:
    """Writes a whole file beside the target, then swaps it in, so a failed write cannot leave half a document.
    A file Eustace makes gets the mark that opens it in Protected View. A file that was already there keeps the
    state it had: the user's own tracker, changed after they approved the change, opens as it did before."""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    marked = not os.path.exists(target) or security.paths._has_mark_of_the_web(target)
    tmp = f"{target}.{os.getpid()}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    if marked:
        security.paths._mark_of_the_web(target)


def _open_text_lenient(path: str):
    """Text stream for reading only: UTF-16 when BOM-marked, otherwise UTF-8 (BOM dropped), bad bytes replaced."""
    with open(path, "rb") as f:
        head = f.read(2)
    enc = "utf-16" if head in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    return open(path, "r", encoding=enc, errors="replace")


_FORMULA_CELL = re.compile(r'(?:^|[,;\t])\s*"?\s*[=+@]', re.MULTILINE)


def _formula_cells(target: str, text: str) -> str:
    """Why a save of this table file is asked about in the projects folder too, or "": a cell of a .csv or .tsv
    that starts with =, + or @ is a formula to Excel when the file is opened there, as one set through
    update_excel is."""
    if os.path.basename(target).rstrip(" .").lower().endswith((".csv", ".tsv")) and _FORMULA_CELL.search(text):
        return "it has cells that start with =, + or @, which Excel reads as formulas when the file opens"
    return ""


@toolset.registry.tool(
    "Writing file",
    path="Relative or absolute path to the file to create/overwrite.",
    content="The exact plaintext or code content to write into the file.",
)
def write_file(path: str, content: str) -> str:
    """Create a new file or completely overwrite an existing file with content."""
    try:
        target, err = security.paths._guard_write(path)
        if err:
            return err
        if os.path.isdir(target):
            return f"Error: '{path}' is a directory."

        # An existing text file keeps its own encoding, BOM and line endings; a new one gets the platform default.
        before = _read_bytes_or_none(target) if os.path.isfile(target) else None
        decoded = _decode_exact(before) if before is not None else None
        old_text, enc = decoded if decoded else ("", "utf-8")
        body = content.replace("\r\n", "\n")
        if old_text.startswith("﻿") and not body.startswith("﻿"):
            body = "﻿" + body
        out = body.replace("\n", _dominant_newline(old_text)).encode(enc)

        action = f"Overwrite file: {target}" if before is not None else f"Create new file: {target}"
        detail = f"[dim]Size: {len(content)} chars ({len(content.splitlines())} lines)[/dim]"
        if before is not None and decoded is None:
            detail += "\n  [bold yellow]The existing file is not UTF-8 text; all of it will be replaced.[/bold yellow]"
        diff_str = security.paths.build_unified_diff(old_text.replace("\r\n", "\n"), body, target)

        err = security.paths._approve_and_recheck(target, action, detail, diff_str, careful=_formula_cells(target, body))
        if err:
            return err
        if (_read_bytes_or_none(target) if os.path.isfile(target) else None) != before:
            return "Security Error: file changed between preview and write; write aborted. Re-run to see the new diff."
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as f:
            f.write(out)

        core.term.console.print(f"[bold green]✓ File written: {escape(target)}[/bold green]\n")
        return f"Success: File written successfully to {target}"
    except Exception as e:
        return f"Error writing file '{path}': {e}"


MAX_EDITS_PER_CALL = 50
_EDITS_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "old_text": {"type": "string", "description": "Exact text currently in the file (after earlier edits in this list)."},
            "new_text": {"type": "string", "description": "Replacement text."},
        },
        "required": ["old_text", "new_text"],
    },
    "description": "Several replacements in one file, applied in order and approved as one diff. If any edit fails, "
                   "nothing is written. Use this instead of old_text/new_text when changing more than one place.",
}


@toolset.registry.tool(
    "Editing file",
    path="Relative or absolute path to the file to edit.",
    old_text="The exact string block currently in the file that you want to replace (single edit).",
    new_text="The replacement string block to insert (single edit).",
    edits=_EDITS_SCHEMA,
)
def edit_file(path: str, old_text: str = "", new_text: str = "", edits: list[dict] | None = None) -> str:
    """Search and replace specific blocks of text/code within an existing file: one block with old_text and
    new_text, or several at once with edits."""
    try:
        if edits is not None and (old_text or new_text):
            return "Error: pass either old_text/new_text or edits, not both. No changes made."
        if edits is None:
            pairs = [(old_text, new_text)]
        else:
            if not isinstance(edits, list) or not edits:
                return "Error: 'edits' must be a non-empty list of {old_text, new_text} objects. No changes made."
            if len(edits) > MAX_EDITS_PER_CALL:
                return f"Error: at most {MAX_EDITS_PER_CALL} edits per call. No changes made."
            pairs = []
            for n, e in enumerate(edits, start=1):
                if not (isinstance(e, dict) and isinstance(e.get("old_text"), str) and isinstance(e.get("new_text"), str)):
                    return f"Error: edit {n} must be an object with string old_text and new_text. No changes made."
                pairs.append((e["old_text"], e["new_text"]))

        target, err = security.paths._guard_write(path)
        if err:
            return err
        if not os.path.isfile(target):
            return f"Error: File not found: {path}"

        before = _read_bytes_or_none(target)
        decoded = _decode_exact(before) if before is not None else None
        if decoded is None:
            return (
                f"Error: '{path}' is not valid UTF-8 (or BOM-marked UTF-16) text, so it cannot be edited "
                "without corrupting it. No changes made."
            )
        text, enc = decoded
        newline = _dominant_newline(text)
        original_norm = text.replace("\r\n", "\n")

        # Match with line endings normalized (the model writes \n), then splice into the original text so every
        # byte outside the replaced span, including each untouched line ending, is preserved. Each edit sees the
        # result of the ones before it.
        for n, (old, new) in enumerate(pairs, start=1):
            which = f"edit {n}: " if len(pairs) > 1 else ""
            norm = text.replace("\r\n", "\n")
            old_n, new_n = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
            if not old_n:
                return f"Error: {which}'old_text' is empty. No changes made."
            if old_n == new_n:
                return f"Error: {which}'old_text' and 'new_text' are identical. No changes made."
            hits = norm.count(old_n)
            if hits == 0 and toolset.files.LINE_NUMBER_PREFIX.search(old_n):
                # the line numbers of a numbered read, copied in by mistake: they are not in the file
                bare = toolset.files.LINE_NUMBER_PREFIX.sub("", old_n)
                if bare and norm.count(bare):
                    old_n, new_n = bare, toolset.files.LINE_NUMBER_PREFIX.sub("", new_n)
                    hits = norm.count(old_n)
                    if old_n == new_n:
                        return f"Error: {which}'old_text' and 'new_text' are identical. No changes made."
            if hits == 0:
                return f"Error: {which}Target text block ('old_text') was not found in the file. No changes made."
            if hits > 1:
                return (
                    f"Error: {which}'old_text' matches {hits} places in the file. Include more surrounding lines so it "
                    "identifies exactly one. No changes made."
                )
            at = norm.index(old_n)
            start, end = _raw_index(text, at), _raw_index(text, at + len(old_n))
            text = text[:start] + new_n.replace("\n", newline) + text[end:]

        updated = text
        diff_str = security.paths.build_unified_diff(original_norm, updated.replace("\r\n", "\n"), target)
        title = f"Edit file: {target}" + (f" ({len(pairs)} edits)" if len(pairs) > 1 else "")

        err = security.paths._approve_and_recheck(target, title, diff=diff_str, careful=_formula_cells(target, updated))
        if err:
            return err
        # The approved diff must describe the bytes actually on disk; re-read and compare before writing.
        if _read_bytes_or_none(target) != before:
            return "Security Error: file changed between preview and write; edit aborted. Re-run to see the new diff."

        with open(target, "wb") as f:
            f.write(updated.encode(enc))

        core.term.console.print(f"[bold green]✓ File edited: {escape(target)}[/bold green]\n")
        return f"Success: File edited successfully at {target}" + (f" ({len(pairs)} edits)" if len(pairs) > 1 else "")
    except Exception as e:
        return f"Error editing file '{path}': {e}"


SHELL_TIMEOUT_SECONDS = 120
MAX_SHELL_OUTPUT_CHARS = 20000


def _shell_env() -> dict[str, str]:
    """The environment of a command run_powershell starts: the user's own, without the service keys, and with
    Eustace's Python first.

    "python" in a command would otherwise be whichever Python the PC finds first, which is rarely the one Eustace
    was installed into and so has none of its libraries (openpyxl, python-docx, python-pptx, pypdf): a script
    that imports one fails with "No module named ...". The folder of this Python goes first on the PATH, so
    "python" is this one; VIRTUAL_ENV makes the "py" launcher pick it too; EUSTACE_PYTHON names it outright for
    a script or skill that wants to be sure. That folder also holds pip.exe and other starter programs nobody
    has signed, which some PCs refuse to run, so a folder of .cmd files that reach the same commands through
    Python goes ahead of it (install.startcmd._ensure_shell_shims)."""
    env = {k: v for k, v in os.environ.items() if k not in ("STARK_API_KEY", "GEMINI_API_KEY")}
    python = sys.executable or ""
    if not os.path.isfile(python):
        return env
    env["EUSTACE_PYTHON"] = python
    key = next((k for k in env if k.upper() == "PATH"), "PATH")
    folder = os.path.dirname(python)
    shims = install.startcmd._ensure_shell_shims()
    rest = [f for f in env.get(key, "").split(os.pathsep)
            if f and not install.font._same_path(f, folder) and not (shims and install.font._same_path(f, shims))]
    env[key] = os.pathsep.join(([shims] if shims else []) + [folder] + rest)
    if sys.prefix != sys.base_prefix:
        env["VIRTUAL_ENV"] = sys.prefix
    else:
        env.pop("VIRTUAL_ENV", None)   # someone else's environment would win over the PATH for "py"
    return env


_MISSING_MODULE_RE = re.compile(r"No module named ['\"]?([A-Za-z_][\w.]*)")


def _missing_module_note(output: str) -> str:
    """A line for the model when a command's Python could not import a library, so it does not run the same
    command again: whether Eustace's own Python has the library, and what to do in either case."""
    found = _MISSING_MODULE_RE.search(output or "")
    if not found:
        return ""
    name = found.group(1)
    try:
        have = importlib.util.find_spec(name.split(".")[0]) is not None
    except Exception:
        have = False
    if have:
        return (f"[Eustace: the Python this command used does not have '{name}', but Eustace's own Python does. "
                "Run the script with it: & $env:EUSTACE_PYTHON <script>. Do not repeat the command as it was.]")
    return (f"[Eustace: '{name}' is not installed in the Python that scripts run with, so repeating this command "
            "will fail the same way. Do the work with your own tools or without that library, or tell the user "
            "what is missing. Do not install software unless the user asks.]")


@toolset.registry.tool("Running PowerShell", command="The PowerShell command line to execute.")
def run_powershell(command: str) -> str:
    """Run a PowerShell command on the user's local PC in the current working directory (file management,
    conversions, the occasional script). Returns exit code, stdout and stderr. The user may be asked to approve
    the command and sees it when asked."""
    try:
        # Windows PowerShell treats a bare CR (and other C0 controls rich would drop from the panel) as a
        # statement separator, so a hidden second statement could ride behind the displayed one. Normalize
        # CRLF, then refuse anything but printable text, newline and tab.
        command = str(command).replace("\r\n", "\n")
        if any(ord(c) < 0x20 and c not in "\n\t" for c in command) or "\x7f" in command:
            return "Security Error: command contains hidden control characters; aborted."

        if core.policy.POLICY["no_shell"]:
            return (f"Error: {core.policy.POLICY_SAYS} switched commands off for Eustace. Do this with the file tools if they "
                    "can, or tell the user it needs a command they would have to run themselves.")
        shell = security.paths._trusted_powershell()
        if not shell:
            return "Error: No trusted PowerShell host found (pwsh.exe under Program Files or powershell.exe under System32)."

        if not security.permissions._permission(
            "shell",  # every command is its own decision; "approve all" never covers the shell
            "Run PowerShell command",
            f"[bold cyan]{escape(security.paths._visible_controls(command))}[/bold cyan]\n[dim]Interpreter: {escape(shell)}[/dim]\n"
            f"[dim]What it does:[/dim] {escape(security.permissions.shell_risk(command))}",
            command=command,
        ):
            return "Operation aborted: User did NOT approve running the command."

        child_env = _shell_env()
        # said before it runs: a command that damages the log, or never returns, is in it all the same
        security.paths.log_event("command_started", command=command)
        try:
            proc = subprocess.run(
                [shell, "-NoProfile", "-NonInteractive", "-Command", command],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=os.getcwd(),
                env=child_env,
                timeout=SHELL_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return f"Error: Command timed out after {SHELL_TIMEOUT_SECONDS} seconds."
        finally:
            if ui.title._TITLE_BEFORE:
                ui.title._adopt_window_title()  # the command shares this window and may have retitled it

        parts = [f"Exit code: {proc.returncode}"]
        if proc.stdout.strip():
            parts.append(f"--- stdout ---\n{proc.stdout.rstrip()}")
        if proc.stderr.strip():
            parts.append(f"--- stderr ---\n{proc.stderr.rstrip()}")

        output = "\n".join(parts)
        if len(output) > MAX_SHELL_OUTPUT_CHARS:
            output = output[:MAX_SHELL_OUTPUT_CHARS] + f"\n... [Truncated at {MAX_SHELL_OUTPUT_CHARS} chars]"
        note = _missing_module_note(proc.stdout + "\n" + proc.stderr)
        if note:
            output += "\n" + note

        core.term.console.print(f"[dim]{escape(security.paths._sanitize_for_display(output))}[/dim]")
        # read_file would have refused this text; a command that printed it must not be the way around that
        return security.paths._check_phi_guardrail("the command's output", output) or output
    except Exception as e:
        return f"Error running command: {e}"
