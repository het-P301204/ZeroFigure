"""Shared pytest configuration and fixtures for ZeroFigure.

Agents/modules must NOT add global fixtures here; put module-specific helpers in their own
test files.  Fixtures below generate synthetic documents in ``tmp_path``.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("ZEROFIGURE_DATA_DIR", str(ROOT / "build" / "test-data"))

import pytest  # noqa: E402

from fixtures import factory  # noqa: E402


@pytest.fixture
def out_dir(tmp_path: Path) -> Path:
    d = tmp_path / "out"
    d.mkdir()
    return d


@pytest.fixture
def text_pdf(tmp_path: Path) -> Path:
    return factory.make_text_pdf(tmp_path / "text.pdf")


@pytest.fixture
def image_pdf(tmp_path: Path) -> Path:
    return factory.make_image_pdf(tmp_path / "images.pdf")


@pytest.fixture
def jpeg_pdf(tmp_path: Path) -> Path:
    return factory.make_image_pdf(tmp_path / "jpeg.pdf", fmt="JPEG")


@pytest.fixture
def mixed_pdf(tmp_path: Path) -> Path:
    return factory.make_mixed_pdf(tmp_path / "mixed.pdf")


@pytest.fixture
def form_pdf(tmp_path: Path) -> Path:
    return factory.make_form_pdf(tmp_path / "form.pdf")


@pytest.fixture
def scanned_pdf(tmp_path: Path) -> Path:
    return factory.make_scanned_pdf(tmp_path / "scanned.pdf")


@pytest.fixture
def encrypted_pdf(tmp_path: Path) -> Path:
    return factory.make_encrypted_pdf(tmp_path / "locked.pdf")


@pytest.fixture
def unicode_pdf(tmp_path: Path) -> Path:
    d = tmp_path / "документы_文件"
    d.mkdir()
    return factory.make_text_pdf(d / "résumé_报告_ファイル.pdf", pages=2)
