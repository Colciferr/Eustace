# Eustace: an AI project assistant for Windows
Eustace helps project managers and office staff keep projects moving. It tracks what's due and who owes what, updates Excel trackers, reads the emails you save, and drafts Word documents, PowerPoint slides, and Outlook replies. Everything it works on stays in ordinary files on your PC, and it asks before it changes anything.

It installs without administrator rights and works with any OpenAI-compatible AI service.

*EUSTACE stands for Electronic Utility for Scripting, Tasks, and Automated Command Execution.*

![Eustace's Home screen, showing what is due today and the project board](https://raw.githubusercontent.com/Colciferr/eustace/main/docs/images/home.png)

![Eustace updating a project tracker, with the changed cells highlighted in the preview](https://raw.githubusercontent.com/Colciferr/eustace/main/docs/images/tracker-update.png)

![Eustace's People screen, showing everyone your projects involve grouped by office, with one person's details open](https://raw.githubusercontent.com/Colciferr/eustace/main/docs/images/people.png)

![Eustace's Connections screen, a map of what your project documents say, with a schedule clash between two projects picked out](https://raw.githubusercontent.com/Colciferr/eustace/main/docs/images/connections.png)

## What Eustace Can Do
* **Projects:** See what's overdue, due soon, or waiting on someone else across all your projects.
* **Office documents and PDFs:** Read PDFs, and read, create, and edit Word, Excel, and PowerPoint files. Eustace can update a tracker in place, fill in a Word template without losing its formatting, build a slide deck, and draw charts.
* **Classic Outlook:** Check your inbox list and calendars (shared ones too), open drafts for you to review and send, and set up categories and mail rules. Eustace **can't send email** or read the body of an email straight from Outlook.
* **Saved emails:** Drag emails out of Outlook into a folder, and Eustace can read them, search them, or turn them into PDFs.
* **Files and folders:** Find, read, create, and edit files in your working folder.
* **PowerShell, clipboard, and web:** Run commands, use the clipboard, and search the web, asking first.

**A few things to try:**
```text
/today
Mark row 4 complete in status.xlsx
Summarize the emails in this folder and list who owes what
Fill in leave_template.docx for next week
/briefing from notes.docx, five slides
```

## Managing Projects
Your projects live in plain files on your disk, not in a separate database. Each one is a folder with a `PROJECT.md` record that both you and Eustace can read and edit.

**To get started:** type `/project folder <path>` to tell Eustace where you keep your project folders. If a project has an Excel tracker but no record yet, open its folder and type `/project setup`.

| Type | To |
| --- | --- |
| `/today` | See what's overdue, due in the next 7 days, or waiting too long on someone else, plus today's meetings if Outlook is open |
| `/projects` | See every project on one board, with its status and next date |
| `/project <name>` | Open one project: its actions, schedule, notes, and unfiled documents |
| `/file` | File the loose documents in a project folder |
| `/inbox` | Match your newest emails to the projects they belong to, by subject line |
| `/remember <note>` | Save a fact for future conversations (`/notes` lists them) |
| `/connections` | Find schedule clashes, tight dates, and numbers that don't match across your documents |

`/today` and `/projects` don't use the AI service, so they cost nothing to run.

---

## Installation
**You'll need:**
* A Windows PC (no administrator rights required)
* The API address and API key for your AI service (Eustace asks for both the first time it starts)

**To install:**
1. Open [`install-block.ps1`](https://github.com/Colciferr/eustace/blob/main/install-block.ps1) and press the **Copy raw file** button.
2. Open PowerShell, paste, and press **Enter**.
3. When Eustace starts, paste your API address and API key.

After that, start **Eustace** from your Desktop or Start menu, or type `eustace` in a new PowerShell window.

The installer gets Python if you don't have it and puts everything in your own user folder. If a step fails, it says why in plain words. Pasting it again is always safe.

Other ways to install are in the [setup and IT guide](https://github.com/Colciferr/eustace/blob/main/docs/IT-GUIDE.md).

---

## Using Eustace
Eustace opens in its own window, using Microsoft Edge. If Edge isn't available, it runs in the terminal instead. You can choose the terminal yourself with `eustace --terminal`.

* **Change direction:** Type and press **Enter** while Eustace is working to add to your request. Press **Esc** to stop it.
* **Side panel:** Press **Ctrl+B** to show or hide the plan, Eustace's notes, the files it used, and your `/todo` list.
* **Preview:** Press **Ctrl+P** to see the workbook, slide, or document Eustace is working on, with its changes highlighted.
* **Work in another folder:** Type `/cd <folder>`.
* **Earlier conversations:** Type `/resume` to pick one back up, or `/save` to keep one for good.
* **Learn more:** `/tips` shows examples, and `/help` lists every command and key.

## Approvals and Undo
Eustace shows you each file change, command, and Outlook action and asks first. It also asks before reading outside your working folder.

* **Always allow:** Choose **"Yes, and always allow"** to stop being asked about something. `/permissions` shows what you've allowed and lets you take it back.
* **Auto mode:** Press **Shift+Tab** or type `/auto` to let Eustace read and write files without asking. Outlook actions, web searches, and most PowerShell commands still ask. Auto mode is off every time Eustace starts.
* **Undo:** Type `/undo` to put back the files Eustace changed in your last request. `/undo list` goes further back, up to 7 days. It doesn't cover changes made by PowerShell or in Outlook.
* **Off limits:** Eustace won't open password and key files or Windows system folders, and it blocks files that look like medical records.

What you ask, and the files Eustace reads to answer, go to the AI service you connected. Use one you trust with that information.

## Skills
Skills teach Eustace how to do a particular job your way. It comes with `/summarize`, `/memo`, `/briefing`, `/draft-email`, and `/project-management`.

* **Make your own:** After Eustace finishes a task, type `/skillify` to save how it was done for next time.
* **Add others:** Eustace supports [Agent Skills](https://agentskills.io). Put each skill's folder in `~/.eustace/skills/`, then type `/skills` to load it.
* **Set up a folder:** Type `/init` to write down how a folder works, so Eustace knows every time you start there.

## Updating and Getting Help
* **Update:** Type `/update`. Eustace checks for new versions once a day and tells you when there is one.
* **Fix a problem:** Open **Fix Eustace** from the Start menu, or run `eustace --fix`. It checks your install, repairs what it can, and makes a report with your personal details removed.
* **Report a bug:** [Open an issue](https://github.com/Colciferr/eustace/issues).
* **Uninstall:** Run `eustace --uninstall`. Your settings and saved conversations stay in `~/.eustace`.

For scripting, security details, and administrator settings, see the [setup and IT guide](https://github.com/Colciferr/eustace/blob/main/docs/IT-GUIDE.md).
