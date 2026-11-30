# ZeroFigure backend contracts

This document fixes the interfaces between the UI and the backend task modules. **Do not change
these signatures or parameter names without updating this file** — the UI is written against them.

## Environment

* Project root: `D:\Work\ZeroFigure`, package at `src/zerofigure`.
* Python: `D:\Work\ZeroFigure\.venv\Scripts\python.exe` (3.13). Run tests with
  `.venv\Scripts\python.exe -m pytest tests/unit/test_<area>.py`.
* Libraries available: `pymupdf` (PyMuPDF 2.2 / MuPDF 1.28.6), `pikepdf` 10.18 (QPDF 12.4),
  `pyhanko` 0.38, `pyhanko_certvalidator`, `cryptography`, `numpy`, `Pillow`.
  Do **not** add new third-party dependencies (no OpenCV, scikit-image, reportlab, pypdf ...).
* Tesseract 5.4 is installed at `C:\Program Files\Tesseract-OCR` (eng + osd). In the packaged app it
  is bundled under `<resource_root>/tesseract` (see `zerofigure.app.paths.bundled_tesseract_dir()`).
* Ghostscript is NOT available and must not be used.

## Shared building blocks (already implemented — use them, don't re-implement)

| Module | Use |
|---|---|
| `zerofigure.workers.types` | `TaskContext`, `OperationResult`, `OutputFile`, `Check`, `OperationError`, `Cancelled`, status constants `SUCCESS/WARNING/FAILED/KEPT_ORIGINAL/CANCELLED`, check statuses `PASS/WARN/FAIL/SKIP/INFO`. |
| `zerofigure.utils.pdfio` | `mupdf()` (configured pymupdf import), `open_pdf(path, password)`, `open_pike(path, password)`, `count_signatures(path, password)`, `file_size(path)`. |
| `zerofigure.security.paths` | `validate_input_file`, `validate_output_path`, `AtomicOutput`, `unique_path`, `derive_output_path`, `safe_filename`, `confine`, `ensure_disk_space`, `long_path`. |
| `zerofigure.utils.pages` | `parse_page_ranges(spec, n) -> [0-based]`, `parse_range_groups`, `format_page_list`. |
| `zerofigure.utils.fmt` | `human_size`, `percent_saved`, `human_duration`. |
| `zerofigure.workers.pool.run_inline(op, params)` | Run a registered task in-process (tests). |
| `tests/fixtures/factory.py`, `tests/conftest.py` | Synthetic PDFs: `text_pdf`, `image_pdf`, `jpeg_pdf`, `mixed_pdf`, `form_pdf`, `scanned_pdf`, `encrypted_pdf` (user pw `secret123`, owner `owner456`), `unicode_pdf`, `out_dir`. Do not edit conftest.py; add helpers inside your own test files. |

## Task function convention

```python
def task_xxx(params: dict, ctx: TaskContext) -> dict:   # returns OperationResult(...).to_dict()
```

* Registered in `zerofigure/workers/registry.py` (already lists every op name below).
* Runs in a worker process. Call `ctx.check()` frequently (per page / per image) for
  cancel & pause; call `ctx.progress(fraction, stage, detail)` with real progress
  (fraction `None` = indeterminate). Use `ctx.temp_dir()` / `ctx.temp_file(".pdf")` for scratch files.
* Expected failures: `raise OperationError("user-facing message", code="...")`.
* Never log or return passwords. Never put a password in `details`, `message` or `warnings`.
* Never overwrite inputs. Write outputs with `AtomicOutput` and only `commit()` after the output has been
  re-opened and validated. Output paths given in params are final (already de-duplicated by the UI),
  but still pass them through `validate_output_path(path, inputs)`.
* Result fields: `status`, `message` (one-line human summary), `inputs`, `outputs` (list of
  `OutputFile(path, size, label, pages)`), `input_size`, `output_size`, `warnings`, `details` (op-specific,
  JSON-serialisable, picklable), `checks` (verification `Check(name, status, detail)` list).
* Never execute PDF JavaScript, never open attachments, never access the network.
* Signed documents: modifying operations must not silently invalidate signatures. If
  `count_signatures(input) > 0` and `params.get("allow_signature_invalidation")` is not true, raise
  `OperationError("This PDF is digitally signed ... ", code="signed_document")`. (Repair/inspect/verify/
  unlock exempt.)

## Operation parameters

Common optional keys: `password` (for encrypted inputs).

### compress  (`zerofigure.compression.engine:task_compress`)
```
input: str, output: str,
mode: "lossless" | "visually_lossless" | "balanced" | "maximum" | "custom" | "target",
custom: {image_dpi: int|None, jpeg_quality: int 10..100, color: "preserve"|"grayscale",
         image_format: "auto"|"jpeg"|"keep", recompress_streams: bool, object_streams: bool,
         remove_duplicates: bool, remove_unused: bool, strip_metadata: bool, strip_thumbnails: bool,
         subset_fonts: bool, compat_level: "keep"|"1.4"|"1.5"|"1.6"|"1.7"|"2.0", linearize: bool},
target_bytes: int (mode=="target"), allow_lossy: bool (target mode, default True),
min_quality: int 10..100 (target mode floor for JPEG quality, default 40), min_dpi: int (default 72),
strip_metadata: bool (any mode, default False), verify: "quick"|"standard"|"thorough" (default "standard"),
protect: {user_password, owner_password, permissions{...}} | None   # optional compress-then-encrypt
```
details: `mode, settings (dict actually used), stages: [{name, size}], target: {requested, achieved, met, reason},
images: {total, recompressed, downsampled, skipped}, original_kept: bool, lossy: bool`.
Status `kept_original` when the result would not be smaller (no output written). Status `warning` when target not met
(best output still written if smaller than original). Status `failed` (output deleted) if verification has any FAIL.

### analyze_compression
`input` → details: `{pages, size, images: {count, total_bytes, max_dpi, avg_dpi, jpeg, flate, other}, fonts: {count, embedded_bytes},
estimates: {lossless, visually_lossless, balanced, maximum}: {bytes, confidence: "low"|"medium"}, recommended_mode, reasons:[str]}`

### merge
`inputs: [{path, pages: "" | "1-3,5", password?}], output, keep_bookmarks: bool=True, file_bookmarks: bool=True,
compress: {mode, ...compress params} | None, protect: {...} | None`

### split
`input, out_dir, method: "ranges"|"every_n"|"extract"|"odd"|"even"|"each_page"|"bookmarks"|"max_size",
ranges: "1-3; 4-6", n: int, pages: "1,3,5", max_bytes: int, bookmark_level: int=1,
naming: "{name}_part{n}"` (placeholders `{name}`, `{n}`, `{start}`, `{end}`, `{title}`) → outputs list.
`max_size`: every output's actual size must be verified ≤ max_bytes; single pages bigger than the limit → warning.

### organize
`input, output, pages: [{src: "<path>" | "", index: int (0-based in src), rotate: 0|90|180|270, blank: false,
width?: float, height?: float}], passwords?: {path: pw}` — `src == ""` means the main input. `blank: true` inserts a blank page
(width/height in points, default = previous page size). Rotation is *added* to the page's existing rotation.

### images_to_pdf
`inputs: [image paths (jpg,png,tif,tiff,bmp,webp,gif)], output, page_size: "fit"|"A4"|"Letter"|"Legal"|"A3"|"A5",
orientation: "auto"|"portrait"|"landscape", margin_mm: float, background: "#RRGGBB", jpeg_quality: int|None (None=keep
original encoding where possible), fit: "contain"|"cover"|"stretch"` — multipage TIFF frames become pages.

### pdf_to_images
`input, out_dir, format: "jpg"|"png"|"tiff", dpi: int, jpeg_quality: int, pages: "", multipage_tiff: bool,
background: "#RRGGBB"|None, naming: "{name}_page{n}"`

### pdf_to_text
`input, output (.txt), pages: "", layout: bool (preserve layout), page_separators: bool`

### extract_images
`input, out_dir, pages: "", min_width: int=32, min_height: int=32, dedupe: bool=True, format: "original"|"png"`

### office_to_pdf
`input (.docx/.doc/.odt/.xlsx/.pptx/.rtf ...), output` — uses a locally installed LibreOffice (`soffice.exe`) if found
(`find_office_converter() -> str|None` in the same module). OperationError(code="no_converter") otherwise.

### watermark
```
input, output, pages: "",
text: {text, font: "helv"|"tiro"|"cour"|"<path to .ttf>", size: float, color: "#RRGGBB", opacity: 0..1, rotation: deg,
       position: "center"|"top-left"|"top-center"|"top-right"|"middle-left"|"middle-right"|"bottom-left"|"bottom-center"|"bottom-right"|"custom",
       x: 0..1, y: 0..1 (custom, fraction of page), layer: "foreground"|"background", tile: bool, tile_gap: float} | None,
image: {path, scale: 0..1 (fraction of page width), opacity, rotation, position, x, y, layer, tile, tile_gap} | None,
page_numbers: {format: "Page {n} of {total}", position, size, color, font, start: 1, margin: float} | None,
header: {left, center, right, size, color, font, margin} | None, footer: {same} | None
```
Text fields support `{n}`, `{total}`, `{date}`, `{time}`, `{filename}`, `{title}`.
Also `render_preview(input, page_index, params, width_px, password=None) -> bytes (PNG)` (in-process, fast, no output file).

### ocr
`input (pdf or image), output (.pdf), languages: ["eng"], pages: "", dpi: 300, deskew: bool, auto_rotate: bool,
preprocess: {grayscale: bool, binarize: bool, denoise: bool, contrast: bool}, skip_text_pages: bool=True,
text_output: str|None (.txt path)` → details: `{pages_processed, pages_skipped, per_page: [{page, words, mean_confidence, rotation, skew}],
mean_confidence, languages}`. Module also exposes `available_languages() -> list[str]`, `tesseract_info() -> {path, version, tessdata}|None`.

### repair
`input, output` → details: `{issues: [str], recovered: bool, partial: bool, pages_recovered, method}`.

### pdfa
`input, output, level: "2b"|"3b"|"1b"` → details: `{preflight: [{rule, status, detail}], validator: "internal"|"veraPDF",
compliant: bool|None, claims: str}`. Only claim compliance if an external validator (veraPDF found locally) passes; the
internal pre-flight result must be reported as "pre-flight passed, not validated".

### inspect
`input, password?` → details: `{file: {path,size,version,pages,encrypted,encryption_method,linearized,tagged,producer,creator,
signatures:int}, metadata: {...}, xmp: bool, fonts: [{name, type, embedded, subset, encoding}], images: [{page, xref, width,
height, bpc, colorspace, filter, bytes, dpi_x, dpi_y}], annotations: {total, by_type}, forms: {fields, by_type}, attachments:
[{name, size}], javascript: int, external_links: [uri], storage: {images, fonts, content, attachments, other, overhead}
(bytes), recommendations: [str], page_sizes: [{w,h,count}]}`

### compare
`a, b, password_a?, password_b?, dpi: 72, max_pages: 50` → details: `{pages: [a,b], sizes: [a,b], text: {identical: bool,
pages: [{page, ratio, diff: [(op, text)] (truncated)}]}, visual: {pages: [{page, ssim, diff_png: tmp path|None}]},
structure: {fonts_a, fonts_b, images_a, images_b, annots_a, annots_b, bookmarks_equal, links_equal}}`

### protect
`input, output, user_password: str|"" , owner_password: str|"" (defaults to random if empty), permissions:
{print: bool, print_high: bool, copy: bool, modify: bool, annotate: bool, forms: bool, assemble: bool, accessibility: bool=True},
compress: {...}|None` → verifies output requires the user password (if set) and permissions applied.
Module `zerofigure.encryption.passwords`: `password_strength(pw) -> {score: 0..4, label, entropy_bits, feedback: [str]}`,
`generate_password(length=20, symbols=True) -> str` (uses `secrets`).

### unlock
`input, output, password` → verifies password first; output must open without a password.

### redact_scan
`input, terms: [{text, case_sensitive: bool, whole_word: bool}], patterns: ["email","phone","ssn","credit_card","iban","ip",
"date", "custom:<regex>"], pages: ""` → details: `{matches: [{id, page, rect: [x0,y0,x1,y1], text, kind}], scanned_pages: [int]
(pages without extractable text — cannot be reliably redacted by search)}`

### redact
`input, output, areas: [{page, rect: [x0,y0,x1,y1]}], terms: [...], patterns: [...], images: "remove"|"blank_area"|"none"
(default "blank_area"), graphics: bool=True, fill: "#000000", label: str|None, remove_metadata: bool=True` → genuine
redaction (content removed), full rewrite with garbage collection (no incremental update). Verification checks: every
redacted string not found via text extraction; no text inside redacted rects; images under rects modified.
details: `{redactions: int, pages: [int], warnings...}`

### metadata_inspect
`input, password?` → details: `{info: {key: value}, xmp: {present, size, preview}, thumbnails: int, annotations: {comments: int,
other: int}, hidden_layers: [name], embedded_files: [{name,size}], javascript: int, external_actions: [{type, target}],
revisions: int (incremental updates), piece_info: bool, form_fields: int}`

### metadata_clean
`input, output, remove: {info: bool, xmp: bool, thumbnails: bool, comments: bool, hidden_layers: bool,
embedded_files: bool, javascript: bool, external_actions: bool, piece_info: bool, form_data: bool}, set_info: {title?...}|None`
→ always full rewrite (drops previous revisions). Checks verify each requested removal.

### sign
`input, output, p12_path, p12_password, field_name: "Signature1", reason, location, contact, appearance: {visible: bool,
page: 0-based (-1 = last), rect: [x0,y0,x1,y1] (PDF points, origin top-left like PyMuPDF), text: str|None, show_date: bool,
image_path: str|None}` — pyHanko, incremental save (required for signatures). Verifies the produced signature.

### verify_signatures
`input, password?` → details: `{signatures: [{field, signer, signing_time, intact: bool, valid: bool, trusted: bool,
coverage: "entire_file"|"entire_revision"|"partial", modified_after: bool, docmdp_ok: bool|None, reason, location,
certificate: {subject, issuer, serial, not_before, not_after, sha256, self_signed: bool, key_usage}, warnings: [str]}]}`
Validation is offline (no OCSP/CRL fetching); untrusted roots reported as "integrity OK, signer not trusted".
Module `zerofigure.signatures.certs`: `load_p12_info(path, password) -> {subject, issuer, not_before, not_after, ...}`,
`create_self_signed_p12(path, common_name, password, days=365)` (for tests and the "create test certificate" button).

## In-process Python APIs used across modules

* `zerofigure.compression.engine.compress_file(params: dict, ctx: TaskContext) -> OperationResult` — same params as
  the `compress` op (task_compress is a thin wrapper). Used by merge/protect "compress as well" options.
* `zerofigure.encryption.protect.apply_protection(src: str, dst: str, user_password: str, owner_password: str,
  permissions: dict) -> None` — AES-256 encrypt `src` into `dst` (dst is a plain path; caller handles atomicity) and
  verify; raises OperationError. Used by compress/merge "protect as well" options.
* `zerofigure.validation.verify.verify_documents(original: str, output: str, *, mode: str, level: str, ctx,
  password: str|None = None, expect_lossless: bool) -> list[Check]` — QA engine, reusable by other tools.
* `zerofigure.validation.ssim.ssim(a: np.ndarray, b: np.ndarray) -> float` (grayscale float arrays, same shape).

### render / doc_info  (implemented by the UI owner in `zerofigure/pdf_tools/render.py`)
`render: {path, page, width_px, password?, dpi?}` → details `{png: bytes, width, height}`.
`doc_info: {path, password?}` → details `{pages, encrypted, needs_password, signatures, size, title}`.
