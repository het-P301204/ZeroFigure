"""End-to-end UI tests: real screens, real JobManager, real isolated worker processes.

These drive the same code paths a user does (add files → run → verified result) and assert on
the results shown in the UI, the files on disk and the history database.
"""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from fixtures import factory  # noqa: E402


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def app_ctx(tmp_path_factory):
    data = tmp_path_factory.mktemp("zf-data")
    os.environ["ZEROFIGURE_DATA_DIR"] = str(data)
    app = QApplication.instance() or QApplication([])
    from zerofigure.app.context import AppContext
    from zerofigure.motion.engine import motion
    from zerofigure.storage.db import Database
    from zerofigure.storage.history import History
    from zerofigure.storage.settings import Settings
    from zerofigure.themes.theme import ThemeManager
    from zerofigure.workers.jobs import JobManager
    from zerofigure.workers.render_service import RenderService
    db = Database(data / "zf.db")
    settings = Settings(db)
    settings.set("parallel_workers", 2)
    history = History(db, settings)
    theme = ThemeManager(settings)
    theme.apply_stylesheet()
    motion().configure("minimal")
    jobs = JobManager(settings, history, str(data / "temp"))
    renderer = RenderService(str(data / "temp"))
    ctx = AppContext(settings, history, jobs, renderer, theme)

    def record(job, task):
        r = task.result or {}
        outs = r.get("outputs") or []
        history.record(op=task.op, tool=job.tool, status=r.get("status", "failed"), input_path=task.input_path,
                       output_path=outs[0]["path"] if outs else None, input_size=r.get("input_size") or 0,
                       output_size=r.get("output_size") or 0, duration=r.get("duration") or 0)
    jobs.history_hook = record
    from zerofigure.ui.window import MainWindow
    win = MainWindow()
    win.resize(1366, 768)
    win.show()
    yield app, ctx, win
    win._tearing_down = True
    jobs.shutdown()
    renderer.shutdown()
    win.close()


def wait_for(pred, timeout=120.0):
    app = QApplication.instance()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
        if pred():
            return True
        time.sleep(0.02)
    return False


def run_page(win, key: str, files: list[str], configure=None, timeout=180):
    win.navigate(key)
    page = win.host.pages[key]
    page.accept_files(files)
    # wait for doc_info of every file to arrive (thumbnails/metadata come from the render worker)
    assert wait_for(lambda: all(page.info_for(f) for f in files if f.endswith(".pdf")), 60), "doc_info never arrived"
    if configure:
        configure(page)
    page.run()
    assert page.job is not None, "the job did not start"
    assert wait_for(lambda: page.job.is_finished, timeout), "job did not finish in time"
    return page


def test_all_screens_build(app_ctx):
    _app, _ctx, win = app_ctx
    from zerofigure.ui.nav import ALL
    from zerofigure.ui.pages.base import BrokenPage
    for key in ALL:
        win.navigate(key)
        assert not isinstance(win.host.pages[key], BrokenPage), key


def test_compress_balanced_end_to_end(app_ctx, tmp_path):
    _app, ctx, win = app_ctx
    src = factory.make_image_pdf(tmp_path / "photos.pdf")
    before = sha(src)
    page = run_page(win, "compress", [str(src)], lambda p: p.opts_mode.set_mode("balanced"))
    r = page.job.tasks[0].result
    assert r["status"] in ("success", "warning"), r["message"]
    out = Path(r["outputs"][0]["path"])
    assert out.exists() and out.stat().st_size < src.stat().st_size
    assert out.name == "photos_compressed.pdf"
    assert sha(src) == before, "original must be untouched"
    assert all(c["status"] != "fail" for c in r["checks"])
    assert wait_for(lambda: page.states.currentWidget() is page.result, 5)
    assert wait_for(lambda: "smaller" in page.result.metric.text(), 5)
    rows = ctx.history.recent(5)
    assert rows and rows[0]["op"] == "compress" and rows[0]["output_size"] == out.stat().st_size
    assert ctx.history.stats().storage_saved > 0


def test_compress_lossless_keeps_original_when_not_smaller(app_ctx, tmp_path):
    _app, _ctx, win = app_ctx
    src = factory.make_image_pdf(tmp_path / "jpeg.pdf", fmt="JPEG")
    page = run_page(win, "compress", [str(src)], lambda p: p.opts_mode.set_mode("lossless"))
    r = page.job.tasks[0].result
    assert r["status"] in ("kept_original", "success")
    if r["status"] == "kept_original":
        assert not r["outputs"]
        assert page.result.badge._text == "Original kept"


def test_target_size_reports_honestly(app_ctx, tmp_path):
    _app, _ctx, win = app_ctx
    src = factory.make_image_pdf(tmp_path / "big.pdf")

    def cfg(p):
        p.opts_mode.set_mode("target")
        p.opts_mode.target_seg.set_current(7, emit=True)   # Custom
        p.opts_mode.target_custom.set_bytes(1024)          # 1 KB: unreachable
    page = run_page(win, "compress", [str(src)], cfg)
    r = page.job.tasks[0].result
    assert r["status"] == "warning"
    tgt = r["details"]["target"]
    assert tgt["met"] is False and tgt["reason"]


def test_protect_then_unlock_roundtrip(app_ctx, tmp_path):
    _app, ctx, win = app_ctx
    src = factory.make_text_pdf(tmp_path / "doc.pdf")

    def cfg(p):
        p.prot.user.setText("Correct-Horse-9")
        p.prot.confirm.setText("Correct-Horse-9")
    page = run_page(win, "protect", [str(src)], cfg)
    r = page.job.tasks[0].result
    assert r["status"] == "success", r["message"]
    enc = r["outputs"][0]["path"]
    import pikepdf
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.open(enc)
    # history must not contain the password
    import sqlite3
    dump = "\n".join(str(tuple(row)) for row in ctx.history.db.query("SELECT * FROM operations"))
    assert "Correct-Horse-9" not in dump
    # unlock through the UI with the password field
    ctx.remember_password(enc, None)
    page2 = run_page(win, "unlock", [enc], lambda p: p.pw.setText("Correct-Horse-9"))
    r2 = page2.job.tasks[0].result
    assert r2["status"] == "success", r2["message"]
    pikepdf.open(r2["outputs"][0]["path"]).close()


def test_merge_two_documents(app_ctx, tmp_path):
    _app, _ctx, win = app_ctx
    a = factory.make_text_pdf(tmp_path / "a.pdf", pages=2)
    b = factory.make_text_pdf(tmp_path / "b.pdf", pages=3)
    page = run_page(win, "merge", [str(a), str(b)])
    r = page.job.tasks[0].result
    assert r["status"] == "success", r["message"]
    import pymupdf
    with pymupdf.open(r["outputs"][0]["path"]) as d:
        assert d.page_count == 5


def test_batch_page_parallel(app_ctx, tmp_path):
    _app, _ctx, win = app_ctx
    folder = tmp_path / "in"
    (folder / "sub").mkdir(parents=True)
    factory.make_mixed_pdf(folder / "one.pdf")
    factory.make_mixed_pdf(folder / "sub" / "two.pdf")
    win.navigate("batch")
    page = win.host.pages["batch"]
    page.accept_files([str(folder)])
    assert page.table.rowCount() == 2
    page.opts.set_mode("balanced")
    page.run()
    assert wait_for(lambda: page.job is not None and page.job.is_finished, 180)
    assert page.job.count("success", "warning") == 2
    assert "Batch finished" in page.bar_title.text()


def test_redact_scan_review_apply(app_ctx, tmp_path):
    _app, _ctx, win = app_ctx
    src = factory.make_text_pdf(tmp_path / "contract.pdf", pages=2)
    win.navigate("redact")
    page = win.host.pages["redact"]
    page.load(str(src))
    assert wait_for(lambda: page.src == str(src), 30)
    for k, cb in page.pattern_checks.items():
        cb.setChecked(k == "email")
    page.scan()
    assert wait_for(lambda: bool(page.matches), 60), "no matches found"
    assert all(m["kind"] for m in page.matches)
    areas, matches = page._checked()
    page._run(areas, matches)      # the confirmation dialog is bypassed in the test
    job = page.processing.job
    assert wait_for(lambda: job.is_finished, 120)
    r = job.tasks[0].result
    assert r["status"] in ("success", "warning"), r["message"]
    import pymupdf
    with pymupdf.open(r["outputs"][0]["path"]) as d:
        text = "".join(p.get_text() for p in d)
    assert "jane.doe@example.com" not in text
    assert "ZeroFigure verifies" in text       # unrelated text is preserved


def test_default_saves_next_to_original(app_ctx, tmp_path):
    _app, _ctx, win = app_ctx
    src = factory.make_image_pdf(tmp_path / "next.pdf", pages=1)
    page = run_page(win, "compress", [str(src)], lambda p: (p.opts_mode.set_mode("balanced"),
                                                             p.out_picker.set_mode("original")))
    out = Path(page.job.tasks[0].result["outputs"][0]["path"])
    assert out.parent == src.parent


def test_save_anywhere_with_save_as(app_ctx, tmp_path, monkeypatch):
    _app, _ctx, win = app_ctx
    src = factory.make_image_pdf(tmp_path / "in.pdf", pages=1)
    target = tmp_path / "somewhere else" / "My smaller copy.pdf"
    target.parent.mkdir()
    from PySide6.QtWidgets import QFileDialog
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(target), "")))

    def cfg(p):
        p.opts_mode.set_mode("balanced")
        p.out_picker.set_mode("ask")
    page = run_page(win, "compress", [str(src)], cfg)
    r = page.job.tasks[0].result
    assert r["status"] in ("success", "warning"), r["message"]
    assert Path(r["outputs"][0]["path"]) == target and target.exists()
    page.out_picker.set_mode("original")


def test_save_as_cancel_starts_nothing(app_ctx, tmp_path, monkeypatch):
    _app, _ctx, win = app_ctx
    src = factory.make_text_pdf(tmp_path / "keep.pdf", pages=1)
    from PySide6.QtWidgets import QFileDialog
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: ("", "")))
    win.navigate("protect")
    page = win.host.pages["protect"]
    page.reset()
    page.accept_files([str(src)])
    assert wait_for(lambda: page.info_for(str(src)), 30)
    page.prot.user.setText("Abcd-1234")
    page.prot.confirm.setText("Abcd-1234")
    page.out_picker.set_mode("ask")
    page.run()
    assert page.job is None                      # cancelled Save As: no job, nothing written
    assert not list(tmp_path.glob("keep_protected*.pdf"))
    page.out_picker.set_mode("original")


def test_theme_switch_and_motion_settings(app_ctx):
    _app, _ctx, win = app_ctx
    from zerofigure.themes.theme import theme
    win.transition_theme("light")
    assert theme().p.name == "light"
    win.transition_theme("dark")
    assert theme().p.name == "dark"
