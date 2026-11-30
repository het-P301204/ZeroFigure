"""Internal visual QA: open every screen, capture screenshots, report screens that failed to build.

Usage:  python scripts/ui_snapshots.py --out build/shots --size 1440x900 --theme dark [--scale 1.25] [--pages a,b]
"""
from __future__ import annotations

import argparse
import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "build" / "shots"))
    ap.add_argument("--size", default="1440x900")
    ap.add_argument("--theme", default="dark")
    ap.add_argument("--scale", default="")
    ap.add_argument("--pages", default="")
    ap.add_argument("--files", default="", help="semicolon-separated files to load into each tool page")
    ap.add_argument("--run", action="store_true", help="also run the tool and capture processing/result states")
    a = ap.parse_args()
    if a.scale:
        os.environ["QT_SCALE_FACTOR"] = a.scale
    os.environ.setdefault("ZEROFIGURE_DATA_DIR", str(ROOT / "build" / "ui-data"))
    import multiprocessing
    multiprocessing.freeze_support()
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
    from zerofigure.workers.render_service import RenderService

    db = Database(db_path())
    settings = Settings(db)
    settings._cache["theme"] = a.theme
    theme = ThemeManager(settings)
    theme.apply_stylesheet()
    motion().configure("full")
    jobs = JobManager(settings, History(db, settings), str(default_temp_root()))
    renderer = RenderService(str(default_temp_root()))
    history = History(db, settings)
    AppContext(settings, history, jobs, renderer, theme)

    def record(job, task):  # same history hook as the application
        r = task.result or {}
        outs = r.get("outputs") or []
        history.record(op=task.op, tool=job.tool, status=r.get("status", "failed"), input_path=task.input_path,
                       output_path=outs[0]["path"] if outs else None, input_size=r.get("input_size") or 0,
                       output_size=r.get("output_size") or 0, duration=r.get("duration") or 0,
                       mode=(r.get("details") or {}).get("mode"), message=r.get("message") or "")
    jobs.history_hook = record
    from zerofigure.ui.nav import ALL
    from zerofigure.ui.pages.base import BrokenPage
    from zerofigure.ui.window import MainWindow

    w, h = (int(x) for x in a.size.split("x"))
    win = MainWindow()
    win.resize(w, h)
    win.show()
    keys = [k for k in (a.pages.split(",") if a.pages else ALL.keys()) if k]
    files = [f for f in a.files.split(";") if f]
    out = Path(a.out) / (f"{a.theme}-{a.size}" + (f"@{a.scale}" if a.scale else ""))
    out.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    state = {"i": 0}

    def step():
        if state["i"] >= len(keys):
            print("PROBLEMS:", problems or "none", flush=True)
            win._tearing_down = True
            jobs.shutdown()
            renderer.shutdown()
            app.quit()
            return
        key = keys[state["i"]]
        try:
            win.navigate(key, files=files) if files else win.navigate(key)
            page = win.host.pages.get(key)
            if isinstance(page, BrokenPage):
                problems.append(key)
        except Exception:
            problems.append(key)
            traceback.print_exc()
        QTimer.singleShot(1600 if files else 900, lambda k=key: shot(k))

    def shot(key):
        page = win.host.pages.get(key)
        if a.run and files and hasattr(page, "run") and not state.get(f"ran-{key}"):
            state[f"ran-{key}"] = True
            win.grab().save(str(out / f"{key}-setup.png"))
            try:
                page.run()
            except Exception:
                traceback.print_exc()
            state["mid"] = False

            def poll(k=key, n=[0]):
                job = getattr(win.host.pages.get(k), "job", None)
                n[0] += 1
                if job is not None and not job.is_finished and not state["mid"]:
                    state["mid"] = True
                    win.grab().save(str(out / f"{k}-processing.png"))
                if (job is not None and job.is_finished) or n[0] > 600:
                    QTimer.singleShot(1500, lambda: shot(k))
                else:
                    QTimer.singleShot(100, poll)
            QTimer.singleShot(150, poll)
            return
        win.grab().save(str(out / f"{key}.png"))
        state["i"] += 1
        step()

    QTimer.singleShot(600, step)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
