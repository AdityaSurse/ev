"""Pilot mode's status pill, drawn with PIL: a dark glass capsule at the top of the
screen with a turning reticle, the step it is on, the time and a scan line.

On macOS: rendered RGBA into a click-through borderless NSWindow (MacPilotPill)
on the main NSApplication thread. On Windows: RGB with KEY colour transparency.
"""

from __future__ import annotations

import functools
import io
import math
import os
from typing import Any

from PIL import Image, ImageDraw, ImageFont

KEY = (1, 2, 3)  # see-through colour on Windows Tk
W, H = 440, 44  # logical size in points (macOS) / px at 100% scale (Windows)
SS = 3  # supersampling
ACCENT = {  # EV blue palette: working/ready blue, done green, stopped/waiting amber
    "busy": (10, 132, 255),
    "done": (46, 229, 157),
    "halt": (255, 159, 10),
}

_FONT_FALLBACKS = {
    "title": (
        "bahnschrift.ttf",
        "/System/Library/Fonts/SFNSDisplay.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ),
    "mono": (
        "CascadiaMono.ttf",
        "/System/Library/Fonts/Menlo.ttc",
        "/System/Library/Fonts/SFNSMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    ),
}


@functools.cache
def _font(kind: str, size: int, variation: str = "") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = _FONT_FALLBACKS.get(kind, (kind,))
    for path in candidates:
        if os.path.sep in path and not os.path.exists(path):
            continue
        try:
            f = ImageFont.truetype(path, size)
            if variation:
                try:
                    f.set_variation_by_name(variation)
                except Exception:
                    pass
            return f
        except OSError:
            continue
    return ImageFont.load_default(size)


def mood(status: str) -> str:
    if status in ("done",):
        return "done"
    if status in ("stopped", "error") or status.startswith("waiting"):
        return "halt"
    return "busy"


def _mix(a: tuple[int, ...], b: tuple[int, ...], t: float) -> tuple[int, ...]:
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b, strict=False))


def _render_core(status: str, step: int, secs: float, tick: int, scale: float) -> tuple[Image.Image, Image.Image]:
    """Render pill RGB content and capsule alpha mask at target size."""
    s = SS * scale
    w, h = round(W * s), round(H * s)
    acc = ACCENT[mood(status)]
    working = mood(status) == "busy" and status not in ("ready", "")
    img = Image.new("RGB", (w, h), KEY)

    grad = Image.new("RGB", (1, h))
    for y in range(h):
        grad.putpixel((0, y), _mix((11, 30, 63), (5, 11, 24), y / h))
    mask = Image.new("L", (w, h), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle((0, 0, w - 1, h - 1), radius=h // 2, fill=255)
    img.paste(grad.resize((w, h)), (0, 0), mask)

    d = ImageDraw.Draw(img)
    u = s
    rim = _mix((40, 56, 86), acc, 0.85 if working else 0.55)
    d.rounded_rectangle(
        (u * 0.5, u * 0.5, w - u * 1.5, h - u * 1.5),
        radius=h // 2,
        outline=rim,
        width=round(u * 1.2),
    )

    cx, cy, r = 24 * u, h / 2, 11 * u
    spin = (tick * 9) % 360 if working else 0
    for q in range(4):
        a = spin + q * 90 + 15
        d.arc((cx - r, cy - r, cx + r, cy + r), a, a + 60, fill=acc, width=round(u * 1.6))
    for q in range(4):
        ang = math.radians(q * 90 + 45)
        x1, y1 = cx + math.cos(ang) * r * 0.55, cy + math.sin(ang) * r * 0.55
        x2, y2 = cx + math.cos(ang) * r * 0.85, cy + math.sin(ang) * r * 0.85
        d.line((x1, y1, x2, y2), fill=_mix(acc, (5, 11, 24), 0.35), width=round(u))
    pulse = 0.5 + 0.5 * math.sin(tick * (0.9 if working else 0.3))
    core = r * (0.2 + 0.08 * pulse)
    d.ellipse((cx - core, cy - core, cx + core, cy + core), fill=acc)

    x = 44 * u
    title = _font("title", round(15 * s), "SemiBold Condensed")
    for ch in "PILOT":
        d.text((x, cy), ch, font=title, fill=(230, 242, 255), anchor="lm")
        x += d.textlength(ch, font=title) + 2.2 * u
    x += 9 * u
    d.line((x, cy - 9 * u, x, cy + 9 * u), fill=(44, 64, 96), width=round(u))
    x += 11 * u

    mono = _font("mono", round(12 * s))
    small = _font("mono", round(9 * s))
    right = w - 20 * u
    if secs > 0:
        d.text((right, cy), f"{secs:4.1f}s", font=mono, fill=(143, 179, 217), anchor="rm")
        right -= d.textlength(f"{secs:4.1f}s", font=mono) + 10 * u
    if working:
        label = "ESC×2"
        bw = d.textlength(label, font=small) + 10 * u
        d.rounded_rectangle(
            (right - bw, cy - 8 * u, right, cy + 8 * u),
            radius=round(4 * u),
            outline=(58, 86, 128),
            width=round(u),
        )
        d.text((right - bw / 2, cy), label, font=small, fill=(143, 179, 217), anchor="mm")
        right -= bw + 10 * u

    if step:
        num = f"{step:02d}"
        d.text((x, cy), num, font=mono, fill=acc, anchor="lm")
        x += d.textlength(num, font=mono) + 8 * u
    text = status or "ready"
    while text and d.textlength(text, font=mono) > right - x:
        text = text[:-2] + "…"
    d.text((x, cy), text, font=mono, fill=(230, 242, 255), anchor="lm")

    if working:
        span, y = w * 0.22, h - 3.2 * u
        head = (tick * 0.045 % 1.3 - 0.15) * w
        for i in range(24):
            t = i / 23
            x0 = head - span * (1 - t)
            seg = (x0, y, x0 + span / 23 + 1, y + 1.4 * u)
            if h / 2 < seg[0] < w - h / 2:
                d.rectangle(seg, fill=_mix((5, 11, 24), acc, t**2))

    out_size = (round(W * scale), round(H * scale))
    return img.resize(out_size, Image.LANCZOS), mask.resize(out_size, Image.LANCZOS)


def render(status: str, step: int, secs: float, tick: int, scale: float) -> Image.Image:
    """One RGB frame using KEY background (Windows Tk compatibility)."""
    rgb, _mask = _render_core(status, step, secs, tick, scale)
    return rgb


def render_rgba(status: str, step: int, secs: float, tick: int, scale: float) -> Image.Image:
    """One RGBA frame with clean alpha transparency outside the capsule (macOS)."""
    rgb, mask = _render_core(status, step, secs, tick, scale)
    out = rgb.convert("RGBA")
    out.putalpha(mask)
    return out


class MacPilotPill:
    """Click-through borderless NSWindow hosting the Pilot status pill on macOS."""

    def __init__(self) -> None:
        from Cocoa import (
            NSBackingStoreBuffered,
            NSColor,
            NSImageView,
            NSMakeRect,
            NSScreen,
            NSStatusWindowLevel,
            NSWindow,
            NSWindowCollectionBehaviorCanJoinAllSpaces,
            NSWindowCollectionBehaviorFullScreenAuxiliary,
            NSWindowCollectionBehaviorStationary,
            NSWindowStyleMaskBorderless,
        )

        self.win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, W, H),
            NSWindowStyleMaskBorderless,
            NSBackingStoreBuffered,
            False,
        )
        self.win.setOpaque_(False)
        self.win.setBackgroundColor_(NSColor.clearColor())
        self.win.setHasShadow_(False)
        self.win.setIgnoresMouseEvents_(True)
        self.win.setLevel_(NSStatusWindowLevel)
        self.win.setCollectionBehavior_(
            NSWindowCollectionBehaviorCanJoinAllSpaces
            | NSWindowCollectionBehaviorFullScreenAuxiliary
            | NSWindowCollectionBehaviorStationary
        )
        self.view = NSImageView.alloc().initWithFrame_(NSMakeRect(0, 0, W, H))
        self.win.setContentView_(self.view)
        self.shown = False
        self.last: tuple[Any, ...] = ()
        self._screen_cls = NSScreen
        self._rect_fn = NSMakeRect

    def update(self, status: str, step: int, secs: float, tick: int) -> None:
        """Update pill visibility and frame. MUST be called on the macOS main thread."""
        if not status:
            if self.shown:
                self.win.orderOut_(None)
                self.shown = False
                self.last = ()
            return

        working = mood(status) == "busy" and status != "ready"
        key = (status, step, round(secs, 1), tick if working else 0)
        if key == self.last:
            return
        self.last = key

        scr = self.win.screen() or self._screen_cls.mainScreen()
        if scr is None:
            return
        frame = scr.frame()
        scale = float(scr.backingScaleFactor() or 1.0)
        x = (frame.size.width - W) / 2
        y_cocoa = frame.size.height - 10 - H  # 10 pt below top edge (bottom-left origin)
        self.win.setFrame_display_(self._rect_fn(x, y_cocoa, W, H), False)

        from Cocoa import NSData, NSImage

        img = render_rgba(status, step, secs, tick, scale)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        raw = buf.getvalue()
        data = NSData.dataWithBytes_length_(raw, len(raw))
        ns_img = NSImage.alloc().initWithData_(data)
        if ns_img is not None:
            ns_img.setSize_((W, H))
            self.view.setImage_(ns_img)

        if not self.shown:
            self.win.orderFrontRegardless()
            self.shown = True


if __name__ == "__main__":  # self-check: every state draws, at two sizes
    for st, n, sec in [("ready", 0, 0), ('click "Equals"', 3, 2.4), ("done", 4, 7.8)]:
        for sc in (1.0, 1.5):
            im = render(st, n, sec, 7, sc)
            assert im.size == (round(W * sc), round(H * sc))
            assert im.getpixel((0, 0)) == KEY
            rgba = render_rgba(st, n, sec, 7, sc)
            assert rgba.mode == "RGBA" and rgba.getpixel((0, 0))[3] == 0
    assert mood("waiting for your yes") == "halt" and mood("looking") == "busy"
    print("pilot pill ok")
