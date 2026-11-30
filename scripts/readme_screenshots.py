"""Regenerate the README screenshots in docs/screenshots from synthetic demo documents.

    python scripts/readme_screenshots.py

Uses a throw-away data folder (build/readme-data) and demo files in build/demo, so no real
documents, names or folders appear in the images. Dashboard figures come from real runs.
"""
from __future__ import annotations

import os
import shutil
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
DATA = ROOT / "build" / "readme-data"
DEMO = ROOT / "build" / "demo" / "Client files"
OUT = ROOT / "docs" / "screenshots"


def _fresh(p: Path) -> None:
    if p.exists():
        shutil.rmtree(p)
    p.mkdir(parents=True)


def _photo_pages(pages: int, seed: int, noise: float = 2.5):
    """Camera-like pages: textured JPEG photos at print resolution (as a phone or scanner makes them)."""
    import io

    import numpy as np
    import pymupdf
    from PIL import Image, ImageFilter
    from fixtures import factory
    doc = pymupdf.open()
    for i in range(pages):
        rng = np.random.default_rng(seed + i)
        w, h = 2480, 1754                      # A4 landscape at 300 dpi
        base = np.asarray(factory.photo_image(w, h, seed=seed + i), dtype=np.float32)
        arr = np.clip(base + rng.normal(0, noise, (h, w, 3)), 0, 255).astype(np.uint8)
        im = Image.fromarray(arr).filter(ImageFilter.GaussianBlur(0.7))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=92)
        page = doc.new_page(width=842, height=595)
        page.insert_image(page.rect, stream=buf.getvalue())
    return doc


def _report(path: Path, text_pages: int, photos: int, seed: int) -> Path:
    import pymupdf
    from fixtures import factory
    tmp = path.with_suffix(".text.pdf")
    factory.make_text_pdf(tmp, pages=text_pages)
    doc = pymupdf.open(tmp)
    if photos:
        ph = _photo_pages(photos, seed)
        doc.insert_pdf(ph)
        ph.close()
    doc.save(path, garbage=3, deflate=True)
    doc.close()
    tmp.unlink()
    return path


def make_demo() -> dict[str, Path]:
    from fixtures import factory
    _fresh(DEMO)

    def photos(name: str, pages: int, seed: int, noise: float = 2.5) -> Path:
        d = _photo_pages(pages, seed, noise)
        d.save(DEMO / name)
        d.close()
        return DEMO / name

    return {
        "board": _report(DEMO / "Board pack - Q3 2026.pdf", 6, 3, 11),
        "survey": photos("Site survey photos.pdf", 5, 21),
        "agreement": factory.make_text_pdf(DEMO / "Supplier agreement.pdf", pages=8),
        "invoices": factory.make_scanned_pdf(DEMO / "Scanned invoices.pdf", pages=2),
        "handbook": _report(DEMO / "Employee handbook.pdf", 14, 2, 31),
        "brochure": photos("Product brochure.pdf", 4, 41, noise=5.0),
        "plans": photos("Floor plans.pdf", 3, 51, noise=4.0),
    }


def main() -> int:
    _fresh(DATA)
    OUT.mkdir(parents=True, exist_ok=True)
    os.environ["ZEROFIGURE_DATA_DIR"] = str(DATA)
    import multiprocessing
    multiprocessing.freeze_support()
    docs = make_demo()
    # show a typical older PC in the Settings screenshot instead of the real machine's hardware
    from zerofigure.app import performance
    performance.hardware = lambda: {"ram": 4 * 1024 ** 3, "cpus": 2}

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    app = QApplication(sys.argv[:1])
    from zerofigure.app.context import AppContext
    from zerofigure.app.paths import db_path, default_temp_root
    from zerofigure.motion.engine import motion
    from zerofigure.storage.db import Database
    from zerofigure.storage.history import History
    from zerofigure.storage.settings import Settings
    from zerofigure.themes.theme import ThemeManager
    from zerofigure.workers.jobs import JobManager
    from zerofigure.workers.pool import run_inline
    from zerofigure.workers.render_service import RenderService
    from zerofigure.security.paths import derive_output_path

    db = Database(db_path())
    settings = Settings(db)
    settings._cache["theme"] = "dark"
    history = History(db, settings)
    # real history for the dashboard: genuine compressions of the demo files
    for key, mode in (("board", "balanced"), ("handbook", "balanced"), ("brochure", "balanced"),
                      ("plans", "maximum"), ("agreement", "lossless")):
        src = docs[key]
        out = derive_output_path(src, "_compressed")
        r = run_inline("compress", {"input": str(src), "output": str(out), "mode": mode})
        outs = r.get("outputs") or []
        history.record(op="compress", tool="Compress PDF", status=r.get("status", "failed"), input_path=str(src),
                       output_path=outs[0]["path"] if outs else str(out), input_size=r.get("input_size") or 0,
                       output_size=r.get("output_size") or 0, duration=r.get("duration") or 0, mode=mode,
                       message=r.get("message") or "")
    r = run_inline("protect", {"input": str(docs["agreement"]), "output": str(DEMO / "Supplier agreement_protected.pdf"),
                               "user_password": "Demo-pass-2026"})
    history.record(op="protect", tool="Protect PDF", status=r.get("status", "failed"), input_path=str(docs["agreement"]),
                   output_path=str(DEMO / "Supplier agreement_protected.pdf"), input_size=r.get("input_size") or 0,
                   output_size=r.get("output_size") or 0, duration=r.get("duration") or 0)

    theme = ThemeManager(settings)
    theme.apply_stylesheet()
    motion().configure("full")
    jobs = JobManager(settings, history, str(default_temp_root()))
    renderer = RenderService(str(default_temp_root()))
    AppContext(settings, history, jobs, renderer, theme)

    def record(job, task):
        r = task.result or {}
        outs = r.get("outputs") or []
        history.record(op=task.op, tool=job.tool, status=r.get("status", "failed"), input_path=task.input_path,
                       output_path=outs[0]["path"] if outs else None, input_size=r.get("input_size") or 0,
                       output_size=r.get("output_size") or 0, duration=r.get("duration") or 0,
                       mode=(r.get("details") or {}).get("mode"), message=r.get("message") or "")
    jobs.history_hook = record

    from zerofigure.ui.window import MainWindow
    win = MainWindow()
    win.resize(1440, 900)
    win.show()
    jobs.prewarm()
    renderer.prewarm()

    plan = [
        ("dashboard", None, False),
        ("compress", [docs["survey"]], True),
        ("batch", [str(DEMO)], False),
        ("redact", [docs["agreement"]], False),
        ("inspector", [docs["board"]], False),
        ("protect", [docs["handbook"]], False),
        ("settings", None, False),
        ("settings-performance", None, False),
        ("about", None, False),
        ("dashboard-light", None, False),
    ]
    state = {"i": 0}

    def save(name: str) -> None:
        win.grab().save(str(OUT / f"{name}.png"))
        print("saved", name, flush=True)

    def step():
        if state["i"] >= len(plan):
            win._tearing_down = True
            jobs.shutdown()
            renderer.shutdown()
            app.quit()
            return
        name, files, run = plan[state["i"]]
        key = name.split("-")[0]
        try:
            if name == "settings":       # the sample older PC from above, not this machine
                os.cpu_count = lambda: 2
            if name == "dashboard-light":
                theme.set_mode("light")
                theme.changed.emit()
            win.navigate(key, files=[str(f) for f in files]) if files else win.navigate(key)
            if name == "settings-performance":   # scroll the Lite mode row into view
                from PySide6.QtCore import QPoint
                from PySide6.QtWidgets import QScrollArea
                pg = win.host.pages.get("settings")
                sa = pg.findChild(QScrollArea)
                y = pg.lite.mapTo(pg.body, QPoint(0, 0)).y()
                QTimer.singleShot(400, lambda: sa.verticalScrollBar().setValue(max(0, y - 150)))
                QTimer.singleShot(600, pg.lite.activate)        # as if clicked
        except Exception:
            traceback.print_exc()
        QTimer.singleShot(2000 if files else 1300, lambda: shoot(name, key, run))

    def shoot(name, key, run):
        page = win.host.pages.get(key)
        if run and not state.get(f"ran-{name}"):
            state[f"ran-{name}"] = True
            save(f"{name}-setup")
            page.run()
            state["mid"] = False

            def poll(n=[0]):
                job = getattr(page, "job", None)
                n[0] += 1
                if job is not None and not job.is_finished and not state["mid"] and n[0] > 4:
                    state["mid"] = True
                    save(f"{name}-processing")
                if (job is not None and job.is_finished) or n[0] > 900:
                    QTimer.singleShot(1800, lambda: (save(f"{name}-result"), advance()))
                else:
                    QTimer.singleShot(100, poll)
            QTimer.singleShot(150, poll)
            return
        save(name)
        advance()

    def advance():
        state["i"] += 1
        step()

    QTimer.singleShot(800, step)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
