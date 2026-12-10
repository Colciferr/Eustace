"""What Eustace never touches: sensitive names, protected folders, and its own code."""

import os
import re
import sys

import eustace.service.limits  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core

# =====================================================================
# SECURITY GUARDRAILS, AUDIT LOG, APPROVAL HANDLER
# =====================================================================

IGNORE_DIRS = {".venv", ".git", "__pycache__", "node_modules"}

# Expanded secrets, credentials, key stores, and raw mail archives the model is never allowed to read
SENSITIVE_PATTERNS = {
    ".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12", "*.p7b", "*.der",
    "id_rsa*", "id_ed25519*", "id_ecdsa*", "*.kdbx", "*.psafe3", "*.ppk",
    "*.gpg", ".netrc", "_netrc", ".npmrc", ".pypirc", ".git-credentials",
    "*.kubeconfig", "*secret*", "*credentials*.json", "*token*.json",
    "login data*", "cookies*", "web data*", "*.pst", "*.ost", "ntds.dit",
    # Extension-less and tool-specific credential stores
    "credentials", ".gitconfig", ".boto", ".s3cfg", ".pgpass", ".my.cnf", ".vault-token", "hosts.yml",
    "id_dsa*", "*.rdp", "*.tfstate", "*.tfstate.*", "*.tfvars", "*.jks", "*.keystore",
    "winscp.ini", "local state", "consolehost_history.txt", "appsettings*.json", "web.config",
}

_HOME_DIR = os.path.expanduser("~")

# Well-known credential directories under the user profile: everything inside is off limits regardless of file name
SENSITIVE_DIRS = [
    os.path.normcase(os.path.realpath(os.path.join(_HOME_DIR, d)))
    for d in (
        ".aws", ".kube", ".docker", ".azure", ".ssh", ".gnupg",
        os.path.join(".config", "gh"),
        os.path.join("AppData", "Roaming", "GitHub CLI"),
        os.path.join("AppData", "Roaming", "Microsoft", "Windows", "PowerShell", "PSReadLine"),
    )
]

# Both Eustace homes are protected in both modes, so dev mode can never read the GenAI.mil key, sessions or audit log
PROTECTED_HOMES = [
    os.path.normcase(os.path.realpath(os.path.join(_HOME_DIR, d))) for d in (".eustace", ".eustace-dev")
]

AUDIT_LOG_PATH = os.path.join(core.env.EUSTACE_HOME, "audit.jsonl")
DENY_LIST_PATH = os.path.join(core.env.EUSTACE_HOME, "deny_paths.txt")

# Protected Health Information (PHI) patterns — strictly prohibited on GenAI.mil
PHI_FILENAME_PATTERNS = {
    "*medical_record*", "*hipaa*", "*patient*", "*af469*", "*af422*", "*dd2870*", "*pha_*"
}
PHI_CONTENT_REGEX = re.compile(
    r"\b(PROTECTED HEALTH INFORMATION|HIPAA|DD FORM 2870|AF FORM 469|AF FORM 422|"
    r"MEDICAL RECORD NUMBER|PATIENT DIAGNOSIS|TRICARE BENEFICIARY)\b",
    re.IGNORECASE,
)

# Folders the model is never allowed to write into
PROTECTED_ROOTS = [
    os.path.normcase(os.path.realpath(p)) for p in (
        os.environ.get("SystemRoot"),
        os.environ.get("ProgramFiles"),
        os.environ.get("ProgramFiles(x86)"),
        os.environ.get("ProgramW6432"),
        os.path.join(os.environ.get("APPDATA") or os.path.join(_HOME_DIR, "AppData", "Roaming"),
                     "Microsoft", "Windows", "Start Menu", "Programs", "Startup"),
        os.path.join(os.environ.get("ProgramData") or r"C:\ProgramData",
                     "Microsoft", "Windows", "Start Menu", "Programs", "StartUp"),
    ) if p
]


def _code_roots() -> list[str]:
    """Folders whose files Python runs the next time Eustace starts: this Python and the environment Eustace is
    installed in (a .pth file or an edited module there runs before any of Eustace's checks), the account's own
    Python folder ("pip install --user"), and every other folder Python imports from. A folder that holds the
    working folder is left out, so a user who keeps their work inside one of these is not locked out of it;
    Eustace's own files are protected by name (_OWN_CODE) wherever they are."""
    import site
    start = os.path.realpath(os.getcwd())
    found = [sys.prefix, sys.exec_prefix, sys.base_prefix, sys.base_exec_prefix, *sys.path]
    try:
        found.append(site.getuserbase())
    except Exception:
        pass
    roots: list[str] = []
    for p in found:
        if not p or not isinstance(p, str):
            continue
        real = os.path.normcase(os.path.realpath(p))
        if real not in roots and not _is_under(start, real) and os.path.isdir(real):
            roots.append(real)
    return roots


_OWN_DIR = os.path.dirname(os.path.realpath(core.base.CLI_FILE))
_OWN_CODE = {os.path.normcase(os.path.join(_OWN_DIR, f)) for f in ("cli.py", "eustace")}   # the file, and the package folder


def _is_under(target: str, root: str) -> bool:
    """True if target is root itself or lives anywhere beneath it (lexical; pass canonical paths)."""
    t = os.path.normcase(os.path.normpath(target))
    r = os.path.normcase(os.path.normpath(root))
    try:
        return os.path.commonpath([t, r]) == r
    except ValueError:  # different drives
        return False


CODE_ROOTS = _code_roots()
