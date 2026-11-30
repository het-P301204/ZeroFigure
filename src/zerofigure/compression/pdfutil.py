"""Small pikepdf helpers shared by the compression modules (filters, colour spaces, objects)."""
from __future__ import annotations

from typing import Any, Iterator

import pikepdf

# Filters QPDF can decode without loss of information ("generalized" plus RunLength).
GENERALIZED = {"/FlateDecode", "/Fl", "/LZWDecode", "/LZW", "/ASCIIHexDecode", "/AHx",
               "/ASCII85Decode", "/A85", "/RunLengthDecode", "/RL"}
# Image codecs we never decode in lossless processing.
IMAGE_CODECS = {"/DCTDecode", "/DCT", "/JPXDecode", "/JBIG2Decode", "/CCITTFaxDecode", "/CCF"}
DCT = {"/DCTDecode", "/DCT"}


def filters_of(obj: Any) -> list[str]:
    """The stream's /Filter as a list of names ('' entries for malformed values)."""
    f = obj.get("/Filter")
    if f is None:
        return []
    if isinstance(f, pikepdf.Array):
        return [str(x) if isinstance(x, pikepdf.Name) else "" for x in f]
    if isinstance(f, pikepdf.Name):
        return [str(f)]
    return [""]


def parms_of(obj: Any, n: int) -> list[Any]:
    """The stream's /DecodeParms aligned with its filters (None where absent)."""
    p = obj.get("/DecodeParms")
    if p is None:
        p = obj.get("/DP")
    if p is None:
        return [None] * n
    if isinstance(p, pikepdf.Array):
        out = [x for x in p]  # pikepdf maps PDF null to None
        out += [None] * (n - len(out))
        return out[:n]
    return [p] + [None] * (n - 1)


def as_filter_value(names: list[str]) -> Any:
    if not names:
        return None
    if len(names) == 1:
        return pikepdf.Name(names[0])
    return pikepdf.Array([pikepdf.Name(n) for n in names])


def as_parms_value(parms: list[Any]) -> Any:
    if not parms or all(p is None for p in parms):
        return None
    if len(parms) == 1:
        return parms[0]
    return pikepdf.Array(list(parms))


def resolve_colorspace(cs: Any, depth: int = 0) -> tuple[str, int | None, Any]:
    """Return ``(family, components, base)`` for an image colour space.

    family is e.g. 'DeviceRGB', 'ICCBased', 'Indexed', 'Separation', ... ; components is None
    when it cannot be determined safely.
    """
    if cs is None or depth > 6:
        return ("", None, None)
    if isinstance(cs, pikepdf.Name):
        name = str(cs)[1:]
        comps = {"DeviceGray": 1, "G": 1, "DeviceRGB": 3, "RGB": 3, "DeviceCMYK": 4, "CMYK": 4}.get(name)
        fam = {"G": "DeviceGray", "RGB": "DeviceRGB", "CMYK": "DeviceCMYK"}.get(name, name)
        return (fam, comps, None)
    if isinstance(cs, pikepdf.Array) and len(cs) >= 1 and isinstance(cs[0], pikepdf.Name):
        fam = str(cs[0])[1:]
        if fam == "ICCBased" and len(cs) >= 2:
            try:
                n = int(cs[1].get("/N"))
            except Exception:
                return (fam, None, None)
            return (fam, n if n in (1, 3, 4) else None, cs[1])
        if fam in ("CalRGB", "CalGray", "Lab"):
            return (fam, {"CalRGB": 3, "CalGray": 1, "Lab": 3}[fam], None)
        if fam in ("Indexed", "I"):
            return ("Indexed", 1, cs[1] if len(cs) > 1 else None)
        if fam == "Separation":
            return (fam, 1, None)
        if fam == "DeviceN" and len(cs) >= 2 and isinstance(cs[1], pikepdf.Array):
            return (fam, len(cs[1]), None)
        if fam in ("DeviceGray", "DeviceRGB", "DeviceCMYK", "Pattern") and len(cs) == 1:
            return resolve_colorspace(cs[0], depth + 1)
        return (fam, None, None)
    return ("", None, None)


def is_image(obj: Any) -> bool:
    try:
        return isinstance(obj, pikepdf.Stream) and obj.get("/Subtype") == pikepdf.Name.Image
    except Exception:
        return False


def int_or(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except Exception:
        return default


def iter_streams(pdf: pikepdf.Pdf) -> Iterator[pikepdf.Stream]:
    for obj in list(pdf.objects):
        if isinstance(obj, pikepdf.Stream):
            yield obj


def clear_warnings(pdf: pikepdf.Pdf) -> None:
    try:
        pdf.get_warnings()
    except Exception:
        pass


def take_warnings(pdf: pikepdf.Pdf) -> list[str]:
    try:
        return list(pdf.get_warnings())
    except Exception:
        return []


def canon(v: Any) -> str:
    """Canonical, hashable text form of a PDF value (indirect objects by reference)."""
    if isinstance(v, pikepdf.Object):
        if v.is_indirect:
            return "R%d_%d" % v.objgen
        try:
            return v.unparse().decode("latin-1")
        except Exception:
            return repr(v)
    return repr(v)


def stream_dict_key(obj: pikepdf.Stream, ignore: tuple[str, ...] = ("/Length",)) -> str:
    parts = []
    for k in sorted(obj.keys()):
        if k in ignore:
            continue
        parts.append(f"{k}={canon(obj.get(k))}")
    return "|".join(parts)
