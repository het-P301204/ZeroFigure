"""Logs must not contain passwords or document paths/names."""
import logging

from zerofigure.app.logsetup import RedactingFilter, redact


def test_windows_paths_removed():
    s = redact(r"Task t1 (compress) failed: could not open 'C:\Users\Jane\Documents\Merger agreement.pdf'")
    assert "Jane" not in s and "Merger agreement" not in s and "<path>.pdf" in s


def test_unc_and_long_paths_removed():
    assert "server" not in redact(r"error at \\server\share\HR\salary.xlsx")
    s = redact(r"file \\?\D:\very\long\folder\secret plan.pdf could not be read")
    assert "secret plan" not in s


def test_posix_paths_removed():
    s = redact("failed: '/Users/jane/Desktop/passport scan.pdf'")
    assert "jane" not in s and "passport" not in s


def test_passwords_removed():
    s = redact("params={'user_password': 'Hunter2!', 'input': 'x'}")
    assert "Hunter2" not in s


def test_filter_redacts_traceback_text():
    rec = logging.LogRecord("t", logging.ERROR, __file__, 1, "Task failed: %s", (r"C:\Users\a\b\tax return.pdf",), None)
    try:
        raise ValueError(r"cannot open D:\Clients\Acme\contract.pdf")
    except ValueError:
        import sys
        rec.exc_info = sys.exc_info()
    RedactingFilter().filter(rec)
    out = rec.getMessage()
    assert "tax return" not in out and "Acme" not in out and "contract" not in out
    assert "ValueError" in out
