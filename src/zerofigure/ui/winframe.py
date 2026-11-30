"""Native Windows integration for the custom (frameless) window.

The window keeps the standard ``WS_THICKFRAME | WS_CAPTION`` styles so Windows still provides
Aero Snap, Snap Layouts (hover on the maximise button on Windows 11), native minimise/maximise
animations, multi-monitor/DPI behaviour and the DWM shadow.  ``WM_NCCALCSIZE`` removes the
visible non-client frame and ``WM_NCHITTEST`` maps our own title bar regions to native hit
codes.  Rounded corners and the dark/light frame attributes come from DWM on Windows 11.
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

IS_WIN = os.name == "nt"

WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
WM_NCMOUSEMOVE = 0x00A0
WM_NCLBUTTONDOWN = 0x00A1
WM_NCLBUTTONUP = 0x00A2
WM_NCLBUTTONDBLCLK = 0x00A3
WM_NCMOUSELEAVE = 0x02A2
WM_MOUSELEAVE = 0x02A3

HTCLIENT, HTCAPTION, HTMAXBUTTON = 1, 2, 9
HTLEFT, HTRIGHT, HTTOP, HTTOPLEFT, HTTOPRIGHT, HTBOTTOM, HTBOTTOMLEFT, HTBOTTOMRIGHT = 10, 11, 12, 13, 14, 15, 16, 17

GWL_STYLE = -16
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_SYSMENU = 0x00080000
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x1, 0x2, 0x4, 0x10, 0x20


class MARGINS(ctypes.Structure):
    _fields_ = [("cxLeftWidth", ctypes.c_int), ("cxRightWidth", ctypes.c_int),
                ("cyTopHeight", ctypes.c_int), ("cyBottomHeight", ctypes.c_int)]


class NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [("rgrc", wintypes.RECT * 3), ("lppos", ctypes.c_void_p)]


def _user32():
    u = ctypes.windll.user32
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    return u


def windows_build() -> int:
    try:
        return sys.getwindowsversion().build
    except Exception:
        return 0


def setup_native_frame(hwnd: int, dark: bool) -> bool:
    if not IS_WIN:
        return False
    try:
        u = _user32()
        style = u.GetWindowLongPtrW(hwnd, GWL_STYLE)
        style |= WS_THICKFRAME | WS_CAPTION | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU
        u.SetWindowLongPtrW(hwnd, GWL_STYLE, style)
        dwm = ctypes.windll.dwmapi
        m = MARGINS(1, 1, 1, 1)
        dwm.DwmExtendFrameIntoClientArea(wintypes.HWND(hwnd), ctypes.byref(m))
        apply_frame_theme(hwnd, dark)
        if windows_build() >= 22000:
            pref = ctypes.c_int(2)  # DWMWCP_ROUND
            dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 33, ctypes.byref(pref), ctypes.sizeof(pref))
        u.SetWindowPos(wintypes.HWND(hwnd), None, 0, 0, 0, 0,
                       SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
        return True
    except Exception:
        return False


def apply_frame_theme(hwnd: int, dark: bool, border_rgb: tuple[int, int, int] | None = None) -> None:
    if not IS_WIN:
        return
    try:
        dwm = ctypes.windll.dwmapi
        val = ctypes.c_int(1 if dark else 0)
        dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 20, ctypes.byref(val), ctypes.sizeof(val))
        if border_rgb is not None and windows_build() >= 22000:
            r, g, b = border_rgb
            colorref = ctypes.c_uint(r | (g << 8) | (b << 16))
            dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 34, ctypes.byref(colorref), ctypes.sizeof(colorref))
    except Exception:
        pass


def frame_thickness(hwnd: int) -> tuple[int, int]:
    try:
        u = ctypes.windll.user32
        dpi = u.GetDpiForWindow(wintypes.HWND(hwnd)) or 96
        SM_CXSIZEFRAME, SM_CYSIZEFRAME, SM_CXPADDEDBORDER = 32, 33, 92
        pad = u.GetSystemMetricsForDpi(SM_CXPADDEDBORDER, dpi)
        return (u.GetSystemMetricsForDpi(SM_CXSIZEFRAME, dpi) + pad, u.GetSystemMetricsForDpi(SM_CYSIZEFRAME, dpi) + pad)
    except Exception:
        return (8, 8)


def is_maximized(hwnd: int) -> bool:
    try:
        return bool(ctypes.windll.user32.IsZoomed(wintypes.HWND(hwnd)))
    except Exception:
        return False


def msg_from(message) -> wintypes.MSG:
    return wintypes.MSG.from_address(int(message))


def handle_nccalcsize(hwnd: int, msg: wintypes.MSG) -> tuple[bool, int]:
    if msg.wParam:
        if is_maximized(hwnd):
            params = NCCALCSIZE_PARAMS.from_address(msg.lParam)
            fx, fy = frame_thickness(hwnd)
            r = params.rgrc[0]
            r.left += fx
            r.right -= fx
            r.top += fy
            r.bottom -= fy
        return True, 0
    return True, 0


class TaskbarProgress:
    """ITaskbarList3 progress on the taskbar button (raw COM vtable calls via ctypes)."""

    TBPF_NOPROGRESS, TBPF_INDETERMINATE, TBPF_NORMAL, TBPF_ERROR, TBPF_PAUSED = 0, 1, 2, 4, 8

    def __init__(self):
        self._ptr = None
        if not IS_WIN:
            return
        try:
            ole32 = ctypes.windll.ole32
            ole32.CoInitialize(None)

            class GUID(ctypes.Structure):
                _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16), ("d3", ctypes.c_uint16),
                            ("d4", ctypes.c_ubyte * 8)]

            def guid(s: str) -> GUID:
                g = GUID()
                ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
                return g
            clsid = guid("{56FDF344-FD6D-11d0-958A-006097C9A090}")
            iid = guid("{ea1afb91-9e28-4b86-90e9-9e9f8a5eefaf}")
            ptr = ctypes.c_void_p()
            hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(ptr))
            if hr != 0 or not ptr.value:
                return
            self._ptr = ptr
            self._call(3, ctypes.HRESULT)  # HrInit
        except Exception:
            self._ptr = None

    def _call(self, index: int, restype, *args, argtypes=()):
        vtbl = ctypes.cast(self._ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])
        return fn(self._ptr, *args)

    def set_state(self, hwnd: int, state: int) -> None:
        if self._ptr is None:
            return
        try:
            self._call(10, ctypes.HRESULT, wintypes.HWND(hwnd), state, argtypes=(wintypes.HWND, ctypes.c_int))
        except Exception:
            pass

    def set_value(self, hwnd: int, done: int, total: int) -> None:
        if self._ptr is None:
            return
        try:
            self._call(9, ctypes.HRESULT, wintypes.HWND(hwnd), ctypes.c_ulonglong(done), ctypes.c_ulonglong(total),
                       argtypes=(wintypes.HWND, ctypes.c_ulonglong, ctypes.c_ulonglong))
        except Exception:
            pass


def set_app_user_model_id(app_id: str) -> None:
    if not IS_WIN:
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(app_id))
    except Exception:
        pass
