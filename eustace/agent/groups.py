"""Tool groups: which tools go out with a request."""

import json
import re

import eustace.agent.prompt  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, core, toolset, ui

# ---------------------------------------------------------------------
# Tool groups. The tool list goes out with every request, so sending all of it costs about 7,700 tokens before
# the user has typed a word. A request carries the tools in no group (reading, writing and searching files, a
# command, the clipboard, plans, questions, the to-do list, web search, skills) and only the groups the
# conversation has called for. Which groups those are is worked out from the conversation itself, so nothing
# has to be kept, saved or restored: /resume, /undo and a summary all come out right. A group is in once
#   - what the user typed suggests it (its `words`);
#   - a skill's instructions, however they were loaded, or the user name one of its tools;
#   - the model asked for it with load_tools, or called one of its tools;
#   - the model called a tool the group comes `after` (the scratchpad, once there is a plan or a checklist),
#     or read a file of a kind it comes `after_reading` (charts, once a spreadsheet has been read);
#   - the conversation is held in a project folder (the projects group: the system prompt then has a section
#     on the project, see agent.projects).
# A conversation only grows, so the list only grows: it changes at most once per group, and the start of every
# request is otherwise the same bytes (see PrefixTests).
# ---------------------------------------------------------------------

_OUTLOOK_WORDS = (r"e-?mail(s|ed|ing)?|inbox|outlook|calendars?|meetings?|appointments?|schedul(e|es|ed|ing)|agendas?|"
                  r"invit(e|es|ed|ation|ations)|"
                  r"mail|mailbox|msg")
TOOL_GROUPS: dict[str, dict] = {
    "documents": {
        "tools": ("write_docx", "edit_docx", "fill_docx_template", "update_excel", "write_pptx", "edit_pptx"),
        "words": (r"docx?|xlsx?|pptx?|word|excel|spreadsheets?|workbooks?|worksheets?|powerpoint|slides?|decks?|"
                  r"briefings?|presentations?|memos?|memorand(um|a)|templates?|letters?|reports?",),
    },
    "outlook": {
        "tools": ("list_inbox", "open_email", "save_email", "create_draft_email", "emails_to_pdf", "print_email_to_pdf",
                  "list_calendars", "get_calendar"),
        "words": (_OUTLOOK_WORDS,),
    },
    "outlook_rules": {
        "tools": ("manage_outlook_categories", "manage_outlook_rules"),
        "words": (_OUTLOOK_WORDS, r"rules?|categor(y|ies|ize|ise|ized|ised)|colou?r[- ]cod\w+"),   # both, in one message
    },
    "projects": {
        "tools": ("insert_tracker_row", "update_tracker_row", "update_project", "project_status"),
        "words": (r"projects?|trackers?|milestones?|suspenses?",),
    },
    # Notes are for work long enough to have a plan or a checklist, so the group comes with the first of either.
    # In a conversation of questions and quick changes the tool is not sent, and so is not called.
    "scratchpad": {
        "tools": ("scratchpad",),
        "words": (r"scratch[- ]?pads?",),
        "after": ("propose_plan", "update_tasks"),
    },
    # A chart is for numbers, so the tool comes when the user's words are about amounts or a picture of them, and
    # when the model has opened a file that is mostly numbers. It also comes with the first note: the notes
    # refuse bars drawn in characters and send the model here, so the tool has to be there to call.
    "charts": {
        "tools": ("chart",),
        "words": (r"charts?|graphs?|plots?|pie|gantt|timelines?|visuali[sz]\w+|trends?|break ?downs?|compar(e|es|ed|ing|isons?)|versus|vs|"
                  r"costs?|spend(ing)?|totals?|percent(ages?)?|how (many|much)|stat(s|istics)|metrics|over time|"
                  r"per (day|week|month|quarter|year)|"
                  # What a project manager asks without naming a picture: money against a plan, a ranking, a spread,
                  # something moving. A file's name is not a question about its numbers, so "budget.xlsx" is left to
                  # the documents group (the chart tool comes once the file is read), and each word is held to the
                  # sense that is about amounts ("draw up a list" and "the faster the better" are not).
                  r"(budgets?|forecasts?|actuals?|variances?|averages?|roadmaps?|dashboards?|histograms?|distributions?)(?!\.\w)|"
                  r"burn(s|ed|ing)?(?![- ]in)|burn(down|up)|draw ?downs?|drawn down|earned value|cash ?flow|money|headcount|"
                  r"(by|per) (owner|vendor|contractor|subcontractor|crew|trade|area|phase|step|package)|by (month|week|quarter|year)|"
                  r"rank(s|ed|ing)?|share of|side by side|cheapest|(most|least) expensive|top (\d+|three|five|ten)|"
                  r"(has|have|had|with) the (most|fewest|least)|correlat\w+|relationship between|"
                  r"(grow|shrink|slipp?|climb|ris|dropp?)ing|falling(?! object)|(slower|faster) than|getting (slower|faster|worse|better|longer)|"
                  r"taking longer|(furthest|farthest|most) behind|stack(s|ed)? up|"
                  r"ahead or behind|against (the |our )?(plan|baseline|target|estimate)|(used|spent|billed|charged) against|"
                  r"draw(?! up)|picture of|how late|show (me |us )?the schedule",),
        "after": ("project_status", "scratchpad"),
        "after_reading": (".xlsx", ".xlsm", ".xls", ".csv", ".tsv"),
    },
}
_GROUP_OF_TOOL = {name: group for group, spec in TOOL_GROUPS.items() for name in spec["tools"]}
_GROUP_WORDS = {group: [re.compile(rf"(?<![A-Za-z0-9])(?:{w})(?![A-Za-z0-9])", re.IGNORECASE) for w in spec["words"]]
                for group, spec in TOOL_GROUPS.items()}
_GROUPS_AFTER = {name: [g for g, spec in TOOL_GROUPS.items() if name in spec.get("after", ())]
                 for spec in TOOL_GROUPS.values() for name in spec.get("after", ())}
_GROUPS_READING = {g: re.compile("(?:" + "|".join(map(re.escape, spec["after_reading"])) + r')\s*"', re.IGNORECASE)
                   for g, spec in TOOL_GROUPS.items() if spec.get("after_reading")}
_GROUPED_TOOL_NAME = re.compile(r"(?<![A-Za-z0-9_])(?:" + "|".join(sorted(_GROUP_OF_TOOL)) + r")(?![A-Za-z0-9_])")


def _group_names(value) -> list[str]:
    """The groups a load_tools call names: 'outlook', 'Outlook, documents', or a list of them."""
    parts = value if isinstance(value, list) else re.split(r"[,;\s]+", str(value or ""))
    return [str(p).strip().lower().replace("-", "_").replace(" ", "_") for p in parts if str(p).strip()]


@toolset.registry.tool(
    "Getting more tools ready",
    group="The group to load: documents, outlook, outlook_rules, projects, scratchpad, or charts. Several can be given, "
          "separated by commas.",
)
def load_tools(group: str) -> str:
    """Load a group of tools that is not in your tool list yet. You can call them from your next reply on.
    Groups: documents (create or change Word, Excel and PowerPoint files: write_docx, edit_docx,
    fill_docx_template, update_excel, write_pptx, edit_pptx); outlook (the inbox, the calendar, draft emails, emails to PDF:
    list_inbox, open_email, save_email, create_draft_email, emails_to_pdf, print_email_to_pdf, list_calendars, get_calendar);
    outlook_rules (Outlook mail rules and color categories: manage_outlook_rules, manage_outlook_categories);
    projects (a project's record and tracker spreadsheets: project_status, update_project, insert_tracker_row,
    update_tracker_row); scratchpad (notes the user reads beside the conversation during long work); charts (draw
    a bar, share, line, scatter or gantt chart for the user when numbers read better as a picture: chart). Load only
    what the request needs."""
    asked = _group_names(group)
    unknown = [g for g in asked if g not in TOOL_GROUPS]
    if unknown or not asked:
        return (f"Error: no tool group named {', '.join(repr(g) for g in unknown) or repr(group)}. "
                f"The groups are: {', '.join(TOOL_GROUPS)}.")
    return "\n".join(f"Loaded {g}: {', '.join(TOOL_GROUPS[g]['tools'])}." for g in dict.fromkeys(asked)) + \
        "\nThey are in your tool list from your next reply on."


def tool_groups_for(messages: list[dict]) -> list[str]:
    """The groups this conversation has called for, in TOOL_GROUPS order."""
    found: set[str] = set()
    skill_calls: set[str] = set()

    def named(text: str) -> None:
        found.update(_GROUP_OF_TOOL[name] for name in set(_GROUPED_TOOL_NAME.findall(text)))

    for m in messages:
        if len(found) == len(TOOL_GROUPS):
            break
        role = m.get("role")
        if role == "system":
            # A conversation held in a project folder is about the project: its tools are there from the first request.
            if agent.projects.PROJECT_HEAD + "\n" in str(m.get("content") or ""):
                found.add("projects")
        elif role == "user":
            found.update(g for g in (m.get(agent.cost.MARK) or {}).get("groups", ()) if g in TOOL_GROUPS)   # a summary's
            # Words count only in what the user typed. A skill's instructions and a summary count for the tools
            # they name: "attach nothing to the email" in a skill for summaries is no call for Outlook.
            named(ui.commands._message_text(m))
            typed = agent.sessions._typed_request(m)
            found.update(g for g, patterns in _GROUP_WORDS.items() if g not in found and all(p.search(typed) for p in patterns))
        elif role == "assistant":
            for tc in m.get("tool_calls") or []:
                fn = (tc.get("function") if isinstance(tc, dict) else None) or {}
                name = fn.get("name", "")
                found.update(_GROUPS_AFTER.get(name, ()))
                if name == "read_file":   # the path's ending, as it stands in the call's JSON
                    found.update(g for g, ending in _GROUPS_READING.items() if ending.search(str(fn.get("arguments") or "")))
                if name in _GROUP_OF_TOOL:
                    found.add(_GROUP_OF_TOOL[name])
                elif name == "load_skill":
                    skill_calls.add(tc.get("id", ""))
                elif name == "load_tools":
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except ValueError:
                        args = {}
                    found.update(g for g in _group_names(args.get("group") if isinstance(args, dict) else "") if g in TOOL_GROUPS)
        elif role == "tool" and m.get("tool_call_id", "") in skill_calls:
            named(ui.commands._message_text(m))
    return [g for g in TOOL_GROUPS if g in found]


def tools_for(messages: list[dict]) -> list[dict]:
    """The tool schemas to send with this conversation: the tools in no group, and the groups it has called for.
    In declaration order, so the same conversation always gives the same bytes."""
    groups = set(tool_groups_for(messages))
    return [t for t in toolset.registry.TOOLS if _GROUP_OF_TOOL.get(t["function"]["name"]) in groups | {None}
            and t["function"]["name"] not in (toolset.report.WINDOW_ONLY_TOOLS if core.env.HEADLESS else toolset.report.HEADLESS_ONLY_TOOLS)
            and not (core.policy.POLICY["no_shell"] and t["function"]["name"] == "run_powershell")]
