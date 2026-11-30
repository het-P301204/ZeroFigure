"""Genuine redaction: search (terms / patterns), apply, scrub and verify.

Ops ``redact_scan`` and ``redact``.

How redaction works here
------------------------
1. Targets are collected: manual areas, search terms and built-in/custom patterns. Matching is
   done on MuPDF's character-level text extraction (``rawdict``), one text line at a time, so
   case sensitivity, whole-word matching and multi-word phrases are exact. For simple
   (case-insensitive, substring) terms MuPDF's own ``page.search_for`` is used as an additional
   source (it also finds hyphenated words split across lines).
2. ``Page.add_redact_annot`` + ``Page.apply_redactions`` remove the text (glyphs), blank or
   remove image pixels and remove vector graphics under the areas. A fill box is drawn.
3. Everything outside the content stream that can carry the same data is handled: overlapping
   annotations, links and form widgets are deleted; remaining annotation texts, form values,
   bookmark titles and document metadata are scrubbed; page thumbnails of redacted pages are
   deleted (they are a picture of the unredacted page); metadata is removed if requested.
4. The file is written with a full rewrite (``garbage=4, deflate=True, clean=True``, never
   incremental), so no previous revision with the original content remains in the file.
5. The output is re-opened and verified: (a) a re-scan finds none of the redacted strings/
   patterns, (b) no text characters remain inside redacted rectangles, (c) decompressed content
   streams (via pikepdf/QPDF) do not contain the redacted strings in literal or hex form, (d)
   images that overlapped redaction areas were changed or removed.

What cannot be guaranteed (reported as warnings, never silently):
* Text inside images (scanned pages) is invisible to search-based redaction.
* Text drawn with Type3 fonts or as vector outlines may not be recognised as text.
* Text in hidden optional-content layers is not found by search.
* Content-stream checks can only find strings stored in literal/hex form; glyph-ID encoded
  (CID) text is verified via text extraction only.

Coordinates: ``rect`` values exchanged with the UI are in *page display space* - PyMuPDF
points, origin top-left, with the page rotation applied (what you get by dividing rendered
pixmap coordinates by the zoom). For unrotated pages this equals PyMuPDF page coordinates.
Page numbers in ``matches``, ``areas``, ``scanned_pages`` and ``pages`` are 0-based.
"""
from __future__ import annotations

import ipaddress
import logging
import math
import re
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable

from zerofigure.encryption.passwords import redact_secrets
from zerofigure.security.paths import (AtomicOutput, ensure_disk_space, long_path, validate_input_file,
                                       validate_output_path)
from zerofigure.utils.pages import parse_page_ranges
from zerofigure.utils.pdfio import count_signatures, file_size, mupdf, open_pdf, open_pike
from zerofigure.workers.types import (FAIL, INFO, PASS, SKIP, SUCCESS, WARN, WARNING, Cancelled, Check,
                                      OperationError, OperationResult, OutputFile, TaskContext)

log = logging.getLogger("zerofigure.redact")

BUILTIN_PATTERNS = ("email", "phone", "ssn", "credit_card", "iban", "ip", "date")
MAX_TERMS = 500
MAX_TERM_LEN = 500
MAX_PATTERNS = 40
MAX_CUSTOM_LEN = 200
MAX_AREAS = 20000
MAX_MATCHES = 50000
PAGE_REGEX_BUDGET_S = 8.0     # per page, all patterns together (cooperative timeout)
REDACTED_PLACEHOLDER = "[REDACTED]"
COORDINATE_SPACE = "display"  # see module docstring

# ------------------------------------------------------------------------------------ patterns
_EMAIL = re.compile(r"(?<![\w.%+\-])[A-Za-z0-9._%+\-]{1,64}@(?:[A-Za-z0-9\-]{1,63}\.){1,8}[A-Za-z]{2,24}(?![\w\-])")
_PHONE = re.compile(r"(?<![\w+])(\+?)(\(?\d[\d \t().\-/]{5,24}\d)(?![\w])")
_SSN = re.compile(r"(?<![\w\-])(?!000|666|9\d\d)\d{3}([\- ])(?!00)\d{2}\1(?!0000)\d{4}(?![\w\-])")
_CARD = re.compile(r"(?<![\d\-])\d(?:[ \-]?\d){12,22}(?!\d)")
_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{2}\d{2}(?:[ ]?[A-Za-z0-9]){11,40}(?![A-Za-z0-9])")
_IPV4 = re.compile(r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?!\d|\.\d)")
_IPV6 = re.compile(r"(?<![\w:])[0-9A-Fa-f:]{2,39}(?![\w:])")
_MONTHS = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
           r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")
_DATE_NUM = re.compile(r"(?<![\d/.\-])(?:(\d{4})([\-/.])(\d{1,2})\2(\d{1,2})|(\d{1,2})([\-/.])(\d{1,2})\6(\d{4}|\d{2}))"
                       r"(?![\d/\-]|\.\d)")
_DATE_TXT = re.compile(
    rf"(?<!\w)(?:\d{{1,2}}(?:st|nd|rd|th)?\.?\s+(?:of\s+)?{_MONTHS}\.?,?\s+\d{{4}}|"
    rf"{_MONTHS}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}|"
    rf"{_MONTHS}\.?\s+\d{{4}})(?!\w)", re.IGNORECASE)


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _iban_ok(s: str) -> bool:
    s = s.replace(" ", "").upper()
    if not (15 <= len(s) <= 34) or not s[:2].isalpha() or not s[2:4].isdigit() or not s.isalnum():
        return False
    moved = s[4:] + s[:4]
    num = "".join(str(int(c, 36)) for c in moved)
    return int(num) % 97 == 1


def _date_ok(m: re.Match) -> bool:
    if m.group(1):  # Y-M-D
        mo, d = int(m.group(3)), int(m.group(4))
        return 1 <= mo <= 12 and 1 <= d <= 31
    a, b = int(m.group(5)), int(m.group(7))
    return (1 <= a <= 31 and 1 <= b <= 12) or (1 <= a <= 12 and 1 <= b <= 31)


def _trim_groups(text: str, start: int, sep_re: str, ok: Callable[[str], bool]) -> tuple[int, int] | None:
    """Find the longest prefix of separator-delimited groups that validates."""
    parts = [m for m in re.finditer(rf"[^{sep_re}]+", text)]
    for k in range(len(parts), 0, -1):
        end = parts[k - 1].end()
        if ok(text[:end]):
            return start, start + end
    return None


def _find_email(text: str):
    for m in _EMAIL.finditer(text):
        yield m.start(), m.end()


def _find_phone(text: str):
    for m in _PHONE.finditer(text):
        plus, body = m.group(1), m.group(2)
        s = plus + body
        digits = re.sub(r"\D", "", s)
        if not (7 <= len(digits) <= 15):
            continue
        if body.count("(") != body.count(")"):
            continue
        if re.search(r"[.\-/]{2,}|\(\s*\)", body):
            continue
        has_sep = bool(re.search(r"[ \t().\-/]", body))
        if not plus and not has_sep:
            continue  # a bare digit run is too ambiguous (use a custom pattern for those)
        if _DATE_NUM.fullmatch(body) or _IPV4.fullmatch(body):
            continue
        if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+(?:[.,]\d+)?", body):
            continue  # thousands-separated amount
        start = m.start(1) if plus else m.start(2)
        yield start, m.end(2)


def _find_ssn(text: str):
    for m in _SSN.finditer(text):
        yield m.start(), m.end()


def _card_ok(s: str) -> bool:
    d = re.sub(r"\D", "", s)
    return 13 <= len(d) <= 19 and len(set(d)) > 1 and _luhn_ok(d)


def _find_card(text: str):
    for m in _CARD.finditer(text):
        r = _trim_groups(m.group(0), m.start(), r" \-", _card_ok)
        if r:
            yield r


def _find_iban(text: str):
    for m in _IBAN.finditer(text):
        r = _trim_groups(m.group(0), m.start(), " ", _iban_ok)
        if r:
            yield r


def _find_ip(text: str):
    for m in _IPV4.finditer(text):
        yield m.start(), m.end()
    for m in _IPV6.finditer(text):
        s = m.group(0)
        if s.count(":") < 2 or not re.search(r"[0-9A-Fa-f]", s):
            continue
        try:
            ipaddress.IPv6Address(s)
        except ValueError:
            continue
        yield m.start(), m.end()


def _find_date(text: str):
    for m in _DATE_NUM.finditer(text):
        if _date_ok(m):
            yield m.start(), m.end()
    for m in _DATE_TXT.finditer(text):
        yield m.start(), m.end()


_BUILTIN_FINDERS: dict[str, Callable[[str], Any]] = {
    "email": _find_email, "phone": _find_phone, "ssn": _find_ssn, "credit_card": _find_card,
    "iban": _find_iban, "ip": _find_ip, "date": _find_date,
}


# ------------------------------------------------------------------------------- custom regexes
def _max_repeat(node_list, parser) -> list:
    """Collect (min,max,subpattern) of repeats in an sre parse tree (recursive)."""
    found = []
    for op, av in node_list:
        name = str(op)
        if name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
            lo, hi, sub = av
            found.append((lo, hi, sub))
            found.extend(_max_repeat(sub, parser))
        elif name == "SUBPATTERN":
            found.extend(_max_repeat(av[-1], parser))
        elif name == "BRANCH":
            for alt in av[1]:
                found.extend(_max_repeat(alt, parser))
        elif name in ("ASSERT", "ASSERT_NOT"):
            found.extend(_max_repeat(av[1], parser))
        elif name == "ATOMIC_GROUP":
            found.extend(_max_repeat(av, parser))
    return found


def _contains_repeat(node_list) -> bool:
    for op, av in node_list:
        name = str(op)
        if name in ("MAX_REPEAT", "MIN_REPEAT"):
            lo, hi, sub = av
            if hi is None or hi > 1 or str(hi) == "MAXREPEAT":
                return True
            if _contains_repeat(sub):
                return True
        elif name == "SUBPATTERN" and _contains_repeat(av[-1]):
            return True
        elif name == "BRANCH" and any(_contains_repeat(alt) for alt in av[1]):
            return True
    return False


def _has_overlapping_branch(node_list) -> bool:
    """True if a repeated group contains alternation (classic (a|aa)* blow-ups)."""
    for op, av in node_list:
        name = str(op)
        if name in ("MAX_REPEAT", "MIN_REPEAT"):
            lo, hi, sub = av
            unbounded = str(hi) == "MAXREPEAT" or (isinstance(hi, int) and hi > 50)
            if unbounded and any(str(o) == "BRANCH" or (str(o) == "SUBPATTERN" and any(
                    str(o2) == "BRANCH" for o2, _ in a[-1])) for o, a in sub):
                return True
            if _has_overlapping_branch(sub):
                return True
        elif name == "SUBPATTERN" and _has_overlapping_branch(av[-1]):
            return True
        elif name == "BRANCH" and any(_has_overlapping_branch(alt) for alt in av[1]):
            return True
    return False


def compile_custom_regex(src: str) -> re.Pattern:
    """Compile a user-supplied regular expression defensively.

    Rejects: overly long patterns, backreferences, nested unbounded quantifiers ((a+)+),
    repeated alternations ((a|aa)*), huge counted repeats, patterns matching empty text and
    patterns that show super-linear slow-down on adversarial probe strings.
    """
    if not isinstance(src, str) or not src.strip():
        raise OperationError("The custom pattern is empty.", code="bad_pattern")
    if len(src) > MAX_CUSTOM_LEN:
        raise OperationError(f"The custom pattern is too long (max {MAX_CUSTOM_LEN} characters).",
                             code="bad_pattern")
    if re.search(r"\\[1-9]|\(\?P=|\\g<", src):
        raise OperationError("Back-references are not supported in custom patterns.", code="bad_pattern")
    for m in re.finditer(r"\{(\d*),?(\d*)\}", src):
        for g in m.groups():
            if g and int(g) > 1000:
                raise OperationError("Counted repeats above 1000 are not supported.", code="bad_pattern")
    if len(re.findall(r"(?<!\\)[*+?}]", src)) > 30:
        raise OperationError("The custom pattern is too complex.", code="bad_pattern")
    try:
        rx = re.compile(src)
    except re.error as exc:
        raise OperationError(f"The custom pattern is not a valid regular expression ({exc.msg}).",
                             code="bad_pattern") from None
    try:
        from re import _parser as sre_parse  # type: ignore[attr-defined]
        tree = sre_parse.parse(src)
        for lo, hi, sub in _max_repeat(list(tree), sre_parse):
            unbounded = str(hi) == "MAXREPEAT" or (isinstance(hi, int) and hi > 50)
            if unbounded and _contains_repeat(list(sub)):
                raise OperationError("The custom pattern contains nested repetition (e.g. '(a+)+'), which "
                                     "can take exponential time. Please simplify it.", code="bad_pattern")
        if _has_overlapping_branch(list(tree)):
            raise OperationError("The custom pattern repeats an alternation (e.g. '(a|ab)*'), which can "
                                 "take exponential time. Please simplify it.", code="bad_pattern")
    except OperationError:
        raise
    except Exception:
        # Parser internals unavailable: fall back to a textual heuristic.
        if re.search(r"\([^()]*[+*][^()]*\)\s*[+*{]", src):
            raise OperationError("The custom pattern contains nested repetition.", code="bad_pattern")
    if rx.fullmatch("") is not None or rx.search("") is not None:
        raise OperationError("The custom pattern matches empty text.", code="bad_pattern")
    _probe_regex(rx)
    return rx


def _probe_regex(rx: re.Pattern) -> None:
    """Time the pattern on growing adversarial inputs; reject exponential behaviour."""
    samples = ("a", "1", " ", "aA1", ".", "-", "a@", "<a", "0.", "ab")
    for s in samples:
        for n in (8, 12, 16, 20):
            text = s * n + "!\u2603"
            t0 = time.perf_counter()
            rx.search(text)
            if time.perf_counter() - t0 > 0.02:
                raise OperationError("The custom pattern is too slow on some inputs (catastrophic "
                                     "backtracking). Please simplify it.", code="bad_pattern")


# ---------------------------------------------------------------------------------- matchers
@dataclass
class Matcher:
    kind: str                       # "term", a builtin pattern name, or "custom"
    finder: Callable[[str], Any]    # text -> iterable of (start, end)
    label: str = ""
    simple_term: str | None = None  # case-insensitive substring term (use search_for too)
    case_sensitive: bool = True
    term_text: str | None = None
    regex: re.Pattern | None = None
    boundary: bool = True           # matched text is delimited (whole word / self-delimiting pattern)


def _term_regex(text: str, case_sensitive: bool, whole_word: bool) -> re.Pattern:
    words = text.split()
    body = r"\s+".join(re.escape(w) for w in words)
    if whole_word:
        if re.match(r"\w", words[0][0]):
            body = r"(?<!\w)" + body
        if re.match(r"\w", words[-1][-1]):
            body = body + r"(?!\w)"
    return re.compile(body, 0 if case_sensitive else re.IGNORECASE)


def build_matchers(terms: Any, patterns: Any) -> list[Matcher]:
    matchers: list[Matcher] = []
    if terms is None:
        terms = []
    if patterns is None:
        patterns = []
    if not isinstance(terms, list) or not isinstance(patterns, list):
        raise OperationError("Search terms and patterns must be lists.", code="invalid_params")
    if len(terms) > MAX_TERMS:
        raise OperationError(f"Too many search terms (max {MAX_TERMS}).", code="invalid_params")
    if len(patterns) > MAX_PATTERNS:
        raise OperationError(f"Too many patterns (max {MAX_PATTERNS}).", code="invalid_params")
    for t in terms:
        if isinstance(t, str):
            t = {"text": t}
        if not isinstance(t, dict):
            raise OperationError("Invalid search term.", code="invalid_params")
        text = t.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        text = text.strip()
        if len(text) > MAX_TERM_LEN:
            raise OperationError(f"A search term is too long (max {MAX_TERM_LEN} characters).",
                                 code="invalid_params")
        cs = bool(t.get("case_sensitive", False))
        ww = bool(t.get("whole_word", False))
        rx = _term_regex(text, cs, ww)
        matchers.append(Matcher("term", lambda s, _rx=rx: ((m.start(), m.end()) for m in _rx.finditer(s)),
                                label=text, simple_term=text if (not cs and not ww) else None,
                                case_sensitive=cs, term_text=text, regex=rx, boundary=ww))
    seen: set[str] = set()
    for p in patterns:
        if not isinstance(p, str) or not p.strip():
            continue
        p = p.strip()
        if p in seen:
            continue
        seen.add(p)
        if p.startswith("custom:"):
            rx = compile_custom_regex(p[len("custom:"):])
            matchers.append(Matcher("custom", lambda s, _rx=rx: ((m.start(), m.end()) for m in _rx.finditer(s)
                                                                  if m.end() > m.start()),
                                    label="custom pattern", regex=rx))
        elif p in _BUILTIN_FINDERS:
            matchers.append(Matcher(p, _BUILTIN_FINDERS[p], label=p))
        else:
            raise OperationError(f"Unknown pattern '{p[:40]}'.", code="invalid_params")
    return matchers


# ------------------------------------------------------------------------------- text access
def _text_flags(pymupdf) -> int:
    flags = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP
    flags |= getattr(pymupdf, "TEXT_CID_FOR_UNKNOWN_UNICODE", 0)
    return flags  # ligatures are expanded (no TEXT_PRESERVE_LIGATURES)


@dataclass
class Line:
    text: str
    boxes: list  # per character (x0, y0, x1, y1)
    fonts: list = field(default_factory=list)
    sizes: list = field(default_factory=list)


def page_lines(page, pymupdf) -> list[Line]:
    raw = page.get_text("rawdict", flags=_text_flags(pymupdf))
    lines: list[Line] = []
    for block in raw.get("blocks", []):
        if block.get("type", 0) != 0:
            continue
        for ln in block.get("lines", []):
            chars, boxes, fonts, sizes = [], [], [], []
            for span in ln.get("spans", []):
                font = span.get("font", "")
                size = float(span.get("size", 0) or 0)
                for ch in span.get("chars", []):
                    c = ch.get("c", "")
                    if not c:
                        continue
                    chars.append(c[0] if len(c) == 1 else c)
                    boxes.append(tuple(ch["bbox"]))
                    fonts.append(font)
                    sizes.append(size)
            if chars:
                text = "".join(chars)
                if len(text) != len(boxes):  # multi-codepoint "chars": expand boxes
                    exp_boxes, exp_fonts, exp_sizes = [], [], []
                    for c, b, f, z in zip(chars, boxes, fonts, sizes):
                        exp_boxes.extend([b] * len(c))
                        exp_fonts.extend([f] * len(c))
                        exp_sizes.extend([z] * len(c))
                    boxes, fonts, sizes = exp_boxes, exp_fonts, exp_sizes
                lines.append(Line(text, boxes, fonts, sizes))
    return lines


def _span_rect(pymupdf, line: Line, start: int, end: int):
    # trim surrounding whitespace
    while start < end and line.text[start].isspace():
        start += 1
    while end > start and line.text[end - 1].isspace():
        end -= 1
    if start >= end:
        return None
    r = pymupdf.Rect(line.boxes[start])
    for b in line.boxes[start + 1:end]:
        r |= pymupdf.Rect(b)
    if r.is_empty or r.is_infinite:
        return None
    return r


@dataclass
class Match:
    page: int
    rect: Any        # pymupdf.Rect, unrotated page coordinates
    text: str
    kind: str
    boundary: bool = True


def find_matches(page, pno: int, matchers: list[Matcher], pymupdf, *, lines: list[Line] | None = None,
                 budget_s: float = PAGE_REGEX_BUDGET_S) -> list[Match]:
    """All matches of ``matchers`` on one page (unrotated coordinates)."""
    if not matchers:
        return []
    if lines is None:
        lines = page_lines(page, pymupdf)
    t0 = time.perf_counter()
    out: list[Match] = []
    for line in lines:
        for m in matchers:
            for start, end in m.finder(line.text):
                r = _span_rect(pymupdf, line, start, end)
                if r is not None:
                    out.append(Match(pno, r, line.text[start:end].strip(), m.kind, m.boundary))
            if time.perf_counter() - t0 > budget_s:
                raise OperationError(f"Pattern matching on page {pno + 1} took too long; simplify the "
                                     "custom pattern.", code="regex_timeout")
    # Supplementary source: MuPDF's own search (handles hyphenation across lines).
    for m in matchers:
        if not m.simple_term:
            continue
        try:
            hits = page.search_for(m.simple_term)
        except Exception:
            hits = []
        for h in hits:
            h = pymupdf.Rect(h)
            if h.is_empty:
                continue
            covered = any(x.kind == "term" and _overlap_frac(h, x.rect) > 0.5 for x in out)
            if not covered:
                out.append(Match(pno, h, m.simple_term, "term", False))
    return _dedupe(out)


def _overlap_frac(a, b) -> float:
    inter = a & b
    if inter.is_empty:
        return 0.0
    area = max(1e-6, abs(a.width * a.height))
    return abs(inter.width * inter.height) / area


def _dedupe(matches: list[Match]) -> list[Match]:
    out: list[Match] = []
    for m in matches:
        dup = False
        for o in out:
            if o.page == m.page and _overlap_frac(m.rect, o.rect) > 0.9 and _overlap_frac(o.rect, m.rect) > 0.9:
                dup = True
                break
        if not dup:
            out.append(m)
    return out


def _to_display(page, rect):
    r = rect * page.rotation_matrix
    r.normalize()
    return r


def _from_display(page, rect):
    r = rect * page.derotation_matrix
    r.normalize()
    return r


def _unrotated_page_rect(page):
    r = page.rect * page.derotation_matrix
    r.normalize()
    return r


def _page_has_visual_content(page) -> bool:
    try:
        if page.get_images(full=False):
            return True
    except Exception:
        pass
    try:
        return len(page.get_cdrawings()) > 0
    except Exception:
        return False


def _scanned(page) -> bool:
    try:
        txt = page.get_text("text").strip()
    except Exception:
        txt = ""
    return not txt and _page_has_visual_content(page)


def _image_heavy(page) -> bool:
    """Images cover a large part of the page (they may contain unsearchable text)."""
    try:
        area = abs(page.rect.width * page.rect.height) or 1.0
        cov = 0.0
        for info in page.get_image_info():
            bb = info.get("bbox")
            if bb:
                x0, y0, x1, y1 = bb
                cov += max(0.0, x1 - x0) * max(0.0, y1 - y0)
        return cov / area > 0.25
    except Exception:
        return False


# ------------------------------------------------------------------------------- param parsing
def _parse_color(value: Any) -> tuple[float, float, float]:
    if value is None or value == "":
        return (0.0, 0.0, 0.0)
    if isinstance(value, str) and re.fullmatch(r"#?[0-9A-Fa-f]{6}", value.strip()):
        h = value.strip().lstrip("#")
        return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]
    raise OperationError("The fill colour must look like #RRGGBB.", code="invalid_params")


def _parse_rect(value: Any, pymupdf):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise OperationError("A redaction area must be [x0, y0, x1, y1].", code="invalid_params")
    try:
        nums = [float(v) for v in value]
    except (TypeError, ValueError):
        raise OperationError("A redaction area contains a non-numeric value.", code="invalid_params") from None
    if not all(math.isfinite(v) and abs(v) < 1e6 for v in nums):
        raise OperationError("A redaction area contains an invalid number.", code="invalid_params")
    r = pymupdf.Rect(*nums)
    r.normalize()
    if r.width <= 0 or r.height <= 0:
        raise OperationError("A redaction area has zero width or height.", code="invalid_params")
    return r


def _parse_areas(areas: Any, doc, pymupdf) -> dict[int, list]:
    if areas is None:
        return {}
    if not isinstance(areas, list):
        raise OperationError("Redaction areas must be a list.", code="invalid_params")
    if len(areas) > MAX_AREAS:
        raise OperationError("Too many redaction areas.", code="invalid_params")
    out: dict[int, list] = {}
    for a in areas:
        if not isinstance(a, dict):
            raise OperationError("Invalid redaction area.", code="invalid_params")
        try:
            pno = int(a.get("page"))
        except (TypeError, ValueError):
            raise OperationError("A redaction area has no valid page number.", code="invalid_params") from None
        if pno < 0 or pno >= doc.page_count:
            raise OperationError(f"A redaction area refers to page {pno + 1}, but the document has "
                                 f"{doc.page_count} pages.", code="invalid_params")
        page = doc[pno]
        r = _from_display(page, _parse_rect(a.get("rect"), pymupdf))
        if (r & _unrotated_page_rect(page)).is_empty:
            raise OperationError(f"A redaction area on page {pno + 1} lies outside the page.",
                                 code="invalid_params")
        out.setdefault(pno, []).append(r)
    return out


def _pages_param(params: dict, n: int) -> list[int]:
    spec = params.get("pages", "")
    if spec is not None and not isinstance(spec, str):
        raise OperationError("The page selection must be text like '1-3, 5'.", code="invalid_params")
    return sorted(set(parse_page_ranges(spec or "", n)))


def _internal_error(op: str, exc: BaseException, *secret_values) -> OperationError:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    text = redact_secrets(text, *secret_values)[:200]
    log.error("Unexpected %s in %s: %s\n%s", type(exc).__name__, op, text,
              "".join(traceback.format_tb(exc.__traceback__, limit=12)))
    return OperationError(f"Redaction failed unexpectedly ({type(exc).__name__}).", code="internal")


# ======================================================================================= SCAN
def task_redact_scan(params: dict, ctx: TaskContext) -> dict:
    inp = validate_input_file(params.get("input"), kind="pdf")
    password = params.get("password") or None
    pymupdf = mupdf()
    result = OperationResult(op="redact_scan", inputs=[str(inp)], input_size=file_size(inp))
    matchers = build_matchers(params.get("terms"), params.get("patterns"))
    try:
        doc = open_pdf(inp, password)
        try:
            pages = _pages_param(params, doc.page_count)
            matches: list[dict] = []
            scanned: list[int] = []
            image_pages: list[int] = []
            counts: dict[str, int] = {}
            for i, pno in enumerate(pages):
                ctx.check()
                ctx.progress(i / max(1, len(pages)), "Searching" if matchers else "Analysing pages",
                             f"Page {pno + 1}")
                page = doc[pno]
                if _scanned(page):
                    scanned.append(pno)
                elif _image_heavy(page):
                    image_pages.append(pno)
                for m in find_matches(page, pno, matchers, pymupdf):
                    if len(matches) >= MAX_MATCHES:
                        break
                    r = _to_display(page, m.rect)
                    matches.append({"id": f"m{len(matches) + 1}", "page": pno,
                                    "rect": [round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)],
                                    "text": m.text[:300], "kind": m.kind})
                    counts[m.kind] = counts.get(m.kind, 0) + 1
            ctx.progress(1.0, "Done")
        finally:
            doc.close()
    except (OperationError, Cancelled, MemoryError):
        raise
    except Exception as exc:
        raise _internal_error("redact_scan", exc, password) from None

    result.details.update({"matches": matches, "scanned_pages": scanned, "image_pages": image_pages,
                           "counts": counts, "pages_searched": len(pages),
                           "coordinate_space": COORDINATE_SPACE, "truncated": len(matches) >= MAX_MATCHES})
    if scanned:
        result.warnings.append(
            f"{len(scanned)} page(s) have no extractable text (probably scanned). Search cannot find text "
            "inside images - redact those pages by area, or run OCR first.")
    if image_pages:
        result.warnings.append(f"{len(image_pages)} page(s) contain large images; text inside images "
                               "cannot be found by search.")
    if len(matches) >= MAX_MATCHES:
        result.warnings.append(f"Only the first {MAX_MATCHES} matches are listed.")
    result.status = WARNING if (scanned and matchers) else SUCCESS
    result.message = (f"{len(matches)} match(es) found on {len({m['page'] for m in matches})} page(s)."
                      if matchers else f"{len(pages)} page(s) analysed.")
    return result.to_dict()


# ===================================================================================== REDACT
def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _literal_regex(text: str, boundary: bool) -> re.Pattern:
    body = r"\s+".join(re.escape(w) for w in text.split())
    if boundary and text and _is_word_char(text[0]):
        body = r"(?<!\w)" + body
    if boundary and text and _is_word_char(text[-1]):
        body = body + r"(?!\w)"
    return re.compile(body)


_HEX = frozenset(b"0123456789abcdefABCDEF")
_WS = frozenset(b" \t\r\n\f")


def _hex_occurrence_ok(data: bytes, s: int, e: int, step: int, text: str, boundary: bool, enc: str) -> bool:
    """Validate a hex-needle hit: inside a <hex string>, char-aligned and (optionally) delimited."""
    lt = data.rfind(b"<", 0, s)
    if lt == -1 or data.rfind(b">", 0, s) > lt or data[lt + 1:lt + 2] == b"<":
        return False
    inner = bytes(b for b in data[lt + 1:s] if b not in _WS)
    if any(b not in _HEX for b in inner):
        return False  # not inside a hex string
    if len(inner) % step:
        return False  # misaligned (hit straddles two characters)
    if not boundary:
        return True
    if _is_word_char(text[0]) and len(inner) >= step:
        try:
            if _is_word_char(bytes.fromhex(inner[-step:].decode()).decode(enc)):
                return False
        except (ValueError, UnicodeDecodeError):
            pass
    if _is_word_char(text[-1]):
        nxt = data[e:e + step]
        if len(nxt) == step and all(b in _HEX for b in nxt):
            try:
                if _is_word_char(bytes.fromhex(nxt.decode()).decode(enc)):
                    return False
            except (ValueError, UnicodeDecodeError):
                pass
    return True


def _contains_needle(data: bytes, text: str, boundary: bool) -> bool:
    """Is ``text`` present in a decompressed stream as a literal, escaped-literal or hex string?"""
    try:
        lat = text.encode("latin-1")
    except UnicodeEncodeError:
        lat = None
    if lat is not None:
        escaped = lat.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
        for v in {lat, escaped}:
            pat = re.escape(v)
            if boundary and _is_word_char(text[0]):
                pat = rb"(?<![A-Za-z0-9_])" + pat
            if boundary and _is_word_char(text[-1]):
                pat = pat + rb"(?![A-Za-z0-9_])"
            if re.search(pat, data):
                return True
        hx = lat.hex().encode()
        for m in re.finditer(re.escape(hx), data, re.IGNORECASE):
            if _hex_occurrence_ok(data, m.start(), m.end(), 2, text, boundary, "latin-1"):
                return True
    u16 = text.encode("utf-16-be").hex().encode()
    for m in re.finditer(re.escape(u16), data, re.IGNORECASE):
        if _hex_occurrence_ok(data, m.start(), m.end(), 4, text, boundary, "utf-16-be"):
            return True
    return False


def _stream_bytes(obj) -> bytes | None:
    try:
        return bytes(obj.read_bytes())
    except Exception:
        return None


def _collect_page_streams(pdf, page_index: int, pikepdf, keys_out: set | None = None) -> tuple[list[tuple[str, bytes]], int]:
    """Decoded content streams of a page incl. form XObjects, patterns and annotation APs."""
    out: list[tuple[str, bytes]] = []
    undecodable = 0
    seen: set = set()
    page = pdf.pages[page_index]

    def add_stream(label: str, st) -> None:
        nonlocal undecodable
        key = st.objgen if st.is_indirect else id(st)
        if key in seen:
            return
        seen.add(key)
        data = _stream_bytes(st)
        if data is None:
            undecodable += 1
        else:
            out.append((label, data))

    def walk_resources(res, depth: int) -> None:
        if res is None or depth > 12 or not isinstance(res, pikepdf.Dictionary):
            return
        xobjs = res.get("/XObject")
        if isinstance(xobjs, pikepdf.Dictionary):
            for _, xo in xobjs.items():
                if isinstance(xo, pikepdf.Stream) and xo.get("/Subtype") == pikepdf.Name.Form:
                    key = xo.objgen if xo.is_indirect else id(xo)
                    if key in seen:
                        continue
                    add_stream("form XObject", xo)
                    walk_resources(xo.get("/Resources"), depth + 1)
        pats = res.get("/Pattern")
        if isinstance(pats, pikepdf.Dictionary):
            for _, pat in pats.items():
                if isinstance(pat, pikepdf.Stream):
                    add_stream("pattern", pat)
                    walk_resources(pat.get("/Resources"), depth + 1)

    contents = page.obj.get("/Contents")
    if isinstance(contents, pikepdf.Array):
        for c in contents:
            if isinstance(c, pikepdf.Stream):
                add_stream("page content", c)
    elif isinstance(contents, pikepdf.Stream):
        add_stream("page content", contents)
    try:
        walk_resources(page.resources, 0)
    except Exception:
        walk_resources(page.obj.get("/Resources"), 0)
    annots = page.obj.get("/Annots")
    if isinstance(annots, pikepdf.Array):
        for a in annots:
            if not isinstance(a, pikepdf.Dictionary):
                continue
            ap = a.get("/AP")
            if not isinstance(ap, pikepdf.Dictionary):
                continue
            for key in ("/N", "/R", "/D"):
                app = ap.get(key)
                streams = []
                if isinstance(app, pikepdf.Stream):
                    streams = [app]
                elif isinstance(app, pikepdf.Dictionary):
                    streams = [v for _, v in app.items() if isinstance(v, pikepdf.Stream)]
                for st in streams:
                    add_stream("annotation appearance", st)
                    walk_resources(st.get("/Resources"), 1)
    if keys_out is not None:
        keys_out.update(k for k in seen if isinstance(k, tuple))
        if isinstance(annots, pikepdf.Array):
            keys_out.update(a.objgen for a in annots if isinstance(a, pikepdf.Dictionary) and a.is_indirect)
        keys_out.add(page.obj.objgen)
    return out, undecodable


def _walk_strings(obj, pikepdf, depth: int = 0):
    if depth > 6:
        return
    if isinstance(obj, pikepdf.String):
        try:
            yield str(obj)
        except Exception:
            return
    elif isinstance(obj, pikepdf.Dictionary):
        for _, v in obj.items():
            if isinstance(v, (pikepdf.String, pikepdf.Array)) or (
                    isinstance(v, pikepdf.Dictionary) and not v.is_indirect):
                yield from _walk_strings(v, pikepdf, depth + 1)
    elif isinstance(obj, pikepdf.Array):
        for v in obj:
            if isinstance(v, (pikepdf.String, pikepdf.Array)) or (
                    isinstance(v, pikepdf.Dictionary) and not v.is_indirect):
                yield from _walk_strings(v, pikepdf, depth + 1)


@dataclass
class _ImageRecord:
    page: int
    rect: Any
    digest: bytes
    bbox: Any
    xref: int


def _images_under(page, pno: int, rects: list, pymupdf) -> list[_ImageRecord]:
    recs: list[_ImageRecord] = []
    try:
        infos = page.get_image_info(hashes=True, xrefs=True)
    except Exception:
        return recs
    for info in infos:
        bbox = pymupdf.Rect(info.get("bbox"))
        if bbox.is_empty:
            continue
        w = max(1, int(info.get("width") or 1))
        h = max(1, int(info.get("height") or 1))
        px_w, px_h = bbox.width / w, bbox.height / h
        for r in rects:
            inter = bbox & r
            if inter.is_empty:
                continue
            # only count overlaps that cover at least ~2 image pixels in each direction
            if inter.width >= 2 * px_w and inter.height >= 2 * px_h:
                recs.append(_ImageRecord(pno, pymupdf.Rect(r), info.get("digest") or b"", bbox,
                                         int(info.get("xref") or 0)))
    return recs


def _right_neighbours(page, rects: list, pymupdf) -> list[tuple[str, tuple, float]]:
    """Characters just after (right of) a redaction rect on the same line, before redaction.

    MuPDF's text filter can move the text that follows a removed glyph run back by up to one glyph
    advance; such shifted neighbours must not be mistaken for unredacted characters.
    """
    out: list[tuple[str, tuple, float]] = []
    for line in page_lines(page, pymupdf):
        for c, b, z in zip(line.text, line.boxes, line.sizes):
            if c.isspace():
                continue
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            em = max(z, 1.0)
            for r in rects:
                if r.y0 <= cy <= r.y1 and r.x1 - 0.01 <= b[0] <= r.x1 + 2.5 * em and not (r.x0 <= cx <= r.x1):
                    out.append((c, tuple(b), em))
                    break
    return out


def _is_shifted_neighbour(c: str, b: tuple, size: float, neighbours: list) -> bool:
    em = max(size, 1.0)
    cy = (b[1] + b[3]) / 2
    for nc, nb, nem in neighbours:
        if nc != c:
            continue
        if abs((nb[1] + nb[3]) / 2 - cy) > 1.0:
            continue
        shift = nb[0] - b[0]
        if 0.0 < shift <= 1.25 * max(em, nem):
            return True
    return False


def _contrast(fill: tuple[float, float, float]) -> tuple[float, float, float]:
    lum = 0.299 * fill[0] + 0.587 * fill[1] + 0.114 * fill[2]
    return (1.0, 1.0, 1.0) if lum < 0.5 else (0.0, 0.0, 0.0)


class _Scrubber:
    """Replace occurrences of redacted data in auxiliary strings (annotations, metadata ...)."""

    def __init__(self, matchers: list[Matcher], literal: set[str]):
        self.matchers = matchers
        self.literal = sorted({s for s in literal if len(s) >= 2}, key=len, reverse=True)

    def __call__(self, text: str) -> tuple[str, bool]:
        if not text:
            return text, False
        spans: list[tuple[int, int]] = []
        for m in self.matchers:
            try:
                spans.extend(m.finder(text))
            except Exception:
                continue
        low = text
        for lit in self.literal:
            start = low.find(lit)
            while start != -1:
                spans.append((start, start + len(lit)))
                start = low.find(lit, start + len(lit))
        if not spans:
            return text, False
        spans.sort()
        merged: list[list[int]] = []
        for s, e in spans:
            if merged and s <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        out, pos = [], 0
        for s, e in merged:
            out.append(text[pos:s])
            out.append(REDACTED_PLACEHOLDER)
            pos = e
        out.append(text[pos:])
        return "".join(out), True


_SCRUB_KEYS = frozenset(("Title", "Contents", "T", "TU", "TM", "V", "DV", "Subj", "Author", "Subject",
                         "Keywords", "Creator", "Producer", "RC", "Desc", "Name", "URI",
                         # accessibility text, scripts and file names also carry document text
                         "Alt", "ActualText", "E", "JS", "F", "UF", "CA", "RC", "AC"))


def _decoded_texts(data: bytes) -> list[str]:
    texts = [data.decode("utf-8", "ignore"), data.decode("latin-1")]
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        texts.append(data.decode("utf-16", "ignore"))
    return texts


def _bytes_hit(data: bytes, scrub: "_Scrubber", pymupdf) -> bool | None:
    """Does a file/stream contain redacted data? ``None`` when it cannot be read reliably
    (binary or compressed formats whose text is not stored as plain characters)."""
    if not data:
        return False
    if any(scrub(t)[1] for t in _decoded_texts(data[:32 * 1024 * 1024])):
        return True
    if data[:4] == b"%PDF":
        try:
            with pymupdf.open(stream=data, filetype="pdf") as d:
                return scrub("\n".join(p.get_text() for p in d))[1]
        except Exception:
            return None
    if data[:2] == b"PK":   # docx/xlsx/pptx/odt and other zip containers
        import io
        import zipfile
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                budget = 64 * 1024 * 1024
                for info in z.infolist():
                    if info.file_size > budget:
                        return None
                    budget -= info.file_size
                    raw = z.read(info)
                    plain = re.sub(rb"<[^>]{0,400}>", b"", raw)   # XML runs: tags removed
                    if any(scrub(t)[1] for t in _decoded_texts(raw) + _decoded_texts(plain)):
                        return True
        except Exception:
            return None
        return None          # words may be split across XML runs: absence cannot be proven
    if b"\x00" in data[:4096]:
        return None          # binary
    return False


_ESC = {"n": b"\n", "r": b"\r", "t": b"\t", "b": b"\b", "f": b"\f", "(": b"(", ")": b")", "\\": b"\\"}


def _pdf_literal_bytes(raw: str) -> bytes:
    out = bytearray()
    i = 0
    while i < len(raw):
        c = raw[i]
        if c == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            if nxt in _ESC:
                out += _ESC[nxt]
                i += 2
                continue
            m = re.match(r"[0-7]{1,3}", raw[i + 1:i + 4])
            if m:
                out.append(int(m.group(0), 8) & 0xFF)
                i += 1 + len(m.group(0))
                continue
            if nxt in "\r\n":   # line continuation
                i += 2
                continue
            i += 1
            continue
        out += c.encode("latin-1", "replace")
        i += 1
    return bytes(out)


def _pdf_bytes_text(b: bytes) -> str:
    if b[:2] == b"\xfe\xff":
        return b[2:].decode("utf-16-be", "ignore")
    if b[:3] == b"\xef\xbb\xbf":
        return b[3:].decode("utf-8", "ignore")
    return b.decode("latin-1")


def _hex_text(s: str) -> str:
    return "<FEFF" + s.encode("utf-16-be").hex().upper() + ">"


def rewrite_object_strings(src: str, scrub: "_Scrubber") -> tuple[str, bool]:
    """Scrub every literal and hex string in a PDF object's source text, at any nesting depth
    (inline action dictionaries, name-tree arrays, structure elements ...)."""
    out: list[str] = []
    i, n, changed = 0, len(src), False
    while i < n:
        c = src[i]
        if c == "(":
            j, depth, buf = i + 1, 1, []
            while j < n:
                ch = src[j]
                if ch == "\\" and j + 1 < n:
                    buf.append(src[j:j + 2])
                    j += 2
                    continue
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        break
                buf.append(ch)
                j += 1
            text = _pdf_bytes_text(_pdf_literal_bytes("".join(buf)))
            new, hit = scrub(text)
            out.append(_hex_text(new) if hit else src[i:j + 1])
            changed |= hit
            i = j + 1
        elif c == "<" and i + 1 < n and src[i + 1] == "<":
            out.append("<<")
            i += 2
        elif c == "<":
            j = src.find(">", i)
            if j < 0:
                out.append(src[i:])
                break
            hx = re.sub(r"\s", "", src[i + 1:j])
            try:
                text = _pdf_bytes_text(bytes.fromhex(hx + ("0" if len(hx) % 2 else "")))
                new, hit = scrub(text)
            except ValueError:
                new, hit = "", False
            out.append(_hex_text(new) if hit else src[i:j + 1])
            changed |= hit
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out), changed


_REF_RX = re.compile(r"/(JS|Metadata)\s+(\d+)\s+(\d+)\s+R")


def _scrub_hidden(doc, scrub: "_Scrubber", remove_metadata: bool, pymupdf,
                  pages: list[int] | None = None) -> tuple[dict, int]:
    """Attachments, every string object, per-object XMP and script streams that contain redacted data.
    Pages the user did not select (and their annotations) are left untouched.

    Returns (stats, number of attachments that could not be checked)."""
    stats = {"attachments": 0, "metadata_streams": 0, "scripts": 0, "strings": 0}
    unverifiable = 0
    keep: set[int] = set()
    if pages is not None:
        sel = set(pages)
        for pno in range(doc.page_count):
            if pno in sel:
                continue
            pg = doc[pno]
            keep.add(pg.xref)
            keep.update(a.xref for a in (pg.annots() or []))
            keep.update(w.xref for w in (pg.widgets() or []))
    if scrub.matchers or scrub.literal:
        for xref in range(1, doc.xref_length()):
            if xref in keep:
                continue
            try:
                if doc.xref_is_stream(xref):
                    continue
                src = doc.xref_object(xref, compressed=False)
                new, hit = rewrite_object_strings(src, scrub)
                if hit:
                    doc.update_object(xref, new)
                    stats["strings"] += 1
            except Exception:
                continue
    # named attachments
    try:
        names = list(doc.embfile_names())
    except Exception:
        names = []
    for name in names:
        try:
            info = doc.embfile_info(name) or {}
            label = " ".join(str(info.get(k) or "") for k in ("filename", "ufilename", "desc"))
            hit = scrub(name)[1] or scrub(label)[1] or _bytes_hit(doc.embfile_get(name), scrub, pymupdf)
        except Exception:
            hit = None
        if hit:
            doc.embfile_del(name)
            stats["attachments"] += 1
        elif hit is None:
            unverifiable += 1
    for xref in range(1, doc.xref_length()):
        try:
            src = doc.xref_object(xref, compressed=False)
        except Exception:
            continue
        try:
            # every /Metadata (pages, images, fonts ...) and /JS reference, also inside inline dictionaries
            for m in _REF_RX.finditer(src):
                kind, target = m.group(1), int(m.group(2))
                data = doc.xref_stream(target) or b""
                if kind == "Metadata" and (remove_metadata or _bytes_hit(data, scrub, pymupdf)):
                    if doc.xref_get_key(xref, "Metadata") == ("xref", f"{target} {m.group(3)} R"):
                        doc.xref_set_key(xref, "Metadata", "null")
                    else:
                        doc.update_stream(target, b"")
                    stats["metadata_streams"] += 1
                elif kind == "JS" and _bytes_hit(data, scrub, pymupdf):
                    doc.update_stream(target, b"")
                    stats["scripts"] += 1
            if doc.xref_is_stream(xref) and doc.xref_get_key(xref, "Type")[1] == "/EmbeddedFile":
                hit = _bytes_hit(doc.xref_stream(xref) or b"", scrub, pymupdf)
                if hit:   # attachment of a FileAttachment annotation
                    doc.update_stream(xref, b"")
                    stats["attachments"] += 1
        except Exception:
            continue
    return {k: v for k, v in stats.items() if v}, unverifiable


def task_redact(params: dict, ctx: TaskContext) -> dict:
    op = "redact"
    inp = validate_input_file(params.get("input"), kind="pdf")
    out = validate_output_path(params.get("output"), [str(inp)])
    password = params.get("password") or None
    pymupdf = mupdf()
    import pikepdf

    images_mode = params.get("images", "blank_area") or "blank_area"
    if images_mode not in ("remove", "blank_area", "none"):
        raise OperationError("Image handling must be 'remove', 'blank_area' or 'none'.", code="invalid_params")
    graphics = bool(params.get("graphics", True))
    fill = _parse_color(params.get("fill", "#000000"))
    label = params.get("label") or None
    if label is not None:
        if not isinstance(label, str):
            raise OperationError("The redaction label must be text.", code="invalid_params")
        label = re.sub(r"[\x00-\x1f]", " ", label).strip()[:80] or None
    remove_metadata = bool(params.get("remove_metadata", True))
    matchers = build_matchers(params.get("terms"), params.get("patterns"))

    result = OperationResult(op=op, inputs=[str(inp)], input_size=file_size(inp))
    img_const = {"remove": pymupdf.PDF_REDACT_IMAGE_REMOVE, "blank_area": pymupdf.PDF_REDACT_IMAGE_PIXELS,
                 "none": pymupdf.PDF_REDACT_IMAGE_NONE}[images_mode]
    gfx_const = (pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED if graphics
                 else pymupdf.PDF_REDACT_LINE_ART_NONE)
    try:
        sigs = count_signatures(inp, password)
        if sigs > 0 and not params.get("allow_signature_invalidation"):
            raise OperationError(
                "This PDF is digitally signed. Redaction rewrites the file and invalidates the "
                f"{sigs} existing signature(s). Enable 'allow signature invalidation' to continue.",
                code="signed_document")
        doc = open_pdf(inp, password)
        try:
            # NB: never read doc.needs_pass/is_encrypted after authentication (PyMuPDF 2.2 then
            # returns empty pages) - ask QPDF instead.
            encrypted_input = _pike_encrypted(inp, password)
            n = doc.page_count
            pages = _pages_param(params, n)
            areas = _parse_areas(params.get("areas"), doc, pymupdf)

            # ---- 1. collect targets -----------------------------------------------------
            ctx.stage("Finding content to redact", 0.0)
            targets: dict[int, list] = {p: list(rs) for p, rs in areas.items()}
            found_texts: dict[str, bool] = {}   # matched text -> needs word boundaries
            match_count = 0
            scanned_sel: list[int] = []
            for i, pno in enumerate(pages):
                ctx.check()
                ctx.progress(0.3 * i / max(1, len(pages)), None, f"Page {pno + 1}")
                page = doc[pno]
                if matchers:
                    if _scanned(page):
                        scanned_sel.append(pno)
                    for m in find_matches(page, pno, matchers, pymupdf):
                        targets.setdefault(pno, []).append(m.rect)
                        found_texts[m.text] = found_texts.get(m.text, True) and m.boundary
                        match_count += 1
            area_count = sum(len(v) for v in areas.values())
            if not targets and not matchers:
                raise OperationError("No areas, search terms or patterns were given, so nothing was redacted.",
                                     code="nothing_to_redact")
            term_literals = {m.term_text for m in matchers if m.term_text}
            scrub = _Scrubber(matchers, set(found_texts) | term_literals)

            # ---- 2. pre-redaction facts for verification --------------------------------
            image_recs: list[_ImageRecord] = []
            type3_pages: list[int] = []
            xref_pages: dict[int, set[int]] = {}
            for pno in range(n):
                try:
                    for img in doc[pno].get_images(full=True):
                        xref_pages.setdefault(int(img[0]), set()).add(pno)
                except Exception:
                    pass
            neighbours: dict[int, list] = {}
            for pno, rects in targets.items():
                page = doc[pno]
                neighbours[pno] = _right_neighbours(page, rects, pymupdf)
                image_recs.extend(_images_under(page, pno, rects, pymupdf))
                try:
                    if any(f[2] == "Type3" for f in page.get_fonts(full=True)):
                        type3_pages.append(pno)
                except Exception:
                    pass
            hidden_layers = _has_hidden_layers(doc)

            # ---- 3. apply ---------------------------------------------------------------
            ctx.stage("Applying redactions", 0.3)
            red_pages = sorted(targets)
            removed_annots = removed_links = removed_widgets = 0
            txt_color = _contrast(fill)
            for i, pno in enumerate(red_pages):
                ctx.check()
                ctx.progress(0.3 + 0.25 * i / max(1, len(red_pages)), None, f"Page {pno + 1}")
                page = doc[pno]
                rects = targets[pno]
                for r in rects:
                    kwargs: dict[str, Any] = {"fill": fill, "cross_out": False}
                    if label:
                        kwargs.update(text=label, fontname="helv", text_color=txt_color, align=1,
                                      fontsize=max(4.0, min(10.0, r.height * 0.6)))
                    page.add_redact_annot(r, **kwargs)
                page.apply_redactions(images=img_const, graphics=gfx_const, text=pymupdf.PDF_REDACT_TEXT_REMOVE)
                # annotations / widgets / links overlapping a redaction area are removed entirely
                a_rm, w_rm, l_rm = _remove_overlapping(page, rects, pymupdf)
                removed_annots += a_rm
                removed_widgets += w_rm
                removed_links += l_rm
                # thumbnails show the unredacted page
                try:
                    if doc.xref_get_key(page.xref, "Thumb")[0] != "null":
                        doc.xref_set_key(page.xref, "Thumb", "null")
                except Exception:
                    pass

            # ---- 4. scrub auxiliary strings ---------------------------------------------
            ctx.stage("Removing redacted data from annotations, forms and metadata", 0.55)
            scrub_stats = _scrub_document(doc, pages, scrub, pymupdf, ctx) if (matchers or found_texts) else {}
            unverifiable_files = 0
            if matchers or found_texts:
                hidden_stats, unverifiable_files = _scrub_hidden(doc, scrub, remove_metadata, pymupdf, pages)
                scrub_stats.update(hidden_stats)
            elif remove_metadata:
                _scrub_hidden(doc, _Scrubber([], set()), True, pymupdf)
            if not targets and not scrub_stats:
                raise OperationError("Nothing matched the search terms or patterns, so nothing was redacted.",
                                     code="nothing_to_redact")
            if remove_metadata:
                doc.set_metadata({})
                try:
                    doc.del_xml_metadata()
                except Exception:
                    pass
            else:
                md = doc.metadata or {}
                new_md, changed = {}, False
                for k in ("title", "author", "subject", "keywords", "creator", "producer"):
                    v = md.get(k) or ""
                    nv, ch = scrub(v)
                    new_md[k] = nv
                    changed |= ch
                if changed:
                    doc.set_metadata(new_md)
                    scrub_stats["metadata"] = 1
                try:
                    xmp = doc.get_xml_metadata() or ""
                    if xmp and scrub(xmp)[1]:
                        doc.del_xml_metadata()
                        scrub_stats["xmp_removed"] = 1
                except Exception:
                    pass

            # ---- 5. save (full rewrite) and verify ----------------------------------------
            ensure_disk_space(out.parent, file_size(inp) * 2)
            ctx.stage("Writing redacted copy", 0.62)
            with AtomicOutput(out) as ao:
                doc.save(ao.tmp_str, garbage=4, deflate=True, clean=True, incremental=False,
                         encryption=pymupdf.PDF_ENCRYPT_KEEP if encrypted_input else pymupdf.PDF_ENCRYPT_NONE)
                ctx.check()
                ctx.stage("Verifying redaction", 0.72)
                checks, vwarn = _verify(ao.tmp_str, password, targets, pages, matchers, found_texts,
                                        image_recs, images_mode, label, remove_metadata, n,
                                        all_pages=len(pages) == n, neighbours=neighbours,
                                        ctx=ctx.scaled(0.72, 0.99))
                if any(c.status == FAIL for c in checks):
                    failed = "; ".join(f"{c.name}: {c.detail}" for c in checks if c.status == FAIL)
                    raise OperationError("Redaction could not be verified, so no output was written ("
                                         + failed[:300] + ").", code="verification_failed")
                final = ao.commit()
        finally:
            doc.close()
    except (OperationError, Cancelled, MemoryError):
        raise
    except Exception as exc:
        raise _internal_error(op, exc, password) from None

    result.checks.extend(checks)
    size = file_size(final)
    result.outputs.append(OutputFile(str(final), size, "Redacted PDF", n))
    result.output_size = size
    warnings: list[str] = list(vwarn)
    if unverifiable_files:
        warnings.append(f"{unverifiable_files} attached file(s) are binary or compressed, so they could not be "
                        "checked for the redacted text. Remove attachments with Metadata Cleaner (Embedded files) "
                        "if they may contain it.")
    if scanned_sel:
        warnings.append(f"Page(s) {_plist(scanned_sel)} have no extractable text (probably scanned). "
                        "Search-based redaction cannot find text inside images; redact those pages by area "
                        "or run OCR first and redact again.")
    if type3_pages:
        warnings.append(f"Page(s) {_plist(type3_pages)} use Type3 fonts; glyphs drawn by such fonts may not "
                        "be recognised as text, so complete removal cannot be guaranteed. Check visually.")
    if hidden_layers:
        warnings.append("The document has hidden layers (optional content). Text in hidden layers is not "
                        "found by search; remove hidden layers with 'Clean metadata' first.")
    if images_mode == "none" and image_recs:
        warnings.append("Images under redaction areas were left unchanged (image handling 'none'); the "
                        "covered image content is still present in the file.")
    shared = _shared_image_pages(image_recs, xref_pages, targets)
    if shared and images_mode != "none":
        warnings.append(f"An image redacted on page(s) {_plist(sorted({r.page for r in shared}))} is also "
                        "shown unredacted on other page(s); redact it there too if it is sensitive.")
    if removed_widgets:
        warnings.append(f"{removed_widgets} form field widget(s) overlapping redaction areas were removed.")
    if encrypted_input:
        result.details["encryption_kept"] = True
    result.warnings.extend(warnings)
    result.details.update({
        "redactions": sum(len(v) for v in targets.values()),
        "pages": sorted(targets),
        "matches": match_count,
        "areas": area_count,
        "annotations_removed": removed_annots,
        "links_removed": removed_links,
        "widgets_removed": removed_widgets,
        "scrubbed": scrub_stats,
        "metadata_removed": remove_metadata,
        "images": images_mode,
        "graphics": graphics,
        "scanned_pages": scanned_sel,
        "type3_pages": type3_pages,
        "warnings": warnings,
        "full_rewrite": True,
        "coordinate_space": COORDINATE_SPACE,
    })
    result.status = WARNING if (warnings or any(c.status == WARN for c in checks)) else SUCCESS
    if targets:
        result.message = (f"{result.details['redactions']} area(s) redacted on {len(targets)} page(s); content "
                          "removed and verified.")
    else:
        result.message = ("No page content matched; matching text was removed from annotations, form fields, "
                          "bookmarks or metadata.")
    return result.to_dict()


def _plist(pages: list[int]) -> str:
    from zerofigure.utils.pages import format_page_list
    return format_page_list(sorted(set(pages)))


def _pike_encrypted(path, password) -> bool:
    try:
        with open_pike(path, password) as pdf:
            return bool(pdf.is_encrypted)
    except Exception:
        return False


def _has_hidden_layers(doc) -> bool:
    try:
        ui = doc.layer_ui_configs() or []
        if any(not item.get("on", True) for item in ui):
            return True
        ocgs = doc.get_ocgs() or {}
        return any(not v.get("on", True) for v in ocgs.values())
    except Exception:
        return False


def _shared_image_pages(recs: list[_ImageRecord], xref_pages: dict[int, set[int]],
                        targets: dict[int, list]) -> list[_ImageRecord]:
    shared = []
    for r in recs:
        if r.xref and len(xref_pages.get(r.xref, set()) - {r.page}) > 0:
            shared.append(r)
    return shared


def _remove_overlapping(page, rects: list, pymupdf) -> tuple[int, int, int]:
    """Delete annotations, widgets and links that intersect any redaction rect."""
    def hit(r) -> bool:
        rr = pymupdf.Rect(r)
        return any(not (rr & x).is_empty for x in rects)

    a_rm = w_rm = l_rm = 0
    for annot in list(page.annots() or []):
        try:
            if annot.type[0] == pymupdf.PDF_ANNOT_REDACT:
                continue
            if hit(annot.rect):
                page.delete_annot(annot)
                a_rm += 1
        except Exception:
            continue
    for w in list(page.widgets() or []):
        try:
            if hit(w.rect):
                page.delete_widget(w)
                w_rm += 1
        except Exception:
            continue
    for link in list(page.get_links() or []):
        try:
            if hit(link["from"]):
                page.delete_link(link)
                l_rm += 1
        except Exception:
            continue
    return a_rm, w_rm, l_rm


def _scrub_document(doc, pages: list[int], scrub: _Scrubber, pymupdf, ctx: TaskContext) -> dict:
    """Scrub redacted strings from annotations, widgets, links (selected pages), bookmarks,
    document info and any other string object outside non-selected pages' annotations."""
    stats = {"annotations": 0, "fields": 0, "links": 0, "bookmarks": 0, "objects": 0}
    selected = set(pages)
    excluded_xrefs: set[int] = set()
    for pno in range(doc.page_count):
        page = doc[pno]
        if pno not in selected:
            for a in page.annots() or []:
                excluded_xrefs.add(a.xref)
            for w in page.widgets() or []:
                excluded_xrefs.add(w.xref)
            continue
        ctx.check()
        for annot in list(page.annots() or []):
            try:
                info = annot.info or {}
                changed = False
                new_info = {}
                for k in ("content", "title", "subject"):
                    nv, ch = scrub(info.get(k) or "")
                    if ch:
                        new_info[k] = nv
                        changed = True
                if not changed:
                    rc = doc.xref_get_key(annot.xref, "RC")
                    if rc[0] == "string" and scrub(rc[1])[1]:
                        changed = True
                if changed:
                    if annot.type[0] in (pymupdf.PDF_ANNOT_FREE_TEXT, pymupdf.PDF_ANNOT_STAMP):
                        page.delete_annot(annot)  # appearance contains the text itself
                    else:
                        annot.set_info(**new_info)
                        doc.xref_set_key(annot.xref, "RC", "null")
                        annot.update()
                    stats["annotations"] += 1
            except Exception:
                continue
        for w in list(page.widgets() or []):
            try:
                changed = False
                if isinstance(w.field_value, str) and w.field_value:
                    nv, ch = scrub(w.field_value)
                    if ch:
                        w.field_value = nv
                        changed = True
                if w.field_label:
                    nv, ch = scrub(w.field_label)
                    if ch:
                        w.field_label = nv
                        changed = True
                if changed:
                    w.update()
                    stats["fields"] += 1
            except Exception:
                continue
        for link in list(page.get_links() or []):
            try:
                target = link.get("uri") or link.get("file") or ""
                if target and scrub(target)[1]:
                    page.delete_link(link)
                    stats["links"] += 1
            except Exception:
                continue
    # bookmarks
    try:
        toc = doc.get_toc(simple=False)
        for idx, item in enumerate(toc):
            nv, ch = scrub(item[1])
            if ch:
                doc.set_toc_item(idx, title=nv)
                stats["bookmarks"] += 1
    except Exception:
        pass
    # generic pass over every object's string values (catches parent form fields, Info, names ...)
    for xref in range(1, doc.xref_length()):
        if xref in excluded_xrefs:
            continue
        try:
            keys = doc.xref_get_keys(xref)
        except Exception:
            continue
        for key in keys:
            if key not in _SCRUB_KEYS:
                continue
            try:
                typ, val = doc.xref_get_key(xref, key)
            except Exception:
                continue
            if typ != "string":
                continue
            nv, ch = scrub(val)
            if ch:
                try:
                    doc.xref_set_key(xref, key, pymupdf.get_pdf_str(nv))
                    stats["objects"] += 1
                except Exception:
                    pass
    return {k: v for k, v in stats.items() if v}


# ------------------------------------------------------------------------------- verification
def _verify(path: str, password: str | None, targets: dict[int, list], pages: list[int],
            matchers: list[Matcher], found_texts: dict[str, bool], image_recs: list[_ImageRecord],
            images_mode: str, label: str | None, remove_metadata: bool, n_pages: int, *,
            all_pages: bool, neighbours: dict[int, list] | None = None,
            ctx: TaskContext) -> tuple[list[Check], list[str]]:
    import pikepdf
    pymupdf = mupdf()
    checks: list[Check] = []
    warnings: list[str] = []
    doc = open_pdf(path, password, validate=False)
    try:
        if doc.page_count != n_pages:
            checks.append(Check("Page count", FAIL, f"{doc.page_count} of {n_pages} pages"))
        else:
            checks.append(Check("Page count", PASS, f"{n_pages} pages"))
        # (a) redacted strings / patterns are no longer extractable
        check_pages = sorted(set(pages) | set(targets))
        remaining: dict[int, int] = {}
        literal = [_literal_regex(t, b) for t, b in sorted(found_texts.items()) if len(t.strip()) >= 3]
        for i, pno in enumerate(check_pages):
            ctx.check()
            ctx.progress(0.5 * i / max(1, len(check_pages)), None, f"Checking page {pno + 1}")
            page = doc[pno]
            cnt = 0
            if matchers and pno in pages:
                cnt += len(find_matches(page, pno, matchers, pymupdf))
            if literal and pno in pages:
                flat = re.sub(r"\s+", " ", page.get_text("text", flags=_text_flags(pymupdf)))
                cnt += sum(1 for rx in literal if rx.search(flat))
            if cnt:
                remaining[pno] = cnt
        if matchers or literal:
            checks.append(Check("Redacted text no longer extractable", FAIL if remaining else PASS,
                                ("Still found on page(s) " + _plist(list(remaining))) if remaining else
                                f"Re-scan of {len(pages)} page(s) found no remaining matches."))
        # (b) no characters inside redaction rects
        bad: dict[int, int] = {}
        label_ns = re.sub(r"\s+", "", label or "")
        for pno, rects in targets.items():
            page = doc[pno]
            shrunk = [pymupdf.Rect(r.x0 + 0.5, r.y0 + 0.5, r.x1 - 0.5, r.y1 - 0.5) for r in rects]
            inside: dict[int, list[tuple[str, str]]] = {}
            nb = (neighbours or {}).get(pno, [])
            for line in page_lines(page, pymupdf):
                for c, b, f, z in zip(line.text, line.boxes, line.fonts, line.sizes):
                    if c.isspace():
                        continue
                    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
                    for k, r in enumerate(shrunk):
                        if r.x0 <= cx <= r.x1 and r.y0 <= cy <= r.y1:
                            if not _is_shifted_neighbour(c, b, z, nb):
                                inside.setdefault(k, []).append((c, f))
                            break
            count = 0
            for k, chars in inside.items():
                text = "".join(c for c, _ in chars)
                if label_ns and label_ns.startswith(text) and all("elv" in f or "Helvetica" in f for _, f in chars):
                    continue  # the redaction label itself
                count += len(chars)
            if count:
                bad[pno] = count
        checks.append(Check("No text inside redacted areas", FAIL if bad else PASS,
                            ("Characters remain on page(s) " + _plist(list(bad))) if bad else
                            f"{sum(len(v) for v in targets.values())} area(s) on {len(targets)} page(s) are empty."))
        # (d) images under redaction areas changed / removed
        if image_recs:
            unchanged: list[int] = []
            for rec in image_recs:
                page = doc[rec.page]
                try:
                    infos = page.get_image_info(hashes=True)
                except Exception:
                    infos = []
                for info in infos:
                    bb = pymupdf.Rect(info.get("bbox"))
                    if info.get("digest") == rec.digest and not (bb & rec.rect).is_empty:
                        unchanged.append(rec.page)
                        break
            if images_mode == "none":
                checks.append(Check("Images under redaction areas", WARN,
                                    f"{len(image_recs)} overlapping image(s) left unchanged by request."))
            else:
                checks.append(Check("Images under redaction areas modified", FAIL if unchanged else PASS,
                                    ("Unchanged image(s) on page(s) " + _plist(unchanged)) if unchanged else
                                    f"{len(image_recs)} overlapping image(s) were "
                                    + ("removed." if images_mode == "remove" else "blanked under the areas.")))
        else:
            checks.append(Check("Images under redaction areas", SKIP, "No images overlapped the redaction areas."))
        # metadata
        if remove_metadata:
            md = doc.metadata or {}
            left = [k for k in ("title", "author", "subject", "keywords", "creator", "producer") if md.get(k)]
            xmp = ""
            try:
                xmp = doc.get_xml_metadata() or ""
            except Exception:
                pass
            ok = not left and not xmp.strip()
            checks.append(Check("Metadata removed", PASS if ok else FAIL,
                                "Document info and XMP removed." if ok else "Metadata entries remain."))
        thumbs = [p for p in targets if doc.xref_get_key(doc[p].xref, "Thumb")[0] != "null"]
        checks.append(Check("Page thumbnails of redacted pages removed", FAIL if thumbs else PASS,
                            ("Thumbnail remains on page(s) " + _plist(thumbs)) if thumbs else ""))
    finally:
        doc.close()

    # no previous revisions retained (full rewrite)
    with open(long_path(path), "rb") as fh:
        data = fh.read()
    eofs = data.count(b"%%EOF")
    checks.append(Check("No previous revisions retained", PASS if eofs == 1 else FAIL,
                        "Single-revision file (full rewrite, no incremental update)." if eofs == 1
                        else f"{eofs} revision markers found."))
    del data

    # (c) raw decompressed content streams (QPDF) don't contain the redacted strings
    needles: list[tuple[str, bool]] = [(t.strip(), b) for t, b in sorted(found_texts.items())
                                       if len(t.strip()) >= 4]
    if needles:
        found_pages: set[int] = set()
        undecodable = 0
        doc_level_hits: set[str] = set()
        with open_pike(path, password) as pdf:
            scanned_streams: set = set()
            for i, pno in enumerate(sorted(set(pages) | set(targets))):
                ctx.check()
                ctx.progress(0.5 + 0.4 * i / max(1, len(pages)), None, f"Content streams page {pno + 1}")
                streams, und = _collect_page_streams(pdf, pno, pikepdf)
                undecodable += und
                for _, data in streams:
                    if any(_contains_needle(data, t, b) for t, b in needles):
                        found_pages.add(pno)
                        break
            # Whole-document scan, always: attachments, scripts, structure/alt text, XMP and any other
            # object. Only content that belongs to pages the user chose not to redact is left out.
            ctx.progress(0.92, None, "Scanning document objects")
            not_selected: set = set()
            for pno in range(len(pdf.pages)):
                if pno not in set(pages) and pno not in targets:
                    try:
                        _collect_page_streams(pdf, pno, pikepdf, keys_out=not_selected)
                    except Exception:
                        pass
            if True:
                budget = 64 * 1024 * 1024
                for obj in pdf.objects:
                    try:
                        if obj.is_indirect and obj.objgen in not_selected:
                            continue
                        if isinstance(obj, pikepdf.Stream):
                            if obj.get("/Subtype") == pikepdf.Name.Image:
                                continue
                            # font programs and colour profiles hold glyph/profile data, not document text
                            if "/Length1" in obj or "/N" in obj or obj.get("/Subtype") in (
                                    pikepdf.Name("/Type1C"), pikepdf.Name("/CIDFontType0C"), pikepdf.Name("/OpenType")):
                                continue
                            length = int(obj.get("/Length", 0) or 0)
                            if length > budget:
                                continue
                            data = _stream_bytes(obj)
                            if data is None:
                                continue
                            budget -= len(data)
                            if any(_contains_needle(data, t, b) for t, b in needles):
                                typ = obj.get("/Type")
                                doc_level_hits.add(str(typ)[1:] if typ is not None else "stream")
                        elif isinstance(obj, (pikepdf.Dictionary, pikepdf.Array)):
                            for s in _walk_strings(obj, pikepdf):
                                if any(t in s for t, _ in needles):
                                    doc_level_hits.add("string object")
                                    break
                    except Exception:
                        continue
                    if budget <= 0:
                        break
        checks.append(Check("Content streams free of redacted strings", FAIL if found_pages else PASS,
                            ("Found in decompressed content of page(s) " + _plist(sorted(found_pages)))
                            if found_pages else
                            "Decompressed page, form XObject and appearance streams checked (literal and hex forms)."))
        if undecodable:
            checks.append(Check("Undecodable streams", WARN, f"{undecodable} stream(s) could not be decoded "
                                                             "and were not verified."))
            warnings.append(f"{undecodable} content stream(s) use filters that could not be decoded, so their "
                            "content could not be verified.")
        checks.append(Check("Hidden copies removed (attachments, scripts, alt text, metadata)",
                            FAIL if doc_level_hits else PASS,
                            ("Redacted text still found in: " + ", ".join(sorted(doc_level_hits))[:200])
                            if doc_level_hits else "No other object in the file contains the redacted text."))
    else:
        checks.append(Check("Content streams free of redacted strings", SKIP,
                            "Area-only redaction (no search strings to look for)."))
    ctx.progress(1.0)
    return checks, warnings
