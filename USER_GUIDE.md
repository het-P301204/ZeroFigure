# ZeroFigure - User Guide

*Less Size. Same Substance.*

ZeroFigure compresses, optimises and secures PDF documents entirely on your computer. Nothing is uploaded,
there is no account, and your original files are never modified - every result is written to a new file
and verified before it is saved.

## Getting started

1. Install with **installer\ZeroFigure_Setup.exe** (no administrator rights needed; press *Install* for the
   defaults or *Customize* to choose the folder, a desktop shortcut and Explorer integration), or unzip
   **ZeroFigure_Portable.zip** anywhere and run `ZeroFigure.exe`. The portable edition keeps all settings
   in its own `data` folder. The single-file **ZeroFigure.exe** runs without installation.
   On a Mac, open **ZeroFigure-…-macOS-arm64.dmg** and drag ZeroFigure to Applications; the first time,
   right-click the app and choose *Open*. For OCR on a Mac, install Tesseract once with `brew install tesseract`.
   On Linux (Kali, Debian, Ubuntu, Mint) run `sudo apt install ./zerofigure_…_amd64.deb`, or extract the
   `.tar.gz` and run `./install.sh` (per-user, no root). For OCR: `sudo apt install tesseract-ocr`.
2. Drop PDFs onto the window (or the Dashboard drop area). One file opens **Compress PDF**, several files
   or folders open **Batch Compression**.
3. Press **Ctrl + K** (⌘ K on a Mac) at any time to jump to any tool by name.

## Where results are saved

By default every result is saved **in the same folder as the original**, named like
`report_compressed.pdf` (`_protected`, `_redacted` …). The original is never overwritten; if the name is
taken, a number is added (`report_compressed (2).pdf`).

Each tool has a **Save to** control next to its action button. Click it to choose:

* **Same folder as the original** (default);
* **A folder I choose** - every result of this tool goes to that folder;
* **Ask every time** - a Save dialog lets you pick the folder and file name for each result (a folder
  dialog for tools that produce several files, such as Split).

The default for all tools is set in **Settings → Files & output → Where results are saved**.

## Compressing

| Mode | What it does | Image data |
|---|---|---|
| **Strict lossless** | Recompresses streams, builds object streams, removes duplicate and unused objects. | Never changed |
| **Visually lossless** | Re-encodes oversized images at high quality (~300 dpi). | Re-encoded |
| **Balanced** | Good readability, much smaller (~150 dpi). | Re-encoded |
| **Maximum** | Smallest output; visible quality loss is likely (~100 dpi). Asks for confirmation. | Re-encoded |
| **Target size** | Finds the highest quality that fits under a limit (100 KB … 20 MB or custom). | Only if needed |
| **Custom** | Choose resolution, JPEG quality, grayscale, format and structural options. | Your choice |

* Text, fonts and vector graphics are never altered by any mode.
* **Target size** always tries lossless optimisation first. It never goes below your *minimum quality*
  and *minimum resolution*. If the target can't be reached, the result says why (for example "text and
  fonts alone occupy 1.4 MB") and keeps the best permitted file if it is smaller than the original.
* If a result would not be smaller, ZeroFigure keeps the original and tells you - no new file is written.
* Encrypted inputs stay encrypted (and keep their permissions) after compression.
* **Verification** re-opens every output and compares it with the original: page count and sizes, text
  on every page, links, bookmarks, annotations, form fields, embedded fonts, accessibility tags and
  rendered similarity (SSIM). In strict lossless mode decoded image pixels must be identical. An output
  that fails verification is discarded. *Quick*, *Standard* and *Thorough* control how many pages are
  rendered.
* The estimate shown before running is labelled with its confidence; the actual size is measured after.

### Batch compression

Drop files or whole folders (subfolders are searched). Choose shared settings, or select rows and enable
**Individual settings** to override the mode or size limit per file. Set the number of **parallel
workers**, pause/resume or cancel at any time, **Retry failed** and **Export results** (CSV).
The **Submission portal workflow** compresses every file under a limit (default 10 MB) and marks each
output ✓/✗ against it. **Preserve folder structure** recreates subfolders when saving elsewhere.

## Other tools

* **Merge** - reorder by dragging, optional page range per file, keeps bookmarks, optional compress/protect.
* **Split** - by ranges, every N pages, extract pages, odd/even, each page, bookmarks, or maximum file size
  (each part's real size is verified).
* **Organize Pages** - drag thumbnails, rotate (Ctrl+L / Ctrl+R), delete (Del), duplicate (Ctrl+D), insert
  blank pages or pages from another PDF, reverse, undo/redo (Ctrl+Z / Ctrl+Y), double-click to preview.
* **Convert** - images (JPG, PNG, TIFF, BMP, WebP, GIF) → PDF; PDF → JPG/PNG/TIFF; PDF → text; extract
  embedded images; Office → PDF when LibreOffice is installed (formatting may differ from the original app).
* **OCR** - makes scans searchable with an invisible text layer; the page appearance is not changed.
  Choose languages, deskew, rotation detection and preprocessing. Confidence is reported per page.
  Add languages in Settings → OCR with official Tesseract `.traineddata` files (nothing is downloaded
  automatically).
* **Watermark** - text or image, opacity, rotation, position, background/foreground, repeating pattern,
  page numbers, headers and footers with `{n} {total} {date} {time} {filename} {title}`; live preview.
* **Repair** - rebuilds damaged cross-reference tables and recovers what can be recovered; partial recovery
  is reported as such.

## Security tools

* **Protect** - AES-256 with an open password and/or owner password and permissions. Permission flags
  depend on the PDF reader honouring them; only the open password truly encrypts the content.
  Passwords are never stored, logged or written to history.
* **Unlock** - removes encryption **only with the correct password**. ZeroFigure never cracks or bypasses
  encryption.
* **Redact** - genuinely removes text, image areas and vector graphics (not black boxes on top). Mark areas
  by dragging on the page, search terms, or detect emails, phone numbers, IDs, credit-card numbers (Luhn),
  IBANs, IP addresses, dates or a custom pattern; review every match before applying. The output is fully
  rewritten so earlier revisions are not retained. Scanned pages (text inside images) cannot be found by
  search - ZeroFigure warns you; mark them manually or run OCR first.
* **Metadata Cleaner** - shows what is hidden (author, XMP, thumbnails, comments, hidden layers,
  attachments, JavaScript, external actions, revisions) and removes only what you select.
  *Full sanitisation* selects everything.
* **Digital Signatures** - sign with a `.p12/.pfx` certificate (visible or invisible signature) and verify
  existing signatures offline. Self-signed or unknown certificates are shown as "integrity OK, signer not
  trusted". Tools that modify a signed PDF warn you first and never invalidate signatures silently.

## Utilities

* **PDF Inspector** - version, encryption, fonts, images with resolution and encoding, annotations, forms,
  attachments, JavaScript, links, an estimated storage breakdown and concrete recommendations.
* **Compare PDFs** - synchronised side-by-side view, a swipe divider with difference highlighting, and
  per-page text differences. Visual similarity and exact text equivalence are reported separately.
* **PDF/A** - converts to PDF/A-2b/3b/1b and runs a pre-flight. Compliance is claimed only when a locally
  installed veraPDF validates the file.
* **History** - local log (search, export, delete, turn off). Dashboard statistics come only from it.

## Lite mode (older and low-power PCs)

**Settings → Performance → Lite mode** makes ZeroFigure comfortable on old laptops and small PCs:

* no animations, start-up intro or theme cross-fades;
* one document at a time (only one PDF engine in memory), and one OCR thread;
* worker processes start when you first need them instead of at launch;
* lighter previews and thumbnails, a smaller preview cache, and worker memory kept within half of the
  PC's memory.

Every tool, every option and every quality check is the same as in normal mode; only speed on large batches
changes. Lite mode switches on automatically the first time ZeroFigure runs on a PC with less than 6 GB of
memory or 2 processor threads (a message says so); you can switch it off at any time.

## Settings & Windows integration

Theme (System/Light/Dark), motion (System/Full/Reduced/Minimal), default mode and target, output folder
and naming, parallel workers, memory and time limits, temporary folder, OCR languages, notifications,
privacy and reset. Optional, reversible Explorer integration: **Compress / Protect / Open with
ZeroFigure** context-menu entries and an "Open with" registration. ZeroFigure never changes your default
PDF application; use *Choose default PDF app…* to do so yourself.

## Keyboard shortcuts

| Keys | Action |
|---|---|
| Ctrl + K | Search tools |
| Ctrl + O | Open files in the current tool |
| Ctrl + B | Collapse / expand sidebar |
| Ctrl + 1 / 2 / 3 | Dashboard / Compress / Batch |
| Ctrl + H | History |
| Ctrl + , | Settings |
| Ctrl + Shift + L | Cycle theme |
| F11 | Full screen |
| Esc | Close dialog |

## Privacy

All processing is local. Documents are parsed in isolated worker processes that have network access
disabled, a time limit and (on Windows) a memory limit. Temporary files are deleted after each task, also
when a task is stopped or crashes, and stale ones are cleaned on the next launch (deleting files on SSDs
cannot guarantee forensic erasure). There is no telemetry.

**About ZeroFigure** shows the Privacy Policy, Terms of Use, Security policy, licence, third-party notices
and this guide inside the app (nothing is fetched from the internet). Version and component details are
under *Technical details* at the bottom of that page.
