# Security

ZeroFigure is designed for people and organisations who cannot risk sending documents to a cloud service. This
page explains the security model and how to report a problem.

## Security model

| Threat | How ZeroFigure handles it |
|---|---|
| Documents leaving the computer | All processing is local. No uploads, no telemetry, no update checks. |
| A malicious or malformed PDF | Every document is parsed in a separate worker process with network access disabled (connections, DNS lookups and datagrams are refused), a time limit and, on Windows, a memory limit (Job Object). A crash only stops that worker; the app reports it and starts a fresh one. PDF JavaScript is never executed; attachments are never opened; links are never followed. |
| Overwriting or corrupting originals | Inputs are never written to. Results are written to a temporary file next to the destination, re-opened and verified, then moved into place with a rename that fails instead of replacing an existing file, so two jobs finishing at once cannot overwrite each other. |
| Leaking passwords | Passwords are kept in memory only and forgotten when a task finishes (failed tasks keep them for Retry). They are never written to settings, history or logs. A copied generated password is excluded from Windows clipboard history and cloud clipboard and cleared after 60 seconds. |
| Leaking names and folders | Log lines drop passwords, file names and folders. Error messages shown in the app and stored in the history contain only file names. Deleted history entries are overwritten in the database file, not just unlinked. |
| Leftover copies of documents | Each operation uses its own temporary folder, removed when it ends. If a worker is stopped (timeout, forced cancel) or crashes, the app immediately removes that task's temporary folder and half-written output. A custom temporary folder always gets a dedicated sub-folder, so clean-up never touches your own files. (Deleting files on SSDs is not forensic erasure.) |
| File-name tricks inside PDFs | Names taken from documents (bookmarks, attachments) are sanitised (direction-override and zero-width characters, Windows device names such as `CON` or `COM1`) and confined to the folder you chose. |
| Planted programs | Helper programs (Tesseract OCR, optional LibreOffice and veraPDF) are only accepted from install locations (Program Files, your own Programs folder, Homebrew, /Applications), never from the document's folder, the drive root or other shared writable folders. The app and its workers run from their own data folder with the current-directory program search disabled. Programs are started with argument lists, never through a shell, with time limits. |
| Office documents that phone home | LibreOffice runs with a fresh profile per conversion: macros disabled, untrusted linked content blocked and all internet traffic sent to a dead local proxy. Web formats (HTML, XML) are not accepted. On a timeout the whole LibreOffice process tree is stopped. |
| Hidden content | Metadata Cleaner shows and removes author data, XMP, thumbnails, comments, hidden layers, attachments, JavaScript and external actions. Redaction removes the underlying content, not just covers it, also scrubs hidden copies (attachments, alt and actual text, scripts, form values, per-page XMP, bookmarks) and rewrites the file so earlier revisions are not kept. The result is re-scanned and refused if the redacted text is still anywhere in the file. |
| Another account on the same PC | The single-instance channel uses a pipe name containing a random secret stored in your own profile, so another user cannot intercept the files you open. |
| Malformed images in the app window | Thumbnails are decoded only with the small, mature image decoders (PNG, JPEG, BMP, GIF), chosen by extension and size-capped; everything else is processed in workers. |

The automated test suite includes security tests (path traversal, password leakage, network blocking inside
workers, crash and timeout recovery and clean-up, planted programs, fuzzing every tool with malformed PDFs,
hidden-copy redaction, log and history leaks). Static analysis (Bandit) and a dependency vulnerability audit
(pip-audit) are run before each release. See `TEST_RESULTS.md`.

## Verifying downloads

Each release lists SHA-256 checksums in `SHA256SUMS.txt`. On Windows:

```powershell
Get-FileHash .\ZeroFigure_Setup.exe -Algorithm SHA256
```

On macOS: `shasum -a 256 ZeroFigure.dmg`. The binaries are not code-signed yet, so Windows SmartScreen and macOS
Gatekeeper will ask for confirmation the first time.

## Supported versions

Security fixes are made for the latest release.

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting on the repository (Security → Report a vulnerability) at
https://github.com/het-P301204/ZeroFigure. If that is unavailable, open an issue without exploit details and ask
for a private channel. Please do not include real confidential documents in reports; a synthetic PDF that
reproduces the problem is ideal.
