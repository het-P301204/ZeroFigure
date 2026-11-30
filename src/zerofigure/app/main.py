"""ZeroFigure application entry point."""
from __future__ import annotations

import argparse
import json
import logging
import multiprocessing
import os
import sys


def _parse_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="ZeroFigure", add_help=True)
    ap.add_argument("files", nargs="*", help="PDF files or folders to open")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--compress", action="store_true", help="open the files in Compress PDF")
    g.add_argument("--protect", action="store_true", help="open the files in Protect PDF")
    g.add_argument("--open", action="store_true", help="open the files in PDF Inspector")
    ap.add_argument("--register-shell", action="store_true", help="add Explorer context-menu entries (per user)")
    ap.add_argument("--unregister-shell", action="store_true", help="remove all Explorer integration (per user)")
    ap.add_argument("--register-open-with", action="store_true",
                    help="list ZeroFigure in 'Open with' for PDFs (does not change the default app)")
    ap.add_argument("--no-intro", action="store_true", help="skip the startup animation")
    ap.add_argument("--selftest", default="", metavar="REPORT.json", help="run a headless self-test and exit")
    ap.add_argument("--screenshot", default="", help=argparse.SUPPRESS)  # internal visual QA hook
    ap.add_argument("--page", default="", help=argparse.SUPPRESS)
    ap.add_argument("--theme", default="", help=argparse.SUPPRESS)
    ap.add_argument("--size", default="", help=argparse.SUPPRESS)
    return ap.parse_known_args(argv)[0]


def _server_name(create: bool = False) -> str:
    """Pipe name with a random secret kept in the user's own data folder. Pipe names are machine-wide;
    without the secret another account could pre-create the pipe and receive this user's file paths."""
    import re
    import secrets
    from zerofigure.app.paths import data_dir
    user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    key = data_dir() / "ipc.key"
    try:
        tok = key.read_text(encoding="ascii").strip()
    except OSError:
        tok = ""
    if not re.fullmatch(r"[0-9a-f]{32}", tok):
        if not create:
            return ""
        tok = secrets.token_hex(16)
        try:
            key.write_text(tok, encoding="ascii")
        except OSError:
            pass
    return f"ZeroFigure-{''.join(ch for ch in user if ch.isalnum())[:24]}-{tok}"


def _send_to_running_instance(payload: dict) -> bool:
    from PySide6.QtNetwork import QLocalSocket
    name = _server_name()
    if not name:
        return False
    sock = QLocalSocket()
    sock.connectToServer(name)
    if not sock.waitForConnected(300):
        return False
    sock.write(json.dumps(payload).encode("utf-8"))
    sock.flush()
    sock.waitForBytesWritten(1000)
    sock.disconnectFromServer()
    return True


def main(argv: list[str] | None = None) -> int:
    multiprocessing.freeze_support()
    argv = list(sys.argv[1:] if argv is None else argv)
    args = _parse_args(argv)
    # Resolve everything relative to the launch folder, then leave it: Explorer starts us in the
    # document's folder, which must never be searched for helper programs.
    args.files = [os.path.abspath(f) for f in args.files]
    if args.selftest:
        args.selftest = os.path.abspath(args.selftest)
    if args.screenshot:
        args.screenshot = os.path.abspath(args.screenshot)
    from zerofigure.security.executables import harden_process
    harden_process()

    if args.selftest:
        from zerofigure.app.selftest import run
        return run(args.selftest)

    if args.register_shell or args.unregister_shell or args.register_open_with:
        from zerofigure.app import integration
        if args.unregister_shell:
            integration.unregister_all()
            return 0
        if args.register_shell:
            integration.register_context_menu()
        if args.register_open_with:
            integration.register_open_with()
        return 0

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication, QIcon
    from PySide6.QtWidgets import QApplication

    from zerofigure import APP_ID, APP_NAME, ORG_NAME, __version__
    from zerofigure.ui.winframe import set_app_user_model_id

    action = "compress" if args.compress else "protect" if args.protect else "open" if args.open else None
    files = [os.path.abspath(f) for f in args.files]

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    set_app_user_model_id(APP_ID)
    app = QApplication([sys.argv[0]] + [a for a in argv if a.startswith("-platform")])
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    if sys.platform.startswith("linux"):
        QGuiApplication.setDesktopFileName("zerofigure")   # taskbar icon + Wayland app id = zerofigure.desktop
    app.setOrganizationName(ORG_NAME)
    app.setQuitOnLastWindowClosed(True)

    # Single instance. The lock is taken before anything slow happens, so when Explorer starts one
    # process per selected file, all but the first wait for it and hand their files over.
    from PySide6.QtCore import QLockFile
    from zerofigure.app.paths import data_dir as _data_dir
    instance_lock = QLockFile(str(_data_dir() / "instance.lock"))
    instance_lock.setStaleLockTime(0)          # stale only when the owning process is gone
    if not args.screenshot and not instance_lock.tryLock(0):
        import time as _time
        deadline = _time.monotonic() + 20
        while _time.monotonic() < deadline:
            if _send_to_running_instance({"files": files, "action": action}):
                return 0
            if instance_lock.tryLock(150):     # the other instance exited meanwhile: become the primary
                break
        # the holder never answered: start normally rather than leave the user with nothing

    # macOS delivers Finder "Open With" and Dock drops as QFileOpenEvent instead of argv.
    from PySide6.QtCore import QEvent, QObject

    class _FileOpenFilter(QObject):
        def __init__(self):
            super().__init__()
            self.window = None
            self.pending: list[str] = []

        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Type.FileOpen:
                path = ev.file()
                if path:
                    if self.window is not None:
                        self.window._raise()
                        self.window.open_files([path], None)
                    else:
                        self.pending.append(path)
                return True
            return False

    file_open = _FileOpenFilter()
    app.installEventFilter(file_open)

    from zerofigure.app.logsetup import setup_logging
    from zerofigure.app.paths import asset_path, db_path, default_temp_root
    setup_logging()
    log = logging.getLogger("zerofigure")
    log.info("Starting %s %s", APP_NAME, __version__)

    from zerofigure.app.context import AppContext
    from zerofigure.motion.engine import motion
    from zerofigure.security.tempfiles import cleanup_stale
    from zerofigure.storage.db import Database
    from zerofigure.storage.history import History
    from zerofigure.storage.settings import Settings
    from zerofigure.themes.theme import ThemeManager
    from zerofigure.workers.jobs import JobManager
    from zerofigure.workers.render_service import RenderService

    db = Database(db_path())
    settings = Settings(db)
    if args.theme:
        settings._cache["theme"] = args.theme
    history = History(db, settings)
    theme = ThemeManager(settings)
    theme.apply_stylesheet()
    from zerofigure.app import performance
    lite = performance.lite_from_settings(settings)
    if os.environ.get("ZEROFIGURE_LITE") in ("0", "1"):     # command-line / test override
        lite = os.environ["ZEROFIGURE_LITE"] == "1"
    performance.apply(lite)
    auto_lite = lite and settings.get("lite_mode", None) is None
    motion().configure(settings.get("motion", "system"))
    settings.on_change(lambda k, v: motion().configure(v) if k == "motion" else None)

    temp_root = settings.get("temp_dir") or ""
    if temp_root and os.path.isdir(temp_root):
        # a dedicated sub-folder: clean-up must never touch the user's own files in the chosen folder
        temp_root = os.path.join(temp_root, "ZeroFigure temp")
        try:
            os.makedirs(temp_root, exist_ok=True)
        except OSError:
            temp_root = ""
    if not temp_root or not os.path.isdir(temp_root):
        temp_root = str(default_temp_root())
    try:
        cleanup_stale(temp_root)
    except Exception:
        pass
    jobs = JobManager(settings, history, temp_root)
    renderer = RenderService(temp_root, workers=1 if performance.is_lite() else 2)
    context = AppContext(settings, history, jobs, renderer, theme)

    def record(job, task):
        r = task.result or {}
        outs = r.get("outputs") or []
        history.record(op=task.op, tool=job.tool, status=r.get("status", "failed"), input_path=task.input_path,
                       output_path=outs[0]["path"] if outs else None, input_size=r.get("input_size") or 0,
                       output_size=r.get("output_size") or 0, duration=r.get("duration") or 0,
                       mode=(r.get("details") or {}).get("mode"), message=r.get("message") or "",
                       extra={"outputs": len(outs), "lossy": (r.get("details") or {}).get("lossy")})
    jobs.history_hook = record

    icon_path = asset_path("branding", "zerofigure.ico" if os.name == "nt" else "zerofigure-1024.png")
    if not icon_path.exists():
        icon_path = asset_path("branding", "zerofigure.ico")
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    from zerofigure.ui.window import MainWindow
    window = MainWindow()
    window.navigate("dashboard")

    # IPC server for later launches (context menu, file association)
    from PySide6.QtNetwork import QLocalServer
    server = QLocalServer()
    server_name = _server_name(create=True)
    QLocalServer.removeServer(server_name)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(server_name):
        log.warning("Single-instance channel unavailable; files from Explorer will open new windows")
    else:
        def _incoming():
            conn = server.nextPendingConnection()
            if conn is None:
                return

            def _read():
                try:
                    data = json.loads(bytes(conn.readAll()).decode("utf-8") or "{}")
                    window._raise()
                    if data.get("files"):
                        window.open_files([str(f) for f in data["files"]][:5000], data.get("action"))
                except Exception:
                    log.warning("Ignoring malformed IPC message")
            conn.readyRead.connect(_read)
        server.newConnection.connect(_incoming)
    context.ipc_server = server

    if args.size:
        try:
            w, h = (int(x) for x in args.size.lower().split("x"))
            window.resize(w, h)
        except ValueError:
            pass
    window.show()
    if args.page:
        window.navigate(args.page)
    show_intro = (settings.get("show_splash", True) and not args.no_intro and not args.screenshot and not files
                  and not performance.is_lite())
    if show_intro:
        from zerofigure.ui.intro import IntroOverlay
        IntroOverlay(window.centralWidget()).play()
    if not performance.is_lite():      # Lite mode: workers start on first use, not at launch
        jobs.prewarm()
        renderer.prewarm()
    if auto_lite and not settings.get("lite_mode_notice_shown", False) and not args.screenshot:
        settings.set("lite_mode_notice_shown", True)
        from PySide6.QtCore import QTimer
        QTimer.singleShot(1200, lambda: context.toast(
            "Lite mode is on", "This PC has limited memory or processors, so ZeroFigure skips animations and "
            "works on one document at a time. Change it in Settings → Performance.", "info"))
    file_open.window = window
    files = files + [p for p in file_open.pending if p not in files]
    if files:
        window.open_files(files, action)

    if args.screenshot:
        from PySide6.QtCore import QTimer

        def _shot():
            window.grab().save(args.screenshot)
            app.quit()
        QTimer.singleShot(2600, _shot)

    def _quit():
        jobs.shutdown()
        renderer.shutdown()
        server.close()
        db.close()
    app.aboutToQuit.connect(_quit)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
