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


def _server_name() -> str:
    user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    return f"ZeroFigure-{''.join(ch for ch in user if ch.isalnum())[:32]}"


def _send_to_running_instance(payload: dict) -> bool:
    from PySide6.QtNetwork import QLocalSocket
    sock = QLocalSocket()
    sock.connectToServer(_server_name())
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
    app.setOrganizationName(ORG_NAME)
    app.setQuitOnLastWindowClosed(True)

    # single instance: forward files to the running window
    if not args.screenshot and _send_to_running_instance({"files": files, "action": action}):
        return 0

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
    motion().configure(settings.get("motion", "system"))
    settings.on_change(lambda k, v: motion().configure(v) if k == "motion" else None)

    temp_root = settings.get("temp_dir") or ""
    if not temp_root or not os.path.isdir(temp_root):
        temp_root = str(default_temp_root())
    try:
        cleanup_stale(temp_root)
    except Exception:
        pass
    jobs = JobManager(settings, history, temp_root)
    renderer = RenderService(temp_root)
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

    icon_path = asset_path("branding", "zerofigure.ico")
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    from zerofigure.ui.window import MainWindow
    window = MainWindow()
    window.navigate("dashboard")

    # IPC server for later launches (context menu, file association)
    from PySide6.QtNetwork import QLocalServer
    server = QLocalServer()
    QLocalServer.removeServer(_server_name())
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if server.listen(_server_name()):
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
    show_intro = settings.get("show_splash", True) and not args.no_intro and not args.screenshot and not files
    if show_intro:
        from zerofigure.ui.intro import IntroOverlay
        IntroOverlay(window.centralWidget()).play()
    jobs.prewarm()
    renderer.prewarm()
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
