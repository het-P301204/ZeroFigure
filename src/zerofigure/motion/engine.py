"""Centralised motion engine.

All animation in ZeroFigure goes through this module so durations, easing and the user's
motion preference (full / reduced / minimal / follow Windows) are applied consistently.

Primitives
* :class:`AnimatedFloat` - an interruptible animated scalar for custom-painted widgets
  (hover, press, focus, selection, expand ...). Retargeting mid-flight starts from the
  current value, so rapid interaction never jumps.
* :class:`Spring` - critically-damped spring for travelling indicators (keeps velocity when
  retargeted).
* :func:`animate` - property animation with automatic replacement of a running animation.
* :func:`fade_in` / :func:`stagger_fade` - opacity reveals.
* :class:`Ticker` - shared frame clock for motion graphics; only runs while something
  is animating and pauses while the window is minimised.
"""
from __future__ import annotations

import math
import time
import weakref
from typing import Callable

from PySide6.QtCore import (QAbstractAnimation, QEasingCurve, QObject, QPropertyAnimation, Qt, QTimer,
                            QVariantAnimation, Signal)
from PySide6.QtWidgets import QGraphicsOpacityEffect, QWidget

FULL, REDUCED, MINIMAL = "full", "reduced", "minimal"


def windows_animations_enabled() -> bool:
    """Reads Windows 'Show animations in Windows' (SPI_GETCLIENTAREAANIMATION), or macOS 'Reduce motion'."""
    import sys
    if sys.platform.startswith("linux"):
        # GNOME / Cinnamon / Budgie expose this; other desktops (Xfce on Kali) default to animations on
        import os
        import subprocess
        for exe in ("/usr/bin/gsettings", "/bin/gsettings"):
            if os.path.isfile(exe):
                try:
                    out = subprocess.run([exe, "get", "org.gnome.desktop.interface", "enable-animations"],  # noqa: S603
                                         capture_output=True, text=True, timeout=2).stdout.strip()
                    return out != "false"
                except Exception:
                    return True
        return True
    if sys.platform == "darwin":
        try:
            import subprocess
            out = subprocess.run(["/usr/bin/defaults", "read", "com.apple.universalaccess", "reduceMotion"],  # noqa: S603
                                 capture_output=True, text=True, timeout=2).stdout.strip()
            return out != "1"
        except Exception:
            return True
    try:
        import ctypes
        val = ctypes.c_int(1)
        SPI_GETCLIENTAREAANIMATION = 0x1042
        if ctypes.windll.user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(val), 0):
            return bool(val.value)
    except Exception:
        pass
    return True


class MotionPrefs(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.setting = "system"
        self.level = FULL
        self.lite = False

    def configure(self, setting: str | None = None) -> None:
        if setting is not None:
            self.setting = setting or "system"
        if self.lite:
            self.level = MINIMAL          # Lite mode: no decorative animation on slow PCs
        elif self.setting == "system":
            self.level = FULL if windows_animations_enabled() else REDUCED
        elif self.setting in (FULL, REDUCED, MINIMAL):
            self.level = self.setting
        else:
            self.level = FULL
        self.changed.emit()

    def set_lite(self, on: bool) -> None:
        self.lite = bool(on)
        self.configure()

    @property
    def full(self) -> bool:
        return self.level == FULL

    @property
    def allows_movement(self) -> bool:
        """Spatial movement (slides, scale, loops). Off for reduced/minimal."""
        return self.level == FULL

    def duration(self, ms: int, *, essential: bool = False) -> int:
        """Scale a duration. Essential feedback (progress, state colour) is shortened, never removed
        entirely in reduced mode; decorative motion is removed in minimal mode."""
        if self.level == FULL:
            return int(ms)
        if self.level == REDUCED:
            return int(ms * 0.6)
        return int(ms * 0.35) if essential else 0


_PREFS = MotionPrefs()


def motion() -> MotionPrefs:
    return _PREFS


def ease(name: str = "out") -> QEasingCurve:
    curve = {
        "out": QEasingCurve.Type.OutCubic,
        "in_out": QEasingCurve.Type.InOutCubic,
        "in": QEasingCurve.Type.InCubic,
        "soft_spring": QEasingCurve.Type.OutBack,
        "linear": QEasingCurve.Type.Linear,
        "expo": QEasingCurve.Type.OutExpo,
        "quint": QEasingCurve.Type.OutQuint,
    }.get(name, QEasingCurve.Type.OutCubic)
    c = QEasingCurve(curve)
    if name == "soft_spring":
        c.setOvershoot(0.9)  # subtle - no exaggerated bounce
    return c


def ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def ease_in_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 4 * t * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


class AnimatedFloat(QObject):
    """An interruptible animated value for paint-driven widgets."""

    valueChanged = Signal(float)

    def __init__(self, parent: QObject, value: float = 0.0, duration: int = 150, easing: str = "out",
                 on_change: Callable[[], None] | None = None, essential: bool = False):
        super().__init__(parent)
        self._value = float(value)
        self._target = float(value)
        self.duration = duration
        self.essential = essential
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(ease(easing))
        self._anim.valueChanged.connect(self._on_value)
        if on_change is not None:
            self.valueChanged.connect(lambda _v: on_change())

    @property
    def value(self) -> float:
        return self._value

    @property
    def target(self) -> float:
        return self._target

    def _on_value(self, v) -> None:
        self._value = float(v)
        self.valueChanged.emit(self._value)

    def to(self, target: float, duration: int | None = None) -> None:
        target = float(target)
        if target == self._target and (self._anim.state() == QAbstractAnimation.State.Running or self._value == target):
            return
        self._target = target
        self._anim.stop()
        d = motion().duration(duration if duration is not None else self.duration, essential=self.essential)
        if d <= 0 or abs(self._value - target) < 1e-4:
            self._value = target
            self.valueChanged.emit(target)
            return
        self._anim.setDuration(d)
        self._anim.setStartValue(self._value)
        self._anim.setEndValue(target)
        self._anim.start()

    def set(self, value: float) -> None:
        self._anim.stop()
        self._target = self._value = float(value)
        self.valueChanged.emit(self._value)


class Ticker(QObject):
    """Shared ~60 fps frame clock. Subscribers are called with ``now`` (seconds).

    It stops automatically when there are no subscribers, so nothing animates while idle.
    """

    _instance: "Ticker | None" = None

    def __init__(self):
        super().__init__()
        self._subs: "weakref.WeakSet" = weakref.WeakSet()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)

    @classmethod
    def get(cls) -> "Ticker":
        if cls._instance is None:
            cls._instance = Ticker()
        return cls._instance

    def subscribe(self, obj) -> None:
        self._subs.add(obj)
        if not self._timer.isActive():
            self._timer.start()

    def unsubscribe(self, obj) -> None:
        self._subs.discard(obj)
        if not len(self._subs):
            self._timer.stop()

    def _tick(self) -> None:
        now = time.perf_counter()
        for s in list(self._subs):
            try:
                s.on_frame(now)
            except RuntimeError:
                self._subs.discard(s)
        if not len(self._subs):
            self._timer.stop()


class Spring(QObject):
    """Critically-damped spring driving a float toward a target (retargetable, keeps velocity)."""

    valueChanged = Signal(float)
    settled = Signal()

    def __init__(self, parent: QObject, value: float = 0.0, stiffness: float = 520.0, damping_ratio: float = 0.86):
        super().__init__(parent)
        self.x = float(value)
        self.v = 0.0
        self.target = float(value)
        self.k = stiffness
        self.c = 2 * damping_ratio * math.sqrt(stiffness)
        self._last: float | None = None
        self._active = False

    def to(self, target: float, *, immediate: bool = False) -> None:
        self.target = float(target)
        if immediate or not motion().allows_movement:
            if motion().level == MINIMAL or immediate:
                self.x, self.v = self.target, 0.0
                self.valueChanged.emit(self.x)
                self.settled.emit()
                return
        if not self._active:
            self._active = True
            self._last = None
            Ticker.get().subscribe(self)

    def on_frame(self, now: float) -> None:
        if self._last is None:
            self._last = now
            return
        dt = min(0.034, now - self._last)
        self._last = now
        if not motion().allows_movement:
            # reduced motion: quick ease without overshoot
            self.x += (self.target - self.x) * min(1.0, dt * 18)
            self.v = 0.0
        else:
            steps = 2
            h = dt / steps
            for _ in range(steps):
                a = -self.k * (self.x - self.target) - self.c * self.v
                self.v += a * h
                self.x += self.v * h
        self.valueChanged.emit(self.x)
        if abs(self.x - self.target) < 0.05 and abs(self.v) < 0.5:
            self.x, self.v = self.target, 0.0
            self.valueChanged.emit(self.x)
            self._active = False
            Ticker.get().unsubscribe(self)
            self.settled.emit()


_RUNNING: "weakref.WeakKeyDictionary[QObject, dict]" = weakref.WeakKeyDictionary()


def animate(target: QObject, prop: bytes, end, duration: int, *, start=None, easing: str = "out",
            on_finished: Callable[[], None] | None = None, essential: bool = False, delay: int = 0) -> QPropertyAnimation | None:
    """Animate a Qt property, replacing any running animation of the same property."""
    d = motion().duration(duration, essential=essential)
    per_obj = _RUNNING.setdefault(target, {})
    old = per_obj.pop(prop, None)
    if old is not None:
        try:
            old.stop()
        except RuntimeError:
            pass
    if d <= 0:
        target.setProperty(prop.decode(), end)
        if on_finished:
            on_finished()
        return None
    anim = QPropertyAnimation(target, prop, target)
    anim.setDuration(d)
    anim.setEasingCurve(ease(easing))
    if start is not None:
        anim.setStartValue(start)
    anim.setEndValue(end)

    def _done():
        per_obj.pop(prop, None)
        if on_finished:
            on_finished()
    anim.finished.connect(_done)
    per_obj[prop] = anim
    if delay > 0 and motion().level != MINIMAL:
        QTimer.singleShot(delay, anim.start)
    else:
        anim.start()
    return anim


def fade_in(widget: QWidget, duration: int = 220, delay: int = 0, on_finished: Callable[[], None] | None = None) -> None:
    """Opacity reveal; the effect is removed afterwards so it costs nothing at rest."""
    if motion().duration(duration) <= 0:
        widget.setGraphicsEffect(None)
        if on_finished:
            on_finished()
        return
    eff = QGraphicsOpacityEffect(widget)
    eff.setOpacity(0.0)
    widget.setGraphicsEffect(eff)

    def _clear():
        try:
            if widget.graphicsEffect() is eff:
                widget.setGraphicsEffect(None)
        except RuntimeError:
            pass
        if on_finished:
            on_finished()
    animate(eff, b"opacity", 1.0, duration, start=0.0, on_finished=_clear, delay=delay)


def stagger_fade(widgets: list[QWidget], step: int | None = None, duration: int = 260) -> None:
    from zerofigure.themes.tokens import Motion
    s = Motion.STAGGER_STEP if step is None else step
    for i, w in enumerate(widgets):
        fade_in(w, duration, delay=i * s)
