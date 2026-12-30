# Security Policy

## Reporting a Vulnerability

Please report security problems privately. Do not open a public issue for them.

1. Open the [Security tab](https://github.com/Colciferr/Eustace/security) of this repository.
2. Choose **Report a vulnerability**.
3. Describe the problem, the steps that reproduce it, and the Eustace version (`eustace --version`).

The report is visible only to the maintainer. Expect a first reply within a week. Once a fix is released, the report is published as a security advisory, with credit to the reporter unless they ask otherwise.

Leave API keys, email content, and other private data out of the report. If a support file helps (`eustace --support`), read it before you attach it.

## Supported Versions

Security fixes go into the latest release only. Update with `eustace --update` before you report a problem, to check that it is still present.

| Version | Supported |
| --- | --- |
| Latest release | Yes |
| Older releases | No |

## What Eustace Can Access

Eustace runs on your Windows account, with your permissions and no more. It needs no administrator rights.

* **Shell commands:** Eustace runs PowerShell commands. A command runs only after you approve it, unless you saved a rule that allows it.
* **Files and folders:** Eustace reads and changes files in the folders you allow: the working folder and your projects folder. It asks before it reads anywhere else, and before each change unless auto mode is on. `/undo` puts back the files it changed.
* **Office files:** Eustace reads and writes Excel, Word, and PowerPoint files, and reads PDF files.
* **Outlook:** Eustace works with the classic Outlook installed on the PC: the inbox list, calendars, categories, mail rules, and drafts. It saves emails as files in a project's folder and reads those files. Each Outlook action asks first. Eustace never sends an email.
* **The AI service:** What you type, and what Eustace reads to answer you, is sent to the AI service you chose, and to no one else. Eustace also checks PyPI and GitHub for new versions.
* **Your API key:** The key is kept on the PC, encrypted for your Windows account where Windows allows it.

Eustace keeps a log of the actions it takes in `~/.eustace`. The [Setup and IT Guide](docs/IT-GUIDE.md) describes what always asks for approval, what is never allowed, and the policy settings an administrator can apply.

## What Counts as a Vulnerability

Examples of problems worth a private report:

* A command, file change, or Outlook action that runs without the approval it should have asked for.
* Text in an email, document, or web page that makes Eustace act against the user's instructions and gets past the approval prompts.
* Reading or writing outside the folders Eustace is allowed in.
* The API key or private data exposed in a log, a support file, or an error message.
* A problem in the installer or the updater that could run code the user did not choose to install.

Ordinary bugs belong in a regular [issue](https://github.com/Colciferr/Eustace/issues/new/choose).
