"""Centralised job queue for the UI.

A *job* is a user-level operation (e.g. "Batch compression - 24 files") made of *tasks*
(one backend op each).  Tasks run in isolated :class:`WorkerProcess` instances; the manager
handles scheduling, parallelism limits, pause/resume, cancellation, retry, progress
aggregation and history recording.  All Qt signals are delivered on the GUI thread.
"""
from __future__ import annotations

import itertools
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal, Slot

from zerofigure.workers.pool import WorkerProcess

log = logging.getLogger("zerofigure.jobs")

QUEUED, RUNNING = "queued", "running"
FINAL_STATES = ("success", "warning", "failed", "kept_original", "cancelled")
_ids = itertools.count(1)


@dataclass
class Task:
    op: str
    params: dict
    label: str = ""
    input_path: str | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = QUEUED
    progress: float | None = 0.0
    stage: str = "Queued"
    detail: str = ""
    result: dict | None = None
    started: float | None = None
    finished: float | None = None
    attempts: int = 0
    meta: dict = field(default_factory=dict)   # UI-side metadata (never sent to workers)

    @property
    def is_final(self) -> bool:
        return self.status in FINAL_STATES

    @property
    def elapsed(self) -> float:
        if self.started is None:
            return 0.0
        return (self.finished or time.monotonic()) - self.started


class Job(QObject):
    changed = Signal()
    taskChanged = Signal(object)
    finished = Signal()

    def __init__(self, manager: "JobManager", title: str, tool: str, tasks: list[Task], parallel: int | None,
                 record_history: bool = True):
        super().__init__()
        self.id = next(_ids)
        self.manager = manager
        self.title = title
        self.tool = tool
        self.tasks = tasks
        self.parallel = parallel
        self.record_history = record_history
        self.paused = False
        self.cancelled = False
        self.created = time.monotonic()
        self.ended: float | None = None
        self._finished_emitted = False

    # ------------------------------------------------------------------ aggregate state
    @property
    def total(self) -> int:
        return len(self.tasks)

    def count(self, *states: str) -> int:
        return sum(1 for t in self.tasks if t.status in states)

    @property
    def completed(self) -> int:
        return self.count(*FINAL_STATES)

    @property
    def running(self) -> int:
        return self.count(RUNNING)

    @property
    def is_finished(self) -> bool:
        return all(t.is_final for t in self.tasks)

    @property
    def progress(self) -> float | None:
        """Aggregate progress, or None when every running task is indeterminate."""
        if not self.tasks:
            return 1.0
        total = 0.0
        indeterminate = 0
        for t in self.tasks:
            if t.is_final:
                total += 1.0
            elif t.status == RUNNING:
                if t.progress is None:
                    indeterminate += 1
                else:
                    total += t.progress
        if indeterminate and indeterminate == self.running and self.completed == 0:
            return None
        return total / len(self.tasks)

    @property
    def elapsed(self) -> float:
        return (self.ended or time.monotonic()) - self.created

    def eta(self) -> float | None:
        """Estimated remaining seconds - only when enough data exists to be meaningful."""
        p = self.progress
        el = self.elapsed
        if p is None or p < 0.08 or el < 2.0:
            return None
        return max(0.0, el * (1.0 - p) / p)

    # ------------------------------------------------------------------ control
    def cancel(self) -> None:
        self.manager.cancel_job(self)

    def pause(self) -> None:
        self.manager.pause_job(self, True)

    def resume(self) -> None:
        self.manager.pause_job(self, False)

    def retry_failed(self) -> int:
        return self.manager.retry(self)

    def results(self) -> list[dict]:
        return [t.result for t in self.tasks if t.result]


def _forget_secrets(params: Any, depth: int = 0) -> None:
    """Blank every password-like value once a task is done, so it does not linger in memory all session."""
    if depth > 4:
        return
    if isinstance(params, dict):
        for k in list(params):
            if "password" in str(k).lower() or str(k).lower() in ("passwords", "passphrase"):
                params[k] = None
            else:
                _forget_secrets(params[k], depth + 1)
    elif isinstance(params, list):
        for v in params:
            _forget_secrets(v, depth + 1)


class _Bridge(QObject):
    event = Signal(object, object, str, object)   # job, task, kind, payload
    done = Signal(object, object, object)         # job, task, result


class _Slot:
    def __init__(self, manager: "JobManager", index: int):
        self.manager = manager
        self.index = index
        from zerofigure.app.performance import worker_env
        self.worker = WorkerProcess(f"w{index}", temp_root=manager.temp_root, memory_limit=manager.memory_limit,
                                    env=worker_env())
        self.current: tuple[Job, Task] | None = None
        self.thread = threading.Thread(target=self._loop, name=f"zf-slot-{index}", daemon=True)
        self.thread.start()

    def _loop(self) -> None:
        m = self.manager
        while not m._shutdown:
            item = m._next_runnable(self)
            if item is None:
                continue
            job, task = item          # self.current was set under the scheduler lock
            try:
                if job.paused:
                    self.worker.set_paused(True)
                if job.cancelled:     # cancelled between scheduling and start: never run it
                    result = {"op": task.op, "status": "cancelled", "message": "Cancelled by user.", "outputs": [],
                              "warnings": [], "details": {}, "checks": []}
                    self.current = None
                    m._bridge.done.emit(job, task, result)
                    continue
                result = self.worker.execute(
                    task.id, task.op, task.params,
                    on_event=lambda kind, payload, j=job, t=task: m._bridge.event.emit(j, t, kind, payload),
                    timeout=m.timeout)
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("slot failure")
                result = {"op": task.op, "status": "failed", "message": f"Worker error: {exc}", "outputs": [],
                          "warnings": [], "details": {}, "checks": []}
            self.current = None
            m._bridge.done.emit(job, task, result)

    def prewarm(self) -> None:
        threading.Thread(target=self.worker.ensure_started, daemon=True).start()


class JobManager(QObject):
    jobAdded = Signal(object)
    jobChanged = Signal(object)
    jobFinished = Signal(object)
    taskFinished = Signal(object, object)   # job, task
    activityChanged = Signal()              # aggregate activity (for taskbar progress)

    def __init__(self, settings=None, history=None, temp_root: str | None = None):
        super().__init__()
        self.settings = settings
        self.history = history
        self.temp_root = temp_root
        self.jobs: list[Job] = []
        self._slots: list[_Slot] = []
        self._cv = threading.Condition()
        self._shutdown = False
        self._bridge = _Bridge()
        self._bridge.event.connect(self._on_event)
        self._bridge.done.connect(self._on_done)
        self.history_hook: Callable[[Job, Task], None] | None = None

    # ------------------------------------------------------------------ configuration
    @property
    def max_workers(self) -> int:
        from zerofigure.app.performance import is_lite
        if is_lite():
            return 1          # one PDF engine in memory at a time
        n = int(self.settings.get("parallel_workers", 2)) if self.settings else 2
        return max(1, min(n, os.cpu_count() or 4, 16))

    @property
    def memory_limit(self) -> int | None:
        from zerofigure.app.performance import memory_cap
        mb = int(self.settings.get("worker_memory_limit_mb", 4096)) if self.settings else 4096
        return memory_cap(mb * 1024 * 1024 if mb > 0 else None)

    def apply_lite(self) -> None:
        """Lite mode changed: idle workers restart with the new environment and limits on their next task;
        busy ones finish their current document first."""
        from zerofigure.app.performance import worker_env
        env, limit = worker_env(), self.memory_limit
        with self._cv:            # no slot can claim a task while idle workers are being restarted
            for s in self._slots:
                s.worker.env = env
                s.worker.memory_limit = limit
                if s.current is None and not s.worker.busy:
                    try:
                        s.worker.stop()
                    except Exception:
                        pass
            self._cv.notify_all()

    @property
    def timeout(self) -> float | None:
        mins = float(self.settings.get("task_timeout_min", 60)) if self.settings else 60
        return mins * 60 if mins > 0 else None

    def prewarm(self) -> None:
        self._ensure_slots(1)
        self._slots[0].prewarm()

    def _ensure_slots(self, n: int) -> None:
        while len(self._slots) < min(n, self.max_workers):
            self._slots.append(_Slot(self, len(self._slots)))

    # ------------------------------------------------------------------ submission
    def submit(self, title: str, tool: str, tasks: list[Task], *, parallel: int | None = None,
               record_history: bool = True) -> Job:
        job = Job(self, title, tool, tasks, parallel, record_history)
        self.jobs.append(job)
        if len(self.jobs) > 200:   # forget old finished jobs; never drop one that is still queued or running
            finished = [j for j in self.jobs if j.is_finished]
            keep = {id(j) for j in finished[-50:]}
            self.jobs = [j for j in self.jobs if not j.is_finished or id(j) in keep]
        want = min(len(tasks), parallel or self.max_workers)
        busy = sum(1 for s in self._slots if s.current is not None)
        self._ensure_slots(busy + want)
        with self._cv:
            self._cv.notify_all()
        self.jobAdded.emit(job)
        self.activityChanged.emit()
        return job

    def run_one(self, title: str, tool: str, op: str, params: dict, *, label: str = "",
                input_path: str | None = None, record_history: bool = True) -> Job:
        return self.submit(title, tool, [Task(op=op, params=params, label=label, input_path=input_path)],
                           record_history=record_history)

    # ------------------------------------------------------------------ scheduling (slot threads)
    def _next_runnable(self, slot: _Slot) -> tuple[Job, Task] | None:
        with self._cv:
            while not self._shutdown:
                if slot.index >= self.max_workers:
                    self._cv.wait(1.0)
                    continue
                for job in list(self.jobs):
                    if job.paused or job.cancelled or job.is_finished:
                        continue
                    limit = job.parallel or self.max_workers
                    if job.running >= limit:
                        continue
                    for task in job.tasks:
                        if task.status == QUEUED:
                            task.status = RUNNING
                            task.started = time.monotonic()
                            task.finished = None
                            task.attempts += 1
                            task.progress = 0.0
                            task.stage = "Starting"
                            slot.current = (job, task)   # visible to cancel_job before the lock is released
                            self._bridge.event.emit(job, task, "started", ())
                            return job, task
                self._cv.wait(0.5)
        return None

    # ------------------------------------------------------------------ GUI-thread handlers
    @Slot(object, object, str, object)
    def _on_event(self, job: Job, task: Task, kind: str, payload: Any) -> None:
        if kind == "progress" and payload:
            frac, stage, detail = (list(payload) + [None, None, None])[:3]
            task.progress = frac
            if stage:
                task.stage = stage
            if detail is not None:
                task.detail = detail
        job.taskChanged.emit(task)
        job.changed.emit()
        self.jobChanged.emit(job)
        self.activityChanged.emit()

    @Slot(object, object, object)
    def _on_done(self, job: Job, task: Task, result: dict) -> None:
        task.result = result or {}
        task.status = (result or {}).get("status", "failed")
        task.finished = time.monotonic()
        if task.status != "failed":   # failed tasks keep them for "Retry"; everything else forgets passwords
            _forget_secrets(task.params)
        task.progress = 1.0
        task.stage = {"success": "Completed", "warning": "Completed with warnings", "failed": "Failed",
                      "kept_original": "Original kept", "cancelled": "Cancelled"}.get(task.status, task.status)
        if job.record_history and self.history_hook is not None:
            try:
                self.history_hook(job, task)
            except Exception:
                log.exception("history hook failed")
        job.taskChanged.emit(task)
        job.changed.emit()
        self.taskFinished.emit(job, task)
        self.jobChanged.emit(job)
        if job.is_finished and not job._finished_emitted:
            job._finished_emitted = True
            job.ended = time.monotonic()
            job.finished.emit()
            self.jobFinished.emit(job)
        self.activityChanged.emit()
        with self._cv:
            self._cv.notify_all()

    # ------------------------------------------------------------------ control
    def cancel_job(self, job: Job) -> None:
        job.cancelled = True
        for t in job.tasks:
            if t.status == QUEUED:
                t.status = "cancelled"
                t.stage = "Cancelled"
                t.finished = time.monotonic()
                t.result = {"op": t.op, "status": "cancelled", "message": "Cancelled before start.",
                            "outputs": [], "warnings": [], "details": {}, "checks": []}
                job.taskChanged.emit(t)
        for s in self._slots:
            cur = s.current
            if cur is not None and cur[0] is job:
                s.worker.request_cancel()
        job.changed.emit()
        if job.is_finished and not job._finished_emitted:
            job._finished_emitted = True
            job.ended = time.monotonic()
            job.finished.emit()
            self.jobFinished.emit(job)
        self.activityChanged.emit()

    def pause_job(self, job: Job, paused: bool) -> None:
        job.paused = paused
        for s in self._slots:
            cur = s.current
            if cur is not None and cur[0] is job:
                s.worker.set_paused(paused)
        for t in job.tasks:
            if t.status == RUNNING:
                t.stage = "Paused" if paused else "Resuming"
                job.taskChanged.emit(t)
        job.changed.emit()
        with self._cv:
            self._cv.notify_all()
        self.activityChanged.emit()

    def retry(self, job: Job) -> int:
        n = 0
        for t in job.tasks:
            if t.status in ("failed", "cancelled"):
                t.status = QUEUED
                t.result = None
                t.progress = 0.0
                t.stage = "Queued"
                t.detail = ""
                n += 1
                job.taskChanged.emit(t)
        if n:
            job.cancelled = False
            job._finished_emitted = False
            job.ended = None
            self._ensure_slots(min(n, job.parallel or self.max_workers))
            with self._cv:
                self._cv.notify_all()
            job.changed.emit()
            self.activityChanged.emit()
        return n

    # ------------------------------------------------------------------ aggregate activity
    def active_jobs(self) -> list[Job]:
        return [j for j in self.jobs if not j.is_finished]

    def aggregate_progress(self) -> tuple[bool, float | None, bool]:
        """(active, fraction|None, paused) across all unfinished jobs."""
        active = self.active_jobs()
        if not active:
            return False, None, False
        fracs = [j.progress for j in active]
        known = [f for f in fracs if f is not None]
        paused = all(j.paused for j in active)
        return True, (sum(known) / len(known) if known else None), paused

    def shutdown(self) -> None:
        self._shutdown = True
        with self._cv:
            self._cv.notify_all()
        for s in self._slots:
            try:
                s.worker.request_cancel()
                s.worker.stop()
            except Exception:
                pass
