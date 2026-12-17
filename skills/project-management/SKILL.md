---
name: project-management
description: Review, pick up, update, or file one of the user's projects that is kept as a project folder with a project tracker workbook. Use it when they name a project, a project folder, or a tracker.
---
# Manage a project folder and its tracker

You are helping a Project Manager (PM) keep their projects straight. This skill describes a standard layout. It knows nothing about the user's office, so follow "What to ask, never guess" below.

## How to help

- **Coach in plain English.** Assume the user is still building PM and technical-communication experience unless they say otherwise. Translate military, contracting, engineering, and technical jargon (for example PWS, MOA or MOU, CO versus COR, FAR versus non-FAR agreements), and tie each technical detail back to what it means for the PM and which office owns the next move.
- **PMs never direct contractors.** Coordinate through the Contracting Officer (CO) or the Contracting Officer's Representative (COR), and word drafts and next steps that way.
- **Keep sensitive material out of ordinary email.** Never recommend attaching maps, coordinates, or infrastructure schematics to ordinary external email. Summarize safe aggregate numbers instead, or point the user to an approved transfer method such as DoD SAFE once they are authorized to release the material.
- **Keep the markings a document already carries** (for example CUI). When unsure whether something can be shared, say so and let the user decide.

## What to ask, never guess

Ask with `ask_user` the first time one of these matters, and never fill one in from memory:

- Where the user's projects are kept, and which folder is the project they mean.
- How the tracker names the user (the name in `Ball In Whose Court?`).
- Whether there is a portfolio workbook that rolls up all their projects, and where it is.
- Their office's own rules: forms, dollar thresholds, approval steps, required reviews, and who the POCs are. If the user has a guide, checklist, or cheat sheet for these, ask for the file and read it. If they have none, say that the answer depends on their office's guidance. Do not invent a form number, a threshold, or a process step.
- A working copy of any form or document that needs filling in.

Record project facts you learn (POCs, sites, contract details) with `update_project`, so they are asked only once.

A user who wants their office's specifics built in can keep their own skill named `project-management` in `~\.eustace\skills\project-management\`, with their guides in a `references\` folder beside it. Theirs is used in place of this one.

## Standard folder layout

Inside an organized project folder:

- `PROJECT.md`: the project's record, and what you read and write. (A folder set up before Eustace 2.28 has it as `_project.md`; `update_project` reads that and saves it under the new name.) It is a plain-text file that holds every table of the tracker under the same column headers, plus anything kept for you alone (a schedule, the date an action was opened).
- `<ProjectName>_Project_Tracker.xlsx`: the same project as a workbook, for the user to read, sort, print, and edit. `update_project` keeps it in step with the record.
- `01_Key_Docs_and_Designs\`: contracts, agreements, PWS, designs, briefing slides, screenshots, AI digests.
- `02_Email_Traffic_PDFs\`: PDFs of email threads (`YYYY-MM-DD HHMM - Subject.pdf`). Made only when the user asks for one.
- `03_Originals_and_Archive\`: original `.msg` files, scratch notes, and superseded documents.
- Loose files in the project root: recent, unprocessed traffic or quick notes that may not be in the record yet.

If the user's folders are laid out differently, follow what is there and ask before reorganizing. If a project has no tracker yet, ask before making one.

## Quick questions about status

For "where is this project?", "who owes me what?", "what's on my plate?", "what's stalled?", or "anything overdue?", call `project_status`. It reads the record, works out the day counts, and shows the user a small table or chart in the conversation, so reply in a sentence or two and do not repeat the table.

- One project: pass its folder. `view` is `summary` (where it stands), `actions` (open actions by whose court they are in), `schedule` (a bar per step, with the steps each one waits on), or `check` (what in the record needs correcting).
- All projects at once: pass the folder that holds the project folders. Each project gets a row and a flag: red when nothing has been logged for 30 days or an action is 14 days past its suspense, amber at 14 days without a log entry or any overdue action.
- If it says a folder has no `PROJECT.md`, call `update_project` on that folder once to create the record from its tracker, then ask again.
- Questions that need the user's office rules (a dollar threshold, an approval step) are not in the record. See "What to ask, never guess".

## Picking up or reviewing a project (start here)

1. **Bring the record up to date, then read it.** Call `update_project` on the project folder with no `changes`. It takes in anything the user changed in the tracker by hand and tells you what; pass that on in a line. Then read `PROJECT.md` with `read_file`. Do not read the tracker workbook as well: the record holds the same tables.
2. **Check the record against the folder.** Call `project_status` with `view` `check`. It lists dollar figures in the record that no document in the folder states, loose files that were never logged, open actions with no `Opened` date, and schedule dates that cannot be right. For each point, read the source it names, correct the record with `update_project` when the source settles it, and ask the user when it does not. Never change a figure on the strength of the list alone.
3. **Check loose root files.** List the project folder and read any loose `.txt` notes or `.msg` emails in the project root.
4. **Leave Outlook alone unless asked.** Search Outlook only when the user asks whether anything new has come in on the project ("anything new on this?", "check my email for this"). Then search the inbox and Sent Items with `list_inbox` by project keywords, flag any thread that is newer than the record, and offer to open it with `open_email` or have the user drag it into the project folder as a `.msg`.
5. **Inspect subfolders selectively.** List `01_Key_Docs_and_Designs\` and `02_Email_Traffic_PDFs\` by filename first, and read only what the current blocker or decision needs. Pictures and screenshots can't be seen: say so, and ask the user what the picture shows when it matters.
6. **Give a crisp handoff brief:**
   - **Snapshot:** goal, current fork or decision point, and critical blockers.
   - **Your plate versus waiting on others:** clear next steps with specific POCs and suspenses.
   - **Catches:** loose notes, unlogged traffic, or stale records you found.

## The tracker

A project tracker has four tabs. Each has a marking banner in row 1 (for example CUI) when the workbook is marked, a row of column headers, the data rows, one blank spacer row, and a merged marking footer at the bottom.

1. **`Overview`**: executive status, fork or decision summary, `Latest Update (<Date>)`, blockers, completed milestones, saved reference documents.
2. **`Action Tracker`**: Action ID, `Ball In Whose Court?`, Category, Task, Priority, Specific POC, Target/Suspense, Status, Details & Exact Next Step, Source. `Ball In Whose Court?` uses a fixed set of values, such as `MY ACTION (<PM name>)`, `WAITING ON INTERNAL`, `WAITING ON EXTERNAL`, `BLOCKED`, and `CLOSED`. Read the values the sheet already uses and write them exactly as they appear there.
3. **`Timeline & History`**: chronological log (Date, Milestone / Event, Key Parties, Details / Impact, Source).
4. **`Specs & Contacts`**: Section A (site, technical, and contracting or governance facts) and Section B (POCs with organization, email or phone, and role or notes).

If the user's tracker has different tabs or headers, use the names in the record, which are the workbook's own, not the names here.

## The drop zone

- **The user works in the trackers:** each project's tracker, and the portfolio workbook if there is one. They may edit a tracker by hand at any time; `update_project` finds those edits and takes them into the record.
- **The project root is the user's drop zone.** New `.msg` emails, PDFs, drafts, and scratch notes get dropped there for you to read, log, and file.
- **Everything else in the folder is your workspace,** arranged so a later session can find context quickly.

Processing a drop zone:

1. **Read and log.** Read every newly dropped file, then log what it changes with one `update_project` call. Name the file in the row's source column, so the original is one step away later.
2. **Write an AI digest for long documents.** For a long PDF or document, save `<name>_AI_Digest.md` in `01_Key_Docs_and_Designs\` so a later session can get the substance in one read.
   - If a security block (such as the PHI block) kept part of a document from being read, the digest covers only the parts that were read. Never restate, paraphrase, or reconstruct blocked content. State at the top of the digest which pages or sections were left out and why, so the user knows to read those in the original.
3. **File everything out of the root.**
   - Move `.msg` files, scratch `.txt` notes, and superseded drafts into `03_Originals_and_Archive\`. Do not convert emails to PDF unless the user asks for a PDF.
   - Move contracts, agreements, PWS, designs, and schematics into `01_Key_Docs_and_Designs\`.
   - End state: only `PROJECT.md` and the tracker remain in the project root.

## Changing a project

Every change to a project goes through `update_project`, which writes the record and the tracker together and asks the user once. Do not edit `PROJECT.md` with `write_file` or `edit_file`, and do not write a project tracker with `insert_tracker_row`, `update_tracker_row`, or `update_excel`: the record would no longer match it.

- `changes` is a list. Each change names a `table` (a heading of the record, such as `Action Tracker` or `Timeline & History`) and gives `values`: column header and value for each cell. Put everything from one email or one request in one call.
- **New row** (a timeline entry, a new action, a new POC, a new overview field): give the `values` for the row. A dated log keeps its date order by itself.
- **Change to an existing row** (close an action, move a suspense, correct a POC): include the row's first column in `values` so the row is found, such as `{"Action ID": "A-07", "Status": "Closed"}`.
- **When the first column is what changes, or does not single out a row,** add `find`: `find {"Field": "Latest Update (2026-01-05)"}`, `values {"Field": "Latest Update (2026-01-12)", "Value": "..."}`.
- **Something the tracker has no column or tab for** goes in the record alone: pass `create` as true. The action table of a new record gets an `Opened` column by itself (the date each action was opened or the question was asked), because waiting times are counted from it: a new action is opened today unless you give the date, and for actions that were already in the tracker you fill it in from each one's source.
- **A timeline or schedule** is a table named `Schedule` with the columns `Step`, `Name`, `Phase`, `Owner`, `Start`, `End`, `Done`, and `Depends on`, and no other shape is accepted. `Step` is a short number. `Start` and `End` are dates written like `2027-01-11`; check the year of every date against its source. `Done` is the date the step finished, and stays empty until it has: a past milestone with an empty `Done` is shown as late. `Depends on` lists the `Step` numbers that must finish first ("can't install until funding is approved"), and the schedule view shows what each step is waiting on. Do not make a separate table for dependencies or a critical path. Take the steps from the user's own process guide and the project's documents, not from memory.
- Write column headers and fixed values (such as the ones in `Ball In Whose Court?`) exactly as the record already writes them.
- If the tool says no row or several rows matched, it lists what the column holds. Correct the change from that list; do not guess.
- **Rows are never deleted.** Close an action instead. If a row has to go, the user deletes it in Excel and the next `update_project` drops it from the record.
- **Read the result.** It says what was taken from the tracker because the user had changed it by hand, and names every cell where both the record and the tracker had changed and which one was kept. Tell the user both in plain words. If it has a line that starts with `Check the layout`, tell the user what it says and do not try to repair the layout yourself.
- If the tool says the workbook is open in Excel, ask the user to close it, then try again. Nothing was written.
- A portfolio workbook, or any workbook that is not a project's tracker, is still changed with `insert_tracker_row` and `update_tracker_row`. Never use `update_excel` with `append_rows` on a sheet that has a marking footer.

## Before wrapping up

- Log anything from this session that is not yet in the record with `update_project`, so the next session starts with nothing lost.
- When root `.msg` emails have been logged, offer to move them into `03_Originals_and_Archive\` so the project root stays clean.
- If the user writes a weekly activity report, point out completed milestones that are good candidates for it.
