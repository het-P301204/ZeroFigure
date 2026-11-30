"""ZeroFigure Setup - animated installer front-end.

The visible installer is a small PySide6 app built on the ZeroFigure design system (tokens, components,
motion engine). The proven Inno Setup package does the actual work: it is embedded as a payload and run
silently (per-user, no administrator rights), while this window shows real progress parsed from Inno's
log. Uninstalling stays Inno's job (Settings → Apps), which removes files, shortcuts and registry entries.

Screens: Welcome (logo formation) → optional Customize → Installing (real progress) → Done / Error.
QA hooks (not shown to users): ``--qa-page <name> --qa-shot <png>`` and ``--auto <dir>``.
"""
from __future__ import annotations

import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import (QApplication, QFileDialog, QGraphicsOpacityEffect, QHBoxLayout, QStackedWidget,
                               QVBoxLayout, QWidget)

from zerofigure import TAGLINE, __version__
from zerofigure.components.base import painter, soft_shadow
from zerofigure.components.brand import paint_mark
from zerofigure.components.cards import SettingRow
from zerofigure.components.controls import Button, IconButton, ProgressBar, Text, Toggle
from zerofigure.components.icons import paint_icon
from zerofigure.components.inputs import LineEdit
from zerofigure.motion.engine import AnimatedFloat, Ticker, animate, ease_out_cubic, fade_in, motion
from zerofigure.motion.graphics import MotionGraphic
from zerofigure.themes.theme import ThemeManager, qcolor, theme, with_alpha
from zerofigure.themes.tokens import Font, Motion

APP_GUID = "{7B3E2F0C-5A9D-4C1E-9F64-2E0A8D71C5B3}"
UNINSTALL_KEY = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_GUID}_is1"
SHADOW = 22
W, H = 860 + 2 * SHADOW, 560 + 2 * SHADOW
TIPS = [
    "Everything runs on this PC - your PDFs are never uploaded.",
    "Press Ctrl + K in ZeroFigure to jump to any tool by name.",
    "Strict lossless mode keeps every image pixel-identical.",
    "Drop a whole folder on Batch Compression to shrink it in one go.",
    "Every result is verified against the original before it's saved.",
    "Redaction removes the content itself - not just a black box on top.",
]


# ---------------------------------------------------------------------------------- environment
def resource(*parts: str) -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS")).joinpath(*parts)
    root = Path(__file__).resolve().parents[2]
    if parts and parts[0] == "payload":
        return root.joinpath("build", "installer_core", *parts[1:])
    return root.joinpath(*parts)


def manifest() -> dict:
    try:
        return json.loads(resource("payload", "manifest.json").read_text(encoding="utf-8"))
    except Exception:
        return {"version": __version__, "files": 1500, "size": 400 * 1024 * 1024}


def default_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return str(Path(base) / "Programs" / "ZeroFigure")


def existing_install() -> dict | None:
    if os.name != "nt" or os.environ.get("ZF_SETUP_QA") == "1":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
            loc = winreg.QueryValueEx(k, "InstallLocation")[0]
            try:
                ver = winreg.QueryValueEx(k, "DisplayVersion")[0]
            except OSError:
                ver = ""
            return {"dir": loc.rstrip("\\"), "version": ver}
    except OSError:
        return None


def free_space(path: str) -> int | None:
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


# ---------------------------------------------------------------------------------- install engine
class InstallWorker(QThread):
    """Runs the embedded Inno Setup package silently and reports real progress from its log."""

    progress = Signal(int, int, str)      # files done, total, current file name
    finished_ok = Signal(bool, int, str)  # success, exit code, log path

    def __init__(self, target: str, tasks: list[str], total_files: int):
        super().__init__()
        self.target = target
        self.tasks = tasks
        self.total = max(1, total_files)

    def run(self) -> None:
        core = resource("payload", "ZeroFigure_core_setup.exe")
        log = Path(tempfile.gettempdir()) / f"ZeroFigure-setup-{int(time.time())}.log"
        args = [str(core), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER", "/CLOSEAPPLICATIONS",
                f"/DIR={self.target}", f"/TASKS={','.join(self.tasks)}", f"/LOG={log}"]
        try:
            proc = subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            log.write_text(f"Could not start the installer engine: {exc}\n", encoding="utf-8")
            self.finished_ok.emit(False, -1, str(log))
            return
        done, pos, last = 0, 0, ""
        while True:
            code = proc.poll()
            try:
                with open(log, "r", encoding="utf-8", errors="replace") as fh:
                    fh.seek(pos)
                    chunk = fh.read()
                    pos = fh.tell()
                for line in chunk.splitlines():
                    if "Dest filename:" in line:
                        done += 1
                        last = line.rsplit("\\", 1)[-1].strip()
                if chunk:
                    self.progress.emit(min(done, self.total), self.total, last)
            except OSError:
                pass
            if code is not None:
                break
            time.sleep(0.08)
        exe = Path(self.target) / "ZeroFigure.exe"
        ok = code == 0 and exe.exists()
        if ok:
            self.progress.emit(self.total, self.total, "")
        self.finished_ok.emit(ok, int(code), str(log))


# ---------------------------------------------------------------------------------- visual pieces
class Backdrop(QWidget):
    """Rounded window surface with a slow, soft aurora glow (frozen when motion is reduced)."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.phase = 0.0
        self.energy = AnimatedFloat(self, 1.0, 900, on_change=self.update)
        self._ticking = False

    def set_animated(self, on: bool) -> None:
        on = on and motion().allows_movement
        if on and not self._ticking:
            self._ticking = True
            Ticker.get().subscribe(self)
        elif not on and self._ticking:
            self._ticking = False
            Ticker.get().unsubscribe(self)

    def on_frame(self, now: float) -> None:
        w = self.window()
        if w is not None and w.isMinimized():
            return
        self.phase = now
        self.update()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect()).adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW)
        soft_shadow(p, r, 24, 36, 12, "rgba(0,0,0,0.55)", 1.0)
        p.setPen(QPen(qcolor("#262B33"), 1))
        p.setBrush(qcolor("#0E1013"))
        p.drawRoundedRect(r, 24, 24)
        p.save()
        from PySide6.QtGui import QPainterPath
        clip = QPainterPath()
        clip.addRoundedRect(r.adjusted(1, 1, -1, -1), 23, 23)
        p.setClipPath(clip)
        t = self.phase * 0.07
        e = self.energy.value
        blobs = ((0.30 + 0.06 * math.sin(t * 1.3), 0.32 + 0.05 * math.cos(t * 1.1), 0.62, pal.accent, 0.20),
                 (0.78 + 0.05 * math.cos(t * 0.9), 0.72 + 0.06 * math.sin(t * 1.4), 0.55, "#4FB8C9", 0.13),
                 (0.62 + 0.07 * math.sin(t * 0.7 + 2), 0.18 + 0.04 * math.cos(t * 1.7), 0.40, "#8AB4FF", 0.07))
        for fx, fy, fr, color, alpha in blobs:
            c = QPointF(r.left() + r.width() * fx, r.top() + r.height() * fy)
            rad = r.width() * fr
            g = QRadialGradient(c, rad)
            g.setColorAt(0.0, with_alpha(color, alpha * e))
            g.setColorAt(1.0, with_alpha(color, 0.0))
            p.fillRect(r, g)
        # fine top highlight for depth
        p.setPen(QPen(with_alpha("#FFFFFF", 0.05), 1))
        p.drawLine(QPointF(r.left() + 24, r.top() + 1), QPointF(r.right() - 24, r.top() + 1))
        p.restore()


class LogoMark(QWidget):
    """The brand mark forming: oval stroke draws on, chevrons glide in, a soft halo blooms once."""

    def __init__(self, parent: QWidget | None = None, size: int = 116):
        super().__init__(parent)
        self.setFixedSize(size + 60, size + 60)
        self.t = AnimatedFloat(self, 1.0, 1500, easing="linear", on_change=self.update)

    def play(self) -> None:
        self.t.set(0.0)
        self.t.to(1.0)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        t = self.t.value
        r = QRectF(self.rect()).adjusted(30, 30, -30, -30)
        halo = max(0.0, min(1.0, (t - 0.55) / 0.45))
        if halo > 0:
            g = QRadialGradient(r.center(), r.width() * (0.62 + 0.25 * ease_out_cubic(halo)))
            g.setColorAt(0.0, with_alpha(pal.accent, 0.22 * (1 - halo * 0.55)))
            g.setColorAt(1.0, with_alpha(pal.accent, 0.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(g)
            p.drawEllipse(r.center(), r.width() * 0.95, r.width() * 0.95)
        tile = ease_out_cubic(min(1.0, t / 0.35))
        p.save()
        p.setOpacity(tile)
        s = 0.92 + 0.08 * tile if motion().allows_movement else 1.0
        p.translate(r.center())
        p.scale(s, s)
        p.translate(-r.center())
        paint_mark(p, r, tile=True, mark=pal.accent, tile_color="#14181D",
                   draw=ease_out_cubic(min(1.0, max(0.0, (t - 0.12) / 0.45))),
                   chevrons=ease_out_cubic(max(0.0, min(1.0, (t - 0.38) / 0.4))))
        p.restore()


class Pill(QWidget):
    def __init__(self, icon: str, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.icon, self.text = icon, text
        f = theme().font(Font.BODY_SMALL, Font.MEDIUM)
        from zerofigure.components.controls import text_width
        self.setFixedSize(int(text_width(f, text) + 46), 32)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(with_alpha("#FFFFFF", 0.08), 1))
        p.setBrush(with_alpha("#FFFFFF", 0.035))
        p.drawRoundedRect(r, 16, 16)
        paint_icon(p, self.icon, QRectF(12, 8, 16, 16), qcolor(pal.accent), 1.8)
        p.setPen(qcolor(pal.text_2))
        p.setFont(theme().font(Font.BODY_SMALL, Font.MEDIUM))
        p.drawText(QRectF(34, 0, r.width() - 34, r.height()), Qt.AlignmentFlag.AlignVCenter, self.text)


class Burst(QWidget):
    """One elegant ring of mint particles when installation completes (skipped for reduced motion)."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.parts: list[tuple[float, float, float, float]] = []
        self.t0: float | None = None
        self.center = QPointF(0, 0)
        self.hide()

    def fire(self, center: QPointF) -> None:
        if not motion().allows_movement:
            return
        rnd = random.Random(7)
        self.parts = [(i / 34 * 2 * math.pi + rnd.uniform(-0.08, 0.08), rnd.uniform(90, 170), rnd.uniform(1.6, 3.4),
                       rnd.random()) for i in range(34)]
        self.center = QPointF(center)
        self.t0 = None
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        Ticker.get().subscribe(self)

    def on_frame(self, now: float) -> None:
        if self.t0 is None:
            self.t0 = now
        if now - self.t0 > 1.25:
            Ticker.get().unsubscribe(self)
            self.hide()
            return
        self.update()

    def paintEvent(self, _):
        if self.t0 is None:
            return
        p = painter(self)
        pal = theme().p
        t = min(1.0, (time.perf_counter() - self.t0) / 1.2)
        e = ease_out_cubic(t)
        p.setPen(Qt.PenStyle.NoPen)
        for ang, dist, size, tone in self.parts:
            d = dist * e
            pos = QPointF(self.center.x() + math.cos(ang) * d, self.center.y() + math.sin(ang) * d * 0.82)
            c = qcolor(pal.accent) if tone > 0.35 else qcolor("#E8FFF3")
            c.setAlphaF(max(0.0, (1 - t) ** 1.4) * 0.9)
            p.setBrush(c)
            p.drawEllipse(pos, size * (1 - 0.4 * t), size * (1 - 0.4 * t))
        ring = QColor(qcolor(pal.accent))
        ring.setAlphaF(max(0.0, 0.5 * (1 - t)))
        p.setPen(QPen(ring, 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(self.center, 40 + 110 * e, 40 + 90 * e)


# ---------------------------------------------------------------------------------- pages
def centered(*widgets: QWidget, spacing: int = 10) -> QVBoxLayout:
    lay = QVBoxLayout()
    lay.setSpacing(spacing)
    for w in widgets:
        lay.addWidget(w, 0, Qt.AlignmentFlag.AlignHCenter)
    return lay


class WelcomePage(QWidget):
    def __init__(self, win: "SetupWindow"):
        super().__init__()
        self.win = win
        lay = QVBoxLayout(self)
        lay.setContentsMargins(48, 6, 48, 26)
        lay.setSpacing(0)
        lay.addStretch(3)
        self.logo = LogoMark(self)
        lay.addWidget(self.logo, 0, Qt.AlignmentFlag.AlignHCenter)
        self.word = Text("ZeroFigure", "display", "text")
        self.word.setFont(theme().font(40, Font.SEMIBOLD, display=True))
        self.word.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.word)
        lay.addSpacing(6)
        self.tag = Text(TAGLINE, "body", "text_2")
        self.tag.setFont(theme().font(15))
        self.tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.tag)
        lay.addSpacing(20)
        pills = QHBoxLayout()
        pills.setSpacing(10)
        pills.addStretch(1)
        self.pills = [Pill("drive", "Works offline"), Pill("shield-check", "No uploads"), Pill("bolt", "No limits")]
        for pw in self.pills:
            pills.addWidget(pw)
        pills.addStretch(1)
        lay.addLayout(pills)
        lay.addSpacing(30)
        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch(1)
        self.custom = Button("Customize", "tune", "ghost")
        self.install = Button("Install ZeroFigure", "arrow-right", "primary", icon_right=True)
        self.install.setFixedHeight(46)
        self.install.setFixedWidth(self.install.width() + 26)
        btns.addWidget(self.custom)
        btns.addWidget(self.install)
        btns.addStretch(1)
        lay.addLayout(btns)
        lay.addStretch(2)
        self.foot = Text("", "caption", "text_3")
        self.foot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.foot)
        from zerofigure.components.madeby import MadeBy
        self.licence = QWidget()
        ll = QHBoxLayout(self.licence)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(0)
        ll.addStretch(1)
        made = MadeBy("caption", "text_2")
        made.layout().takeAt(made.layout().count() - 1)     # no trailing stretch inside a centred row
        ll.addWidget(made)
        ll.addWidget(Text("   ·   By installing you accept the Terms of Use and the AGPL-3.0 licence. "
                          "Nothing is uploaded, ever.", "caption", "text_3"))
        ll.addStretch(1)
        lay.addWidget(self.licence)
        self.custom.clicked.connect(lambda: win.go("options"))
        self.install.clicked.connect(win.start_install)

    def play(self) -> None:
        self.logo.play()
        for i, w in enumerate([self.word, self.tag, *self.pills, self.custom, self.install, self.foot, self.licence]):
            fade_in(w, 420, delay=520 + i * 70)


class OptionsPage(QWidget):
    def __init__(self, win: "SetupWindow"):
        super().__init__()
        self.win = win
        lay = QVBoxLayout(self)
        lay.setContentsMargins(70, 18, 70, 30)
        lay.setSpacing(14)
        lay.addWidget(Text("Customize installation", "title", "text"))
        lay.addWidget(Text("ZeroFigure installs for your account only - no administrator rights needed.",
                           "body", "text_2"))
        lay.addSpacing(6)
        lay.addWidget(Text("Install location", "small", "text_2"))
        row = QHBoxLayout()
        row.setSpacing(8)
        self.path = LineEdit(win.target, "")
        self.path.textChanged.connect(self._path_changed)
        browse = Button("Browse…", "folder", "secondary")
        browse.clicked.connect(self._browse)
        row.addWidget(self.path, 1)
        row.addWidget(browse)
        lay.addLayout(row)
        self.space = Text("", "caption", "text_3")
        lay.addWidget(self.space)
        lay.addSpacing(4)
        self.t_desktop = Toggle(False)
        self.t_context = Toggle(False)     # system integration stays opt-in
        self.t_openwith = Toggle(False)
        self.t_launch = Toggle(True)
        for title, desc, tg in (("Desktop shortcut", "", self.t_desktop),
                                ("Right-click menu for PDFs", "“Compress / Protect / Open with ZeroFigure” in Explorer",
                                 self.t_context),
                                ("Show in “Open with”", "Your default PDF app stays unchanged", self.t_openwith),
                                ("Launch ZeroFigure when finished", "", self.t_launch)):
            lay.addWidget(SettingRow(title, desc, tg))
        lay.addStretch(1)
        btns = QHBoxLayout()
        back = Button("Back", "arrow-left", "ghost")
        back.clicked.connect(lambda: win.go("welcome", back=True))
        self.install = Button("Install", "arrow-right", "primary", icon_right=True)
        self.install.clicked.connect(win.start_install)
        btns.addWidget(back)
        btns.addStretch(1)
        btns.addWidget(self.install)
        lay.addLayout(btns)
        self._path_changed(self.path.text())

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self.window(), "Choose install folder", str(Path(self.path.text()).parent))
        if d:
            p = Path(d)
            self.path.setText(str(p if p.name.lower() == "zerofigure" else p / "ZeroFigure"))

    def _path_changed(self, text: str) -> None:
        need = int(manifest().get("size", 0))
        free = free_space(text) if text.strip() else None
        ok = bool(text.strip()) and (free is None or free > need + 64 * 1024 * 1024)
        self.space.setText(f"Requires {human(need)}" + (f" · {human(free)} free on this drive" if free else ""))
        self.space.set_tone("text_3" if ok else "error")
        self.install.setEnabled(ok)
        self.win.target = text.strip()

    def tasks(self) -> list[str]:
        return [name for name, tg in (("desktopicon", self.t_desktop), ("contextmenu", self.t_context),
                                      ("openwith", self.t_openwith)) if tg.isChecked()]


class InstallPage(QWidget):
    def __init__(self, win: "SetupWindow"):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(56, 10, 64, 40)
        lay.setSpacing(40)
        self.graphic = MotionGraphic("compress", self, size=280)
        lay.addWidget(self.graphic, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(10)
        col.addStretch(1)
        self.title = Text("Installing ZeroFigure", "title", "text")
        col.addWidget(self.title)
        self.stage = Text("Preparing…", "body", "text_2")
        col.addWidget(self.stage)
        col.addSpacing(10)
        self.bar = ProgressBar(self, height=8)
        col.addWidget(self.bar)
        row = QHBoxLayout()
        self.pct = Text("0%", "body_medium", "text", tabular=True)
        self.count = Text("", "small", "text_3", tabular=True)
        row.addWidget(self.pct)
        row.addStretch(1)
        row.addWidget(self.count)
        col.addLayout(row)
        col.addSpacing(26)
        self.tip = Text("", "small", "text_2", wrap=True)
        self.tip.setMinimumHeight(40)
        self.tip_fx = QGraphicsOpacityEffect(self.tip)
        self.tip.setGraphicsEffect(self.tip_fx)
        col.addWidget(self.tip)
        col.addStretch(1)
        lay.addLayout(col, 1)
        self._tip_i = 0
        self._tip_timer = QTimer(self)
        self._tip_timer.setInterval(3800)
        self._tip_timer.timeout.connect(self._next_tip)

    def start(self) -> None:
        self.graphic.reset()
        self.graphic.running(None)
        self.bar.set_value(None)
        self.pct.setText("Starting")
        self.count.setText("")
        self.stage.setText("Preparing…")
        self._tip_i = -1
        self._next_tip()
        self._tip_timer.start()

    def _next_tip(self) -> None:
        self._tip_i = (self._tip_i + 1) % len(TIPS)

        def swap():
            self.tip.setText(TIPS[self._tip_i])
            animate(self.tip_fx, b"opacity", 1.0, 420, start=0.0)
        if self._tip_i == 0 or motion().duration(200) == 0:
            swap()
        else:
            animate(self.tip_fx, b"opacity", 0.0, 240, on_finished=swap)

    def set_progress(self, done: int, total: int, name: str) -> None:
        frac = min(0.995, done / max(1, total))
        self.bar.set_value(frac)
        self.graphic.running(frac)
        self.pct.setText(f"{int(frac * 100)}%")
        self.count.setText(f"{done:,} of {total:,} files")
        if name:
            self.stage.setText(f"Copying {name}")

    def stop(self) -> None:
        self._tip_timer.stop()


class DonePage(QWidget):
    def __init__(self, win: "SetupWindow"):
        super().__init__()
        self.win = win
        lay = QVBoxLayout(self)
        lay.setContentsMargins(48, 0, 48, 34)
        lay.setSpacing(8)
        lay.addStretch(2)
        self.graphic = MotionGraphic("compress", self, size=230)
        lay.addWidget(self.graphic, 0, Qt.AlignmentFlag.AlignHCenter)
        self.title = Text("You're all set", "title", "text")
        self.title.setFont(theme().font(30, Font.SEMIBOLD, display=True))
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.title)
        self.msg = Text("ZeroFigure is installed and ready to use - completely offline.", "body", "text_2")
        self.msg.setFont(theme().font(14.5))
        self.msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.msg)
        self.sub = Text("Find it in the Start menu. Uninstall any time from Settings → Apps.", "caption", "text_3")
        self.sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.sub)
        lay.addSpacing(26)
        btns = QHBoxLayout()
        btns.addStretch(1)
        self.close_btn = Button("Close", None, "ghost")
        self.close_btn.clicked.connect(win.close)
        self.launch = Button("Launch ZeroFigure", "arrow-right", "primary", icon_right=True)
        self.launch.setFixedHeight(46)
        self.launch.setFixedWidth(self.launch.width() + 26)
        self.launch.clicked.connect(win.launch_and_close)
        btns.addWidget(self.close_btn)
        btns.addWidget(self.launch)
        btns.addStretch(1)
        lay.addLayout(btns)
        lay.addStretch(2)

    def play(self) -> None:
        self.graphic.reset()
        self.graphic.succeed()
        for i, w in enumerate((self.title, self.msg, self.sub, self.close_btn, self.launch)):
            fade_in(w, 420, delay=260 + i * 80)
        QTimer.singleShot(380, lambda: self.win.burst.fire(
            self.graphic.mapTo(self.win, QPointF(self.graphic.width() / 2, self.graphic.height() / 2).toPoint())))
        self.launch.setFocus()


class ErrorPage(QWidget):
    def __init__(self, win: "SetupWindow"):
        super().__init__()
        self.win = win
        self.log = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(64, 0, 64, 34)
        lay.setSpacing(8)
        lay.addStretch(2)
        self.graphic = MotionGraphic("generic", self, size=200)
        lay.addWidget(self.graphic, 0, Qt.AlignmentFlag.AlignHCenter)
        self.title = Text("Installation didn't complete", "title", "text")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.title)
        self.msg = Text("", "body", "text_2", wrap=True)
        self.msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.msg)
        lay.addSpacing(20)
        btns = QHBoxLayout()
        btns.addStretch(1)
        logb = Button("Show log", "text-file", "ghost")
        logb.clicked.connect(self._show_log)
        retry = Button("Try again", "retry", "secondary")
        retry.clicked.connect(lambda: win.go("options"))
        close = Button("Close", None, "primary")
        close.clicked.connect(win.close)
        for b in (logb, retry, close):
            btns.addWidget(b)
        btns.addStretch(1)
        lay.addLayout(btns)
        lay.addStretch(2)

    def show_error(self, code: int, log: str) -> None:
        self.log = log
        reasons = {1: "Setup could not initialise.", 2: "Setup was cancelled.", 5: "Setup could not start.",
                   6: "Setup was stopped.", 7: "A preparation step failed.", 8: "A restart is required first."}
        self.msg.setText(f"{reasons.get(code, 'The installer engine reported an error')} (code {code}). "
                         "Nothing was changed outside the install folder. Check that ZeroFigure isn't running "
                         "and that you can write to the chosen folder, then try again.")
        self.graphic.reset()
        self.graphic.fail()

    def _show_log(self) -> None:
        if self.log and os.path.exists(self.log):
            os.startfile(self.log)  # opens in the user's text editor


# ---------------------------------------------------------------------------------- window
class SetupWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ZeroFigure Setup")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(W, H)
        ico = resource("assets", "branding", "zerofigure.ico")
        if ico.exists():
            self.setWindowIcon(QIcon(str(ico)))
        self.prev = existing_install()
        self.target = (self.prev or {}).get("dir") or default_dir()
        self.installing = False
        self.backdrop = Backdrop(self)
        self.backdrop.setGeometry(self.rect())
        root = QVBoxLayout(self)
        root.setContentsMargins(SHADOW + 2, SHADOW + 2, SHADOW + 2, SHADOW + 2)
        root.setSpacing(0)
        bar = QHBoxLayout()
        bar.setContentsMargins(18, 12, 12, 0)
        bar.setSpacing(8)
        self.mark = _MiniMark(self)
        bar.addWidget(self.mark)
        bar.addWidget(Text("ZeroFigure Setup", "small", "text_2"))
        bar.addStretch(1)
        mn = IconButton("minimize", "Minimise", self, size=32, icon_size=15)
        mn.clicked.connect(self.showMinimized)
        self.x_btn = IconButton("close", "Close", self, size=32, icon_size=15)
        self.x_btn.clicked.connect(self.close)
        bar.addWidget(mn)
        bar.addWidget(self.x_btn)
        root.addLayout(bar)
        self.stack = QStackedWidget(self)
        self.pages = {"welcome": WelcomePage(self), "options": OptionsPage(self), "installing": InstallPage(self),
                      "done": DonePage(self), "error": ErrorPage(self)}
        for pg in self.pages.values():
            self.stack.addWidget(pg)
        root.addWidget(self.stack, 1)
        self.burst = Burst(self)
        self._fade = _CrossFade(self.stack)
        self.worker: InstallWorker | None = None
        w = self.pages["welcome"]
        if self.prev:
            same = self.prev.get("version") == __version__
            w.install.setText("Reinstall ZeroFigure" if same else "Update ZeroFigure")
            w.install.setFixedWidth(int(w.install.sizeHint().width()) + 26)
            w.foot.setText(f"Already installed in {self.prev['dir']}")
        else:
            w.foot.setText(f"Installs for you only · no admin rights · {human(manifest().get('size', 0))}")
        self.backdrop.set_animated(True)

    # navigation ---------------------------------------------------------------------------
    def go(self, key: str, back: bool = False) -> None:
        page = self.pages[key]
        if self.stack.currentWidget() is page:
            return
        self._fade.run(self.stack.currentWidget(), page, -1 if back else 1)
        self.stack.setCurrentWidget(page)
        self.backdrop.set_animated(key in ("welcome", "done"))

    def showEvent(self, e):
        super().showEvent(e)
        if not getattr(self, "_played", False):
            self._played = True
            QTimer.singleShot(60, self.pages["welcome"].play)

    # installation ---------------------------------------------------------------------------
    def start_install(self) -> None:
        if self.installing:
            return
        opts: OptionsPage = self.pages["options"]
        target = opts.path.text().strip() or default_dir()
        self.target = target
        self.installing = True
        self.x_btn.setEnabled(False)
        page: InstallPage = self.pages["installing"]
        self.go("installing")
        page.start()
        self.worker = InstallWorker(target, opts.tasks(), int(manifest().get("files", 1500)))
        self.worker.progress.connect(page.set_progress)
        self.worker.finished_ok.connect(self._finished)
        self.worker.start()

    def _finished(self, ok: bool, code: int, log: str) -> None:
        self.installing = False
        self.x_btn.setEnabled(True)
        self.pages["installing"].stop()
        if ok:
            self.go("done")
            self.pages["done"].play()
        else:
            self.pages["error"].show_error(code, log)
            self.go("error")

    def launch_and_close(self) -> None:
        self._launched = True
        exe = Path(self.target) / "ZeroFigure.exe"
        if exe.exists():
            from PySide6.QtCore import QProcess
            QProcess.startDetached(str(exe), [], str(exe.parent))
        self.close()

    def closeEvent(self, e):
        if self.installing:
            e.ignore()
            return
        if self.stack.currentWidget() is self.pages["done"] and self.pages["options"].t_launch.isChecked() \
                and not getattr(self, "_launched", False):
            self._launched = True
            exe = Path(self.target) / "ZeroFigure.exe"
            if exe.exists():
                from PySide6.QtCore import QProcess
                QProcess.startDetached(str(exe), [], str(exe.parent))
        self.backdrop.set_animated(False)
        super().closeEvent(e)

    # window behaviour ------------------------------------------------------------------------
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() < SHADOW + 56:
            h = self.windowHandle()
            if h is not None:
                h.startSystemMove()
        super().mousePressEvent(e)

    def keyPressEvent(self, e):
        cur = self.stack.currentWidget()
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if cur is self.pages["welcome"] or cur is self.pages["options"]:
                self.start_install()
            elif cur is self.pages["done"]:
                self.launch_and_close()
            return
        if e.key() == Qt.Key.Key_Escape and not self.installing:
            self.close()
            return
        super().keyPressEvent(e)


class _MiniMark(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setFixedSize(20, 20)

    def paintEvent(self, _):
        p = painter(self)
        paint_mark(p, QRectF(self.rect()), tile=True, mark=theme().p.accent, tile_color="#14181D")


class _CrossFade(QWidget):
    """Old page slides out and fades while the new page fades in (interruptible, mouse-transparent)."""

    def __init__(self, stack: QStackedWidget):
        super().__init__(stack)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.pm = None
        self.dir = 1
        self.t = AnimatedFloat(self, 1.0, Motion.SCREEN + 60, easing="linear", on_change=self._tick)
        self.hide()

    def run(self, old: QWidget, new: QWidget, direction: int) -> None:
        if motion().duration(Motion.SCREEN) <= 0:
            return
        self.pm = old.grab()
        self.dir = direction
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self.t.set(0.0)
        self.t.to(1.0)
        fade_in(new, Motion.SCREEN + 60, delay=60)

    def _tick(self):
        if self.t.value >= 1.0:
            self.hide()
            self.pm = None
        self.update()

    def paintEvent(self, _):
        if self.pm is None:
            return
        p = QPainter(self)
        e = ease_out_cubic(self.t.value)
        p.setOpacity(1.0 - min(1.0, self.t.value * 1.6))
        dx = -28 * e * self.dir if motion().allows_movement else 0
        p.drawPixmap(QPointF(dx, 0), self.pm)


# ---------------------------------------------------------------------------------- entry points
def _setup_qt() -> QApplication:
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ZeroFigure.Setup")
    except Exception:
        pass
    app = QApplication.instance() or QApplication(sys.argv[:1])
    tm = ThemeManager(None)
    tm.set_mode("dark")       # the installer always wears the brand's dark look
    motion().configure("system")
    return app


def auto_install(target: str) -> int:
    """Headless install used by the build's verification step (no window)."""
    app = _setup_qt()
    result = {}
    w = InstallWorker(target, [], int(manifest().get("files", 1500)))
    w.finished_ok.connect(lambda ok, code, log: (result.update(ok=ok, code=code, log=log), app.quit()))
    w.start()
    app.exec()
    w.wait(5000)
    return 0 if result.get("ok") else int(result.get("code") or 1) or 1


def qa_capture(page: str, shot: str, delay: int | None = None) -> int:
    """Render a screen for visual QA (internal). Progress values shown here are illustrative."""
    app = _setup_qt()
    win = SetupWindow()
    win.show()

    def stage():
        if page == "options":
            win.go("options")
        elif page == "installing":
            win.go("installing")
            pg = win.pages["installing"]
            pg.start()
            pg.set_progress(864, 1412, "Qt6Widgets.dll")
        elif page == "done":
            win.go("done")
            win.pages["done"].play()
        elif page == "error":
            win.pages["error"].show_error(7, "")
            win.go("error")
        wait = delay if delay is not None else (2200 if page in ("welcome", "done") else 900)
        QTimer.singleShot(wait, lambda: (win.grab().save(shot), app.quit()))
    QTimer.singleShot(300 if page != "welcome" else 0, stage)
    return app.exec()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--auto" in argv:
        return auto_install(argv[argv.index("--auto") + 1])
    if "--qa-page" in argv:
        # screenshots for documentation: first-install state and a neutral profile path, so no real
        # user name or folder appears in published images
        os.environ["ZF_SETUP_QA"] = "1"
        os.environ["LOCALAPPDATA"] = r"C:\Users\you\AppData\Local"
        os.environ["USERPROFILE"] = r"C:\Users\you"
        delay = int(argv[argv.index("--qa-delay") + 1]) if "--qa-delay" in argv else None
        return qa_capture(argv[argv.index("--qa-page") + 1], argv[argv.index("--qa-shot") + 1], delay)
    app = _setup_qt()
    win = SetupWindow()
    scr = app.primaryScreen().availableGeometry()
    win.move(scr.center() - win.rect().center())
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
