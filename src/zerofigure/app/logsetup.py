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


def redact(text: str) -> str:
    return _SECRET_RE.sub(lambda m: m.group(1) + "'***'", text)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            red = redact(msg)
            if red != msg:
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
