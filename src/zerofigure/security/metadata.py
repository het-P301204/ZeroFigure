"""Hidden-data inspection and sanitisation (ops ``metadata_inspect`` and ``metadata_clean``).

Inspection reports everything in a PDF that can leak information beyond the visible page
content: document info, XMP, page thumbnails, comments, hidden optional-content layers,
embedded files, JavaScript, external actions (Launch / URI / GoToR / SubmitForm / ImportData),
incremental revisions, PieceInfo (application private data) and form data.

Cleaning removes **only the categories that were requested** and always writes a full rewrite
(QPDF never writes incremental updates), so earlier revisions are dropped. Each requested
removal is verified by re-inspecting the output.

Nothing is executed: JavaScript is only located, attachments are never opened or extracted.
All traversal is structural (pikepdf/QPDF) with cycle protection and size limits.
"""
from __future__ import annotations

import logging
import re
import traceback
from typing import Any, Callable

from zerofigure.encryption.passwords import redact_secrets
from zerofigure.security.paths import (AtomicOutput, ensure_disk_space, long_path, validate_input_file,
                                       validate_output_path)
from zerofigure.utils.pdfio import count_signatures, file_size, mupdf, open_pike
from zerofigure.workers.types import (FAIL, INFO, PASS, SKIP, SUCCESS, WARN, WARNING, Cancelled, Check,
                                      OperationError, OperationResult, OutputFile, TaskContext)

log = logging.getLogger("zerofigure.metadata")

CATEGORIES = ("info", "xmp", "thumbnails", "comments", "hidden_layers", "embedded_files", "javascript",
              "external_actions", "piece_info", "form_data")
INFO_KEYS = {"title": "/Title", "author": "/Author", "subject": "/Subject", "keywords": "/Keywords",
             "creator": "/Creator", "producer": "/Producer"}
# Markup (comment) annotation subtypes. FileAttachment is treated as an embedded file and Popup
# as part of its parent comment.
COMMENT_SUBTYPES = {"/Text", "/FreeText", "/Line", "/Square", "/Circle", "/Polygon", "/PolyLine",
                    "/Highlight", "/Underline", "/Squiggly", "/StrikeOut", "/Stamp", "/Caret", "/Ink",
                    "/Sound", "/Redact"}
EXTERNAL_TYPES = {"/Launch", "/URI", "/GoToR", "/SubmitForm", "/ImportData"}
MAX_LIST = 500
MAX_DEPTH = 64


# =========================================================================== generic helpers
def _s(value: Any, limit: int = 300) -> str:
    """Display-safe string from an untrusted PDF value."""
    try:
        text = str(value)
    except Exception:
        text = repr(value)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", text)
    return text[:limit]


def _key(obj) -> Any:
    """Identity of an indirect object (objgen) or None for direct objects.

    Direct objects cannot form reference cycles and pikepdf returns a fresh wrapper on every access,
    so they are never de-duplicated by identity.
    """
    try:
        if obj.is_indirect:
            return obj.objgen
    except Exception:
        pass
    return None


def _seen(obj, seen: set) -> bool:
    """True if ``obj`` (indirect) was already visited; records it otherwise."""
    k = _key(obj)
    if k is None:
        return False
    if k in seen:
        return True
    seen.add(k)
    return False


def _name_tree_items(node, pikepdf, visited: set | None = None, depth: int = 0):
    """Yield (name, value) pairs of a PDF name tree (robust against loops/malformed trees)."""
    if visited is None:
        visited = set()
    if not isinstance(node, pikepdf.Dictionary) or depth > MAX_DEPTH:
        return
    if _seen(node, visited):
        return
    names = node.get("/Names")
    if isinstance(names, pikepdf.Array):
        for i in range(0, len(names) - 1, 2):
            yield names[i], names[i + 1]
    kids = node.get("/Kids")
    if isinstance(kids, pikepdf.Array):
        for kid in kids:
            yield from _name_tree_items(kid, pikepdf, visited, depth + 1)


def _filespec_target(fs, pikepdf) -> str:
    if fs is None:
        return ""
    if isinstance(fs, pikepdf.String):
        return _s(fs)
    if isinstance(fs, pikepdf.Dictionary):
        if fs.get("/FS") == pikepdf.Name.URL and fs.get("/F") is not None:
            return _s(fs.get("/F"))
        for k in ("/UF", "/F", "/DOS", "/Unix", "/Mac"):
            v = fs.get(k)
            if isinstance(v, pikepdf.String):
                return _s(v)
    return ""


def _filespec_size(fs, pikepdf) -> int | None:
    if not isinstance(fs, pikepdf.Dictionary):
        return None
    ef = fs.get("/EF")
    if not isinstance(ef, pikepdf.Dictionary):
        return None
    st = ef.get("/UF") or ef.get("/F")
    if not isinstance(st, pikepdf.Stream):
        return None
    params = st.get("/Params")
    if isinstance(params, pikepdf.Dictionary) and params.get("/Size") is not None:
        try:
            return int(params.get("/Size"))
        except Exception:
            pass
    dl = st.get("/DL")
    if dl is not None:
        try:
            return int(dl)
        except Exception:
            pass
    try:
        return int(st.get("/Length", 0))
    except Exception:
        return None


def _action_target(action, pikepdf) -> str:
    s = action.get("/S")
    if s == pikepdf.Name.URI:
        return _s(action.get("/URI", ""))
    if s == pikepdf.Name.Launch:
        t = _filespec_target(action.get("/F"), pikepdf)
        win = action.get("/Win")
        if not t and isinstance(win, pikepdf.Dictionary):
            t = _s(win.get("/F", ""))
            if win.get("/P") is not None:
                t += " " + _s(win.get("/P"))
        return t
    if s in (pikepdf.Name.GoToR, pikepdf.Name.SubmitForm, pikepdf.Name.ImportData):
        return _filespec_target(action.get("/F"), pikepdf)
    return ""


# --------------------------------------------------------------------------- action slots
def _action_slots(pdf, pikepdf):
    """Yield (container, key, location) for every place that holds an action."""
    root = pdf.Root
    oa = root.get("/OpenAction")
    if isinstance(oa, pikepdf.Dictionary):
        yield root, "/OpenAction", "document open"
    aa = root.get("/AA")
    if isinstance(aa, pikepdf.Dictionary):
        for k in list(aa.keys()):
            yield aa, k, "document event"
    seen_annots: set = set()
    for pno, page in enumerate(pdf.pages):
        paa = page.obj.get("/AA")
        if isinstance(paa, pikepdf.Dictionary):
            for k in list(paa.keys()):
                yield paa, k, f"page {pno + 1} event"
        annots = page.obj.get("/Annots")
        if isinstance(annots, pikepdf.Array):
            for a in annots:
                if not isinstance(a, pikepdf.Dictionary):
                    continue
                if _key(a) is not None:
                    seen_annots.add(_key(a))
                if isinstance(a.get("/A"), pikepdf.Dictionary):
                    yield a, "/A", f"page {pno + 1} annotation"
                aaa = a.get("/AA")
                if isinstance(aaa, pikepdf.Dictionary):
                    for k in list(aaa.keys()):
                        yield aaa, k, f"page {pno + 1} annotation event"
    # form fields (non-widget parents carry /AA too)
    acro = root.get("/AcroForm")
    if isinstance(acro, pikepdf.Dictionary):
        for fld in _iter_fields(acro, pikepdf):
            if _key(fld) is not None and _key(fld) in seen_annots:
                continue
            faa = fld.get("/AA")
            if isinstance(faa, pikepdf.Dictionary):
                for k in list(faa.keys()):
                    yield faa, k, "form field event"
    # bookmarks
    outlines = root.get("/Outlines")
    if isinstance(outlines, pikepdf.Dictionary):
        for item in _iter_outlines(outlines, pikepdf):
            if isinstance(item.get("/A"), pikepdf.Dictionary):
                yield item, "/A", "bookmark"


def _iter_fields(acro, pikepdf):
    stack = list(acro.get("/Fields", []) or [])
    seen: set = set()
    count = 0
    while stack and count < 100000:
        f = stack.pop()
        count += 1
        if not isinstance(f, pikepdf.Dictionary):
            continue
        if _seen(f, seen):
            continue
        yield f
        kids = f.get("/Kids")
        if isinstance(kids, pikepdf.Array):
            stack.extend(kids)


def _iter_outlines(root_item, pikepdf):
    seen: set = set()
    stack = [root_item.get("/First")]
    count = 0
    while stack and count < 100000:
        item = stack.pop()
        count += 1
        while isinstance(item, pikepdf.Dictionary) and count < 100000:
            count += 1
            if _seen(item, seen):
                break
            yield item
            if item.get("/First") is not None:
                stack.append(item.get("/First"))
            item = item.get("/Next")


def _walk_action(action, pikepdf, visit: Callable, visited: set, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        return
    if isinstance(action, pikepdf.Array):
        for a in action:
            _walk_action(a, pikepdf, visit, visited, depth + 1)
        return
    if not isinstance(action, pikepdf.Dictionary):
        return
    if _seen(action, visited):
        return
    visit(action)
    nxt = action.get("/Next")
    if nxt is not None:
        _walk_action(nxt, pikepdf, visit, visited, depth + 1)


def _filter_action(action, pikepdf, remove: set, strip_js: bool, visited: set, depth: int = 0):
    """Return the action (chain) with unwanted action types removed, or None if nothing remains."""
    if depth > MAX_DEPTH:
        return action
    if isinstance(action, pikepdf.Array):
        kept = []
        for a in action:
            r = _filter_action(a, pikepdf, remove, strip_js, visited, depth + 1)
            if r is not None:
                kept.append(r)
        return pikepdf.Array(kept) if kept else None
    if not isinstance(action, pikepdf.Dictionary):
        return action
    if _seen(action, visited):
        return action
    nxt = action.get("/Next")
    new_next = _filter_action(nxt, pikepdf, remove, strip_js, visited, depth + 1) if nxt is not None else None
    if action.get("/S") in remove:
        return new_next
    if strip_js and "/JS" in action:  # e.g. Rendition actions may carry a /JS script
        del action["/JS"]
    if nxt is not None:
        if new_next is None:
            del action["/Next"]
        else:
            action["/Next"] = new_next
    return action


# =========================================================================== optional content
def _oc_state(pdf, pikepdf) -> tuple[dict, set]:
    """({objgen: name} for all OCGs, {objgen of hidden OCGs})."""
    ocp = pdf.Root.get("/OCProperties")
    if not isinstance(ocp, pikepdf.Dictionary):
        return {}, set()
    names: dict = {}
    ocgs = ocp.get("/OCGs")
    if isinstance(ocgs, pikepdf.Array):
        for g in ocgs:
            if isinstance(g, pikepdf.Dictionary) and _key(g) is not None:
                names[_key(g)] = _s(g.get("/Name", "(unnamed)"), 120)
    d = ocp.get("/D")
    hidden: set = set()
    if isinstance(d, pikepdf.Dictionary):
        base = d.get("/BaseState", pikepdf.Name.ON)
        on = {_key(g) for g in (d.get("/ON") or []) if isinstance(g, pikepdf.Dictionary)}
        off = {_key(g) for g in (d.get("/OFF") or []) if isinstance(g, pikepdf.Dictionary)}
        for k in names:
            if k in off or (base == pikepdf.Name.OFF and k not in on):
                hidden.add(k)
    return names, hidden


def _oc_hidden(oc, hidden: set, pikepdf, depth: int = 0):
    """True/False whether an /OC (OCG or OCMD) is hidden; None if it cannot be evaluated."""
    if not isinstance(oc, pikepdf.Dictionary) or depth > 8:
        return False
    t = oc.get("/Type")
    if t == pikepdf.Name.OCMD:
        if "/VE" in oc:
            return None
        groups = oc.get("/OCGs")
        if isinstance(groups, pikepdf.Dictionary):
            groups = [groups]
        elif isinstance(groups, pikepdf.Array):
            groups = [g for g in groups if isinstance(g, pikepdf.Dictionary)]
        else:
            return False
        if not groups:
            return False
        visible = [_key(g) not in hidden for g in groups]
        policy = oc.get("/P", pikepdf.Name.AnyOn)
        if policy == pikepdf.Name.AllOn:
            vis = all(visible)
        elif policy == pikepdf.Name.AnyOff:
            vis = not all(visible)
        elif policy == pikepdf.Name.AllOff:
            vis = not any(visible)
        else:
            vis = any(visible)
        return not vis
    return _key(oc) in hidden


_PATH_OPS = {"m", "l", "c", "v", "y", "h", "re"}
_PAINT_OPS = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n"}
_CLIP_OPS = {"W", "W*"}
_DROP_IN_HIDDEN = {"Tj", "TJ", "Do", "sh", "MP", "DP", "d0", "d1"}


def _filter_oc_ops(ops, resources, hidden: set, pikepdf, stats: dict) -> tuple[list, bool, list]:
    """Remove content inside hidden optional-content sections.

    Graphics/text *state* operators inside removed sections are kept so that the rendering of the
    remaining content is unchanged; only painting operators are dropped (clip paths are kept).
    Returns (new_ops, changed, visible_form_xobjects).
    """
    out: list = []
    changed = False
    depth = 0
    path_buf: list = []
    forms: list = []
    props = resources.get("/Properties") if isinstance(resources, pikepdf.Dictionary) else None
    xobjs = resources.get("/XObject") if isinstance(resources, pikepdf.Dictionary) else None
    instr = pikepdf.ContentStreamInstruction
    for inst in ops:
        if isinstance(inst, pikepdf.ContentStreamInlineImage):
            if depth:
                changed = True
                continue
            out.append(inst)
            continue
        op = str(inst.operator)
        operands = list(inst.operands)
        if op in ("BMC", "BDC"):
            if depth:
                depth += 1
                continue
            if op == "BDC" and len(operands) >= 2 and operands[0] == pikepdf.Name.OC:
                oc = operands[1]
                if isinstance(oc, pikepdf.Name) and isinstance(props, pikepdf.Dictionary):
                    oc = props.get(str(oc))
                h = _oc_hidden(oc, hidden, pikepdf)
                if h is None:
                    stats["unknown"] = stats.get("unknown", 0) + 1
                if h:
                    depth = 1
                    changed = True
                    stats["sections"] = stats.get("sections", 0) + 1
                    continue
            out.append(inst)
            continue
        if op == "EMC":
            if depth:
                depth -= 1
                if depth == 0 and path_buf:
                    path_buf = []
                continue
            out.append(inst)
            continue
        if depth:
            if op in _PATH_OPS or op in _CLIP_OPS:
                path_buf.append(inst)
                continue
            if op in _PAINT_OPS:
                if any(str(i.operator) in _CLIP_OPS for i in path_buf):
                    out.extend(path_buf)
                    out.append(instr([], pikepdf.Operator("n")))
                path_buf = []
                continue
            if op in _DROP_IN_HIDDEN:
                continue
            if op == "'":
                out.append(instr([], pikepdf.Operator("T*")))
                continue
            if op == '"':
                if len(operands) >= 2:
                    out.append(instr([operands[0]], pikepdf.Operator("Tw")))
                    out.append(instr([operands[1]], pikepdf.Operator("Tc")))
                out.append(instr([], pikepdf.Operator("T*")))
                continue
            out.append(inst)  # q, Q, cm, gs, colours, text state/positioning, BT/ET ...
            continue
        if op == "Do" and operands and isinstance(xobjs, pikepdf.Dictionary):
            xo = xobjs.get(str(operands[0]))
            if isinstance(xo, pikepdf.Stream):
                h = _oc_hidden(xo.get("/OC"), hidden, pikepdf) if xo.get("/OC") is not None else False
                if h:
                    changed = True
                    stats["xobjects"] = stats.get("xobjects", 0) + 1
                    continue
                if xo.get("/Subtype") == pikepdf.Name.Form:
                    forms.append(xo)
        out.append(inst)
    return out, changed, forms


def _strip_hidden_layers(pdf, hidden: set, pikepdf, ctx: TaskContext | None) -> dict:
    stats: dict = {"sections": 0, "xobjects": 0, "annotations": 0}
    visited: set = set()

    def process(stream_owner, resources, depth: int, is_page: bool) -> None:
        if depth > 16:
            return
        try:
            ops = pikepdf.parse_content_stream(stream_owner)
        except Exception:
            stats["unparsable"] = stats.get("unparsable", 0) + 1
            return
        new_ops, changed, forms = _filter_oc_ops(ops, resources, hidden, pikepdf, stats)
        if changed:
            data = pikepdf.unparse_content_stream(new_ops)
            if is_page:
                stream_owner.obj.Contents = pdf.make_stream(data)
            else:
                stream_owner.write(data)
        for xo in forms:
            if _seen(xo, visited):
                continue
            res = xo.get("/Resources")
            process(xo, res if isinstance(res, pikepdf.Dictionary) else resources, depth + 1, False)

    for pno, page in enumerate(pdf.pages):
        if ctx is not None:
            ctx.check()
        try:
            res = page.resources
        except Exception:
            res = page.obj.get("/Resources")
        process(page, res, 0, True)
        annots = page.obj.get("/Annots")
        if isinstance(annots, pikepdf.Array):
            keep = []
            for a in annots:
                if isinstance(a, pikepdf.Dictionary) and a.get("/OC") is not None and \
                        _oc_hidden(a.get("/OC"), hidden, pikepdf):
                    stats["annotations"] += 1
                    continue
                keep.append(a)
                ap = a.get("/AP") if isinstance(a, pikepdf.Dictionary) else None
                if isinstance(ap, pikepdf.Dictionary):
                    for _, app in ap.items():
                        for st in ([app] if isinstance(app, pikepdf.Stream) else
                                   [v for _, v in app.items() if isinstance(v, pikepdf.Stream)]
                                   if isinstance(app, pikepdf.Dictionary) else []):
                            if _seen(st, visited):
                                continue
                            r = st.get("/Resources")
                            process(st, r if isinstance(r, pikepdf.Dictionary) else None, 1, False)
            if len(keep) != len(annots):
                page.obj.Annots = pikepdf.Array(keep)
        # drop /Properties entries that point at removed groups
        res = page.obj.get("/Resources")
        props = res.get("/Properties") if isinstance(res, pikepdf.Dictionary) else None
        if isinstance(props, pikepdf.Dictionary):
            for name in list(props.keys()):
                v = props.get(name)
                if isinstance(v, pikepdf.Dictionary) and v.get("/Type") == pikepdf.Name.OCG and _key(v) in hidden:
                    del props[name]

    if stats.get("unknown"):
        return stats  # keep the groups: some content visibility could not be evaluated
    # remove the hidden groups from the OC configuration
    ocp = pdf.Root.get("/OCProperties")

    def prune(arr):
        if not isinstance(arr, pikepdf.Array):
            return arr
        kept = []
        for item in arr:
            if isinstance(item, pikepdf.Array):
                sub = prune(item)
                if len(sub):
                    kept.append(sub)
            elif isinstance(item, pikepdf.Dictionary) and _key(item) in hidden:
                continue
            else:
                kept.append(item)
        return pikepdf.Array(kept)

    def prune_config(cfg):
        if not isinstance(cfg, pikepdf.Dictionary):
            return
        for k in ("/ON", "/OFF", "/Order", "/RBGroups", "/Locked"):
            if k in cfg:
                cfg[k] = prune(cfg[k])
        as_ = cfg.get("/AS")
        if isinstance(as_, pikepdf.Array):
            for usage in as_:
                if isinstance(usage, pikepdf.Dictionary) and "/OCGs" in usage:
                    usage["/OCGs"] = prune(usage["/OCGs"])

    if isinstance(ocp, pikepdf.Dictionary):
        ocp["/OCGs"] = prune(ocp.get("/OCGs", pikepdf.Array()))
        prune_config(ocp.get("/D"))
        cfgs = ocp.get("/Configs")
        if isinstance(cfgs, pikepdf.Array):
            for c in cfgs:
                prune_config(c)
        if len(ocp.get("/OCGs", [])) == 0:
            del pdf.Root["/OCProperties"]
    stats["groups_removed"] = len(hidden)
    return stats


# =========================================================================== inspection
def _count_revisions(path) -> int:
    """Number of incremental updates (``%%EOF`` sections beyond the first)."""
    eofs = 0
    tail = b""
    linearized = False
    with open(long_path(path), "rb") as fh:
        first = True
        while True:
            chunk = fh.read(8 * 1024 * 1024)
            if not chunk:
                break
            if first:
                linearized = b"/Linearized" in chunk[:2048]
                first = False
            buf = tail + chunk
            eofs += buf.count(b"%%EOF") - tail.count(b"%%EOF")
            tail = buf[-5:]
    extra = 1 if (linearized and eofs >= 2) else 0
    return max(0, eofs - 1 - extra)


def _xmp_info(pdf, pikepdf) -> dict:
    meta = pdf.Root.get("/Metadata")
    if not isinstance(meta, pikepdf.Stream):
        return {"present": False, "size": 0, "preview": ""}
    try:
        data = bytes(meta.read_bytes())
    except Exception:
        return {"present": True, "size": int(meta.get("/Length", 0) or 0), "preview": "(unreadable)"}
    text = data[:200_000].decode("utf-8", errors="replace")
    items: list[str] = []
    for m in re.finditer(r"<([\w-]+:[\w-]+)(?:\s[^>]*)?>\s*<rdf:(?:Seq|Bag|Alt)>(.*?)</rdf:(?:Seq|Bag|Alt)>",
                         text, re.S):
        vals = re.findall(r"<rdf:li[^>]*>([^<]{0,200})</rdf:li>", m.group(2))
        if vals:
            items.append(f"{m.group(1)}: {', '.join(v.strip() for v in vals if v.strip())}")
    for m in re.finditer(r"<([\w-]+:[\w-]+)(?:\s[^>]*)?>([^<>]{1,200})</\1>", text):
        if m.group(1).startswith("rdf:"):
            continue
        val = m.group(2).strip()
        if val:
            items.append(f"{m.group(1)}: {val}")
    for m in re.finditer(r"\s([\w-]+:[\w-]+)=\"([^\"]{1,200})\"", text):
        if not m.group(1).startswith(("xmlns", "rdf:", "x:")):
            items.append(f"{m.group(1)}: {m.group(2)}")
    preview = "; ".join(dict.fromkeys(items))
    if not preview:
        preview = re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", text)).strip()
    return {"present": True, "size": len(data), "preview": _s(preview, 600)}


def _field_kind(f, pikepdf, inherited=None):
    ft = f.get("/FT")
    return ft if ft is not None else inherited


def _terminal_fields(acro, pikepdf):
    """Yield (field_dict, field_type) for terminal form fields (type inherited from parents)."""
    stack = [(f, None) for f in (acro.get("/Fields", []) or [])]
    seen: set = set()
    count = 0
    while stack and count < 100000:
        f, inherited = stack.pop()
        count += 1
        if not isinstance(f, pikepdf.Dictionary):
            continue
        if _seen(f, seen):
            continue
        ft = _field_kind(f, pikepdf, inherited)
        kids = f.get("/Kids")
        child_fields = []
        if isinstance(kids, pikepdf.Array):
            child_fields = [kd for kd in kids if isinstance(kd, pikepdf.Dictionary) and "/T" in kd]
        if child_fields:
            stack.extend((kd, ft) for kd in child_fields)
        else:
            yield f, ft


def _has_value(f, ft, pikepdf) -> bool:
    v = f.get("/V")
    if v is None:
        return False
    if ft == pikepdf.Name.Btn:
        return isinstance(v, pikepdf.Name) and v != pikepdf.Name.Off
    if ft == pikepdf.Name.Sig:
        return False
    if isinstance(v, pikepdf.String):
        return len(bytes(v)) > 0
    if isinstance(v, pikepdf.Array):
        return len(v) > 0
    return True


def inspect_document(pdf, path, pikepdf) -> dict:
    """Structural privacy inspection of an open pikepdf document."""
    root = pdf.Root
    # document info
    info: dict[str, str] = {}
    di = pdf.trailer.get("/Info")
    if isinstance(di, pikepdf.Dictionary):
        for k, v in di.items():
            info[_s(k, 60).lstrip("/")] = _s(v, 500)
    # thumbnails, annotations, piece info
    thumbnails = 0
    comments = 0
    other = 0
    attachments: list[dict] = []
    piece = isinstance(root.get("/PieceInfo"), pikepdf.Dictionary)
    for page in pdf.pages:
        if page.obj.get("/Thumb") is not None:
            thumbnails += 1
        if page.obj.get("/PieceInfo") is not None:
            piece = True
        annots = page.obj.get("/Annots")
        if not isinstance(annots, pikepdf.Array):
            continue
        for a in annots:
            if not isinstance(a, pikepdf.Dictionary):
                continue
            st = a.get("/Subtype")
            if st is not None and str(st) in COMMENT_SUBTYPES:
                comments += 1
            elif st == pikepdf.Name.Popup:
                continue
            else:
                other += 1
            if st == pikepdf.Name.FileAttachment and len(attachments) < MAX_LIST:
                fs = a.get("/FS")
                name = _filespec_target(fs, pikepdf) or _s(a.get("/Contents", "attachment"), 120)
                attachments.append({"name": name, "size": _filespec_size(fs, pikepdf), "source": "annotation"})
    if not piece:
        for obj in pdf.objects:
            if isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
                try:
                    if "/PieceInfo" in obj:
                        piece = True
                        break
                except Exception:
                    continue
    # embedded files (name tree)
    names = root.get("/Names")
    js_count = 0
    if isinstance(names, pikepdf.Dictionary):
        ef = names.get("/EmbeddedFiles")
        if isinstance(ef, pikepdf.Dictionary):
            for name, fs in _name_tree_items(ef, pikepdf):
                if len(attachments) >= MAX_LIST:
                    break
                display = _filespec_target(fs, pikepdf) or _s(name, 120)
                attachments.append({"name": display, "size": _filespec_size(fs, pikepdf), "source": "document"})
        jst = names.get("/JavaScript")
        if isinstance(jst, pikepdf.Dictionary):
            for _, action in _name_tree_items(jst, pikepdf):
                js_count += 1
    # actions
    external: list[dict] = []
    visited: set = set()

    def visit(action) -> None:
        nonlocal js_count
        s = action.get("/S")
        if s == pikepdf.Name.JavaScript:
            js_count += 1
        elif "/JS" in action:
            js_count += 1
        if s is not None and str(s) in EXTERNAL_TYPES and len(external) < MAX_LIST:
            external.append({"type": str(s).lstrip("/"), "target": _action_target(action, pikepdf)})

    for container, key, _loc in _action_slots(pdf, pikepdf):
        try:
            _walk_action(container.get(key), pikepdf, visit, visited)
        except Exception:
            continue
    # optional content
    oc_names, hidden = _oc_state(pdf, pikepdf)
    hidden_layers = [oc_names[k] for k in oc_names if k in hidden]
    # forms
    acro = root.get("/AcroForm")
    fields = values = 0
    xfa = False
    if isinstance(acro, pikepdf.Dictionary):
        xfa = acro.get("/XFA") is not None
        for f, ft in _terminal_fields(acro, pikepdf):
            fields += 1
            if _has_value(f, ft, pikepdf):
                values += 1
    xmp = _xmp_info(pdf, pikepdf)
    return {
        "info": info,
        "xmp": xmp,
        "thumbnails": thumbnails,
        "annotations": {"comments": comments, "other": other},
        "hidden_layers": hidden_layers,
        "embedded_files": attachments,
        "javascript": js_count,
        "external_actions": external,
        "revisions": _count_revisions(path),
        "piece_info": bool(piece),
        "form_fields": fields,
        "form_values": values,
        "xfa": xfa,
        "layers": len(oc_names),
        "pages": len(pdf.pages),
        "encrypted": bool(pdf.is_encrypted),
    }


def _internal_error(op: str, exc: BaseException, *secret_values) -> OperationError:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    text = redact_secrets(text, *secret_values)[:200]
    log.error("Unexpected %s in %s: %s\n%s", type(exc).__name__, op, text,
              "".join(traceback.format_tb(exc.__traceback__, limit=12)))
    return OperationError(f"Unexpected error ({type(exc).__name__}: {text}).", code="internal")


def _summary(d: dict) -> list[str]:
    parts = []
    if d["info"]:
        parts.append(f"{len(d['info'])} document info field(s)")
    if d["xmp"]["present"]:
        parts.append("XMP metadata")
    if d["thumbnails"]:
        parts.append(f"{d['thumbnails']} thumbnail(s)")
    if d["annotations"]["comments"]:
        parts.append(f"{d['annotations']['comments']} comment(s)")
    if d["hidden_layers"]:
        parts.append(f"{len(d['hidden_layers'])} hidden layer(s)")
    if d["embedded_files"]:
        parts.append(f"{len(d['embedded_files'])} embedded file(s)")
    if d["javascript"]:
        parts.append(f"{d['javascript']} JavaScript action(s)")
    if d["external_actions"]:
        parts.append(f"{len(d['external_actions'])} external action(s)")
    if d["revisions"]:
        parts.append(f"{d['revisions']} earlier revision(s)")
    if d["piece_info"]:
        parts.append("application private data (PieceInfo)")
    if d["form_values"]:
        parts.append(f"{d['form_values']} filled form field(s)")
    return parts


def task_metadata_inspect(params: dict, ctx: TaskContext) -> dict:
    import pikepdf
    inp = validate_input_file(params.get("input"), kind="pdf")
    password = params.get("password") or None
    result = OperationResult(op="metadata_inspect", inputs=[str(inp)], input_size=file_size(inp))
    try:
        ctx.stage("Inspecting hidden data", None)
        with open_pike(inp, password) as pdf:
            details = inspect_document(pdf, inp, pikepdf)
        ctx.check()
    except (OperationError, Cancelled, MemoryError):
        raise
    except Exception as exc:
        raise _internal_error("metadata_inspect", exc, password) from None
    result.details.update(details)
    found = _summary(details)
    result.message = ("Found: " + ", ".join(found) + ".") if found else "No hidden data or metadata found."
    if details["javascript"]:
        result.warnings.append("The document contains JavaScript. ZeroFigure never runs it.")
    if any(a["type"] == "Launch" for a in details["external_actions"]):
        result.warnings.append("The document contains 'Launch' actions that can try to open programs or files.")
    if details["revisions"]:
        result.warnings.append(f"The file contains {details['revisions']} earlier revision(s); deleted or "
                               "changed content may still be recoverable from them.")
    result.status = SUCCESS
    return result.to_dict()


# =========================================================================== cleaning
def _parse_remove(value: Any) -> dict[str, bool]:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise OperationError("The 'remove' settings are invalid.", code="invalid_params")
    unknown = [k for k in value if k not in CATEGORIES]
    if unknown:
        raise OperationError(f"Unknown category: {', '.join(map(str, unknown))[:80]}.", code="invalid_params")
    return {k: bool(value.get(k, False)) for k in CATEGORIES}


def _parse_set_info(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise OperationError("The new document properties are invalid.", code="invalid_params")
    out: dict[str, str] = {}
    for k, v in value.items():
        if k not in INFO_KEYS:
            raise OperationError(f"Unknown document property '{str(k)[:30]}'.", code="invalid_params")
        if v is None:
            continue
        if not isinstance(v, str):
            raise OperationError("Document properties must be text.", code="invalid_params")
        v = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", v).strip()
        if len(v) > 2000:
            raise OperationError("A document property is too long (max 2000 characters).", code="invalid_params")
        out[k] = v
    return out


def _filter_annots(pdf, pikepdf, should_remove: Callable) -> int:
    """Remove annotations for which ``should_remove(annot)`` is true, plus their popups."""
    removed = 0
    for page in pdf.pages:
        annots = page.obj.get("/Annots")
        if not isinstance(annots, pikepdf.Array):
            continue
        flags = []
        gone: set = set()
        for a in annots:
            rm = isinstance(a, pikepdf.Dictionary) and bool(should_remove(a))
            flags.append(rm)
            if rm and _key(a) is not None:
                gone.add(_key(a))
        keep = []
        for a, rm in zip(annots, flags):
            if rm:
                removed += 1
                continue
            if isinstance(a, pikepdf.Dictionary) and a.get("/Subtype") == pikepdf.Name.Popup:
                parent = a.get("/Parent")
                if parent is None or (_key(parent) is not None and _key(parent) in gone):
                    continue  # popup of a removed annotation (or an orphan popup)
            keep.append(a)
        if len(keep) != len(annots):
            page.obj.Annots = pikepdf.Array(keep)
    return removed


def _remove_comments(pdf, pikepdf) -> int:
    return _filter_annots(pdf, pikepdf, lambda a: str(a.get("/Subtype", "")) in COMMENT_SUBTYPES)


def _remove_embedded(pdf, pikepdf) -> int:
    removed = 0
    names = pdf.Root.get("/Names")
    if isinstance(names, pikepdf.Dictionary) and "/EmbeddedFiles" in names:
        removed += sum(1 for _ in _name_tree_items(names.get("/EmbeddedFiles"), pikepdf))
        del names["/EmbeddedFiles"]
    for key in ("/AF", "/Collection"):
        if key in pdf.Root:
            del pdf.Root[key]
    for page in pdf.pages:
        if "/AF" in page.obj:
            del page.obj["/AF"]
    removed += _filter_annots(pdf, pikepdf, lambda a: a.get("/Subtype") == pikepdf.Name.FileAttachment)
    _drop_empty_names(pdf, pikepdf)
    return removed


def _drop_empty_names(pdf, pikepdf) -> None:
    names = pdf.Root.get("/Names")
    if isinstance(names, pikepdf.Dictionary) and len(list(names.keys())) == 0:
        del pdf.Root["/Names"]


def _remove_actions(pdf, pikepdf, remove: set, strip_js: bool) -> int:
    """Filter actions of the given types everywhere. Returns the number of slots changed."""
    changed = 0
    marker = pikepdf.Name("/ZFRemoveLink")
    for container, key, _loc in list(_action_slots(pdf, pikepdf)):
        try:
            action = container.get(key)
            before = _count_types(action, pikepdf, remove, strip_js)
            if not before:
                continue
            new = _filter_action(action, pikepdf, remove, strip_js, set())
            changed += before
            if new is None:
                del container[key]
                if key == "/A" and container.get("/Subtype") == pikepdf.Name.Link and "/Dest" not in container:
                    container[marker] = True
            else:
                container[key] = new
        except Exception:
            continue
    # empty /AA dictionaries
    for page in pdf.pages:
        for holder in [page.obj] + [a for a in (page.obj.get("/Annots") or []) if isinstance(a, pikepdf.Dictionary)]:
            aa = holder.get("/AA")
            if isinstance(aa, pikepdf.Dictionary) and len(list(aa.keys())) == 0:
                del holder["/AA"]
    aa = pdf.Root.get("/AA")
    if isinstance(aa, pikepdf.Dictionary) and len(list(aa.keys())) == 0:
        del pdf.Root["/AA"]
    # link annotations that no longer do anything are removed
    _filter_annots(pdf, pikepdf, lambda a: marker in a)
    for page in pdf.pages:  # defensive: never leave the private marker behind
        for a in page.obj.get("/Annots") or []:
            if isinstance(a, pikepdf.Dictionary) and marker in a:
                del a[marker]
    return changed


def _count_types(action, pikepdf, types: set, strip_js: bool) -> int:
    n = 0
    visited: set = set()

    def visit(a) -> None:
        nonlocal n
        if a.get("/S") in types:
            n += 1
        elif strip_js and "/JS" in a:
            n += 1
    _walk_action(action, pikepdf, visit, visited)
    return n


def _remove_javascript(pdf, pikepdf) -> int:
    removed = 0
    names = pdf.Root.get("/Names")
    if isinstance(names, pikepdf.Dictionary) and "/JavaScript" in names:
        removed += sum(1 for _ in _name_tree_items(names.get("/JavaScript"), pikepdf))
        del names["/JavaScript"]
        _drop_empty_names(pdf, pikepdf)
    removed += _remove_actions(pdf, pikepdf, {pikepdf.Name.JavaScript}, strip_js=True)
    return removed


def _clear_form_data(pdf, pikepdf) -> int:
    acro = pdf.Root.get("/AcroForm")
    if not isinstance(acro, pikepdf.Dictionary):
        return 0
    cleared = 0
    needs_appearance = False
    for f, ft in _terminal_fields(acro, pikepdf):
        if ft == pikepdf.Name.Sig:
            continue
        flags = int(f.get("/Ff", 0) or 0)
        if ft == pikepdf.Name.Btn:
            if flags & (1 << 16):  # push button: no value
                continue
            had = _has_value(f, ft, pikepdf)
            f["/V"] = pikepdf.Name.Off
            widgets = [k for k in (f.get("/Kids") or []) if isinstance(k, pikepdf.Dictionary)] or [f]
            for w in widgets:
                if "/AS" in w:
                    w["/AS"] = pikepdf.Name.Off
            cleared += 1 if had else 0
            continue
        if not _has_value(f, ft, pikepdf):
            continue
        if "/V" in f:
            del f["/V"]
        if "/I" in f:
            del f["/I"]
        widgets = [k for k in (f.get("/Kids") or []) if isinstance(k, pikepdf.Dictionary)] or [f]
        for w in widgets:
            if "/AP" in w:  # the appearance shows the old value
                del w["/AP"]
                needs_appearance = True
        cleared += 1
    if acro.get("/XFA") is not None:
        del acro["/XFA"]
    if needs_appearance:
        acro["/NeedAppearances"] = True
    return cleared


def _remove_piece_info(pdf, pikepdf) -> int:
    removed = 0
    if "/PieceInfo" in pdf.Root:
        del pdf.Root["/PieceInfo"]
        removed += 1
    for obj in pdf.objects:
        try:
            if isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)) and "/PieceInfo" in obj:
                del obj["/PieceInfo"]
                removed += 1
        except Exception:
            continue
    return removed


def _remove_xmp(pdf, pikepdf) -> int:
    removed = 0
    if "/Metadata" in pdf.Root:
        del pdf.Root["/Metadata"]
        removed += 1
    for obj in pdf.objects:
        try:
            if isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)) and "/Metadata" in obj:
                del obj["/Metadata"]
                removed += 1
        except Exception:
            continue
    return removed


def _remove_thumbnails(pdf) -> int:
    removed = 0
    for page in pdf.pages:
        if "/Thumb" in page.obj:
            del page.obj["/Thumb"]
            removed += 1
    return removed


def task_metadata_clean(params: dict, ctx: TaskContext) -> dict:
    import pikepdf
    op = "metadata_clean"
    inp = validate_input_file(params.get("input"), kind="pdf")
    out = validate_output_path(params.get("output"), [str(inp)])
    password = params.get("password") or None
    remove = _parse_remove(params.get("remove"))
    set_info = _parse_set_info(params.get("set_info"))
    if not any(remove.values()) and not set_info:
        raise OperationError("Select at least one kind of data to remove.", code="nothing_selected")
    result = OperationResult(op=op, inputs=[str(inp)], input_size=file_size(inp))
    try:
        sigs = count_signatures(inp, password)
        if sigs > 0 and not params.get("allow_signature_invalidation"):
            raise OperationError(
                "This PDF is digitally signed. Cleaning rewrites the file and invalidates the "
                f"{sigs} existing signature(s). Enable 'allow signature invalidation' to continue.",
                code="signed_document")
        ctx.stage("Inspecting", 0.05)
        removed: dict[str, int] = {}
        notes: list[str] = []
        with open_pike(inp, password) as pdf:
            before = inspect_document(pdf, inp, pikepdf)
            encrypted = bool(pdf.is_encrypted)
            ctx.check()
            ctx.stage("Removing selected data", 0.15)
            if remove["hidden_layers"]:
                _, hidden = _oc_state(pdf, pikepdf)
                if hidden:
                    st = _strip_hidden_layers(pdf, hidden, pikepdf, ctx)
                    removed["hidden_layers"] = len(hidden)
                    if st.get("unknown"):
                        notes.append("Some layer visibility expressions could not be evaluated; those hidden "
                                     "layers were kept.")
                    if st.get("unparsable"):
                        notes.append(f"{st['unparsable']} content stream(s) could not be parsed.")
                else:
                    removed["hidden_layers"] = 0
            ctx.check()
            if remove["comments"]:
                removed["comments"] = _remove_comments(pdf, pikepdf)
            if remove["embedded_files"]:
                removed["embedded_files"] = _remove_embedded(pdf, pikepdf)
            if remove["javascript"]:
                removed["javascript"] = _remove_javascript(pdf, pikepdf)
                acro = pdf.Root.get("/AcroForm")
                if isinstance(acro, pikepdf.Dictionary) and acro.get("/XFA") is not None:
                    del acro["/XFA"]
                    notes.append("The XFA form layer (which can contain scripts) was removed; the standard "
                                 "form fields remain.")
            if remove["external_actions"]:
                removed["external_actions"] = _remove_actions(pdf, pikepdf, {pikepdf.Name(t) for t in EXTERNAL_TYPES},
                                                              strip_js=False)
            if remove["form_data"]:
                removed["form_data"] = _clear_form_data(pdf, pikepdf)
            if remove["piece_info"]:
                removed["piece_info"] = _remove_piece_info(pdf, pikepdf)
            if remove["thumbnails"]:
                removed["thumbnails"] = _remove_thumbnails(pdf)
            if remove["xmp"]:
                removed["xmp"] = _remove_xmp(pdf, pikepdf)
            if remove["info"]:
                removed["info"] = len(before["info"])
                if "/Info" in pdf.trailer:
                    del pdf.trailer["/Info"]
            ctx.check()
            if set_info:
                di = pdf.trailer.get("/Info")
                if not isinstance(di, pikepdf.Dictionary):
                    pdf.trailer["/Info"] = pdf.make_indirect(pikepdf.Dictionary())
                    di = pdf.trailer["/Info"]
                for k, v in set_info.items():
                    if v:
                        di[INFO_KEYS[k]] = pikepdf.String(v)
                    elif INFO_KEYS[k] in di:
                        del di[INFO_KEYS[k]]
                if isinstance(pdf.Root.get("/Metadata"), pikepdf.Stream):
                    try:
                        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as meta:
                            meta.load_from_docinfo(di, delete_missing=False, raise_failure=False)
                    except Exception:
                        notes.append("The XMP metadata could not be updated to match the new properties.")
            if remove["info"] and not remove["xmp"] and before["xmp"]["present"]:
                notes.append("XMP metadata was kept and may still contain title/author information.")
            ensure_disk_space(out.parent, file_size(inp) * 2)
            ctx.stage("Writing cleaned copy", 0.6)
            with AtomicOutput(out) as ao:
                pdf.save(ao.tmp_str, encryption=True if encrypted else False,
                         progress=lambda pct: ctx.progress(0.6 + 0.2 * pct / 100.0))
                ctx.check()
                ctx.stage("Verifying", 0.85)
                checks, after = _verify_clean(ao.tmp_str, password, before, remove, set_info, pikepdf)
                if any(c.status == FAIL for c in checks):
                    failed = "; ".join(c.name for c in checks if c.status == FAIL)
                    raise OperationError(f"Cleaning could not be verified ({failed}); no output was written.",
                                         code="verification_failed")
                final = ao.commit()
    except (OperationError, Cancelled, MemoryError):
        raise
    except Exception as exc:
        raise _internal_error(op, exc, password) from None

    result.checks.extend(checks)
    size = file_size(final)
    result.outputs.append(OutputFile(str(final), size, "Cleaned PDF", after["pages"]))
    result.output_size = size
    result.warnings.extend(notes)
    if any(c.status == WARN for c in checks):
        result.warnings.extend(c.detail for c in checks if c.status == WARN and c.detail)
    result.details.update({
        "removed": removed,
        "requested": [k for k, v in remove.items() if v],
        "set_info": sorted(set_info),
        "before": _brief(before),
        "after": _brief(after),
        "revisions_dropped": before["revisions"],
        "full_rewrite": True,
        "encryption_kept": encrypted,
    })
    result.status = WARNING if result.warnings else SUCCESS
    done = [k.replace("_", " ") for k, v in remove.items() if v]
    result.message = ("Removed " + ", ".join(done) + (" and updated document properties." if set_info else ".")
                      if done else "Document properties updated.")
    return result.to_dict()


def _brief(d: dict) -> dict:
    return {
        "info": len(d["info"]), "xmp": d["xmp"]["present"], "thumbnails": d["thumbnails"],
        "comments": d["annotations"]["comments"], "other_annotations": d["annotations"]["other"],
        "hidden_layers": len(d["hidden_layers"]), "embedded_files": len(d["embedded_files"]),
        "javascript": d["javascript"], "external_actions": len(d["external_actions"]),
        "revisions": d["revisions"], "piece_info": d["piece_info"], "form_values": d["form_values"],
        "pages": d["pages"],
    }


def _category_count(d: dict, cat: str) -> int:
    return {
        "info": len(d["info"]), "xmp": int(d["xmp"]["present"]), "thumbnails": d["thumbnails"],
        "comments": d["annotations"]["comments"], "hidden_layers": len(d["hidden_layers"]),
        "embedded_files": len(d["embedded_files"]), "javascript": d["javascript"],
        "external_actions": len(d["external_actions"]), "piece_info": int(d["piece_info"]),
        "form_data": d["form_values"],
    }[cat]


_LABELS = {"info": "Document info", "xmp": "XMP metadata", "thumbnails": "Page thumbnails",
           "comments": "Comments", "hidden_layers": "Hidden layers", "embedded_files": "Embedded files",
           "javascript": "JavaScript", "external_actions": "External actions", "piece_info": "PieceInfo",
           "form_data": "Form data"}


def _verify_clean(path: str, password: str | None, before: dict, remove: dict, set_info: dict,
                  pikepdf) -> tuple[list[Check], dict]:
    checks: list[Check] = []
    with open_pike(path, password) as pdf:
        after = inspect_document(pdf, path, pikepdf)
        di = pdf.trailer.get("/Info")
        info_after = {str(k): str(v) for k, v in di.items()} if isinstance(di, pikepdf.Dictionary) else {}
    for cat in CATEGORIES:
        b, a = _category_count(before, cat), _category_count(after, cat)
        label = _LABELS[cat]
        if remove[cat]:
            if cat == "info" and set_info:
                expected = {INFO_KEYS[k] for k, v in set_info.items() if v}
                ok = set(info_after) <= expected
                checks.append(Check(f"{label} removed", PASS if ok else FAIL,
                                    "Only the newly set properties remain." if ok else "Old entries remain."))
                continue
            checks.append(Check(f"{label} removed", PASS if a == 0 else FAIL,
                                f"{b} before, {a} after"))
        else:
            if cat == "info" and set_info:
                ok = all(info_after.get(INFO_KEYS[k]) == v for k, v in set_info.items() if v)
                checks.append(Check("Document properties set", PASS if ok else FAIL, ", ".join(sorted(set_info))))
                continue
            if b == a:
                checks.append(Check(f"{label} kept", INFO if b else SKIP, f"{b} (not selected for removal)"))
            else:
                checks.append(Check(f"{label} kept", WARN,
                                    f"{label} changed from {b} to {a} as a side effect of the selected removals."))
    if set_info and remove.get("info"):
        ok = all(info_after.get(INFO_KEYS[k]) == v for k, v in set_info.items() if v)
        checks.append(Check("Document properties set", PASS if ok else FAIL, ", ".join(sorted(set_info))))
    checks.append(Check("Earlier revisions dropped", PASS if after["revisions"] == 0 else FAIL,
                        f"{before['revisions']} earlier revision(s) in the original; full rewrite"))
    checks.append(Check("Page count", PASS if after["pages"] == before["pages"] else FAIL,
                        f"{after['pages']} of {before['pages']} pages"))
    pymupdf = mupdf()
    try:
        doc = pymupdf.open(long_path(path), filetype="pdf")
        try:
            if doc.needs_pass:
                doc.authenticate(password or "")
            ok = doc.page_count == before["pages"]
            if ok:
                doc[0].get_text("text")
            checks.append(Check("Second engine (MuPDF) check", PASS if ok else FAIL, f"{doc.page_count} pages"))
        finally:
            doc.close()
    except Exception as exc:  # pragma: no cover - defensive
        checks.append(Check("Second engine (MuPDF) check", FAIL, type(exc).__name__))
    return checks, after
