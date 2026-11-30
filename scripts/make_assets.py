"""Generate ZeroFigure branding assets from the vector brand definition.

Outputs (assets/branding):
  zerofigure-mark.svg / -mark-light.svg / -mark-mono.svg   compact brand marks
  zerofigure-logo-dark.svg / -logo-light.svg              mark + wordmark
  zerofigure-animated.svg                                 SMIL animated logo (offline, no JS)
  zerofigure.ico                                          16–256 px Windows icon
  zerofigure-256.png, zerofigure-1024.png                 raster masters
  installer-wizard*.bmp / installer-small*.bmp           Inno Setup artwork (100%/150%/200%)
Also exports the navigation/UI icon set to assets/icons/*.svg.
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PIL import Image  # noqa: E402
from PySide6.QtCore import QByteArray, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter  # noqa: E402
from PySide6.QtSvg import QSvgRenderer  # noqa: E402

from zerofigure.components.brand import MINT, TILE_DARK, TILE_EDGE, mark_svg, paint_mark  # noqa: E402
from zerofigure.components.icons import export_all  # noqa: E402

OUT = ROOT / "assets" / "branding"
WORD = ("<text x='{x}' y='{y}' font-family='Segoe UI Variable Display, Segoe UI, Inter, Arial, sans-serif' "
        "font-weight='600' font-size='{s}' fill='{c}'>ZeroFigure</text>")


def logo_svg(text_color: str, tile: str | None, mark: str) -> str:
    inner = mark_svg(tile, mark, TILE_EDGE if tile else None).replace('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">', "").replace("</svg>", "")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 64" width="260" height="64">'
            f'<g transform="translate(4 4) scale(2.333)">{inner}</g>'
            + WORD.format(x=76, y=43, s=30, c=text_color) + "</svg>")


ANIMATED = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="256" height="256">
  <rect x="0.75" y="0.75" width="22.5" height="22.5" rx="6" fill="{tile}" stroke="{edge}" stroke-width="0.5"/>
  <ellipse cx="12" cy="12" rx="6.4" ry="3.8" fill="none" stroke="{mint}" stroke-width="2.4"
           stroke-dasharray="34" stroke-dashoffset="34" stroke-linecap="round">
    <animate attributeName="stroke-dashoffset" from="34" to="0" dur="0.7s" begin="0.1s" fill="freeze"
             calcMode="spline" keySplines="0.2 0.8 0.2 1" keyTimes="0;1"/>
  </ellipse>
  <g fill="none" stroke="{mint}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" opacity="0">
    <path d="M9.6 1.6L12 3.3l2.4-1.7M9.6 22.4L12 20.7l2.4 1.7">
      <animate attributeName="d" from="M9.6 1.6L12 3.3l2.4-1.7M9.6 22.4L12 20.7l2.4 1.7"
               to="M9.6 3.6L12 5.3l2.4-1.7M9.6 20.4L12 18.7l2.4 1.7" dur="0.5s" begin="0.35s" fill="freeze"/>
    </path>
    <animate attributeName="opacity" from="0" to="0.85" dur="0.4s" begin="0.35s" fill="freeze"/>
  </g>
</svg>
"""


def render_svg(svg: str, size: int) -> QImage:
    r = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r.render(p, QRectF(0, 0, size, size))
    p.end()
    return img


def to_pil(img: QImage) -> Image.Image:
    from PySide6.QtCore import QBuffer
    buf = QBuffer()
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return Image.open(io.BytesIO(bytes(buf.data()))).convert("RGBA")


def wizard_image(w: int, h: int) -> Image.Image:
    img = QImage(w, h, QImage.Format.Format_RGB32)
    img.fill(QColor("#101216"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = w / 164.0
    # quiet accent stripes suggesting compressed layers
    for i, a in enumerate((26, 40, 60)):
        c = QColor(MINT)
        c.setAlpha(a)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(22 * s, h * 0.80 + i * 9 * s, (120 - i * 22) * s, 3 * s), 1.5 * s, 1.5 * s)
    paint_mark(p, QRectF((w - 76 * s) / 2, h * 0.24, 76 * s, 76 * s), tile=True, mark=MINT, tile_color="#151A1F")
    f = QFont("Segoe UI Variable Display")
    f.setPixelSize(int(17 * s))
    f.setWeight(QFont.Weight.DemiBold)
    p.setFont(f)
    p.setPen(QColor("#F5F5F5"))
    p.drawText(QRectF(0, h * 0.24 + 84 * s, w, 26 * s), Qt.AlignmentFlag.AlignCenter, "ZeroFigure")
    f.setPixelSize(int(9.5 * s))
    f.setWeight(QFont.Weight.Normal)
    p.setFont(f)
    p.setPen(QColor("#969DA9"))
    p.drawText(QRectF(0, h * 0.24 + 108 * s, w, 18 * s), Qt.AlignmentFlag.AlignCenter, "Less Size. Same Substance.")
    p.end()
    return to_pil(img).convert("RGB")


def small_image(n: int) -> Image.Image:
    img = QImage(n, n, QImage.Format.Format_RGB32)
    img.fill(QColor("#FFFFFF"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    paint_mark(p, QRectF(n * 0.06, n * 0.06, n * 0.88, n * 0.88), tile=True, mark=MINT)
    p.end()
    return to_pil(img).convert("RGB")


def main() -> None:
    _app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "zerofigure-mark.svg").write_text(mark_svg(TILE_DARK, MINT, TILE_EDGE), encoding="utf-8")
    (OUT / "zerofigure-mark-light.svg").write_text(mark_svg("#FFFFFF", "#17A866", "#E1E4E9"), encoding="utf-8")
    (OUT / "zerofigure-mark-mono.svg").write_text(mark_svg(None, "#000000", None), encoding="utf-8")
    (OUT / "zerofigure-logo-dark.svg").write_text(logo_svg("#F5F5F5", TILE_DARK, MINT), encoding="utf-8")
    (OUT / "zerofigure-logo-light.svg").write_text(logo_svg("#121417", "#FFFFFF", "#17A866"), encoding="utf-8")
    (OUT / "zerofigure-animated.svg").write_text(ANIMATED.format(tile=TILE_DARK, edge=TILE_EDGE, mint=MINT),
                                                 encoding="utf-8")
    sizes = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
    frames = []
    for s in sizes:
        svg = mark_svg(TILE_DARK, MINT, TILE_EDGE, chevrons=s >= 32)
        frames.append(to_pil(render_svg(svg, s)))
    frames[-1].save(OUT / "zerofigure.ico", format="ICO", sizes=[(s, s) for s in sizes], append_images=frames[:-1])
    to_pil(render_svg(mark_svg(TILE_DARK, MINT, TILE_EDGE), 256)).save(OUT / "zerofigure-256.png")
    to_pil(render_svg(mark_svg(TILE_DARK, MINT, TILE_EDGE), 1024)).save(OUT / "zerofigure-1024.png")
    for scale, (w, h), n in ((100, (164, 314), 55), (150, (246, 459), 83), (200, (328, 628), 110)):
        wizard_image(w, h).save(OUT / f"installer-wizard-{scale}.bmp")
        small_image(n).save(OUT / f"installer-small-{scale}.bmp")
    count = export_all(str(ROOT / "assets" / "icons"))
    print(f"branding written to {OUT}; {count} icons exported")


if __name__ == "__main__":
    main()
