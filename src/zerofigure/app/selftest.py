"""Headless self-test used to verify a packaged build on a clean machine.

``ZeroFigure.exe --selftest report.json`` generates synthetic documents, runs the core operations
through real isolated worker processes and writes a JSON report.  Exit code 0 = all passed.
"""
from __future__ import annotations

import json
import os
import platform
import tempfile
import time
import traceback
from pathlib import Path


def _make_docs(folder: Path) -> dict[str, Path]:
    import io

    import pymupdf
    from PIL import Image, ImageDraw

    docs = {}
    doc = pymupdf.open()
    for i in range(3):
        page = doc.new_page()
        page.insert_text((72, 72), f"ZeroFigure self-test page {i + 1}", fontsize=16)
        img = Image.new("RGB", (1200, 800))
        d = ImageDraw.Draw(img)
        for k in range(0, 1200, 6):
            d.line([(k, 0), (1200 - k, 800)], fill=((k * 7) % 255, (k * 3) % 255, (k * 11) % 255), width=4)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        page.insert_image(pymupdf.Rect(72, 100, 472, 366), stream=buf.getvalue())
    docs["mixed"] = folder / "selftest mixed ünïcode.pdf"
    doc.save(str(docs["mixed"]))
    doc.close()
    scan = pymupdf.open()
    img = Image.new("L", (1700, 2200), 255)
    d = ImageDraw.Draw(img)
    try:   # any system sans-serif (Windows, macOS, Linux) or Pillow's scalable built-in font
        from zerofigure.utils.fonts import pil_font
        font = pil_font(72)
    except Exception:
        font = None
    d.text((150, 300), "INVOICE TOTAL 2026", fill=0, font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    pg = scan.new_page(width=612, height=792)
    pg.insert_image(pg.rect, stream=buf.getvalue())
    docs["scan"] = folder / "selftest scan.pdf"
    scan.save(str(docs["scan"]))
    scan.close()
    return docs


def run(report_path: str) -> int:
    from zerofigure import __version__
    from zerofigure.workers.pool import WorkerProcess
    results: list[dict] = []
    t_all = time.perf_counter()
    tmp = Path(tempfile.mkdtemp(prefix="zf-selftest-"))
    worker = WorkerProcess("selftest", temp_root=str(tmp), memory_limit=2048 * 1024 * 1024)
    ok = True
    try:
        docs = _make_docs(tmp)
        mixed, scan = str(docs["mixed"]), str(docs["scan"])
        from zerofigure.signatures.certs import create_self_signed_p12
        p12 = str(tmp / "selftest.p12")
        create_self_signed_p12(p12, "ZeroFigure Self-Test", "Cert-Pass-1", 30)
        cases = [
            ("doc_info", {"path": mixed}),
            ("render", {"path": mixed, "page": 0, "width_px": 300}),
            ("compress", {"input": mixed, "output": str(tmp / "c_lossless.pdf"), "mode": "lossless"}),
            ("compress", {"input": mixed, "output": str(tmp / "c_balanced.pdf"), "mode": "balanced"}),
            ("compress", {"input": mixed, "output": str(tmp / "c_target.pdf"), "mode": "target",
                          "target_bytes": 60 * 1024, "allow_lossy": True}),
            ("protect", {"input": mixed, "output": str(tmp / "p.pdf"), "user_password": "Selftest-123",
                         "owner_password": "", "permissions": {}}),
            ("merge", {"inputs": [{"path": mixed}, {"path": scan}], "output": str(tmp / "m.pdf")}),
            ("inspect", {"input": mixed}),
            ("ocr", {"input": scan, "output": str(tmp / "ocr.pdf"), "languages": ["eng"]}),
            ("redact", {"input": mixed, "output": str(tmp / "r.pdf"), "terms": [{"text": "self-test"}],
                        "patterns": ["email"]}),
            ("metadata_clean", {"input": mixed, "output": str(tmp / "clean.pdf"), "remove": {"info": True, "xmp": True}}),
            ("sign", {"input": mixed, "output": str(tmp / "signed.pdf"), "p12_path": p12, "p12_password": "Cert-Pass-1",
                      "reason": "Self-test", "appearance": {"visible": True, "page": 0, "rect": [350, 700, 550, 760]}}),
            ("verify_signatures", {"input": str(tmp / "signed.pdf")}),
        ]
        for op, params in cases:
            t0 = time.perf_counter()
            r = worker.execute(f"st-{op}-{len(results)}", op, params, timeout=300)
            status = r.get("status")
            passed = status in ("success", "warning", "kept_original")
            if (op == "ocr" and not passed and os.name != "nt"
                    and (r.get("details") or {}).get("error_code") == "no_tesseract"):
                # Windows builds bundle Tesseract; on macOS it is an optional Homebrew install.
                results.append({"op": op, "status": "skipped", "passed": True,
                                "message": "Tesseract not installed (optional on macOS)", "seconds": 0})
                continue
            if op == "ocr" and passed:
                import pymupdf
                with pymupdf.open(str(tmp / "ocr.pdf")) as d:
                    passed = "INVOICE" in d[0].get_text().upper()
            if op == "protect" and passed:
                import pikepdf
                try:
                    pikepdf.open(str(tmp / "p.pdf")).close()
                    passed = False   # must require the password
                except pikepdf.PasswordError:
                    passed = True
            if op == "verify_signatures" and passed:
                sigs = (r.get("details") or {}).get("signatures") or []
                passed = bool(sigs) and all(s.get("intact") for s in sigs)
            ok = ok and passed
            results.append({"op": op, "mode": params.get("mode"), "status": status, "passed": passed,
                            "message": r.get("message", ""), "seconds": round(time.perf_counter() - t0, 2),
                            "input_size": r.get("input_size"), "output_size": r.get("output_size")})
    except Exception as exc:  # pragma: no cover
        ok = False
        results.append({"op": "selftest", "passed": False, "error": f"{type(exc).__name__}: {exc}",
                        "trace": traceback.format_exc(limit=6)})
    finally:
        worker.stop()
    report = {"version": __version__, "platform": platform.platform(), "frozen": bool(getattr(os.sys, "frozen", False)),
              "passed": ok, "seconds": round(time.perf_counter() - t_all, 2), "results": results}
    try:
        from zerofigure.ocr.engine import tesseract_info
        report["tesseract"] = tesseract_info()
    except Exception as exc:
        report["tesseract"] = f"unavailable: {exc}"
    Path(report_path).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if ok else 1
