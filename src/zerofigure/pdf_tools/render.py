"""Page rendering for previews and thumbnails (runs in an isolated render worker)."""
from __future__ import annotations

from zerofigure.utils.pdfio import count_signatures, file_size, mupdf, open_pdf
from zerofigure.workers.types import OperationError, OperationResult, TaskContext

MAX_RENDER_PIXELS = 40_000_000


def render_page_png(path: str, page: int, width_px: int = 300, password: str | None = None,
                    dpi: float | None = None) -> tuple[bytes, int, int]:
    pymupdf = mupdf()
    doc = open_pdf(path, password)
    try:
        if page < 0 or page >= doc.page_count:
            raise OperationError("Page out of range.", code="bad_range")
        pg = doc[page]
        rect = pg.rect
        if dpi:
            zoom = dpi / 72.0
        else:
            zoom = max(0.05, float(width_px) / max(1.0, rect.width))
        if rect.width * zoom * rect.height * zoom > MAX_RENDER_PIXELS:
            zoom = (MAX_RENDER_PIXELS / max(1.0, rect.width * rect.height)) ** 0.5
        pix = pg.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False, annots=True)
        return pix.tobytes("png"), pix.width, pix.height
    finally:
        doc.close()


def task_render(params: dict, ctx: TaskContext) -> dict:
    png, w, h = render_page_png(params["path"], int(params.get("page", 0)), int(params.get("width_px", 300)),
                                params.get("password"), params.get("dpi"))
    r = OperationResult(op="render", message="rendered", inputs=[params["path"]])
    r.details = {"png": png, "width": w, "height": h, "page": int(params.get("page", 0))}
    return r.to_dict()


def task_watermark_preview(params: dict, ctx: TaskContext) -> dict:
    from zerofigure.pdf_tools.watermark import render_preview
    png = render_preview(params["input"], int(params.get("page", 0)), params.get("wm") or {},
                         int(params.get("width_px", 600)), params.get("password"))
    r = OperationResult(op="watermark_preview", inputs=[params["input"]])
    r.details = {"png": png}
    return r.to_dict()


def task_render_pair(params: dict, ctx: TaskContext) -> dict:
    """Render the same page of two documents at the same width (comparison views)."""
    out = {}
    for k in ("a", "b"):
        try:
            png, w, h = render_page_png(params[k], int(params.get("page", 0)), int(params.get("width_px", 900)),
                                        params.get(f"password_{k}"))
            out[k] = png
        except OperationError:
            out[k] = None
    r = OperationResult(op="render_pair")
    r.details = out
    return r.to_dict()


def task_doc_info(params: dict, ctx: TaskContext) -> dict:
    path = params["path"]
    pymupdf = mupdf()
    r = OperationResult(op="doc_info", inputs=[path])
    info = {"pages": 0, "encrypted": False, "needs_password": False, "signatures": 0,
            "size": file_size(path), "title": "", "page_sizes": []}
    try:
        doc = pymupdf.open(path, filetype="pdf")
    except Exception as exc:
        raise OperationError(f"Could not open the document ({str(exc)[:120]}).", code="damaged")
    try:
        info["encrypted"] = bool(doc.is_encrypted or doc.needs_pass)
        if doc.needs_pass:
            pw = params.get("password")
            if not pw or not doc.authenticate(pw):
                info["needs_password"] = True
                r.details = info
                return r.to_dict()
        info["pages"] = doc.page_count
        info["title"] = (doc.metadata or {}).get("title") or ""
        info["page_sizes"] = [(round(p.rect.width, 1), round(p.rect.height, 1)) for p in doc.pages(0, min(doc.page_count, 2000))]
        info["repaired"] = bool(getattr(doc, "is_repaired", False))
    finally:
        doc.close()
    try:
        info["signatures"] = count_signatures(path, params.get("password"))
    except OperationError:
        info["signatures"] = 0
    r.details = info
    return r.to_dict()
