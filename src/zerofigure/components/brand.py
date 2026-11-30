"""ZeroFigure brand mark.

Concept: a numeral zero ("figure") squeezed into a compact oval between two inward chevrons - 
compression with precision, nothing removed.  Drawn on a 24-unit grid so it scales from the
16 px window icon to the 256 px installer artwork.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen

from zerofigure.themes.theme import qcolor

TILE_DARK = "#121519"
TILE_EDGE = "#2A3038"
MINT = "#6DE2A5"


def mark_svg(tile: str | None = TILE_DARK, mark: str = MINT, edge: str | None = TILE_EDGE, chevrons: bool = True) -> str:
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">']
    if tile:
        stroke = f' stroke="{edge}" stroke-width="0.5"' if edge else ""
        parts.append(f'<rect x="0.75" y="0.75" width="22.5" height="22.5" rx="6" fill="{tile}"{stroke}/>')
    parts.append(f'<ellipse cx="12" cy="12" rx="6.4" ry="3.8" fill="none" stroke="{mark}" stroke-width="2.4"/>')
    if chevrons:
        parts.append(f'<path d="M9.6 3.6L12 5.3l2.4-1.7M9.6 20.4L12 18.7l2.4 1.7" fill="none" stroke="{mark}" '
                     f'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" opacity="0.85"/>')
    parts.append("</svg>")
    return "".join(parts)


def oval_path() -> QPainterPath:
    p = QPainterPath()
    p.addEllipse(QPointF(12, 12), 6.4, 3.8)
    return p


def paint_mark(p: QPainter, rect: QRectF, *, tile: bool = True, mark: QColor | str = MINT, tile_color: str = TILE_DARK,
               draw: float = 1.0, chevrons: float = 1.0) -> None:
    """Paint the mark into ``rect``. ``draw`` (0..1) trims the oval stroke for the animated logo;
    ``chevrons`` (0..1) controls the inward chevrons' approach + opacity."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = min(rect.width(), rect.height()) / 24.0
    p.translate(rect.center().x() - 12 * s, rect.center().y() - 12 * s)
    p.scale(s, s)
    mc = qcolor(mark) if isinstance(mark, str) else mark
    if tile:
        p.setPen(QPen(qcolor(TILE_EDGE), 0.5))
        p.setBrush(qcolor(tile_color))
        p.drawRoundedRect(QRectF(0.75, 0.75, 22.5, 22.5), 6, 6)
    path = oval_path()
    pen = QPen(mc, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    if draw < 0.999:
        pen.setStyle(Qt.PenStyle.CustomDashLine)
        total = path.length() / 2.4
        pen.setDashPattern([max(0.001, total * draw), total + 4])
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    if chevrons > 0.001:
        off = (1 - chevrons) * 2.2
        c = QColor(mc)
        c.setAlphaF(0.85 * chevrons)
        p.setPen(QPen(c, 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPolyline([QPointF(9.6, 3.6 - off), QPointF(12, 5.3 - off), QPointF(14.4, 3.6 - off)])
        p.drawPolyline([QPointF(9.6, 20.4 + off), QPointF(12, 18.7 + off), QPointF(14.4, 20.4 + off)])
    p.restore()
