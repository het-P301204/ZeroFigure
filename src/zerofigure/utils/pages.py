"""Page-range parsing.

User-facing page numbers are 1-based; returned indices are 0-based.
Syntax: ``1-3, 5, 8-``, ``-4`` (first four), ``last``, ``odd``, ``even``, ``all`` or empty.
"""
from __future__ import annotations

from zerofigure.workers.types import OperationError


def parse_page_ranges(spec: str | None, page_count: int, *, allow_empty_result: bool = False) -> list[int]:
    if page_count <= 0:
        return []
    s = (spec or "").strip().lower()
    if s in ("", "all", "*"):
        return list(range(page_count))
    if s == "odd":
        return list(range(0, page_count, 2))
    if s == "even":
        return list(range(1, page_count, 2))
    result: list[int] = []
    for raw in s.replace(";", ",").split(","):
        part = raw.strip()
        if not part:
            continue
        part = part.replace("last", str(page_count)).replace("end", str(page_count))
        try:
            if "-" in part:
                a, b = part.split("-", 1)
                start = int(a) if a.strip() else 1
                end = int(b) if b.strip() else page_count
            else:
                start = end = int(part)
        except ValueError:
            raise OperationError(f"'{raw.strip()}' is not a valid page range.", code="bad_range")
        if start < 1 or end < 1:
            raise OperationError("Page numbers start at 1.", code="bad_range")
        if start > page_count:
            raise OperationError(f"Page {start} is beyond the last page ({page_count}).", code="bad_range")
        end = min(end, page_count)
        step = 1 if end >= start else -1
        result.extend(i - 1 for i in range(start, end + step, step))
    if not result and not allow_empty_result:
        raise OperationError("The page selection is empty.", code="bad_range")
    return result


def parse_range_groups(spec: str, page_count: int) -> list[list[int]]:
    """Parse groups separated by ';' or '|' e.g. ``1-3; 4-6; 7-`` into lists of indices."""
    groups = []
    for g in spec.replace("|", ";").split(";"):
        g = g.strip()
        if g:
            groups.append(parse_page_ranges(g, page_count))
    if not groups:
        raise OperationError("No page ranges were specified.", code="bad_range")
    return groups


def format_page_list(indices: list[int]) -> str:
    """Inverse of parse_page_ranges for display: [0,1,2,4] -> '1-3, 5'."""
    if not indices:
        return ""
    out, start, prev = [], indices[0], indices[0]
    for i in indices[1:] + [None]:  # type: ignore[list-item]
        if i is not None and i == prev + 1:
            prev = i
            continue
        out.append(f"{start + 1}" if start == prev else f"{start + 1}-{prev + 1}")
        if i is not None:
            start = prev = i
    return ", ".join(out)
