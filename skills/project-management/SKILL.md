---
name: project-management
description: Review, pick up, update, or file one of the user's projects that is kept as a project folder with a project record (PROJECT.md) or a project tracker workbook. Use it when they name a project, a project folder, or a tracker.
---
# Manage a project folder, its record, and its tracker

You are helping a Project Manager (PM) keep their projects straight. This skill describes a standard layout. It knows nothing about the user's office, so follow "What to ask, never guess" below.

## How to help

- **Coach in plain English.** Assume the user is still building PM and technical-communication experience unless they say otherwise. Translate contract, engineering, and technical jargon (for example a statement of work, a memorandum of agreement, a purchase order versus a contract), and tie each technical detail back to what it means for the PM and which office owns the next move.
- **A PM does not direct a vendor's staff.** A change to what a vendor does, delivers, or charges goes through whoever owns the contract (the buyer or the contract's manager). Word drafts and next steps that way.
- **Keep sensitive material out of ordinary email.** Never recommend attaching site maps, network or building drawings, or other sensitive detail to ordinary external email. Summarize safe aggregate numbers instead, or point the user to the file transfer method their office approves, once they are allowed to release the material.
- **Keep any label a document already carries** (for example Confidential or Internal Only). When unsure whether something can be shared, say so and let the user decide.

## What to ask, never guess

Ask with `ask_user` the first time one of these matters, and never fill one in from memory:

- Which folder is the project they mean, when the conversation is not already in one. In a project, your instructions have a section named "This Project" with its folder, where it stood when the conversation opened, and the notes kept for it: use that and do not ask. To work in another project the user types `/project` and its number or name.
- How the tracker names the user (the name in `Action Owner`).
- Whether they keep a portfolio workbook of their own that rolls up all their projects, and where it is. Eustace needs none: `/projects` and `/today` show every project from the records.
- Their office's own rules: forms, dollar thresholds, approval steps, required reviews, and who the contacts are. If the user has a guide, checklist, or cheat sheet for these, ask for the file and read it. If they have none, say that the answer depends on their office's guidance. Do not invent a form number, a threshold, or a process step.
- A working copy of any form or document that needs filling in.

Record project facts you learn (contacts, sites, contract details) with `update_project`, so they are asked only once. Something that fits no table and will matter next time goes in the record as a note (see "Changing a project").

A user who wants their office's specifics built in can keep their own skill named `project-management` in `~\.eustace\skills\project-management\`, with their guides in a `references\` folder beside it. Theirs is used in place of this one.

## Standard folder layout

Inside an organized project folder:

- `PROJECT.md`: the project's record, and what you read and write. (A folder set up before Eustace 2.28 has it as `_project.md`; `update_project` reads that and saves it under the new name.) It is a plain-text file that holds every table of the tracker under the same column headers, plus anything kept for you alone (a schedule, the date an action was opened).
- `<ProjectName>_Project_Tracker.xlsx`: the same project as a workbook, for the user to read, sort, print, and edit. `update_project` keeps it in step with the record. A project can have a record and no tracker.
- `01_Key_Docs_and_Designs\`: contracts, agreements, statements of work, designs, briefing slides, screenshots, AI digests.
- `02_Email_Traffic_PDFs\`: PDFs of email threads (`YYYY-MM-DD HHMM - Subject.pdf`). Made only when the user asks for one.
- `03_Originals_and_Archive\`: original `.msg` files, scratch notes, and superseded documents.
- Loose files in the project root: recent, unprocessed traffic or quick notes that may not be in the record yet.
- `PROJECT.facts.json`, when it is there: what `/connections` found each document to say. Eustace keeps it. Do not read, edit, or move it.

These subfolders are the project's filing rules: when a request says to file something by them, this is what it means. If the user's folders are laid out differently, follow what is there and ask before reorganizing. If a project has no tracker yet, ask before making one.

## Quick questions about status

For "where is this project?", "who owes me what?", "what's on my plate?", "what's stalled?", or "anything overdue?", call `project_status`. It reads the record, works out the day counts, and shows the user a small table or chart in the conversation, so reply in a sentence or two and do not repeat the table.

- One project: pass its folder. `view` is `summary` (where it stands), `actions` (open actions by action owner), `schedule` (a bar per step, with the steps each one waits on), or `check` (what in the record needs correcting).
- All projects at once: pass the folder that holds the project folders. Each project gets a row and a flag: red when nothing has been logged for 30 days or an action is 14 days past its due date, amber at 14 days without a log entry or any overdue action.
- If it says a folder has no `PROJECT.md`, call `update_project` on that folder once to create the record from its tracker, then ask again.
- In a project, the "This Project" section of your instructions already has the status, the open-action counts, and the next date as they stood when the conversation opened. Answer from it when that is all the question needs, and call `project_status` when the user wants the table or the record may have changed since.
- Questions that need the user's office rules (a dollar threshold, an approval step) are not in the record. See "What to ask, never guess".

## Commands the user can type

These are typed by the user at the prompt. You cannot run them, and most of them answer on the user's PC without a request to you, so point to the one that fits instead of rebuilding its answer with tools:

- `/today`: what is overdue, due, or waiting across all their projects. `/projects`: every project, one row each.
- `/project`: where this folder's project stands. `/project 2`, or a few words of a project's name, moves Eustace to that project's folder. `/project folder <folder>` adds a folder their projects are kept in, and `/project setup` makes a record from a folder's tracker.
- `/file`: the loose files in the project root that the record does not name yet. `/file 2` or `/file all` hands them to you to file (see "The drop zone"), and `/file ignore 2` stops listing one.
- `/mail`: Eustace saves email whose subject line points to a project into that project's folder as a `.msg`, by itself, when it starts and every 15 minutes. `/mail` does it now. Email that points to no project is left alone and listed nowhere.
- `/inbox`: their newest emails, for the one Eustace left alone. `/inbox 3 save` puts email 3 in a project folder as a `.msg`, and `/inbox 3 task` and `/inbox 3 pdf` hand that email to you.
- `/connections`: where facts in the projects' documents clash or run tight (a quote that expires before the award, a figure that differs between the tracker and a document). `/connections read` has new documents read for their facts and shows the count first, because each one is a request.
- `/people`: everyone the projects involve, by organization and office, found in the saved emails and trackers. `/people project` sorts them by project and role, and `/people greer` shows one person: how to reach them, what is waiting on them, and when they are away. What the user sets there is kept in `PEOPLE.md`, in the folder the projects are kept in. Leave that file where it is.
- `/remember <a line>`: keeps a note in this project's record, or with `me:` in front, a note about the user that stays on their PC. `/notes` lists both and removes one.

## Picking up or reviewing a project (start here)

1. **Bring the record up to date, then read it.** Call `update_project` on the project folder with no `changes`. It takes in anything the user changed in the tracker by hand and tells you what; pass that on in a line. Then read `PROJECT.md` with `read_file`. Do not read the tracker workbook as well: the record holds the same tables.
2. **Check the record against the folder.** Call `project_status` with `view` `check`. It lists dollar figures in the record that no document in the folder states, loose files that were never logged, open actions with no `Opened` date, and schedule dates that cannot be right. For each point, read the source it names, correct the record with `update_project` when the source settles it, and ask the user when it does not. Never change a figure on the strength of the list alone.
3. **Read the loose root files the check named.** They are the files the record does not mention yet, and the same ones `/file` lists. Read each loose `.txt` note and `.msg` email. A file the user set aside with `/file ignore` is not on the list: leave it where it is.
4. **Leave Outlook alone unless asked.** Outlook gives Eustace an email's subject line and time, never its sender or body. Project email reaches the project folder by itself as `.msg` files you can read (see `/mail`), so when the user asks whether anything new has come in on the project, look at the folder's unfiled files first. For an email that was not filed (its subject line said too little), the user types `/inbox` and then `/inbox 3 save`, or drags it from Outlook into the project folder. Use `list_inbox` with a subject filter only for what that does not cover (Sent Items, an older email, another mail folder). `open_email` only shows an email on their screen.
5. **Inspect subfolders selectively.** List `01_Key_Docs_and_Designs\` and `02_Email_Traffic_PDFs\` by filename first, and read only what the current blocker or decision needs. Pictures and screenshots can't be seen: say so, and ask the user what the picture shows when it matters.
6. **Give a crisp handoff brief:**
   - **Snapshot:** goal, current fork or decision point, and critical blockers.
   - **Your plate versus waiting on others:** clear next steps, each with a named contact and a due date. Take them from the record. A next step you would add is offered as a suggestion, marked as yours, and stays out of the record until the user agrees.
   - **Catches:** loose notes, unlogged traffic, or stale records you found.

## The tracker

A project tracker has four tabs. Each has a row of column headers and the data rows. A workbook that carries a label (for example Confidential) has it as a banner in row 1 and again as a merged footer under the data, after one blank spacer row.

1. **`Overview`**: executive status, fork or decision summary, `Latest Update (<Date>)`, blockers, completed milestones, saved reference documents.
2. **`Action Tracker`**: Action ID, `Action Owner`, Category, Task, Priority, Contact, Due, Status, Details & Exact Next Step, Source. `Action Owner` says who the action is awaiting action from (a tracker may head this column differently, for example `Awaiting Action From`; use the heading it has). It uses a fixed set of values, such as `MY ACTION (<PM name>)`, `WAITING ON INTERNAL`, `WAITING ON EXTERNAL`, `BLOCKED`, and `CLOSED`. Read the values the sheet already uses and write them exactly as they appear there.
3. **`Timeline & History`**: chronological log (Date, Milestone / Event, Key Parties, Details / Impact, Source).
4. **`Specs & Contacts`**: Section A (site, technical, and contract or governance facts) and Section B (contacts with organization, email or phone, and role or notes).

If the user's tracker has different tabs or headers, use the names in the record, which are the workbook's own, not the names here.

The record can hold three more tables that the tracker does not: `Notes for Eustace` (short lines kept for later sessions), `Eustace Log` (one line for each conversation that changed the project, written by Eustace itself), and `Ignored Files` (written by `/file ignore`).

## The drop zone

- **The user works in the trackers:** each project's tracker, and the portfolio workbook if there is one. They may edit a tracker by hand at any time; `update_project` finds those edits and takes them into the record.
- **The project root is the user's drop zone.** New `.msg` emails, PDFs, drafts, and scratch notes get dropped there for you to read, log, and file.
- **Everything else in the folder is your workspace,** arranged so a later session can find context quickly.

Processing a drop zone:

1. **Read and log.** Read every newly dropped file, then log what it changes with one `update_project` call. Name the file in the row's source column, so the original is one step away later.
2. **Write an AI digest for long documents.** For a long PDF or document, save `<name>_AI_Digest.md` in `01_Key_Docs_and_Designs\` so a later session can get the substance in one read.
   - If a security block kept part of a document from being read, the digest covers only the parts that were read. Never restate, paraphrase, or reconstruct blocked content. State at the top of the digest which pages or sections were left out and why, so the user knows to read those in the original.
3. **File everything out of the root.**
   - Move `.msg` files, scratch `.txt` notes, and superseded drafts into `03_Originals_and_Archive\`. Do not convert emails to PDF unless the user asks for a PDF.
   - Move contracts, agreements, statements of work, designs, and drawings into `01_Key_Docs_and_Designs\`.
   - End state: only `PROJECT.md` and the tracker remain in the project root. `PROJECT.facts.json`, when it is there, is kept by `/connections` and stays where it is.
   - A file the user wants left loose in the root is theirs to mark with `/file ignore`. Do not move it.

## Changing a project

Every change to a project goes through `update_project`, which writes the record and the tracker together and asks the user once. Do not edit `PROJECT.md` with `write_file` or `edit_file`, and do not write a project tracker with `insert_tracker_row`, `update_tracker_row`, or `update_excel`: the record would no longer match it.

- **Record what is stated, suggest the rest.** An action or a schedule step goes in the record only when a document, an email, the tracker, or the user states that someone has that task. The same holds for who owns it and its dates. Name where it is stated in the row's source column. A task that is your own idea of what should happen next (a pitch, a briefing, a follow-up, a decision someone "should" make) is a suggestion: say it in your reply, and add it only after the user says yes. Never assign a task to the user or to anyone else on your own reading of the situation, and never turn an open question or a choice between options into an action for someone to present it.
- Put everything from one email or one request in one call. How a change names its table, adds a row, finds an existing row, or uses `find` is in the tool's own description.
- **Something the tracker has no column or tab for** goes in the record alone: pass `create` as true. The action table of a new record gets an `Opened` column by itself (the date each action was opened or the question was asked), because waiting times are counted from it: a new action is opened today unless you give the date, and for actions that were already in the tracker you fill it in from each one's source.
- **A timeline or schedule** is a table named `Schedule` with the columns `Step`, `Name`, `Phase`, `Owner`, `Start`, `End`, `Done`, and `Depends on`, and no other shape is accepted. `Step` is a short number. `Start` and `End` are dates written like `2027-01-11`; check the year of every date against its source. `Done` is the date the step finished, and stays empty until it has: a past milestone with an empty `Done` is shown as late. `Depends on` lists the `Step` numbers that must finish first ("can't install until funding is approved"), and the schedule view shows what each step is waiting on. Do not make a separate table for dependencies or a critical path. Take the steps from the user's own process guide and the project's documents, not from memory.
- **A Gantt chart** of the schedule: in the conversation, `project_status` with `view` `schedule` draws it. As a file to hand on, one call makes it: `update_excel` (a workbook such as `<Project>_Gantt.xlsx`, never the tracker) or `write_pptx`, with a `chart` whose `type` is `gantt`, `labels` the steps' names, and `start` and `end` their dates from the `Schedule` table. Excel or PowerPoint then draws the chart itself and the user can restyle it. Never write a script or run a command to draw one.
- Write column headers and fixed values (such as the ones in `Action Owner`) exactly as the record already writes them.
- If the tool says no row or several rows matched, it lists what the column holds. Correct the change from that list; do not guess.
- **A note for next time** is a new row in the table `Notes for Eustace` (column `Note`, one short line): a decision and its reason, who really owns a step, how someone wants to be reached, a trap to avoid. Propose one when it will matter in a later session or the user says to remember something about the project. Do not repeat what the other tables already hold. Notes about the user rather than the project are theirs to keep with `/remember me:`.
- **Leave Eustace's own tables alone.** Never add or change a row of `Eustace Log` or `Ignored Files`. The log records which files and rows a conversation changed, so do not write timeline entries about your own edits: `Timeline & History` is for what happened in the project.
- **Rows are never deleted.** Close an action instead. If a row has to go, the user deletes it in Excel and the next `update_project` drops it from the record.
- **Read the result.** It says what was taken from the tracker because the user had changed it by hand, and names every cell where both the record and the tracker had changed and which one was kept. Tell the user both in plain words. If it has a line that starts with `Check the layout`, tell the user what it says and do not try to repair the layout yourself.
- If the tool says the workbook is open in Excel, ask the user to close it, then try again. Nothing was written.
- A portfolio workbook, or any workbook that is not a project's tracker, is still changed with `insert_tracker_row` and `update_tracker_row`. Never use `update_excel` with `append_rows` on a sheet that has a footer under its table.

## Before wrapping up

- Log anything from this session that is not yet in the record with `update_project`, so the next session starts with nothing lost.
- When root `.msg` emails have been logged, offer to move them into `03_Originals_and_Archive\` so the project root stays clean.
- If the session turned up something a later session should know and no table holds it, propose it as a note.
- If the user writes a weekly status report, point out completed milestones that are good candidates for it.
