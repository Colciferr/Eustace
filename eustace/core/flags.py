"""Command-line flags. The ones that do one thing and exit are handled here, as this module loads."""

import difflib
import sys

import eustace.install.doctor  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, install

# --- Command-line flags (read before any path or client is derived from them) ---
_ARGS = sys.argv[1:]
_FLAGS = ("--auto", "--devmode", "--version", "--update", "--install-font", "--remove-font",
          "--fix", "--fix-start", "--shortcut", "--remove-shortcut", "--window", "--edge", "--terminal", "--handover", "--support", "--uninstall", "--installer-removal", "--yes", "--help", "-h", "-p", "--print", "--allow")
_PRINT_FLAGS = ("-p", "--print")
# What "--allow" may name for a run with -p, and the kinds of request (see PERMISSIONS) each word lets through.
# Changes to Outlook's own setup and to Eustace's instruction files are not on the list: those always ask a person.
HEADLESS_ALLOWABLE = {"outlook": ("outlook",), "web": ("web_search",), "clipboard": ("clipboard_read", "clipboard_write"),
                      "open": ("open_file",)}


def _flag_value(args: list[str], *names: str) -> str | None:
    """What follows the first of these flags on the command line; None when the flag is not there, or nothing
    follows it but another flag."""
    at = next((i for i, arg in enumerate(args) if arg in names), None)
    if at is None or at + 1 >= len(args) or args[at + 1] in _FLAGS:
        return None
    return args[at + 1]


def _unknown_argument(args: list[str]) -> str:
    """What to say about the first argument Eustace does not know, or "" when it knows them all. A mistyped
    flag used to be ignored: "eustace --upadte" simply started Eustace."""
    if "--post-update" in args:   # the update window's own call; what follows is its data
        return ""
    for i, arg in enumerate(args):
        if arg in _FLAGS:
            continue
        before = args[i - 1] if i else ""
        if not arg.startswith("-") and (before == "--update" or (before == "--install-font" and arg == "auto")):
            continue   # the release or branch to update to; setup's "--install-font auto"
        if before in _PRINT_FLAGS + ("--allow",):
            continue   # the request for -p, whatever it starts with; the list for --allow
        close = difflib.get_close_matches(arg, [f for f in _FLAGS if f != "-h"], n=1, cutoff=0.6)
        if not arg.startswith("-"):
            return (f'Eustace does not take "{arg}" on the command line. Start it with: eustace\n'
                    "Then type what you want inside it. To have one request answered without the window:\n"
                    '  eustace -p "what you want"\n'
                    "For the flags it knows: eustace --help")
        return (f"Eustace does not know the flag {arg}." + (f" Did you mean {close[0]}?" if close else "")
                + "\nFor the flags it knows: eustace --help")
    return ""


if _unknown_argument(_ARGS):
    print(_unknown_argument(_ARGS), file=sys.stderr)
    raise SystemExit(2)
if "--help" in _ARGS or "-h" in _ARGS:
    print(
        "usage: eustace [--auto] [--devmode] [--version] [--update [latest|RELEASE|BRANCH|TAG|COMMIT]]\n"
        "               [--install-font | --remove-font] [--fix-start] [--shortcut | --remove-shortcut]\n"
        "               [--terminal | --edge] [--handover] [--fix] [--support]\n"
        "               [--uninstall [--yes]]\n"
        "       eustace -p \"REQUEST\" [--auto] [--allow outlook,web,clipboard,open]\n"
        "       python -m eustace [the same flags]   starts Eustace when the typed word is not set up yet\n\n"
        "  -p REQUEST  Carry out one request without the window and exit, for scripts and Task Scheduler\n"
        "              (also --print). The answer goes to standard output and everything else (what Eustace\n"
        "              did along the way) to standard error. REQUEST may start with a skill's shortcut, such\n"
        "              as \"/summarize report.pdf\". Text piped in is added to the request:\n"
        "              Get-Content notes.txt | eustace -p \"Turn these notes into five bullets\"\n"
        "              Nobody is there to ask, so anything that would ask is refused and Eustace says so in\n"
        "              its answer. --auto lets file writes and shell commands through as it does in the\n"
        "              window; --allow lets through the kinds it names. Exit code: 0 answered, 1 stopped or\n"
        "              failed, 2 nothing to do, 3 answered, but Eustace reported a problem that kept it from\n"
        "              doing all of what was asked (a missing file, a refused key); the problem is on\n"
        "              standard error.\n"
        "  --allow LIST  With -p only: kinds of action to carry out without asking, separated by commas.\n"
        "              outlook (list the inbox and calendars, make drafts and PDFs of emails), web (web\n"
        "              searches), clipboard (read and write it), open (open documents).\n"
        "  --auto      Start in auto mode: file reads and writes run without asking, and so do shell\n"
        "              commands that only look things up in the working folder. Other commands still\n"
        "              ask. Shift+Tab or /auto switches it off.\n"
        "              Ignored when Eustace runs as Administrator (elevated).\n"
        "  --devmode   Use the PUBLIC Google Gemini API (GEMINI_API_KEY, config in ~/.eustace-dev)\n"
        "              for functional testing off DODIN. Synthetic test data only; never CUI/PII/PHI.\n"
        "  --version   Print the version and exit.\n"
        "  --update    Install the newest release of Eustace from the package index over this install, in a new\n"
        "              window. Inside Eustace, /update does the same. Eustace looks for a new release once a\n"
        "              day and says when there is one (/update off stops that). To have updates wait until a\n"
        "              release has been out some days, set \"update_min_days\" in config.json; eustace --update\n"
        "              latest then still takes the newest release whatever its age.\n"
        "              Name a release to get that one (eustace --update 2.3.0), or a branch, tag or\n"
        "              full commit hash to get it from the GitHub repository instead (needs git):\n"
        "              eustace --update main\n"
        "  --install-font  Install the Eustace Mono font for your account (no admin rights; setup and updates\n"
        "              already do this unless config.json has \"star\": \"off\"). With it as the\n"
        "              window's font, a bow tie turns and bounces in front of \"Thinking...\" while Eustace works.\n"
        "  --remove-font   Remove that font again.\n"
        "  --fix           Check this PC's Eustace and repair what can be repaired without admin rights: the typed\n"
        "              command, whether all of Eustace loads, which kinds of work this PC lets through, and what\n"
        "              answers on the network. It says what is left in plain words and writes a report with the\n"
        "              API key, your name and what you typed left out; with something still wrong, the report is\n"
        "              also put on your clipboard to paste into a message. Nothing is sent.\n"
        "              When typing eustace does nothing, the same check is  ~\\.eustace\\fix  in PowerShell,\n"
        "              and \"Fix Eustace\" in the Start menu.\n"
        "  --fix-start     Check what typing \"eustace\" does in a new PowerShell window, and when that does not\n"
        "              start this install through Python (nothing has the name, something older has it, or it\n"
        "              leads to eustace.exe, which some PCs refuse to run), set up a way that does. No admin\n"
        "              rights. The first start of an install runs this check once by itself.\n"
        "  --shortcut      Put a shortcut to Eustace on your desktop and in the Start menu, so a double click\n"
        "              starts it in the Eustace folder in your Documents. The first start of an install does this once by itself.\n"
        "  --remove-shortcut   Take that shortcut away again. Eustace then never makes it by itself.\n"
        "  --window        What the shortcut starts Eustace with: the window is Eustace's own, so when Eustace\n"
        "              stops with an error it waits for Enter before the window closes.\n"
        "  --terminal      Show Eustace in the terminal for this run, not in its own window.\n"
        "              \"view\": \"textual\" in config.json does it every time.\n"
        "  --edge          Show Eustace in its own window (a page in Microsoft Edge, from this PC to this PC) for\n"
        "              this run, whatever config.json says. That window is what Eustace opens in by default.\n"
        "  --handover      Print the lines to send to someone who should get Eustace, and copy them to the\n"
        "              clipboard. They paste them into PowerShell: it installs Eustace or says what is missing.\n"
        "  --support       Write one file to send to whoever supports Eustace: version, settings and the ends of\n"
        "              the logs, with the API key, your name and what you typed left out. Nothing is sent.\n"
        "  --uninstall     Remove Eustace, its font and its shortcut, in a new window, after asking (--yes skips\n"
        "              the question). Uninstall in Windows' list of installed apps does the same.\n"
        "              Your .eustace folder (API key, config, saved sessions, audit log) is kept.\n"
    )
    raise SystemExit(0)
if "--version" in _ARGS:
    print(f"Eustace v{core.base.VERSION}")
    raise SystemExit(0)
if "--post-update" in _ARGS:  # run by the update window, with the version it just installed
    raise SystemExit(install.update._post_update(_ARGS[_ARGS.index("--post-update") + 1:]))
if "--update" in _ARGS:
    _rest = _ARGS[_ARGS.index("--update") + 1:]
    raise SystemExit(install.update._self_update(_rest[:1] if _rest and not _rest[0].startswith("-") else []))
if "--install-font" in _ARGS:  # "--install-font auto": say nothing when the font is already in place
    raise SystemExit(install.font._install_star_font(brief=_ARGS[_ARGS.index("--install-font") + 1:][:1] == ["auto"]))
if "--remove-font" in _ARGS:
    raise SystemExit(install.font._remove_star_font())
if "--fix" in _ARGS:
    raise SystemExit(install.doctor._fix_command(_ARGS))
if "--fix-start" in _ARGS:
    raise SystemExit(install.startcmd._fix_start_command())
if "--shortcut" in _ARGS:
    raise SystemExit(install.shortcut._shortcut_command())
if "--remove-shortcut" in _ARGS:
    raise SystemExit(install.shortcut._remove_shortcut_command())
if "--handover" in _ARGS:
    raise SystemExit(install.handover._handover_command())
if "--installer-removal" in _ARGS:   # the installer's own call, as it uninstalls
    raise SystemExit(install.uninstall._installer_removal())
if "--uninstall" in _ARGS:
    raise SystemExit(install.uninstall._uninstall(_ARGS))
