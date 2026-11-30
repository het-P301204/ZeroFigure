"""ZeroFigure icon set - original 24×24 stroke icons drawn for this product.

Geometry rules: 24 px grid, 1.6 px stroke (scaled), round caps and joins, 2-2.5 px corner
radii, optical size ~17 px.  Icons are recoloured at render time (``{c}`` placeholder) and
rendered via QtSvg at the device pixel ratio, so they stay crisp at every Windows scale.
"""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_DOC = "M13.5 3.5H7A1.5 1.5 0 0 0 5.5 5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8.5z"
_FOLD = "M13.5 3.5v3.8a1.2 1.2 0 0 0 1.2 1.2h3.8"
_SHIELD = "M12 3.5l7 2.8v5.4c0 4.4-3 7.6-7 8.8-4-1.2-7-4.4-7-8.8V6.3z"

ICONS: dict[str, str] = {
    # navigation
    "dashboard": '<rect x="3.5" y="3.5" width="7" height="7.5" rx="2"/><rect x="13.5" y="3.5" width="7" height="4.5" rx="1.8"/>'
                 '<rect x="13.5" y="11" width="7" height="9.5" rx="2"/><rect x="3.5" y="14" width="7" height="6.5" rx="2"/>',
    "compress": f'<path d="{_DOC}"/><path d="{_FOLD}"/><path d="M12 9.6v2.6M10.4 10.8l1.6 1.6 1.6-1.6"/>'
                '<path d="M12 18.2v-2.6M10.4 17l1.6-1.6 1.6 1.6"/>',
    "batch": '<rect x="8" y="3.5" width="12" height="14" rx="2"/><path d="M5 7.5v11a2 2 0 0 0 2 2h9.5"/>'
             '<path d="M11 8h6M11 11h6M11 14h3.5"/>',
    "merge": '<path d="M6.5 3.5v3c0 3.4 5.5 4.6 5.5 8v6"/><path d="M17.5 3.5v3c0 3.4-5.5 4.6-5.5 8"/>'
             '<path d="M9 17.8l3 2.9 3-2.9"/>',
    "split": '<path d="M12 3.5v6c0 3.4-5.5 4.6-5.5 8v3"/><path d="M12 9.5c0 3.4 5.5 4.6 5.5 8v3"/>'
             '<path d="M3.8 18.3l2.7 2.4 2.7-2.4M14.8 18.3l2.7 2.4 2.7-2.4"/>',
    "organize": '<rect x="3.5" y="3.5" width="7" height="8" rx="1.6"/><rect x="13.5" y="3.5" width="7" height="8" rx="1.6"/>'
                '<rect x="3.5" y="14" width="7" height="6.5" rx="1.6"/><path d="M13.5 17.3h6.5M17.7 14.9l2.4 2.4-2.4 2.4"/>',
    "convert": '<path d="M4 8.5h14l-3.6-3.6"/><path d="M20 15.5H6l3.6 3.6"/>',
    "ocr": '<path d="M4 8.2V6.2a2.2 2.2 0 0 1 2.2-2.2h2M15.8 4h2a2.2 2.2 0 0 1 2.2 2.2v2M20 15.8v2a2.2 2.2 0 0 1-2.2 2.2h-2'
           'M8.2 20h-2A2.2 2.2 0 0 1 4 17.8v-2"/><path d="M8 9.5h8M8 12.2h8M8 14.9h5"/>',
    "watermark": '<path d="M12 3.5c3.2 4 5.6 7.2 5.6 10.3a5.6 5.6 0 0 1-11.2 0c0-3.1 2.4-6.3 5.6-10.3z"/>'
                 '<path d="M9.4 14.4a2.7 2.7 0 0 0 2.6 2.6"/>',
    "repair": '<rect x="2.8" y="8.6" width="18.4" height="6.8" rx="3.4" transform="rotate(-45 12 12)"/>'
              '<path d="M10.6 12h.01M13.4 12h.01M12 10.6h.01M12 13.4h.01"/>',
    "protect": '<rect x="5" y="10.5" width="14" height="10" rx="2.6"/><path d="M8 10.5V8a4 4 0 0 1 8 0v2.5"/><path d="M12 14.4v2.2"/>',
    "unlock": '<rect x="5" y="10.5" width="14" height="10" rx="2.6"/><path d="M8 10.5V8a4 4 0 0 1 7.7-1.6"/><path d="M12 14.4v2.2"/>',
    "redact": '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M7.8 8.6h8.4"/>'
              '<rect x="7.3" y="11.6" width="9.4" height="4" rx="1.1" fill="{c}" stroke="none"/>',
    "metadata": '<path d="M3.5 12.2V5.5a2 2 0 0 1 2-2h6.7l8.3 8.3a2 2 0 0 1 0 2.8l-6 6a2 2 0 0 1-2.8 0z"/>'
                '<circle cx="8.3" cy="8.3" r="1.3"/>',
    "signature": '<path d="M3.5 16.5c2.5 0 3.4-8.2 5.9-8.2 2 0 .1 6.6 2.1 6.6 1.5 0 2-2.8 3.5-2.8 1.2 0 1.3 1.9 2.6 1.9h2.9"/>'
                 '<path d="M3.5 20.2h17"/>',
    "inspector": '<circle cx="10.5" cy="10.5" r="6.2"/><path d="M15.2 15.2l5.3 5.3"/><path d="M8 9.3h5M8 11.9h3.3"/>',
    "compare": '<rect x="3.5" y="4" width="7.5" height="16" rx="2"/><rect x="13" y="4" width="7.5" height="16" rx="2"/>'
               '<path d="M6 8.8h2.5M6 11.6h2.5M15.5 8.8h2.5M15.5 11.6h2.5"/>',
    "pdfa": '<rect x="3.5" y="4" width="17" height="4.6" rx="1.5"/><path d="M5.2 8.6v9.4a2 2 0 0 0 2 2h9.6a2 2 0 0 0 2-2V8.6"/>'
            '<path d="M10 12.5h4"/>',
    "history": '<path d="M3.8 12a8.2 8.2 0 1 0 2.4-5.8L3.8 8.6"/><path d="M3.8 4.2v4.4h4.4"/><path d="M12 8v4.3l2.8 1.7"/>',
    "settings": '<path d="M4 7h9.2M17.8 7H20M4 17h3.2M11.8 17H20"/><circle cx="15.5" cy="7" r="2.3"/><circle cx="9.5" cy="17" r="2.3"/>',
    "about": '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5"/><path d="M12 7.9h.01"/>',
    # window
    "close": '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
    "minimize": '<path d="M5.5 12h13"/>',
    "maximize": '<rect x="5.5" y="5.5" width="13" height="13" rx="2.2"/>',
    "restore": '<rect x="5.5" y="8.5" width="10" height="10" rx="2"/><path d="M9 5.5h7.5a2 2 0 0 1 2 2V15"/>',
    "sidebar": '<rect x="3.5" y="4.5" width="17" height="15" rx="2.6"/><path d="M9.5 4.5v15"/>',
    # generic
    "chevron-left": '<path d="M14.5 6l-6 6 6 6"/>',
    "chevron-right": '<path d="M9.5 6l6 6-6 6"/>',
    "chevron-down": '<path d="M6 9.5l6 6 6-6"/>',
    "chevron-up": '<path d="M6 14.5l6-6 6 6"/>',
    "arrow-right": '<path d="M5 12h14M13.5 6.5L19 12l-5.5 5.5"/>',
    "arrow-left": '<path d="M19 12H5M10.5 6.5L5 12l5.5 5.5"/>',
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "minus": '<path d="M5 12h14"/>',
    "warning": '<path d="M10.3 4.6L3.4 17a2 2 0 0 0 1.7 3h13.8a2 2 0 0 0 1.7-3L13.7 4.6a2 2 0 0 0-3.4 0z"/>'
               '<path d="M12 9.5v4"/><path d="M12 16.8h.01"/>',
    "error": '<circle cx="12" cy="12" r="8.5"/><path d="M9.2 9.2l5.6 5.6M14.8 9.2l-5.6 5.6"/>',
    "success": '<circle cx="12" cy="12" r="8.5"/><path d="M8.3 12.3l2.6 2.6 4.9-5"/>',
    "info": '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5"/><path d="M12 7.9h.01"/>',
    "folder": '<path d="M3.5 7a2 2 0 0 1 2-2h4l2 2.4h7a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/>',
    "file": f'<path d="{_DOC}"/><path d="{_FOLD}"/>',
    "file-plus": f'<path d="{_DOC}"/><path d="{_FOLD}"/><path d="M12 11.5v6M9 14.5h6"/>',
    "upload": '<path d="M12 15.5V4.5M7.5 9L12 4.5 16.5 9"/><path d="M4.5 15v3a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-3"/>',
    "download": '<path d="M12 4.5v11M7.5 11l4.5 4.5 4.5-4.5"/><path d="M4.5 15v3a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-3"/>',
    "trash": '<path d="M4.5 7h15"/><path d="M9.5 7V5a1.5 1.5 0 0 1 1.5-1.5h2A1.5 1.5 0 0 1 14.5 5v2"/>'
             '<path d="M6.5 7l.8 11.6a2 2 0 0 0 2 1.9h5.4a2 2 0 0 0 2-1.9L17.5 7"/>',
    "rotate-cw": '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5V9H15"/>',
    "rotate-ccw": '<path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3"/><path d="M4.5 4.5V9H9"/>',
    "duplicate": '<rect x="8.5" y="8.5" width="11.5" height="11.5" rx="2.2"/>'
                 '<path d="M15.5 8.5V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7.5a2 2 0 0 0 2 2h2.5"/>',
    "reverse": '<path d="M8 4.5v15M4.5 8L8 4.5 11.5 8"/><path d="M16 19.5v-15M12.5 16l3.5 3.5 3.5-3.5"/>',
    "undo": '<path d="M9 14L4.5 9.5 9 5"/><path d="M4.5 9.5h9.8a5.2 5.2 0 0 1 0 10.4H11"/>',
    "redo": '<path d="M15 14l4.5-4.5L15 5"/><path d="M19.5 9.5H9.7a5.2 5.2 0 0 0 0 10.4H13"/>',
    "play": '<path d="M8 5.5v13l10.5-6.5z"/>',
    "pause": '<path d="M9 5.5v13M15 5.5v13"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="2.2"/>',
    "retry": '<path d="M4.5 12a7.5 7.5 0 0 1 13-5.1L19.5 9"/><path d="M19.5 4.5V9H15"/>'
             '<path d="M19.5 12a7.5 7.5 0 0 1-13 5.1L4.5 15"/><path d="M4.5 19.5V15H9"/>',
    "external": '<path d="M13.5 4.5h6v6"/><path d="M19.5 4.5L11 13"/>'
                '<path d="M17.5 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8.5a2 2 0 0 1 2-2h4"/>',
    "eye": '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="3"/>',
    "eye-off": '<path d="M4 4l16 16"/><path d="M9.9 5.8A9.6 9.6 0 0 1 12 5.5c6 0 9.5 6.5 9.5 6.5a16.9 16.9 0 0 1-2.6 3.4'
               'M6.6 6.9C3.9 8.6 2.5 12 2.5 12S6 18.5 12 18.5a9 9 0 0 0 4.6-1.3"/><path d="M10 10.1a3 3 0 0 0 4 4"/>',
    "search": '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/>',
    "sun": '<circle cx="12" cy="12" r="3.8"/><path d="M12 2.8v2M12 19.2v2M2.8 12h2M19.2 12h2M5.5 5.5l1.4 1.4'
           'M17.1 17.1l1.4 1.4M5.5 18.5l1.4-1.4M17.1 6.9l1.4-1.4"/>',
    "moon": '<path d="M19.5 14.5A8 8 0 0 1 9.5 4.5a8 8 0 1 0 10 10z"/>',
    "monitor": '<rect x="3" y="4.5" width="18" height="12" rx="2.2"/><path d="M9 20h6M12 16.5V20"/>',
    "shield": f'<path d="{_SHIELD}"/>',
    "shield-check": f'<path d="{_SHIELD}"/><path d="M9 12l2.2 2.2L15.5 10"/>',
    "key": '<circle cx="8" cy="15" r="4"/><path d="M10.9 12.1L19.5 3.5M16.5 6.5l2.5 2.5M14 9l2 2"/>',
    "image": '<rect x="3.5" y="4.5" width="17" height="15" rx="2.6"/><circle cx="9" cy="9.5" r="1.7"/>'
             '<path d="M20.5 15.5l-4.6-4.6a1.5 1.5 0 0 0-2.1 0L5 19.5"/>',
    "text": '<path d="M5 6.6V5h14v1.6M12 5v14M9.5 19h5"/>',
    "grid": '<rect x="4" y="4" width="16" height="16" rx="2.6"/><path d="M4 12h16M12 4v16"/>',
    "zoom-in": '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5M8.5 11h5M11 8.5v5"/>',
    "zoom-out": '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5M8.5 11h5"/>',
    "fit-width": '<path d="M3.5 12h17M7 8.5L3.5 12 7 15.5M17 8.5l3.5 3.5-3.5 3.5"/>',
    "fit-page": '<rect x="6" y="3.5" width="12" height="17" rx="2"/><path d="M9.5 9L12 6.5 14.5 9M9.5 15l2.5 2.5 2.5-2.5"/>',
    "fullscreen": '<path d="M4 9V5.5A1.5 1.5 0 0 1 5.5 4H9M15 4h3.5A1.5 1.5 0 0 1 20 5.5V9M20 15v3.5a1.5 1.5 0 0 1-1.5 1.5H15'
                  'M9 20H5.5A1.5 1.5 0 0 1 4 18.5V15"/>',
    "menu": '<path d="M4.5 7h15M4.5 12h15M4.5 17h15"/>',
    "dots": '<circle cx="6" cy="12" r="1.25" fill="{c}"/><circle cx="12" cy="12" r="1.25" fill="{c}"/>'
            '<circle cx="18" cy="12" r="1.25" fill="{c}"/>',
    "drag": '<circle cx="9" cy="6.5" r="1.1" fill="{c}"/><circle cx="15" cy="6.5" r="1.1" fill="{c}"/>'
            '<circle cx="9" cy="12" r="1.1" fill="{c}"/><circle cx="15" cy="12" r="1.1" fill="{c}"/>'
            '<circle cx="9" cy="17.5" r="1.1" fill="{c}"/><circle cx="15" cy="17.5" r="1.1" fill="{c}"/>',
    "layers": '<path d="M12 3.5l8.5 4.5L12 12.5 3.5 8z"/><path d="M3.5 12L12 16.5 20.5 12"/><path d="M3.5 16L12 20.5 20.5 16"/>',
    "target": '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.4" fill="{c}"/>',
    "bolt": '<path d="M13 3.5L5.5 13.5H12l-1 7 7.5-10H12z"/>',
    "diamond": '<path d="M6.5 4.5h11l3 5-8.5 10-8.5-10z"/><path d="M3.5 9.5h17"/>',
    "balance": '<path d="M12 4.5v15M8 19.5h8M4.5 7.5h15"/><path d="M4.5 7.5L2.6 12.6a2.1 2.1 0 0 0 3.8 0z"/>'
               '<path d="M19.5 7.5l-1.9 5.1a2.1 2.1 0 0 0 3.8 0z"/>',
    "minimize-2": '<path d="M4.5 14h5.5v5.5M19.5 10H14V4.5M14 10l6.5-6.5M3.5 20.5L10 14"/>',
    "tune": '<path d="M4 7h9.2M17.8 7H20M4 17h3.2M11.8 17H20"/><circle cx="15.5" cy="7" r="2.3"/><circle cx="9.5" cy="17" r="2.3"/>',
    "drive": '<rect x="3.5" y="13" width="17" height="6.5" rx="2"/><path d="M5.5 13l2.4-7.2A1.5 1.5 0 0 1 9.3 4.8h5.4a1.5 1.5 0 0 1 1.4 1l2.4 7.2"/>'
             '<path d="M7.5 16.3h.01M10.5 16.3h.01"/>',
    "clock": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    "percent": '<path d="M18.5 5.5l-13 13"/><circle cx="7" cy="7" r="2.2"/><circle cx="17" cy="17" r="2.2"/>',
    "sparkle": '<path d="M12 4l1.6 4.4L18 10l-4.4 1.6L12 16l-1.6-4.4L6 10l4.4-1.6z"/>'
               '<path d="M18.5 15.5l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7z"/>',
    "hash": '<path d="M9.5 4.5l-2 15M16.5 4.5l-2 15M5 9h14.5M4.5 15h14.5"/>',
    "certificate": '<rect x="3.5" y="4.5" width="17" height="12" rx="2"/><path d="M7.5 9h9M7.5 12h5"/>'
                   '<circle cx="16.5" cy="16" r="2.5"/><path d="M15.2 18.2l-.7 2.8 2-1 2 1-.7-2.8"/>',
    "region": '<rect x="4" y="5" width="16" height="14" rx="2" stroke-dasharray="3 2.6"/>',
    "list": '<path d="M9 7h11M9 12h11M9 17h11M4.5 7h.01M4.5 12h.01M4.5 17h.01"/>',
    "calendar": '<rect x="4" y="5.5" width="16" height="14.5" rx="2.5"/><path d="M4 10h16M8.5 3.5v4M15.5 3.5v4"/>',
    "gauge": '<path d="M4.5 16.5a8 8 0 1 1 15 0"/><path d="M12 13.6l3.4-3.9"/><circle cx="12" cy="14" r="1.2"/>',
    "page-blank": f'<path d="{_DOC}"/><path d="{_FOLD}"/>',
    "insert": f'<path d="{_DOC}"/><path d="{_FOLD}"/><path d="M8.5 14.5h7M12.5 11.5l3 3-3 3"/>',
    "text-file": f'<path d="{_DOC}"/><path d="{_FOLD}"/><path d="M8.5 12h7M8.5 15h7M8.5 18h4"/>',
    "lock-check": '<rect x="5" y="10.5" width="14" height="10" rx="2.6"/><path d="M8 10.5V8a4 4 0 0 1 8 0v2.5"/>'
                  '<path d="M9.4 15.4l1.8 1.8 3.4-3.4"/>',
    "pen": '<path d="M15.5 4.5l4 4L9 19H5v-4z"/><path d="M13.5 6.5l4 4"/>',
    "cpu": '<rect x="6" y="6" width="12" height="12" rx="2.2"/><rect x="9.5" y="9.5" width="5" height="5" rx="1"/>'
           '<path d="M9.5 3.5V6M14.5 3.5V6M9.5 18v2.5M14.5 18v2.5M3.5 9.5H6M3.5 14.5H6M18 9.5h2.5M18 14.5h2.5"/>',
    "language": '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c2.4 2.4 3.5 5.2 3.5 8.5s-1.1 6.1-3.5 8.5'
                'c-2.4-2.4-3.5-5.2-3.5-8.5s1.1-6.1 3.5-8.5z"/>',
    "context-menu": '<rect x="3.5" y="4.5" width="10" height="15" rx="2"/><path d="M16.5 8h4M16.5 12h4M16.5 16h4"/>',
    "bell": '<path d="M6.5 16.5V11a5.5 5.5 0 0 1 11 0v5.5l1.5 1.5H5z"/><path d="M10 20.5h4"/>',
    "motion": '<path d="M4 12c2.5-6 5.5-6 8 0s5.5 6 8 0"/>',
    "broom": '<path d="M19.5 4.5L12 12"/><path d="M12.8 11.2l-1.9-1.9c-1.8.4-3.6 1.3-5 2.7l-2.4 6.7 2.6 2.6 6.7-2.4c1.4-1.4 2.3-3.2 2.7-5z"/>'
             '<path d="M7.5 15.5l2 2"/>',
}

SVG_TEMPLATE = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{c}" '
                'stroke-width="{w}" stroke-linecap="round" stroke-linejoin="round">{body}</svg>')


def svg_source(name: str, color: str = "#000000", stroke: float = 1.6) -> str:
    body = ICONS.get(name, ICONS["file"]).replace("{c}", color)
    return SVG_TEMPLATE.format(c=color, w=stroke, body=body)


@lru_cache(maxsize=2048)
def _render(name: str, rgba: tuple[int, int, int, int], size: int, dpr: float, stroke: float) -> QPixmap:
    color = "#{:02x}{:02x}{:02x}".format(*rgba[:3])
    renderer = QSvgRenderer(QByteArray(svg_source(name, color, stroke).encode("utf-8")))
    px = max(1, int(round(size * dpr)))
    img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setOpacity(rgba[3] / 255.0)
    renderer.render(p, QRectF(0, 0, px, px))
    p.end()
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(dpr)
    return pm


def pixmap(name: str, color: QColor | str, size: int = 18, dpr: float = 1.0, stroke: float = 1.6) -> QPixmap:
    c = QColor(color) if isinstance(color, str) else color
    return _render(name, (c.red(), c.green(), c.blue(), c.alpha()), int(size), round(float(dpr), 2), stroke)


def icon(name: str, color: QColor | str, size: int = 18) -> QIcon:
    ic = QIcon()
    for dpr in (1.0, 1.25, 1.5, 2.0):
        ic.addPixmap(pixmap(name, color, size, dpr))
    return ic


def paint_icon(painter: QPainter, name: str, rect, color: QColor | str, stroke: float = 1.6) -> None:
    """Draw an icon centred in ``rect`` at the painter device's pixel ratio."""
    dev = painter.device()
    dpr = dev.devicePixelRatioF() if hasattr(dev, "devicePixelRatioF") else 1.0
    size = int(min(rect.width(), rect.height()))
    pm = pixmap(name, color, size, dpr, stroke)
    x = rect.x() + (rect.width() - size) / 2
    y = rect.y() + (rect.height() - size) / 2
    painter.drawPixmap(QRectF(x, y, size, size), pm, QRectF(0, 0, pm.width(), pm.height()))


def export_all(folder: str, color: str = "#F5F5F5") -> int:
    """Write every icon as a standalone SVG (used by the asset build script)."""
    import os
    os.makedirs(folder, exist_ok=True)
    for name in ICONS:
        with open(os.path.join(folder, f"{name}.svg"), "w", encoding="utf-8") as fh:
            fh.write(svg_source(name, color))
    return len(ICONS)


QSize  # re-export guard for type checkers
