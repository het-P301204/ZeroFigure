"""Windows DPAPI protection for the few optional sensitive settings.

Data protected with ``CryptProtectData`` can only be decrypted by the same Windows user
on the same machine.  Used only when the user opts in (e.g. remembering a certificate
password).  On non-Windows platforms the functions refuse rather than storing plaintext.
"""
from __future__ import annotations

import base64
import os


def _blob_cls():
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
    return DATA_BLOB


def protect(plaintext: str) -> str:
    if os.name != "nt":
        raise RuntimeError("Protected storage is only available on Windows.")
    import ctypes
    DATA_BLOB = _blob_cls()
    data = plaintext.encode("utf-8")
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    CRYPTPROTECT_UI_FORBIDDEN = 0x01
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(blob_in), "ZeroFigure", None, None, None,
                                                  CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out)):
        raise OSError("CryptProtectData failed")
    try:
        raw = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)
    return base64.b64encode(raw).decode("ascii")


def unprotect(token: str) -> str:
    if os.name != "nt":
        raise RuntimeError("Protected storage is only available on Windows.")
    import ctypes
    DATA_BLOB = _blob_cls()
    raw = base64.b64decode(token.encode("ascii"))
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0x01,
                                                    ctypes.byref(blob_out)):
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)
