"""Isolated worker processes for document operations.

Each :class:`WorkerProcess` owns one child process (``multiprocessing`` *spawn* context)
that executes one task at a time.  This gives:

* parser isolation - a crash in a native PDF library only kills the worker, never the UI;
* hard limits - per-process memory caps (Job Object) and wall-clock timeouts;
* true parallelism - CPU-heavy work does not contend with the UI thread's GIL;
* reliable cancellation - cooperative first, forced termination after a grace period.
"""
from __future__ import annotations

import logging
import multiprocessing as mp
import os
import queue
import threading
import time
import traceback
from typing import Any, Callable

from zerofigure.workers.types import (CANCELLED, FAILED, Cancelled, OperationError, OperationResult,
                                      TaskContext)

log = logging.getLogger("zerofigure.workers")

_MP_CTX = mp.get_context("spawn")
CANCEL_GRACE_SECONDS = 4.0


def _worker_main(inq, outq, cancel_evt, pause_evt, temp_root: str | None, env: dict) -> None:
    """Entry point of a worker process."""
    import os
    for k, v in (env or {}).items():
        os.environ[k] = v
    from zerofigure.security.executables import harden_process
    harden_process()
    from zerofigure.security.sandbox import block_network, lower_priority
    lower_priority()
    block_network()
    from zerofigure.app.logsetup import setup_worker_logging
    setup_worker_logging()
    from zerofigure.workers.registry import resolve

    wlog = logging.getLogger("zerofigure.worker")
    while True:
        try:
            item = inq.get()
        except (EOFError, OSError):
            return
        if item is None:
            return
        task_id, op, params = item
        cancel_evt.clear()
        from zerofigure.security.paths import set_task_tag
        set_task_tag(task_id)

        def emit(kind: str, *payload: Any, _tid=task_id) -> None:
            outq.put(("event", _tid, kind, payload))

        ctx = TaskContext(emit=emit, cancel_event=cancel_evt, pause_event=pause_evt,
                          temp_root=temp_root, task_id=task_id)
        t0 = time.perf_counter()
        try:
            fn = resolve(op)
            result = fn(params, ctx)
            if not isinstance(result, dict):
                result = OperationResult(op=op, status=FAILED,
                                         message="The operation returned no result.").to_dict()
        except Cancelled:
            result = OperationResult(op=op, status=CANCELLED, message="Cancelled by user.").to_dict()
        except OperationError as exc:
            result = OperationResult(op=op, status=FAILED, message=exc.message).to_dict()
            result["details"]["error_code"] = exc.code
            if exc.hint:
                result["details"]["hint"] = exc.hint
        except MemoryError:
            result = OperationResult(op=op, status=FAILED,
                                     message="The document needs more memory than the configured limit.").to_dict()
            result["details"]["error_code"] = "memory"
        except Exception as exc:  # unexpected - log type and traceback, never params (may hold passwords)
            wlog.error("Task %s (%s) failed: %s\n%s", task_id, op, type(exc).__name__,
                       "".join(traceback.format_exception(type(exc), exc, exc.__traceback__, limit=12)))
            msg = str(exc).splitlines()[0][:200] if str(exc) else type(exc).__name__
            result = OperationResult(op=op, status=FAILED, message=f"Unexpected error: {msg}").to_dict()
            result["details"]["error_code"] = "internal"
        finally:
            ctx.cleanup()
        if not result.get("duration"):
            result["duration"] = round(time.perf_counter() - t0, 3)
        result = scrub_result_text(result, params)
        try:
            outq.put(("done", task_id, result))
        except Exception:
            outq.put(("done", task_id, OperationResult(op=op, status=FAILED,
                                                       message="Result could not be transferred.").to_dict()))


class WorkerProcess:
    """A restartable child process that runs tasks sequentially."""

    def __init__(self, name: str, *, temp_root: str | None = None, memory_limit: int | None = None,
                 env: dict | None = None):
        self.name = name
        self.temp_root = temp_root
        self.memory_limit = memory_limit
        self.env = env or {}
        self._proc: mp.Process | None = None
        self._inq = None
        self._outq = None
        self._cancel = _MP_CTX.Event()
        self._pause = _MP_CTX.Event()
        self._lock = threading.Lock()
        self._cancel_requested: float | None = None
        self.busy = False

    # ------------------------------------------------------------------ lifecycle
    def _start(self) -> None:
        self._inq = _MP_CTX.Queue()
        self._outq = _MP_CTX.Queue()
        self._cancel = _MP_CTX.Event()
        self._pause = _MP_CTX.Event()
        self._proc = _MP_CTX.Process(
            target=_worker_main,
            args=(self._inq, self._outq, self._cancel, self._pause, self.temp_root, self.env),
            name=f"zf-{self.name}", daemon=True)
        self._proc.start()
        try:
            from zerofigure.security.sandbox import limit_process
            limit_process(self._proc.pid, self.memory_limit)
        except Exception:
            pass

    def ensure_started(self) -> None:
        with self._lock:
            if self._proc is None or not self._proc.is_alive():
                self._start()

    def restart(self) -> None:
        self.kill()
        self.ensure_started()

    def kill(self) -> None:
        p = self._proc
        self._proc = None
        if p is not None:
            try:
                if p.is_alive():
                    p.terminate()
                    p.join(2)
                    if p.is_alive():
                        p.kill()
                        p.join(1)
            except Exception:
                pass
        for q in (self._inq, self._outq):
            try:
                if q is not None:
                    q.cancel_join_thread()
                    q.close()
            except Exception:
                pass

    def stop(self) -> None:
        try:
            if self._proc is not None and self._proc.is_alive() and self._inq is not None:
                self._inq.put(None)
                self._proc.join(1.5)
        except Exception:
            pass
        self.kill()

    # ------------------------------------------------------------------ control
    def request_cancel(self) -> None:
        self._cancel_requested = time.monotonic()
        try:
            self._cancel.set()
            self._pause.clear()
        except Exception:
            pass

    def set_paused(self, paused: bool) -> None:
        try:
            (self._pause.set if paused else self._pause.clear)()
        except Exception:
            pass

    # ------------------------------------------------------------------ execution
    def execute(self, task_id: str, op: str, params: dict, on_event: Callable[[str, tuple], None] | None = None,
                timeout: float | None = None) -> dict:
        """Run a task synchronously (call from a background thread).

        A cancel requested before or while the worker is starting is honoured: the task is not sent."""
        result = self._execute(task_id, op, params, on_event, timeout)
        code = (result.get("details") or {}).get("error_code")
        if self._killed_during(task_id) or code in ("crash", "memory", "timeout"):
            self._sweep(task_id, params)
        return result

    def _killed_during(self, task_id: str) -> bool:
        return getattr(self, "_killed_task", None) == task_id

    def _sweep(self, task_id: str, params: dict) -> None:
        """The worker died or was stopped mid-task, so its own clean-up never ran: remove its temp folder
        (it may hold a full, possibly decrypted, copy of the document) and half-written outputs."""
        import glob
        import shutil as _sh
        import tempfile as _tf
        from zerofigure.security.paths import long_path, task_tag_for
        root = self.temp_root or _tf.gettempdir()
        tag = task_tag_for(task_id)
        for _ in range(3):
            left = glob.glob(os.path.join(glob.escape(root), f"zf-{glob.escape(task_id)}-*"))
            folders = set()
            for p in _param_paths(params):
                folders.add(p if os.path.isdir(p) else os.path.dirname(p))
            for k in ("out_dir", "diff_dir"):
                v = params.get(k) if isinstance(params, dict) else None
                if isinstance(v, str) and v:
                    folders.add(v)
            for f in folders:
                if tag and f and os.path.isdir(f):
                    left += glob.glob(os.path.join(glob.escape(f), f".~zf-{tag}-*"))
            if not left:
                return
            for p in left:
                try:
                    if os.path.isdir(p):
                        _sh.rmtree(long_path(p), ignore_errors=True)
                    else:
                        os.remove(long_path(p))
                except OSError:
                    pass
            time.sleep(0.3)   # files of a just-killed process can stay locked for a moment

    def _execute(self, task_id: str, op: str, params: dict, on_event, timeout) -> dict:
        self._killed_task = None
        cancel_before = self._cancel_requested
        self.ensure_started()
        self.busy = True
        try:
            # a cancel that arrived while the worker process was starting must not be lost
            if cancel_before is not None or self._cancel_requested is not None:
                self._cancel_requested = None
                return OperationResult(op=op, status=CANCELLED, message="Cancelled by user.").to_dict()
            self._cancel.clear()
            self._pause.clear()
            assert self._inq is not None and self._outq is not None
            self._inq.put((task_id, op, params))
            if self._cancel_requested is not None:
                self._cancel.set()
            started = time.monotonic()
            while True:
                try:
                    msg = self._outq.get(timeout=0.15)
                except queue.Empty:
                    msg = None
                except (EOFError, OSError):
                    msg = None
                if msg is not None:
                    kind = msg[0]
                    if msg[1] != task_id:
                        continue  # stale message from a previous (killed) task
                    if kind == "done":
                        return msg[2]
                    if kind == "event" and on_event is not None:
                        try:
                            on_event(msg[2], msg[3])
                        except Exception:
                            pass
                    continue
                # no message: watchdogs
                if self._proc is None or not self._proc.is_alive():
                    code = self._proc.exitcode if self._proc is not None else None
                    self._proc = None
                    self._killed_task = task_id
                    if self._cancel_requested is not None:
                        return OperationResult(op=op, status=CANCELLED, message="Cancelled by user.").to_dict()
                    return self._crash_result(op, code)
                if self._cancel_requested is not None and time.monotonic() - self._cancel_requested > CANCEL_GRACE_SECONDS:
                    self.kill()
                    self._killed_task = task_id
                    return OperationResult(op=op, status=CANCELLED, message="Cancelled by user.").to_dict()
                if timeout and (time.monotonic() - started) > timeout:
                    self.kill()
                    self._killed_task = task_id
                    r = OperationResult(op=op, status=FAILED,
                                        message=f"The operation exceeded the time limit ({int(timeout)} s) and was stopped.")
                    r.details["error_code"] = "timeout"
                    return r.to_dict()
        finally:
            self.busy = False
            self._cancel_requested = None

    @staticmethod
    def _crash_result(op: str, exitcode: int | None) -> dict:
        # 0xC0000017 / 0xC000012D-ish codes or job memory limit kills surface as non-zero codes
        if exitcode is not None and exitcode in (3221225495, -1073741801, 1816, 3221225725):
            msg = "The document required more memory than the configured limit."
            code = "memory"
        else:
            msg = "The PDF engine stopped unexpectedly while processing this document. The file may be malformed."
            code = "crash"
        r = OperationResult(op=op, status=FAILED, message=msg)
        r.details["error_code"] = code
        r.details["exit_code"] = exitcode
        return r.to_dict()


def _param_paths(params: dict) -> list[str]:
    out: list[str] = []
    for k in ("input", "output", "path", "a", "b", "out_dir", "diff_dir", "image_path", "p12_path"):
        v = params.get(k) if isinstance(params, dict) else None
        if isinstance(v, str) and v:
            out.append(v)
    for item in (params.get("inputs") or []) if isinstance(params, dict) else []:
        v = item.get("path") if isinstance(item, dict) else item
        if isinstance(v, str) and v:
            out.append(v)
    return out


def scrub_result_text(result: dict, params: dict) -> dict:
    """Error and warning text from PDF libraries quotes full paths. Results are shown on screen and kept
    in the history (which may be set to keep names only), so folders are reduced to the file name."""
    import os
    import re
    paths = sorted({p for p in _param_paths(params)}, key=len, reverse=True)

    def clean(text: str) -> str:
        if not isinstance(text, str) or not text:
            return text
        for p in paths:
            for variant in {p, p.replace("\\", "/"), p.replace("/", "\\"), "\\\\?\\" + p}:
                if variant in text:
                    text = text.replace(variant, os.path.basename(p.rstrip("\\/")) or "file")
        # any other absolute path (temp files, library internals) - Windows and macOS/Linux forms
        text = re.sub(r"(?i)(?:\\\\\?\\)?[a-z]:\\(?:[^\\\r\n'\"<>|*?:]+\\)+([^\\\r\n'\"<>|*?:]+)", r"\1", text)
        text = re.sub(r"(?<![\w.])/(?:tmp|var|home|Users|private|opt|mnt|media|Volumes|run|root|srv)/"
                      r"(?:[^/\r\n'\"]+/)*([^/\r\n'\"]+?)(?=['\"\r\n,)]|\s|$)", r"\1", text)
        return text

    try:
        result["message"] = clean(result.get("message", ""))
        if isinstance(result.get("warnings"), list):
            result["warnings"] = [clean(w) for w in result["warnings"]]
        det = result.get("details")
        if isinstance(det, dict) and isinstance(det.get("hint"), str):
            det["hint"] = clean(det["hint"])
    except Exception:
        pass
    return result


def run_inline(op: str, params: dict, ctx: TaskContext | None = None) -> dict:
    """Run a task in-process (tests, CLI). Mirrors the worker's error handling."""
    from zerofigure.workers.registry import resolve
    ctx = ctx or TaskContext.null()
    t0 = time.perf_counter()
    try:
        result = resolve(op)(params, ctx)
    except Cancelled:
        result = OperationResult(op=op, status=CANCELLED, message="Cancelled by user.").to_dict()
    except OperationError as exc:
        result = OperationResult(op=op, status=FAILED, message=exc.message).to_dict()
        result["details"]["error_code"] = exc.code
    finally:
        ctx.cleanup()
    if not result.get("duration"):
        result["duration"] = round(time.perf_counter() - t0, 3)
    return scrub_result_text(result, params)
