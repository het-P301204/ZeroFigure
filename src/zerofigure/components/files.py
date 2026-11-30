"""Drag-and-drop zone, page thumbnails, file cards and (re)orderable file lists."""
from __future__ import annotations

from zerofigure.app.performance import render_dpr

import math
import os
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QMimeData, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QDrag, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from zerofigure.components.base import Interactive, focus_ring, painter
from zerofigure.components.controls import (Badge, ElidedText, IconButton, ProgressBar, STATUS_KIND, STATUS_TEXT,
                                            Text)
from zerofigure.components.icons import paint_icon
from zerofigure.motion.engine import AnimatedFloat, Ticker, fade_in, motion
from zerofigure.themes.theme import mix, qcolor, theme, with_alpha
from zerofigure.themes.tokens import Font, Motion, Radius
from zerofigure.utils.fmt import human_size

PDF_EXT = (".pdf",)
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp", ".gif")
OFFICE_EXT = (".docx", ".doc", ".odt", ".rtf", ".xlsx", ".xls", ".ods", ".pptx", ".ppt", ".odp")
P12_EXT = (".p12", ".pfx")


def collect_files(paths: list[str], exts: tuple[str, ...], recursive: bool = True, limit: int = 20000) -> list[str]:
    """Expand dropped files/folders into a sorted, de-duplicated list of matching files."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        p = Path(raw)
        try:
            if p.is_dir():
                it = p.rglob("*") if recursive else p.glob("*")
                for f in sorted(it):
                    if f.is_file() and f.suffix.lower() in exts:
                        k = os.path.normcase(str(f))
                        if k not in seen:
                            seen.add(k)
                            out.append(str(f))
                    if len(out) >= limit:
                        break
            elif p.is_file() and p.suffix.lower() in exts:
                k = os.path.normcase(str(p))
                if k not in seen:
                    seen.add(k)
                    out.append(str(p))
        except OSError:
            continue
    return out


def dialog_filter(exts: tuple[str, ...]) -> str:
    if exts == PDF_EXT:
        return "PDF documents (*.pdf)"
    if exts == IMAGE_EXT:
        return "Images (*.jpg *.jpeg *.png *.tif *.tiff *.bmp *.webp *.gif)"
    if exts == P12_EXT:
        return "Certificates (*.p12 *.pfx)"
    pats = " ".join(f"*{e}" for e in exts)
    return f"Supported files ({pats})"


# ---------------------------------------------------------------------------------- drop zone
class DropZone(Interactive):
    """Signature drag-and-drop area with an animated document illustration."""

    files_dropped = Signal(list)

    def __init__(self, parent: QWidget | None = None, *, exts: tuple[str, ...] = PDF_EXT, multiple: bool = True,
                 folders: bool = True, title: str | None = None, subtitle: str | None = None, compact: bool = False):
        super().__init__(parent)
        self.exts = exts
        self.multiple = multiple
        self.folders = folders
        kind = "PDFs" if exts == PDF_EXT else ("images" if exts == IMAGE_EXT else "files")
        self.title = title or (f"Drop {kind} here" if multiple else f"Drop a {kind[:-1] if kind.endswith('s') else kind} here")
        self.subtitle = subtitle or ("or click to browse" + (" · folders supported" if folders and multiple else ""))
        self.compact = compact
        self.compact_title = "Add more files" if multiple else "Choose a different file"
        self.compact_subtitle = "Drop here or click to browse"
        self.setAcceptDrops(True)
        self.drag = AnimatedFloat(self, 0.0, Motion.STATE + 60, on_change=self.update)
        self.err = AnimatedFloat(self, 0.0, Motion.STATE, on_change=self.update)
        self._float = 0.0
        self._ticking = False
        self._error_text = ""
        self._shake_t0 = None
        self.setAccessibleName(self.title)
        self.setAccessibleDescription(self.subtitle)
        self.set_compact(compact)

    def set_compact(self, compact: bool) -> None:
        self.compact = compact
        self.setMinimumHeight(84 if compact else getattr(self, "full_min_height", 220))
        self.setMaximumHeight(96 if compact else 16777215)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed if compact else QSizePolicy.Policy.Expanding)
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(420, 92 if self.compact else 260)

    # interaction -------------------------------------------------------------------------
    def activate(self) -> None:
        self.browse()

    def browse(self) -> None:
        start = ""
        try:
            from zerofigure.app.context import ctx
            start = ctx().settings.get("last_open_dir", "") or ""
        except Exception:
            pass
        if self.multiple:
            files, _ = QFileDialog.getOpenFileNames(self.window(), "Select files", start, dialog_filter(self.exts))
        else:
            f, _ = QFileDialog.getOpenFileName(self.window(), "Select a file", start, dialog_filter(self.exts))
            files = [f] if f else []
        if files:
            try:
                from zerofigure.app.context import ctx
                ctx().settings.set("last_open_dir", os.path.dirname(files[0]))
            except Exception:
                pass
            self.files_dropped.emit(files)

    def _accepts(self, urls) -> bool:
        for u in urls:
            if not u.isLocalFile():
                continue
            p = u.toLocalFile()
            if os.path.isdir(p) and self.folders:
                return True
            if os.path.splitext(p)[1].lower() in self.exts:
                return True
        return False

    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md.hasUrls():
            e.acceptProposedAction()
            self.drag.to(1.0)
            self._start_tick()
            if not self._accepts(md.urls()):
                self.err.to(0.6)
        else:
            e.ignore()

    def dragLeaveEvent(self, e):
        self.drag.to(0.0)
        self.err.to(0.0)
        super().dragLeaveEvent(e)

    def dropEvent(self, e):
        self.drag.to(0.0)
        self.err.to(0.0)
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        files = collect_files(paths, self.exts, recursive=self.folders)
        if not files:
            self.show_error("Unsupported file type. Supported: " + ", ".join(x.lstrip(".").upper() for x in self.exts[:6]))
            e.ignore()
            return
        if not self.multiple:
            files = files[:1]
        e.acceptProposedAction()
        self.files_dropped.emit(files)

    def show_error(self, text: str) -> None:
        self._error_text = text
        self.err.to(1.0)
        self._shake_t0 = None
        self._start_tick()
        QTimer.singleShot(2800, self._clear_error)

    def _clear_error(self):
        self._error_text = ""
        self.err.to(0.0)

    def _start_tick(self):
        if not self._ticking and motion().level != "minimal":
            self._ticking = True
            Ticker.get().subscribe(self)

    def on_frame(self, now: float) -> None:
        self._float = now
        if self._shake_t0 is None and self._error_text:
            self._shake_t0 = now
        if self.drag.value < 0.01 and self.hover.value < 0.01 and not self._error_text:
            self._ticking = False
            Ticker.get().unsubscribe(self)
        self.update()

    def enterEvent(self, e):
        super().enterEvent(e)
        self._start_tick()

    # painting --------------------------------------------------------------------------
    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        d, h, er = self.drag.value, self.hover.value, self.err.value
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        shake = 0.0
        if self._error_text and self._shake_t0 is not None and motion().allows_movement:
            t = self._float - self._shake_t0
            if t < 0.45:
                shake = math.sin(t * 42) * 5 * (1 - t / 0.45)
        if motion().allows_movement and d > 0:
            grow = 3 * d
            r.adjust(-grow + 2, -grow + 2, grow - 2, grow - 2)
        r.translate(shake, 0)
        bg = mix(qcolor(pal.surface), mix(pal.surface, pal.accent, 0.06), d)
        bg = mix(bg, mix(pal.surface, pal.surface_2, 1.0), h * 0.5 * (1 - d))
        border = mix(mix(pal.border, pal.border_strong, h), pal.accent, d)
        border = mix(border, pal.error, er)
        p.setBrush(bg)
        pen = QPen(border, 1.5 + 0.5 * d)
        pen.setStyle(Qt.PenStyle.CustomDashLine)
        pen.setDashPattern([5, 4])
        pen.setDashOffset(-self._float * 8 * d if motion().allows_movement else 0)
        p.setPen(pen)
        p.drawRoundedRect(r, Radius.DROPZONE, Radius.DROPZONE)
        focus_ring(p, r, Radius.DROPZONE, self.focus_amt.value)
        if self.compact:
            self._paint_compact(p, r, d, er)
        else:
            self._paint_full(p, r, d, h, er)

    def _doc_path(self, rect: QRectF) -> QPainterPath:
        path = QPainterPath()
        fold = rect.width() * 0.28
        rad = 5
        path.moveTo(rect.left() + rad, rect.top())
        path.lineTo(rect.right() - fold, rect.top())
        path.lineTo(rect.right(), rect.top() + fold)
        path.lineTo(rect.right(), rect.bottom() - rad)
        path.quadTo(rect.right(), rect.bottom(), rect.right() - rad, rect.bottom())
        path.lineTo(rect.left() + rad, rect.bottom())
        path.quadTo(rect.left(), rect.bottom(), rect.left(), rect.bottom() - rad)
        path.lineTo(rect.left(), rect.top() + rad)
        path.quadTo(rect.left(), rect.top(), rect.left() + rad, rect.top())
        return path

    def _paint_docs(self, p: QPainter, cx: float, cy: float, scale: float, d: float, h: float, er: float) -> None:
        pal = theme().p
        bob = math.sin(self._float * 2.4) * 2.0 * max(d, h * 0.6) if motion().allows_movement else 0.0
        spread = 10 + 8 * d
        for i, (dx, rot, op) in enumerate(((-spread, -8 - 4 * d, 0.55), (spread, 8 + 4 * d, 0.55), (0, 0, 1.0))):
            p.save()
            w, hh = 46 * scale, 58 * scale
            p.translate(cx + dx * scale, cy - (6 * d if i == 2 else 0) * scale + (bob if i == 2 else bob * 0.4))
            p.rotate(rot * (1 if motion().allows_movement else 0.6))
            rect = QRectF(-w / 2, -hh / 2, w, hh)
            path = self._doc_path(rect)
            p.setOpacity(op)
            p.setPen(QPen(mix(mix(pal.border_strong, pal.accent, d), pal.error, er), 1.4))
            p.setBrush(qcolor(pal.surface_2) if theme().is_dark else qcolor(pal.surface))
            p.drawPath(path)
            if i == 2:
                p.setOpacity(1.0)
                p.setPen(QPen(with_alpha(pal.text_3, 0.8), 2.2 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                for k, lw in enumerate((0.55, 0.62, 0.42)):
                    y = rect.top() + rect.height() * (0.42 + k * 0.15)
                    p.drawLine(QPointF(rect.left() + 8 * scale, y), QPointF(rect.left() + 8 * scale + rect.width() * lw, y))
                p.setPen(QPen(mix(pal.accent, pal.error, er), 2.4 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                y = rect.top() + rect.height() * 0.24
                p.drawLine(QPointF(rect.left() + 8 * scale, y), QPointF(rect.left() + 8 * scale + rect.width() * 0.3, y))
            p.restore()
        # arrow badge
        p.save()
        bx, by = cx + 22 * scale, cy + 24 * scale - (4 * d if motion().allows_movement else 0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(mix(pal.accent, pal.error, er))
        p.drawEllipse(QPointF(bx, by), 12 * scale, 12 * scale)
        paint_icon(p, "error" if er > 0.5 else "upload", QRectF(bx - 8 * scale, by - 8 * scale, 16 * scale, 16 * scale),
                   qcolor(pal.on_accent), 2.2)
        p.restore()

    def _paint_full(self, p: QPainter, r: QRectF, d: float, h: float, er: float) -> None:
        pal = theme().p
        cy = r.center().y() - 26
        self._paint_docs(p, r.center().x(), cy, 1.0, d, h, er)
        p.setPen(qcolor(pal.text))
        p.setFont(theme().font(Font.SECTION, Font.SEMIBOLD))
        title = "Release to add files" if d > 0.5 and er < 0.5 else self.title
        p.drawText(QRectF(r.left(), cy + 48, r.width(), 24), Qt.AlignmentFlag.AlignCenter, title)
        p.setFont(theme().font(Font.BODY_SMALL))
        if self._error_text:
            p.setPen(qcolor(pal.error))
            p.drawText(QRectF(r.left() + 20, cy + 72, r.width() - 40, 20), Qt.AlignmentFlag.AlignCenter, self._error_text)
        else:
            p.setPen(qcolor(pal.text_2))
            p.drawText(QRectF(r.left(), cy + 72, r.width(), 20), Qt.AlignmentFlag.AlignCenter, self.subtitle)
            # the footnote sits at the bottom edge; on short zones (small windows, high scaling) it
            # would run into the subtitle, so it is left out there rather than drawn on top of it
            if r.bottom() - 34 >= cy + 96:
                p.setPen(qcolor(pal.text_3))
                p.setFont(theme().font(Font.CAPTION))
                sh = QRectF(r.left(), r.bottom() - 34, r.width(), 20)
                p.drawText(sh, Qt.AlignmentFlag.AlignCenter, "Processed locally - files never leave this computer")

    def _paint_compact(self, p: QPainter, r: QRectF, d: float, er: float) -> None:
        pal = theme().p
        ir = QRectF(r.left() + 18, r.center().y() - 18, 36, 36)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(mix(qcolor(pal.accent_soft), with_alpha(pal.error, 0.15), er))
        p.drawRoundedRect(ir, 11, 11)
        paint_icon(p, "plus" if er < 0.5 else "error", ir.adjusted(9, 9, -9, -9), mix(pal.accent_fg, pal.error, er), 2.0)
        x = ir.right() + 14
        p.setPen(qcolor(pal.text))
        avail = max(10, int(r.right() - x - 10))

        def fit(text: str) -> str:              # shorten with "…" instead of cutting a word in half
            return p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, avail)
        p.setFont(theme().font(Font.BODY, Font.SEMIBOLD))
        p.drawText(QRectF(x, r.center().y() - 19, avail, 20), Qt.AlignmentFlag.AlignVCenter,
                   fit("Release to add" if d > 0.5 else self.compact_title))
        p.setFont(theme().font(Font.CAPTION))
        if self._error_text:
            p.setPen(qcolor(pal.error))
            p.drawText(QRectF(x, r.center().y() + 1, avail, 18), Qt.AlignmentFlag.AlignVCenter, fit(self._error_text))
        else:
            p.setPen(qcolor(pal.text_2))
            p.drawText(QRectF(x, r.center().y() + 1, avail, 18), Qt.AlignmentFlag.AlignVCenter,
                       fit(self.compact_subtitle))


# ---------------------------------------------------------------------------------- thumbnails
class Thumb(QWidget):
    """Lazily rendered page thumbnail with a skeleton shimmer until the real render arrives."""

    def __init__(self, parent: QWidget | None = None, *, width: int = 44, height: int = 56, radius: float = 6):
        super().__init__(parent)
        self.setFixedSize(width, height)
        self.radius = radius
        self._img: QImage | None = None
        self._path: str | None = None
        self._page = 0
        self._failed = False
        self._fade = AnimatedFloat(self, 0.0, Motion.STATE + 80, on_change=self.update)
        self.icon_name = "file"
        theme().changed.connect(self.update)

    def load(self, path: str, page: int = 0, password: str | None = None) -> None:
        self._path, self._page = path, page
        self._img = None
        self._failed = False
        if os.path.splitext(path)[1].lower() != ".pdf":
            self._load_image(path)
            return
        try:
            from zerofigure.app.context import ctx
            dpr = render_dpr(self)
            w = int(self.width() * dpr * 1.0)
            w = max(64, int(math.ceil(w / 32.0) * 32))
            cached = ctx().renderer.cached(path, page, w)
            if cached is not None:
                self._set(cached, animate=False)
                return
            ctx().renderer.request(path, page, w, self._on_image, password or ctx().password_for(path))
        except Exception:
            self._failed = True
            self.update()

    # Thumbnails are decoded in the UI process, so only the small, mature decoders are used here, the
    # decoder is chosen from the extension (never sniffed from content, which could route a crafted file
    # to a complex plugin such as TIFF) and the size is capped. Other formats show a generic preview.
    _THUMB_FORMATS = {".png": b"png", ".jpg": b"jpeg", ".jpeg": b"jpeg", ".bmp": b"bmp", ".gif": b"gif"}

    def _load_image(self, path: str) -> None:
        img = QImage()
        try:
            import os
            from PySide6.QtGui import QImageReader
            fmt = self._THUMB_FORMATS.get(os.path.splitext(path)[1].lower())
            if fmt is not None and os.path.getsize(path) <= 80 * 1024 * 1024:
                reader = QImageReader(path, fmt)
                reader.setDecideFormatFromContent(False)
                reader.setAutoTransform(True)
                sz = reader.size()
                if sz.isValid() and sz.width() * sz.height() <= 120_000_000:
                    reader.setScaledSize(sz.scaled(self.width() * 2, self.height() * 2,
                                                   Qt.AspectRatioMode.KeepAspectRatio))
                    img = reader.read()
        except Exception:
            pass
        if not img.isNull():
            self._set(img)
        else:
            self._failed = True
            self.update()

    def _on_image(self, img) -> None:
        try:
            if img is None:
                self._failed = True
                self.update()
            else:
                self._set(img)
        except RuntimeError:
            pass

    def _set(self, img: QImage, animate: bool = True) -> None:
        self._img = img
        if animate:
            self._fade.set(0.0)
            self._fade.to(1.0)
        else:
            self._fade.set(1.0)
        self.update()

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(r, self.radius, self.radius)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(pal.surface_2))
        p.drawPath(path)
        if self._img is not None:
            p.save()
            p.setClipPath(path)
            p.setOpacity(self._fade.value)
            img = self._img
            iw, ih = img.width(), img.height()
            scale = min(r.width() / max(1, iw), r.height() / max(1, ih))
            tw, th = iw * scale, ih * scale
            target = QRectF(r.center().x() - tw / 2, r.center().y() - th / 2, tw, th)
            p.fillRect(target, Qt.GlobalColor.white)
            p.drawImage(target, img)
            p.restore()
        else:
            ic = min(r.width(), r.height()) * 0.42
            paint_icon(p, "error" if self._failed else self.icon_name,
                       QRectF(r.center().x() - ic / 2, r.center().y() - ic / 2, ic, ic),
                       qcolor(pal.error if self._failed else pal.text_3), 1.6)
        p.setOpacity(1.0)
        p.setPen(QPen(qcolor(pal.border), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)


# ---------------------------------------------------------------------------------- file card / list
class FileCard(QWidget):
    removed = Signal(object)
    clicked = Signal(object)

    def __init__(self, path: str, parent: QWidget | None = None, *, removable: bool = True, draggable: bool = False,
                 show_progress: bool = True, extra: str = ""):
        super().__init__(parent)
        self.path = path
        self.info: dict = {}
        self.draggable = draggable
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.hover = AnimatedFloat(self, 0.0, Motion.HOVER, on_change=self.update)
        self.selected = False
        self.setFixedHeight(68)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10 if not draggable else 4, 8, 8, 8)
        lay.setSpacing(12)
        if draggable:
            self.handle = IconButton("drag", "Drag to reorder", self, size=24, icon_size=16, tone="text_3")
            self.handle.setCursor(Qt.CursorShape.OpenHandCursor)
            self.handle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            lay.addWidget(self.handle)
        self.thumb = Thumb(self, width=40, height=52)
        lay.addWidget(self.thumb)
        mid = QVBoxLayout()
        mid.setSpacing(3)
        self.name = ElidedText(os.path.basename(path), "body_medium", "text", mode=Qt.TextElideMode.ElideMiddle)
        self.name.setToolTip(path)
        self.name.setMinimumWidth(60)
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        mid.addWidget(self.name)
        self.meta = ElidedText("", "caption", "text_2")
        self.meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        mid.addWidget(self.meta)
        self.progress = ProgressBar(self, height=4)
        self.progress.setVisible(False)
        mid.addWidget(self.progress)
        lay.addLayout(mid, 1)
        self.badge = Badge("", "neutral", self)
        self.badge.setVisible(False)
        lay.addWidget(self.badge)
        self.extra = Text(extra, "caption", "text_2", tabular=True)
        self.extra.setVisible(bool(extra))
        lay.addWidget(self.extra)
        if removable:
            self.remove_btn = IconButton("close", "Remove from list", self, size=28, icon_size=14)
            self.remove_btn.clicked.connect(lambda: self.removed.emit(self))
            lay.addWidget(self.remove_btn)
        self._elide()
        self._size = 0
        try:
            self._size = os.path.getsize(path)
        except OSError:
            pass
        self.set_meta()
        self.thumb.load(path)
        theme().changed.connect(self.update)

    def _elide(self):
        from PySide6.QtGui import QFontMetrics
        fm = QFontMetrics(self.name.font())
        avail = max(60, self.name.width())
        self.name.setText(fm.elidedText(os.path.basename(self.path), Qt.TextElideMode.ElideMiddle, avail))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._elide()

    def set_meta(self, pages: int | None = None, extra: str = "") -> None:
        parts = [human_size(self._size)]
        if pages:
            parts.append(f"{pages} page{'s' if pages != 1 else ''}")
        if extra:
            parts.append(extra)
        self.meta.setText("  ·  ".join(parts))

    def set_info(self, info: dict) -> None:
        self.info = info or {}
        extra = []
        if info.get("needs_password"):
            extra.append("password required")
        elif info.get("encrypted"):
            extra.append("encrypted")
        if info.get("signatures"):
            extra.append("digitally signed")
        if info.get("error"):
            extra.append("unreadable")
        self.set_meta(info.get("pages"), " · ".join(extra))

    def set_status(self, status: str | None, progress: float | None = None, text: str | None = None) -> None:
        if status is None:
            self.badge.setVisible(False)
            self.progress.setVisible(False)
            return
        kind = STATUS_KIND.get(status, "neutral")
        self.badge.set(text or STATUS_TEXT.get(status, status), kind)
        self.badge.setVisible(True)
        if status == "running":
            self.progress.setVisible(True)
            self.progress.set_value(progress)
        else:
            self.progress.setVisible(False)

    def set_extra(self, text: str, tone: str = "text_2") -> None:
        self.extra.setText(text)
        self.extra.set_tone(tone)
        self.extra.setVisible(bool(text))

    def enterEvent(self, e):
        self.hover.to(1.0)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.hover.to(0.0)
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if self.draggable and e.button() == Qt.MouseButton.LeftButton:
            self._press_pos = e.position()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self.draggable and e.buttons() & Qt.MouseButton.LeftButton and hasattr(self, "_press_pos"):
            if (e.position() - self._press_pos).manhattanLength() > 8:
                drag = QDrag(self)
                md = QMimeData()
                md.setData("application/x-zf-filecard", str(id(self)).encode())
                drag.setMimeData(md)
                pm = self.grab()
                pm.setDevicePixelRatio(self.devicePixelRatioF())
                drag.setPixmap(pm)
                drag.setHotSpot(self._press_pos.toPoint())
                del self._press_pos
                drag.exec(Qt.DropAction.MoveAction)
                return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self)
        super().mouseReleaseEvent(e)

    def paintEvent(self, _):
        p = painter(self)
        pal = theme().p
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        bg = mix(qcolor(pal.surface), qcolor(pal.surface_2), self.hover.value * 0.8)
        if self.selected:
            bg = mix(bg, qcolor(pal.accent), 0.07)
        p.setBrush(bg)
        p.setPen(QPen(mix(pal.border, pal.accent_line if self.selected else pal.border_strong,
                          1.0 if self.selected else self.hover.value), 1))
        p.drawRoundedRect(r, 14, 14)


class FileList(QScrollArea):
    """Scrollable list of FileCards. Supports drag-to-reorder when ``reorderable``."""

    changed = Signal()
    cardClicked = Signal(object)

    def __init__(self, parent: QWidget | None = None, *, reorderable: bool = False, removable: bool = True):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.reorderable = reorderable
        self.removable = removable
        self.inner = QWidget()
        self.vl = QVBoxLayout(self.inner)
        self.vl.setContentsMargins(0, 0, 6, 0)
        self.vl.setSpacing(8)
        self.vl.addStretch(1)
        self.setWidget(self.inner)
        self.cards: list[FileCard] = []
        self.setAcceptDrops(reorderable)
        self._drop_y: float | None = None
        self.inner.installEventFilter(self)

    def paths(self) -> list[str]:
        return [c.path for c in self.cards]

    def add_files(self, paths: list[str], *, on_card: Callable[[FileCard], None] | None = None) -> list[FileCard]:
        existing = {os.path.normcase(c.path) for c in self.cards}
        new = []
        for i, path in enumerate(paths):
            if os.path.normcase(path) in existing:
                continue
            card = FileCard(path, self.inner, removable=self.removable, draggable=self.reorderable)
            card.removed.connect(self.remove_card)
            card.clicked.connect(self.cardClicked.emit)
            self.vl.insertWidget(self.vl.count() - 1, card)
            self.cards.append(card)
            new.append(card)
            if on_card:
                on_card(card)
            if i < 12:
                fade_in(card, 240, delay=i * 35)
        if new:
            self.changed.emit()
        return new

    def remove_card(self, card: FileCard) -> None:
        if card in self.cards:
            self.cards.remove(card)
            card.hide()
            card.deleteLater()
            self.changed.emit()

    def clear(self) -> None:
        for c in list(self.cards):
            c.hide()
            c.deleteLater()
        self.cards.clear()
        self.changed.emit()

    def card_for(self, path: str) -> FileCard | None:
        k = os.path.normcase(path)
        for c in self.cards:
            if os.path.normcase(c.path) == k:
                return c
        return None

    # reorder via drag & drop -----------------------------------------------------------
    def dragEnterEvent(self, e):
        if e.mimeData().hasFormat("application/x-zf-filecard"):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if e.mimeData().hasFormat("application/x-zf-filecard"):
            self._drop_y = self.inner.mapFrom(self.viewport(), e.position().toPoint()).y()
            self.inner.update()
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self._drop_y = None
        self.inner.update()

    def dropEvent(self, e):
        key = bytes(e.mimeData().data("application/x-zf-filecard")).decode()
        src = next((c for c in self.cards if str(id(c)) == key), None)
        y = self.inner.mapFrom(self.viewport(), e.position().toPoint()).y()
        self._drop_y = None
        if src is None:
            return
        idx = len(self.cards)
        for i, c in enumerate(self.cards):
            if y < c.geometry().center().y():
                idx = i
                break
        old = self.cards.index(src)
        if idx > old:
            idx -= 1
        self.cards.pop(old)
        self.cards.insert(idx, src)
        self.vl.removeWidget(src)
        self.vl.insertWidget(idx, src)
        e.acceptProposedAction()
        self.inner.update()
        self.changed.emit()

    def move(self, card: FileCard, delta: int) -> None:
        i = self.cards.index(card)
        j = max(0, min(len(self.cards) - 1, i + delta))
        if i == j:
            return
        self.cards.pop(i)
        self.cards.insert(j, card)
        self.vl.removeWidget(card)
        self.vl.insertWidget(j, card)
        self.changed.emit()

    def eventFilter(self, obj, e):
        from PySide6.QtCore import QEvent
        if obj is self.inner and e.type() == QEvent.Type.Paint and self._drop_y is not None:
            p = QPainter(self.inner)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            y = self._drop_y
            best = None
            for c in self.cards:
                g = c.geometry()
                for edge in (g.top() - 4, g.bottom() + 4):
                    if best is None or abs(edge - y) < abs(best - y):
                        best = edge
            if best is not None:
                p.setPen(QPen(theme().c("accent"), 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(8, best), QPointF(self.inner.width() - 14, best))
            p.end()
        return False


QPixmap, QSize  # noqa
