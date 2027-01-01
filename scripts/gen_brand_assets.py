"""Generate the raster brand assets (Phase 10 B5) from config.product_name().

Outputs into frontend/assets/:
  - apple-touch-icon.png (180×180)  — the home-screen icon iOS asks for
  - og-card.png          (1200×630) — the link-preview card 企业微信/social
                                       scrapers read from the OG tags

Rerun after changing PRODUCT_NAME / PRODUCT_TAGLINE in .env:
    .venv/bin/python scripts/gen_brand_assets.py
Pillow and numpy — no network. The CJK tagline uses the bundled report font
(assets/fonts/NotoSansSC-Regular.ttf), the same file the PDF renderer ships.
"""
import math
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent_team import config  # noqa: E402

OUT_DIR = os.path.join(ROOT, "frontend", "assets")
CJK_FONT = os.path.join(ROOT, "assets", "fonts", "NotoSansSC-Regular.ttf")

# The colours of frontend/ui.css.
NIGHT = (4, 6, 13)            # --night   #04060d
INK = (238, 243, 255)         # --star    #eef3ff
MUTED = (169, 181, 207)       # --dim     #a9b5cf
ACCENT = (157, 192, 255)      # --air     #9dc0ff


def _font(size):
    return ImageFont.truetype(CJK_FONT, size)


def _mark(size, stroke):
    """The mark: a curve and the line that touches it (the same shapes as in frontend/index.html,
    drawn on a 40-unit square). Drawn four times too large and made smaller, for smooth edges."""
    unit = size * 4 / 40
    big = Image.new("RGBA", (size * 4, size * 4), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    pen = round(stroke * unit)

    def dot(x, y, colour):
        d.ellipse([x * unit - pen / 2, y * unit - pen / 2, x * unit + pen / 2, y * unit + pen / 2],
                  fill=colour)

    # The arc through (5.6, 39) and (38, 9.3) with radius 29, as SVG's "A29 29 0 0 1" draws it.
    (x1, y1), (x2, y2), r = (5.6, 38.4), (37.8, 9.3), 29
    dx, dy = x2 - x1, y2 - y1
    half = math.hypot(dx, dy) / 2
    away = math.sqrt(max(0, r * r - half * half))
    cx, cy = (x1 + x2) / 2 - dy / (2 * half) * away, (y1 + y2) / 2 + dx / (2 * half) * away
    start, end = math.atan2(y1 - cy, x1 - cx), math.atan2(y2 - cy, x2 - cx)
    if end < start:
        end += 2 * math.pi
    for n in range(401):
        t = start + (end - start) * n / 400
        dot(cx + r * math.cos(t), cy + r * math.sin(t), INK + (255,))
    for n in range(401):
        dot(2.6 + 32.9 * n / 400, 19 - 15.3 * n / 400, ACCENT + (255,))
    return big.resize((size, size), Image.LANCZOS)


def _sky(w, h):
    """The edge of the Earth at sunrise and the line that touches it: a still, plainer version of
    the planet behind the pages (frontend/planet/globe.js)."""
    y, x = np.mgrid[0:h, 0:w]
    q = np.stack([x / h, 1 - y / h], axis=-1)
    along = np.array([-0.313, 0.950])                     # from the centre to the touching point
    touch, radius = np.array([w / h * 0.86, 0.35]), 1.75
    v = q - (touch - along * radius)
    length = np.hypot(v[..., 0], v[..., 1])
    d = length - radius
    off = np.arccos(np.clip((v @ along) / length, -1, 1)) * radius
    sun, wide = np.exp(-off * 2.6), np.exp(-off * 1.05)
    out, up, down = d > 0, np.maximum(d, 0), np.maximum(-d, 0)
    light = np.zeros((h, w, 3)) + np.array([.012, .018, .036])
    for colour, amount in (
            ((.16, .36, .95), out * np.exp(-up * 7) * wide * .62),
            ((.32, .60, 1.0), out * np.exp(-up * 22) * wide * .85),
            ((.80, .92, 1.0), out * np.exp(-up * 95) * (sun * 1.1 + .10)),
            ((.10, .26, .72), ~out * np.exp(-down * 16) * wide * .8),
            ((.55, .76, 1.0), ~out * np.exp(-down * 70) * sun * .9)):
        light += amount[..., None] * np.array(colour)
    e = q - touch
    across, beside = np.abs(e @ along), np.abs(e @ np.array([along[1], -along[0]]))
    r = np.hypot(e[..., 0], e[..., 1])
    light += (np.exp(-across * h / 1.4) * np.exp(-beside * .85) * .95)[..., None] * np.array([.78, .90, 1])
    light += (np.exp(-r * 85) * 1.8 + np.exp(-r * 11) * .55)[..., None] * np.array([.8, .9, 1])
    light = light / (1 + light * .22)
    return Image.fromarray((np.clip(light, 0, 1) * 255).round().astype("uint8"), "RGB")


def touch_icon(path, size=180):
    # iOS rounds the corners itself, so the night fills the whole canvas.
    icon = Image.new("RGB", (size, size), NIGHT)
    mark = _mark(round(size * .66), stroke=3)
    icon.paste(mark, (round(size * .17), round(size * .17)), mark)
    icon.save(path)


def og_card(path, w=1200, h=630):
    img = _sky(w, h)
    d = ImageDraw.Draw(img)
    mark = _mark(76, stroke=2.6)
    img.paste(mark, (84, 78), mark)
    d.text((182, 76), config.product_name(), font=_font(54), fill=INK)
    d.text((84, 232), "你睡着的时候，", font=_font(76), fill=INK)
    d.text((84, 334), "店铺在对岸开着。", font=_font(76), fill=INK)
    d.text((84, 500), config.product_tagline(), font=_font(34), fill=MUTED)
    img.save(path)


if __name__ == "__main__":
    os.makedirs(OUT_DIR, exist_ok=True)
    touch_icon(os.path.join(OUT_DIR, "apple-touch-icon.png"))
    og_card(os.path.join(OUT_DIR, "og-card.png"))
    print("wrote", os.path.join(OUT_DIR, "apple-touch-icon.png"))
    print("wrote", os.path.join(OUT_DIR, "og-card.png"))
