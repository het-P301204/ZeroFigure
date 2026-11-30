"""Edge cases from the QA plan: long Windows paths, insufficient disk space, empty/invalid inputs,
existing output names, and originals staying untouched."""
from __future__ import annotations

import hashlib
import os
import shutil
from collections import namedtuple
from pathlib import Path

import pytest

from fixtures import factory
from zerofigure.security.paths import derive_output_path, long_path
from zerofigure.workers.pool import run_inline


def sha(p) -> str:
    with open(long_path(p), "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def test_long_windows_path(tmp_path):
    from zerofigure.security.paths import strip_long_prefix
    deep = Path("\\\\?\\" + str(tmp_path))          # create the >260-char tree with the extended prefix
    for i in range(8):
        deep = deep / f"very_long_directory_name_segment_{i:02d}_abcdefghij"
    os.makedirs(deep, exist_ok=True)
    src_short = factory.make_image_pdf(tmp_path / "img.pdf", pages=1)
    shutil.copy2(src_short, deep / "document with a long name.pdf")
    # … but hand the tool an ordinary path, as Explorer would
    src = Path(strip_long_prefix(str(deep / "document with a long name.pdf")))
    assert len(str(src)) > 300
    out = Path(strip_long_prefix(str(deep / "document with a long name_compressed.pdf")))
    before = sha(src)
    r = run_inline("compress", {"input": str(src), "output": str(out), "mode": "balanced"})
    assert r["status"] in ("success", "warning"), r["message"]
    assert os.path.exists(long_path(out))
    assert sha(src) == before


def test_insufficient_disk_space_fails_cleanly(tmp_path, monkeypatch):
    src = factory.make_image_pdf(tmp_path / "img.pdf", pages=1)
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: Usage(10 ** 9, 10 ** 9 - 1024, 1024))
    out = tmp_path / "out.pdf"
    r = run_inline("compress", {"input": str(src), "output": str(out), "mode": "balanced"})
    assert r["status"] == "failed"
    assert r["details"]["error_code"] == "disk_full"
    assert not out.exists()


@pytest.mark.parametrize("content,code", [(b"", "empty_file"), (b"hello, not a pdf" * 10, "not_pdf")])
def test_invalid_inputs(tmp_path, content, code):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(content)
    for op, params in (("compress", {"input": str(bad), "output": str(tmp_path / "o.pdf"), "mode": "lossless"}),
                       ("protect", {"input": str(bad), "output": str(tmp_path / "p.pdf"), "user_password": "x1234"}),
                       ("ocr", {"input": str(bad), "output": str(tmp_path / "q.pdf")})):
        r = run_inline(op, params)
        assert r["status"] == "failed", op
        assert r["details"].get("error_code") == code, (op, r)


def test_output_names_never_collide(tmp_path):
    src = factory.make_text_pdf(tmp_path / "report.pdf")
    first = derive_output_path(src, "_compressed")
    first.write_bytes(b"existing")
    second = derive_output_path(src, "_compressed")
    assert second != first and second.name == "report_compressed (2).pdf"


def test_never_overwrites_input(tmp_path):
    src = factory.make_image_pdf(tmp_path / "img.pdf", pages=1)
    before = sha(src)
    r = run_inline("compress", {"input": str(src), "output": str(src), "mode": "balanced"})
    assert r["status"] == "failed"
    assert sha(src) == before
