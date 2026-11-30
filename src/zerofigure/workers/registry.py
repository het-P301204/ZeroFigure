"""Registry mapping operation names to task functions.

Entries are ``"module:function"`` strings so worker processes import only what a task needs.
Each task function has the signature ``fn(params: dict, ctx: TaskContext) -> dict``.
"""
from __future__ import annotations

import importlib
from typing import Callable

OPS: dict[str, str] = {
    # compression
    "compress": "zerofigure.compression.engine:task_compress",
    "analyze_compression": "zerofigure.compression.engine:task_analyze",
    # pdf management
    "merge": "zerofigure.pdf_tools.merge:task_merge",
    "split": "zerofigure.pdf_tools.split:task_split",
    "organize": "zerofigure.pdf_tools.organize:task_organize",
    "repair": "zerofigure.pdf_tools.repair:task_repair",
    "pdfa": "zerofigure.pdf_tools.pdfa:task_pdfa",
    "inspect": "zerofigure.pdf_tools.inspector:task_inspect",
    "compare": "zerofigure.pdf_tools.compare:task_compare",
    # conversion / ocr / watermark
    "images_to_pdf": "zerofigure.pdf_tools.convert:task_images_to_pdf",
    "pdf_to_images": "zerofigure.pdf_tools.convert:task_pdf_to_images",
    "pdf_to_text": "zerofigure.pdf_tools.convert:task_pdf_to_text",
    "extract_images": "zerofigure.pdf_tools.convert:task_extract_images",
    "office_to_pdf": "zerofigure.pdf_tools.convert:task_office_to_pdf",
    "watermark": "zerofigure.pdf_tools.watermark:task_watermark",
    "ocr": "zerofigure.ocr.engine:task_ocr",
    # security
    "protect": "zerofigure.encryption.protect:task_protect",
    "unlock": "zerofigure.encryption.unlock:task_unlock",
    "redact_scan": "zerofigure.security.redact:task_redact_scan",
    "redact": "zerofigure.security.redact:task_redact",
    "metadata_inspect": "zerofigure.security.metadata:task_metadata_inspect",
    "metadata_clean": "zerofigure.security.metadata:task_metadata_clean",
    "sign": "zerofigure.signatures.sign:task_sign",
    "verify_signatures": "zerofigure.signatures.verify:task_verify_signatures",
    # rendering (used by the UI render service)
    "render": "zerofigure.pdf_tools.render:task_render",
    "doc_info": "zerofigure.pdf_tools.render:task_doc_info",
    "watermark_preview": "zerofigure.pdf_tools.render:task_watermark_preview",
    "render_pair": "zerofigure.pdf_tools.render:task_render_pair",
}


def resolve(op: str) -> Callable:
    target = OPS.get(op)
    if target is None:
        raise KeyError(f"Unknown operation '{op}'")
    mod_name, func_name = target.split(":")
    module = importlib.import_module(mod_name)
    return getattr(module, func_name)
