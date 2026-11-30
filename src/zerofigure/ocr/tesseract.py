"""Locating and invoking the Tesseract OCR command-line tool.

Security rules followed here:

* Tesseract is always started with an argument *list* (``shell=False``), a timeout, captured
  output and ``CREATE_NO_WINDOW``.  No command line is ever built from file names.
* Images are handed over as temporary files with generated names inside the task's private
  temp directory; the user's file names never reach the command line.
* Language codes are validated against ``^[A-Za-z_]{3,20}$`` *and* against the installed
  ``*.traineddata`` files before use.
* ``OMP_THREAD_LIMIT=1`` makes every Tesseract process single-threaded so that page-level
  parallelism (several processes) is predictable.

Tessdata may be split over two folders: the bundled/system ``tessdata`` and the per-user
``user_tessdata_dir()`` where users can drop extra ``*.traineddata`` files.  Tesseract accepts only
one ``--tessdata-dir``; if the requested languages live in different folders they are hard-linked
(or copied) into a task-private folder.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

from zerofigure.workers.types import OperationError

LANG_RE = re.compile(r"^[A-Za-z_]{3,20}$")
MAX_LANGUAGES = 8
DEFAULT_TIMEOUT = 300.0          # seconds per Tesseract call
OSD_TIMEOUT = 120.0
ROTATE_CONFIDENCE_THRESHOLD = 2.0  # minimum OSD orientation confidence before rotating
_NON_LANGS = {"osd"}               # traineddata files that are not recognition languages

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0

_version_cache: dict[str, str] = {}
_cache_lock = threading.Lock()


@dataclass
class Tesseract:
    exe: Path
    tessdata_dirs: list[Path] = field(default_factory=list)  # in priority order (bundled/system, user)

    @property
    def version(self) -> str:
        return tesseract_version(self.exe)


# ---------------------------------------------------------------------------------------- discovery
def _bundled_dir() -> Path | None:
    try:
        from zerofigure.app.paths import bundled_tesseract_dir
        return bundled_tesseract_dir()
    except Exception:
        return None


def _user_tessdata() -> Path | None:
    try:
        from zerofigure.app.paths import user_tessdata_dir
        p = user_tessdata_dir()
        return p if p.is_dir() else None
    except Exception:
        return None


def find_tesseract_exe() -> Path | None:
    """Bundled copy first, then the standard install locations, then ``PATH``."""
    candidates: list[Path] = []
    b = _bundled_dir()
    if b is not None:
        candidates.append(b / "tesseract.exe")
        candidates.append(b / "tesseract")
    if sys.platform == "darwin":   # Homebrew (Apple silicon, Intel) and MacPorts
        candidates += [Path("/opt/homebrew/bin/tesseract"), Path("/usr/local/bin/tesseract"),
                       Path("/opt/local/bin/tesseract")]
    for env in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        root = os.environ.get(env)
        if root:
            candidates.append(Path(root) / "Tesseract-OCR" / "tesseract.exe")
    candidates.append(Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / "Tesseract-OCR" / "tesseract.exe")
    # only trusted install folders: a 'tesseract.bat' planted next to a document must never run
    from zerofigure.security.executables import first_trusted, trusted_which
    found = first_trusted(candidates) or trusted_which("tesseract")
    return Path(found) if found else None


def _system_tessdata(exe: Path) -> Path | None:
    cand = exe.parent / "tessdata"
    if cand.is_dir():
        return cand
    # Some distributions (e.g. MSYS2/Linux-style layouts) keep tessdata under share/
    for alt in (exe.parent.parent / "share" / "tessdata", exe.parent.parent / "share" / "tesseract-ocr" / "5" / "tessdata",
                exe.parent.parent / "share" / "tesseract-ocr" / "4.00" / "tessdata"):
        if alt.is_dir():
            return alt
    return None


def find_tesseract() -> Tesseract | None:
    exe = find_tesseract_exe()
    if exe is None:
        return None
    dirs: list[Path] = []
    sys_td = _system_tessdata(exe)
    if sys_td is not None:
        dirs.append(sys_td)
    user = _user_tessdata()
    if user is not None and all(not _same_dir(user, d) for d in dirs):
        dirs.append(user)
    return Tesseract(exe=exe, tessdata_dirs=dirs)


def require_tesseract() -> Tesseract:
    t = find_tesseract()
    if t is None:
        if sys.platform == "darwin":
            raise OperationError("The Tesseract OCR engine was not found. Install it once with Homebrew "
                                 "('brew install tesseract'); ZeroFigure finds it automatically.", code="no_tesseract")
        if sys.platform.startswith("linux"):
            raise OperationError("The Tesseract OCR engine was not found. Install it once with your package "
                                 "manager, e.g. 'sudo apt install tesseract-ocr' on Kali, Debian or Ubuntu.",
                                 code="no_tesseract")
        raise OperationError("The Tesseract OCR engine was not found. Reinstall ZeroFigure or install "
                             "Tesseract 5 to 'C:\\Program Files\\Tesseract-OCR'.", code="no_tesseract")
    return t


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _version_cache_file() -> Path | None:
    try:
        from zerofigure.app.paths import data_dir
        return data_dir() / "tesseract-version.json"
    except Exception:
        return None


def _exe_stamp(exe: Path) -> str:
    try:
        st = exe.stat()
        return f"{os.path.normcase(str(exe))}|{st.st_size}|{st.st_mtime_ns}"
    except OSError:
        return os.path.normcase(str(exe))


def tesseract_version(exe: Path) -> str:
    """Version string of ``exe`` (e.g. ``5.4.0.20240606``).

    Cached in memory and on disk (keyed by path, size and mtime), so only the very first lookup
    ever runs ``tesseract --version``; later calls cost a file read at most.
    """
    key = _exe_stamp(exe)
    with _cache_lock:
        if key in _version_cache:
            return _version_cache[key]
    cache_file = _version_cache_file()
    disk: dict[str, str] = {}
    if cache_file is not None:
        try:
            import json
            disk = json.loads(cache_file.read_text(encoding="utf-8"))
            if not isinstance(disk, dict):
                disk = {}
        except (OSError, ValueError):
            disk = {}
        cached = disk.get(key)
        if isinstance(cached, str) and cached:
            with _cache_lock:
                _version_cache[key] = cached
            return cached
    version = ""
    try:
        proc = run_tesseract(exe, ["--version"], timeout=15)
        text = (proc.stdout or b"").decode("utf-8", "replace") + (proc.stderr or b"").decode("utf-8", "replace")
        m = re.search(r"tesseract\s+v?(\d+(?:\.\d+)*[\w.-]*)", text, re.IGNORECASE)
        if m:
            version = m.group(1)
    except Exception:
        version = ""
    with _cache_lock:
        _version_cache[key] = version
    if version and cache_file is not None:
        try:
            import json
            disk = {k: v for k, v in disk.items() if isinstance(v, str)}
            disk[key] = version
            tmp = cache_file.with_name(cache_file.name + f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(disk), encoding="utf-8")
            os.replace(tmp, cache_file)
        except OSError:
            pass
    return version


# ---------------------------------------------------------------------------------------- languages
def _languages_by_dir(t: Tesseract) -> dict[str, Path]:
    """Map language code -> traineddata file (first directory wins)."""
    found: dict[str, Path] = {}
    for d in t.tessdata_dirs:
        try:
            for f in sorted(d.glob("*.traineddata")):
                code = f.stem
                if LANG_RE.match(code) and code not in found and f.is_file():
                    found[code] = f
        except OSError:
            continue
    return found


def available_languages() -> list[str]:
    """Installed recognition languages (bundled/system + user tessdata), e.g. ``['eng']``."""
    t = find_tesseract()
    if t is None:
        return []
    return sorted(code for code in _languages_by_dir(t) if code not in _NON_LANGS)


def has_osd(t: Tesseract | None = None) -> bool:
    t = t or find_tesseract()
    return t is not None and "osd" in _languages_by_dir(t)


def tesseract_info() -> dict | None:
    """``{path, version, tessdata, tessdata_dirs, languages, osd}`` or ``None`` when not installed."""
    t = find_tesseract()
    if t is None:
        return None
    langs = _languages_by_dir(t)
    return {
        "path": str(t.exe),
        "version": t.version,
        "tessdata": str(t.tessdata_dirs[0]) if t.tessdata_dirs else "",
        "tessdata_dirs": [str(d) for d in t.tessdata_dirs],
        "languages": sorted(c for c in langs if c not in _NON_LANGS),
        "osd": "osd" in langs,
    }


def validate_languages(languages, t: Tesseract) -> list[str]:
    """Validate the requested language codes; raises ``OperationError(code="missing_language")``."""
    if languages is None or languages == "":
        languages = ["eng"]
    if isinstance(languages, str):
        languages = [p for p in re.split(r"[+,;\s]+", languages) if p]
    out: list[str] = []
    for lang in languages:
        code = str(lang).strip()
        if not LANG_RE.match(code):
            raise OperationError(f"'{code[:30]}' is not a valid OCR language code.", code="invalid_language")
        if code in _NON_LANGS:
            continue
        if code not in out:
            out.append(code)
    if not out:
        raise OperationError("Select at least one OCR language.", code="invalid_language")
    if len(out) > MAX_LANGUAGES:
        raise OperationError(f"At most {MAX_LANGUAGES} OCR languages can be combined.", code="invalid_language")
    installed = _languages_by_dir(t)
    missing = [c for c in out if c not in installed]
    if missing:
        have = ", ".join(sorted(c for c in installed if c not in _NON_LANGS)) or "none"
        user = _user_tessdata()
        where = f" Copy '{missing[0]}.traineddata' into '{user}' to add it." if user else ""
        raise OperationError(f"OCR language '{'+'.join(missing)}' is not installed (installed: {have}).{where}",
                             code="missing_language")
    return out


def prepare_tessdata(t: Tesseract, codes: list[str], work_dir: Path) -> Path:
    """Return one directory that contains every requested ``<code>.traineddata``.

    If all files are in the same tessdata folder that folder is returned; otherwise the needed
    files are hard-linked (falling back to copying) into ``work_dir/tessdata``.
    """
    installed = _languages_by_dir(t)
    files = {c: installed[c] for c in codes if c in installed}
    if len(files) != len(set(codes)):
        missing = [c for c in codes if c not in installed]
        raise OperationError(f"OCR data '{missing[0]}' is not installed.", code="missing_language")
    parents = {os.path.normcase(str(f.parent)) for f in files.values()}
    if len(parents) == 1:
        return next(iter(files.values())).parent
    merged = Path(work_dir) / "tessdata"
    merged.mkdir(parents=True, exist_ok=True)
    for code, src in files.items():
        dst = merged / f"{code}.traineddata"
        if dst.exists():
            continue
        try:
            os.link(src, dst)
        except OSError:
            shutil.copyfile(src, dst)
    # pdf.ttf etc. are not needed: we never use Tesseract's own PDF renderer.
    return merged


# ---------------------------------------------------------------------------------- path safety
def _ansi_codepage() -> str | None:
    """Codec of the Windows ANSI code page (Tesseract's narrow ``argv``); ``None`` = no limitation."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        acp = int(ctypes.windll.kernel32.GetACP())  # type: ignore[attr-defined]
    except Exception:
        return "mbcs"
    return None if acp == 65001 else f"cp{acp}"


def _short_path(path: str) -> str | None:
    if os.name != "nt":
        return None
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, 32768)  # type: ignore[attr-defined]
        return buf.value if 0 < n < 32768 else None
    except Exception:
        return None


def cli_safe_path(path: str | os.PathLike) -> str | None:
    """Return a spelling of ``path`` that survives Tesseract's ANSI command line, or ``None``.

    Tesseract on Windows receives its arguments through the ANSI code page; characters outside it
    (e.g. a Chinese user name on an English system) turn into '?'.  The 8.3 short name of an existing
    path is ASCII and is used as a fallback.
    """
    s = os.fspath(path)
    cp = _ansi_codepage()
    if cp is None:
        return s
    try:
        s.encode(cp)
        return s
    except (UnicodeEncodeError, LookupError):
        pass
    short = _short_path(s)
    if short:
        try:
            short.encode(cp)
            return short
        except (UnicodeEncodeError, LookupError):
            return None
    return None


# ---------------------------------------------------------------------------------------- execution
def _env() -> dict[str, str]:
    from zerofigure.security.executables import child_env
    env = child_env()      # system library paths, not the frozen app's bundled ones
    env["OMP_THREAD_LIMIT"] = "1"
    env.pop("TESSDATA_PREFIX", None)  # we always pass --tessdata-dir explicitly
    return env


def run_tesseract(exe: Path, args: list[str], *, timeout: float = DEFAULT_TIMEOUT,
                  input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    """Run Tesseract with a list of arguments (never through a shell)."""
    cmd = [str(exe), *[str(a) for a in args]]
    stdin_kw: dict = {"input": input_bytes} if input_bytes is not None else {"stdin": subprocess.DEVNULL}
    try:
        return subprocess.run(cmd, shell=False, timeout=timeout, capture_output=True,
                              creationflags=_CREATE_NO_WINDOW, env=_env(), cwd=str(exe.parent), **stdin_kw)
    except subprocess.TimeoutExpired:
        raise OperationError(f"OCR took longer than {int(timeout)} s on one page and was stopped. "
                             "Try a lower resolution.", code="ocr_timeout")
    except OSError as exc:
        raise OperationError(f"The Tesseract OCR engine could not be started ({exc.strerror or exc}).",
                             code="no_tesseract")


def _stderr_summary(proc: subprocess.CompletedProcess) -> str:
    text = (proc.stderr or b"").decode("utf-8", "replace")
    lines = [ln.strip() for ln in text.splitlines()
             if ln.strip() and not ln.startswith("Warning") and "Estimating resolution" not in ln]
    return (lines[0] if lines else f"exit code {proc.returncode}")[:200]


def detect_orientation(t: Tesseract, image: str | bytes, tessdata_dir: str, dpi: int,
                       timeout: float = OSD_TIMEOUT) -> tuple[int, float] | None:
    """Run OSD (``--psm 0``). Returns ``(rotate_clockwise_degrees, confidence)`` or ``None``.

    ``image`` is a (CLI-safe) file path or the encoded image bytes (sent through stdin).
    ``rotate`` is the clockwise rotation (0/90/180/270) that makes the text upright.  Pages with
    too little text make OSD fail; that is reported as ``None`` and must be treated as "unknown".
    """
    piped = isinstance(image, (bytes, bytearray))
    try:
        proc = run_tesseract(t.exe, ["stdin" if piped else str(image), "stdout", "--tessdata-dir",
                                     str(tessdata_dir), "--psm", "0", "-l", "osd", "--dpi", str(int(dpi))],
                             timeout=timeout, input_bytes=bytes(image) if piped else None)
    except OperationError:
        return None
    if proc.returncode != 0:
        return None
    out = (proc.stdout or b"").decode("utf-8", "replace")
    m_rot = re.search(r"Rotate:\s*(\d+)", out)
    m_conf = re.search(r"Orientation confidence:\s*([-\d.]+)", out)
    if not m_rot:
        return None
    try:
        rot = int(m_rot.group(1)) % 360
        conf = float(m_conf.group(1)) if m_conf else 0.0
    except ValueError:
        return None
    if rot not in (0, 90, 180, 270):
        return None
    return rot, conf


@dataclass
class OcrWord:
    text: str
    left: int
    top: int
    width: int
    height: int
    conf: float
    block: int
    par: int
    line: int
    word: int


@dataclass
class OcrLine:
    left: int
    top: int
    width: int
    height: int
    block: int
    par: int
    line: int
    words: list[OcrWord] = field(default_factory=list)


def parse_tsv(text: str) -> list[OcrLine]:
    """Parse Tesseract TSV output into lines with their words (reading order preserved)."""
    lines: dict[tuple[int, int, int], OcrLine] = {}
    order: list[tuple[int, int, int]] = []
    for raw in text.splitlines():
        if not raw or raw.startswith("level"):
            continue
        cols = raw.split("\t")
        if len(cols) < 11:
            continue
        try:
            level = int(cols[0])
            block, par, line, word = int(cols[2]), int(cols[3]), int(cols[4]), int(cols[5])
            left, top, width, height = int(cols[6]), int(cols[7]), int(cols[8]), int(cols[9])
            conf = float(cols[10])
        except ValueError:
            continue
        key = (block, par, line)
        if level == 4:
            if key not in lines:
                lines[key] = OcrLine(left, top, width, height, block, par, line)
                order.append(key)
        elif level == 5:
            txt = cols[11] if len(cols) > 11 else ""
            txt = txt.strip()
            if not txt or conf < 0 or width <= 0 or height <= 0:
                continue
            if key not in lines:
                lines[key] = OcrLine(left, top, width, height, block, par, line)
                order.append(key)
            lines[key].words.append(OcrWord(txt, left, top, width, height, conf, block, par, line, word))
    result = []
    for key in order:
        ln = lines[key]
        if ln.words:
            ln.words.sort(key=lambda w: w.word)
            result.append(ln)
    return result


def recognize(t: Tesseract, image: str | bytes, out_base: str | None, tessdata_dir: str, languages: list[str],
              dpi: int, *, psm: int = 3, timeout: float = DEFAULT_TIMEOUT) -> list[OcrLine]:
    """Recognise one image and return its lines/words (pixel coordinates of the image).

    File mode: ``image`` is a CLI-safe path and the TSV is written to ``out_base + ".tsv"``.
    Pipe mode: ``image`` is the encoded image (bytes) sent through stdin; the TSV comes from stdout.
    """
    piped = isinstance(image, (bytes, bytearray))
    common = ["--tessdata-dir", str(tessdata_dir), "-l", "+".join(languages), "--psm", str(int(psm)),
              "--dpi", str(int(dpi)), "-c", "tessedit_create_tsv=1", "-c", "tessedit_create_txt=0"]
    if piped:
        proc = run_tesseract(t.exe, ["stdin", "stdout", *common], timeout=timeout, input_bytes=bytes(image))
        if proc.returncode != 0:
            raise OperationError(f"Tesseract failed: {_stderr_summary(proc)}", code="ocr_failed")
        return parse_tsv((proc.stdout or b"").decode("utf-8", "replace"))
    if not out_base:
        raise ValueError("out_base is required in file mode")
    proc = run_tesseract(t.exe, [str(image), str(out_base), *common], timeout=timeout)
    tsv = Path(str(out_base) + ".tsv")
    try:
        if proc.returncode != 0:
            raise OperationError(f"Tesseract failed: {_stderr_summary(proc)}", code="ocr_failed")
        if not tsv.exists():
            raise OperationError("Tesseract produced no result.", code="ocr_failed")
        text = tsv.read_bytes().decode("utf-8", "replace")
    finally:
        try:
            tsv.unlink(missing_ok=True)
        except OSError:
            pass
    return parse_tsv(text)


def tessdata_arg(path: Path) -> str:
    """CLI-safe spelling of a tessdata folder, or a clear error."""
    safe = cli_safe_path(path)
    if safe is None:
        raise OperationError("The OCR language folder's path contains characters the OCR engine cannot read "
                             f"('{path}'). Move the language files to a folder with a plain (ASCII) name.",
                             code="tessdata_path")
    return safe
