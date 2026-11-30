"""Automatic layout audit: opens every screen at several window sizes and reports clipping.

Window sizes are logical pixels, i.e. what a screen looks like to the app after Windows scaling
(1920x1080 at 150 % = 1280x720 logical). For each screen (empty and with a document loaded) it reports:

* TEXT      single-line text wider than its label (cut off);
* OVERFLOW  a widget extending outside its parent (hidden part);
* CRAMPED   a wrapped paragraph squeezed into a very narrow column;
* HSCROLL   a page that needs horizontal scrolling.

Usage:  python scripts/ui_audit.py [--sizes 1280x720,1366x768] [--pages a,b] [--files x.pdf]
Exit code 1 when anything is found.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

DEFAULT_SIZES = "960x600,1097x617,1280x720,1366x768,1536x864,1920x1080"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default=DEFAULT_SIZES)
    ap.add_argument("--pages", default="")
    ap.add_argument("--theme", default="dark")
    ap.add_argument("--files", default="", help="semicolon-separated files to load into each tool page")
    ap.add_argument("--shots", default="", help="folder for screenshots of screens with findings")
    ap.add_argument("--all-shots", action="store_true", help="save a screenshot of every screen, not only failing ones")
    a = ap.parse_args()
    os.environ.setdefault("ZEROFIGURE_DATA_DIR", str(ROOT / "build" / "audit-data"))
    if os.name == "nt" and os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        # the offscreen platform does not see the Windows fonts by itself: without this every label
        # renders as empty boxes and the audit reports text that "does not fit" everywhere
        os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts"))
    import multiprocessing
    multiprocessing.freeze_support()
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QAbstractScrollArea, QApplication, QLabel, QScrollArea, QWidget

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
    motion().configure("minimal")
    history = History(db, settings)
    jobs = JobManager(settings, history, str(default_temp_root()))
    renderer = RenderService(str(default_temp_root()))
    AppContext(settings, history, jobs, renderer, theme)
    from zerofigure.ui.nav import ALL
    from zerofigure.ui.window import MainWindow

    files = [f for f in a.files.split(";") if f]
    if not files:
        from fixtures import factory
        demo = ROOT / "build" / "audit-demo.pdf"
        factory.make_mixed_pdf(demo, pages=3)
        files = [str(demo)]
    win = MainWindow()
    win.show()
    keys = [k for k in (a.pages.split(",") if a.pages else ALL.keys()) if k]
    findings: list[str] = []

    def settle(ms: int = 250) -> None:
        end = time.time() + ms / 1000
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def in_scroll_content(w: QWidget) -> bool:
        p = w.parentWidget()
        while p is not None:
            if isinstance(p, QAbstractScrollArea):
                return True
            p = p.parentWidget()
        return False

    def visible_in_window(w: QWidget) -> bool:
        return w.isVisibleTo(win) and w.width() > 0 and w.height() > 0

    def audit(where: str, root: QWidget) -> None:
        for sa in root.findChildren(QScrollArea):
            if visible_in_window(sa) and sa.horizontalScrollBar().isVisible():
                owner = sa.parentWidget()
                findings.append(f"{where}: HSCROLL {type(sa).__name__} in {type(owner).__name__ if owner else '-'} needs "
                                f"horizontal scrolling")
        for w in root.findChildren(QWidget):
            if not visible_in_window(w) or w.window() is not win:
                continue
            cls = type(w).__name__
            if cls in ("QScrollBar", "QHeaderView", "QTableCornerButton", "QLineEdit") or \
                    isinstance(w.parentWidget(), QAbstractScrollArea) and cls == "QWidget":
                continue
            par = w.parentWidget()
            if par is not None and par.objectName() == "qt_scrollarea_viewport":
                par = None              # scroll content may be larger than its viewport by design
            if par is not None and par is not win and not isinstance(par, QAbstractScrollArea):
                g = w.geometry()
                pr = QRect(0, 0, par.width(), par.height())
                scrolled = in_scroll_content(w) and type(par).__name__ == "QWidget" and \
                    isinstance(par.parentWidget(), QWidget) and \
                    type(par.parentWidget()).__name__ == "QWidget" and par.parentWidget().objectName() == "qt_scrollarea_viewport"
                over_r = g.right() - pr.right()
                over_b = g.bottom() - pr.bottom()
                if over_r > 2 and not scrolled:
                    findings.append(f"{where}: OVERFLOW {cls} '{_label(w)}' sticks out {over_r}px to the right "
                                    f"of {type(par).__name__}")
                elif over_b > 2 and not scrolled and not in_scroll_content(w):
                    findings.append(f"{where}: OVERFLOW {cls} '{_label(w)}' sticks out {over_b}px below "
                                    f"{type(par).__name__}")
            if isinstance(w, QLabel) and w.text() and not w.pixmap() and not getattr(w, "elides", False):
                fm = w.fontMetrics()
                avail = w.contentsRect().width() - 2 * w.margin()
                if not w.wordWrap():
                    need = max(fm.horizontalAdvance(line) for line in w.text().splitlines() or [""])
                    if need > avail + 2:
                        findings.append(f"{where}: TEXT '{w.text()[:50]}' needs {need}px, has {avail}px")
                elif avail < 150 and len(w.text()) > 40:
                    findings.append(f"{where}: CRAMPED wrapped text in {avail}px: '{w.text()[:50]}'")

    for size in [s for s in a.sizes.split(",") if s]:
        w_, h_ = (int(x) for x in size.split("x"))
        win.resize(w_, h_)
        settle(300)
        if win.width() > w_ + 1 or win.height() > h_ + 1:
            findings.append(f"{size}: WINDOW minimum size {win.width()}x{win.height()} is larger than the screen")
        for key in keys:
            for loaded in (False, True):
                if loaded and not hasattr(win.host.page(key), "accept_files"):
                    continue
                try:
                    win.navigate(key, files=files) if loaded else win.navigate(key)
                except Exception as exc:
                    findings.append(f"{size} {key}: ERROR {type(exc).__name__}: {exc}")
                    continue
                settle(700 if loaded else 250)
                before = len(findings)
                audit(f"{size} {key}{' +file' if loaded else ''}", win.centralWidget())
                if a.shots and (len(findings) > before or a.all_shots):
                    os.makedirs(a.shots, exist_ok=True)
                    win.grab().save(os.path.join(a.shots, f"{size}-{key}{'-file' if loaded else ''}.png"))
    uniq = list(dict.fromkeys(findings))
    for f in uniq:
        print(f)
    print(f"\n{len(uniq)} finding(s) across {len(keys)} screens x {len(a.sizes.split(','))} sizes")
    win._tearing_down = True
    jobs.shutdown()
    renderer.shutdown()
    try:
        from zerofigure.share.service import controller
        controller().stop()
    except Exception:
        pass
    return 1 if uniq else 0


def _label(w) -> str:
    for attr in ("text", "accessibleName", "objectName"):
        try:
            v = getattr(w, attr)()
            if v:
                return str(v)[:40]
        except Exception:
            continue
    return ""


if __name__ == "__main__":
    sys.exit(main())
