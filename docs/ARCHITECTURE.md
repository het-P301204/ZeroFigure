# ZeroFigure architecture

## Layers

```
UI (PySide6 Widgets, custom-painted)          ui/, components/, themes/, motion/
   │  JobManager (Qt signals, scheduling, pause/cancel/retry, history)      workers/jobs.py
   │  RenderService (isolated thumbnails/previews, LRU cache)               workers/render_service.py
   ▼
WorkerProcess pool (multiprocessing *spawn*)   workers/pool.py
   │  per worker: Job Object memory limit, below-normal priority, network blocked, timeout, crash recovery
   ▼
Task registry  "op" → module:function           workers/registry.py
   ▼
Business logic (UI-independent)                compression/ validation/ pdf_tools/ encryption/
                                                 signatures/ ocr/ security/  (+ utils/, storage/)
```

* Every backend operation is `task(params: dict, ctx: TaskContext) -> dict` (see `docs/CONTRACTS.md`).
  `TaskContext` provides real progress, cooperative cancel/pause and per-task scratch space.
* The UI never parses PDFs itself: page renders, document info, live watermark previews and all tools run
  in worker processes. A malformed document can crash a worker; the UI reports it and restarts the worker.
* Outputs are written with `AtomicOutput` (temporary sibling → validate → atomic rename) and never replace
  an input file. File names derived from documents are sanitised and confined to the chosen folder.

## Compression pipeline

1. Validate input, authenticate, refuse to silently invalidate signatures, check disk space.
2. Lossless structure pass (QPDF): object streams, Flate level 9 recompression, generalised filter
   re-encoding, duplicate-stream elimination, unreachable-object removal.
3. Image pass for lossy modes (per-image effective DPI from placements, downsampling above threshold,
   JPEG only where it is smaller and the image is photographic; masks/indexed/1-bit kept lossless).
4. Target-size mode: lossless first, then binary search over a quality ladder bounded by the user's
   minimum quality and resolution; honest reason when the target is unreachable.
5. Verification (`validation/verify.py`): structure, page count/sizes, per-page text, images (pixel digests
   in lossless mode), links, bookmarks, annotations, forms, fonts, tags, rendered SSIM at one or two
   resolutions. Any failure discards the output. Results larger than the input keep the original.
6. Optional protection (AES-256) — encrypted inputs keep their encryption and permissions.

## Design system and motion

`themes/tokens.py` holds all colours (independently designed light/dark palettes; validated categorical
chart palette), typography, spacing, radii, elevation and motion timings. Components paint from tokens and
switch themes via a snapshot cross-fade. `motion/engine.py` centralises animation (interruptible animated
values, springs for travelling indicators, a shared frame ticker that stops when idle or minimised) and the
motion preference (full / reduced / minimal / follow Windows). `motion/graphics.py` holds the signature
motion graphics, driven only by real job state.

## Windows integration

`ui/winframe.py`: custom title bar on a native frame (`WS_THICKFRAME|WS_CAPTION`, `WM_NCCALCSIZE`,
`WM_NCHITTEST` incl. `HTMAXBUTTON` for Snap Layouts), DWM rounded corners/border colour, taskbar progress
(ITaskbarList3). `app/integration.py`: optional per-user context menu and "Open with" registration
(HKCU, reversible, never changes the default app). Single instance via a per-user local socket.
