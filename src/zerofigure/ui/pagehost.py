"""Lazy page container with fluid, interruptible screen transitions.

Transitions use snapshots: the outgoing page fades out while a snapshot of the incoming page
fades/slides in on a mouse-transparent overlay.  The real incoming page is live immediately,
so navigation is never blocked by animation.
"""
from __future__ import annotations

import importlib
import logging

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

from zerofigure.motion.engine import AnimatedFloat, ease_out_cubic, motion
from zerofigure.themes.theme import qcolor, theme
from zerofigure.themes.tokens import Motion
from zerofigure.ui.nav import ALL

log = logging.getLogger("zerofigure.ui")


class _Overlay(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.old: QPixmap | None = None
        self.new: QPixmap | None = None
        self.direction = 1
        self.t = AnimatedFloat(self, 0.0, Motion.SCREEN, easing="linear", on_change=self._tick)
        self.hide()

    def start(self, old: QPixmap, new: QPixmap, direction: int) -> None:
        self.old, self.new, self.direction = old, new, direction
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self.t.set(0.0)
        self.t.to(1.0)

    def finish(self) -> None:
        self.t.set(1.0)

    def _tick(self) -> None:
        if self.t.value >= 1.0:
            self.hide()
            self.old = self.new = None
        else:
            self.update()

    def paintEvent(self, _):
        if self.old is None or self.new is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.rect(), qcolor(theme().p.bg))
        t = self.t.value
        e = ease_out_cubic(t)
        out_t = min(1.0, t / 0.55)
        p.setOpacity(1.0 - out_t)
        move = motion().allows_movement
        if move:
            p.drawPixmap(QPointF(0, -6 * self.direction * out_t), self.old)
        else:
            p.drawPixmap(QPointF(0, 0), self.old)
        p.setOpacity(min(1.0, e * 1.15))
        p.drawPixmap(QPointF(0, (14 * self.direction * (1 - e)) if move else 0), self.new)


class PageHost(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget(self)
        lay.addWidget(self.stack)
        self.pages: dict[str, QWidget] = {}
        self.order = list(ALL.keys())
        self.current: str | None = None
        self.overlay = _Overlay(self)

    def page(self, key: str) -> QWidget:
        if key not in self.pages:
            item = ALL[key]
            mod_name, cls_name = item.page.split(":")
            try:
                cls = getattr(importlib.import_module(mod_name), cls_name)
                page = cls(self)
            except Exception as exc:  # a broken page must never take down the app
                log.exception("Failed to build page %s", key)
                from zerofigure.ui.pages.base import BrokenPage
                page = BrokenPage(item, exc, self)
            self.pages[key] = page
            self.stack.addWidget(page)
        return self.pages[key]

    def show_page(self, key: str, **kwargs) -> QWidget:
        page = self.page(key)
        old_key = self.current
        old_widget = self.stack.currentWidget()
        animate = old_key is not None and old_key != key and motion().duration(Motion.SCREEN) > 0 and self.isVisible()
        if self.overlay.isVisible():
            self.overlay.finish()
        old_pm = old_widget.grab() if animate and old_widget is not None else None
        self.stack.setCurrentWidget(page)
        self.current = key
        if hasattr(page, "on_enter"):
            try:
                page.on_enter(**kwargs)
            except Exception:
                log.exception("on_enter failed for %s", key)
        if animate and old_pm is not None:
            page.resize(self.stack.size())
            if page.layout() is not None:
                page.layout().activate()
            new_pm = page.grab()
            direction = 1 if self.order.index(key) >= self.order.index(old_key) else -1
            self.overlay.start(old_pm, new_pm, direction)
        return page

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.overlay.setGeometry(self.rect())


QRectF  # noqa
