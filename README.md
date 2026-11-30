# ZeroFigure

**Less Size. Same Substance.** — a privacy-first, offline PDF compression, optimisation, security and
document-management application for Windows 10/11 (x64).

* All processing is local: no uploads, accounts, subscriptions, telemetry or usage limits.
* Originals are never overwritten; every output is verified (text, structure, links, fonts, rendered
  SSIM, and pixel-exact images in strict lossless mode) before it is saved.
* Tools: compression (lossless / visually lossless / balanced / maximum / custom / target size), batch,
  merge, split, organise, convert, OCR, watermark, repair, protect, unlock, genuine redaction, metadata
  cleaning, digital signatures, inspector, compare, PDF/A.

## Why I built this

I made ZeroFigure because I wanted a PDF app I could use completely offline. Most PDF compressors and
converters upload your documents to someone else's server, ask for an account or a subscription, or limit
how many files and how large they can be. I wanted one place to compress, convert, protect, redact and sign
PDFs on my own computer — no internet connection, no uploads, no accounts, no limits — and to be able to
trust that the result is still the same document, just smaller.

See **USER_GUIDE.md** for usage, **TEST_RESULTS.md** for verification results and known limitations,
**THIRD_PARTY_NOTICES.md** for licences, and **docs/ARCHITECTURE.md** for the design.

## Distributions

| File | Description |
|---|---|
| `dist/installer/ZeroFigure_Setup.exe` | Animated per-user installer (no admin rights): brand intro, optional Customize step, live progress, Start-menu entry, optional Explorer integration, clean uninstall from Settings → Apps |
| `dist/ZeroFigure_Portable.zip` | Unzip and run; settings are kept in the `data` folder beside the executable |
| `dist/ZeroFigure.exe` | Single-file executable |

## Building from source

Requirements: Windows 10/11 x64, Python 3.13, Inno Setup 6, optionally Tesseract 5 (UB Mannheim build) in
`C:\Program Files\Tesseract-OCR` for bundled OCR.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\scripts\build.ps1            # assets, licences, tests, PyInstaller, portable ZIP, installer, self-tests
```

Run from source: `$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m zerofigure`.
Run the tests: `.\.venv\Scripts\python.exe -m pytest`.
Check a build on any machine: `ZeroFigure.exe --selftest report.json` (exit code 0 = all operations passed).

## Project layout

```
src/zerofigure/
  app/          entry point, context, paths, logging, Windows integration, self-test
  ui/           window shell, sidebar, page host, processing/result views, pages/
  components/   design-system components (buttons, inputs, cards, charts, viewer, icons, brand)
  themes/       design tokens and theme manager        motion/   motion engine and motion graphics
  compression/  lossless, image, target-size engine    validation/ verification engine (SSIM etc.)
  pdf_tools/    merge, split, organize, convert, watermark, repair, pdfa, inspector, compare, render
  encryption/   protect, unlock, passwords            signatures/ sign, verify, certificates
  ocr/          Tesseract integration                 security/   paths, sandbox, redact, metadata, secrets
  workers/      task types, isolated worker processes, job manager, render service
  storage/      SQLite settings and history
installer/
  ZeroFigure.iss         Inno Setup core package (install/uninstall engine, embedded as payload)
  setup_ui/              animated setup front-end built on the ZeroFigure design system
  ZeroFigureSetup.spec   builds dist/installer/ZeroFigure_Setup.exe
assets/ tests/ scripts/ licenses/ docs/
```

Licence: AGPL-3.0-or-later (see LICENSE and THIRD_PARTY_NOTICES.md).
