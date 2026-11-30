"""Path validation, safe output naming and atomic output creation.

Rules enforced here:
* Inputs must be existing regular files (no devices, no directories).
* Outputs never overwrite an input file and never silently overwrite existing files
  (callers use :func:`unique_path`).
* File names derived from untrusted data (PDF bookmarks, attachment names, ...) are
  sanitised with :func:`safe_filename` and confined with :func:`confine`.
* Outputs are written to a temporary sibling file and moved into place only after
  validation (:class:`AtomicOutput`).
"""
from __future__ import annotations

import os
import re
import shutil
import uuid
from pathlib import Path

from zerofigure.workers.types import OperationError

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
    *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10)),
}
MAX_NAME_LEN = 180
LONG_PATH_THRESHOLD = 240


def long_path(p: str | os.PathLike) -> str:
    """Return a path string usable for long (>260 chars) Windows paths."""
    s = os.fspath(p)
    if os.name == "nt":
        s = os.path.abspath(s)
        if len(s) >= LONG_PATH_THRESHOLD and not s.startswith("\\\\?\\"):
            if s.startswith("\\\\"):
                return "\\\\?\\UNC\\" + s[2:]
            return "\\\\?\\" + s
    return s


def strip_long_prefix(s: str) -> str:
    if s.startswith("\\\\?\\UNC\\"):
        return "\\\\" + s[8:]
    if s.startswith("\\\\?\\"):
        return s[4:]
    return s


_BIDI = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_RESERVED_EXTRA = {"COM\u00b9", "COM\u00b2", "COM\u00b3", "LPT\u00b9", "LPT\u00b2", "LPT\u00b3", "COM0", "LPT0"}


def is_reserved_name(name: str) -> bool:
    """Windows device names (CON, COM1, LPT\u00b9 ...), also with trailing spaces or an extension."""
    stem = (name or "").split(".")[0].strip(" ").upper()
    if stem in _RESERVED or stem in _RESERVED_EXTRA:
        return True
    check = getattr(os.path, "isreserved", None)
    if check is not None and os.name == "nt":
        try:
            return bool(check(name))
        except Exception:
            return False
    return False


def safe_filename(name: str, default: str = "document", max_len: int = MAX_NAME_LEN) -> str:
    """Sanitise an arbitrary string so it can be used as a single Windows file name component."""
    name = _BIDI.sub("", name or "")  # direction overrides and zero-width tricks ("invoice\u202efdp.exe")
    name = _INVALID_CHARS.sub("_", name)
    name = name.strip().rstrip(". ")
    name = re.sub(r"\s+", " ", name)
    if not name or name in {".", ".."}:
        name = default
    if is_reserved_name(name):
        name = "_" + name
    if len(name) > max_len:
        root, ext = os.path.splitext(name)
        ext = ext[:16]
        name = root[: max_len - len(ext)] + ext
    return name


def confine(base_dir: str | os.PathLike, name: str) -> Path:
    """Join ``name`` (already untrusted) under ``base_dir`` and guarantee it stays inside."""
    base = Path(base_dir).resolve()
    candidate = (base / safe_filename(name)).resolve()
    if not is_within(candidate, base):
        raise OperationError("Refusing to write outside the selected folder.", code="path_traversal")
    return candidate


def is_within(child: str | os.PathLike, parent: str | os.PathLike) -> bool:
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except ValueError:
        return False


def same_file(a: str | os.PathLike, b: str | os.PathLike) -> bool:
    try:
        if os.path.exists(a) and os.path.exists(b):
            return os.path.samefile(a, b)
    except OSError:
        pass
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def validate_input_file(path: str | os.PathLike, *, kind: str = "pdf") -> Path:
    """Validate a user-supplied input file. ``kind`` is 'pdf', 'image', 'p12' or 'any'."""
    if path is None or str(path).strip() == "" or "\x00" in str(path):
        raise OperationError("No input file was provided.", code="invalid_input")
    p = Path(strip_long_prefix(os.fspath(path)))
    if is_reserved_name(p.name):
        raise OperationError(f"'{p.name}' is not a valid file name.", code="invalid_input")
    lp = long_path(p)
    if not os.path.exists(lp):
        raise OperationError(f"The file '{p.name}' could not be found.", code="not_found")
    if not os.path.isfile(lp):
        raise OperationError(f"'{p.name}' is not a regular file.", code="invalid_input")
    size = os.path.getsize(lp)
    if size == 0:
        raise OperationError(f"'{p.name}' is empty (0 bytes).", code="empty_file")
    if kind == "pdf":
        with open(lp, "rb") as fh:
            head = fh.read(1024)
        if b"%PDF-" not in head:
            raise OperationError(f"'{p.name}' is not a PDF document (missing PDF header).", code="not_pdf")
    return p


def validate_output_path(path: str | os.PathLike, inputs: list[str] | tuple[str, ...] = (), *,
                         ext: str | None = ".pdf") -> Path:
    if path is None or str(path).strip() == "" or "\x00" in str(path):
        raise OperationError("No output location was provided.", code="invalid_output")
    p = Path(strip_long_prefix(os.fspath(path)))
    if not p.is_absolute():
        p = Path(os.path.abspath(p))
    if safe_filename(p.name) != p.name:
        raise OperationError(f"The output name '{p.name}' contains characters Windows does not allow.",
                             code="invalid_output")
    if ext and p.suffix.lower() != ext.lower():
        raise OperationError(f"The output file must use the {ext} extension.", code="invalid_output")
    for i in inputs:
        if i and same_file(p, i):
            raise OperationError("The output would overwrite an original file. ZeroFigure never "
                                 "overwrites originals.", code="would_overwrite")
    windir = os.environ.get("WINDIR")
    if windir and is_within(p, windir):
        raise OperationError("Writing into the Windows system folder is not allowed.", code="invalid_output")
    parent = p.parent
    try:
        os.makedirs(long_path(parent), exist_ok=True)
    except OSError as exc:
        raise OperationError(f"Cannot create the output folder: {exc.strerror or exc}", code="invalid_output")
    return p


def unique_path(path: str | os.PathLike) -> Path:
    """Return ``path`` or, if it exists, ``name (2).ext``, ``name (3).ext`` ..."""
    p = Path(path)
    if not os.path.exists(long_path(p)):
        return p
    stem, suffix = p.stem, p.suffix
    m = re.match(r"^(.*) \((\d+)\)$", stem)
    if m:
        stem, start = m.group(1), int(m.group(2)) + 1
    else:
        start = 2
    for n in range(start, start + 10000):
        cand = p.with_name(f"{stem} ({n}){suffix}")
        if not os.path.exists(long_path(cand)):
            return cand
    return p.with_name(f"{stem}-{uuid.uuid4().hex[:8]}{suffix}")


def derive_output_path(input_path: str | os.PathLike, suffix: str = "_compressed", *,
                       out_dir: str | os.PathLike | None = None, ext: str = ".pdf",
                       pattern: str = "{name}{suffix}", unique: bool = True) -> Path:
    """Build an output path like ``<dir>/<name>_compressed.pdf`` that never collides."""
    src = Path(input_path)
    folder = Path(out_dir) if out_dir else src.parent
    try:
        name = pattern.format(name=src.stem, suffix=suffix, ext=ext.lstrip("."))
    except (KeyError, IndexError, ValueError):
        name = f"{src.stem}{suffix}"
    name = safe_filename(name + ext)
    out = folder / name
    return unique_path(out) if unique else out


def ensure_disk_space(folder: str | os.PathLike, needed: int, margin: int = 16 * 1024 * 1024) -> None:
    try:
        free = shutil.disk_usage(long_path(folder)).free
    except OSError:
        return
    if free < needed + margin:
        from zerofigure.utils.fmt import human_size
        raise OperationError(
            f"Insufficient disk space in the output folder ({human_size(free)} free, about "
            f"{human_size(needed + margin)} required).", code="disk_full")


TASK_TAG = ""   # set by the worker for the task it is running (see set_task_tag)


def task_tag_for(task_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", task_id or "")[:16]


def set_task_tag(task_id: str | None) -> None:
    global TASK_TAG
    TASK_TAG = task_tag_for(task_id or "")


def _move_no_replace(src: str, dst: str) -> None:
    """Rename that fails with FileExistsError instead of replacing an existing file."""
    if os.name == "nt":
        os.rename(src, dst)          # Windows rename never replaces
        return
    try:
        os.link(src, dst)            # POSIX: link() fails if dst exists ...
    except FileExistsError:
        raise
    except OSError:                  # no hard links (exFAT/FAT USB drives): best effort
        if os.path.exists(dst):
            raise FileExistsError(dst)
        os.rename(src, dst)
        return
    os.unlink(src)                   # ... then drop the temporary name


class AtomicOutput:
    """Write to a hidden temporary sibling, then atomically move into place.

    Usage::

        with AtomicOutput(final) as out:
            doc.save(out.tmp)
            validate(out.tmp)
            out.commit()          # without commit() the temp file is deleted
    """

    def __init__(self, final_path: str | os.PathLike, *, overwrite: bool = False):
        self.final = Path(final_path)
        self.overwrite = overwrite
        # the task tag lets the app remove this half-written file if the worker is killed mid-write
        tag = f"{TASK_TAG}-" if TASK_TAG else ""
        tmp_name = f".~zf-{tag}{uuid.uuid4().hex[:10]}{self.final.suffix}.tmp"
        self.tmp = self.final.with_name(tmp_name)
        self.committed = False

    @property
    def tmp_str(self) -> str:
        return long_path(self.tmp)

    def __enter__(self) -> "AtomicOutput":
        os.makedirs(long_path(self.final.parent), exist_ok=True)
        return self

    def commit(self) -> Path:
        if not os.path.exists(self.tmp_str):
            raise OperationError("The output file was not produced.", code="no_output")
        target = self.final
        if self.overwrite:
            os.replace(self.tmp_str, long_path(target))
        else:
            # Never overwrite: the move itself fails if the name was taken in the meantime (another job
            # finishing at the same moment), and we pick the next free name. No check-then-replace race.
            for _ in range(200):
                if os.path.exists(long_path(target)):
                    target = unique_path(target)
                try:
                    _move_no_replace(self.tmp_str, long_path(target))
                    break
                except FileExistsError:
                    target = unique_path(target)
            else:
                raise OperationError("No free output file name could be found.", code="invalid_output")
        self.final = target
        self.committed = True
        return target

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self.committed:
            try:
                if os.path.exists(self.tmp_str):
                    os.remove(self.tmp_str)
            except OSError:
                pass
