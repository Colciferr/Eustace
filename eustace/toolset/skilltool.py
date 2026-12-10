"""load_skill, and the skills the model can be shown."""

import difflib
import fnmatch
import os
import re

import eustace.toolset.emailpdf  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import agent, security, toolset

# =====================================================================
# SKILLS
# =====================================================================

def _skill_file_blocked(canon: str) -> bool:
    """Secrets patterns and the custom deny list still apply inside a skill folder. (The Eustace-home check in
    _is_sensitive_canon is skipped: ~/.eustace/skills is where your own skills live, and only this tool reads it.)"""
    name = os.path.basename(canon).lower()
    norm = os.path.normcase(os.path.normpath(canon))
    return any(fnmatch.fnmatch(name, p.lower()) or fnmatch.fnmatch(norm, p.lower())
               for p in security.guard.SENSITIVE_PATTERNS | security.paths._load_custom_deny_patterns())


def _skill_key(name: str) -> str:
    """A skill's name as typed or sent, in the form names are kept in: 'Gantt_Chart ' and '/gantt chart' are
    gantt-chart."""
    return re.sub(r"[\s_]+", "-", str(name).strip().lstrip("/").strip().lower())


def _find_skill(name: str) -> dict | None:
    """The loaded skill meant by `name`: its name, or the name of its folder where the two differ."""
    key = _skill_key(name)
    return agent.skills.SKILLS.get(key) or next((s for s in agent.skills.SKILLS.values() if _skill_key(s["folder"]) == key), None)


def _close_skill_names(name: str) -> list[str]:
    """Loaded skills whose names are near `name`: a slip of the keyboard, or the same words in another order or
    with one more ("build-gantt-chart" for gantt-chart)."""
    key = _skill_key(name)
    words = set(key.split("-"))
    shared = [n for n in agent.skills.SKILLS if len(words & set(n.split("-"))) * 2 >= min(len(words), len(n.split("-"))) + 1]
    return list(dict.fromkeys(difflib.get_close_matches(key, list(agent.skills.SKILLS), n=3, cutoff=0.6) + shared))[:3]


def _skill_load(name: str, file: str = "") -> tuple[str, bool]:
    """(the text for load_skill to return, whether the skill itself could not be used). A skill that is not
    there, or whose files changed, is looked for again first: skills are added and edited while Eustace runs."""
    skill = _find_skill(name)
    stale = False
    if skill:
        digest, err = agent.skills._skill_digest(skill["dir"])
        stale = bool(err) or digest != skill["digest"]
    if not skill or stale:
        was = skill["name"] if skill else ""
        agent.skills.rescan_skills()
        skill = _find_skill(was or name)
    if not skill:
        key = _skill_key(name)
        problem = agent.skills.SKILL_PROBLEMS.get(key)
        if problem:
            return (f"Error: the skill '{key}' could not be loaded: its folder {problem['folder']} "
                    f"{problem['why']}. {problem['fix']}"), True
        near = _close_skill_names(name)
        available = ", ".join(agent.skills.SKILLS) or "none in this session"
        return (f"Error: no skill named '{name}'." + (f" Did you mean: {', '.join(near)}?" if near else "")
                + f" Loaded skills: {available}. Skill folders are looked for in {agent.skills._skill_places()}."), True
    rel = str(file or "SKILL.md").strip().replace("\\", "/")
    target = os.path.realpath(os.path.join(skill["dir"], *[p for p in rel.split("/") if p]))
    inside = os.path.normcase(target).startswith(os.path.normcase(skill["dir"]) + os.sep)
    main = rel.lower() == "skill.md"
    if not inside or os.path.isabs(rel) or ":" in rel:
        return f"Error: '{rel}' is not inside the skill's folder.", False
    if not os.path.isfile(target):
        return f"Error: skill '{skill['name']}' has no file '{rel}'. Its files: {_skill_files(skill['dir'])}.", main
    if _skill_file_blocked(target):
        return f"Security Policy Block: '{rel}' matches a secrets or deny-list pattern.", main
    try:
        with open(target, "rb") as f:
            raw = f.read(agent.skills.MAX_SKILL_FILE_CHARS * 4 + 1)
    except OSError as e:
        return f"Error reading '{rel}': {e.strerror or e}", main
    if b"\0" in raw[:8192]:
        return f"Error: '{rel}' is not a text file. Use read_file with the path {target} for documents.", False
    text = raw.decode("utf-8-sig", errors="replace")
    phi = security.paths._check_phi_guardrail(target, text)
    if phi:
        return phi, main
    if main:
        text = (agent.skills._parse_frontmatter(text) or ({}, text))[1]
        header = (f"[Skill '{skill['name']}' from {skill['dir']}. Relative paths in it are relative to that folder: "
                  f"read text files with load_skill(name, file=...) and its documents with read_file by their full "
                  f"path; run scripts by their full path.]\n\n")
        if skill.get("parameters"):
            rows = "\n".join(f"- {p['label']}: {p['ask']}" + (" (needed before starting)" if p["required"] else "")
                             + (f" Options: {'; '.join(p['options'])}." if p["options"] else "")
                             + (f" Usually: {p['default']}." if p["default"] else "") for p in skill["parameters"])
            text += ("\n\n## Details this skill works from\nTake each from the request when it is there. Ask with "
                     f"`ask_user` only for one that is needed before starting and missing.\n{rows}")
    else:
        header = f"[File '{rel}' of skill '{skill['name']}']\n\n"
    if len(text) > agent.skills.MAX_SKILL_FILE_CHARS:
        text = text[:agent.skills.MAX_SKILL_FILE_CHARS] + f"\n\n[Truncated at {agent.skills.MAX_SKILL_FILE_CHARS} characters.]"
    return header + text, False


def _skill_files(folder: str, limit: int = 30) -> str:
    """The files of a skill, as the relative paths load_skill takes."""
    found = []
    for root, dirs, files in os.walk(folder):
        dirs.sort()
        found += [os.path.relpath(os.path.join(root, f), folder).replace(os.sep, "/") for f in sorted(files)]
    return ", ".join(found[:limit]) + (f" and {len(found) - limit} more" if len(found) > limit else "")


# A request that calls for a skill is not carried out without it. A model that cannot load the skill it reached
# for otherwise improvises: it spends the user's credits on work the skill would have done another way, and
# hands back something they cannot use. So the turn ends there, and the user is told why and what to do.
SKILL_STOP_NOTE = "Not run: Eustace ended the turn because a skill this request calls for could not be loaded."
_SKILL_STOP = {"name": "", "turn": 0}   # the skill that last ended a turn, and which turn


def _skill_stop_message(name: str, error: str) -> str:
    why = error.removeprefix("Error: ").removeprefix("Security Policy Block: ")
    return (f"I stopped here. This request calls for the skill `{name}`, and I could not load it, so nothing more "
            f"was done.\n\n{why}\n\nType /skills to see the skills I have and any that did not load. To have me go "
            "on without the skill, say so.")


@toolset.registry.tool(
    "Loading skill",
    name="The skill's name, from the Skills list in your instructions.",
    file="Optional: a text file inside the skill's folder to read instead of SKILL.md, as a relative path such as 'references/forms.md'.",
)
def load_skill(name: str, file: str = "") -> str:
    """Load a skill's full instructions (its SKILL.md), or a file the skill points to. Call it when a request
    matches a skill in the Skills list, or the user names a skill, before starting the work. A skill added or
    changed since Eustace started is found too. When a skill cannot be loaded, Eustace ends the turn and tells
    the user why: the work is not done without it unless the user then says to."""
    text, unusable = _skill_load(name, file)
    if not unusable:
        return text
    key = _skill_key(name)
    if _SKILL_STOP["name"] == key and security.checkpoints._TURN["id"] == _SKILL_STOP["turn"] + 1:
        # the user was told a moment ago and has answered: whether to go on is in what they wrote
        return (f"{text}\nThe user was told this at the end of the last turn. Go on without the skill only if "
                "their message says to; otherwise tell them again that it cannot be loaded, and stop.")
    _SKILL_STOP.update(name=key, turn=security.checkpoints._TURN["id"])
    security.checkpoints._TURN["stop"] = _skill_stop_message(key, text)
    return (f"{text}\nEustace ended the turn and told the user. Do not do this work another way, and do not look "
            "for the skill's files with other tools.")
