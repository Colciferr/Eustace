# Eustace Setup and IT Guide
The details behind the [README](https://github.com/Colciferr/eustace/blob/main/README.md), for IT staff, administrators, and anyone who wants to script Eustace or see how it protects a PC.

## Install Files on Each Release
Every [GitHub Release](https://github.com/Colciferr/eustace/releases/latest) carries two files. Neither needs administrator rights.

* **`Install-Eustace.cmd`:** Download it and double-click it. It runs the install block below, so it works on PCs that block `.msi` installers. The newest one is always at [`releases/latest/download/Install-Eustace.cmd`](https://github.com/Colciferr/eustace/releases/latest/download/Install-Eustace.cmd).
* **`Eustace-<version>.msi`:** A standard Windows installer for the current user. It brings its own Python and adds Desktop and Start menu shortcuts. The `.sha256` file beside it holds its checksum.

The files are not code-signed yet, so Windows may show a warning before it runs them.

The first time Eustace starts, it asks which AI service to use from a list, then asks for that service's API key. Ollama and LM Studio on the same PC need no key.

## What the Install Block Does
* Finds Python 3.11 or later. If there is none, it unpacks python.org's signed Python into the user folder (no installer, no administrator rights), and tries `winget` if that doesn't work.
* Installs `pipx`, so Eustace and its libraries stay in their own folder.
* Downloads Eustace from [PyPI](https://pypi.org/project/eustace/) and sets up the `eustace` command to start through Python, because some PCs block unsigned `.exe` launchers.

If a step fails, the details go to `~/.eustace/install.log` and the clipboard. `eustace --handover` prints the same block to pass on to someone else.

## Other Ways to Install
**With Python 3.11 or later already installed:**
```powershell
py -m pip install --user pipx
py -m pipx install eustace
py -m pipx ensurepath
```
Then open a new PowerShell window and type `eustace`. If the PC blocks it, run this once to start Eustace through Python instead:
```powershell
& "$(py -m pipx environment --value PIPX_LOCAL_VENVS)\eustace\Scripts\python.exe" -P -m eustace --fix-start
```

**From a copy of the repository** ([GitHub](https://github.com/Colciferr/eustace) or [GitLab](https://gitlab.com/Colciferr/eustace)), from inside its folder:
```powershell
py -m pip install --user .
py -P -m eustace
```

**With every dependency checked against a hash:** [`requirements-locked.txt`](https://github.com/Colciferr/eustace/blob/main/requirements-locked.txt) pins each one with SHA-256.
```powershell
py -m pip install --require-hashes --only-binary :all: -r requirements-locked.txt
py -m pip install --no-deps .
```

On a slow network, run `$env:PIP_DEFAULT_TIMEOUT=180` first.

## Where Things Are Kept
Everything is in `~/.eustace` in the user's own folder: settings (`config.json`), the API address and key (`.env`), saved conversations, skills, and the audit log.

* The API key is encrypted with Windows DPAPI, so it only works for that Windows account on that PC.
* If the API address changes to a different host, Eustace shows both addresses and asks before it sends the key to the new one.
* Requests go to the AI service at that address. Eustace also contacts PyPI once a day to look for updates (`/update off` stops this), and searches the web when a search is approved.

## The Eustace Window
The window is a page in Microsoft Edge, served from the PC to itself. It listens only on `127.0.0.1`, uses a new secret key each run, and loads nothing from the internet.

In `~/.eustace/config.json`, `"view": "textual"` always uses the terminal and `"view": "window"` always uses the window. For a plain typed prompt, set `$env:EUSTACE_PLAIN=1` before starting.

## What Always Asks, Even in Auto Mode
* **PowerShell commands,** except plain look-ups inside the working folder, such as `Get-ChildItem` and `Get-Content`.
* **Anything on the built-in deny-list,** including deleting, registry changes, accounts, downloads, software installs, encoded or inline code, elevation, services, scheduled tasks, and scripts Eustace wrote. Add your own patterns under `"shell_deny"` in `config.json`. The built-in list can't be shortened.
* **Changes to files that instruct Eustace or run automatically:** `AGENT.md`, `AGENTS.md`, `system_prompt.md`, `.git`, `.github`, `.agents`, and `.eustace`.
* **Outlook actions, the clipboard, opening files, and web searches.**

**Text from other people:** Once an email, web result, clipboard text, file from outside the working folder, or the output of an approved command that is not a plain look-up enters a conversation, every PowerShell command asks for the rest of that conversation. This overrides auto mode and saved allow rules, and it guards against instructions hidden in a document. `/new` starts a clean conversation.

**The projects folder:** While a user works inside the folder they named as their projects folder, Eustace saves documents there (Word, Excel, PowerPoint, PDF, text, CSV), reads files there, and runs plain look-ups without asking, in either mode. Everything in the list above still asks, and so do a formula in a workbook or CSV, a note Eustace keeps for later conversations, and several files saved at once. The switch in Settings, `"projects_ask": true` in `config.json`, or `DisableAutoMode` turns this off; it is also off as Administrator and with `-p`. A folder that is a whole drive, the user folder, on a network drive, or in a place Windows or programs run from never qualifies.

## What Is Never Allowed
* Windows system, startup, and Python code folders
* Passwords, keys, and other credential files, including `.env` files, SSH and cloud keys, browser data, and Outlook `.pst` and `.ost` files
* Symbolic links, junctions, and network device paths that lead around these rules
* Files and text that match patterns for protected health information

If Eustace is started as an administrator, it shows a warning and turns auto mode off.

## Administrator Policy
Set these under `HKEY_LOCAL_MACHINE\SOFTWARE\Policies\Eustace`, by hand or through Group Policy:

| Value | Type | Effect |
| --- | --- | --- |
| `AllowedHosts` | `REG_SZ` or `REG_MULTI_SZ` | The only AI service hosts Eustace may use, including their subdomains |
| `DisableAutoMode` | `REG_DWORD` 1 | Turns off auto mode and unasked work in the projects folder |
| `DisableShell` | `REG_DWORD` 1 | Turns off PowerShell commands |
| `DisableHeadless` | `REG_DWORD` 1 | Turns off `eustace -p` |
| `DisableDevMode` | `REG_DWORD` 1 | Turns off `--devmode` |
| `AllowNetworkInstructions` | `REG_DWORD` 1 | Lets Eustace load instruction files and skills from network drives |

`--devmode` uses Google's public Gemini API, for testing only. It keeps its own settings in `~/.eustace-dev` and won't start on a domain-joined PC.

## Scripting
`eustace -p` carries out one request without opening a window, for scripts and Task Scheduler:
```powershell
eustace -p "Summarize notes.docx in five bullets"
Get-Content log.txt | eustace -p "Pull out the action items"
```
* The answer goes to standard output and everything else to standard error. `/resume` can pick the conversation up later.
* Nobody is there to approve anything, so actions that need approval are refused. `--allow outlook,web,clipboard,open` lets through the kinds you name.
* `--auto` also needs `"headless_auto": true` in `config.json`.

## Updating
* `eustace --update` installs the newest release from PyPI, and `eustace --update 3.12.0` installs a specific one.
* `eustace --update main` installs the newest code from the repository.
* `"update_min_days"` in `config.json` waits until a release has been out that many days. `eustace --update latest` ignores the wait.

## Support
* `eustace --fix` checks and repairs an install. If `eustace` won't start, run `~\.eustace\fix` in PowerShell.
* `eustace --support` writes one file to send to whoever supports the install. The API key and the user's name are left out, and nothing is sent automatically.
