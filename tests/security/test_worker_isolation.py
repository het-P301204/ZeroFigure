"""Worker isolation: network is blocked inside real worker processes, while operations that rely on
asyncio/ssl internally (pyHanko signing) still work there."""
from __future__ import annotations

import socket

import pytest

from zerofigure.security import sandbox


def test_block_network_refuses_remote_but_allows_loopback(monkeypatch):
    # run in a copy of the socket module state: patch, check, then restore
    cls = socket.socket
    saved = (cls.connect, cls.connect_ex, cls.sendto, socket.getaddrinfo, socket.gethostbyname)
    try:
        sandbox.block_network()
        import ssl  # noqa: F401  -- must still import (it subclasses socket.socket)
        import asyncio
        loop = asyncio.new_event_loop()   # Windows self-pipe uses a loopback socket pair
        loop.close()
        with pytest.raises(OSError):
            socket.getaddrinfo("example.com", 443)
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            with pytest.raises(OSError):
                s.connect(("93.184.216.34", 80))
        finally:
            s.close()
        a, b = socket.socketpair()
        a.close()
        b.close()
    finally:
        cls.connect, cls.connect_ex, cls.sendto, socket.getaddrinfo, socket.gethostbyname = saved


def test_sign_and_verify_inside_real_worker(tmp_path):
    from fixtures import factory
    from zerofigure.signatures.certs import create_self_signed_p12
    from zerofigure.workers.pool import WorkerProcess
    pdf = factory.make_text_pdf(tmp_path / "doc.pdf")
    p12 = tmp_path / "c.p12"
    create_self_signed_p12(str(p12), "Worker Test", "pw-1234", 10)
    w = WorkerProcess("t-sign")
    try:
        r = w.execute("s1", "sign", {"input": str(pdf), "output": str(tmp_path / "signed.pdf"), "p12_path": str(p12),
                                     "p12_password": "pw-1234", "appearance": {"visible": False}}, timeout=120)
        assert r["status"] in ("success", "warning"), r["message"]
        v = w.execute("v1", "verify_signatures", {"input": str(tmp_path / "signed.pdf")}, timeout=120)
        sigs = v["details"]["signatures"]
        assert sigs and sigs[0]["intact"]
    finally:
        w.stop()
