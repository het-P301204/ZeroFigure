"""Main application window."""
from __future__ import annotations

import logging
import os

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QIcon, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QListWidget, QListWidgetItem, QMainWindow, QMenu,
                               QSystemTrayIcon, QVBoxLayout, QWidget)

from zerofigure import APP_NAME
from zerofigure.app.context import ctx
from zerofigure.components.base import painter
from zerofigure.components.feedback import ToastHost
from zerofigure.components.files import IMAGE_EXT, PDF_EXT
from zerofigure.components.icons import paint_icon
from zerofigure.components.inputs import SearchField
from zerofigure.motion.engine import AnimatedFloat, motion
from zerofigure.themes.theme import qcolor, theme
from zerofigure.themes.tokens import Font, Motion, Radius, Size
from zerofigure.ui import winframe
from zerofigure.ui.nav import ALL
from zerofigure.ui.pagehost import PageHost
from zerofigure.ui.sidebar import Sidebar
from zerofigure.ui.titlebar import TitleBar

log = logging.getLogger("zerofigure.ui")
RESIZE_BORDER = 6


class _ThemeFade(QWidget):
    """Snapshot cross-fade used when switching themes (no white/black flash)."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.pm: QPixmap | None = None
        self.t = AnimatedFloat(self, 1.0, 300, easing="in_out", on_change=self._tick)
        self.hide()

    def run(self, pm: QPixmap) -> None:
        self.pm = pm
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self.t.set(0.0)
        self.t.to(1.0)

    def _tick(self):
        if self.t.value >= 1.0:
            self.hide()
            self.pm = None
        self.update()

    def paintEvent(self, _):
        if self.pm is None:
            return
        p = QPainter(self)
        p.setOpacity(1.0 - self.t.value)
        p.drawPixmap(0, 0, self.pm)


class CommandPalette(QWidget):
    """Ctrl+K quick navigation (Raycast-style)."""

    chosen = Signal(str)

    def __init__(self, root: QWidget):
        super().__init__(root)
        self.root = root
        self.hide()
        self.scrim = AnimatedFloat(self, 0.0, Motion.MODAL - 80, on_change=self.update)
        self.panel = QWidget(self)
        self.panel.setFixedSize(560, 420)
        lay = QVBoxLayout(self.panel)
        lay.setContentsMargins(14, 14, 14, 10)
        lay.setSpacing(10)
        self.field = SearchField("Search tools and actions…", self.panel)
        lay.addWidget(self.field)
        self.list = QListWidget(self.panel)
        self.list.setFrameShape(QListWidget.Shape.NoFrame)
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list.setUniformItemSizes(True)
        lay.addWidget(self.list, 1)
        self.field.textChanged.connect(self._filter)
        self.field.returnPressed.connect(self._accept)
        self.list.itemActivated.connect(lambda _i: self._accept())
        self.field.installEventFilter(self)
        self.panel.paintEvent = self._paint_panel  # type: ignore[method-assign]
        root.installEventFilter(self)
        theme().changed.connect(self.update)

    def open(self) -> None:
        self.setGeometry(self.root.rect())
        self.panel.move((self.width() - self.panel.width()) // 2, max(60, self.height() // 6))
        self.field.clear()
        self._filter("")
        self.show()
        self.raise_()
        self.scrim.to(1.0)
        from zerofigure.motion.engine import fade_in
        fade_in(self.panel, Motion.MODAL - 80)
        self.field.setFocus()

    def close_palette(self) -> None:
        self.scrim.to(0.0)
        self.hide()

    def _filter(self, text: str) -> None:
        self.list.clear()
        t = text.strip().lower()
        for key, it in ALL.items():
            hay = f"{it.label} {it.description} {it.keywords}".lower()
            if not t or all(w in hay for w in t.split()):
                item = QListWidgetItem(f"{it.label}\n{it.description}")
                item.setData(Qt.ItemDataRole.UserRole, key)
                item.setSizeHint(item.sizeHint().expandedTo(self.list.sizeHint().__class__(10, 48)))
                self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)

    def _accept(self) -> None:
        it = self.list.currentItem()
        if it is not None:
            key = it.data(Qt.ItemDataRole.UserRole)
            self.close_palette()
            self.chosen.emit(key)

    def eventFilter(self, obj, e):
        if obj is self.field and e.type() == QEvent.Type.KeyPress:
            k = e.key()
            if k in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                row = self.list.currentRow() + (1 if k == Qt.Key.Key_Down else -1)
                self.list.setCurrentRow(max(0, min(self.list.count() - 1, row)))
                return True
            if k == Qt.Key.Key_Escape:
                self.close_palette()
                return True
        if obj is self.root and e.type() == QEvent.Type.Resize and self.isVisible():
            self.setGeometry(self.root.rect())
        return False

    def mousePressEvent(self, e):
        if not self.panel.geometry().contains(e.position().toPoint()):
            self.close_palette()

    def paintEvent(self, _):
        p = QPainter(self)
        c = qcolor(theme().p.overlay)
        c.setAlphaF(c.alphaF() * self.scrim.value)
        p.fillRect(self.rect(), c)

    def _paint_panel(self, _):
        p = painter(self.panel)
        pal = theme().p
        r = QRectF(self.panel.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(qcolor(pal.border), 1))
        p.setBrush(qcolor(pal.elevated))
        p.drawRoundedRect(r, Radius.MODAL, Radius.MODAL)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        if os.name == "nt":
            # Windows: custom title bar drawn by the app with a native (snap-aware) frame underneath.
            # macOS/Linux keep the system frame and traffic-light buttons.
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        # fits a 1080p screen at 175 % scaling (1097 x 617 logical) and other small/scaled displays
        self.setMinimumSize(960, 600)
        self.setAcceptDrops(True)
        c = ctx()
        c.window = self
        root = QWidget(self)
        root.setObjectName("ZFRoot")
        self.setCentralWidget(root)
        vl = QVBoxLayout(root)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(0)
        self.titlebar = TitleBar(self)
        vl.addWidget(self.titlebar)
        body = QWidget(root)
        hl = QHBoxLayout(body)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(0)
        self.sidebar = Sidebar(body, collapsed=bool(c.settings.get("sidebar_collapsed")))
        hl.addWidget(self.sidebar)
        self.host = PageHost(body)
        hl.addWidget(self.host, 1)
        vl.addWidget(body, 1)
        self.toasts = ToastHost(root)
        self.palette_overlay = CommandPalette(root)
        self.theme_fade = _ThemeFade(root)
        self.sidebar.navigated.connect(self.navigate)
        self.sidebar.collapsedChanged.connect(lambda v: c.settings.set("sidebar_collapsed", v))
        self.titlebar.searchRequested.connect(self.palette_overlay.open)
        self.titlebar.themeRequested.connect(self.cycle_theme)
        self.titlebar.activityClicked.connect(lambda: self.navigate("batch"))
        self.palette_overlay.chosen.connect(self.navigate)
        theme().changed.connect(self._on_theme)
        self._native_ok = False
        self._taskbar = winframe.TaskbarProgress()
        self._tray: QSystemTrayIcon | None = None
        c.jobs.activityChanged.connect(self._on_activity)
        c.jobs.jobFinished.connect(self._on_job_finished)
        self._shortcuts()
        self._restore_geometry()

    # ------------------------------------------------------------------ navigation
    def navigate(self, key: str, **kwargs) -> None:
        if key not in ALL:
            return
        self.sidebar.select(key)
        self.host.show_page(key, **kwargs)
        self.titlebar.brand.set_title(ALL[key].label if key != "dashboard" else "")

    def open_files(self, paths: list[str], action: str | None = None) -> None:
        """Route files from Explorer (drop, context menu, file association, second instance)."""
        paths = [p for p in paths if p and os.path.exists(p)]
        if not paths:
            return
        target = {"compress": "compress", "protect": "protect", "open": "inspector"}.get(action or "", None)
        if target is None:
            page = self.host.pages.get(self.host.current or "")
            if page is not None and hasattr(page, "accept_files") and self.host.current not in ("dashboard",):
                page.accept_files(paths)
                return
            pdfs = [p for p in paths if p.lower().endswith(".pdf")]
            imgs = [p for p in paths if p.lower().endswith(IMAGE_EXT)]
            if pdfs:
                target = "batch" if len(pdfs) > 1 or any(os.path.isdir(p) for p in paths) else "compress"
            elif imgs:
                target = "convert"
            else:
                target = "batch"
        self.navigate(target, files=paths)

    # ------------------------------------------------------------------ theme
    def cycle_theme(self) -> None:
        order = ["system", "dark", "light"]
        cur = theme().mode
        self.transition_theme(order[(order.index(cur) + 1) % 3] if cur in order else "dark")

    def transition_theme(self, mode: str) -> None:
        root = self.centralWidget()
        if motion().duration(300) > 0 and self.isVisible():
            pm = root.grab()
            theme().set_mode(mode)
            self.theme_fade.run(pm)
        else:
            theme().set_mode(mode)
        theme().changed.emit()  # make sure the titlebar icon refreshes even when the palette is unchanged

    def _on_theme(self) -> None:
        self.centralWidget().update()
        if self._native_ok:
            b = qcolor(theme().p.border)
            winframe.apply_frame_theme(int(self.winId()), theme().is_dark, (b.red(), b.green(), b.blue()))

    # ------------------------------------------------------------------ native frame
    def showEvent(self, e):
        super().showEvent(e)
        if not self._native_ok and os.name == "nt":
            self._native_ok = winframe.setup_native_frame(int(self.winId()), theme().is_dark)
            self._on_theme()

    def nativeEvent(self, event_type, message):
        if not self._native_ok or getattr(self, "_tearing_down", False):
            return super().nativeEvent(event_type, message)
        try:
            msg = winframe.msg_from(message)
            # never call winId() here: during teardown it re-creates the native window and recurses
            hwnd = int(msg.hWnd or 0)
            m = msg.message
            if m == winframe.WM_NCCALCSIZE:
                return winframe.handle_nccalcsize(hwnd, msg)
            if m == winframe.WM_NCHITTEST:
                return True, self._hit_test()
            if m in (winframe.WM_NCMOUSEMOVE, winframe.WM_NCLBUTTONDOWN, winframe.WM_NCLBUTTONUP,
                     winframe.WM_NCLBUTTONDBLCLK):
                if msg.wParam == winframe.HTMAXBUTTON:
                    mb = self.titlebar.max_btn
                    if m == winframe.WM_NCMOUSEMOVE:
                        mb.set_native_hover(True)
                    elif m == winframe.WM_NCLBUTTONDOWN:
                        mb.press.to(1.0)
                        return True, 0
                    elif m == winframe.WM_NCLBUTTONUP:
                        mb.press.to(0.0)
                        self.titlebar.toggle_max()
                        return True, 0
                    return True, 0
                self.titlebar.max_btn.set_native_hover(False)
            if m in (winframe.WM_NCMOUSELEAVE, winframe.WM_MOUSELEAVE):
                self.titlebar.max_btn.set_native_hover(False)
        except Exception:
            pass
        return super().nativeEvent(event_type, message)

    def _hit_test(self) -> int:
        pos = self.mapFromGlobal(QCursor.pos())
        x, y, w, h = pos.x(), pos.y(), self.width(), self.height()
        if not self.isMaximized() and not self.isFullScreen():
            b = RESIZE_BORDER
            left, right, top, bottom = x < b, x >= w - b, y < b, y >= h - b
            if top and left:
                return winframe.HTTOPLEFT
            if top and right:
                return winframe.HTTOPRIGHT
            if bottom and left:
                return winframe.HTBOTTOMLEFT
            if bottom and right:
                return winframe.HTBOTTOMRIGHT
            if left:
                return winframe.HTLEFT
            if right:
                return winframe.HTRIGHT
            if top:
                return winframe.HTTOP
            if bottom:
                return winframe.HTBOTTOM
        tb = self.titlebar
        if y < tb.height() and not self.isFullScreen():
            local = tb.mapFrom(self, pos)
            if tb.max_btn.geometry().contains(local):
                return winframe.HTMAXBUTTON
            if tb.is_caption_point(local):
                return winframe.HTCAPTION
        return winframe.HTCLIENT

    # ------------------------------------------------------------------ responsive sidebar
    AUTO_COLLAPSE_BELOW = 1180     # logical px (e.g. 1080p at 150-175 % scaling)
    AUTO_EXPAND_FROM = 1240

    def resizeEvent(self, e):
        super().resizeEvent(e)
        sb = getattr(self, "sidebar", None)
        if sb is None:
            return
        w = self.width()
        if w < self.AUTO_COLLAPSE_BELOW and not sb.collapsed:
            sb.set_collapsed(True, user=False)
        elif w >= self.AUTO_EXPAND_FROM and sb.collapsed and not sb.user_choice:
            sb.set_collapsed(False, user=False)

    def changeEvent(self, e):
        if e.type() == QEvent.Type.WindowStateChange:
            self.titlebar.sync_max_icon()
        super().changeEvent(e)

    # ------------------------------------------------------------------ drag & drop from Explorer
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        e.acceptProposedAction()
        self.open_files(paths)

    # ------------------------------------------------------------------ activity / notifications
    def _on_activity(self) -> None:
        active, frac, paused = ctx().jobs.aggregate_progress()
        n = len(ctx().jobs.active_jobs())
        self.titlebar.activity.set_activity(active, frac, n)
        if os.name == "nt" and self._native_ok:
            hwnd = int(self.winId())
            tb = self._taskbar
            if not active:
                tb.set_state(hwnd, tb.TBPF_NOPROGRESS)
            elif paused:
                tb.set_state(hwnd, tb.TBPF_PAUSED)
            elif frac is None:
                tb.set_state(hwnd, tb.TBPF_INDETERMINATE)
            else:
                tb.set_state(hwnd, tb.TBPF_NORMAL)
                tb.set_value(hwnd, int(frac * 1000), 1000)

    def _on_job_finished(self, job) -> None:
        if not ctx().settings.get("notifications", True):
            return
        if self.isActiveWindow() and not self.isMinimized():
            return
        failed = job.count("failed")
        done = job.count("success", "warning", "kept_original")
        title = f"{job.title} - {'finished' if not failed else 'finished with errors'}"
        msg = f"{done} completed" + (f", {failed} failed" if failed else "")
        self.notify(title, msg, error=bool(failed))

    def notify(self, title: str, message: str, error: bool = False) -> None:
        try:
            if self._tray is None:
                self._tray = QSystemTrayIcon(self.windowIcon(), self)
                menu = QMenu()
                menu.addAction("Show ZeroFigure", self._raise)
                menu.addAction("Quit", QApplication.instance().quit)
                self._tray.setContextMenu(menu)
                self._tray.activated.connect(lambda *_: self._raise())
                self._tray.messageClicked.connect(self._raise)
                self._tray.setToolTip(APP_NAME)
            self._tray.show()
            icon = QSystemTrayIcon.MessageIcon.Warning if error else QSystemTrayIcon.MessageIcon.Information
            self._tray.showMessage(title, message, icon, 6000)
        except Exception:
            pass

    def _raise(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------------------------ shortcuts / geometry
    def _shortcuts(self) -> None:
        def sc(seq, fn):
            s = QShortcut(QKeySequence(seq), self)
            s.setContext(Qt.ShortcutContext.ApplicationShortcut)
            s.activated.connect(fn)
        sc("Ctrl+K", self.palette_overlay.open)
        sc("Ctrl+B", self.sidebar.toggle)
        sc("Ctrl+,", lambda: self.navigate("settings"))
        sc("Ctrl+1", lambda: self.navigate("dashboard"))
        sc("Ctrl+2", lambda: self.navigate("compress"))
        sc("Ctrl+3", lambda: self.navigate("batch"))
        sc("Ctrl+H", lambda: self.navigate("history"))
        sc("Ctrl+Shift+L", self.cycle_theme)
        sc("F11", lambda: self.showNormal() if self.isFullScreen() else self.showFullScreen())
        sc("Ctrl+O", self._open_shortcut)

    def _open_shortcut(self) -> None:
        page = self.host.pages.get(self.host.current or "")
        if page is not None and hasattr(page, "browse"):
            page.browse()

    def _restore_geometry(self) -> None:
        geo = ctx().settings.get("window_geometry")
        restored = False
        if geo:
            try:
                from PySide6.QtCore import QByteArray
                restored = self.restoreGeometry(QByteArray.fromBase64(geo.encode("ascii")))
            except Exception:
                restored = False
        if not restored:
            scr = QApplication.primaryScreen().availableGeometry()
            w, h = min(1440, int(scr.width() * 0.86)), min(920, int(scr.height() * 0.88))
            self.resize(max(w, 1080), max(h, 680))
            self.move(scr.center() - QPoint(self.width() // 2, self.height() // 2))

    def closeEvent(self, e):
        jobs = ctx().jobs.active_jobs()
        if jobs and not getattr(self, "_confirmed_close", False):
            from zerofigure.components.feedback import confirm
            e.ignore()

            def _res(ok: bool):
                if ok:
                    self._confirmed_close = True
                    self.close()
            confirm(self, "Operations are still running",
                    f"{len(jobs)} job(s) are in progress. Closing cancels them; original files stay untouched.",
                    confirm_text="Cancel jobs and quit", danger=True, on_result=_res)
            return
        try:
            ctx().settings.set("window_geometry", bytes(self.saveGeometry().toBase64()).decode("ascii"))
        except Exception:
            pass
        if self._tray is not None:
            self._tray.hide()
        self._tearing_down = True
        super().closeEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), qcolor(theme().p.bg))


QIcon, QTimer, Font, Size, paint_icon, PDF_EXT  # noqa
