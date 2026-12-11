# Electronic Utility for Scripting, Tasks, and Automated Command Execution (EUSTACE)
My AI harness with built-in tools for local files, PowerShell, Microsoft Office (Word, Excel, PowerPoint), PDF and Classic Outlook.

## Prerequisites
* **Windows Workstation** (No administrator rights required)
* **Python 3.11 or later** (check with `py --version`; if it's missing, the install block below gets it for you)
* **An API Key and API address** (Eustace will prompt you for both)

---

## Installation

### 1. Install Eustace
1. Open [`install-block.ps1`](https://github.com/Colciferr/eustace/blob/main/install-block.ps1) and copy all of it, from `& {` to the last `}` (the **Copy raw file** button does this).
2. Open PowerShell, paste it, and press Enter.

If someone you know already has Eustace, they can send you the same block: `eustace --handover` prints it and puts it on their clipboard.

**What this does:**
* Finds Python 3.11 or later. If there is none, it unpacks python.org's signed Python into your user folder (no installer, no administrator rights), and tries `winget` if that doesn't work.
* Installs `pipx`, which keeps Eustace and everything it needs in its own folder.
* Downloads Eustace from [PyPI](https://pypi.org/project/eustace/), registers the `eustace` command for your user account, and starts Eustace.

Each step says how long it has been running and stops after a limit. If a step fails, the block says why in plain words and writes what happened to `~/.eustace/install.log`, which it also puts on your clipboard. Pasting the block again is safe: it updates an Eustace that works and reinstalls one that doesn't.

---

### 2. Launch & Enter Your API Address and Key
1. The install block starts Eustace when it finishes. After that, open a **new** PowerShell terminal (so your updated `PATH` loads), navigate to any folder you want to work in, and run:
   ```powershell
   eustace
   ```
2. On your first run, Eustace will prompt you to paste your **API address** and **API Key**. It saves both to `~/.eustace/.env` (as `EUSTACE_API_URL` and `STARK_API_KEY`).
3. To use a different OpenAI-compatible service, change `EUSTACE_API_URL` in that file.

---

### Other ways to install
**By hand, with Python already installed:**
```powershell
py -m pip install --user pipx; py -m pipx install eustace; py -m pipx ensurepath
```
If `py` isn't recognized, use `python` in its place. If a download times out, run `$env:PIP_DEFAULT_TIMEOUT=180` and then the same line again. Finished downloads are kept, so each run gets further.

**From a copy of the repository:** use this if your PC can't reach PyPI. Download the repository, then run its installer, which also gets Python when it's missing.

**Download, Option A - Using Git:** (use http to bypass signing in)
```powershell
git clone https://github.com/Colciferr/eustace
```
or
```powershell
git clone https://gitlab.com/Colciferr/eustace
```

**Download, Option B - ZIP:** click the green **Code** button on GitHub, select **Download ZIP**, and extract it (e.g., to `Documents\eustace`).

**Then run the installer** from inside that folder:
```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

---

## Using the Screen
Eustace opens in a full-screen view. Adding `"view": "classic"` to `~/.eustace/config.json` brings back the one it had before 2.24.

* **Scrolling:** the mouse wheel moves the conversation three lines at a time. **Ctrl+Up/Down** moves one line, **PgUp/PgDn** a page, and **Ctrl+Home/End** jumps to the oldest or newest line. While Eustace is working, plain Up/Down and Home/End do the same.
* **Choosing:** when Eustace asks a question, use Up/Down and Enter, or click a choice once to highlight it and again to confirm it.
* **Copying text:** `/copy` puts Eustace's last reply on the clipboard, and `/copy all` the whole conversation. With the mouse on, the classic Windows console can't select text by dragging while Eustace is open; in Windows Terminal, hold **Shift** while dragging.
* **Turning the mouse off:** add `"mouse": false` to `~/.eustace/config.json`. Dragging to select works again, and the wheel and clicks stop.
* `/help` lists every command and key.

## What Eustace Can Do
* **Files and folders:** read, search, create, and edit files in the folder you start it in.
* **Office documents:** read and write Word, Excel, and PowerPoint files, and read PDFs.
* **Outlook:** list mail folders, read calendars (shared ones too), open drafts for you to send, and set up categories and mail rules. It can't send email or read an email straight from Outlook.
* **Reading emails:** drag an email out of Outlook into your working folder and Eustace can read it, search it, or turn a folder of them into PDFs.
* **PowerShell:** run commands for you, asking first.
* **Clipboard and web:** read or fill the clipboard, and search the web for public information.

## Agent Skills
Eustace supports [Agent Skills](https://agentskills.io): folders of instructions it loads only when a task needs them. Each skill is a folder with a `SKILL.md` file. That file starts with a `name` (lowercase letters, digits, and hyphens) and a `description` of when to use it.

* **Where to put skills:**
  * `~/.eustace/skills/<name>/` loads without asking.
  * `~/.agents/skills/<name>/` and `.agents/skills/<name>/` (in the folder you start Eustace in, or any folder above it up to the repo root) ask once before loading.

## Approvals, Auto Mode & Undo
By default, Eustace asks before it writes a file, runs a command, or reads outside the folder you started it in.

* **Auto mode:** press **Shift+Tab** in the input box, type `/auto`, or start with `eustace --auto`. The top bar shows `>> AUTO`. File reads (anywhere), file writes, and PowerShell commands then run without asking. Auto mode is off each time Eustace starts.
* **Still asks in auto mode:**
  * Shell commands on the deny-list: deleting, registry, accounts, downloads, scheduled tasks and services, remoting, security settings, encoded or dynamically built commands, other interpreters, script files, `git push`/`reset --hard`/`clean`, and any script Eustace itself wrote this session. The prompt says which pattern matched. Add your own patterns (regular expressions) under `"shell_deny"` in `~/.eustace/config.json`; the built-in list can't be shortened.
  * Writes to `AGENT.md`, `system_prompt.md`, `.git`, `.github`, and `.eustace` (these change Eustace's instructions or run automatically).
  * Outlook actions (including every category and rule change), the clipboard, opening files, web searches, and dev-mode data.
* **Never allowed in any mode:** system folders, secrets and credential files, PHI.
* **Running as Administrator:** if Eustace runs elevated, the banner and status line show a red `⚠ ADMIN` warning, auto mode is unavailable (`--auto`, Shift+Tab, and `/auto` are refused with a reason), and every approval prompt says the action gets admin rights. Approvals and allow rules still work. Start Eustace from a normal PowerShell window to use auto mode.
* **Undo:** `/undo` restores every file Eustace's file tools changed in the most recent request that wrote anything (and deletes files that request created), after one confirmation. When more than one request changed files, it lists them so you can pick how far back to go. Changes made by shell commands or in Outlook aren't covered. Checkpoints are kept for 7 days, up to 200 MB.

## Customization & Updating
* **Custom Persona:** You can edit `~/.eustace/system_prompt.md` at any time to customize Eustace's instructions or tone.
* **Updating:** Run `eustace --update` to install the newest release from PyPI. `eustace --update 2.4.0` installs a specific release, and `eustace --update main` installs the newest commit from GitHub (needs Git).
* **Uninstalling:** Run `eustace --uninstall`. Your `.eustace` folder (API key, config, saved sessions) is kept.

## AI Disclaimer
Codebase built with Claude Fable 5.1/2 and Gemini 4 Argon. Hardening and security audits mostly done by [Cloudflare](https://github.com/cloudflare/security-audit-skill).
