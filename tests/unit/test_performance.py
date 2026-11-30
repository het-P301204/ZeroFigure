"""Lite mode for low-end PCs."""
from __future__ import annotations

import pytest

from zerofigure.app import performance as P
from zerofigure.motion.engine import MINIMAL, motion


class FakeSettings(dict):
    def get(self, k, default=None):
        return super().get(k, default)


@pytest.fixture(autouse=True)
def _restore():
    yield
    P.apply(False)
    motion().configure("system")


@pytest.mark.parametrize("ram_gb,cpus,low", [(4, 4, True), (8, 2, True), (16, 8, False), (6, 4, False), (3.8, 1, True)])
def test_low_end_detection(ram_gb, cpus, low):
    assert P.is_low_end({"ram": int(ram_gb * 1024 ** 3), "cpus": cpus}) is low


def test_auto_and_explicit_choice(monkeypatch):
    monkeypatch.setattr(P, "is_low_end", lambda hw=None: True)
    assert P.lite_from_settings(FakeSettings()) is True               # never chosen: follow the hardware
    assert P.lite_from_settings(FakeSettings(lite_mode=False)) is False  # the user's choice wins
    monkeypatch.setattr(P, "is_low_end", lambda hw=None: False)
    assert P.lite_from_settings(FakeSettings()) is False
    assert P.lite_from_settings(FakeSettings(lite_mode=True)) is True


def test_lite_turns_off_animation_and_parallelism():
    from zerofigure.workers.jobs import JobManager
    jm = JobManager(FakeSettings(parallel_workers=6, worker_memory_limit_mb=65536), None, None)
    assert jm.max_workers > 1 or (__import__("os").cpu_count() or 1) == 1
    P.apply(True, jm)
    assert motion().level == MINIMAL and not motion().allows_movement
    assert motion().duration(300) == 0
    assert jm.max_workers == 1
    ram = P.hardware()["ram"]
    if ram:
        assert jm.memory_limit <= max(768 * 1024 ** 2, ram // 2)
    env = P.worker_env()
    assert env["ZEROFIGURE_LITE"] == "1" and env["OMP_THREAD_LIMIT"] == "1"
    P.apply(False, jm)
    assert P.worker_env()["ZEROFIGURE_LITE"] == "0"
    assert motion().level != MINIMAL or motion().setting == "minimal"
    jm.shutdown() if hasattr(jm, "shutdown") else None


def test_previews_render_at_1x_in_lite():
    class W:
        def devicePixelRatioF(self):
            return 2.0
    assert P.render_dpr(W()) == 2.0
    P.apply(True)
    assert P.render_dpr(W()) == 1.0


def test_ocr_uses_one_thread_in_lite_worker(monkeypatch):
    from zerofigure.ocr.engine import _worker_count
    monkeypatch.setenv("ZEROFIGURE_LITE", "1")
    assert _worker_count(50) == 1
    monkeypatch.setenv("ZEROFIGURE_LITE", "0")
    assert _worker_count(50) >= 1
