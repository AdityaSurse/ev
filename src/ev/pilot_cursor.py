"""Pilot's floating AI cursor on screen (macOS NSWindow + Windows layered window).

Click-through, always-on-top, non-activating overlay following desktop_control.CURSOR
and drawn with cursor_render. On macOS all AppKit updates happen on the main thread
via AppHelper.callAfter inside the single NSApplication run loop.
"""

from __future__ import annotations

import collections
import ctypes
import ctypes.wintypes as w
import io
import logging
import sys
import threading
import time
from typing import Any

import numpy as np
from PIL import Image

from ev import cursor_render as cr

logger = logging.getLogger(__name__)

BOX = (560, 240)  # logical size in points (macOS) / px at 100% scale (Windows)
TIP = (70, 60)  # where the dart's tip sits inside BOX
LINGER_S = 2.5
_thread: threading.Thread | None = None
_mac_cursor: MacPilotCursor | None = None


def _visible() -> bool:
    from ev.server import desktop_control as dc
    from ev.server import pilot_mode

    c = dc.CURSOR
    return (
        pilot_mode.STATE["on"]
        and not c["hidden"]
        and (pilot_mode._RUN.locked() or time.time() < c["linger"])
    )


def _pil_to_nsimage(img: Image.Image, pt_w: float, pt_h: float) -> Any:
    """Convert a PIL RGBA image to a Retina-aware NSImage sized in points."""
    from Cocoa import NSData, NSImage

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()
    data = NSData.dataWithBytes_length_(raw, len(raw))
    ns_img = NSImage.alloc().initWithData_(data)
    if ns_img is not None:
        ns_img.setSize_((pt_w, pt_h))
    return ns_img


class MacPilotCursor:
    """Borderless, transparent, click-through NSWindow drawn on the main thread."""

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
            NSMakeRect(0, 0, BOX[0], BOX[1]),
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
        self.view = NSImageView.alloc().initWithFrame_(NSMakeRect(0, 0, BOX[0], BOX[1]))
        self.view.setImageScaling_(0)  # NSImageScaleProportionallyDown
        self.win.setContentView_(self.view)
        self.trail: collections.deque[tuple[float, float]] = collections.deque(maxlen=14)
        self.shown = False
        self._screen_cls = NSScreen
        self._rect_fn = NSMakeRect

    def _screen_metrics(
        self, x: float | None = None, y: float | None = None
    ) -> tuple[dict[str, Any] | None, float]:
        """Return (display_info, scale) for global Quartz point (x, y)."""
        try:
            from ev.server.desktop_control_mac import display_for_point

            if x is not None and y is not None:
                disp = display_for_point(x, y)
                if disp is not None:
                    return disp, float(disp.get("scale") or 1.0)
        except Exception:
            pass
        scr = self.win.screen() or self._screen_cls.mainScreen()
        if scr is None:
            return None, 2.0
        fr = scr.frame()
        return (
            {
                "y": 0.0,
                "cocoa_y": float(fr.origin.y),
                "cocoa_h": float(fr.size.height),
                "display_id": 0,
            },
            float(scr.backingScaleFactor() or 1.0),
        )

    def tick(self) -> None:
        """Render and position one frame. MUST be called on the macOS main thread."""
        from ev.server import desktop_control as dc

        if not _visible():
            if self.shown:
                self.win.orderOut_(None)
                self.shown = False
                self.trail.clear()
            return

        c, now = dc.CURSOR, time.time()
        x, y = float(c["x"]), float(c["y"])
        if not self.trail or self.trail[-1] != (x, y):
            self.trail.append((x, y))
        elif len(self.trail) > 1:
            self.trail.popleft()

        ripple = (now - c["click_t"]) / 0.45
        ripple = ripple if 0 <= ripple <= 1 else -1.0
        state = c["state"]
        if state == "click" and ripple < 0:
            state = "idle"
        target = c["target"]
        lock = min(1.0, (now - c["target_t"]) / 0.25) if target else 0.0

        disp, scale = self._screen_metrics(x, y)
        bw, bh = round(BOX[0] * scale), round(BOX[1] * scale)
        tx, ty = TIP[0] * scale, TIP[1] * scale
        ox, oy = x - TIP[0], y - TIP[1]  # top-left in global Quartz/AX points

        img = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        cr.draw_overlay(
            img,
            scale,
            tip=(tx, ty),
            state=state,
            t=now,
            trail=[((px - ox) * scale, (py - oy) * scale) for px, py in list(self.trail)[:-1]],
            target=target
            and tuple((v - o) * scale for v, o in zip(target, (ox, oy, ox, oy), strict=True)),
            lock=lock,
            ripple=ripple,
            label=c["label"],
            verb=c["verb"],
            step=c["step"],
            typed=c["typed"],
        )

        # Flip Quartz top-left -> Cocoa bottom-left per target display (not main screen!)
        if disp is not None:
            from ev.server.desktop_control_mac import quartz_to_cocoa_y

            y_cocoa = quartz_to_cocoa_y(oy, BOX[1], disp)
            disp_id = disp.get("display_id", 0)
        else:
            y_cocoa = 900.0 - oy - BOX[1]
            disp_id = 0
        moved_display = disp_id != getattr(self, "_last_display_id", None)
        self._last_display_id = disp_id
        self.win.setFrame_display_(self._rect_fn(ox, y_cocoa, BOX[0], BOX[1]), False)
        self.view.setImage_(_pil_to_nsimage(img, BOX[0], BOX[1]))
        if not self.shown or moved_display:
            self.win.orderFrontRegardless()
            self.shown = True


def _ensure_mac_cursor() -> None:
    """Create the macOS overlay window on the main thread."""
    global _mac_cursor
    if _mac_cursor is None:
        _mac_cursor = MacPilotCursor()


def tick_mac() -> None:
    """Advance the macOS cursor overlay by one frame (call from main run loop)."""
    if sys.platform != "darwin":
        return
    try:
        _ensure_mac_cursor()
        assert _mac_cursor is not None
        _mac_cursor.tick()
    except Exception:
        logger.warning("macOS pilot cursor tick failed", exc_info=True)


def _mac_loop() -> None:
    """Background ticker that dispatches UI updates onto the NSApplication main thread."""
    from PyObjCTools import AppHelper

    while True:
        try:
            AppHelper.callAfter(tick_mac)
        except Exception:
            logger.debug("AppHelper.callAfter unavailable", exc_info=True)
            time.sleep(0.2)
            continue
        time.sleep(1 / 30 if _visible() else 0.08)


def start() -> None:
    """Start the overlay once; it shows itself only while Pilot works."""
    global _thread
    if sys.platform == "darwin":
        if threading.current_thread() is threading.main_thread():
            _ensure_mac_cursor()
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_mac_loop, daemon=True, name="pilot-cursor-mac")
            _thread.start()
        return
    if sys.platform == "win32":
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_run_win, daemon=True, name="pilot-cursor")
            _thread.start()


# -- Windows layered window implementation (unchanged) -----------------------------


class _BMI(ctypes.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("width", w.LONG),
        ("height", w.LONG),
        ("planes", w.WORD),
        ("bits", w.WORD),
        ("compression", w.DWORD),
        ("image_size", w.DWORD),
        ("xppm", w.LONG),
        ("yppm", w.LONG),
        ("used", w.DWORD),
        ("important", w.DWORD),
    ]


class _Blend(ctypes.Structure):
    _fields_ = [
        ("op", ctypes.c_byte),
        ("flags", ctypes.c_byte),
        ("alpha", ctypes.c_ubyte),
        ("format", ctypes.c_byte),
    ]


def _run_win() -> None:
    try:
        _loop_win()
    except Exception:
        logger.warning("Pilot cursor stopped", exc_info=True)


def _loop_win() -> None:  # noqa: PLR0915
    from ev.server import desktop_control as dc

    u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
    u32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    ex = 0x80000 | 0x20 | 0x8 | 0x80 | 0x08000000
    u32.CreateWindowExW.restype = w.HWND
    hwnd = u32.CreateWindowExW(
        ex, "STATIC", None, 0x80000000, 0, 0, 1, 1, None, None, None, None
    )
    k = (u32.GetDpiForWindow(hwnd) or 96) / 96
    bw, bh = round(BOX[0] * k), round(BOX[1] * k)
    tx, ty = TIP[0] * k, TIP[1] * k

    screen = u32.GetDC(None)
    mem = g32.CreateCompatibleDC(screen)
    bmi = _BMI(ctypes.sizeof(_BMI), bw, -bh, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = ctypes.c_void_p()
    g32.CreateDIBSection.restype = w.HBITMAP
    dib = g32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    g32.SelectObject(mem, dib)
    blend = _Blend(0, 0, 255, 1)
    size, origin = w.SIZE(bw, bh), w.POINT(0, 0)

    trail: collections.deque[tuple[float, float]] = collections.deque(maxlen=14)
    shown = False
    msg = w.MSG()
    while True:
        while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        if not _visible():
            if shown:
                u32.ShowWindow(hwnd, 0)
                shown = False
                trail.clear()
            time.sleep(0.05)
            continue

        c, now = dc.CURSOR, time.time()
        x, y = c["x"], c["y"]
        if not trail or trail[-1] != (x, y):
            trail.append((x, y))
        elif len(trail) > 1:
            trail.popleft()
        ripple = (now - c["click_t"]) / 0.45
        ripple = ripple if 0 <= ripple <= 1 else -1.0
        state = c["state"]
        if state == "click" and ripple < 0:
            state = "idle"
        target = c["target"]
        lock = min(1.0, (now - c["target_t"]) / 0.25) if target else 0.0

        ox, oy = x - tx, y - ty
        img = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        cr.draw_overlay(
            img,
            k,
            tip=(tx, ty),
            state=state,
            t=now,
            trail=[(px - ox, py - oy) for px, py in list(trail)[:-1]],
            target=target
            and tuple(v - o for v, o in zip(target, (ox, oy, ox, oy), strict=True)),
            lock=lock,
            ripple=ripple,
            label=c["label"],
            verb=c["verb"],
            step=c["step"],
            typed=c["typed"],
        )
        a = np.asarray(img, dtype=np.uint16)
        alpha = a[..., 3:4]
        bgra = np.concatenate([a[..., 2::-1] * alpha // 255, alpha], axis=2).astype(
            np.uint8
        )
        ctypes.memmove(bits, bgra.tobytes(), bw * bh * 4)
        pos = w.POINT(round(ox), round(oy))
        u32.UpdateLayeredWindow(
            hwnd,
            screen,
            ctypes.byref(pos),
            ctypes.byref(size),
            mem,
            ctypes.byref(origin),
            0,
            ctypes.byref(blend),
            2,
        )
        if not shown:
            u32.ShowWindow(hwnd, 8)
            shown = True
        moving = state in ("flying", "click", "thinking") or len(trail) > 1
        time.sleep(1 / 60 if moving else 1 / 20)
