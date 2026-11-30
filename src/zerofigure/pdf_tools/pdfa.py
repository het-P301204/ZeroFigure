"""Built-in PDF/A-1b / 2b / 3b conversion (pikepdf/QPDF, offline) with an internal pre-flight.

Conversion steps
  * appearance streams are generated (MuPDF) for annotations/widgets that lack them;
  * encryption, JavaScript (name tree, OpenAction, page/annotation/field additional actions) and
    actions forbidden by the selected part (Launch, ImportData, ResetForm, Sound, Movie, ...) are removed;
  * embedded files: removed for 1b, kept only if they are PDF/A themselves for 2b, kept and given the
    required /AFRelationship, /Subtype and catalog /AF entries for 3b;
  * annotations: forbidden types removed, hidden annotations removed, /F print flag set, appearance
    dictionaries reduced to /N, /NeedAppearances and XFA removed from the form;
  * LZW streams are re-encoded with Flate; image /Interpolate, /Alternates, /OPI and transfer
    functions removed; 1b: optional content removed, transparency groups removed when the
    document has no real transparency (otherwise reported as a blocking problem);
  * the 12 standard PDF fonts, which most simple generators do not embed, are embedded using the
    metric-compatible URW fonts built into MuPDF (other unembedded fonts are a pre-flight FAIL);
  * an sRGB OutputIntent (ICC v2 profile generated in code, no network) is added if no PDF/A
    output intent exists, XMP is rebuilt with pdfaid:part/conformance and synced with the Info dict.

The internal pre-flight re-opens the written file and checks the rules above independently.
Compliance is only claimed when a locally installed veraPDF validates the file.
"""
from __future__ import annotations

import datetime as _dt
import io
import os
import re
import shutil
import struct
import zlib
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

from zerofigure.pdf_tools._common import commit_file, get_password, pike_open, plural, require_unsigned, short_exc
from zerofigure.security.paths import ensure_disk_space, long_path, validate_input_file, validate_output_path
from zerofigure.utils.fmt import human_size
from zerofigure.utils.pdfio import file_size, mupdf
from zerofigure.workers.types import (FAIL, INFO, PASS, SKIP, SUCCESS, WARN, WARNING, Cancelled, OperationError,
                                      OperationResult, TaskContext)

OP = "pdfa"
LEVELS = {"1b": ("1", "B", "1.4"), "2b": ("2", "B", "1.7"), "3b": ("3", "B", "1.7")}
VERAPDF_TIMEOUT = 600

_FORBIDDEN_ACTIONS = {
    "1": {"Launch", "Sound", "Movie", "ResetForm", "ImportData", "JavaScript", "SetState", "NoOp"},
    "2": {"Launch", "Sound", "Movie", "ResetForm", "ImportData", "JavaScript", "Hide", "SetOCGState",
          "Rendition", "Trans", "GoTo3DView", "SetState", "NoOp", "RichMediaExecute"},
}
_FORBIDDEN_ACTIONS["3"] = _FORBIDDEN_ACTIONS["2"]
_ALLOWED_NAMED = {"NextPage", "PrevPage", "FirstPage", "LastPage"}
_ANNOTS_1 = {"Text", "Link", "FreeText", "Line", "Square", "Circle", "Polygon", "PolyLine", "Highlight",
             "Underline", "Squiggly", "StrikeOut", "Stamp", "Ink", "Popup", "Widget", "PrinterMark", "TrapNet"}
_ANNOTS_2 = _ANNOTS_1 | {"Caret", "FileAttachment", "Watermark", "Redact"}
_ALLOWED_ANNOTS = {"1": _ANNOTS_1, "2": _ANNOTS_2, "3": _ANNOTS_2}
_NO_AP_NEEDED = {"Popup", "Link"}
_GENERALIZED_FILTERS = {"/FlateDecode", "/LZWDecode", "/ASCIIHexDecode", "/ASCII85Decode", "/RunLengthDecode",
                        "/Fl", "/LZW", "/AHx", "/A85", "/RL"}
# annotation flag bits
F_INVISIBLE, F_HIDDEN, F_PRINT, F_NOVIEW, F_TOGGLENOVIEW = 1, 2, 4, 32, 256

# ---------------------------------------------------------------------------------------- ICC
_ICC_CACHE: bytes | None = None


def srgb_icc_profile() -> bytes:
    """A minimal ICC v2.1 sRGB (IEC 61966-2.1) matrix/TRC display profile built in code.

    Version 2 is accepted by every PDF/A part (PDF/A-1 does not allow v4 profiles, which is what
    LittleCMS' built-in sRGB would produce).  Colorants are the Bradford-adapted D50 values.
    """
    global _ICC_CACHE
    if _ICC_CACHE is not None:
        return _ICC_CACHE

    def s15(v: float) -> bytes:
        return struct.pack(">i", int(round(v * 65536)))

    def xyz(x: float, y: float, z: float) -> bytes:
        return b"XYZ " + b"\0" * 4 + s15(x) + s15(y) + s15(z)

    def desc(text: str) -> bytes:
        a = text.encode("ascii") + b"\0"
        return (b"desc" + b"\0" * 4 + struct.pack(">I", len(a)) + a + struct.pack(">II", 0, 0)
                + struct.pack(">HB", 0, 0) + b"\0" * 67)

    def curve() -> bytes:
        n = 1024
        vals = []
        for i in range(n):
            c = i / (n - 1)
            lin = c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            vals.append(int(round(lin * 65535)))
        return b"curv" + b"\0" * 4 + struct.pack(">I", n) + struct.pack(f">{n}H", *vals)

    tags = [(b"desc", desc("sRGB IEC61966-2.1")),
            (b"cprt", b"text" + b"\0" * 4 + b"No copyright, use freely\0"),
            (b"wtpt", xyz(0.9642, 1.0, 0.8249)),
            (b"rXYZ", xyz(0.4360747, 0.2225045, 0.0139322)),
            (b"gXYZ", xyz(0.3850649, 0.7168786, 0.0971045)),
            (b"bXYZ", xyz(0.1430804, 0.0606169, 0.7141733)),
            (b"rTRC", curve())]
    shared = [(b"gTRC", b"rTRC"), (b"bTRC", b"rTRC")]
    count = len(tags) + len(shared)
    base = 128 + 4 + 12 * count
    data = b""
    offsets: dict[bytes, tuple[int, int]] = {}
    for sig, body in tags:
        while (base + len(data)) % 4:
            data += b"\0"
        offsets[sig] = (base + len(data), len(body))
        data += body
    while len(data) % 4:
        data += b"\0"
    entries = list(offsets.items()) + [(sig, offsets[ref]) for sig, ref in shared]
    table = struct.pack(">I", count) + b"".join(sig + struct.pack(">II", o, ln) for sig, (o, ln) in entries)
    size = 128 + len(table) + len(data)
    hdr = (struct.pack(">I", size) + b"\0\0\0\0" + bytes([2, 0x10, 0, 0]) + b"mntr" + b"RGB " + b"XYZ "
           + struct.pack(">6H", 2026, 1, 1, 0, 0, 0) + b"acsp" + b"MSFT" + b"\0" * 20
           + struct.pack(">I", 0) + s15(0.9642) + s15(1.0) + s15(0.8249) + b"\0" * 48)
    assert len(hdr) == 128
    _ICC_CACHE = hdr + table + data
    return _ICC_CACHE


# ---------------------------------------------------------------------------------------- helpers
def _name(obj: Any) -> str | None:
    try:
        import pikepdf
        if isinstance(obj, pikepdf.Name):
            return str(obj)
    except Exception:
        pass
    return None


def _filters(stream: Any) -> list[str]:
    import pikepdf
    f = stream.get("/Filter")
    if f is None:
        return []
    if isinstance(f, pikepdf.Array):
        return [str(x) for x in f]
    return [str(f)]


def _num(obj: Any, default: float = 1.0) -> float:
    try:
        return float(obj)
    except Exception:
        return default


def _iter_dict_items(d: Any) -> Iterable[tuple[str, Any]]:
    try:
        return list(d.items())
    except Exception:
        return []


def _pages_annots(pdf: Any) -> Iterable[tuple[int, Any, Any]]:
    import pikepdf
    for pno, page in enumerate(pdf.pages):
        annots = page.obj.get("/Annots")
        if not isinstance(annots, pikepdf.Array):
            continue
        for a in list(annots):
            if isinstance(a, pikepdf.Dictionary):
                yield pno, page, a


def _pdf_date(d: _dt.datetime) -> str:
    off = d.utcoffset() or _dt.timedelta(0)
    total = int(off.total_seconds() // 60)
    sign = "+" if total >= 0 else "-"
    hh, mm = divmod(abs(total), 60)
    return d.strftime("D:%Y%m%d%H%M%S") + f"{sign}{hh:02d}'{mm:02d}'"


# ---------------------------------------------------------------------------------------- stage 1
def _generate_appearances(src: Path, password: str | None, dst: str, ctx: TaskContext) -> int | None:
    """Create appearance streams (MuPDF) for annotations/widgets that need one but lack it."""
    pymupdf = mupdf()
    doc = pymupdf.open(long_path(src), filetype="pdf")
    try:
        if doc.needs_pass and not (password and doc.authenticate(password)):
            raise OperationError("The password is incorrect.", code="bad_password")
        fixed = 0
        for page in doc:
            ctx.check()
            for annot in page.annots():
                try:
                    typ = annot.type[1]
                    if typ in _NO_AP_NEEDED:
                        continue
                    if doc.xref_get_key(annot.xref, "AP")[0] == "null" and not annot.rect.is_empty:
                        annot.update()
                        fixed += 1
                except Exception:
                    continue
            for w in page.widgets():
                try:
                    if doc.xref_get_key(w.xref, "AP")[0] == "null" and not w.rect.is_empty:
                        w.update()
                        fixed += 1
                except Exception:
                    continue
        if not fixed:
            return None
        doc.save(dst, garbage=1, encryption=pymupdf.PDF_ENCRYPT_NONE)
        return fixed
    finally:
        doc.close()


# ---------------------------------------------------------------------------------------- standard-14
_STD14 = {
    "Helvetica": ("helv", 32, 0, 718, 88), "Helvetica-Bold": ("hebo", 32, 0, 718, 140),
    "Helvetica-Oblique": ("heit", 32 | 64, -12, 718, 88), "Helvetica-BoldOblique": ("hebi", 32 | 64, -12, 718, 140),
    "Times-Roman": ("tiro", 32 | 2, 0, 662, 84), "Times-Bold": ("tibo", 32 | 2, 0, 676, 139),
    "Times-Italic": ("tiit", 32 | 2 | 64, -15.5, 653, 76), "Times-BoldItalic": ("tibi", 32 | 2 | 64, -15, 669, 121),
    "Courier": ("cour", 32 | 1, 0, 562, 51), "Courier-Bold": ("cobo", 32 | 1, 0, 562, 106),
    "Courier-Oblique": ("coit", 32 | 1 | 64, -12, 562, 51), "Courier-BoldOblique": ("cobi", 32 | 1 | 64, -12, 562, 106),
}
_ALIASES = {"Arial": None, "Times": "Times-Roman", "TimesNewRoman": None}

_STANDARD_ENC = {0x27: "\u2019", 0x60: "\u2018"}


def _code_to_unicode(encoding: str | None) -> dict[int, str]:
    table: dict[int, str] = {}
    if encoding in ("/WinAnsiEncoding", None, "/StandardEncoding"):
        for code in range(32, 256):
            if encoding != "/WinAnsiEncoding" and code > 126:
                continue
            try:
                table[code] = bytes([code]).decode("cp1252")
            except UnicodeDecodeError:
                continue
        if encoding != "/WinAnsiEncoding":
            table.update(_STANDARD_ENC)
    elif encoding == "/MacRomanEncoding":
        for code in range(32, 256):
            table[code] = bytes([code]).decode("mac_roman")
    return table


def _embed_standard14(pdf: Any, fonts: list[Any]) -> tuple[list[str], list[str]]:
    """Embed MuPDF's metric-compatible URW fonts for unembedded standard-14 Type1 fonts."""
    import pikepdf
    pymupdf = mupdf()
    embedded, skipped = [], []
    programs: dict[str, Any] = {}
    for font in fonts:
        try:
            if font.get("/Subtype") != pikepdf.Name.Type1 or font.get("/FontDescriptor") is not None:
                continue
            base = str(font.get("/BaseFont", ""))[1:]
            spec = _STD14.get(base)
            enc = font.get("/Encoding")
            enc_name = str(enc) if isinstance(enc, pikepdf.Name) else (None if enc is None else "dict")
            if spec is None or enc_name == "dict":
                skipped.append(base)
                continue
            code, flags, italic, cap, stemv = spec
            f = pymupdf.Font(code)
            table = _code_to_unicode(enc_name)
            widths = []
            for c in range(32, 256):
                u = table.get(c)
                widths.append(int(round(f.glyph_advance(ord(u)) * 1000)) if u and f.has_glyph(ord(u)) else 0)
            if base not in programs:
                ff = pikepdf.Stream(pdf, bytes(f.buffer))
                ff.Subtype = pikepdf.Name.Type1C
                programs[base] = ff
            bb = f.bbox
            desc = pikepdf.Dictionary(
                Type=pikepdf.Name.FontDescriptor, FontName=pikepdf.Name("/" + base), Flags=flags,
                FontBBox=pikepdf.Array([int(bb.x0 * 1000), int(bb.y0 * 1000), int(bb.x1 * 1000), int(bb.y1 * 1000)]),
                ItalicAngle=italic, Ascent=int(f.ascender * 1000), Descent=int(f.descender * 1000),
                CapHeight=cap, StemV=stemv, FontFile3=programs[base])
            font.FontDescriptor = pdf.make_indirect(desc)
            font.FirstChar = 32
            font.LastChar = 255
            font.Widths = pikepdf.Array(widths)
            if enc_name is None:
                font.Encoding = pikepdf.Name.StandardEncoding
            embedded.append(base)
        except Exception:
            try:
                skipped.append(str(font.get("/BaseFont", "?"))[1:])
            except Exception:
                pass
    return sorted(set(embedded)), sorted(set(skipped))


# ---------------------------------------------------------------------------------------- resources walk
def _resource_dicts(pdf: Any) -> list[Any]:
    """Every /Resources dictionary in the file (pages incl. inherited, forms, patterns, Type3 fonts)."""
    import pikepdf
    out, seen = [], set()

    def add(res: Any) -> None:
        if not isinstance(res, pikepdf.Dictionary):
            return
        key = res.objgen if res.is_indirect else id(res)
        if key in seen:
            return
        seen.add(key)
        out.append(res)

    for page in pdf.pages:
        try:
            add(page.resources)
        except Exception:
            add(page.obj.get("/Resources"))
    for obj in pdf.objects:
        try:
            if isinstance(obj, (pikepdf.Stream, pikepdf.Dictionary)) and "/Resources" in obj:
                add(obj.get("/Resources"))
        except Exception:
            continue
    return out


def _fonts_in(pdf: Any) -> list[Any]:
    import pikepdf
    fonts, seen = [], set()
    for res in _resource_dicts(pdf):
        fdict = res.get("/Font")
        if not isinstance(fdict, pikepdf.Dictionary):
            continue
        for _, f in _iter_dict_items(fdict):
            if not isinstance(f, pikepdf.Dictionary):
                continue
            key = f.objgen if f.is_indirect else id(f)
            if key not in seen:
                seen.add(key)
                fonts.append(f)
    return fonts


def _extgstates(pdf: Any) -> list[Any]:
    """Every ExtGState dictionary referenced from a resource dictionary (direct or indirect)."""
    import pikepdf
    out, seen = [], set()
    for res in _resource_dicts(pdf):
        gsd = res.get("/ExtGState")
        if not isinstance(gsd, pikepdf.Dictionary):
            continue
        for _, gs in _iter_dict_items(gsd):
            if not isinstance(gs, pikepdf.Dictionary):
                continue
            key = gs.objgen if gs.is_indirect else id(gs)
            if key not in seen:
                seen.add(key)
                out.append(gs)
    return out


def _gs_transparent(gs: Any) -> bool:
    import pikepdf
    sm = gs.get("/SMask")
    if sm is not None and sm != pikepdf.Name("/None"):
        return True
    if _num(gs.get("/CA", 1)) < 1 or _num(gs.get("/ca", 1)) < 1:
        return True
    bm = gs.get("/BM")
    if bm is None:
        return False
    if isinstance(bm, pikepdf.Array):
        return not all(str(x) in ("/Normal", "/Compatible") for x in bm)
    return str(bm) not in ("/Normal", "/Compatible")


def _font_embedded(font: Any) -> bool:
    import pikepdf
    sub = font.get("/Subtype")
    if sub == pikepdf.Name.Type3:
        return True
    target = font
    if sub == pikepdf.Name.Type0:
        desc = font.get("/DescendantFonts")
        if not isinstance(desc, pikepdf.Array) or len(desc) == 0:
            return False
        target = desc[0]
    fd = target.get("/FontDescriptor")
    if not isinstance(fd, pikepdf.Dictionary):
        return False
    return any(k in fd for k in ("/FontFile", "/FontFile2", "/FontFile3"))


# ---------------------------------------------------------------------------------------- converter
class _Converter:
    def __init__(self, pdf: Any, level: str, ctx: TaskContext):
        self.pdf = pdf
        self.level = level
        self.part = LEVELS[level][0]
        self.ctx = ctx
        self.notes: list[str] = []
        self.stats: dict[str, int] = {}

    def bump(self, key: str, n: int = 1) -> None:
        self.stats[key] = self.stats.get(key, 0) + n

    # --- actions -------------------------------------------------------------------
    def _action_ok(self, action: Any) -> bool:
        import pikepdf
        if not isinstance(action, pikepdf.Dictionary):
            return True
        s = action.get("/S")
        s = str(s)[1:] if s is not None else ""
        if s in _FORBIDDEN_ACTIONS[self.part]:
            return False
        if s == "Named":
            n = action.get("/N")
            return n is not None and str(n)[1:] in _ALLOWED_NAMED
        return True

    def _clean_action(self, holder: Any, key: str) -> None:
        """Remove a forbidden action (or forbidden links of its /Next chain) from holder[key]."""
        import pikepdf
        act = holder.get(key)
        if act is None or not isinstance(act, pikepdf.Dictionary):
            return
        if not self._action_ok(act):
            del holder[key]
            self.bump("actions_removed")
            return
        nxt = act.get("/Next")
        if isinstance(nxt, pikepdf.Dictionary):
            self._clean_action(act, "/Next")
        elif isinstance(nxt, pikepdf.Array):
            keep = [a for a in nxt if self._action_ok(a)]
            if len(keep) != len(nxt):
                self.bump("actions_removed", len(nxt) - len(keep))
                act.Next = pikepdf.Array(keep)

    def _drop_aa(self, obj: Any) -> None:
        if "/AA" in obj:
            del obj["/AA"]
            self.bump("additional_actions_removed")

    # --- catalog ---------------------------------------------------------------------
    def catalog(self) -> None:
        import pikepdf
        root = self.pdf.Root
        self._drop_aa(root)
        self._clean_action(root, "/OpenAction")
        names = root.get("/Names")
        if isinstance(names, pikepdf.Dictionary):
            for key in ("/JavaScript", "/AlternatePresentations"):
                if key in names:
                    del names[key]
                    self.bump("javascript_trees_removed" if key == "/JavaScript" else "alt_presentations_removed")
        for key in ("/Requirements", "/NeedsRendering"):
            if key in root:
                del root[key]
        if self.part == "1":
            for key in ("/OCProperties",):
                if key in root:
                    del root[key]
                    self.notes.append("Optional content (layers) removed - not allowed in PDF/A-1.")
        acro = root.get("/AcroForm")
        if isinstance(acro, pikepdf.Dictionary):
            if "/NeedAppearances" in acro:
                del acro["/NeedAppearances"]
            if "/XFA" in acro:
                del acro["/XFA"]
                self.notes.append("XFA form data removed (not allowed in PDF/A); the AcroForm fields remain.")
            stack = list(acro.get("/Fields", pikepdf.Array()))
            seen = 0
            while stack and seen < 50000:
                seen += 1
                f = stack.pop()
                if not isinstance(f, pikepdf.Dictionary):
                    continue
                self._drop_aa(f)
                self._clean_action(f, "/A")
                kids = f.get("/Kids")
                if isinstance(kids, pikepdf.Array):
                    stack.extend(kids)
        info = self.pdf.trailer.get("/Info")
        if isinstance(info, pikepdf.Dictionary) and "/Trapped" in info and                 str(info.get("/Trapped")) not in ("/True", "/False", "True", "False"):
            del info["/Trapped"]
        # outlines
        out = root.get("/Outlines")
        stack = []
        if isinstance(out, pikepdf.Dictionary) and isinstance(out.get("/First"), pikepdf.Dictionary):
            stack.append(out.First)
        seen = 0
        while stack and seen < 100000:
            seen += 1
            item = stack.pop()
            self._clean_action(item, "/A")
            for k in ("/First", "/Next"):
                v = item.get(k)
                if isinstance(v, pikepdf.Dictionary):
                    stack.append(v)

    # --- pages & annotations ------------------------------------------------------------
    def pages(self) -> None:
        import pikepdf
        allowed = _ALLOWED_ANNOTS[self.part]
        for pno, page in enumerate(self.pdf.pages):
            self.ctx.check()
            obj = page.obj
            self._drop_aa(obj)
            if self.part == "1" and "/PresSteps" in obj:
                del obj["/PresSteps"]
            annots = obj.get("/Annots")
            if not isinstance(annots, pikepdf.Array):
                continue
            keep = []
            removed_parents = set()
            for a in list(annots):
                if not isinstance(a, pikepdf.Dictionary):
                    continue
                sub = str(a.get("/Subtype", "/Unknown"))[1:]
                try:
                    flags = int(a.get("/F", 0))
                except Exception:
                    flags = 0
                drop_reason = None
                if sub not in allowed:
                    drop_reason = "forbidden_annotations_removed"
                elif sub == "FileAttachment" and self.part == "2" and not self._is_pdfa_filespec(a.get("/FS")):
                    drop_reason = "attachment_annotations_removed"
                elif sub not in ("Widget", "Popup") and flags & (F_HIDDEN | F_NOVIEW | F_INVISIBLE):
                    drop_reason = "hidden_annotations_removed"
                if drop_reason:
                    self.bump(drop_reason)
                    if a.is_indirect:
                        removed_parents.add(a.objgen)
                    continue
                keep.append(a)
            # drop popups whose parent was removed
            final = []
            for a in keep:
                parent = a.get("/Parent")
                if str(a.get("/Subtype", "")) == "/Popup" and isinstance(parent, pikepdf.Dictionary) \
                        and parent.is_indirect and parent.objgen in removed_parents:
                    continue
                final.append(a)
            for a in final:
                sub = str(a.get("/Subtype", ""))[1:]
                f = a.get("/F")
                try:
                    flags = int(f) if f is not None else 0
                except Exception:
                    flags = 0
                new_flags = (flags | F_PRINT) & ~(F_HIDDEN | F_INVISIBLE | F_NOVIEW | F_TOGGLENOVIEW)
                if new_flags != flags or f is None:
                    a.F = new_flags
                    self.bump("annotation_flags_fixed")
                self._drop_aa(a)
                self._clean_action(a, "/A")
                if self.part == "1" and "/CA" in a and _num(a.get("/CA")) != 1.0:
                    del a["/CA"]
                    self.bump("annotation_opacity_removed")
                ap = a.get("/AP")
                if isinstance(ap, pikepdf.Dictionary):
                    for k in ("/D", "/R"):
                        if k in ap:
                            del ap[k]
                            self.bump("ap_entries_trimmed")
            if len(final) != len(annots):
                obj.Annots = pikepdf.Array(final)

    def _is_pdfa_filespec(self, fs: Any) -> bool:
        data = self._filespec_data(fs)
        return data is not None and self._is_pdfa_bytes(data)

    @staticmethod
    def _filespec_data(fs: Any) -> bytes | None:
        import pikepdf
        try:
            ef = fs.get("/EF") if isinstance(fs, pikepdf.Dictionary) else None
            stream = None
            if isinstance(ef, pikepdf.Dictionary):
                stream = ef.get("/UF") or ef.get("/F")
            if isinstance(stream, pikepdf.Stream):
                return stream.read_bytes()
        except Exception:
            return None
        return None

    @staticmethod
    def _is_pdfa_bytes(data: bytes) -> bool:
        if not data.startswith(b"%PDF-"):
            return False
        import pikepdf
        try:
            with pikepdf.open(io.BytesIO(data)) as emb:
                meta = emb.open_metadata()
                part = meta.get("pdfaid:part")
                return bool(part)
        except Exception:
            return False

    # --- embedded files ------------------------------------------------------------------
    def embedded_files(self) -> None:
        import pikepdf
        root = self.pdf.Root
        names = root.get("/Names")
        ef_tree = names.get("/EmbeddedFiles") if isinstance(names, pikepdf.Dictionary) else None
        if ef_tree is None:
            return
        specs = self._name_tree_values(ef_tree)
        if self.part == "1":
            del names["/EmbeddedFiles"]
            self.bump("embedded_files_removed", len(specs))
            return
        if self.part == "2":
            keep_pairs = []
            for key, fs in self._name_tree_pairs(ef_tree):
                if self._is_pdfa_filespec(fs):
                    keep_pairs.append((key, fs))
                else:
                    self.bump("embedded_files_removed")
            if not keep_pairs:
                del names["/EmbeddedFiles"]
            else:
                arr = []
                for key, fs in sorted(keep_pairs, key=lambda kv: str(kv[0])):
                    arr.extend([key, fs])
                names.EmbeddedFiles = self.pdf.make_indirect(pikepdf.Dictionary(Names=pikepdf.Array(arr)))
            return
        # PDF/A-3: keep, add required keys
        af = root.get("/AF")
        af_list = list(af) if isinstance(af, pikepdf.Array) else []
        known = {x.objgen for x in af_list if isinstance(x, pikepdf.Dictionary) and x.is_indirect}
        # /AF must reference the file specifications, so they have to be indirect objects:
        # rebuild the name tree flat with indirect file specifications
        pairs = []
        for key, fs in self._name_tree_pairs(ef_tree):
            if isinstance(fs, pikepdf.Dictionary) and not fs.is_indirect:
                fs = self.pdf.make_indirect(pikepdf.Dictionary(fs))
            pairs.append((key, fs))
        flat = []
        for key, fs in sorted(pairs, key=lambda kv: str(kv[0])):
            flat.extend([key, fs])
        names.EmbeddedFiles = self.pdf.make_indirect(pikepdf.Dictionary(Names=pikepdf.Array(flat)))
        specs = [fs for _, fs in pairs]
        for fs in specs:
            if not isinstance(fs, pikepdf.Dictionary):
                continue
            if "/AFRelationship" not in fs:
                fs.AFRelationship = pikepdf.Name.Unspecified
            fname = fs.get("/UF") or fs.get("/F")
            if fname is not None:
                fs.F = fname
                fs.UF = fname
            ef = fs.get("/EF")
            if isinstance(ef, pikepdf.Dictionary):
                for k in ("/F", "/UF"):
                    st = ef.get(k)
                    if isinstance(st, pikepdf.Stream) and "/Subtype" not in st:
                        st.Subtype = pikepdf.Name("/application/octet-stream")
            if not fs.is_indirect:
                continue
            if fs.objgen not in known:
                af_list.append(fs)
                known.add(fs.objgen)
            self.bump("embedded_files_kept")
        if af_list:
            root.AF = pikepdf.Array(af_list)

    @staticmethod
    def _name_tree_pairs(node: Any, depth: int = 0) -> list[tuple[Any, Any]]:
        import pikepdf
        pairs = []
        if depth > 32 or not isinstance(node, pikepdf.Dictionary):
            return pairs
        arr = node.get("/Names")
        if isinstance(arr, pikepdf.Array):
            for i in range(0, len(arr) - 1, 2):
                pairs.append((arr[i], arr[i + 1]))
        kids = node.get("/Kids")
        if isinstance(kids, pikepdf.Array):
            for k in kids:
                pairs.extend(_Converter._name_tree_pairs(k, depth + 1))
        return pairs

    def _name_tree_values(self, node: Any) -> list[Any]:
        return [v for _, v in self._name_tree_pairs(node)]

    # --- streams / objects ------------------------------------------------------------------
    def objects(self) -> dict[str, int]:
        import pikepdf
        transparency = 0
        groups: list[Any] = []
        for obj in self.pdf.objects:
            if isinstance(obj, pikepdf.Stream):
                filters = _filters(obj)
                if any(f in ("/LZWDecode", "/LZW") for f in filters):
                    self._lzw_to_flate(obj, filters)
                sub = obj.get("/Subtype")
                if sub == pikepdf.Name.Image:
                    if obj.get("/Interpolate") is not None and bool(obj.get("/Interpolate")):
                        obj.Interpolate = False
                        self.bump("interpolation_disabled")
                    for k in ("/Alternates", "/OPI"):
                        if k in obj:
                            del obj[k]
                    if "/SMask" in obj or _num(obj.get("/SMaskInData", 0), 0) > 0:
                        transparency += 1
                elif sub == pikepdf.Name.Form:
                    for k in ("/PS", "/OPI"):
                        if k in obj:
                            del obj[k]
                    if obj.get("/Subtype2") is not None:
                        del obj["/Subtype2"]
                    g = obj.get("/Group")
                    if isinstance(g, pikepdf.Dictionary) and g.get("/S") == pikepdf.Name.Transparency:
                        groups.append(obj)
        for gs in _extgstates(self.pdf):   # ExtGStates are often *direct* dicts inside /Resources
            if "/TR" in gs:
                del gs["/TR"]
                self.bump("transfer_functions_removed")
            tr2 = gs.get("/TR2")
            if tr2 is not None and tr2 != pikepdf.Name.Default:
                gs.TR2 = pikepdf.Name.Default
                self.bump("transfer_functions_removed")
            if _gs_transparent(gs):
                transparency += 1
        for page in self.pdf.pages:  # pages may be direct-less in pdf.objects iteration order; ensure coverage
            g = page.obj.get("/Group")
            if isinstance(g, pikepdf.Dictionary) and g.get("/S") == pikepdf.Name.Transparency and \
                    all(page.obj.objgen != x.objgen for x in groups if x.is_indirect):
                groups.append(page.obj)
        if self.part == "1":
            if transparency == 0 and groups:
                for o in groups:
                    del o["/Group"]
                self.bump("transparency_groups_removed", len(groups))
                self.notes.append(f"Removed {plural(len(groups), 'transparency group')} (the document uses no "
                                  "actual transparency).")
        return {"transparency": transparency, "groups": len(groups)}

    def _lzw_to_flate(self, stream: Any, filters: list[str]) -> None:
        import pikepdf
        try:
            if all(f in _GENERALIZED_FILTERS for f in filters):
                data = stream.read_bytes()
                stream.write(zlib.compress(data, 9), filter=pikepdf.Name.FlateDecode)  # write() expects encoded data
                if "/DecodeParms" in stream:
                    del stream["/DecodeParms"]
            else:
                data = stream.read_bytes(decode_level=pikepdf.StreamDecodeLevel.generalized)
                rest = [f for f in filters if f not in _GENERALIZED_FILTERS]
                parms = stream.get("/DecodeParms")
                rest_parms = None
                if isinstance(parms, pikepdf.Array):
                    rest_parms = [p for f, p in zip(filters, parms) if f not in _GENERALIZED_FILTERS]
                flist = [pikepdf.Name(f) for f in rest]
                stream.write(data, filter=flist[0] if len(flist) == 1 else pikepdf.Array(flist),
                             decode_parms=(rest_parms[0] if rest_parms and len(rest_parms) == 1 else None))
            self.bump("lzw_converted")
        except Exception:
            self.bump("lzw_failed")

    # --- fonts ------------------------------------------------------------------------------
    def fonts(self) -> None:
        try:
            self.pdf.remove_unreferenced_resources()
        except Exception:
            pass
        fonts = [f for f in _fonts_in(self.pdf) if not _font_embedded(f)]
        if fonts:
            embedded, skipped = _embed_standard14(self.pdf, fonts)
            if embedded:
                self.notes.append(f"Embedded standard font{'s' if len(embedded) > 1 else ''} "
                                  f"{', '.join(embedded)} using metric-compatible URW substitutes.")
                self.bump("standard_fonts_embedded", len(embedded))

    # --- output intent + metadata ------------------------------------------------------------
    def output_intent(self) -> str:
        import pikepdf
        root = self.pdf.Root
        existing = root.get("/OutputIntents")
        if isinstance(existing, pikepdf.Array):
            for oi in existing:
                try:
                    if oi.get("/S") == pikepdf.Name.GTS_PDFA1 and isinstance(oi.get("/DestOutputProfile"), pikepdf.Stream):
                        prof = oi.DestOutputProfile
                        n = int(prof.get("/N", 0))
                        head = prof.read_bytes()[:20]
                        cs = head[16:20]
                        if (n, cs) in ((3, b"RGB "), (4, b"CMYK"), (1, b"GRAY")) and (self.part != "1" or head[8] < 4):
                            root.OutputIntents = pikepdf.Array([oi])
                            return {3: "RGB", 4: "CMYK", 1: "GRAY"}[n]
                except Exception:
                    continue
        icc = pikepdf.Stream(self.pdf, srgb_icc_profile())
        icc.N = 3
        oi = pikepdf.Dictionary(Type=pikepdf.Name.OutputIntent, S=pikepdf.Name.GTS_PDFA1,
                                OutputConditionIdentifier=pikepdf.String("sRGB IEC61966-2.1"),
                                RegistryName=pikepdf.String("http://www.color.org"),
                                Info=pikepdf.String("sRGB IEC61966-2.1"),
                                DestOutputProfile=self.pdf.make_indirect(icc))
        root.OutputIntents = pikepdf.Array([self.pdf.make_indirect(oi)])
        self.bump("output_intent_added")
        return "RGB"

    def metadata(self) -> None:
        import pikepdf
        part, conf, _ = LEVELS[self.level]
        pdf = self.pdf
        if "/Metadata" in pdf.Root:
            del pdf.Root["/Metadata"]
        info = pdf.trailer.get("/Info")
        if not isinstance(info, pikepdf.Dictionary):
            pdf.trailer.Info = pdf.make_indirect(pikepdf.Dictionary())
        now = _dt.datetime.now().astimezone().replace(microsecond=0)
        docinfo = pdf.docinfo
        # keep only the standard Info keys (custom keys have no XMP equivalent in PDF/A-1)
        for k in list(docinfo.keys()):
            if k not in ("/Title", "/Author", "/Subject", "/Keywords", "/Creator", "/Producer", "/CreationDate",
                         "/ModDate", "/Trapped"):
                del docinfo[k]
        docinfo.Producer = pikepdf.String("ZeroFigure (pikepdf/QPDF)")
        docinfo.ModDate = pikepdf.String(_pdf_date(now))
        if "/CreationDate" not in docinfo:
            docinfo.CreationDate = pikepdf.String(_pdf_date(now))
        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=True) as meta:
            meta.load_from_docinfo(docinfo, delete_missing=False, raise_failure=False)
            meta["pdfaid:part"] = part
            meta["pdfaid:conformance"] = conf
            meta["xmp:MetadataDate"] = now.isoformat()
        self.bump("xmp_written")


# ---------------------------------------------------------------------------------------- preflight
_CMYK_OP = re.compile(rb"(?:^|[\s\]])(?:[-+]?(?:\d+\.?\d*|\.\d+)\s+){4}[kK](?=[\s/\[<(%]|$)")
_RGB_OP = re.compile(rb"(?:^|[\s\]])(?:[-+]?(?:\d+\.?\d*|\.\d+)\s+){3}(?:rg|RG)(?=[\s/\[<(%]|$)")
_DEVICE_CS = re.compile(rb"/(DeviceCMYK|DeviceRGB|CMYK|RGB)\s+(?:cs|CS)\b|/CS\s*/(DeviceCMYK|CMYK|DeviceRGB|RGB)\b")


def _cs_device(cs: Any) -> set[str]:
    import pikepdf
    out: set[str] = set()
    if isinstance(cs, pikepdf.Name):
        s = str(cs)
        if s in ("/DeviceCMYK", "/DeviceRGB", "/DeviceGray"):
            out.add(s[7:])
    elif isinstance(cs, pikepdf.Array) and len(cs) > 0:
        fam = str(cs[0])
        if fam == "/Indexed" and len(cs) > 1:
            out |= _cs_device(cs[1])
        elif fam in ("/Separation", "/DeviceN") and len(cs) > 2:
            out |= _cs_device(cs[2])
    return out


def preflight(path: str | os.PathLike, level: str, ctx: TaskContext | None = None) -> list[dict]:
    """Independent checks on the written file. Returns [{rule, status, detail}]."""
    import pikepdf
    part = LEVELS[level][0]
    rows: list[dict] = []

    def row(rule: str, status: str, detail: str) -> None:
        rows.append({"rule": rule, "status": status, "detail": detail})

    with open(long_path(path), "rb") as fh:
        head = fh.read(32)
    want = LEVELS[level][2]
    with pikepdf.open(long_path(path)) as pdf:
        ver = pdf.pdf_version
        hdr_ok = re.match(rb"%PDF-\d\.\d(?:\r\n|\r|\n)%[\x80-\xff]{4}", head) is not None
        if part == "1":
            ok = ver <= "1.4"
        else:
            ok = ver <= "1.7"
        row("File header and version", PASS if ok and hdr_ok else FAIL,
            f"PDF {ver} (required ≤ {want}); binary comment {'present' if hdr_ok else 'missing'}")
        row("No encryption", PASS if not pdf.is_encrypted else FAIL,
            "Not encrypted" if not pdf.is_encrypted else "The file is encrypted")
        row("File identifier", PASS if "/ID" in pdf.trailer else FAIL,
            "Trailer /ID present" if "/ID" in pdf.trailer else "Trailer /ID missing")
        # object/xref streams (1b)
        if part == "1":
            with open(long_path(path), "rb") as fh:
                raw = fh.read()
            uses_objstm = b"/ObjStm" in raw or b"/XRef" in raw
            row("No object or cross-reference streams", FAIL if uses_objstm else PASS,
                "Compressed object/xref streams found (PDF 1.5 feature)" if uses_objstm else "Classic xref table")
            del raw

        # --- output intent ----------------------------------------------------------
        intents = pdf.Root.get("/OutputIntents")
        intent_cs = None
        pdfa_intents = [oi for oi in (intents if isinstance(intents, pikepdf.Array) else [])
                        if isinstance(oi, pikepdf.Dictionary) and oi.get("/S") == pikepdf.Name.GTS_PDFA1]
        if len(pdfa_intents) == 1 and isinstance(pdfa_intents[0].get("/DestOutputProfile"), pikepdf.Stream):
            prof = pdfa_intents[0].DestOutputProfile
            data = prof.read_bytes()
            n = int(prof.get("/N", 0))
            cs = data[16:20]
            major = data[8] if len(data) > 8 else 0
            good = (data[36:40] == b"acsp" and (n, cs) in ((3, b"RGB "), (4, b"CMYK"), (1, b"GRAY"))
                    and data[12:16] in (b"mntr", b"prtr") and (part != "1" or major < 4))
            intent_cs = {b"RGB ": "RGB", b"CMYK": "CMYK", b"GRAY": "Gray"}.get(cs)
            row("Output intent", PASS if good else FAIL,
                f"{pdfa_intents[0].get('/OutputConditionIdentifier', '')} ({intent_cs}, ICC v{major}, N={n})")
        else:
            row("Output intent", FAIL, f"{len(pdfa_intents)} PDF/A output intents with a profile (exactly 1 required)")

        # --- XMP -----------------------------------------------------------------------
        md = pdf.Root.get("/Metadata")
        if isinstance(md, pikepdf.Stream):
            filt = md.get("/Filter")
            meta = pdf.open_metadata()
            p, c = meta.get("pdfaid:part"), meta.get("pdfaid:conformance")
            ok = str(p) == part and str(c) == "B" and filt is None
            row("XMP metadata (pdfaid)", PASS if ok else FAIL,
                f"pdfaid:part={p}, conformance={c}" + (", stream is filtered" if filt is not None else ""))
            mism = []
            info = pdf.docinfo
            pairs = [("/Title", "dc:title"), ("/Subject", "dc:description"), ("/Keywords", "pdf:Keywords"),
                     ("/Creator", "xmp:CreatorTool"), ("/Producer", "pdf:Producer")]
            for ik, xk in pairs:
                iv = str(info.get(ik)) if ik in info else None
                xv = meta.get(xk)
                if iv is not None and (xv is None or str(xv) != iv):
                    mism.append(ik[1:])
            if "/Author" in info:
                xa = meta.get("dc:creator")
                xa_s = ", ".join(xa) if isinstance(xa, list) else (str(xa) if xa is not None else None)
                if xa_s is None or xa_s != str(info.get("/Author")):
                    mism.append("Author")
            for ik, xk in (("/CreationDate", "xmp:CreateDate"), ("/ModDate", "xmp:ModifyDate")):
                if ik in info:
                    try:
                        from pikepdf.models.metadata import decode_pdf_date
                        a = decode_pdf_date(str(info.get(ik)))
                        b = _dt.datetime.fromisoformat(str(meta.get(xk)))
                        if a.tzinfo is None or b.tzinfo is None:
                            same = a.replace(tzinfo=None) == b.replace(tzinfo=None)
                        else:
                            same = a == b
                        if not same:
                            mism.append(ik[1:])
                    except Exception:
                        mism.append(ik[1:])
            row("Info dictionary matches XMP", PASS if not mism else FAIL,
                "All entries consistent" if not mism else f"Mismatched: {', '.join(mism)}")
        else:
            row("XMP metadata (pdfaid)", FAIL, "No XMP metadata stream in the catalog")

        # --- catalog-level ----------------------------------------------------------------
        root = pdf.Root
        names = root.get("/Names")
        js_tree = isinstance(names, pikepdf.Dictionary) and "/JavaScript" in names
        ef_tree = names.get("/EmbeddedFiles") if isinstance(names, pikepdf.Dictionary) else None
        acro = root.get("/AcroForm")
        need_app = isinstance(acro, pikepdf.Dictionary) and bool(acro.get("/NeedAppearances", False))
        xfa = isinstance(acro, pikepdf.Dictionary) and "/XFA" in acro
        if part == "1":
            oc = "/OCProperties" in root
            row("No optional content (layers)", FAIL if oc else PASS, "Layers present" if oc else "None")

        # --- object scan ---------------------------------------------------------------------
        forbidden_actions = 0
        aa = 1 if "/AA" in root else 0
        lzw = external = jpx = ps = interp = alt = tr = 0
        transparency = 0
        device_images: dict[str, int] = {}
        embedded_streams = 0
        for obj in pdf.objects:
            if ctx is not None:
                ctx.check()
            if isinstance(obj, pikepdf.Stream):
                fl = _filters(obj)
                if any(f in ("/LZWDecode", "/LZW") for f in fl):
                    lzw += 1
                if any(k in obj for k in ("/F", "/FFilter", "/FDecodeParms")) and obj.get("/Type") != pikepdf.Name.EmbeddedFile:
                    if "/F" in obj and obj.get("/Type") is None and obj.get("/Subtype") is None:
                        external += 1
                sub = obj.get("/Subtype")
                if obj.get("/Type") == pikepdf.Name.EmbeddedFile:
                    embedded_streams += 1
                if sub == pikepdf.Name.Image:
                    if "/JPXDecode" in fl:
                        jpx += 1
                    if obj.get("/Interpolate") is not None and bool(obj.get("/Interpolate")):
                        interp += 1
                    if "/Alternates" in obj or "/OPI" in obj:
                        alt += 1
                    if "/SMask" in obj or _num(obj.get("/SMaskInData", 0), 0) > 0:
                        transparency += 1
                    if not obj.get("/ImageMask", False):
                        for d in _cs_device(obj.get("/ColorSpace")):
                            device_images[d] = device_images.get(d, 0) + 1
                elif sub == pikepdf.Name.PS:
                    ps += 1
                elif sub == pikepdf.Name.Form:
                    if "/PS" in obj:
                        ps += 1
                    g = obj.get("/Group")
                    if part == "1" and isinstance(g, pikepdf.Dictionary) and g.get("/S") == pikepdf.Name.Transparency:
                        transparency += 1
                if obj.get("/ShadingType") is not None:
                    for d in _cs_device(obj.get("/ColorSpace")):
                        device_images[d] = device_images.get(d, 0) + 1
            elif isinstance(obj, pikepdf.Dictionary):
                s = obj.get("/S")
                if s is not None and obj.get("/Type") in (None, pikepdf.Name.Action) and isinstance(s, pikepdf.Name):
                    name = str(s)[1:]
                    if name in _FORBIDDEN_ACTIONS[part] or (name == "Named" and str(obj.get("/N", ""))[1:] not in _ALLOWED_NAMED):
                        forbidden_actions += 1
                if obj.get("/Type") == pikepdf.Name.Page and "/AA" in obj:
                    aa += 1
                if obj.get("/Type") == pikepdf.Name.Page:
                    g = obj.get("/Group")
                    if part == "1" and isinstance(g, pikepdf.Dictionary) and g.get("/S") == pikepdf.Name.Transparency:
                        transparency += 1
        for gs in _extgstates(pdf):
            if "/TR" in gs or (gs.get("/TR2") is not None and gs.get("/TR2") != pikepdf.Name.Default):
                tr += 1
            if _gs_transparent(gs):
                transparency += 1
        if part == "1":
            transparency += sum(1 for _, _, a in _pages_annots(pdf) if _num(a.get("/CA", 1)) < 1)
        row("No JavaScript or forbidden actions", PASS if not (forbidden_actions or js_tree or aa) else FAIL,
            "None found" if not (forbidden_actions or js_tree or aa) else
            f"{forbidden_actions} forbidden actions, JavaScript tree: {'yes' if js_tree else 'no'}, "
            f"additional-action dictionaries: {aa}")

        # --- annotations -------------------------------------------------------------------
        bad_flags = no_ap = forbidden_annots = ap_extra = annot_aa = 0
        allowed = _ALLOWED_ANNOTS[part]
        total_annots = 0
        for _, _, a in _pages_annots(pdf):
            total_annots += 1
            sub = str(a.get("/Subtype", "/Unknown"))[1:]
            if sub not in allowed:
                forbidden_annots += 1
            f = a.get("/F")
            try:
                flags = int(f) if f is not None else None
            except Exception:
                flags = None
            if sub != "Popup" and (flags is None or not flags & F_PRINT):
                bad_flags += 1
            elif flags is not None and flags & (F_HIDDEN | F_INVISIBLE | F_NOVIEW | F_TOGGLENOVIEW):
                bad_flags += 1
            if "/AA" in a:
                annot_aa += 1
            rect = a.get("/Rect")
            try:
                has_area = rect is not None and abs(float(rect[2]) - float(rect[0])) > 0 and abs(
                    float(rect[3]) - float(rect[1])) > 0
            except Exception:
                has_area = True
            ap = a.get("/AP")
            if sub not in _NO_AP_NEEDED and has_area and part != "1" and not isinstance(ap, pikepdf.Dictionary):
                no_ap += 1
            if isinstance(ap, pikepdf.Dictionary) and any(k in ap for k in ("/D", "/R")):
                ap_extra += 1
        ann_ok = not (bad_flags or no_ap or forbidden_annots or ap_extra or annot_aa)
        row("Annotations", PASS if ann_ok else FAIL,
            f"{total_annots} annotations checked" if ann_ok else
            f"{bad_flags} without print flag/visible, {no_ap} without appearance, {forbidden_annots} forbidden "
            f"types, {ap_extra} with /D or /R appearances, {annot_aa} with additional actions")
        row("Interactive form", PASS if not (need_app or xfa) else FAIL,
            "No NeedAppearances / XFA" if not (need_app or xfa) else
            f"{'NeedAppearances is set; ' if need_app else ''}{'XFA present' if xfa else ''}")

        # --- embedded files --------------------------------------------------------------------
        n_ef = len(_Converter._name_tree_pairs(ef_tree)) if ef_tree is not None else 0
        if part == "1":
            row("Embedded files", PASS if not (n_ef or embedded_streams) else FAIL,
                "None" if not (n_ef or embedded_streams) else f"{n_ef or embedded_streams} embedded files present")
        elif part == "2":
            non_pdfa = 0
            for _, fs in (_Converter._name_tree_pairs(ef_tree) if ef_tree is not None else []):
                data = _Converter._filespec_data(fs)
                if data is None or not _Converter._is_pdfa_bytes(data):
                    non_pdfa += 1
            row("Embedded files", PASS if not non_pdfa else FAIL,
                f"{n_ef} embedded PDF/A files" if not non_pdfa else f"{non_pdfa} embedded files are not PDF/A")
        else:
            missing = 0
            for _, fs in (_Converter._name_tree_pairs(ef_tree) if ef_tree is not None else []):
                if not isinstance(fs, pikepdf.Dictionary) or "/AFRelationship" not in fs:
                    missing += 1
            row("Embedded files (associated files)", PASS if not missing else FAIL,
                f"{n_ef} embedded files with AFRelationship" if not missing else
                f"{missing} embedded files lack /AFRelationship")

        # --- streams / images -----------------------------------------------------------------
        row("No LZW compression", PASS if not lzw else FAIL, "None" if not lzw else f"{lzw} LZW streams")
        misc = []
        if external:
            misc.append(f"{external} external streams")
        if ps:
            misc.append(f"{ps} PostScript XObjects")
        if interp:
            misc.append(f"{interp} images with /Interpolate")
        if alt:
            misc.append(f"{alt} images with alternates/OPI")
        if tr:
            misc.append(f"{tr} transfer functions")
        row("Forbidden graphics features", PASS if not misc else FAIL, "None" if not misc else ", ".join(misc))
        if part == "1":
            row("JPEG 2000 images", PASS if not jpx else FAIL,
                "None" if not jpx else f"{jpx} JPEG 2000 images (not allowed in PDF/A-1)")
            row("Transparency", PASS if not transparency else FAIL,
                "No transparency" if not transparency else
                f"{transparency} uses of transparency (soft masks, opacity, blend modes or transparency groups) - "
                "PDF/A-1 forbids transparency; convert to PDF/A-2b instead")
        else:
            row("Transparency", INFO, "Transparency is allowed in this PDF/A part"
                if transparency else "No transparency")

        # --- fonts -------------------------------------------------------------------------------
        fonts = _fonts_in(pdf)
        unembedded = sorted({str(f.get("/BaseFont", "/unnamed"))[1:] for f in fonts if not _font_embedded(f)})
        row("Fonts embedded", PASS if not unembedded else FAIL,
            f"All {len(fonts)} fonts are embedded" if not unembedded else
            f"Not embedded: {', '.join(unembedded[:10])}{'…' if len(unembedded) > 10 else ''}. PDF/A requires every "
            "font to be embedded - re-create the PDF with embedded fonts (e.g. 'Save as PDF/A' in the authoring app).")

        # --- device colour vs output intent ---------------------------------------------------------
        content_cmyk = content_rgb = 0
        for page in pdf.pages:
            if ctx is not None:
                ctx.check()
            streams = []
            c = page.obj.get("/Contents")
            if isinstance(c, pikepdf.Stream):
                streams = [c]
            elif isinstance(c, pikepdf.Array):
                streams = [s for s in c if isinstance(s, pikepdf.Stream)]
            for s in streams:
                try:
                    data = s.read_bytes()
                except Exception:
                    continue
                content_cmyk += len(_CMYK_OP.findall(data))
                content_rgb += len(_RGB_OP.findall(data))
                for m in _DEVICE_CS.finditer(data):
                    nm = (m.group(1) or m.group(2) or b"").decode()
                    if "CMYK" in nm:
                        content_cmyk += 1
                    else:
                        content_rgb += 1
        for res in _resource_dicts(pdf):
            csd = res.get("/ColorSpace")
            if isinstance(csd, pikepdf.Dictionary):
                for _, cs in _iter_dict_items(csd):
                    for d in _cs_device(cs):
                        device_images[d] = device_images.get(d, 0) + 1
        cmyk_uses = content_cmyk + device_images.get("CMYK", 0)
        rgb_uses = content_rgb + device_images.get("RGB", 0)
        problems = []
        if intent_cs == "RGB" and cmyk_uses:
            problems.append(f"DeviceCMYK used {cmyk_uses}× with an RGB output intent")
        if intent_cs == "CMYK" and rgb_uses:
            problems.append(f"DeviceRGB used {rgb_uses}× with a CMYK output intent")
        if intent_cs == "Gray" and (rgb_uses or cmyk_uses):
            problems.append("Device RGB/CMYK colour used with a grayscale output intent")
        row("Device colour matches output intent", PASS if not problems else FAIL,
            "Consistent" if not problems else "; ".join(problems) +
            " - needs a matching output intent profile (not available offline)")
    return rows


# ---------------------------------------------------------------------------------------- veraPDF
_SAFE_ARG = re.compile(r"^[A-Za-z0-9_:\\/\-. ]+$")


def find_verapdf() -> str | None:
    """Explicit setting first, then standard install folders. Never the current directory, the drive root
    or another shared writable folder: a planted ``verapdf.bat`` next to a PDF must not run."""
    from zerofigure.security.executables import first_trusted, trusted_which
    env = os.environ.get("ZEROFIGURE_VERAPDF")
    if env and os.path.isabs(env) and os.path.isfile(env):
        return env
    bases = [os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA"),
             os.environ.get("USERPROFILE")]
    cands = []
    for base in filter(None, bases):
        for sub in ("veraPDF", "verapdf", os.path.join("Programs", "veraPDF")):
            for exe in ("verapdf.bat", "verapdf.cmd", "verapdf.exe", "verapdf"):
                cands.append(os.path.join(base, sub, exe))
    if sys.platform == "darwin":
        cands += ["/opt/homebrew/bin/verapdf", "/usr/local/bin/verapdf", "/Applications/veraPDF/verapdf"]
    return first_trusted(cands) or trusted_which("verapdf", "verapdf.bat", "verapdf.cmd")


def parse_verapdf_report(text: str) -> dict:
    """Parse veraPDF machine-readable (mrr/xml) output without an XML parser (no entity expansion)."""
    m = re.search(r"<validationReport\b[^>]*\bisCompliant=\"(true|false)\"", text)
    if not m:
        m = re.search(r"\bisCompliant=\"(true|false)\"", text)
    failed = re.search(r"<details\b[^>]*\bfailedRules=\"(\d+)\"", text)
    profile = re.search(r"\bprofileName=\"([^\"]+)\"", text)
    rules = []
    for tag in re.findall(r"<rule\b[^>]*>", text):
        attrs = dict(re.findall(r"(\w+)=\"([^\"]*)\"", tag))
        if attrs.get("status") == "failed" and attrs.get("clause"):
            rules.append(f"{attrs['clause']}-{attrs.get('testNumber', '?')}")
    return {"compliant": None if m is None else m.group(1) == "true",
            "failed_rules": int(failed.group(1)) if failed else None,
            "profile": profile.group(1) if profile else None,
            "failed": rules[:30]}


def run_verapdf(exe: str, pdf_path: str, level: str, ctx: TaskContext) -> dict:
    """Run veraPDF on a copy with a safe file name; list arguments, shell=False, timeout."""
    work = ctx.temp_file(".pdf")
    shutil.copyfile(long_path(pdf_path), str(work))
    if not _SAFE_ARG.match(str(work)):
        return {"ran": False, "error": "the temporary path contains characters that cannot be passed safely"}
    args = [exe, "--flavour", level, "--format", "mrr", str(work)]
    try:
        from zerofigure.security.executables import child_env
        proc = subprocess.run(args, shell=False, capture_output=True, timeout=VERAPDF_TIMEOUT, cwd=os.path.dirname(str(work)),
                              env=child_env(),
                              stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return {"ran": False, "error": f"veraPDF did not finish within {VERAPDF_TIMEOUT} s"}
    except OSError as exc:
        return {"ran": False, "error": f"veraPDF could not be started ({exc.strerror or exc})"}
    out = proc.stdout.decode("utf-8", "replace")
    parsed = parse_verapdf_report(out)
    if parsed["compliant"] is None:
        return {"ran": False, "error": f"veraPDF produced no usable report (exit code {proc.returncode})"}
    parsed["ran"] = True
    return parsed


# ---------------------------------------------------------------------------------------- task
def task_pdfa(params: dict, ctx: TaskContext) -> dict:
    src = validate_input_file(params.get("input"), kind="pdf")
    out_path = validate_output_path(params.get("output"), [str(src)])
    level = str(params.get("level") or "2b").strip().lower().replace("pdf/a-", "").replace("pdfa-", "")
    if level not in LEVELS:
        raise OperationError("PDF/A level must be 1b, 2b or 3b.", code="invalid_input")
    part, conf, version = LEVELS[level]
    password = get_password(params)
    import pikepdf

    result = OperationResult(op=OP, inputs=[str(src)], input_size=file_size(src))
    ensure_disk_space(out_path.parent, result.input_size * 3)
    require_unsigned(src, password, params, "PDF/A conversion")
    ctx.stage("Preparing", 0.02)

    # stage 1: appearance streams (MuPDF)
    work_src = src
    ap_tmp = str(ctx.temp_file(".pdf"))
    try:
        generated = _generate_appearances(src, password, ap_tmp, ctx)
    except OperationError:
        raise
    except Exception as exc:
        generated = None
        result.warnings.append(f"Appearance streams could not be generated ({short_exc(exc)}).")
    if generated:
        work_src = Path(ap_tmp)
    ctx.stage("Converting", 0.2)

    tmp = str(ctx.temp_file(".pdf"))
    try:
        pdf = pike_open(long_path(work_src), password if work_src == src else None)
    except pikepdf.PasswordError:
        raise OperationError(f"'{src.name}' is password protected. Enter its password to continue."
                             if not password else f"The password for '{src.name}' is incorrect.",
                             code="needs_password" if not password else "bad_password")
    except pikepdf.PdfError as exc:
        raise OperationError(f"'{src.name}' could not be parsed ({short_exc(exc)}).", code="damaged",
                             hint="Try Repair PDF first.")
    was_encrypted = bool(pdf.is_encrypted)
    try:
        conv = _Converter(pdf, level, ctx)
        conv.catalog()
        ctx.progress(0.3)
        conv.pages()
        ctx.progress(0.4)
        conv.embedded_files()
        conv.objects()
        ctx.progress(0.5)
        conv.fonts()
        intent = conv.output_intent()
        conv.metadata()
        ctx.stage("Saving", 0.6)
        pdf.save(tmp, force_version=version, encryption=False, fix_metadata_version=True,
                 object_stream_mode=(pikepdf.ObjectStreamMode.disable if part == "1"
                                     else pikepdf.ObjectStreamMode.preserve),
                 compress_streams=True)
    finally:
        pdf.close()
    if generated:
        conv.stats["appearances_generated"] = generated
    if was_encrypted:
        conv.notes.append("Encryption removed (PDF/A does not allow encryption).")

    ctx.stage("Pre-flight", 0.7)
    rows = preflight(tmp, level, ctx)
    fails = [r for r in rows if r["status"] == FAIL]

    validator = "internal"
    compliant: bool | None
    vera_exe = None if params.get("skip_validator") else find_verapdf()
    vinfo: dict[str, Any] = {}
    if vera_exe:
        ctx.stage("Validating with veraPDF", 0.8)
        vinfo = run_verapdf(vera_exe, tmp, level, ctx)
        if not vinfo.get("ran"):
            result.warnings.append(f"veraPDF was found but could not validate the file: {vinfo.get('error')}.")
    if vinfo.get("ran"):
        validator = "veraPDF"
        compliant = bool(vinfo["compliant"])
        if compliant:
            claims = f"Validated as PDF/A-{part}{conf.lower()} by veraPDF ({vinfo.get('profile') or 'validation profile'})."
        else:
            claims = (f"veraPDF reports that the file is NOT PDF/A-{part}{conf.lower()} compliant "
                      f"({vinfo.get('failed_rules')} failed rules).")
    else:
        compliant = None if not fails else False
        if not fails:
            claims = (f"Converted to PDF/A-{part}{conf.lower()} structure; internal pre-flight passed. "
                      "Not validated by an ISO conformance validator.")
        else:
            claims = (f"Converted towards PDF/A-{part}{conf.lower()}, but the internal pre-flight found "
                      f"{plural(len(fails), 'blocking problem')} ({'; '.join(r['rule'] for r in fails)}). "
                      "The file is NOT PDF/A compliant.")

    ctx.stage("Writing output", 0.95)
    with pikepdf.open(tmp) as chk:
        pages = len(chk.pages)
    of = commit_file(tmp, out_path, expected_pages=pages, label=f"PDF/A-{part}{conf.lower()}")
    result.outputs.append(of)
    result.output_size = of.size
    result.add_check("Output re-opened", PASS, f"{plural(pages, 'page')}, {human_size(of.size)}")
    result.add_check("Internal pre-flight", PASS if not fails else WARN,
                     f"{len(rows) - len(fails)} of {len(rows)} rules passed" +
                     (f"; failed: {', '.join(r['rule'] for r in fails)}" if fails else ""))
    if vinfo.get("ran"):
        result.add_check("veraPDF validation", PASS if compliant else WARN, claims)
    else:
        result.add_check("ISO validator", SKIP, "veraPDF not found - compliance not independently validated"
                         if not vera_exe else "veraPDF could not be run")
    result.warnings.extend(conv.notes)
    result.details = {"preflight": rows, "validator": validator, "compliant": compliant, "claims": claims,
                      "level": level, "changes": conv.stats, "output_intent": intent}
    if vinfo.get("ran"):
        result.details["verapdf"] = {k: vinfo.get(k) for k in ("profile", "failed_rules", "failed")}
    if compliant is True:
        result.status = SUCCESS
        result.message = f"Converted to PDF/A-{part}{conf.lower()} and validated by veraPDF."
    else:
        result.status = WARNING
        if compliant is None:
            result.message = (f"Converted to PDF/A-{part}{conf.lower()} structure; internal pre-flight passed "
                              "(not validated by an ISO validator).")
        else:
            result.message = (f"Converted, but the result is not PDF/A-{part}{conf.lower()} compliant: "
                              f"{plural(len(fails) if validator == 'internal' else (vinfo.get('failed_rules') or 0), 'problem')} "
                              "found. See the pre-flight report.")
    ctx.progress(1.0, "Done")
    return result.to_dict()
