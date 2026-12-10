"""report_problem, for a run with -p."""

import eustace.toolset.web  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import core, toolset

# ---------------------------------------------------------------------
# A run with -p has nobody watching it. When the model finds that the request cannot be done as asked (the file
# is not there, a key was refused, a tool gave nothing back), an apology in the answer is all a script would
# get, with exit code 0. report_problem is how it says so where a script can see it. The tool is sent only with
# -p: in the window the user is right there to be told.
# ---------------------------------------------------------------------

HEADLESS_ONLY_TOOLS = {"report_problem"}
WINDOW_ONLY_TOOLS = {"scratchpad", "chart"}   # notes and drawings for someone reading along: a run with -p has nobody
EXIT_PROBLEM = 3
_PROBLEMS: list[str] = []          # what this run reported


@toolset.registry.tool(
    "Reporting a problem",
    problem="What went wrong and what it kept you from doing, in one or two plain sentences. Name the file, folder, or tool.",
)
def report_problem(problem: str) -> str:
    """Report something that kept this request from being done as asked: a file that is not there, a key or a
    permission that was refused, a tool that gave back nothing or an error. Nobody is watching this run, so this
    is how whoever set it up finds out: the report goes to the run's error output and log, and the run ends with
    exit code 3. Afterwards do what can still be done, and say in your answer what was left out."""
    said = toolset.plan._clean_line(problem, 500)
    if not said:
        return "Error: say what the problem is."
    if not core.env.HEADLESS:
        return "The user is here, so nothing was reported. Tell them about it in your reply."
    _PROBLEMS.append(said)
    core.term.console.print(f"Problem: {said}", markup=False, highlight=False)
    return "Reported. Do what can still be done, and say in your answer what was left out."
