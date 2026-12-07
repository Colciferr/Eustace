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

Record project facts you learn (POCs, sites, contract details) in the tracker, so they are asked only once.

A user who wants their office's specifics built in can keep their own skill named `project-management` in `~\.eustace\skills\project-management\`, with their guides in a `references\` folder beside it. Theirs is used in place of this one.

## Standard folder layout

Inside an organized project folder:

- `<ProjectName>_Project_Tracker.xlsx`: the user's record of the project.
- `_project.md`, when the folder has one: Eustace's own plain-text record of the same project. Read it first. Do not create one by hand or change its layout.
- `01_Key_Docs_and_Designs\`: contracts, agreements, PWS, designs, briefing slides, screenshots, AI digests.
- `02_Email_Traffic_PDFs\`: PDFs of email threads (`YYYY-MM-DD HHMM - Subject.pdf`). Made only when the user asks for one.
- `03_Originals_and_Archive\`: original `.msg` files, scratch notes, and superseded documents.
- Loose files in the project root: recent, unprocessed traffic or quick notes that may not be in the tracker yet.

If the user's folders are laid out differently, follow what is there and ask before reorganizing. If a project has no tracker yet, ask before making one.

## Picking up or reviewing a project (start here)

1. **Read the project's record first, and only what you need.** Read `_project.md` when the folder has one. Then read the `Overview` and `Action Tracker` tabs of the tracker (`read_file` with `sheet`). Read `Timeline & History` or `Specs & Contacts` only when the question needs history, specs, or a POC.
2. **Check loose root files.** List the project folder and read any loose `.txt` notes or `.msg` emails in the project root.
3. **Leave Outlook alone unless asked.** Search Outlook only when the user asks whether anything new has come in on the project ("anything new on this?", "check my email for this"). Then search the inbox and Sent Items with `list_inbox` by project keywords, flag any thread that is newer than the tracker, and offer to open it with `open_email` or have the user drag it into the project folder as a `.msg`.
4. **Inspect subfolders selectively.** List `01_Key_Docs_and_Designs\` and `02_Email_Traffic_PDFs\` by filename first, and read only what the current blocker or decision needs. Pictures and screenshots can't be seen: say so, and ask the user what the picture shows when it matters.
5. **Give a crisp handoff brief:**
   - **Snapshot:** goal, current fork or decision point, and critical blockers.
   - **Your plate versus waiting on others:** clear next steps with specific POCs and suspenses.
   - **Catches:** loose notes, unlogged traffic, or stale records you found.

## The tracker

A project tracker has four tabs. Each has a marking banner in row 1 (for example CUI) when the workbook is marked, a row of column headers, the data rows, one blank spacer row, and a merged marking footer at the bottom.

1. **`Overview`**: executive status, fork or decision summary, `Latest Update (<Date>)`, blockers, completed milestones, saved reference documents.
2. **`Action Tracker`**: Action ID, `Ball In Whose Court?`, Category, Task, Priority, Specific POC, Target/Suspense, Status, Details & Exact Next Step, Source. `Ball In Whose Court?` uses a fixed set of values, such as `MY ACTION (<PM name>)`, `WAITING ON INTERNAL`, `WAITING ON EXTERNAL`, `BLOCKED`, and `CLOSED`. Read the values the sheet already uses and write them exactly as they appear there.
3. **`Timeline & History`**: chronological log (Date, Milestone / Event, Key Parties, Details / Impact, Source).
4. **`Specs & Contacts`**: Section A (site, technical, and contracting or governance facts) and Section B (POCs with organization, email or phone, and role or notes).

If the user's tracker has different tabs or headers, use the names in the workbook, not the names here.

## The drop zone

- **The user works in the trackers:** each project's tracker, and the portfolio workbook if there is one.
- **The project root is the user's drop zone.** New `.msg` emails, PDFs, drafts, and scratch notes get dropped there for you to read, log, and file.
- **Everything else in the folder is your workspace,** arranged so a later session can find context quickly.

Processing a drop zone:

1. **Read and log.** Read every newly dropped file, then update the project tracker, and the portfolio workbook if there is one, with the two tracker tools below.
2. **Write an AI digest for long documents.** For a long PDF or document, save `<name>_AI_Digest.md` in `01_Key_Docs_and_Designs\` so a later session can get the substance in one read.
   - If a security block (such as the PHI block) kept part of a document from being read, the digest covers only the parts that were read. Never restate, paraphrase, or reconstruct blocked content. State at the top of the digest which pages or sections were left out and why, so the user knows to read those in the original.
3. **File everything out of the root.**
   - Move `.msg` files, scratch `.txt` notes, and superseded drafts into `03_Originals_and_Archive\`. Do not convert emails to PDF unless the user asks for a PDF.
   - Move contracts, agreements, PWS, designs, and schematics into `01_Key_Docs_and_Designs\`.
   - End state: only the tracker, and `_project.md` when the folder has one, remain in the project root.

## Changing a tracker

Use the two tracker tools. They find the table by its column headers and a row by what is in it, so never work out or pass row numbers, and never unmerge, re-merge, or reformat anything yourself.

- **New row** (a `Timeline & History` entry, a new Action ID, a new POC, a new `Overview` field): `insert_tracker_row`.
  - `rows` is a list of objects that map a column header, as written in the sheet, to its value. Put several rows in one call.
  - On `Timeline & History` the tool keeps the rows in date order by itself. Everywhere else the row goes at the end of its table. It always lands above the spacer row and the marking footer, formatted like the row beside it.
  - Write a date the way the column already writes its dates.
- **Change to an existing row** (close an action, move a suspense, update `Latest Update`, correct a POC): `update_tracker_row`.
  - Each update has `find` (what identifies the row, such as `{"Action ID": "A-07"}`, `{"Field": "Blockers"}`, or `{"Name": "Ms. Example"}`) and `set` (header and new value for each cell to change). Put several updates in one call.
  - To rename a field that carries a date, find it by its current text and set the new text: `find {"Field": "Latest Update (2026-01-05)"}`, `set {"Field": "Latest Update (2026-01-12)", "Value": "..."}`.
  - If the tool says no row or several rows matched, it lists what the column holds. Correct `find` from that list; do not guess.
- **Never use `update_excel` with `append_rows` on a tracker.** It adds rows below the marking footer. Use `update_excel` with `cell_updates` only for a cell that is not in any table (a title, a note), and only after reading that sheet with `read_file` and `sheet`, which shows real row numbers (`R12:`).
- **Trust the tool's result.** Both tools check the whole workbook before saving and report the exact rows written, so do not read the file back to verify. If the result has a line that starts with `Check the layout`, tell the user what it says and do not try to repair the layout yourself.
- If a tool says the workbook is open in Excel, ask the user to close it, then try again.

## Before wrapping up

- Bring the active project's tracker up to date, so the next session starts with nothing lost.
- When root `.msg` emails have been logged into the tracker, offer to move them into `03_Originals_and_Archive\` so the project root stays clean.
- If the user writes a weekly activity report, point out completed milestones that are good candidates for it.
