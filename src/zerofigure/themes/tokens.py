"""ZeroFigure design tokens - the single source of truth for the visual language.

Every colour, type size, spacing step, radius, shadow and motion timing used by the UI is
defined here.  Components never hard-code visual values; they read ``theme.p`` (palette)
and the constants below.  Light and dark palettes are designed independently (light is not
an inversion of dark): the accent is deepened for contrast on white surfaces, borders are
cooler and shadows softer.
"""
from __future__ import annotations

from dataclasses import dataclass, fields


@dataclass(frozen=True)
class Palette:
    name: str
    # surfaces
    bg: str
    sidebar: str
    surface: str
    surface_2: str        # hover / raised inside surface
    surface_3: str        # pressed / inset wells
    elevated: str         # popovers, modals, toasts
    border: str
    border_strong: str
    divider: str
    # text
    text: str
    text_2: str
    text_3: str
    text_disabled: str
    # brand
    accent: str           # fills (primary buttons, active indicators)
    accent_hover: str
    accent_pressed: str
    accent_fg: str        # accent used as foreground on surfaces (icons, links, numbers)
    on_accent: str        # text/icons placed on accent fills
    accent_soft: str      # translucent accent wash (rgba)
    accent_line: str      # translucent accent stroke (rgba)
    # semantic
    success: str
    success_soft: str
    warning: str
    warning_soft: str
    error: str
    error_soft: str
    info: str
    info_soft: str
    # effects
    shadow: str           # rgba
    shadow_strong: str
    overlay: str          # modal scrim
    focus: str
    selection: str
    titlebar_close_hover: str
    # charts (derived from brand - sequential mint + neutrals)
    chart: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


DARK = Palette(
    name="dark",
    bg="#101216", sidebar="#17191E", surface="#1C1F25", surface_2="#23272E", surface_3="#14161A",
    elevated="#24282F", border="#30353E", border_strong="#40464F", divider="#262A31",
    text="#F5F5F5", text_2="#969DA9", text_3="#7F8794", text_disabled="#4C525B",   # text_3 ≥ 4.5:1 on surface
    accent="#6DE2A5", accent_hover="#86EBB7", accent_pressed="#58CF91", accent_fg="#6DE2A5",
    on_accent="#07140D", accent_soft="rgba(109,226,165,0.12)", accent_line="rgba(109,226,165,0.42)",
    success="#6DE2A5", success_soft="rgba(109,226,165,0.13)",
    warning="#FBBF24", warning_soft="rgba(251,191,36,0.13)",
    error="#F87171", error_soft="rgba(248,113,113,0.13)",
    info="#8AB4FF", info_soft="rgba(138,180,255,0.13)",
    shadow="rgba(0,0,0,0.34)", shadow_strong="rgba(0,0,0,0.55)", overlay="rgba(6,7,9,0.62)",
    focus="#6DE2A5", selection="rgba(109,226,165,0.28)", titlebar_close_hover="#C42B1C",
    # categorical chart order validated (lightness, chroma, CVD ΔE≥8, normal ΔE≥15, contrast) on #1C1F25
    chart=("#2FA56D", "#5A8CEE", "#C2861F", "#A37AE6", "#D7648D", "#5B626D"),
)

LIGHT = Palette(
    name="light",
    bg="#F3F4F6", sidebar="#EBEDF0", surface="#FFFFFF", surface_2="#F5F6F8", surface_3="#ECEEF1",
    elevated="#FFFFFF", border="#E1E4E9", border_strong="#C9CED6", divider="#ECEEF1",
    text="#121417", text_2="#5A6371", text_3="#646C78", text_disabled="#B4BAC3",   # text_3 ≥ 4.5:1 on white & sidebar
    accent="#34CC88", accent_hover="#2CBD7C", accent_pressed="#22A86C", accent_fg="#0C8A52",
    on_accent="#04150C", accent_soft="rgba(23,168,102,0.10)", accent_line="rgba(23,168,102,0.45)",
    success="#0F8A55", success_soft="rgba(15,138,85,0.10)",
    warning="#B26B00", warning_soft="rgba(214,140,0,0.12)",
    error="#D23C3C", error_soft="rgba(210,60,60,0.10)",
    info="#2F6FD6", info_soft="rgba(47,111,214,0.10)",
    shadow="rgba(16,24,40,0.08)", shadow_strong="rgba(16,24,40,0.16)", overlay="rgba(18,20,23,0.32)",
    focus="#0C8A52", selection="rgba(23,168,102,0.20)", titlebar_close_hover="#C42B1C",
    # categorical chart order validated on #FFFFFF (all six checks pass); last entry = neutral "Other"
    chart=("#16A063", "#3369D6", "#B87400", "#9B4DCC", "#D9455F", "#A3AAB5"),
)


class Font:
    """Typography scale (logical pixels; Qt scales for DPI)."""
    # Windows first, then macOS (SF Pro when installed, Helvetica Neue ships with every Mac).
    # Windows first, then macOS, then the common Linux desktop fonts (Kali/Debian/Ubuntu/Fedora).
    FAMILY_CANDIDATES = ("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI", "SF Pro Text", "Helvetica Neue",
                         "Inter", "Noto Sans", "Ubuntu", "Cantarell", "DejaVu Sans", "Liberation Sans", "Arial")
    DISPLAY_CANDIDATES = ("Segoe UI Variable Display", "Segoe UI Variable", "Segoe UI", "SF Pro Display",
                          "Helvetica Neue", "Inter", "Noto Sans", "Ubuntu", "Cantarell", "DejaVu Sans", "Arial")
    MONO_CANDIDATES = ("Cascadia Mono", "Cascadia Code", "Consolas", "SF Mono", "Menlo", "Monaco", "Noto Sans Mono",
                       "Ubuntu Mono", "DejaVu Sans Mono", "Liberation Mono", "Courier New")

    DISPLAY = 34      # hero numbers
    METRIC = 26       # stat-card numbers
    TITLE = 22        # screen titles
    SECTION = 15      # section headings
    CARD_TITLE = 13.5
    BODY = 13
    BODY_SMALL = 12
    CAPTION = 11.5
    OVERLINE = 10.5   # uppercase group labels
    MONO = 12

    REGULAR = 400
    MEDIUM = 500
    SEMIBOLD = 600
    BOLD = 700


class Space:
    XXS = 2
    XS = 4
    S = 6
    SM = 8
    M = 12
    ML = 16
    L = 20
    XL = 24
    XXL = 32
    XXXL = 40
    PAGE = 28      # page content inset


class Radius:
    BADGE = 7
    INPUT = 11
    BUTTON = 12
    NAV = 10
    CARD = 16
    CARD_LG = 22
    MODAL = 22
    DROPZONE = 22
    TOOLTIP = 9
    THUMB = 10
    PILL = 999
    WINDOW = 8


class Size:
    TITLEBAR = 44
    SIDEBAR_EXPANDED = 236
    SIDEBAR_COLLAPSED = 68
    NAV_ITEM = 36
    BUTTON = 38
    BUTTON_SMALL = 30
    INPUT = 38
    ICON = 18
    ICON_SMALL = 16
    ICON_NAV = 18


class Motion:
    """Durations (ms) and easing names. Scaled by the user's motion preference at runtime."""
    HOVER = 130
    PRESS = 100
    STATE = 180
    SIDEBAR = 260
    SCREEN = 280
    MODAL = 300
    TOAST = 320
    COMPLETE = 720
    COUNTER = 900
    STAGGER_STEP = 45
    # spring (for travelling indicators): stiffness / damping ratio (critically-damped-ish)
    SPRING_STIFFNESS = 520.0
    SPRING_DAMPING = 0.86


class Elevation:
    """Shadow presets: (blur radius, y offset, palette shadow key)."""
    CARD = (22, 4, "shadow")
    CARD_HOVER = (30, 8, "shadow")
    POPOVER = (36, 12, "shadow_strong")
    MODAL = (56, 18, "shadow_strong")
