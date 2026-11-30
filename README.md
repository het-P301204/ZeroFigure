<div align="center">

<img src="assets/branding/zerofigure-256.png" width="112" alt="ZeroFigure logo">

# ZeroFigure

### Less Size. Same Substance.

**The private PDF workspace for documents that must never leave your computer.**<br>
Compress, convert, protect, redact and sign PDFs - completely offline. No uploads. No accounts. No limits.

[![Download](https://img.shields.io/github/v/release/het-P301204/ZeroFigure?label=download&color=16A063)](https://github.com/het-P301204/ZeroFigure/releases/latest)
![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4?logo=windows&logoColor=white)
![macOS](https://img.shields.io/badge/macOS-Apple%20silicon-111111?logo=apple&logoColor=white)
![Linux](https://img.shields.io/badge/Linux-Kali%20%7C%20Debian%20%7C%20Ubuntu-FCC624?logo=linux&logoColor=black)
![Offline](https://img.shields.io/badge/network-never-16A063)
![Telemetry](https://img.shields.io/badge/telemetry-none-16A063)
[![Licence](https://img.shields.io/badge/licence-AGPL--3.0-blue)](LICENSE)

<br>

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/dashboard-light.png">
  <img src="docs/screenshots/dashboard.png" width="920" alt="ZeroFigure dashboard">
</picture>

<sub><b>Made by Het ❤️</b></sub>

</div>

---

## Why I built ZeroFigure

Every time I needed to shrink a PDF to fit an upload limit, merge a few scans or put a password on a file,
the first results were websites that asked me to **upload the document to their server**. Contracts, ID
scans, bank statements, medical letters, offer letters. I never knew who could read those files, how long
they were kept, which country they ended up in, or whether they would be used for something else.

That felt wrong. A PDF tool does not need the internet to do its job.

So I built ZeroFigure: one app that does all of it **on your own computer**. It works with the Wi-Fi off, it
never uploads anything, it needs no account or subscription, and it has no file-size or daily limits. Every
result is checked before it is saved, so you can trust that the smaller file is still the same document.

- Het

---

## Built for organisations that handle sensitive documents

Law firms, HR and payroll teams, finance, healthcare, insurance, public sector, schools - anyone who is
**not allowed** (or simply not willing) to send client and employee documents to a third-party cloud.

| | |
|---|---|
| **Data never leaves the device** | Processing is 100% local. No uploads, no telemetry, no analytics, no update checks, no ads. Works on air-gapped machines. |
| **No third-party processor** | Because no document is sent anywhere, there is no external service to vet, contract or audit for those files. |
| **Hostile files are contained** | Every document is opened in an isolated worker process that cannot open network connections and has time (and on Windows, memory) limits. A crafted PDF can crash a worker, never the app. |
| **Originals are never touched** | Results are written next to the original by default (or wherever you choose), verified, then moved into place. Existing files are never overwritten. |
| **Genuine redaction** | Redacted text, images and vector art are *removed*, not covered - including hidden copies in attachments, alt text, scripts, form data and metadata. The output is re-scanned and refused if anything remains. |
| **No secrets on disk** | Passwords are never written to settings, history or logs. Logs strip file names and folders. Copied passwords stay out of Windows clipboard history and cloud sync, and are cleared after a minute. |
| **Easy to roll out** | Windows per-user installer (no administrator rights), portable ZIP and single-file EXE; macOS DMG; Linux .deb and a no-root tarball. Clean uninstall everywhere. |
| **Runs on old hardware** | Lite mode (switched on automatically below 6 GB of memory or on 2-core PCs) turns off animations, works on one document at a time and keeps memory low. Every tool and every check stays the same. |
| **Open source** | Every line can be inspected and audited (AGPL-3.0). |

> ZeroFigure helps you keep documents in your own hands. It does not by itself make an organisation
> compliant with any regulation; it removes one common risk: sending documents to someone else's server.

---

## What it does

<table>
<tr>
<td width="50%"><img src="docs/screenshots/compress-setup.png" alt="Compress PDF"></td>
<td width="50%"><img src="docs/screenshots/compress-result.png" alt="Verified compression result"></td>
</tr>
<tr>
<td><b>Compress</b> - strict lossless, visually lossless, balanced, maximum, custom or <i>target size</i>, with a live size estimate.</td>
<td><b>Verified results</b> - structure, page geometry, text, images, links and fonts are checked, plus a visual similarity score.</td>
</tr>
<tr>
<td><img src="docs/screenshots/redact.png" alt="Redact PDF"></td>
<td><img src="docs/screenshots/batch.png" alt="Batch compression"></td>
</tr>
<tr>
<td><b>Redact</b> - names, e-mails, phone, card, IBAN and ID numbers or drawn areas, permanently removed and verified.</td>
<td><b>Batch</b> - whole folders in parallel, with a result for every file.</td>
</tr>
<tr>
<td><img src="docs/screenshots/protect.png" alt="Protect PDF"></td>
<td><img src="docs/screenshots/inspector.png" alt="PDF Inspector"></td>
</tr>
<tr>
<td><b>Protect / Unlock</b> - AES-256 passwords and permissions, with a strong password generator.</td>
<td><b>Inspector</b> - see what makes a file big, what it contains and what it hides.</td>
</tr>
</table>

**All tools:** Compress · Batch compression · Merge · Split · Organise pages · Convert (images ⇄ PDF, PDF →
text/images, Office → PDF with LibreOffice) · OCR (searchable scans) · Watermark · Repair · Protect · Unlock ·
Redact · Metadata cleaner · Digital signatures (sign and verify) · Inspector · Compare · PDF/A · History.

**Save anywhere.** Results go next to the original file by default. Every tool has a *Save to* control:
keep the original folder, pick a folder, or choose a location and name every time (Settings sets the default).

**Lite mode for older PCs.** One switch in Settings → Performance makes ZeroFigure light enough for old
laptops: no animations, one document at a time, no background pre-loading, lighter previews. It turns on by
itself on PCs with less than 6 GB of memory or 2 processor threads.

<p align="center"><img src="docs/screenshots/settings-performance.png" width="820" alt="Lite mode setting"></p>

<details>
<summary><b>More screenshots</b> - installer, settings, about</summary>
<br>
<p align="center">
<img src="docs/screenshots/installer-welcome.png" width="560" alt="Installer">
<img src="docs/screenshots/installer-progress.png" width="560" alt="Installer progress">
</p>
<p align="center">
<img src="docs/screenshots/settings.png" width="880" alt="Settings">
<img src="docs/screenshots/about.png" width="880" alt="About">
</p>
</details>

---

## Download

Get the latest version from **[Releases](https://github.com/het-P301204/ZeroFigure/releases/latest)**.

| Platform | File | Notes |
|---|---|---|
| **Windows 10/11** (x64) | `ZeroFigure_Setup.exe` | Recommended. Animated installer, per-user, no admin rights. Optional desktop shortcut and right-click menu. Uninstall from Settings → Apps. |
| | `ZeroFigure_Portable.zip` | Unzip and run. Settings stay in a `data` folder next to the app; nothing is written elsewhere. |
| | `ZeroFigure.exe` | Single file, nothing to install. |
| **macOS 12+** (Apple silicon) | `ZeroFigure-<version>-macOS-arm64.dmg` | Open the DMG and drag ZeroFigure to Applications. For OCR, install Tesseract once with `brew install tesseract`. |
| **Linux** (x86_64) - Kali, Debian, Ubuntu, Mint | `zerofigure_<version>_amd64.deb` | `sudo apt install ./zerofigure_<version>_amd64.deb` - adds a menu entry and the `zerofigure` command; OCR via `sudo apt install tesseract-ocr`. Remove with `sudo apt remove zerofigure`. |
| **Linux** (any distribution, glibc 2.35+) | `ZeroFigure-<version>-linux-x86_64.tar.gz` | Extract, then `./install.sh` (per-user, no root) or run `ZeroFigure/ZeroFigure` directly. |

**System requirements.** 64-bit Windows 10/11, macOS 12+ on Apple silicon, or Linux x86_64 with glibc 2.35+.
Older PCs are supported through **Lite mode** (Settings → Performance), made for dual-core machines with
4 GB of memory or less; it switches on by itself below 6 GB of memory or with 2 processor threads. About
400 MB of disk space.

**First launch.** The apps are not yet code-signed, so the operating system asks once:
- **Windows** SmartScreen: *More info* → *Run anyway*.
- **macOS** Gatekeeper: right-click the app → *Open* → *Open* (or System Settings → Privacy & Security → *Open Anyway*).

**Verify your download.** Every release lists SHA-256 checksums (`SHA256SUMS.txt`, and a `.sha256` next to the DMG):

```powershell
Get-FileHash .\ZeroFigure_Setup.exe -Algorithm SHA256
```
```bash
shasum -a 256 ZeroFigure-*-macOS-arm64.dmg          # macOS
sha256sum -c SHA256SUMS-linux.txt                    # Linux
```

---

## Security and quality

- **Isolation.** Documents are parsed only in worker processes with networking disabled (connections, DNS and
  datagrams are refused), lowered priority, wall-clock limits and, on Windows, a Job Object memory cap.
- **Verification before saving.** Every output is re-opened and checked. Strict lossless mode requires
  pixel-identical images; lossy modes report a measured visual similarity (SSIM) instead of a guess.
- **Atomic, non-destructive writes.** Outputs are written to a hidden temporary file, verified, then moved into
  place with a rename that can never replace an existing file. If a worker is stopped or crashes, its temporary
  copies and half-written files are removed immediately.
- **Helper programs are trusted only from install locations.** Tesseract, LibreOffice and veraPDF are never
  looked up in the document's folder or other shared, writable folders. LibreOffice runs with macros disabled,
  remote content blocked and all internet traffic sent to a dead local proxy.
- **Nothing sensitive in logs or history.** Logs drop passwords, file names and folders; error messages keep
  only file names; deleted history is overwritten in the database file. History can be turned off.
- **Tested.** 438 automated tests, including security tests, fuzzing with malformed PDFs (truncated files,
  broken cross-reference tables, page-tree loops, 20 000-level nesting, absurd sizes) through every tool,
  leak tests and redaction tests for hidden copies. Static analysis (Bandit) and dependency audit
  (pip-audit) are clean. An independent security review was carried out and its findings fixed.

See **[SECURITY.md](SECURITY.md)** for the threat model and how to report a vulnerability, and
**[TEST_RESULTS.md](TEST_RESULTS.md)** for measurements and known limitations.

---

## Privacy

ZeroFigure has nothing to collect your data with: there is no server. Settings, optional processing history and
local logs stay on your computer (`%LOCALAPPDATA%\ZeroFigure` on Windows,
`~/Library/Application Support/ZeroFigure` on macOS, or next to the portable app). Read the full
**[Privacy Policy](PRIVACY_POLICY.md)**.

---

## FAQ

<details><summary><b>Does it really work without internet?</b></summary>

Yes. Turn off Wi-Fi and use every tool. The only optional external programs (LibreOffice for Office files,
veraPDF for PDF/A validation) also run locally.
</details>

<details><summary><b>Is it free? What is the catch?</b></summary>

It is free and open source under the AGPL-3.0. There are no accounts, ads, trials or limits, and no plan to add
them.
</details>

<details><summary><b>Will compression ruin my document?</b></summary>

Strict lossless never changes pixels, text or fonts. Other modes re-encode images only; text and vector graphics
stay exact. Every result shows what changed and how similar it looks. If compression would not make a file
smaller, the original is kept.
</details>

<details><summary><b>Where are my files saved?</b></summary>

Next to the original by default, as `name_compressed.pdf` (or `_protected`, `_redacted` ...). Use *Save to* on
any tool to pick a folder or a file name, or set the default in Settings. Originals are never overwritten.
</details>

<details><summary><b>Will it run on my old laptop?</b></summary>

Yes. Turn on **Lite mode** in Settings → Performance (it is switched on automatically on PCs with less than
6 GB of memory or 2 processor threads). It removes animations and start-up effects, processes one document
at a time, starts workers only when needed and renders lighter previews. Measured with the packaged app on the
development PC, idle memory after start-up drops from 188 MB in 3 processes to 100 MB in 1. Results and quality checks are identical.
</details>

<details><summary><b>Does it work on Kali Linux?</b></summary>

Yes. Install the `.deb` with `sudo apt install ./zerofigure_<version>_amd64.deb`; the release pipeline
installs it on Kali Linux (rolling), Debian 12 and Ubuntu 24.04 and runs the full self-test on each.
</details>

<details><summary><b>Can I deploy it across a company?</b></summary>

Yes. The installer is per-user and needs no administrator rights; the portable ZIP suits locked-down or
removable-media setups. Nothing phones home, so there is nothing to allow-list in the firewall.
</details>

---

## Building from source

**Windows** (Python 3.13, Inno Setup 6; optional Tesseract 5 in `C:\Program Files\Tesseract-OCR` to bundle OCR):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\scripts\build.ps1        # assets, licences, tests, PyInstaller, portable ZIP, installer, self-tests
```

**macOS** (Python 3.13, Xcode command-line tools):

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pyinstaller
./scripts/build_macos.sh   # ZeroFigure.app, self-test, DMG
```

**Linux** (build on the oldest distribution you support; CI uses Ubuntu 22.04):

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pyinstaller
./scripts/build_linux.sh   # app, self-test, start-up check, .tar.gz and .deb
```

The macOS and Linux builds run on GitHub Actions for every release tag (`.github/workflows/`). The Linux
workflow also installs the `.deb` on **Kali Linux**, Debian 12 and Ubuntu 24.04 and runs the self-test there.

Run from source: `PYTHONPATH=src python -m zerofigure` · Tests: `python -m pytest` · Check any build:
`ZeroFigure --selftest report.json` (exit code 0 = every operation passed).

<details>
<summary><b>Project layout</b></summary>

```
src/zerofigure/
  app/          entry point, context, paths, logging, OS integration, self-test
  ui/           window shell, sidebar, page host, processing/result views, pages/
  components/   design-system components (buttons, inputs, cards, charts, viewer, icons, brand)
  themes/       design tokens and theme manager        motion/      motion engine and motion graphics
  compression/  lossless, image, target-size engine    validation/  verification engine (SSIM etc.)
  pdf_tools/    merge, split, organize, convert, watermark, repair, pdfa, inspector, compare, render
  encryption/   protect, unlock, passwords            signatures/  sign, verify, certificates
  ocr/          Tesseract integration                 security/    paths, sandbox, executables, redact, metadata
  workers/      task types, isolated worker processes, job manager, render service
  storage/      SQLite settings and history
installer/      animated Windows setup (setup_ui) around an Inno Setup install engine
scripts/        build (Windows, macOS), assets, licences, screenshots
```
</details>

---

## Legal

ZeroFigure is free software under the **[GNU AGPL-3.0](LICENSE)**, provided as is, without warranty.
[Terms of Use](TERMS_OF_USE.md) · [Privacy Policy](PRIVACY_POLICY.md) · [Security](SECURITY.md) ·
[Third-party notices](THIRD_PARTY_NOTICES.md) · [User guide](USER_GUIDE.md)

<div align="center">
<br>
<img src="assets/branding/zerofigure-256.png" width="40" alt=""><br>
<b>Made by Het ❤️</b> - for everyone who would rather not upload their documents to a stranger's server.
</div>
