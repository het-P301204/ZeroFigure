"""Document inspector: structure, fonts, images (effective dpi), annotations, forms, attachments,
JavaScript, external links, storage breakdown and recommendations derived from the actual file.

Fast by design - no page is rendered.  Per page only resource lookups, ``get_links`` and (for pages
that have images) ``get_image_info``, which traces image placement without rasterising.
"""
from __future__ import annotations

import hashlib
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

from zerofigure.pdf_tools._common import get_password, page_size_name, pike_open, plural, short_exc
from zerofigure.security.paths import long_path, validate_input_file
from zerofigure.utils.fmt import human_size
from zerofigure.utils.pdfio import count_signatures, file_size, mupdf, open_pdf
from zerofigure.workers.types import INFO, PASS, SUCCESS, WARNING, OperationError, OperationResult, TaskContext

OP = "inspect"
MAX_IMAGE_ROWS = 5000
MAX_LINKS = 500
HIGH_DPI = 300
_SUBSET = re.compile(r"^[A-Z]{6}\+")


def _annot_type_names() -> dict[int, str]:
    pymupdf = mupdf()
    names = {}
    for attr in dir(pymupdf):
        if attr.startswith("PDF_ANNOT_") and not attr.startswith(("PDF_ANNOT_IS_", "PDF_ANNOT_IT_", "PDF_ANNOT_LE_",
                                                                     "PDF_ANNOT_Q_")):
            val = getattr(pymupdf, attr)
            if isinstance(val, int) and val >= 0:
                label = attr[len("PDF_ANNOT_"):].title().replace("_", "")
                names.setdefault(val, {"3D": "3D", "Freetext": "FreeText", "Polyline": "PolyLine",
                                       "Strikeout": "StrikeOut", "FileAttachment": "FileAttachment"}.get(label, label))
    return names


def _encryption_label(pike: Any, mupdf_label: str) -> str | None:
    if pike is not None and pike.is_encrypted:
        try:
            enc = pike.encryption
            meth = str(enc.stream_method).split(".")[-1].lower()
            if meth == "aesv3":
                return "AES-256"
            if meth == "aesv2":
                return "AES-128"
            if meth == "rc4":
                return f"RC4-{enc.bits}"
            return f"{meth.upper()} ({enc.bits}-bit)"
        except Exception:
            pass
    return mupdf_label or None


# ---------------------------------------------------------------------------------------- pikepdf parts
def _js_in_action(action: Any, depth: int = 0) -> int:
    import pikepdf
    if depth > 50 or not isinstance(action, pikepdf.Dictionary):
        return 0
    n = 1 if action.get("/S") == pikepdf.Name.JavaScript else 0
    nxt = action.get("/Next")
    if isinstance(nxt, pikepdf.Dictionary):
        n += _js_in_action(nxt, depth + 1)
    elif isinstance(nxt, pikepdf.Array):
        n += sum(_js_in_action(a, depth + 1) for a in nxt)
    return n


def _js_in_aa(aa: Any) -> int:
    import pikepdf
    if not isinstance(aa, pikepdf.Dictionary):
        return 0
    return sum(_js_in_action(v) for _, v in aa.items())


def _name_tree_count(node: Any, depth: int = 0) -> int:
    import pikepdf
    if depth > 32 or not isinstance(node, pikepdf.Dictionary):
        return 0
    n = 0
    arr = node.get("/Names")
    if isinstance(arr, pikepdf.Array):
        n += len(arr) // 2
    kids = node.get("/Kids")
    if isinstance(kids, pikepdf.Array):
        n += sum(_name_tree_count(k, depth + 1) for k in kids)
    return n


def _form_fields(pike: Any) -> tuple[int, dict[str, int]]:
    import pikepdf
    acro = pike.Root.get("/AcroForm")
    if not isinstance(acro, pikepdf.Dictionary):
        return 0, {}
    by_type: Counter = Counter()
    stack = [(f, None, 0) for f in acro.get("/Fields", pikepdf.Array())]
    seen = 0
    total = 0
    while stack and seen < 50000:
        seen += 1
        f, inherited, inh_ff = stack.pop()
        if not isinstance(f, pikepdf.Dictionary):
            continue
        ft = f.get("/FT", inherited)
        try:
            ff = int(f.get("/Ff", inh_ff))
        except Exception:
            ff = 0
        kids = f.get("/Kids")
        field_kids = [k for k in kids if isinstance(k, pikepdf.Dictionary) and "/T" in k] \
            if isinstance(kids, pikepdf.Array) else []
        if field_kids:
            stack.extend((k, ft, ff) for k in field_kids)
            continue
        total += 1
        ft_s = str(ft) if ft is not None else ""
        if ft_s == "/Tx":
            kind = "text"
        elif ft_s == "/Btn":
            kind = "pushbutton" if ff & (1 << 16) else ("radio" if ff & (1 << 15) else "checkbox")
        elif ft_s == "/Ch":
            kind = "combobox" if ff & (1 << 17) else "listbox"
        elif ft_s == "/Sig":
            kind = "signature"
        else:
            kind = "unknown"
        by_type[kind] += 1
    return total, dict(by_type)


def _structure_scan(pike: Any, ctx: TaskContext) -> dict:
    """Storage breakdown, JavaScript count, uncompressed streams, duplicate images, thumbnails."""
    import pikepdf
    font_streams: set = set()
    content_streams: set = set()
    for page in pike.pages:
        c = page.obj.get("/Contents")
        if isinstance(c, pikepdf.Stream):
            content_streams.add(c.objgen)
        elif isinstance(c, pikepdf.Array):
            content_streams.update(s.objgen for s in c if isinstance(s, pikepdf.Stream))
    storage = {"images": 0, "fonts": 0, "content": 0, "attachments": 0, "other": 0}
    uncompressed = {"count": 0, "bytes": 0}
    js = 0
    image_hashes: dict[str, list[int]] = {}
    objs = list(pike.objects)
    # first pass: font-related streams
    for obj in objs:
        if isinstance(obj, pikepdf.Dictionary) and obj.get("/Type") == pikepdf.Name.FontDescriptor:
            for k in ("/FontFile", "/FontFile2", "/FontFile3", "/CIDSet"):
                v = obj.get(k)
                if isinstance(v, pikepdf.Stream):
                    font_streams.add(v.objgen)
        elif isinstance(obj, pikepdf.Dictionary) and obj.get("/Type") == pikepdf.Name.Font:
            for k in ("/ToUnicode", "/CIDToGIDMap"):
                v = obj.get(k)
                if isinstance(v, pikepdf.Stream):
                    font_streams.add(v.objgen)
            cp = obj.get("/CharProcs")
            if isinstance(cp, pikepdf.Dictionary):
                font_streams.update(v.objgen for _, v in cp.items() if isinstance(v, pikepdf.Stream))
    for i, obj in enumerate(objs):
        if i % 500 == 0:
            ctx.check()
        if isinstance(obj, pikepdf.Stream):
            try:
                length = int(obj.get("/Length", 0))
            except Exception:
                length = 0
            sub = obj.get("/Subtype")
            typ = obj.get("/Type")
            if sub == pikepdf.Name.Image:
                storage["images"] += length
                try:
                    h = hashlib.blake2b(obj.read_raw_bytes(), digest_size=16).hexdigest()
                    image_hashes.setdefault(h, []).append(length)
                except Exception:
                    pass
            elif obj.objgen in font_streams or typ == pikepdf.Name.CMap:
                storage["fonts"] += length
            elif obj.objgen in content_streams or sub == pikepdf.Name.Form or "/PatternType" in obj:
                storage["content"] += length
            elif typ == pikepdf.Name.EmbeddedFile:
                storage["attachments"] += length
            else:
                storage["other"] += length
            if obj.get("/Filter") is None and length > 1024 and typ != pikepdf.Name.Metadata:
                uncompressed["count"] += 1
                uncompressed["bytes"] += length
        elif isinstance(obj, pikepdf.Dictionary):
            if obj.get("/S") == pikepdf.Name.JavaScript and obj.get("/Type") in (None, pikepdf.Name.Action):
                js += 1
    names = pike.Root.get("/Names")
    if isinstance(names, pikepdf.Dictionary):
        tree = names.get("/JavaScript")
        if tree is not None:
            # name-tree entries normally reference JS action dictionaries already counted above;
            # count entries whose action is direct (not an indirect object) in addition
            for key_val in _iter_name_tree(tree):
                if isinstance(key_val, pikepdf.Dictionary) and not key_val.is_indirect:
                    js += _js_in_action(key_val)
    js += _direct_js(pike)
    dups = [(len(v), v[0]) for v in image_hashes.values() if len(v) > 1]
    thumbs = sum(1 for p in pike.pages if "/Thumb" in p.obj)
    return {"storage": storage, "uncompressed": uncompressed, "javascript": js,
            "duplicate_images": sum(n - 1 for n, _ in dups), "duplicate_bytes": sum((n - 1) * b for n, b in dups),
            "thumbnails": thumbs}


def _iter_name_tree(node: Any, depth: int = 0):
    import pikepdf
    if depth > 32 or not isinstance(node, pikepdf.Dictionary):
        return
    arr = node.get("/Names")
    if isinstance(arr, pikepdf.Array):
        for i in range(1, len(arr), 2):
            yield arr[i]
    kids = node.get("/Kids")
    if isinstance(kids, pikepdf.Array):
        for k in kids:
            yield from _iter_name_tree(k, depth + 1)


def _direct_js(pike: Any) -> int:
    """JavaScript actions stored as *direct* dictionaries (not visible in the object list)."""
    import pikepdf
    n = 0

    def direct(action: Any) -> int:
        if isinstance(action, pikepdf.Dictionary) and not action.is_indirect:
            return _js_in_action(action)
        return 0

    root = pike.Root
    n += direct(root.get("/OpenAction"))
    aa = root.get("/AA")
    if isinstance(aa, pikepdf.Dictionary):
        n += sum(direct(v) for _, v in aa.items())
    for page in pike.pages:
        paa = page.obj.get("/AA")
        if isinstance(paa, pikepdf.Dictionary):
            n += sum(direct(v) for _, v in paa.items())
        annots = page.obj.get("/Annots")
        if isinstance(annots, pikepdf.Array):
            for a in annots:
                if not isinstance(a, pikepdf.Dictionary):
                    continue
                n += direct(a.get("/A"))
                aaa = a.get("/AA")
                if isinstance(aaa, pikepdf.Dictionary):
                    n += sum(direct(v) for _, v in aaa.items())
    acro = root.get("/AcroForm")
    if isinstance(acro, pikepdf.Dictionary):
        stack = list(acro.get("/Fields", pikepdf.Array()))
        seen = 0
        while stack and seen < 50000:
            seen += 1
            f = stack.pop()
            if not isinstance(f, pikepdf.Dictionary):
                continue
            if f.get("/Type") != pikepdf.Name.Annot and f.get("/Subtype") != pikepdf.Name.Widget:
                faa = f.get("/AA")
                if isinstance(faa, pikepdf.Dictionary):
                    n += sum(direct(v) for _, v in faa.items())
            kids = f.get("/Kids")
            if isinstance(kids, pikepdf.Array):
                stack.extend(kids)
    return n


# ---------------------------------------------------------------------------------------- task
def task_inspect(params: dict, ctx: TaskContext) -> dict:
    t0 = time.perf_counter()
    src = validate_input_file(params.get("input"), kind="pdf")
    password = get_password(params)
    result = OperationResult(op=OP, inputs=[str(src)], input_size=file_size(src))
    ctx.stage("Reading document", 0.0)
    doc = open_pdf(src, password)
    import pikepdf
    pike = None
    try:
        pike = pike_open(long_path(src), password)
    except Exception as exc:
        result.warnings.append(f"Structural analysis (QPDF) unavailable: {short_exc(exc)}")
    try:
        n = doc.page_count
        md = doc.metadata or {}
        version = (md.get("format") or "").replace("PDF ", "") or (pike.pdf_version if pike is not None else "")
        size = file_size(src)
        encrypted = bool(md.get("encryption"))  # NB: needs_pass after authenticate() breaks later reads
        tagged = False
        linearized = False
        xmp = False
        metadata: dict[str, str] = {}
        if pike is not None:
            try:
                linearized = bool(pike.is_linearized)
            except Exception:
                linearized = False
            root = pike.Root
            mi = root.get("/MarkInfo")
            tagged = bool(isinstance(mi, pikepdf.Dictionary) and bool(mi.get("/Marked", False))) or "/StructTreeRoot" in root
            xmp = "/Metadata" in root
            try:
                for k, v in pike.docinfo.items():
                    try:
                        metadata[str(k)[1:]] = str(v)[:500]
                    except Exception:
                        continue
            except Exception:
                pass
        else:
            metadata = {k: v for k, v in md.items() if v and k not in ("format", "encryption")}
            try:
                xmp = bool(doc.get_xml_metadata())
            except Exception:
                xmp = False
        try:
            signatures = count_signatures(src, password)
        except OperationError:
            signatures = 0
        file_info = {"path": str(src), "size": size, "version": version, "pages": n, "encrypted": encrypted,
                     "encryption_method": _encryption_label(pike, md.get("encryption") or "") if encrypted else None,
                     "linearized": linearized, "tagged": tagged, "producer": md.get("producer") or metadata.get("Producer", ""),
                     "creator": md.get("creator") or metadata.get("Creator", ""), "signatures": signatures}

        # ------------------------------------------------------------ per-page walk
        pymupdf = mupdf()
        annot_names = _annot_type_names()
        fonts: dict[int, dict] = {}
        images: list[dict] = []
        image_meta: dict[int, tuple] = {}
        image_len: dict[int, int] = {}
        annot_counter: Counter = Counter()
        links: list[str] = []
        link_set: set[str] = set()
        sizes: Counter = Counter()
        image_only_pages = 0
        hi_dpi_xrefs: set[int] = set()
        images_truncated = False
        for i in range(n):
            if i % 10 == 0:
                ctx.check()
                ctx.progress(0.05 + 0.65 * i / max(1, n), None, f"Page {i + 1} of {n}")
            page_fonts = doc.get_page_fonts(i, full=True)
            for fx in page_fonts:
                xref, ext, ftype, basefont, _name, enc = fx[0], fx[1], fx[2], fx[3], fx[4], fx[5]
                if xref in fonts:
                    continue
                fonts[xref] = {"name": _SUBSET.sub("", basefont or "") or "(unnamed)", "type": ftype or "",
                               "embedded": ext != "n/a" or ftype == "Type3", "subset": bool(_SUBSET.match(basefont or "")),
                               "encoding": enc or "", "format": ext if ext != "n/a" else ""}
            page_imgs = doc.get_page_images(i, full=True)
            for im in page_imgs:
                if im[0] not in image_meta:
                    image_meta[im[0]] = im
            page = doc.load_page(i)
            r = page.rect
            sizes[(round(r.width), round(r.height))] += 1
            if page_imgs and not page_fonts:
                image_only_pages += 1
            if page_imgs and not images_truncated:
                try:
                    infos = page.get_image_info(xrefs=True)
                except Exception:
                    infos = []
                seen_on_page: dict[int, dict] = {}
                for info in infos:
                    xref = info.get("xref", 0)
                    if not xref:
                        continue
                    a, b, c, d = info["transform"][:4]
                    w_pt = (a * a + b * b) ** 0.5
                    h_pt = (c * c + d * d) ** 0.5
                    if w_pt < 0.5 or h_pt < 0.5:
                        continue
                    dpi_x = info["width"] / (w_pt / 72.0)
                    dpi_y = info["height"] / (h_pt / 72.0)
                    prev = seen_on_page.get(xref)
                    if prev is not None and min(prev["dpi_x"], prev["dpi_y"]) <= min(dpi_x, dpi_y):
                        continue  # keep the largest placement (lowest effective dpi) per page
                    meta = image_meta.get(xref)
                    if xref not in image_len:
                        try:
                            kind, val = doc.xref_get_key(xref, "Length")
                            image_len[xref] = int(val) if kind == "int" else len(doc.xref_stream_raw(xref) or b"")
                        except Exception:
                            image_len[xref] = 0
                    seen_on_page[xref] = {
                        "page": i + 1, "xref": xref, "width": info["width"], "height": info["height"],
                        "bpc": info.get("bpc"), "colorspace": (meta[5] if meta else "") or info.get("cs-name", ""),
                        "filter": (meta[8] if meta else "") or "none", "bytes": image_len[xref],
                        "dpi_x": round(dpi_x, 1), "dpi_y": round(dpi_y, 1)}
                for row in seen_on_page.values():
                    if max(row["dpi_x"], row["dpi_y"]) > HIGH_DPI:
                        hi_dpi_xrefs.add(row["xref"])
                    images.append(row)
                if len(images) >= MAX_IMAGE_ROWS:
                    images_truncated = True
            for xref, atype, _id in page.annot_xrefs():
                annot_counter[annot_names.get(atype, f"Type{atype}")] += 1
            if len(links) < MAX_LINKS:
                for lnk in page.get_links():
                    target = None
                    if lnk.get("kind") == pymupdf.LINK_URI:
                        target = lnk.get("uri")
                    elif lnk.get("kind") in (pymupdf.LINK_LAUNCH, pymupdf.LINK_GOTOR):
                        target = lnk.get("file")
                    if target and target not in link_set:
                        link_set.add(target)
                        links.append(str(target)[:500])

        # ------------------------------------------------------------ attachments
        ctx.progress(0.72, "Attachments and forms")
        attachments = []
        try:
            for name in doc.embfile_names():
                info = doc.embfile_info(name)
                attachments.append({"name": info.get("filename") or name, "size": int(info.get("size") or info.get("length") or 0)})
        except Exception:
            pass
        for i in range(n):
            if not annot_counter.get("FileAttachment"):
                break
            for annot in doc[i].annots(types=[pymupdf.PDF_ANNOT_FILE_ATTACHMENT]):
                try:
                    fi = annot.file_info
                    attachments.append({"name": fi.get("filename", ""), "size": int(fi.get("size") or fi.get("length") or 0)})
                except Exception:
                    continue

        # ------------------------------------------------------------ forms / js / storage
        if pike is not None:
            fields, fields_by_type = _form_fields(pike)
            ctx.progress(0.78, "Storage breakdown")
            scan = _structure_scan(pike, ctx)
        else:
            fields, fields_by_type = 0, {}
            try:
                for i in range(n):
                    for w in doc[i].widgets():
                        fields += 1
                        fields_by_type[w.field_type_string.lower()] = fields_by_type.get(w.field_type_string.lower(), 0) + 1
            except Exception:
                pass
            scan = {"storage": None, "uncompressed": {"count": 0, "bytes": 0}, "javascript": 0,
                    "duplicate_images": 0, "duplicate_bytes": 0, "thumbnails": 0}
        storage = scan["storage"]
        if storage is not None:
            storage["overhead"] = max(0, size - sum(storage.values()))
        try:
            toc = doc.get_toc(simple=True)
        except Exception:
            toc = []
        bookmarks = {"count": len(toc), "max_depth": max((row[0] for row in toc), default=0)}
    finally:
        doc.close()
        if pike is not None:
            pike.close()

    font_list = sorted(fonts.values(), key=lambda f: (f["name"].lower(), f["type"]))
    page_sizes = [{"w": w, "h": h, "count": c, "name": page_size_name(w, h)} for (w, h), c in sizes.most_common()]
    annotations = {"total": sum(annot_counter.values()), "by_type": dict(annot_counter.most_common())}
    recs = _recommendations(file_info, font_list, images, hi_dpi_xrefs, attachments, scan, storage, size,
                            image_only_pages, annotations)
    elapsed = time.perf_counter() - t0
    result.details = {
        "file": file_info, "metadata": metadata, "xmp": xmp, "fonts": font_list, "images": images,
        "images_truncated": images_truncated, "annotations": annotations,
        "forms": {"fields": fields, "by_type": fields_by_type}, "attachments": attachments,
        "javascript": scan["javascript"], "external_links": links, "storage": storage, "bookmarks": bookmarks,
        "recommendations": recs, "page_sizes": page_sizes, "elapsed": round(elapsed, 3)}
    result.add_check("Document parsed", PASS, f"{plural(n, 'page')} in {elapsed:.2f} s")
    if storage is None:
        result.add_check("Storage breakdown", INFO, "Unavailable (QPDF could not parse the file)")
    result.status = WARNING if result.warnings else SUCCESS
    result.message = (f"{src.name}: {plural(n, 'page')}, {human_size(size)}, PDF {version}, "
                      f"{plural(len(font_list), 'font')}, {plural(len({im['xref'] for im in images}), 'image')}"
                      + (", encrypted" if encrypted else "") + (f", {plural(signatures, 'signature')}" if signatures else "") + ".")
    ctx.progress(1.0, "Done")
    return result.to_dict()


def _recommendations(file_info: dict, fonts: list, images: list, hi_dpi: set, attachments: list, scan: dict,
                     storage: dict | None, size: int, image_only_pages: int, annotations: dict) -> list[str]:
    recs: list[str] = []
    if hi_dpi:
        recs.append(f"{plural(len(hi_dpi), 'image')} {'is' if len(hi_dpi) == 1 else 'are'} above {HIGH_DPI} dpi - "
                    "Balanced compression will downsample them.")
    if storage and size > 0:
        img_share = storage["images"] / size
        text_share = (storage["fonts"] + storage["content"]) / size
        if img_share > 0.6:
            recs.append(f"Images make up {img_share * 100:.0f}% of the file - image compression has the biggest effect.")
        elif text_share >= 0.85 and img_share < 0.1:
            recs.append(f"Already compact: {text_share * 100:.0f}% of bytes are text/fonts - expect only small "
                        "gains from compression.")
        if storage["overhead"] / size > 0.25 and size > 100 * 1024:
            recs.append(f"Object/cross-reference overhead is {storage['overhead'] / size * 100:.0f}% of the file - "
                        "lossless compression with object streams will reduce it.")
    unc = scan.get("uncompressed") or {}
    if unc.get("count"):
        recs.append(f"{plural(unc['count'], 'uncompressed stream')} ({human_size(unc['bytes'])}) - lossless "
                    "compression will shrink them.")
    if scan.get("duplicate_images"):
        recs.append(f"{plural(scan['duplicate_images'], 'duplicate image')} ({human_size(scan['duplicate_bytes'])}) "
                    " - compression with duplicate removal will merge them.")
    if attachments:
        total = sum(a["size"] for a in attachments)
        recs.append(f"{plural(len(attachments), 'embedded file')} ({human_size(total)}) can be removed with "
                    "Metadata Cleaner.")
    if scan.get("javascript"):
        recs.append(f"{plural(scan['javascript'], 'JavaScript action')} found - remove them with Metadata Cleaner "
                    "unless the form needs them.")
    if scan.get("thumbnails"):
        recs.append(f"{plural(scan['thumbnails'], 'embedded page thumbnail')} can be stripped (Metadata Cleaner or "
                    "compression).")
    unembedded = sorted({f["name"] for f in fonts if not f["embedded"]})
    if unembedded:
        recs.append(f"{plural(len(unembedded), 'font')} not embedded ({', '.join(unembedded[:5])}"
                    f"{'…' if len(unembedded) > 5 else ''}) - text may look different on other computers; PDF/A "
                    "conversion embeds standard fonts only.")
    if image_only_pages:
        recs.append(f"{plural(image_only_pages, 'page')} contain{'s' if image_only_pages == 1 else ''} only images "
                    "(no text layer) - run OCR to make them searchable.")
    if file_info.get("signatures"):
        recs.append("The document is digitally signed - editing tools will invalidate the signature; check it with "
                    "Verify Signatures.")
    if file_info.get("encryption_method", "") and str(file_info.get("encryption_method")).startswith("RC4"):
        recs.append(f"Uses weak {file_info['encryption_method']} encryption - re-protect with AES-256.")
    if not file_info.get("linearized") and size > 5 * 1024 * 1024:
        recs.append("Not optimised for fast web view - enable linearization when compressing if it will be "
                    "served online.")
    if not recs:
        recs.append("No issues found - the document is already well structured.")
    return recs
