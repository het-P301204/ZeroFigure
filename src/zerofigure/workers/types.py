"""Shared types for document operations.

Every backend operation ("task") is a function ``fn(params: dict, ctx: TaskContext) -> dict``
that returns ``OperationResult(...).to_dict()``.  Tasks run inside isolated worker
processes (see :mod:`zerofigure.workers.pool`) but can also be called directly, e.g. from
tests, with ``TaskContext.null()``.
"""
from __future__ import annotations

import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

# Result status values
SUCCESS = "success"          # operation completed and output validated
WARNING = "warning"          # output produced but with caveats (e.g. target size not met)
FAILED = "failed"            # no (valid) output produced
KEPT_ORIGINAL = "kept_original"  # optimisation would not reduce size; original retained
CANCELLED = "cancelled"

# Verification check statuses
PASS, WARN, FAIL, SKIP, INFO = "pass", "warn", "fail", "skip", "info"


class Cancelled(Exception):
    """Raised by :meth:`TaskContext.check` when the user cancelled the task."""


class OperationError(Exception):
    """An expected, user-facing failure (wrong password, invalid file, ...).

    ``message`` must be safe to show to the user and must never contain secrets.
    """

    def __init__(self, message: str, *, code: str = "error", hint: str | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.hint = hint


@dataclass
class Check:
    name: str
    status: str  # pass|warn|fail|skip|info
    detail: str = ""


@dataclass
class OutputFile:
    path: str
    size: int = 0
    label: str = ""
    pages: int | None = None


@dataclass
class OperationResult:
    op: str
    status: str = SUCCESS
    message: str = ""
    inputs: list[str] = field(default_factory=list)
    outputs: list[OutputFile] = field(default_factory=list)
    input_size: int = 0
    output_size: int = 0
    duration: float = 0.0
    warnings: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)
    checks: list[Check] = field(default_factory=list)

    def add_check(self, name: str, status: str, detail: str = "") -> None:
        self.checks.append(Check(name, status, detail))

    @property
    def verification_failed(self) -> bool:
        return any(c.status == FAIL for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def failed_result(op: str, message: str, *, inputs: list[str] | None = None, code: str = "error",
                  hint: str | None = None) -> dict[str, Any]:
    r = OperationResult(op=op, status=FAILED, message=message, inputs=list(inputs or []))
    r.details["error_code"] = code
    if hint:
        r.details["hint"] = hint
    return r.to_dict()


EmitFn = Callable[..., None]


class TaskContext:
    """Progress reporting, cooperative cancellation/pause and scratch space for a task."""

    def __init__(self, emit: EmitFn | None = None, cancel_event: Any = None, pause_event: Any = None,
                 temp_root: str | Path | None = None, task_id: str = "",
                 _scale: tuple[float, float] = (0.0, 1.0), _parent: "TaskContext | None" = None):
        self._emit = emit
        self._cancel = cancel_event
        self._pause = pause_event
        self._temp_root = Path(temp_root) if temp_root else None
        self.task_id = task_id or uuid.uuid4().hex[:12]
        self._scale = _scale
        self._parent = _parent
        self._temp_dir: Path | None = None
        self._last_emit = 0.0
        self._last_fraction: float | None = None

    # ------------------------------------------------------------------ factory
    @classmethod
    def null(cls, temp_root: str | Path | None = None) -> "TaskContext":
        return cls(emit=None, cancel_event=threading.Event(), pause_event=threading.Event(),
                   temp_root=temp_root)

    def scaled(self, start: float, end: float) -> "TaskContext":
        """Child context mapping its 0..1 progress into ``[start, end]`` of this context."""
        a, b = self._scale
        span = b - a
        child = TaskContext(self._emit, self._cancel, self._pause, self._temp_root, self.task_id,
                            (a + span * start, a + span * end), _parent=self)
        return child

    # ------------------------------------------------------------------ progress
    def progress(self, fraction: float | None = None, stage: str | None = None,
                 detail: str | None = None, *, force: bool = False) -> None:
        """Report progress. ``fraction=None`` means indeterminate (unknown) progress."""
        if fraction is not None:
            fraction = min(1.0, max(0.0, float(fraction)))
            a, b = self._scale
            fraction = a + (b - a) * fraction
        now = time.monotonic()
        if not force and stage is None and fraction is not None and self._last_fraction is not None:
            if now - self._last_emit < 0.06 and abs(fraction - self._last_fraction) < 0.02:
                return
        self._last_emit = now
        self._last_fraction = fraction
        if self._emit is not None:
            try:
                self._emit("progress", fraction, stage, detail)
            except Exception:  # never let progress reporting break processing
                pass

    def stage(self, name: str, fraction: float | None = None) -> None:
        self.progress(fraction, stage=name, force=True)

    # ------------------------------------------------------------------ control
    @property
    def cancelled(self) -> bool:
        return bool(self._cancel is not None and self._cancel.is_set())

    def check(self) -> None:
        """Raise :class:`Cancelled` if cancelled; block while paused."""
        if self.cancelled:
            raise Cancelled()
        if self._pause is not None and self._pause.is_set():
            self.progress(None, stage="Paused", force=True)
            while self._pause.is_set():
                if self.cancelled:
                    raise Cancelled()
                time.sleep(0.1)
            self.progress(self._last_fraction, stage="Resuming", force=True)

    # ------------------------------------------------------------------ scratch space
    def temp_dir(self) -> Path:
        if self._parent is not None:
            return self._parent.temp_dir()
        if self._temp_dir is None:
            root = self._temp_root
            if root is not None:
                root.mkdir(parents=True, exist_ok=True)
            self._temp_dir = Path(tempfile.mkdtemp(prefix=f"zf-{self.task_id}-", dir=str(root) if root else None))
        return self._temp_dir

    def temp_file(self, suffix: str = ".pdf") -> Path:
        return self.temp_dir() / f"{uuid.uuid4().hex[:10]}{suffix}"

    def cleanup(self) -> None:
        if self._temp_dir is not None:
            shutil.rmtree(self._temp_dir, ignore_errors=True)
            self._temp_dir = None
