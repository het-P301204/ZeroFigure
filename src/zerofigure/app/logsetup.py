"""Logging configuration with secret redaction.

Logs are written locally only (rotating files under the data directory).  A filter scrubs
anything that looks like a password/secret assignment so that plaintext passwords can never
reach a log file even if a developer accidentally logs a parameter dictionary.
"""
from __future__ import annotations

import logging
import logging.handlers
import re

_SECRET_RE = re.compile(
    r"(?i)(['\"]?(?:password|passwd|pwd|user_password|owner_password|p12_password|passphrase|secret|token)['\"]?\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^,\s}]+)")


# Absolute file paths reveal document names and folder structure; logs keep only "<path>.ext".
_WIN_PATH_RE = re.compile(r"(?i)(?:\\\\\?\\)?(?:[a-z]:\\|\\\\[^\\\s'\"]+\\)[^'\"\r\n<>|*?]*?(\.[a-z0-9]{1,5})?(?=['\"\r\n,)]|\s*$|\s+(?:failed|could|is|was|not)\b)")
_POSIX_PATH_RE = re.compile(r"(?<![\w.])/(?:Users|home|private|var|tmp|Volumes)/[^'\"\r\n]*?(\.[A-Za-z0-9]{1,5})?(?=['\"\r\n,)]|\s*$)")


def redact(text: str) -> str:
    text = _SECRET_RE.sub(lambda m: m.group(1) + "'***'", text)
    text = _WIN_PATH_RE.sub(lambda m: "<path>" + (m.group(1) or ""), text)
    text = _POSIX_PATH_RE.sub(lambda m: "<path>" + (m.group(1) or ""), text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            if record.exc_info:          # tracebacks quote exception messages that may contain paths
                import traceback
                msg = msg + "\n" + "".join(traceback.format_exception(*record.exc_info, limit=12))
                record.exc_info = None
                record.exc_text = None
            red = redact(msg)
            record.msg = red
            record.args = ()
        except Exception:
            pass
        return True


def _handler(filename: str) -> logging.Handler:
    from zerofigure.app.paths import log_dir
    h = logging.handlers.RotatingFileHandler(log_dir() / filename, maxBytes=1_000_000, backupCount=3,
                                             encoding="utf-8", delay=True)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
    h.addFilter(RedactingFilter())
    return h


def setup_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if any(getattr(h, "_zf", False) for h in root.handlers):
        return
    try:
        h = _handler("zerofigure.log")
        h._zf = True  # type: ignore[attr-defined]
        root.addHandler(h)
    except Exception:
        pass
    root.setLevel(level)


def setup_worker_logging() -> None:
    root = logging.getLogger()
    try:
        h = _handler("worker.log")
        root.addHandler(h)
        root.setLevel(logging.WARNING)
    except Exception:
        pass
