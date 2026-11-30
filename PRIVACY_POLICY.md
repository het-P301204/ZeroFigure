# ZeroFigure Privacy Policy

*Effective 1 December 2026 · Applies to ZeroFigure 1.1 and later on Windows, macOS and Linux*

ZeroFigure was built by Het for one reason: so that private documents never have to be uploaded anywhere to be
compressed, protected or edited. This policy explains, in plain language, what that means in practice.

## The short version

- **Your documents never leave your computer.** Every operation runs locally.
- **ZeroFigure collects nothing.** There is no telemetry, analytics, crash reporting, advertising or tracking.
- **No account is needed** and none exists. There is nothing to sign in to.
- **No network access is used to process documents.** The processes that read your PDFs have network
  access disabled.

## What ZeroFigure does with your documents

When you open, compress, convert, protect, redact, sign or otherwise process a document, ZeroFigure reads it from
your disk, processes it in memory and in a private temporary folder on your computer, and writes the result to the
location you choose (by default, the folder of the original). Originals are never modified. Temporary files are
deleted when each operation finishes, and any left behind by a crash are removed the next time ZeroFigure starts.

## What ZeroFigure stores on your computer

All of the following stays on your computer and is never transmitted:

| Item | Purpose | Where | How to remove |
|---|---|---|---|
| Settings | Your preferences (theme, defaults, folders) | `%LOCALAPPDATA%\ZeroFigure` (Windows), `~/Library/Application Support/ZeroFigure` (macOS), `~/.local/share/ZeroFigure` (Linux), or the `data` folder of the portable edition | Settings → Reset, or delete the folder |
| Processing history (optional) | Dashboard statistics and the History screen: tool used, file names (or full paths if enabled), sizes, durations, status | same folder, `zerofigure.db` | History → Clear history, or switch history off in Settings |
| Logs | Technical errors for troubleshooting. Passwords and file paths are removed from log lines | same folder, `logs` | delete the `logs` folder |
| Temporary files | Working copies during an operation | same folder, `temp` (or the folder you chose) | removed automatically |

ZeroFigure never stores the **contents** of your documents, and never stores **passwords** anywhere. Document
passwords you type are kept in memory only for the current session and can be cleared in Settings → Privacy.
Certificate passwords for signing are not remembered.

## Network connections

ZeroFigure does not connect to the internet on its own. The only time anything leaves your computer is when **you**
click a link that opens your web browser (for example to the project page or to download an OCR language pack).
ZeroFigure does not check for updates automatically.

## Third parties

ZeroFigure does not share any information with anyone, because it does not collect any. Optional tools you install
yourself (LibreOffice for Office conversion, veraPDF for PDF/A validation) are run locally on your computer and are
covered by their own terms.

## For organisations

Because nothing is collected or transmitted, ZeroFigure does not act as a data processor for your organisation's
documents. Administrators can deploy the portable edition to keep all application data in one folder, and can
switch processing history off or disable full-path storage. See SECURITY.md for the security model.

## Children

ZeroFigure does not collect personal information from anyone, including children.

## Changes to this policy

If this policy changes, the new version ships with the application and is published in the project repository,
with the effective date updated above.

## Contact

Questions about privacy: open an issue at https://github.com/het-P301204/ZeroFigure/issues.
