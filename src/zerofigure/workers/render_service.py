"""Asynchronous, isolated page rendering with an in-memory LRU cache.

Thumbnails and previews are rendered in a dedicated worker process so a malformed PDF can
never crash or freeze the UI.  Newer requests are served first (LIFO) so scrolling through a
long document stays responsive, and the decoded images are cached up to a byte budget.
"""
from __future__ import annotations

import os
import threading
import uuid
from collections import OrderedDict
from typing import Callable

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtGui import QImage

from zerofigure.workers.pool import WorkerProcess

CACHE_BUDGET = 160 * 1024 * 1024


def _mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


class _Bridge(QObject):
    image = Signal(str, object)     # key, QImage|None
    info = Signal(str, object)      # key, dict


class RenderService(QObject):
    def __init__(self, temp_root: str | None = None, workers: int = 2, memory_limit: int | None = 2048 * 1024 * 1024):
        super().__init__()
        self._bridge = _Bridge()
        self._bridge.image.connect(self._deliver_image)
        self._bridge.info.connect(self._deliver_info)
        self._cache: OrderedDict[str, QImage] = OrderedDict()
        self._cache_bytes = 0
        from zerofigure.app.performance import is_lite
        self.cache_budget = 48 * 1024 * 1024 if is_lite() else CACHE_BUDGET   # Lite mode: smaller image cache
        self._callbacks: dict[str, list[Callable]] = {}
        self._pending: list[tuple[str, str, dict]] = []   # (key, op, params) LIFO
        self._inflight: set[str] = set()
        self._cv = threading.Condition()
        self._stop = False
        self._workers = [WorkerProcess(f"render{i}", temp_root=temp_root, memory_limit=memory_limit)
                         for i in range(max(1, workers))]
        self._threads = [threading.Thread(target=self._loop, args=(w,), daemon=True, name=f"zf-render-{i}")
                         for i, w in enumerate(self._workers)]
        for t in self._threads:
            t.start()

    # ------------------------------------------------------------------ public API
    @staticmethod
    def key(path: str, page: int, width: int) -> str:
        return f"{os.path.normcase(os.path.abspath(path))}|{_mtime(path)}|{page}|{width}"

    def cached(self, path: str, page: int, width: int) -> QImage | None:
        k = self.key(path, page, width)
        img = self._cache.get(k)
        if img is not None:
            self._cache.move_to_end(k)
        return img

    def request(self, path: str, page: int, width: int, callback: Callable[[QImage | None], None],
                password: str | None = None) -> None:
        k = self.key(path, page, width)
        img = self._cache.get(k)
        if img is not None:
            self._cache.move_to_end(k)
            callback(img)
            return
        self._callbacks.setdefault(k, []).append(callback)
        params = {"path": path, "page": page, "width_px": width}
        if password:
            params["password"] = password
        self._enqueue(k, "render", params)

    def doc_info(self, path: str, callback: Callable[[dict], None], password: str | None = None) -> None:
        k = f"info|{uuid.uuid4().hex}"
        self._callbacks.setdefault(k, []).append(callback)
        params = {"path": path}
        if password:
            params["password"] = password
        self._enqueue(k, "doc_info", params, front=True)

    def call(self, op: str, params: dict, callback: Callable[[dict], None]) -> None:
        """Run a quick registered op (e.g. a live preview) in the isolated render worker.
        The callback receives the full result dict."""
        k = f"call|{op}|{uuid.uuid4().hex}"
        self._callbacks.setdefault(k, []).append(callback)
        self._enqueue(k, op, params)

    def cancel_path(self, path: str) -> None:
        prefix = os.path.normcase(os.path.abspath(path)) + "|"
        with self._cv:
            self._pending = [p for p in self._pending if not p[0].startswith(prefix)]
        for k in [k for k in self._callbacks if k.startswith(prefix) and k not in self._inflight]:
            self._callbacks.pop(k, None)

    def clear_cache(self) -> None:
        self._cache.clear()
        self._cache_bytes = 0

    def prewarm(self) -> None:
        for w in self._workers[:1]:
            threading.Thread(target=w.ensure_started, daemon=True).start()

    def shutdown(self) -> None:
        self._stop = True
        with self._cv:
            self._cv.notify_all()
        for w in self._workers:
            w.stop()

    # ------------------------------------------------------------------ internals
    def _enqueue(self, key: str, op: str, params: dict, front: bool = False) -> None:
        with self._cv:
            if key in self._inflight or any(p[0] == key for p in self._pending):
                return
            if front:
                self._pending.append((key, op, params))
            else:
                self._pending.append((key, op, params))
            if len(self._pending) > 400:   # drop the oldest (least relevant) requests
                dropped = self._pending[:-400]
                self._pending = self._pending[-400:]
                for d in dropped:
                    self._callbacks.pop(d[0], None)
            self._cv.notify()

    def _loop(self, worker: WorkerProcess) -> None:
        while not self._stop:
            with self._cv:
                while not self._pending and not self._stop:
                    self._cv.wait(1.0)
                if self._stop:
                    return
                key, op, params = self._pending.pop()   # LIFO
                self._inflight.add(key)
            try:
                res = worker.execute(uuid.uuid4().hex[:10], op, params, timeout=60)
            except Exception:
                res = {"status": "failed", "details": {}}
            if key.startswith("call|"):
                self._bridge.info.emit(key, res)
                continue
            if op == "render":
                img = None
                d = res.get("details") or {}
                if res.get("status") == "success" and d.get("png"):
                    q = QImage()
                    if q.loadFromData(d["png"], "PNG"):
                        img = q
                self._bridge.image.emit(key, img)
            else:
                info = dict(res.get("details") or {})
                if res.get("status") != "success":
                    info["error"] = res.get("message") or "Unable to read the document."
                    info["error_code"] = (res.get("details") or {}).get("error_code")
                self._bridge.info.emit(key, info)

    @Slot(str, object)
    def _deliver_image(self, key: str, img) -> None:
        self._inflight.discard(key)
        if img is not None:
            self._cache[key] = img
            self._cache_bytes += img.sizeInBytes()
            while self._cache_bytes > self.cache_budget and self._cache:
                _, old = self._cache.popitem(last=False)
                self._cache_bytes -= old.sizeInBytes()
        for cb in self._callbacks.pop(key, []):
            try:
                cb(img)
            except RuntimeError:   # receiver widget already deleted
                pass
            except Exception:
                pass

    @Slot(str, object)
    def _deliver_info(self, key: str, info) -> None:
        self._inflight.discard(key)
        for cb in self._callbacks.pop(key, []):
            try:
                cb(info)
            except RuntimeError:
                pass
            except Exception:
                pass
