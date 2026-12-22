#!/usr/bin/env python3
"""Draw the pushnote mark and write every icon asset.

The mark: a rounded "note" tile (warm charcoal, one tighter corner like a page) holding three
amber voice bars — the quick voice note. Recording swaps the bars for one lit dot.
The tray icon is a dedicated tray-size variant: a charcoal tile framed in bright amber with
amber bars when idle, and a lit amber tile carrying a charcoal dot while recording — so it
reads on dark and light panels alike while keeping the same page-tile silhouette.

Run from anywhere:  python3 overlay/packaging/icons/generate.py
Outputs (next to this script):
  hicolor/scalable/apps/pushnote.svg                      full-colour app icon
  hicolor/scalable/apps/pushnote-tray.svg                 full-colour tray icon (idle)
  hicolor/scalable/apps/pushnote-tray-recording.svg       full-colour tray icon (recording)
  hicolor/png/<size>x<size>/apps/pushnote.png             full-colour renders, 16..512
  tray/pushnote-tray-{idle,recording}-{22,44}.png         tray pixmaps (embedded in the binary)
  preview/*.png                                           panels for reviewing the icons

Needs numpy and Pillow. Geometry lives in a 24-unit box so the SVG and the rasteriser draw
the same mark.
"""

from __future__ import annotations

import math
import os

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
APP_PNG_SIZES = [16, 22, 24, 32, 48, 64, 128, 256, 512]

# ---------------------------------------------------------------- colour


def oklch_to_srgb(L: float, C: float, h: float) -> tuple[float, float, float]:
    """OKLCH -> sRGB (0..1). The palette stays in gamut, so no chroma mapping is needed."""
    a = C * math.cos(math.radians(h))
    b = C * math.sin(math.radians(h))
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    l, m, s = l_**3, m_**3, s_**3
    r = +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    bl = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s

    def enc(x: float) -> float:
        x = min(max(x, 0.0), 1.0)
        return 12.92 * x if x <= 0.0031308 else 1.055 * x ** (1 / 2.4) - 0.055

    return enc(r), enc(g), enc(bl)


def hex_of(L: float, C: float, h: float) -> str:
    r, g, b = oklch_to_srgb(L, C, h)
    return "#{:02x}{:02x}{:02x}".format(round(r * 255), round(g * 255), round(b * 255))


TILE_TOP = oklch_to_srgb(0.305, 0.012, 70.0)
TILE_BOTTOM = oklch_to_srgb(0.185, 0.008, 70.0)
AMBER = oklch_to_srgb(0.82, 0.145, 78.0)
AMBER_BRIGHT = oklch_to_srgb(0.875, 0.14, 83.0)
AMBER_GLOW = oklch_to_srgb(0.82, 0.15, 78.0)
WHITE = (1.0, 1.0, 1.0)
BLACK = (0.0, 0.0, 0.0)
PANEL_DARK = (28, 29, 32)  # Breeze Dark panel
PANEL_LIGHT = (239, 240, 241)  # Breeze panel

# Tray palette: the app mark's warm charcoal + tungsten amber, pushed so the tile itself reads
# on a dark panel and the light panel still gets a crisp colour edge.
TRAY_AMBER = oklch_to_srgb(0.845, 0.155, 80.0)
TRAY_AMBER_HOT = oklch_to_srgb(0.89, 0.145, 84.0)
TRAY_AMBER_LOW = oklch_to_srgb(0.805, 0.155, 76.0)
TRAY_CHARCOAL = oklch_to_srgb(0.225, 0.02, 65.0)
TRAY_TILE_TOP = oklch_to_srgb(0.315, 0.014, 70.0)
TRAY_TILE_BOTTOM = oklch_to_srgb(0.195, 0.01, 70.0)

# ---------------------------------------------------------------- geometry (24-unit box)

TILE = dict(cx=12.0, cy=12.0, hw=10.8, hh=10.8, r=6.6, r_br=3.4)
# Tray variant: the same page-tile 0.5 units smaller so a 1.5-unit frame fits inside the 24 box
# (11.8 units from centre; nothing is clipped at 22 px). The frame is amber around the charcoal
# tile while idle, and charcoal around the lit amber tile while recording.
TRAY_TILE = dict(cx=12.0, cy=12.0, hw=10.3, hh=10.3, r=6.2, r_br=3.2)
TRAY_FRAME = 1.5

# (centre x, half height, half width, tone)
BARS = [
    (7.8, 2.5, 1.2, "amber"),
    (12.0, 5.8, 1.2, "bright"),
    (16.2, 3.8, 1.2, "amber"),
]
# Tray bars: a touch wider than the app mark so three bars stay distinct at 22 px.
TRAY_BARS = [
    (7.7, 2.7, 1.35, "amber"),
    (12.0, 6.1, 1.35, "bright"),
    (16.3, 4.1, 1.35, "amber"),
]
DOT_RADIUS = 4.4
TRAY_DOT_RADIUS = 4.7

# ---------------------------------------------------------------- signed distance fields


def sd_round_rect(X, Y, cx, cy, hw, hh, r, r_br=None):
    """Rounded box; the bottom-right corner may take its own radius (the "page" corner)."""
    r_br = r if r_br is None else r_br
    dx = np.abs(X - cx)
    dy = np.abs(Y - cy)
    rr = np.where((X >= cx) & (Y >= cy), r_br, r)
    qx = dx - (hw - rr)
    qy = dy - (hh - rr)
    return (
        np.sqrt(np.maximum(qx, 0.0) ** 2 + np.maximum(qy, 0.0) ** 2)
        + np.minimum(np.maximum(qx, qy), 0.0)
        - rr
    )


def sd_circle(X, Y, cx, cy, r):
    return np.sqrt((X - cx) ** 2 + (Y - cy) ** 2) - r


def sd_bar(X, Y, cx, half_h, half_w):
    return sd_round_rect(X, Y, cx, 12.0, half_w, half_h, half_w)


def grid(size: int):
    scale = size / 24.0
    idx = (np.arange(size, dtype=np.float64) + 0.5) / scale
    X, Y = np.meshgrid(idx, idx)
    return X, Y, scale


def edge_cover(dist, scale: float):
    """Analytic coverage of a signed distance (design units) to a 1-pixel edge."""
    return np.clip(0.5 - dist * scale, 0.0, 1.0)


class Canvas:
    """Straight-alpha RGBA buffer painted in source-over order."""

    def __init__(self, size: int):
        self.size = size
        self.X, self.Y, self.scale = grid(size)
        self.rgb = np.zeros((size, size, 3))
        self.a = np.zeros((size, size))

    def cover(self, dist):
        return edge_cover(dist, self.scale)

    def over(self, rgb, alpha):
        alpha = np.clip(alpha, 0.0, 1.0)
        src = np.asarray(rgb, dtype=np.float64)
        if src.ndim == 1:
            src = np.broadcast_to(src, (*alpha.shape, 3))
        out_a = alpha + self.a * (1.0 - alpha)
        safe = np.where(out_a > 1e-9, out_a, 1.0)
        self.rgb = (
            src * alpha[..., None] + self.rgb * (self.a * (1.0 - alpha))[..., None]
        ) / safe[..., None]
        self.a = out_a

    def rgba8(self):
        out = np.zeros((self.size, self.size, 4), dtype=np.uint8)
        out[..., :3] = np.round(np.clip(self.rgb, 0, 1) * 255).astype(np.uint8)
        out[..., 3] = np.round(np.clip(self.a, 0, 1) * 255).astype(np.uint8)
        return out


# ---------------------------------------------------------------- the mark


def draw_mark(canvas: Canvas, recording: bool) -> None:
    """Full-colour tile mark. `recording` swaps the voice bars for one lit dot."""
    X, Y = canvas.X, canvas.Y
    tile_a = canvas.cover(sd_round_rect(X, Y, **TILE))

    # Thin dark edge around the tile, so it separates from light panels and wallpapers.
    grown = sd_round_rect(
        X,
        Y,
        12.0,
        12.0,
        TILE["hw"] + 0.8,
        TILE["hh"] + 0.8,
        TILE["r"] + 0.8,
        TILE["r_br"] + 0.8,
    )
    canvas.over(BLACK, np.clip(canvas.cover(grown) - tile_a, 0.0, 1.0) * 0.30)

    # Tile: warm charcoal, a touch lighter at the top.
    t = np.clip((Y - (12.0 - TILE["hh"])) / (2 * TILE["hh"]), 0.0, 1.0)[..., None]
    grad = np.array(TILE_TOP) * (1.0 - t) + np.array(TILE_BOTTOM) * t
    canvas.over(grad, tile_a)

    # Soft sheen just inside the top edge.
    band = np.abs(
        sd_round_rect(
            X,
            Y,
            12.0,
            12.0,
            TILE["hw"] - 0.95,
            TILE["hh"] - 0.95,
            TILE["r"] - 0.95,
            TILE["r_br"] - 0.9,
        )
    )
    sheen = canvas.cover(band - 0.5) * np.clip(1.0 - Y / 12.5, 0.0, 1.0) ** 2 * 0.22
    canvas.over(WHITE, sheen * tile_a)

    if recording:
        # One lit dot with a soft halo and a thin ring: the mark is recording.
        halo = (
            np.exp(-np.maximum(sd_circle(X, Y, 12.0, 12.0, DOT_RADIUS), 0.0) / 2.6)
            * 0.30
        )
        canvas.over(AMBER_GLOW, halo * tile_a)
        ring = np.abs(sd_circle(X, Y, 12.0, 12.0, DOT_RADIUS + 1.7)) - 0.45
        canvas.over(AMBER, canvas.cover(ring) * 0.55 * tile_a)
        canvas.over(
            AMBER_BRIGHT, canvas.cover(sd_circle(X, Y, 12.0, 12.0, DOT_RADIUS)) * tile_a
        )
    else:
        for cx, half_h, _half_w, _tone in BARS:
            glow = (
                np.exp(
                    -((X - cx) ** 2 / (2 * 2.9**2))
                    - ((Y - 12.0) ** 2 / (2 * (half_h + 2.6) ** 2))
                )
                * 0.11
            )
            canvas.over(AMBER_GLOW, glow * tile_a)
        for cx, half_h, half_w, tone in BARS:
            colour = AMBER_BRIGHT if tone == "bright" else AMBER
            canvas.over(colour, canvas.cover(sd_bar(X, Y, cx, half_h, half_w)) * tile_a)


def draw_tray_mark(canvas: Canvas, recording: bool) -> None:
    """Tray-size mark: charcoal tile inside an amber frame with bars (idle), or a lit amber
    tile inside a charcoal frame with one dot (recording). Flat and high-contrast: no glow."""
    X, Y = canvas.X, canvas.Y
    t = TRAY_TILE
    frame = sd_round_rect(
        X,
        Y,
        12.0,
        12.0,
        t["hw"] + TRAY_FRAME,
        t["hh"] + TRAY_FRAME,
        t["r"] + TRAY_FRAME,
        t["r_br"] + TRAY_FRAME,
    )
    canvas.over(TRAY_CHARCOAL if recording else TRAY_AMBER, canvas.cover(frame))

    tile_a = canvas.cover(sd_round_rect(X, Y, **t))
    top, bottom = (
        (TRAY_AMBER_HOT, TRAY_AMBER_LOW)
        if recording
        else (TRAY_TILE_TOP, TRAY_TILE_BOTTOM)
    )
    k = np.clip((Y - (12.0 - t["hh"])) / (2 * t["hh"]), 0.0, 1.0)[..., None]
    canvas.over(np.array(top) * (1.0 - k) + np.array(bottom) * k, tile_a)

    band = np.abs(
        sd_round_rect(
            X,
            Y,
            12.0,
            12.0,
            t["hw"] - 0.9,
            t["hh"] - 0.9,
            t["r"] - 0.9,
            t["r_br"] - 0.85,
        )
    )
    sheen = (
        canvas.cover(band - 0.5)
        * np.clip(1.0 - Y / 12.5, 0.0, 1.0) ** 2
        * (0.16 if recording else 0.10)
    )
    canvas.over(WHITE, sheen * tile_a)

    if recording:
        canvas.over(
            TRAY_CHARCOAL,
            canvas.cover(sd_circle(X, Y, 12.0, 12.0, TRAY_DOT_RADIUS)) * tile_a,
        )
    else:
        for cx, half_h, half_w, tone in TRAY_BARS:
            colour = TRAY_AMBER_HOT if tone == "bright" else TRAY_AMBER
            canvas.over(colour, canvas.cover(sd_bar(X, Y, cx, half_h, half_w)) * tile_a)


def mark_png(size: int, recording: bool = False) -> Image.Image:
    canvas = Canvas(size)
    draw_mark(canvas, recording)
    return Image.fromarray(canvas.rgba8(), "RGBA")


def tray_mark_png(size: int, recording: bool = False) -> Image.Image:
    canvas = Canvas(size)
    draw_tray_mark(canvas, recording)
    return Image.fromarray(canvas.rgba8(), "RGBA")


# ---------------------------------------------------------------- SVG sources

TILE_PATH = (
    "M 7.8 1.2 H 16.2 A 6.6 6.6 0 0 1 22.8 7.8 V 19.4 A 3.4 3.4 0 0 1 19.4 22.8 "
    "H 7.8 A 6.6 6.6 0 0 1 1.2 16.2 V 7.8 A 6.6 6.6 0 0 1 7.8 1.2 Z"
)


def tile_path(hw: float, hh: float, r: float, r_br: float) -> str:
    """Rounded note-tile outline: three corners radius `r`, the bottom-right `r_br`."""
    left, top, right, bottom = 12.0 - hw, 12.0 - hh, 12.0 + hw, 12.0 + hh
    n = lambda v: f"{v:.2f}".rstrip("0").rstrip(".")
    return (
        f"M {n(left + r)} {n(top)} H {n(right - r)} A {n(r)} {n(r)} 0 0 1 {n(right)} {n(top + r)} "
        f"V {n(bottom - r_br)} A {n(r_br)} {n(r_br)} 0 0 1 {n(right - r_br)} {n(bottom)} "
        f"H {n(left + r)} A {n(r)} {n(r)} 0 0 1 {n(left)} {n(bottom - r)} "
        f"V {n(top + r)} A {n(r)} {n(r)} 0 0 1 {n(left + r)} {n(top)} Z"
    )


def app_svg() -> str:
    top, bottom = hex_of(0.305, 0.012, 70.0), hex_of(0.185, 0.008, 70.0)
    amber, bright = hex_of(0.82, 0.145, 78.0), hex_of(0.875, 0.14, 83.0)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24">',
        "  <title>Pushnote</title>",
        "  <defs>",
        '    <linearGradient id="tile" x1="0" y1="0" x2="0" y2="1">',
        f'      <stop offset="0" stop-color="{top}"/>',
        f'      <stop offset="1" stop-color="{bottom}"/>',
        "    </linearGradient>",
        '    <linearGradient id="sheen" x1="0" y1="0" x2="0" y2="1">',
        '      <stop offset="0" stop-color="#ffffff" stop-opacity="0.16"/>',
        '      <stop offset="0.42" stop-color="#ffffff" stop-opacity="0"/>',
        "    </linearGradient>",
        '    <radialGradient id="glow" cx="0.5" cy="0.5" r="0.5">',
        f'      <stop offset="0" stop-color="{amber}" stop-opacity="0.30"/>',
        f'      <stop offset="1" stop-color="{amber}" stop-opacity="0"/>',
        "    </radialGradient>",
        '    <clipPath id="clip">',
        '      <path d="M 7.8 1.2 H 16.2 A 6.6 6.6 0 0 1 22.8 7.8 V 19.4 A 3.4 3.4 0 0 1 19.4 22.8 H 7.8 A 6.6 6.6 0 0 1 1.2 16.2 V 7.8 A 6.6 6.6 0 0 1 7.8 1.2 Z"/>',
        "    </clipPath>",
        "  </defs>",
        '  <rect x="0.4" y="0.4" width="23.2" height="23.2" rx="7.4" fill="#000000" fill-opacity="0.30"/>',
        f'  <path d="{TILE_PATH}" fill="url(#tile)"/>',
        '  <g clip-path="url(#clip)">',
        '    <rect x="1.2" y="1.2" width="21.6" height="21.6" fill="url(#sheen)"/>',
        '    <ellipse cx="12" cy="12" rx="9" ry="8.5" fill="url(#glow)"/>',
    ]
    for cx, half_h, half_w, tone in BARS:
        fill = bright if tone == "bright" else amber
        lines.append(
            f'    <rect x="{cx - half_w:.2f}" y="{12.0 - half_h:.2f}" width="{2 * half_w:.2f}" '
            f'height="{2 * half_h:.2f}" rx="{half_w:.2f}" fill="{fill}"/>'
        )
    lines += ["  </g>", "</svg>", ""]
    return "\n".join(lines)


def tray_svg(recording: bool) -> str:
    """Vector twin of the tray mark: the same colours and geometry as `draw_tray_mark`."""
    inner = tile_path(
        TRAY_TILE["hw"], TRAY_TILE["hh"], TRAY_TILE["r"], TRAY_TILE["r_br"]
    )
    outer = tile_path(
        TRAY_TILE["hw"] + TRAY_FRAME,
        TRAY_TILE["hh"] + TRAY_FRAME,
        TRAY_TILE["r"] + TRAY_FRAME,
        TRAY_TILE["r_br"] + TRAY_FRAME,
    )
    amber = hex_of(0.845, 0.155, 80.0)
    hot = hex_of(0.89, 0.145, 84.0)
    charcoal = hex_of(0.225, 0.02, 65.0)
    if recording:
        frame = charcoal
        top, bottom = hex_of(0.89, 0.145, 84.0), hex_of(0.805, 0.155, 76.0)
        sheen_opacity = "0.16"
    else:
        frame = amber
        top, bottom = hex_of(0.315, 0.014, 70.0), hex_of(0.195, 0.01, 70.0)
        sheen_opacity = "0.10"
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24">',
        f"  <title>{'Pushnote tray (recording)' if recording else 'Pushnote tray'}</title>",
        "  <defs>",
        '    <linearGradient id="tile" x1="0" y1="0" x2="0" y2="1">',
        f'      <stop offset="0" stop-color="{top}"/>',
        f'      <stop offset="1" stop-color="{bottom}"/>',
        "    </linearGradient>",
        '    <linearGradient id="sheen" x1="0" y1="0" x2="0" y2="1">',
        f'      <stop offset="0" stop-color="#ffffff" stop-opacity="{sheen_opacity}"/>',
        '      <stop offset="0.42" stop-color="#ffffff" stop-opacity="0"/>',
        "    </linearGradient>",
        '    <clipPath id="clip">',
        f'      <path d="{inner}"/>',
        "    </clipPath>",
        "  </defs>",
        f'  <path d="{outer}" fill="{frame}"/>',
        f'  <path d="{inner}" fill="url(#tile)"/>',
        '  <g clip-path="url(#clip)">',
        '    <rect x="1.7" y="1.7" width="20.6" height="20.6" fill="url(#sheen)"/>',
        "  </g>",
    ]
    if recording:
        lines.append(
            f'  <circle cx="12" cy="12" r="{TRAY_DOT_RADIUS:.1f}" fill="{charcoal}"/>'
        )
    else:
        for cx, half_h, half_w, tone in TRAY_BARS:
            fill = hot if tone == "bright" else amber
            lines.append(
                f'  <rect x="{cx - half_w:.2f}" y="{12.0 - half_h:.2f}" width="{2 * half_w:.2f}" '
                f'height="{2 * half_h:.2f}" rx="{half_w:.2f}" fill="{fill}"/>'
            )
    lines += ["</svg>", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- outputs


def save_png(img: Image.Image, *parts: str) -> str:
    path = os.path.join(HERE, *parts)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img.save(path, optimize=True)
    return path


def write_text(text: str, *parts: str) -> str:
    path = os.path.join(HERE, *parts)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def preview_panel(width: int, height: int, bg: tuple[int, int, int]) -> Image.Image:
    return Image.new("RGBA", (width, height), bg + (255,))


def main() -> None:
    written: list[str] = []

    written.append(write_text(app_svg(), "hicolor", "scalable", "apps", "pushnote.svg"))
    written.append(
        write_text(tray_svg(False), "hicolor", "scalable", "apps", "pushnote-tray.svg")
    )
    written.append(
        write_text(
            tray_svg(True),
            "hicolor",
            "scalable",
            "apps",
            "pushnote-tray-recording.svg",
        )
    )

    for size in APP_PNG_SIZES:
        written.append(
            save_png(
                mark_png(size),
                "hicolor",
                "png",
                f"{size}x{size}",
                "apps",
                "pushnote.png",
            )
        )

    # Tray pixmaps embedded in the binary (22 px and 44 px @2x): the tray variant of the mark,
    # colour and all, so no host needs a matching icon theme to draw it.
    for size in (22, 44):
        written.append(
            save_png(
                tray_mark_png(size, False), "tray", f"pushnote-tray-idle-{size}.png"
            )
        )
        written.append(
            save_png(
                tray_mark_png(size, True),
                "tray",
                f"pushnote-tray-recording-{size}.png",
            )
        )

    # Review panel: tray marks at 22/24 px and their 44 px @2x images, plus the app icon for
    # comparison, on dark and light panels.
    for name, bg, ink in (
        ("dark", PANEL_DARK, (239, 240, 241)),
        ("light", PANEL_LIGHT, (35, 38, 41)),
    ):
        panel = preview_panel(720, 296, bg)
        draw = ImageDraw.Draw(panel)
        items = [
            (tray_mark_png(22, False), "tray idle 22"),
            (tray_mark_png(22, True), "tray rec 22"),
            (tray_mark_png(24, False), "tray idle 24"),
            (tray_mark_png(24, True), "tray rec 24"),
            (tray_mark_png(44, False), "tray idle 44"),
            (tray_mark_png(44, True), "tray rec 44"),
            (mark_png(22, False), "app icon 22"),
        ]
        x = 18
        for img, text in items:
            panel.alpha_composite(img, (x, 26))
            draw.text((x, 80), text, fill=ink + (255,))
            x += max(img.size[0] + 20, 92)
        x = 18
        y = 138
        for size in (64, 48, 32, 24, 16):
            img = mark_png(size)
            panel.alpha_composite(img, (x, y + (64 - size) // 2))
            draw.text((x, y + 72), str(size), fill=ink + (255,))
            x += size + 18
        draw.text(
            (x + 10, y + 26),
            "app icon at small sizes (for comparison)",
            fill=ink + (255,),
        )
        strip_y = y + 106
        draw.text(
            (18, strip_y - 16),
            "tray icons at native 22 px, in a row:",
            fill=ink + (255,),
        )
        sx = 18
        for recording in (False, True, False, True):
            panel.alpha_composite(tray_mark_png(22, recording), (sx, strip_y))
            sx += 34
        written.append(save_png(panel, "preview", f"tray-and-sizes-{name}.png"))

    app256 = Image.open(
        os.path.join(HERE, "hicolor", "png", "256x256", "apps", "pushnote.png")
    ).convert("RGBA")
    for name, bg in (("dark", PANEL_DARK), ("light", PANEL_LIGHT)):
        panel = preview_panel(360, 320, bg)
        panel.alpha_composite(app256, (52, 32))
        written.append(save_png(panel, "preview", f"app-256-on-{name}.png"))

    for path in written:
        print(os.path.relpath(path, HERE))


if __name__ == "__main__":
    main()
