"""search_files: file names and document contents."""

import fnmatch
import os
import re
import time

import eustace.toolset.slides  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import security, toolset, ui

# =====================================================================
# FILE AND DOCUMENT CONTENT SEARCH
# =====================================================================

SEARCHABLE_TEXT_EXTS = {
    ".txt", ".md", ".csv", ".json", ".py", ".ps1", ".bat", ".cmd",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".log", ".xml", ".html", ".js", ".ts",
}
MAX_OFFICE_PARSE_FILES = 40
MAX_SEARCH_FILE_BYTES = 15 * 1024 * 1024  # 15 MB
SEARCH_DEADLINE_SECONDS = 20      # a search that runs longer returns what it has found, with a note
REGEX_MAX_LINE_CHARS = 5000       # Python's re cannot be interrupted: a longer line is matched as plain text only
MAX_CONTEXT_LINES = 5
MAX_MATCHES_PER_FILE = 4


def _snippet(line: str, at: int = 0) -> str:
    """A line for a search result: trimmed, and when long, the 140 characters around position `at`."""
    lead = len(line) - len(line.lstrip())
    snippet = line.strip()
    if len(snippet) <= 140:
        return snippet
    start = max(0, at - lead - 40)
    return ("..." if start > 0 else "") + snippet[start:start + 140] + "..."


@toolset.registry.tool(
    "Searching files",
    path="Root directory to search from (default is current directory '.').",
    query="Optional text or keyword to search for inside files and filenames (case-insensitive unless case_sensitive).",
    file_pattern="Optional filename filter or glob pattern (e.g. '*.docx', '*.xlsx', '*memo*', default '*').",
    max_results="Maximum number of matching files to return (default 30).",
    regex="True to treat query as a regular expression (Python syntax), matched line by line.",
    context_lines="Lines to show before and after each matching line (0-5, default 0).",
    case_sensitive="True to match upper and lower case exactly.",
)
def search_files(
    path: str = ".",
    query: str = "",
    file_pattern: str = "*",
    max_results: int = 30,
    regex: bool = False,
    context_lines: int = 0,
    case_sensitive: bool = False,
) -> str:
    """Search recursively across a directory tree by filename pattern and/or inside file contents (searches
    plaintext, code, CSV, Word .docx, Excel .xlsx, PDF .pdf, PowerPoint .pptx, and saved Outlook emails .msg in one
    call). Each hit gives its line number (L12), which read_file's start_line takes."""
    try:
        root_dir, err = security.paths._resolve_model_path(path)
        if err:
            return err
        if not os.path.exists(root_dir):
            return f"Error: Search path does not exist: {path}"
        if not os.path.isdir(root_dir):
            return f"Error: Search path is not a directory: {path}"
        if security.paths._is_sensitive_canon(root_dir, reading=True):
            return f"Security Error: '{path}' is a protected location and will not be searched.{security.paths._skill_read_hint(root_dir)}"
        gate = toolset.outlook._dev_mode_file_gate()
        if gate:
            return gate
        if not security.paths._confirm_outside_workspace(root_dir, "Search files"):
            return "Operation aborted: User did NOT approve searching outside the working directory."

        max_results = max(1, min(int(max_results), 100))
        context = max(0, min(int(context_lines or 0), MAX_CONTEXT_LINES))
        q_lower = query.strip().lower()
        needle = query.strip() if case_sensitive else q_lower
        pattern = None
        if regex and query.strip():
            try:
                pattern = re.compile(query.strip(), 0 if case_sensitive else re.IGNORECASE)
            except re.error as e:
                return f"Error: '{query}' is not a valid regular expression: {e}"
        deadline = time.monotonic() + SEARCH_DEADLINE_SECONDS
        timed_out = False

        def find(line: str) -> int:
            """Where the query is in a line, or -1."""
            if pattern is not None and len(line) <= REGEX_MAX_LINE_CHARS:
                m = pattern.search(line)
                return m.start() if m else -1
            return (line if case_sensitive else line.lower()).find(needle)
        pat_lower = (file_pattern.strip() or "*").lower()
        results = []
        office_parsed_count = 0
        files_scanned = 0
        unreadable: set[str] = set()  # reasons a document type could not be read at all

        for dirpath, dirnames, filenames in os.walk(root_dir):
            # Prune ignored, protected and reparse-point directories in-place. os.walk(followlinks=False)
            # still descends into junctions, so they are pruned explicitly; everything left under the
            # canonical root is therefore canonical and the lexical guard is sufficient.
            dirnames[:] = [
                d for d in sorted(dirnames)
                if d not in security.guard.IGNORE_DIRS
                and not security.paths._is_link_or_junction(os.path.join(dirpath, d))
                and not security.paths._is_sensitive_canon(os.path.join(dirpath, d), reading=True)
            ]

            for fname in sorted(filenames):
                ui.esc.check_user_abort()
                if time.monotonic() > deadline:
                    timed_out = True
                    break
                full_path = os.path.join(dirpath, fname)
                rel_path = os.path.relpath(full_path, root_dir)

                if security.paths._is_link_or_junction(full_path) or security.paths._is_sensitive_canon(full_path, reading=True) or security.paths._check_phi_guardrail(full_path):
                    continue

                # Check filename pattern match (supports both glob like '*.docx' and substring like 'memo')
                fname_lower = fname.lower()
                if pat_lower != "*":
                    if not (fnmatch.fnmatch(fname_lower, pat_lower) or pat_lower in fname_lower):
                        continue

                # If no content query was given, just return matching filenames
                if not q_lower:
                    try:
                        sz = os.path.getsize(full_path)
                        results.append(f"[FILE] {rel_path} ({sz} bytes)")
                    except OSError:
                        results.append(f"[FILE] {rel_path}")
                    if len(results) >= max_results:
                        break
                    continue

                # If query matches the filename itself, record that immediately
                matched_lines = []
                if find(fname) >= 0:
                    matched_lines.append("  (Matched in filename)")

                ext = os.path.splitext(fname_lower)[1]
                try:
                    file_size = os.path.getsize(full_path)
                except OSError:
                    continue
                if file_size > MAX_SEARCH_FILE_BYTES:
                    continue

                text_to_scan = ""
                if ext in SEARCHABLE_TEXT_EXTS:
                    files_scanned += 1
                    try:
                        with toolset.textio._open_text_lenient(full_path) as f:
                            text_to_scan = f.read(200_000)
                    except OSError:
                        pass
                elif ext in toolset.files._DOC_READERS and office_parsed_count < MAX_OFFICE_PARSE_FILES:
                    office_parsed_count += 1
                    files_scanned += 1
                    try:
                        text_to_scan = toolset.files._DOC_READERS[ext](full_path)
                    except toolset.files.ToolUnavailable as e:
                        unreadable.add(str(e))
                    except Exception:
                        pass

                if text_to_scan and not security.paths._check_phi_guardrail(full_path, text_to_scan):
                    lines = text_to_scan.split("\n")   # the same line numbers read_file's start_line counts
                    if lines and lines[-1] == "":
                        lines.pop()
                    hits: dict[int, int] = {}   # line number -> where in the line
                    for line_num, line in enumerate(lines, start=1):
                        at = find(line)
                        if at >= 0:
                            hits[line_num] = at
                            if len(hits) >= MAX_MATCHES_PER_FILE:
                                break
                    shown: set[int] = set()
                    for hit in hits:
                        for n in range(max(hit - context, 1), min(hit + context, len(lines)) + 1):
                            if n in shown:
                                continue
                            shown.add(n)
                            matched_lines.append(f"  L{n}: {_snippet(lines[n - 1], hits[n])}" if n in hits
                                                 else f"  L{n}- {_snippet(lines[n - 1])}")

                if matched_lines:
                    results.append(f"Match: {rel_path}\n" + "\n".join(matched_lines))
                    if len(results) >= max_results:
                        break

            if len(results) >= max_results or timed_out:
                break

        skipped = "".join(f"\nNote: some documents were not searched: {reason}" for reason in sorted(unreadable))
        if timed_out:
            skipped += (f"\nNote: the search was stopped after {SEARCH_DEADLINE_SECONDS} seconds, so these results are not "
                        "complete. Search a smaller folder or use file_pattern to narrow it, and tell the user it was cut short.")
        if not results:
            return (
                f"No matches found in '{root_dir}' for query='{query}', file_pattern='{file_pattern}' "
                f"(scanned {files_scanned} files)." + skipped
            )

        header = (
            f"Found {len(results)} matching file(s) in '{root_dir}' "
            f"(scanned {files_scanned} files, {office_parsed_count} Office/PDF docs):\n\n"
        )
        return header + "\n\n".join(results) + skipped
    except Exception as e:
        return f"Error searching files in '{path}': {e}"
