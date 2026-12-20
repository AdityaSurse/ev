"""Generate EV blue neural orb icons and logo using Pillow (no external artwork).

Outputs:
- frontend/public/favicon.ico
- frontend/public/pwa-192x192.png
- frontend/public/pwa-512x512.png
- frontend/public/apple-touch-icon.png
- assets/ev-logo.png
"""

from __future__ import annotations

import math
import os
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "frontend" / "public"
ASSETS = ROOT / "assets"

NIGHT = (5, 11, 24)       # #050B18
PANEL = (11, 30, 63)      # #0B1E3F
DEEP = (0, 96, 223)       # #0060DF
PRIMARY = (10, 132, 255)  # #0A84FF
ACCENT = (90, 200, 250)   # #5AC8FA
ICE = (230, 242, 255)     # #E6F2FF


def _load_font(px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/System/Library/Fonts/SFNSDisplay.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/Menlo.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, px)
            except OSError:
                continue
    return ImageFont.load_default(px)


def render_ev_icon(size: int, with_label: bool = True, transparent_bg: bool = False) -> Image.Image:
    """Render a crisp blue neural orb with optional 'EV' label underneath."""
    scale = 2
    S = size * scale
    if transparent_bg:
        img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    else:
        img = Image.new("RGBA", (S, S), (*NIGHT, 255))
        bg = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        bd = ImageDraw.Draw(bg)
        bd.ellipse(
            (S * 0.08, S * 0.08, S * 0.92, S * 0.92),
            fill=(*PANEL, 210),
        )
        img.alpha_composite(bg.filter(ImageFilter.GaussianBlur(S * 0.14)))

    cx = S / 2
    cy = S * (0.39 if with_label else 0.50)
    R = S * (0.255 if with_label else 0.36)

    # Soft outer halo
    halo = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    hd = ImageDraw.Draw(halo)
    hd.ellipse((cx - R * 1.45, cy - R * 1.45, cx + R * 1.45, cy + R * 1.45), fill=(*DEEP, 95))
    hd.ellipse((cx - R * 1.05, cy - R * 1.05, cx + R * 1.05, cy + R * 1.05), fill=(*PRIMARY, 165))
    img.alpha_composite(halo.filter(ImageFilter.GaussianBlur(S * 0.08)))

    # Orbital rings
    rings = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rings)
    rd.ellipse(
        (cx - R * 1.18, cy - R * 1.18, cx + R * 1.18, cy + R * 1.18),
        outline=(*PRIMARY, 140),
        width=max(2, round(S * 0.006)),
    )
    rd.arc(
        (cx - R * 1.32, cy - R * 1.32, cx + R * 1.32, cy + R * 1.32),
        start=20,
        end=145,
        fill=(*ACCENT, 200),
        width=max(2, round(S * 0.008)),
    )
    rd.arc(
        (cx - R * 1.32, cy - R * 1.32, cx + R * 1.32, cy + R * 1.32),
        start=210,
        end=310,
        fill=(*PRIMARY, 175),
        width=max(2, round(S * 0.007)),
    )
    img.alpha_composite(rings)

    # Neural node web inside the sphere
    rnd = random.Random(2026)
    pts: list[tuple[float, float, float]] = []
    for _ in range(54):
        z = rnd.uniform(-1, 1)
        theta = rnd.uniform(0, 2 * math.pi)
        rad = R * (0.28 + 0.70 * (rnd.random() ** 0.55))
        rxy = math.sqrt(max(0.0, 1.0 - z * z))
        x = cx + rad * rxy * math.cos(theta)
        y = cy + rad * rxy * math.sin(theta)
        pts.append((x, y, (z + 1.0) / 2.0))

    web = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    wd = ImageDraw.Draw(web)
    for i, (x1, y1, d1) in enumerate(pts):
        for j in range(i + 1, len(pts)):
            x2, y2, d2 = pts[j]
            dist = math.hypot(x2 - x1, y2 - y1)
            if dist < R * 0.55:
                depth = (d1 + d2) * 0.5
                alpha = int((1.0 - dist / (R * 0.55)) * (65 + 150 * depth))
                col = ACCENT if depth > 0.65 else PRIMARY
                wd.line((x1, y1, x2, y2), fill=(*col, alpha), width=max(1, round(S * 0.004)))
    for x, y, depth in pts:
        pr = max(2.0, S * (0.004 + 0.005 * depth))
        col = ICE if depth > 0.78 else (ACCENT if depth > 0.45 else PRIMARY)
        wd.ellipse((x - pr, y - pr, x + pr, y + pr), fill=(*col, int(130 + 125 * depth)))
    img.alpha_composite(web)

    # Glowing sphere rim & core
    core = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    cd = ImageDraw.Draw(core)
    cd.ellipse(
        (cx - R, cy - R, cx + R, cy + R),
        outline=(*ACCENT, 190),
        width=max(2, round(S * 0.008)),
    )
    cd.ellipse(
        (cx - R * 0.46, cy - R * 0.46, cx + R * 0.46, cy + R * 0.46),
        fill=(*ACCENT, 130),
    )
    cd.ellipse(
        (cx - R * 0.24, cy - R * 0.24, cx + R * 0.24, cy + R * 0.24),
        fill=(*ICE, 235),
    )
    img.alpha_composite(core.filter(ImageFilter.GaussianBlur(S * 0.03)))

    sharp = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sharp)
    sd.ellipse(
        (cx - R * 0.14, cy - R * 0.14, cx + R * 0.14, cy + R * 0.14),
        fill=(*ICE, 255),
    )
    img.alpha_composite(sharp)

    # "EV" label underneath
    if with_label:
        font = _load_font(round(S * 0.155))
        ty = S * 0.84
        glow_txt = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        gt = ImageDraw.Draw(glow_txt)
        gt.text((cx, ty), "EV", font=font, fill=(*PRIMARY, 200), anchor="mm")
        img.alpha_composite(glow_txt.filter(ImageFilter.GaussianBlur(S * 0.025)))
        td = ImageDraw.Draw(img)
        td.text((cx, ty), "EV", font=font, fill=(*ICE, 255), anchor="mm")

    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    PUBLIC.mkdir(parents=True, exist_ok=True)
    ASSETS.mkdir(parents=True, exist_ok=True)

    logo = render_ev_icon(512, with_label=True, transparent_bg=False)
    logo.save(ASSETS / "ev-logo.png")
    print("Wrote", ASSETS / "ev-logo.png")

    logo.save(PUBLIC / "pwa-512x512.png")
    logo.resize((192, 192), Image.LANCZOS).save(PUBLIC / "pwa-192x192.png")
    logo.resize((180, 180), Image.LANCZOS).save(PUBLIC / "apple-touch-icon.png")

    fav_base = render_ev_icon(256, with_label=False, transparent_bg=True)
    fav_base.save(
        PUBLIC / "favicon.ico",
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print("Wrote public icons (favicon.ico, pwa-192x192.png, pwa-512x512.png, apple-touch-icon.png)")


if __name__ == "__main__":
    main()
