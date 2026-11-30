# ZeroFigure 1.1.1 - Test results and known limitations

All numbers below were measured on the development machine (Windows 11 Home 10.0.26300, AMD Ryzen 7
6800H, 16 logical processors, 15.3 GB RAM, Python 3.13.17). Nothing here is estimated.

## Layout audit (1.1.1)

`python scripts/ui_audit.py` opens every screen, empty and with a document loaded, at six window sizes
(960x600, 1097x617, 1280x720, 1366x768, 1536x864, 1920x1080 logical pixels - for example 1920x1080 at 175 %,
150 % and 125 % scaling) and reports cut-off text, widgets sticking out of their card, squeezed paragraphs and
sideways scrolling. Result: **0 findings across 21 screens x 6 sizes** (about 70 were found and fixed for
1.1.1, including the Batch drop area overlapping its own text on short windows). `--shots DIR --all-shots`
saves a screenshot of every screen for review.

## Automated test suite

`.\.venv\Scripts\python.exe -m pytest` - **449 passed, 0 failed, 0 skipped** (25 test files, ≈3 min 20 s, run by `scripts\build.ps1`).

| Area | Tests | What is covered |
|---|---|---|
| Compression (`tests/unit/test_compression.py`) | 63 | every mode, lossless pixel/text/link/TOC/annotation/form identity, kept-original path, dedupe, grayscale, metadata stripping only on request, target size met/unmet with honest reason, quality floor, encrypted inputs keep encryption + permissions, owner-only restrictions survive, signed-document guard, cancellation, corrupt input, Unicode paths, originals unchanged |
| Verification (`test_validation.py`) | 19 | SSIM sanity, each verification check, failure discards output |
| Performance (`tests/performance`) | 8 | 300-page and image-heavy documents within time budgets |
| Merge / split / organise / repair / PDF/A / inspect / compare | 77 | ranges, bookmark rebasing, every split method incl. verified max-size, page operations, corrupt-file recovery, PDF/A structure + pre-flight (no false compliance claims), inspector values, comparison verdicts |
| OCR / conversion / watermark | 75 | recognition with confidence, deskew, appearance unchanged, all image formats both ways, text/image extraction, watermark/page numbers/headers, live preview budget |
| Encryption / redaction / metadata / signatures / security properties | 140 | AES-256 R6, permissions, unlock only with the right password, genuine redaction (text, raw streams, images, revisions), metadata removal exactly as requested, signing + tamper detection, no passwords in results/logs, path traversal |
| Worker isolation (`tests/security/test_worker_isolation.py`) | 2 | network refused (DNS + remote connect) in workers while asyncio/ssl keep working; signing inside a real worker |
| UI end-to-end (`tests/integration/test_ui_e2e.py`) | 9 | real window + real worker processes: all 21 screens build, compress → verified result + history, kept-original, honest target miss, protect → unlock (password never in history), merge, batch with subfolders in parallel, redaction scan → review → apply (email removed, other text kept), theme switching |
| Robustness (`test_worker_robustness.py`) | 4 | worker crash reported + automatic recovery, timeout, cancellation leaves no partial files, memory cap |
| Edge cases (`test_edge_cases.py`) | 6 | >300-character Windows paths, insufficient disk space, empty and non-PDF inputs, collision-free output names, input never overwritten |
| Fuzzing and leaks (`tests/security/test_fuzz_and_leaks.py`) | 7 | 10 malformed PDFs (truncated, random byte flips, broken xref, 20 000-level nesting, page-tree loop, absurd /Length and MediaBox, garbage) through 21 tools in a real worker: no hang, no crash, no output or temp file left on failure, input unchanged, no tracebacks or folder paths in messages; passwords never in output bytes; metadata cleaning leaves no trace; logs hold no names or passwords; cleared and deleted history not recoverable from the database file |
| Security review regressions (`test_review_fixes.py`, `test_redaction_hidden_copies.py`, `test_log_redaction.py`) | 24 | planted tesseract/verapdf scripts never trusted, Office profile locked down, Windows device names and bidi controls in names, no-overwrite commit race, timeout clean-up of temp copies and partial outputs, cancel while a worker starts, IPC secret, passwords forgotten, redacted text removed from attachments, alt/actual text, scripts and per-page XMP for full and partial page selections, log path redaction |
| Save location (`test_ui_e2e.py`) | 3 | default saves next to the original, "Ask every time" saves to a chosen file in another folder, cancelling the dialog starts nothing |

## Compression measurements (synthetic fixtures)

| Fixture | Original | Strict lossless | Visually lossless | Balanced | Maximum |
|---|---|---|---|---|---|
| Text document | 19.6 KB | 16.4 KB | 16.4 KB | 16.4 KB | 16.4 KB |
| Image-heavy (Flate photos, ~300 dpi) | 10.1 MB | 7.2 MB | 1.8 MB | 66.9 KB | 19.5 KB |
| JPEG photos | 1.7 MB | original kept (0%) | 1.0 MB | 68.0 KB | 19.6 KB |
| Mixed content | 1.1 MB | 893.5 KB | 371.6 KB | 51.1 KB | 21.8 KB |
| Scanned pages | 3.6 MB | 51.5 KB | 51.5 KB | 51.5 KB | 38.8 KB |

Target size (image-heavy fixture): 500 KB → 382 KB (JPEG q85, 250 dpi); 200 KB → 165 KB (q80, 200 dpi);
1 KB → not met, status *warning*, reason "text, fonts and vector content alone take about 3.9 KB", best
permitted result 12.6 KB kept. Lowest rendered SSIM, maximum mode, thorough verification: 0.982.

Timings: 300-page text document 0.6 s (lossless and balanced); 300-page photo book 17.9 MB → 6.0 MB in
2.6 s; 10 MB image document ≈1.1 s per mode; inspect 300 pages 0.13 s; OCR ≈1.0 s/page single-threaded,
0.40 s/page with parallel Tesseract; watermark live preview 16-56 ms.

## Packaged builds

`ZeroFigure.exe --selftest report.json` runs 13 operations (document info, render, compress lossless /
balanced / target, protect + password enforcement, merge, inspect, OCR, redact, metadata clean, sign,
verify signature) in real isolated worker processes of the packaged executable.

| Artifact | Size | Result (1.1.0 rebuild: every self-test 13/13 again) |
|---|---|---|
| `dist\ZeroFigure\ZeroFigure.exe` (one-folder build, 385 MB on disk) | - | self-test 13/13 passed (3.5 s) |
| `dist\ZeroFigure.exe` (single file) | 169.0 MB | self-test 13/13 passed (3.7 s); GUI launches (≈4.5 s cold start incl. self-extraction) |
| `dist\ZeroFigure_Portable.zip` | 169.0 MB | extracted and self-tested 13/13; settings/logs created in `data\` beside the exe (portable mode) |
| `dist\installer\ZeroFigure_Setup.exe` (animated front-end + embedded Inno Setup engine) | ≈156 MB | every screen captured and reviewed (welcome incl. mid logo-formation frame, customize, installing, done incl. mid-burst frame, error); frozen setup starts in ≈2 s; real install ≈16 s with **live** per-file progress (log sampled during install: 0 → 292 → 624 → 1,254 of 1,252 expected files); fresh install → Start-menu shortcut + uninstall entry (version 1.0.0) → installed app self-test 13/13 → reinstall over an existing install succeeds → uninstall removes files, shortcut, uninstall entry and context-menu keys |
| Inno Setup core package (embedded engine) | 127.3 MB | silent per-user install (no admin); optional context-menu / "Open with" tasks; default PDF app untouched (remained Microsoft Edge); clean uninstall |

Frozen GUI screenshots (one-folder and single-file builds) confirmed fonts, icons, assets and the
bundled Tesseract resolve from the packaged layout.

## Visual QA

Real application screenshots were captured with `scripts/ui_snapshots.py` and reviewed:

* all 21 screens - dark theme 1440×900 and light theme 1366×768 (no screen failed to build);
* 150 % scaling at 1920×1080 (dashboard, compress, organise with real page thumbnails);
* 200 % scaling at 1920×1080 (dashboard, inspector with a real report, compare);
* live states with real documents: compress setup, processing (real stage text and progress) and verified
  result; frozen build GUI (About page).

Defects found and fixed during my own review: Qt stylesheet arrows rendered as bars (replaced by SVG
chevrons); combo boxes forcing columns wider than the window; preset-card tags overlapping titles; wrapped
labels not shrinking after a resize; stylesheet font rule overriding the type scale; a native-event
recursion crash at shutdown; Inspector page numbers off by one.

An **independent visual-QA review** of the screenshots (separate reviewer, no shared context) reported
2 high, 8 medium and 10 low findings. Fixed: dashboard content clipped at 1366 px wide (now reflows, page
scrolls if ever needed); combo boxes cut text mid-letter (now elide with "…"); sidebar items cut at the
scroll edges (soft edge fades); tertiary text contrast raised to ≥ 4.5:1 in both themes (light #646C78,
dark #7F8794); disabled primary buttons nearly invisible in light theme; metadata option descriptions not
grouped with their checkboxes (and an emoji glyph replaced); Compare slots oversized with wrong drop-zone
wording (now compact with thumbnail + page count, actions below); table headers not aligned with their
columns (Inspector, History, Batch); title-only settings rows misaligned; empty gaps reserved by hidden
labels (signatures, password strength); spin-box text indent; processing-screen Cancel button styling;
verification header weight; batch status bar alignment. Not changed (low): truncated Quick-access
subtitles, organiser grid alignment at 150 %, single-word last lines in some empty states.

Reviewing the installer's animation frames exposed a shared-colour bug: code that faded a colour changed the
cached palette object itself (the setup's particle burst erased the accent colour; in the app, dialog and
command-palette dimming faded further on every repaint). Colour tokens are now returned as copies, with a
regression test (`tests/unit/test_theme_colors.py`).

## Security checks (1.1.0)

* **Static analysis:** `bandit -r src installer/setup_ui -ll` - no medium or high findings (a SHA-1 cache key
  was replaced with BLAKE2b; literal bidirectional control characters in source were replaced by escapes).
* **Dependencies:** `pip-audit` - no known vulnerabilities in the pinned dependency set.
* **Independent security review** (separate reviewer, no shared context, reproduced its findings on this
  machine) reported 2 high, 5 medium and 9 low issues. All were fixed and covered by regression tests:
  * *High:* helper programs could be picked up from the document's folder or `C:\veraPDF` (now only trusted
    install locations; current-directory search disabled; workers run from the data folder);
  * *High:* redacted text survived in attachments, alt/actual text, per-page XMP and scripts, and partial
    page selections skipped the document-wide check (now scrubbed everywhere; any remaining copy fails the
    redaction and no file is written);
  * *Medium:* temp copies and half-written outputs left behind by a timeout or forced stop; LibreOffice
    outside the network block; single-instance pipe could be pre-created by another account and Explorer
    multi-select opened several windows; generated passwords reached clipboard history; cancel lost while a
    worker was starting;
  * *Low:* compare images kept in the default temp folder; UI-side thumbnail decoding of complex formats;
    stale-temp clean-up in a user-chosen folder; incomplete device-name and bidi checks; output commit race;
    queued jobs dropped after 200 jobs; developer-mode registry command; resolver functions missing from the
    network block; passwords kept in memory for the whole session.
* **Screenshots** in `docs/screenshots` are generated from synthetic demo files (`scripts/readme_screenshots.py`)
  and were OCR-checked for user names and private paths before publishing.

## Known limitations

* **Not code-signed.** Windows SmartScreen may warn on first launch of the installer/executables.
* **Clean-machine test:** packaged executables were self-tested on the development machine only; no
  separate clean Windows VM was available. The frozen build does not use the development Python install.
* **Interactive-only behaviours not verified automatically:** Windows 11 Snap Layouts flyout on the
  maximise button, taskbar progress, tray notifications and drag-and-drop from Explorer are implemented
  but were not exercised by automated tests. Animation smoothness was reviewed through still captures;
  no screen recordings were produced.
* **Motion primitives:** shared-element transitions and icon morphing were not implemented; screen,
  theme, sidebar, modal, toast, counter and motion-graphic animations were. The UI uses custom-painted Qt
  Widgets (not QML); motion graphics are code-driven vector animation, the animated logo is SMIL SVG.
* **Optional Windows backdrop (Mica) is not used** - surfaces are opaque for consistent contrast.
* **Office → PDF** requires a locally installed LibreOffice (not bundled); tested only with a stand-in
  converter. Formatting may differ from the original application.
* **PDF/A**: compliance is claimed only when a local veraPDF validates it (veraPDF is not bundled). The
  internal pre-flight cannot embed non-standard missing fonts, flatten transparency for 1b or convert JPEG
  2000; such cases are reported as failures, not "fixed".
* **OCR**: English and orientation detection are bundled; other languages need user-installed
  `.traineddata` files. Folder names outside the system code page fall back to short names / stdin.
  Animated GIF/WebP use the first frame.
* **Redaction**: text inside images (scans) cannot be found by search (warned; use areas or OCR), text drawn
  as outlines or Type3 fonts may not be found, text in hidden layers is not searched, images reused on
  several pages are redacted only where covered. Attachments that contain the redacted text are removed;
  binary or compressed attachments whose text cannot be read reliably are reported (remove them with
  Metadata Cleaner). MuPDF shifts the remainder of a redacted line slightly to the left.
* **Linux**: x86_64 only, built on Ubuntu 22.04 (glibc 2.35). CI installs the `.deb` on Kali Linux (rolling),
  Debian 12 and Ubuntu 24.04 in containers and runs the packaged self-test and a headless start-up check; the
  desktop UI was not used interactively on a Linux desktop during development. No memory caps for workers (time
  limits and isolation apply). Wayland sessions use XWayland. No file-manager context menu; ZeroFigure appears
  in "Open With" through its `.desktop` file.
* **Lite mode** was measured on the development PC only (packaged one-folder build, whole process tree 8 s
  after launch: 188 MB in 3 processes normally, 100 MB in 1 process in Lite mode); it was not run on
  genuinely low-end hardware.
* **macOS**: the Apple-silicon app is built, self-tested and unit-tested on GitHub's macOS runners; it was not
  used interactively on a Mac during development. It is ad-hoc signed but not notarised (first launch needs
  right-click → Open). There is no Intel build. Worker memory caps are Windows-only (time limits and process
  isolation apply on both). OCR needs `brew install tesseract`. Explorer-style integration (context menu) is
  Windows-only; on macOS ZeroFigure appears in Finder's "Open With".
* **Compression**: Indexed/Separation/DeviceN/Lab, 1-4-bit, JBIG2, CCITT, JPEG 2000 and inline images are
  never re-encoded; images whose on-page size cannot be determined are never downsampled. Grayscale
  conversion is a simple luminance conversion without colour management. When only the open password of a
  restricted document is supplied, the compressed copy keeps the restrictions with a new random owner
  password.
* **Signatures**: validation is offline (no OCSP/CRL). Trust uses the Windows root store; self-signed
  signers are reported as "integrity OK, signer not trusted". AES-256 cannot remove the accessibility
  permission.
* **Size**: the bundled Tesseract runtime is ~130 MB of the installation.
* **Deletion**: temporary files are deleted after each task, but deletion on SSDs is not forensic erasure.
