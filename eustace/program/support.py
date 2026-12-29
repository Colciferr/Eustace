"""eustace --support: one file for whoever helps with Eustace."""

import collections
from datetime import datetime
import json
import os
import sys
from urllib.parse import urlsplit

import eustace.ui.startscreen  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, install, security, ui

# --- eustace --support: one file for whoever helps with Eustace ---
# It says what is installed and how it is set, and carries the ends of the logs. It leaves out what a helper
# does not need and the user should not have to think about: the API key, the account and PC names, the home
# folder's path, email addresses, and everything typed or read (the audit log's arguments are not copied at all).
# eustace --fix (install.doctor) puts this file's text into its report, after what its own check found.
_SUPPORT_SHOWN = {"star", "tips", "event_log", "protect_key", "keep_days", "update_min_days", "update_check", "headless_auto",
                  "allow_network_instructions", "auto_compact_tokens", "compact_keep_tokens", "last_version", "skill_offers",
                  "startup_animation", "projects_ask", "projects_on_network"}


def _support_config() -> list[str]:
    """config.json, one setting per line: the value for settings that say how Eustace behaves, and only the
    size of everything else (rules, trusted files and addresses can name folders and people)."""
    rows = []
    for key, value in sorted(core.config._read_config().items()):
        if key in _SUPPORT_SHOWN and isinstance(value, (bool, int, float, str)):
            rows.append(f"{key}: {json.dumps(value)}")
        elif isinstance(value, (list, dict)):
            rows.append(f"{key}: {len(value)} item(s)")
        else:
            rows.append(f"{key}: set")
    return rows or ["(no settings saved)"]


def _support_audit() -> list[str]:
    """What the audit log's latest records were, without what they were about: when, which kind, which tool,
    and how it ended."""
    try:
        with open(security.guard.AUDIT_LOG_PATH, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return ["(no audit log)"]
    rows, counts = [], collections.Counter()
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            counts["unreadable line"] += 1
            continue
        if not isinstance(record, dict):
            continue
        what = str(record.get("tool") or record.get("event") or "tool")
        counts[what] += 1
        rows.append(" ".join(str(record.get(k, "")) for k in ("timestamp", "version", "mode")) + f" {what} "
                    + " ".join(str(record.get(k, "")) for k in ("decision", "status") if record.get(k)))
    summary = ", ".join(f"{what} {n}" for what, n in counts.most_common(25))
    return [f"{len(lines)} record(s): {summary}", *rows[-install.doctor.SUPPORT_LOG_LINES:]]


def _support_report() -> str:
    """Everything in the support file, already redacted."""
    import platform
    source, commit = install.update._install_source()
    sections = [
        ("Eustace", [install.update._describe_install(source, commit), f"started as: {sys.argv[0]}", f"Python {sys.version.split()[0]} at {sys.executable}",
                     platform.platform(), f"window: {'full-screen' if ui.widgets._ui_enabled() else 'plain prompt'}, "
                                          f"{core.term.console.width} columns",
                     f"running as Administrator: {'yes' if security.permissions.ELEVATED else 'no'}",
                     f"this PC belongs to a domain: {'yes' if core.policy._domain_joined() else 'no'}"]),
        ("AI service", [f"{core.backend.BACKEND_NAME}: host {urlsplit(core.backend.BACKEND_BASE_URL).hostname or '(none set)'}", f"model: {core.models.MODEL}",
                        f"API key: {core.key.key_at_rest()}"]),
        ("This PC's policy", (core.policy.policy_in_force() + [f"NOT READ: {p}" for p in core.policy.POLICY_PROBLEMS]) or ["(none)"]),
        ("Settings (config.json)", _support_config()),
        ("Kept on this PC", [f"conversations deleted after: {agent.sessions.get_keep_days() or 'never'} day(s)",
                             f"saved rules that run without asking: {len(security.permissions.get_allow_rules())}"]),
        ("Audit log", _support_audit()),
    ]
    sections += [(f"End of {core.log.LOG_NAME}", install.doctor._tail(os.path.join(core.env.EUSTACE_HOME, core.log.LOG_NAME)))]
    sections += install.doctor._install_logs()
    body = "\n\n".join(f"== {title} ==\n" + "\n".join(rows) for title, rows in sections)
    return (f"Eustace support file, written {datetime.now():%Y-%m-%d %H:%M}\n"
            "Left out: the API key, account and PC names, email addresses, and everything typed or read.\n\n"
            + install.doctor._redact(body) + "\n")


def _write_support_file() -> int:
    """eustace --support: writes the support file next to the logs and says where it is. Nothing is sent."""
    path = os.path.join(core.env.EUSTACE_HOME, f"eustace-support-{datetime.now():%Y%m%d-%H%M%S}.txt")
    try:
        os.makedirs(core.env.EUSTACE_HOME, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(_support_report())
    except OSError as e:
        print(f"The support file could not be written ({e}).", file=sys.stderr)
        return 1
    security.paths.log_event("support_file_written", path=path)
    print(f"Wrote {path}\n"
          "It has the version, the settings and the ends of the logs. The API key, your name, this PC's name and\n"
          "everything you typed or Eustace read are left out. Read it before you send it: nothing was sent.")
    return 0
