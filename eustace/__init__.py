"""Eustace: an office-work AI agent for the Windows console.

The program is started through cli.py, which lies beside this package ("eustace" on the command line is cli:main,
and "python -m eustace" gets there through __main__.py). The code is in eight groups:

    core       the version, command-line flags, this PC's policy, settings, the log, the model, the API key
    install    self-update, the star font, uninstall, the typed command, the shortcut, the install block, the check
    service    the HTTPS client, the key's status, what the service says about its limits
    security   protected paths, the audit log, the approval prompt, permissions, checkpoints for /undo
    toolset    the tools the model can call, one module for each kind of work
    agent      the system prompt, tool groups, cost, skills, the agent loop, compaction, saved conversations
    ui         the full-screen view, the preview pane, the star, the status line, slash commands, tips, the start screen
    program    the support file, the session loop, a run with -p, and main()

Two rules keep this working as one program:

1. The modules load in one fixed order, the order their code had when it was a single file. Every module's first
   import of another part of Eustace is the module before it, so importing any module loads all the ones before
   it first. program.main is the last, and importing it loads everything. Flags such as --version and --update
   are handled as core.flags loads, before any setting is read.

2. A name that lives in another module is written through its group: core.term.console, ui.view.SCREEN,
   security.paths._canonical_path. A module imports the groups it uses (from eustace import core, ui), never a
   name out of another module, so there is one copy of every name and replacing it (a test does, and so does
   Eustace itself, for the console and the model) is seen everywhere.

Three modules stand outside rule 1 (LAZY_MODULES): ui.window_view, Eustace's own window, and ui.textual_view, the
full-screen view in the terminal, load only when a view is about to be shown (ui.view._view_class), so a run
that shows no view never loads Textual. They follow rule 2 like the rest. ui.logo, the cat's pictures, loads
with the window; it uses nothing of Eustace, so the scripts that build the icon and the installer run it as a file.

This file imports nothing: "python -m eustace" runs it before __main__.py has taken the working folder off
Python's module path.
"""

# Every module, in the order they load (rule 1). tests/test_layout.py checks the modules against this list.
MODULES = (
    "core.base", "install.update", "install.font", "install.wtfont", "install.uninstall", "install.startcmd",
    "install.shortcut", "install.handover", "install.doctor", "core.flags", "core.policy", "core.env", "core.log", "core.backend", "core.config",
    "core.models", "core.term", "core.key", "service.client", "service.keystatus", "service.limits",
    "security.guard", "security.paths", "security.permissions", "security.checkpoints", "toolset.registry",
    "toolset.files", "toolset.com", "toolset.textio", "toolset.desktop", "toolset.office", "toolset.tracker",
    "toolset.project", "toolset.slides", "toolset.search", "toolset.outlook", "toolset.mailsetup",
    "toolset.emailpdf", "toolset.skilltool", "toolset.plan", "toolset.notes", "toolset.charts", "toolset.todo",
    "toolset.web", "toolset.report", "agent.prompt", "agent.groups", "agent.cost", "agent.trim", "agent.skills",
    "ui.esc", "agent.calls", "ui.star", "ui.title", "ui.status", "agent.loop", "agent.compact",
    "agent.sessions", "agent.projects", "agent.board", "agent.memory", "agent.filing", "agent.connections", "agent.people", "ui.widgets", "ui.view", "ui.theme", "ui.preview",
    "ui.commands", "ui.skillify", "ui.tips", "ui.startscreen", "program.support",
    "program.main",
)

# Modules loaded only when they are needed, outside the order above.
LAZY_MODULES = ("ui.textual_view", "ui.window_view", "ui.logo")
