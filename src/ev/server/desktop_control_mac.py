"""macOS desktop control backend: Python + pyobjc only (no Swift, no Xcode).

Uses:
- Cocoa (NSWorkspace / NSRunningApplication) for app lookup and activation
- ApplicationServices (AXUIElement) for reading UI trees, AXRaise, AXPress, and
  detecting secure password fields (AXSecureTextField)
- Quartz (CGEvent / CGWindowListCreateImage) for real mouse/keyboard input and
  single-window screenshots
- osascript (AppleScript) for Safari and Chrome tab switching
"""

from __future__ import annotations

import base64
import collections
import difflib
import functools
import io
import math
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Any, NamedTuple

import psutil

ACCESSIBILITY_MSG = (
    "EV needs Accessibility permission: System Settings > Privacy & Security > "
    "Accessibility, then add your terminal app"
)
SCREEN_RECORDING_MSG = (
    "EV needs Screen Recording permission: System Settings > Privacy & Security > "
    "Screen Recording, then add your terminal app"
)

# Shared mutable state wired by desktop_control.py
CURSOR: dict[str, Any] = {
    "x": 0.0,
    "y": 0.0,
    "state": "idle",
    "verb": "",
    "label": "",
    "step": 0,
    "typed": "",
    "target": None,
    "target_t": 0.0,
    "click_t": 0.0,
    "hidden": False,
    "linger": 0.0,
}


def _is_gliding() -> bool:
    try:
        from ev.server import desktop_control as dc

        return bool(dc.GLIDE)
    except Exception:
        return False


class _El(NamedTuple):
    name: str
    type: str
    x: int  # screen point to click (centre of control, in points)
    y: int
    password: bool
    w: int = 0
    h: int = 0
    frontmost: bool = False
    display: str = ""


@dataclass
class Win:
    """macOS window handle: (pid, index, title) plus optional Quartz metadata."""

    pid: int
    index: int
    title: str
    app_name: str = ""
    bundle_id: str = ""
    window_id: int = 0
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    frontmost: bool = False
    display: str = ""

    @property
    def Name(self) -> str:
        return self.title or self.app_name

    @property
    def NativeWindowHandle(self) -> tuple[int, int]:
        return (self.pid, self.index)


_APPS = {
    "chrome": "google chrome",
    "google chrome": "google chrome",
    "safari": "safari",
    "edge": "microsoft edge",
    "microsoft edge": "microsoft edge",
    "finder": "finder",
    "file explorer": "finder",
    "explorer": "finder",
    "settings": "system settings",
    "system settings": "system settings",
    "system preferences": "system settings",
    "vs code": "visual studio code",
    "vscode": "visual studio code",
    "code": "visual studio code",
    "calculator": "calculator",
    "notes": "notes",
    "notepad": "textedit",
    "textedit": "textedit",
    "terminal": "terminal",
    "anki": "anki",
}

_CHROMIUM_HINTS = (
    "chrome",
    "chromium",
    "edge",
    "brave",
    "arc",
    "opera",
    "vivaldi",
)

_ELECTRON_HINTS = (
    "vscode",
    "visual studio code",
    "electron",
    "cursor",
    "windsurf",
    "slack",
    "discord",
    "notion",
    "obsidian",
    "spotify",
)

_ANKI_HINTS = ("anki", "net.ankiweb")

_ROLE_MAP = {
    "AXButton": "Button",
    "AXLink": "Hyperlink",
    "AXMenuItem": "MenuItem",
    "AXMenuBarItem": "MenuItem",
    "AXTextField": "Edit",
    "AXTextArea": "Edit",
    "AXSearchField": "Edit",
    "AXComboBox": "ComboBox",
    "AXCheckBox": "CheckBox",
    "AXRadioButton": "RadioButton",
    "AXPopUpButton": "ComboBox",
    "AXTab": "TabItem",
    "AXCell": "ListItem",
    "AXHeading": "Heading",
    "AXStaticText": "Heading",  # kept only when heading in _snapshot
}

_CLICKABLE_KINDS = {
    "Button",
    "Hyperlink",
    "MenuItem",
    "TabItem",
    "ListItem",
    "CheckBox",
    "RadioButton",
    "Edit",
    "ComboBox",
}

# macOS virtual keycodes (ANSI US layout)
_KEYCODES: dict[str, int] = {
    "a": 0,
    "s": 1,
    "d": 2,
    "f": 3,
    "h": 4,
    "g": 5,
    "z": 6,
    "x": 7,
    "c": 8,
    "v": 9,
    "b": 11,
    "q": 12,
    "w": 13,
    "e": 14,
    "r": 15,
    "y": 16,
    "t": 17,
    "1": 18,
    "2": 19,
    "3": 20,
    "4": 21,
    "6": 22,
    "5": 23,
    "=": 24,
    "9": 25,
    "7": 26,
    "-": 27,
    "8": 28,
    "0": 29,
    "]": 30,
    "o": 31,
    "u": 32,
    "[": 33,
    "i": 34,
    "p": 35,
    "enter": 36,
    "return": 36,
    "l": 37,
    "j": 38,
    "'": 39,
    "k": 40,
    ";": 41,
    "\\": 42,
    ",": 43,
    "/": 44,
    "n": 45,
    "m": 46,
    ".": 47,
    "tab": 48,
    "space": 49,
    "`": 50,
    "backspace": 51,
    "esc": 53,
    "escape": 53,
    "f12": 111,
    "f11": 103,
    "f10": 109,
    "f9": 101,
    "f8": 100,
    "f7": 98,
    "f6": 97,
    "f5": 96,
    "f4": 118,
    "f3": 99,
    "f2": 120,
    "f1": 122,
    "home": 115,
    "pageup": 116,
    "delete": 117,
    "del": 117,
    "end": 119,
    "pagedown": 121,
    "left": 123,
    "right": 124,
    "down": 125,
    "up": 126,
}

_MOD_ALIASES = {
    "command": "cmd",
    "super": "cmd",
    "meta": "cmd",
    "control": "ctrl",
    "option": "alt",
    "opt": "alt",
}

_WIN_TO_MAC_CTRL = {"c", "v", "a", "z", "s", "f", "t", "w", "l"}

_HWNDS: dict[str, Win] = {}
_WINDOW_LIST: list[Win] = []
_CACHE: dict[tuple[int, int], tuple[float, list[_El]]] = {}
_AX_REFS: dict[tuple[int, int, str, str, int, int], Any] = {}
_TTL_S = 15.0
_MAX_DEPTH = 25
_MAX_ELEMENTS = 400
_WALK_BUDGET_S = 1.5
_ELECTRON_WAIT_S = 0.3


# -- lazy pyobjc imports & permission checks ---------------------------------------


def _imports() -> tuple[Any, Any, Any]:
    import ApplicationServices as AS
    import Cocoa
    import Quartz

    return Cocoa, AS, Quartz


def check_accessibility(prompt: bool = False) -> tuple[bool, str]:
    """Return (trusted, error_message)."""
    try:
        _, AS, _ = _imports()
    except ImportError as exc:
        return (
            False,
            f"Missing macOS pyobjc dependency ({exc}). Run: uv sync --extra browser",
        )
    if prompt:
        opts = {AS.kAXTrustedCheckOptionPrompt: True}
        ok = bool(AS.AXIsProcessTrustedWithOptions(opts))
    else:
        ok = bool(AS.AXIsProcessTrusted())
    return (True, "") if ok else (False, ACCESSIBILITY_MSG)


def check_screen_recording() -> tuple[bool, str]:
    """Return (allowed, error_message)."""
    try:
        _, _, Quartz = _imports()
    except ImportError as exc:
        return (
            False,
            f"Missing macOS pyobjc dependency ({exc}). Run: uv sync --extra browser",
        )
    if hasattr(Quartz, "CGPreflightScreenCaptureAccess"):
        ok = bool(Quartz.CGPreflightScreenCaptureAccess())
        return (True, "") if ok else (False, SCREEN_RECORDING_MSG)
    return True, ""


# -- AX helpers --------------------------------------------------------------------


def _ax_get(el: Any, attr: str) -> Any:
    try:
        _, AS, _ = _imports()
        err, val = AS.AXUIElementCopyAttributeValue(el, attr, None)
        return val if err == 0 else None
    except Exception:
        return None


def _ax_set(el: Any, attr: str, value: Any) -> bool:
    try:
        _, AS, _ = _imports()
        return AS.AXUIElementSetAttributeValue(el, attr, value) == 0
    except Exception:
        return False


def _is_electron_app(bundle_id: str, app_name: str) -> bool:
    ident = f"{bundle_id} {app_name}".lower()
    return any(h in ident for h in _ELECTRON_HINTS) or ident.strip() == "code"


def _is_anki_app(bundle_id: str, app_name: str) -> bool:
    ident = f"{bundle_id} {app_name}".lower()
    return any(h in ident for h in _ANKI_HINTS)


def _ax_enable_web(ax_app: Any, bundle_id: str, app_name: str) -> bool:
    """Ask Chromium and Electron apps to expose their accessibility tree.
    Returns True if Electron/Chromium hints matched."""
    _ax_set(ax_app, "AXManualAccessibility", True)
    ident = f"{bundle_id} {app_name}".lower()
    is_web = any(h in ident for h in _CHROMIUM_HINTS) or _is_electron_app(
        bundle_id, app_name
    )
    if is_web:
        _ax_set(ax_app, "AXEnhancedUserInterface", True)
    return is_web


def _ax_rect(el: Any) -> tuple[int, int, int, int] | None:
    """Return (left, top, width, height) in screen points, or None."""
    try:
        _, AS, _ = _imports()
        pos_val = _ax_get(el, "AXPosition")
        size_val = _ax_get(el, "AXSize")
        if pos_val is None or size_val is None:
            return None
        ok_p, pt = AS.AXValueGetValue(pos_val, AS.kAXValueCGPointType, None)
        ok_s, sz = AS.AXValueGetValue(size_val, AS.kAXValueCGSizeType, None)
        if not ok_p or not ok_s:
            return None
        return round(pt.x), round(pt.y), round(sz.width), round(sz.height)
    except Exception:
        return None


def _ax_name(el: Any) -> str:
    for attr in ("AXTitle", "AXDescription", "AXValue", "AXHelp"):
        val = _ax_get(el, attr)
        if val is None:
            continue
        if isinstance(val, bool):
            continue
        text = str(val).strip()
        if text:
            return text[:120]
    return ""


def _ax_window_infos(pid: int, bundle_id: str = "", app_name: str = "") -> list[dict[str, Any]]:
    """Return AXWindows metadata (element, index, title, rect) for *pid*."""
    trusted, _ = check_accessibility()
    if not trusted:
        return []
    try:
        _, AS, _ = _imports()
        ax_app = AS.AXUIElementCreateApplication(pid)
        _ax_enable_web(ax_app, bundle_id, app_name)
        wins = _ax_get(ax_app, "AXWindows") or []
        out: list[dict[str, Any]] = []
        for idx, w in enumerate(wins):
            title = str(_ax_get(w, "AXTitle") or "").strip()
            rect = _ax_rect(w)
            out.append({"el": w, "index": idx, "title": title, "rect": rect})
        return out
    except Exception:
        return []


def _match_ax_window(
    ax_infos: list[dict[str, Any]],
    title: str,
    x: int,
    y: int,
    w: int,
    h: int,
    fallback_idx: int = 0,
) -> dict[str, Any] | None:
    """Match a Quartz window to its corresponding AXWindow entry."""
    if not ax_infos:
        return None
    title_l = title.strip().lower()
    if title_l:
        for info in ax_infos:
            if info["title"].strip().lower() == title_l:
                return info
    if w > 0 and h > 0:
        best_rect: tuple[int, dict[str, Any]] | None = None
        for info in ax_infos:
            rect = info.get("rect")
            if not rect:
                continue
            rx, ry, rw, rh = rect
            dist = abs(rx - x) + abs(ry - y) + abs(rw - w) + abs(rh - h)
            if dist <= 60 and (best_rect is None or dist < best_rect[0]):
                best_rect = (dist, info)
        if best_rect is not None:
            return best_rect[1]
    if title_l:
        for info in ax_infos:
            at = info["title"].strip().lower()
            if at and (title_l in at or at in title_l):
                return info
    if 0 <= fallback_idx < len(ax_infos):
        return ax_infos[fallback_idx]
    return ax_infos[0]


def _ax_window_for(win: Win) -> Any:
    """Return the AXUIElement for *win*, matching by title/rect before index."""
    _, AS, _ = _imports()
    ax_infos = _ax_window_infos(win.pid, win.bundle_id, win.app_name)
    match = _match_ax_window(
        ax_infos, win.title, win.x, win.y, win.w, win.h, fallback_idx=win.index
    )
    if match is not None:
        return match["el"]
    ax_app = AS.AXUIElementCreateApplication(win.pid)
    focused = _ax_get(ax_app, "AXFocusedWindow")
    if focused is not None:
        return focused
    return None


def _focused_ax_element(win: Win | None = None) -> Any:
    """Return the currently focused AXUIElement (in *win*'s app or system-wide)."""
    try:
        _, AS, _ = _imports()
        if win is not None:
            ax_app = AS.AXUIElementCreateApplication(win.pid)
            f = _ax_get(ax_app, "AXFocusedUIElement")
            if f is not None:
                return f
        sys_wide = AS.AXUIElementCreateSystemWide()
        return _ax_get(sys_wide, "AXFocusedUIElement")
    except Exception:
        return None


def is_focused_password(win: Win | None = None) -> bool:
    f = _focused_ax_element(win)
    if f is None:
        return False
    subrole = _ax_get(f, "AXSubrole")
    return str(subrole or "") == "AXSecureTextField"


def focused_rect(win: Win | None = None) -> tuple[int, int, int, int] | None:
    f = _focused_ax_element(win)
    return _ax_rect(f) if f is not None else None


def focused_edit_info(win: Win | None = None) -> tuple[str, str]:
    """Return (kind, name) for the focused control, for _enter_sends checks."""
    f = _focused_ax_element(win)
    if f is None:
        return "", ""
    role = str(_ax_get(f, "AXRole") or "")
    kind = _ROLE_MAP.get(role, "")
    return kind, _ax_name(f)


def is_browser_window(win: Win) -> bool:
    ident = f"{win.bundle_id} {win.app_name}".lower()
    return any(h in ident for h in (*_CHROMIUM_HINTS, "safari", "firefox"))


# -- window discovery --------------------------------------------------------------


@functools.lru_cache(maxsize=64)
def _automated(pid: int) -> bool:
    """A browser EV drives itself (Playwright starts it with a debugging pipe)."""
    try:
        return "--remote-debugging-pipe" in " ".join(psutil.Process(pid).cmdline())
    except psutil.Error:
        return False


def list_displays() -> list[dict[str, Any]]:
    """Return active macOS displays combining CGGetActiveDisplayList and NSScreen.screens().

    All `x, y, w, h` bounds are in the global Quartz/AX coordinate space where the
    main display's top-left is (0, 0) and secondary displays can have negative coords.
    Each entry also carries its own Cocoa frame (`cocoa_x, cocoa_y, cocoa_w, cocoa_h`),
    backing scale factor, and label ("MacBook" for built-in, "Monitor" for external).
    """
    Cocoa, _, Quartz = _imports()
    main_id = int(Quartz.CGMainDisplayID())
    err, disp_ids, count = Quartz.CGGetActiveDisplayList(16, None, None)
    active_ids = [int(d) for d in (disp_ids[:count] if err == 0 and disp_ids else [main_id])]
    if main_id not in active_ids:
        active_ids.insert(0, main_id)

    ns_screens = list(Cocoa.NSScreen.screens() or [])
    ns_by_id: dict[int, Any] = {}
    main_cocoa_h = float(ns_screens[0].frame().size.height) if ns_screens else 0.0
    for scr in ns_screens:
        try:
            desc = scr.deviceDescription()
            num = int(desc.get("NSScreenNumber", 0) or 0)
            if num:
                ns_by_id[num] = scr
        except Exception:
            continue

    # Check if main screen height is known from CGDisplayBounds
    main_bounds = Quartz.CGDisplayBounds(main_id)
    if main_cocoa_h <= 0.0 and main_bounds is not None:
        main_cocoa_h = float(main_bounds.size.height)

    displays: list[dict[str, Any]] = []
    ext_count = 0
    for did in active_ids:
        b = Quartz.CGDisplayBounds(did)
        bx, by = float(b.origin.x), float(b.origin.y)
        bw, bh = float(b.size.width), float(b.size.height)
        is_main = did == main_id
        try:
            is_builtin = bool(Quartz.CGDisplayIsBuiltin(did))
        except Exception:
            is_builtin = is_main

        scr = ns_by_id.get(did)
        if scr is not None:
            fr = scr.frame()
            cx, cy = float(fr.origin.x), float(fr.origin.y)
            cw, ch = float(fr.size.width), float(fr.size.height)
            scale = float(scr.backingScaleFactor() or 1.0)
            try:
                loc_name = str(scr.localizedName() or "").lower()
                if any(k in loc_name for k in ("built-in", "macbook", "liquid retina")):
                    is_builtin = True
            except Exception:
                pass
        else:
            # Fallback deriving Cocoa bottom-left from global Quartz bounds
            cx, cw, ch = bx, bw, bh
            cy = main_cocoa_h - (by + bh)
            scale = 2.0 if is_builtin else 1.0

        if is_builtin:
            label = "MacBook"
        else:
            ext_count += 1
            label = "Monitor" if ext_count == 1 else f"Monitor {ext_count}"

        displays.append(
            {
                "display_id": did,
                "label": label,
                "is_builtin": is_builtin,
                "is_main": is_main,
                "x": round(bx),
                "y": round(by),
                "w": round(bw),
                "h": round(bh),
                "cocoa_x": cx,
                "cocoa_y": cy,
                "cocoa_w": cw,
                "cocoa_h": ch,
                "scale": scale,
            }
        )
    return displays


def display_for_point(
    x: float, y: float, displays: list[dict[str, Any]] | None = None
) -> dict[str, Any] | None:
    """Return the display containing global Quartz/AX point (x, y), or the nearest one."""
    pool = displays if displays is not None else list_displays()
    if not pool:
        return None
    for d in pool:
        if d["x"] <= x < d["x"] + d["w"] and d["y"] <= y < d["y"] + d["h"]:
            return d
    # Nearest display center fallback (handles points right on an edge)
    return min(
        pool,
        key=lambda d: math.hypot(x - (d["x"] + d["w"] / 2), y - (d["y"] + d["h"] / 2)),
    )


def display_for_rect(
    x: float, y: float, w: float, h: float, displays: list[dict[str, Any]] | None = None
) -> dict[str, Any] | None:
    """Return the display with the largest overlap (or containing the center) of rect."""
    pool = displays if displays is not None else list_displays()
    if not pool:
        return None
    best: tuple[float, dict[str, Any]] | None = None
    for d in pool:
        ox = max(0.0, min(x + w, d["x"] + d["w"]) - max(x, d["x"]))
        oy = max(0.0, min(y + h, d["y"] + d["h"]) - max(y, d["y"]))
        area = ox * oy
        if area > 0 and (best is None or area > best[0]):
            best = (area, d)
    if best is not None:
        return best[1]
    return display_for_point(x + w / 2, y + h / 2, pool)


def virtual_desktop_bounds(
    displays: list[dict[str, Any]] | None = None,
) -> tuple[int, int, int, int]:
    """Return (min_x, min_y, max_x, max_y) spanning ALL active displays."""
    pool = displays if displays is not None else list_displays()
    if not pool:
        _, _, Quartz = _imports()
        disp = Quartz.CGMainDisplayID()
        return (
            0,
            0,
            int(Quartz.CGDisplayPixelsWide(disp)),
            int(Quartz.CGDisplayPixelsHigh(disp)),
        )
    return (
        min(d["x"] for d in pool),
        min(d["y"] for d in pool),
        max(d["x"] + d["w"] for d in pool),
        max(d["y"] + d["h"] for d in pool),
    )


def quartz_to_cocoa_y(
    qy: float, box_h: float, display: dict[str, Any]
) -> float:
    """Flip Quartz top-left y to Cocoa bottom-left y using *display*'s own bounds."""
    return float(display["cocoa_y"]) + float(display["cocoa_h"]) - (qy - float(display["y"])) - float(box_h)


def _quartz_windows_ordered() -> list[dict[str, Any]]:
    """On-screen normal layer-0 windows in front-to-back order."""
    _, _, Quartz = _imports()
    info = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID
    ) or []
    out: list[dict[str, Any]] = []
    for item in info:
        if item.get("kCGWindowLayer", 0) != 0:
            continue
        pid = int(item.get("kCGWindowOwnerPID", 0) or 0)
        bounds = item.get("kCGWindowBounds") or {}
        w = int(bounds.get("Width", 0) or 0)
        h = int(bounds.get("Height", 0) or 0)
        if not pid or w < 40 or h < 40:
            continue
        out.append(
            {
                "pid": pid,
                "window_id": int(item.get("kCGWindowNumber", 0) or 0),
                "title": str(item.get("kCGWindowName", "") or ""),
                "owner": str(item.get("kCGWindowOwnerName", "") or ""),
                "x": int(bounds.get("X", 0) or 0),
                "y": int(bounds.get("Y", 0) or 0),
                "w": w,
                "h": h,
            }
        )
    return out


def _quartz_windows() -> dict[int, list[dict[str, Any]]]:
    """On-screen normal layer-0 windows grouped by owning PID (front-to-back per PID)."""
    by_pid: dict[int, list[dict[str, Any]]] = {}
    for entry in _quartz_windows_ordered():
        by_pid.setdefault(entry["pid"], []).append(
            {k: v for k, v in entry.items() if k != "pid"}
        )
    return by_pid


def _running_apps() -> list[Any]:
    Cocoa, _, _ = _imports()
    ws = Cocoa.NSWorkspace.sharedWorkspace()
    return list(ws.runningApplications() or [])


def _front_pid() -> int:
    Cocoa, _, _ = _imports()
    front = Cocoa.NSWorkspace.sharedWorkspace().frontmostApplication()
    return int(front.processIdentifier()) if front is not None else 0


def _make_win(
    app: Any, idx: int, meta: dict[str, Any], *, frontmost: bool = False
) -> Win:
    pid = int(app.processIdentifier())
    name = str(app.localizedName() or meta.get("owner") or "")
    bundle = str(app.bundleIdentifier() or "")
    title = meta.get("title") or name
    return Win(
        pid=pid,
        index=idx,
        title=title,
        app_name=name,
        bundle_id=bundle,
        window_id=meta.get("window_id", 0),
        x=meta.get("x", 0),
        y=meta.get("y", 0),
        w=meta.get("w", 0),
        h=meta.get("h", 0),
        frontmost=frontmost,
    )


def list_windows(include_ax_titles: bool = True) -> list[Win]:
    """Return every visible non-EV window ordered front to back, merged with AXWindows titles."""
    global _WINDOW_LIST
    Cocoa, _, _ = _imports()
    my_pid = psutil.Process().pid
    fg_pid = _front_pid()
    raw_wins = _quartz_windows_ordered()
    try:
        displays = list_displays()
    except Exception:
        displays = []
    ax_by_pid: dict[int, list[dict[str, Any]]] = {}
    app_by_pid: dict[int, Any] = {}
    seen_per_pid: dict[int, int] = {}
    result: list[Win] = []
    marked_front = False

    for entry in raw_wins:
        pid = entry["pid"]
        if pid == my_pid or _automated(pid):
            continue
        if pid not in app_by_pid:
            app_by_pid[pid] = (
                Cocoa.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            )
        app = app_by_pid[pid]
        app_name = (
            str(app.localizedName() or entry["owner"] or "")
            if app is not None
            else str(entry["owner"] or "")
        )
        bundle = str(app.bundleIdentifier() or "") if app is not None else ""
        if app_name == "EV":
            continue
        per_idx = seen_per_pid.get(pid, 0)
        seen_per_pid[pid] = per_idx + 1

        title = entry["title"].strip()
        ax_idx = per_idx
        if include_ax_titles:
            if pid not in ax_by_pid:
                ax_by_pid[pid] = _ax_window_infos(pid, bundle, app_name)
            matched_ax = _match_ax_window(
                ax_by_pid[pid],
                title,
                entry["x"],
                entry["y"],
                entry["w"],
                entry["h"],
                fallback_idx=per_idx,
            )
            if matched_ax is not None:
                ax_idx = matched_ax["index"]
                if matched_ax["title"]:
                    title = matched_ax["title"]
        if title == "EV":
            continue
        if not title:
            title = app_name
        is_front = not marked_front and pid == fg_pid
        if is_front:
            marked_front = True
        disp = (
            display_for_rect(entry["x"], entry["y"], entry["w"], entry["h"], displays)
            if displays
            else None
        )
        result.append(
            Win(
                pid=pid,
                index=ax_idx,
                title=title,
                app_name=app_name,
                bundle_id=bundle,
                window_id=entry["window_id"],
                x=entry["x"],
                y=entry["y"],
                w=entry["w"],
                h=entry["h"],
                frontmost=is_front,
                display=disp["label"] if disp else "",
            )
        )

    # Mark frontmost fallback if front_pid had no layer-0 window matched yet
    if result and not any(w.frontmost for w in result):
        result[0].frontmost = True

    _WINDOW_LIST = result
    return result


def format_windows(wins: list[Win] | None = None) -> list[dict[str, Any]]:
    """Return numbered window dicts suitable for tool output and prompts."""
    items = wins if wins is not None else list_windows()
    return [
        {
            "id": i,
            "app": w.app_name,
            "title": w.title,
            "pos": [w.x, w.y],
            "size": [w.w, w.h],
            "frontmost": w.frontmost,
            **({"display": w.display} if w.display else {}),
        }
        for i, w in enumerate(items, 1)
    ]


def window_by_number(n: int) -> Win | None:
    """Return the 1-indexed window from the latest list_windows() snapshot."""
    if not _WINDOW_LIST:
        list_windows()
    if 1 <= n <= len(_WINDOW_LIST):
        return _WINDOW_LIST[n - 1]
    return None


def _score_window(win: Win, query: str) -> tuple[int, int]:
    """Score (title_score, total_score) for matching *query* against *win*."""
    q = query.lower().strip()
    if not q:
        return (0, 0)
    alias = _APPS.get(q, q).lower().strip()
    app_l = win.app_name.lower().strip()
    title_l = win.title.lower().strip()
    bundle_l = win.bundle_id.lower().strip()
    tokens = [t for t in re.split(r"[\s\-—–_:./\\,]+", q) if len(t) >= 2]

    # Exact/alias app matches
    app_exact = app_l == alias or app_l == q
    app_partial = (
        app_exact
        or (bool(alias) and alias in app_l)
        or (bool(q) and q in app_l)
        or (bool(alias) and alias in bundle_l)
        or (bool(q) and q in bundle_l)
        or (q in ("vs code", "vscode", "code") and ("vscode" in bundle_l or app_l == "code"))
    )

    title_score = 0
    if title_l == q:
        title_score = 100
    elif tokens and all(t in title_l for t in tokens):
        title_score = 80
    elif q in title_l and title_l != app_l:
        title_score = 70
    elif tokens:
        hits = sum(1 for t in tokens if t in title_l)
        if hits:
            title_score = 20 + hits * 15
    if title_score == 0 and len(q) >= 3:
        ratio = difflib.SequenceMatcher(None, q, title_l).ratio()
        if ratio >= 0.65:
            title_score = int(ratio * 45)

    app_score = 60 if app_exact else 40 if app_partial else 0
    if app_score == 0 and len(q) >= 3:
        ratio = difflib.SequenceMatcher(None, q, app_l).ratio()
        if ratio >= 0.72:
            app_score = int(ratio * 35)

    # Also match multi-word queries that combine app name + title words (e.g. "VS Code hello.py")
    combined_bonus = 0
    if app_partial and tokens:
        extra_hits = sum(1 for t in tokens if t in title_l and t not in app_l)
        combined_bonus = extra_hits * 25
        if extra_hits:
            title_score = max(title_score, 50 + extra_hits * 15)

    total = title_score + app_score + combined_bonus
    if title_score == 0 and app_score == 0:
        return (0, 0)
    return (title_score, total)


def match_windows(
    query: str, wins: list[Win] | None = None
) -> tuple[Win | None, list[Win]]:
    """Match *query* against visible windows.

    Returns (chosen, ambiguous):
    - If one window has the best title match (or best total score), returns (win, []).
    - If several tie and one is frontmost, returns (frontmost_win, []).
    - If several tie and none is frontmost, returns (None, tied_wins).
    - If nothing matches, returns (None, []).
    """
    q = (query or "").strip()
    if not q:
        front = _front()
        return (front, [])
    # Direct window reference "#2"
    if m := re.fullmatch(r"#(\d+)", q):
        win = window_by_number(int(m.group(1)))
        return (win, [])

    pool = wins if wins is not None else list_windows()
    scored: list[tuple[int, int, Win]] = []
    for w in pool:
        ts, total = _score_window(w, q)
        if total > 0:
            scored.append((ts, total, w))
    if not scored:
        return (None, [])

    # Sort best title match first, then total score, then frontmost
    scored.sort(key=lambda item: (item[0], item[1], int(item[2].frontmost)), reverse=True)
    best_ts, best_total = scored[0][0], scored[0][1]
    tied = [item[2] for item in scored if item[0] == best_ts and item[1] == best_total]
    if len(tied) == 1:
        return (tied[0], [])
    front_tied = [w for w in tied if w.frontmost]
    if len(front_tied) == 1:
        return (front_tied[0], [])
    return (None, tied)


def format_ambiguity_prompt(wins: list[Win]) -> str:
    """Ask the user which matching window they meant, listing titles."""
    listing = ", ".join(
        f'"{w.title}" ({w.app_name})' if w.title != w.app_name else f'"{w.app_name}"'
        for w in wins[:6]
    )
    return f"Multiple matching windows are open: {listing}. Which one should I use?"


def _find_hwnd(want: str, alias: str, min_rank: int = 1) -> Win | None:
    """Find a running macOS app window by name/title (case-insensitive, fuzzy)."""
    want_l = want.lower().strip()
    if min_rank <= 1:
        chosen, ambiguous = match_windows(want_l)
        if chosen is not None:
            _HWNDS[want_l] = chosen
            return chosen
        if ambiguous:
            return None

    alias_l = (alias or want_l).lower().strip()
    my_pid = psutil.Process().pid
    fg_pid = _front_pid()
    qwins = _quartz_windows()

    best: tuple[int, bool, Win] | None = None
    for app in _running_apps():
        pid = int(app.processIdentifier())
        if pid == my_pid or _automated(pid):
            continue
        loc_name = str(app.localizedName() or "")
        name_l = loc_name.lower()
        bundle_l = str(app.bundleIdentifier() or "").lower()
        entries = qwins.get(pid) or [{"title": loc_name, "window_id": 0, "x": 0, "y": 0, "w": 0, "h": 0}]
        for idx, meta in enumerate(entries):
            title = str(meta.get("title") or loc_name)
            title_l = title.lower()
            if title == "EV":
                continue
            app_hit = (
                name_l == alias_l
                or name_l == want_l
                or (bool(alias_l) and alias_l in name_l)
                or (bool(want_l) and want_l in name_l)
                or (bool(want_l) and want_l in bundle_l)
            )
            rank = (
                4
                if app_hit and (want_l in title_l or name_l == alias_l)
                else 3
                if title_l == want_l
                else 2
                if app_hit
                else 1
                if want_l and want_l in title_l
                else 0
            )
            if rank < min_rank:
                continue
            cand = (rank, pid == fg_pid, _make_win(app, idx, meta, frontmost=pid == fg_pid))
            if best is None or (cand[0], cand[1]) > (best[0], best[1]):
                best = cand
    if best is not None:
        win = best[2]
        if min_rank == 1:
            _HWNDS[want_l] = win
        return win
    return None


def _front() -> Win | None:
    """Return the frontmost non-EV window."""
    my_pid = psutil.Process().pid
    Cocoa, _, _ = _imports()
    ws = Cocoa.NSWorkspace.sharedWorkspace()
    front = ws.frontmostApplication()
    qwins = _quartz_windows()
    if front is not None:
        pid = int(front.processIdentifier())
        if pid != my_pid:
            entries = qwins.get(pid) or [{"title": str(front.localizedName() or "")}]
            return _make_win(front, 0, entries[0], frontmost=True)
    # Fallback: first visible non-EV window
    for pid, entries in qwins.items():
        if pid == my_pid or _automated(pid):
            continue
        app = Cocoa.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None:
            return _make_win(app, 0, entries[0], frontmost=True)
    return None


def _window(app: str) -> Win | None:
    want = (app or "").strip()
    if not want or want.lower() in {"active", "current", "this"}:
        return _front()
    if m := re.fullmatch(r"#(\d+)", want):
        return window_by_number(int(m.group(1)))
    return _find_hwnd(want.lower(), _APPS.get(want.lower(), want.lower()))


def app_window(app: str) -> Win | None:
    want = app.lower().strip()
    return _find_hwnd(want, _APPS.get(want, want), min_rank=2) if want else None


# -- focus -------------------------------------------------------------------------


def _same_ax_window(ax_a: Any, ax_b: Any, win: Win) -> bool:
    """Return True if *ax_a* and *ax_b* refer to the same window."""
    if ax_a is None or ax_b is None:
        return False
    if ax_a is ax_b:
        return True
    try:
        from CoreFoundation import CFEqual

        if CFEqual(ax_a, ax_b):
            return True
    except Exception:
        pass
    try:
        if ax_a == ax_b:
            return True
    except Exception:
        pass
    ta = str(_ax_get(ax_a, "AXTitle") or "").strip().lower()
    tb = str(_ax_get(ax_b, "AXTitle") or "").strip().lower()
    ra = _ax_rect(ax_a)
    rb = _ax_rect(ax_b)
    if ta and tb and ta == tb:
        if ra and rb:
            dist = sum(abs(a - b) for a, b in zip(ra, rb))
            return dist <= 30
        return True
    if ra and rb:
        dist = sum(abs(a - b) for a, b in zip(ra, rb))
        if dist <= 16:
            return True
    # Fallback against Win metadata if both rects agree
    if ra and win.w > 0 and win.h > 0:
        dist = abs(ra[0] - win.x) + abs(ra[1] - win.y) + abs(ra[2] - win.w) + abs(ra[3] - win.h)
        if dist <= 16 and (not tb or ta == tb):
            return True
    return False


def _is_window_focused(win: Win, ax_win: Any) -> bool:
    """Verify the app is frontmost AND AXFocusedWindow is *win*."""
    if _front_pid() != win.pid:
        return False
    trusted, _ = check_accessibility()
    if not trusted or ax_win is None:
        return True
    try:
        _, AS, _ = _imports()
        ax_app = AS.AXUIElementCreateApplication(win.pid)
        focused = _ax_get(ax_app, "AXFocusedWindow")
        if focused is None:
            # If the app only exposes a single window, frontmost app is enough.
            wins = _ax_get(ax_app, "AXWindows") or []
            return len(wins) <= 1
        return _same_ax_window(focused, ax_win, win)
    except Exception:
        return False


def focus(win: Win | int) -> bool:
    """Activate *win*'s app, AXRaise + AXMain + AXFocused, verify AXFocusedWindow.

    Retries twice; as a last resort clicks the middle of the window's title bar
    with CGEvent. Returns True only when focus is confirmed.
    """
    if not isinstance(win, Win):
        return False
    Cocoa, AS, _ = _imports()
    app = Cocoa.NSRunningApplication.runningApplicationWithProcessIdentifier_(win.pid)
    if app is None:
        return False
    trusted, _ = check_accessibility()
    ax_win = _ax_window_for(win) if trusted else None

    for attempt in range(3):
        app.activateWithOptions_(Cocoa.NSApplicationActivateIgnoringOtherApps)
        if trusted:
            if ax_win is None:
                ax_win = _ax_window_for(win)
            if ax_win is not None:
                try:
                    AS.AXUIElementPerformAction(ax_win, "AXRaise")
                except Exception:
                    pass
                _ax_set(ax_win, "AXMain", True)
                _ax_set(ax_win, "AXFocused", True)
        time.sleep(0.15 + attempt * 0.05)
        if _is_window_focused(win, ax_win):
            return True

    # Last resort: click the middle of the window's title bar with CGEvent
    if win.w > 40 and win.h > 40:
        title_x = int(win.x + win.w // 2)
        title_y = int(win.y + min(14, max(8, win.h // 20)))
        click_at(title_x, title_y)
        time.sleep(0.2)
        if trusted and ax_win is None:
            ax_win = _ax_window_for(win)
        if _is_window_focused(win, ax_win):
            return True

    return False


# -- real input (Quartz CGEvent) ---------------------------------------------------


def aim(el: Any) -> None:
    if _is_gliding() and el.w and el.h:
        CURSOR.update(
            target=(el.x - el.w / 2, el.y - el.h / 2, el.x + el.w / 2, el.y + el.h / 2),
            target_t=time.time(),
        )


def _mouse_pos() -> tuple[float, float]:
    _, _, Quartz = _imports()
    ev = Quartz.CGEventCreate(None)
    pt = Quartz.CGEventGetLocation(ev)
    return float(pt.x), float(pt.y)


def _post_mouse(ev_type: int, x: float, y: float, button: int, click_state: int = 1) -> None:
    _, _, Quartz = _imports()
    ev = Quartz.CGEventCreateMouseEvent(None, ev_type, (float(x), float(y)), button)
    if click_state != 1:
        Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, click_state)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)


def _glide(x: int, y: int) -> None:
    from ev.cursor_render import flight

    _, _, Quartz = _imports()
    p0 = _mouse_pos()
    ms = 250 + min(200, math.dist(p0, (x, y)) / 5)
    CURSOR["state"] = "flying"
    steps = 30
    for i in range(1, steps + 1):
        px, py = flight(p0, (x, y), i / steps)
        CURSOR.update(x=px, y=py)
        _post_mouse(Quartz.kCGEventMouseMoved, px, py, Quartz.kCGMouseButtonLeft)
        time.sleep(ms / 1000 / steps)


def click_at(x: int, y: int, *, double: bool = False, right: bool = False) -> None:
    """Move the real mouse to screen point (x, y) and click via Quartz CGEvent."""
    _, _, Quartz = _imports()
    if _is_gliding():
        _glide(int(x), int(y))
        CURSOR.update(x=x, y=y, state="click", click_t=time.time())
    _post_mouse(Quartz.kCGEventMouseMoved, x, y, Quartz.kCGMouseButtonLeft)
    time.sleep(0.05)
    if right:
        down, up, btn = (
            Quartz.kCGEventRightMouseDown,
            Quartz.kCGEventRightMouseUp,
            Quartz.kCGMouseButtonRight,
        )
    else:
        down, up, btn = (
            Quartz.kCGEventLeftMouseDown,
            Quartz.kCGEventLeftMouseUp,
            Quartz.kCGMouseButtonLeft,
        )
    clicks = 2 if double else 1
    for i in range(1, clicks + 1):
        _post_mouse(down, x, y, btn, click_state=i)
        _post_mouse(up, x, y, btn, click_state=i)
        time.sleep(0.05)


def click_element(
    win: Win,
    el: _El,
    *,
    double: bool = False,
    right: bool = False,
) -> bool:
    """Try AXPress first (no mouse needed), then fall back to real CGEvent click."""
    aim(el)
    if not double and not right:
        trusted, _ = check_accessibility()
        if trusted:
            key = (win.pid, win.index, el.name, el.type, el.x, el.y)
            ax_el = _AX_REFS.get(key)
            if ax_el is not None:
                try:
                    _, AS, _ = _imports()
                    if AS.AXUIElementPerformAction(ax_el, "AXPress") == 0:
                        return True
                except Exception:
                    pass
    click_at(el.x, el.y, double=double, right=right)
    return True


def _translate_combo(combo: str) -> list[str]:
    """Translate Windows-style shortcuts from the model into macOS equivalents."""
    raw = [k.strip().lower() for k in combo.split("+") if k.strip()]
    keys = [_MOD_ALIASES.get(k, k) for k in raw]
    # Single 'win' -> Spotlight (cmd+space)
    if keys == ["win"]:
        return ["cmd", "space"]
    if keys == ["alt", "f4"] or keys == ["f4", "alt"]:
        return ["cmd", "q"]
    if keys == ["alt", "tab"] or keys == ["tab", "alt"]:
        return ["cmd", "tab"]
    if "ctrl" in keys and "cmd" not in keys:
        non_mods = [k for k in keys if k not in ("ctrl", "shift", "alt", "win")]
        if len(non_mods) == 1 and non_mods[0] in _WIN_TO_MAC_CTRL:
            keys = ["cmd" if k == "ctrl" else k for k in keys]
    return ["cmd" if k == "win" else k for k in keys]


def press(combo: str) -> None:
    """Press a key or shortcut combo on macOS via Quartz CGEvent."""
    _, _, Quartz = _imports()
    keys = _translate_combo(combo)
    flag_map = {
        "cmd": Quartz.kCGEventFlagMaskCommand,
        "ctrl": Quartz.kCGEventFlagMaskControl,
        "alt": Quartz.kCGEventFlagMaskAlternate,
        "shift": Quartz.kCGEventFlagMaskShift,
    }
    flags = 0
    main_keys: list[str] = []
    for k in keys:
        if k in flag_map:
            flags |= flag_map[k]
        else:
            main_keys.append(k)
    if not main_keys and flags:
        return
    for k in main_keys:
        if k not in _KEYCODES:
            raise ValueError(f"Unknown key: {k}")
        code = _KEYCODES[k]
        down = Quartz.CGEventCreateKeyboardEvent(None, code, True)
        up = Quartz.CGEventCreateKeyboardEvent(None, code, False)
        if flags:
            Quartz.CGEventSetFlags(down, flags)
            Quartz.CGEventSetFlags(up, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
        time.sleep(0.015)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
        time.sleep(0.015)


def type_text(text: str, newline: str = "enter") -> None:
    """Type Unicode text (including emoji) in chunks of 20 characters via CGEvent."""
    _, _, Quartz = _imports()
    parts = text.split("\n")
    for p_idx, part in enumerate(parts):
        for i in range(0, len(part), 20):
            chunk = part[i : i + 20]
            if _is_gliding():
                CURSOR.update(state="typing", typed=CURSOR["typed"] + chunk)
            utf16_len = len(chunk.encode("utf-16-le")) // 2
            down = Quartz.CGEventCreateKeyboardEvent(None, 0, True)
            up = Quartz.CGEventCreateKeyboardEvent(None, 0, False)
            Quartz.CGEventKeyboardSetUnicodeString(down, utf16_len, chunk)
            Quartz.CGEventKeyboardSetUnicodeString(up, utf16_len, chunk)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
            time.sleep(0.02)
        if p_idx < len(parts) - 1:
            press(newline)


# -- AppleScript browser helpers & tab switching -----------------------------------


def open_url(url: str, browser: str | None = None) -> None:
    """Open *url* in *browser* (e.g. 'Google Chrome' or 'Safari') using `open -a`."""
    from ev.server.pc_control import normalize_browser

    app = normalize_browser(browser)
    cmd = ["open", "-a", app, url] if app else ["open", url]
    subprocess.run(cmd, check=True)


def frontmost_app() -> str:
    """Return the frontmost macOS application process name via AppleScript."""
    script = (
        'tell application "System Events" to get name of first application process '
        "whose frontmost is true"
    )
    try:
        r = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def active_tab_url(browser: str) -> str:
    """Return the active tab URL of *browser*'s front window via AppleScript."""
    from ev.server.pc_control import normalize_browser

    app = normalize_browser(browser)
    if app == "Safari":
        prop = "current tab"
    elif app == "Google Chrome":
        prop = "active tab"
    else:
        return ""
    script = f'''
    tell application "System Events"
        if not (exists process "{app}") then return ""
    end tell
    tell application "{app}"
        if (count of windows) = 0 then return ""
        try
            return (URL of {prop} of front window as text)
        on error
            return ""
        end try
    end tell
    '''
    try:
        r = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def is_site_active(site: str, browser: str | None = None) -> bool:
    """Confirm *browser* (or Safari/Chrome if unspecified) is frontmost and its
    active tab URL contains *site* (read via AppleScript)."""
    from ev.server.pc_control import normalize_browser, site_in_url

    front = frontmost_app()
    if not front:
        return False
    front_norm = normalize_browser(front)
    if browser is not None:
        want = normalize_browser(browser)
        if not want or front_norm != want:
            return False
        target = want
    else:
        if front_norm not in ("Google Chrome", "Safari"):
            return False
        target = front_norm
    url = active_tab_url(target)
    return site_in_url(site, url)


def switch_to_tab(
    site: str,
    browser: str | None = None,
    *,
    open_if_missing: bool = False,
) -> bool:
    """Switch to an open Safari or Google Chrome tab matching *site* (URL or title).

    When *browser* is specified (or detected in *site*), only that browser is
    searched. If *open_if_missing* is True and no matching tab exists, opens a
    new tab with *site* in that browser.
    """
    from ev.server.pc_control import (
        detect_browser,
        normalize_browser,
        strip_browser_clause,
    )

    requested = normalize_browser(browser) if browser is not None else detect_browser(site)
    cleaned = strip_browser_clause(site).strip()
    needle = (
        cleaned.lower()
        .removeprefix("https://")
        .removeprefix("http://")
        .removeprefix("www.")
    )
    if len(needle) < 3:
        return False
    safe = needle.replace("\\", "\\\\").replace('"', '\\"')
    if "google.com" in needle:
        cond = f'(u contains "{safe}") or (nm contains "{safe}")'
    else:
        cond = (
            f'(u does not contain "google.com/search") and '
            f'((u contains "{safe}") or (nm contains "{safe}"))'
        )
    scripts = {
        "Safari": f'''
            tell application "System Events"
                if not (exists process "Safari") then return "NO"
            end tell
            tell application "Safari"
                repeat with w in windows
                    set idx to 0
                    repeat with t in tabs of w
                        set idx to idx + 1
                        set u to ""
                        set nm to ""
                        try
                            set u to (URL of t as text)
                        end try
                        try
                            set nm to (name of t as text)
                        end try
                        if {cond} then
                            set current tab of w to t
                            set index of w to 1
                            activate
                            return "OK"
                        end if
                    end repeat
                end repeat
            end tell
            return "NO"
            ''',
        "Google Chrome": f'''
            tell application "System Events"
                if not (exists process "Google Chrome") then return "NO"
            end tell
            tell application "Google Chrome"
                repeat with w in windows
                    set idx to 0
                    repeat with t in tabs of w
                        set idx to idx + 1
                        set u to ""
                        set nm to ""
                        try
                            set u to (URL of t as text)
                        end try
                        try
                            set nm to (title of t as text)
                        end try
                        if {cond} then
                            set active tab index of w to idx
                            set index of w to 1
                            activate
                            return "OK"
                        end if
                    end repeat
                end repeat
            end tell
            return "NO"
            ''',
    }
    if browser is not None:
        targets = [requested] if requested in scripts else []
    elif requested is not None:
        targets = [requested] if requested in scripts else []
    else:
        targets = ["Safari", "Google Chrome"]

    for app in targets:
        script = scripts[app]
        try:
            r = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if r.returncode == 0 and r.stdout.strip() == "OK":
                return True
        except Exception:
            continue

    if open_if_missing and targets:
        url = (
            cleaned
            if cleaned.startswith(("http://", "https://"))
            else f"https://{cleaned}"
        )
        open_url(url, browser=targets[0])
        return True
    return False


# -- Accessibility snapshot --------------------------------------------------------


def _walk_snapshot(win: Win, ax_win: Any, unnamed: bool = False) -> list[_El]:
    """Single breadth-first AXUIElement walk of *ax_win* across ALL displays."""
    vx0, vy0, vx1, vy1 = virtual_desktop_bounds()
    wrect = _ax_rect(ax_win)
    if wrect:
        wl, wt, ww, wh = wrect
        wr, wb = wl + ww, wt + wh
    else:
        wl, wt, wr, wb = vx0, vy0, vx1, vy1

    is_anki = _is_anki_app(win.bundle_id, win.app_name)
    deadline = time.monotonic() + _WALK_BUDGET_S
    q: collections.deque[tuple[Any, int]] = collections.deque([(ax_win, 0)])
    els: list[_El] = []
    seen_ax = 0

    while q and len(els) < _MAX_ELEMENTS and time.monotonic() < deadline:
        node, depth = q.popleft()
        seen_ax += 1
        if seen_ax > 2500:
            break
        if _ax_get(node, "AXHidden") is True:
            continue
        role = str(_ax_get(node, "AXRole") or "")
        subrole = str(_ax_get(node, "AXSubrole") or "")
        if role in _ROLE_MAP:
            is_heading = role == "AXHeading" or (
                role == "AXStaticText" and subrole == "AXHeading"
            )
            if role != "AXStaticText" or is_heading:
                rect = _ax_rect(node)
                if rect:
                    rx, ry, rw, rh = rect
                    cx, cy = rx + rw // 2, ry + rh // 2
                    pad = 24 if is_anki else 8
                    on_screen = (
                        rw > 0
                        and rh > 0
                        and vx0 <= cx <= vx1
                        and vy0 <= cy <= vy1
                        and wl - pad <= cx <= wr + pad
                        and wt - pad <= cy <= wb + pad
                    )
                    if on_screen:
                        kind = "Heading" if is_heading else _ROLE_MAP[role]
                        name = _ax_name(node)
                        is_pw = subrole == "AXSecureTextField"
                        if name or is_pw or (unnamed and kind in _CLICKABLE_KINDS):
                            el = _El(name, kind, cx, cy, is_pw, rw, rh)
                            els.append(el)
                            _AX_REFS[(win.pid, win.index, name, kind, cx, cy)] = node
                elif is_anki and role == "AXButton":
                    # Qt/Anki sometimes exposes AXButton names without rects on children.
                    name = _ax_name(node)
                    if name:
                        cx = win.x + win.w // 2 if win.w else 0
                        cy = win.y + win.h // 2 if win.h else 0
                        el = _El(name, "Button", cx, cy, False, 0, 0)
                        els.append(el)
                        _AX_REFS[(win.pid, win.index, name, "Button", cx, cy)] = node
        if depth < _MAX_DEPTH:
            kids = _ax_get(node, "AXChildren")
            if kids:
                for child in kids:
                    q.append((child, depth + 1))
    return els


def _snapshot(win: Win, fresh: bool = False, unnamed: bool = False) -> list[_El]:
    """Breadth-first AXUIElement walk with Electron 300ms retry and Anki Qt handling."""
    trusted, _ = check_accessibility()
    if not trusted:
        return []
    key = win.NativeWindowHandle
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit and not fresh and not unnamed and now - hit[0] < _TTL_S:
        return hit[1]

    _, AS, _ = _imports()
    ident = f"{win.bundle_id} {win.app_name}".lower()
    if _is_electron_app(win.bundle_id, win.app_name) or any(
        h in ident for h in _CHROMIUM_HINTS
    ):
        ax_app = AS.AXUIElementCreateApplication(win.pid)
        _ax_set(ax_app, "AXManualAccessibility", True)
        _ax_set(ax_app, "AXEnhancedUserInterface", True)

    ax_win = _ax_window_for(win)
    if ax_win is None:
        return []

    els = _walk_snapshot(win, ax_win, unnamed=unnamed)
    # VS Code / Electron apps populate their AX tree asynchronously after
    # AXManualAccessibility=True: wait 300 ms and read again if sparse (< 10).
    if _is_electron_app(win.bundle_id, win.app_name) and len(els) < 10:
        time.sleep(_ELECTRON_WAIT_S)
        ax_win = _ax_window_for(win) or ax_win
        els = _walk_snapshot(win, ax_win, unnamed=unnamed)

    # Anki (Qt): if the matched window gave no elements, scan AXWindows for AXButtons.
    if _is_anki_app(win.bundle_id, win.app_name) and not els:
        for info in _ax_window_infos(win.pid, win.bundle_id, win.app_name):
            cand = _walk_snapshot(win, info["el"], unnamed=unnamed)
            if cand:
                els = cand
                break

    if not unnamed:
        _CACHE[key] = (now, els)
    return els


def focus_editor(win: Win) -> bool:
    """Place the cursor in the main AXTextArea / editor of *win* before typing.

    Leaves focus alone if an editable non-password field is already focused,
    if a modal dialog/sheet is open over *win*, or if *win* is a browser.
    """
    if is_browser_window(win) or _dialogs(win):
        return False
    trusted, _ = check_accessibility()
    if not trusted:
        return False
    cur = _focused_ax_element(win)
    if cur is not None:
        role = str(_ax_get(cur, "AXRole") or "")
        subrole = str(_ax_get(cur, "AXSubrole") or "")
        if subrole == "AXSecureTextField":
            return False
        if role in ("AXTextArea", "AXTextField", "AXSearchField", "AXComboBox"):
            return True

    # Find the main AXTextArea (or largest non-password Edit control) in win.
    els = _snapshot(win, fresh=True, unnamed=True)
    candidates: list[tuple[int, int, _El, Any]] = []
    for e in els:
        if e.password or e.type != "Edit":
            continue
        ax_el = _AX_REFS.get((win.pid, win.index, e.name, e.type, e.x, e.y))
        role = str(_ax_get(ax_el, "AXRole") or "") if ax_el is not None else ""
        area = e.w * e.h
        if role == "AXTextArea" or area >= 4000:
            candidates.append((1 if role == "AXTextArea" else 0, area, e, ax_el))
    if not candidates:
        return False
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    _, _, el, ax_el = candidates[0]
    if ax_el is not None and _ax_set(ax_el, "AXFocused", True):
        time.sleep(0.05)
        return True
    if el.x > 0 and el.y > 0:
        click_at(el.x, el.y)
        time.sleep(0.05)
        return True
    return False


def _texts(win: Win, limit: int = 15) -> list[str]:
    """Read short AXStaticText / value strings (e.g. Calculator display '42')."""
    trusted, _ = check_accessibility()
    if not trusted or is_browser_window(win):
        return []
    ax_win = _ax_window_for(win)
    if ax_win is None:
        return []
    deadline = time.monotonic() + 1.0
    q: collections.deque[tuple[Any, int]] = collections.deque([(ax_win, 0)])
    out: list[str] = []
    seen = 0
    while q and len(out) < limit and seen < 400 and time.monotonic() < deadline:
        node, depth = q.popleft()
        seen += 1
        role = str(_ax_get(node, "AXRole") or "")
        if role == "AXStaticText":
            val = _ax_get(node, "AXValue")
            txt = str(val if val is not None else _ax_name(node)).strip()
            if (
                txt
                and len(txt) <= 120
                and any(ch.isalnum() for ch in txt)
                and txt not in out
            ):
                out.append(txt)
        if depth < _MAX_DEPTH:
            kids = _ax_get(node, "AXChildren")
            if kids:
                for child in kids:
                    q.append((child, depth + 1))
    return out


def _dialogs(win: Win) -> set[str]:
    """Names of secondary sheets/dialogs open over *win*."""
    trusted, _ = check_accessibility()
    if not trusted:
        return set()
    try:
        _, AS, _ = _imports()
        ax_app = AS.AXUIElementCreateApplication(win.pid)
        wins = _ax_get(ax_app, "AXWindows") or []
        names: set[str] = set()
        for idx, w in enumerate(wins):
            if idx == win.index:
                continue
            subrole = str(_ax_get(w, "AXSubrole") or "")
            if subrole in ("AXDialog", "AXSheet", "AXSystemDialog"):
                nm = _ax_name(w)
                if nm:
                    names.add(nm)
        return names
    except Exception:
        return set()


def _has_password_field(win: Win) -> bool:
    if is_focused_password(win):
        return True
    return any(e.password for e in _snapshot(win, fresh=True))


# -- single-window screenshot (CGWindowListCreateImage -> PIL) ---------------------


def _grab_window(win: Win) -> tuple[Any | None, str]:
    """Capture only *win* via CGWindowListCreateImage and return (PIL.Image, err)."""
    ok, msg = check_screen_recording()
    if not ok:
        return None, msg
    if _has_password_field(win):
        return (
            None,
            "A password field is on screen, so I won't send a picture of it. Click it yourself.",
        )
    _, _, Quartz = _imports()
    from PIL import Image

    wid = win.window_id
    bounds = Quartz.CGRectMake(win.x, win.y, max(1, win.w), max(1, win.h))
    if not wid:
        qwins = _quartz_windows().get(win.pid) or []
        if 0 <= win.index < len(qwins):
            m = qwins[win.index]
            wid = m["window_id"]
            bounds = Quartz.CGRectMake(m["x"], m["y"], max(1, m["w"]), max(1, m["h"]))
    if not wid:
        return None, f"Couldn't find a window ID for {win.Name}."

    cg_img = Quartz.CGWindowListCreateImage(
        bounds,
        Quartz.kCGWindowListOptionIncludingWindow,
        wid,
        Quartz.kCGWindowImageBoundsIgnoreFraming,
    )
    if cg_img is None:
        return None, SCREEN_RECORDING_MSG

    width = Quartz.CGImageGetWidth(cg_img)
    height = Quartz.CGImageGetHeight(cg_img)
    bpr = Quartz.CGImageGetBytesPerRow(cg_img)
    provider = Quartz.CGImageGetDataProvider(cg_img)
    data = bytes(Quartz.CGDataProviderCopyData(provider))
    img = Image.frombytes("RGBA", (width, height), data, "raw", "BGRA", bpr, 1)
    return img.convert("RGB"), ""


_POINT_PROMPT = (
    "Small numbered blue tags mark the clickable things in this screenshot of a window. "
    'Which tag number is on: "{t}"? Reply with only the number, or NONE if it isn\'t there.'
)
_COORD_PROMPT = (
    'This is a single window screenshot ({w}x{h} pixels). Where is "{t}"? '
    "Reply with ONLY two integers 'x y' for its center in this image, or NONE if it isn't there."
)


def _locate(win: Win, target: str) -> tuple[tuple[int, int] | None, str]:
    """Locate a described target via set-of-marks screenshot (single window only),
    falling back to direct pixel coordinates when the AX tree is empty (e.g. Anki/Qt)."""
    from PIL import ImageDraw, ImageFont

    from ev.server import vision_mode

    img, err = _grab_window(win)
    if img is None:
        return None, err

    marks = [e for e in _snapshot(win, fresh=True, unnamed=True) if e.type != "Heading"][:150]
    if not marks:
        orig_w, orig_h = img.width, img.height
        k = min(1.0, 1600 / orig_w)
        send_img = img.resize((round(orig_w * k), round(img.height * k))) if k < 1 else img
        buf = io.BytesIO()
        send_img.save(buf, "JPEG", quality=85)
        said = vision_mode.look(
            base64.b64encode(buf.getvalue()).decode(),
            target,
            prompt=_COORD_PROMPT.format(w=send_img.width, h=send_img.height, t=target),
            local=False,
            prefer="nano-omni",
        )
        m = re.search(r"(\d+)\s*[,\s]\s*(\d+)", said or "")
        if not m:
            return None, ""
        ix, iy = int(m.group(1)), int(m.group(2))
        if not (0 <= ix <= send_img.width and 0 <= iy <= send_img.height):
            return None, ""
        scale_x = (win.w or orig_w) / max(1, send_img.width)
        scale_y = (win.h or orig_h) / max(1, send_img.height)
        return (round(win.x + ix * scale_x), round(win.y + iy * scale_y)), ""

    scale_x = img.width / max(1, win.w) if win.w else 1.0
    scale_y = img.height / max(1, win.h) if win.h else 1.0
    draw, font = ImageDraw.Draw(img), ImageFont.load_default(size=15)
    for n, e in enumerate(marks, 1):
        x = (e.x - e.w // 2 - win.x) * scale_x
        y = (e.y - e.h // 2 - win.y) * scale_y
        tw = draw.textlength(str(n), font=font)
        draw.rectangle((x, y, x + tw + 4, y + 16), fill=(10, 132, 255))
        draw.text((x + 2, y), str(n), fill=(230, 242, 255), font=font)

    k = min(1.0, 1600 / img.width)
    if k < 1:
        img = img.resize((round(img.width * k), round(img.height * k)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    said = vision_mode.look(
        base64.b64encode(buf.getvalue()).decode(),
        target,
        prompt=_POINT_PROMPT.format(t=target),
        local=False,
        prefer="nano-omni",
    )
    m = re.search(r"\d+", said or "")
    if not m or not 1 <= int(m[0]) <= len(marks):
        return None, ""
    hit = marks[int(m[0]) - 1]
    return (hit.x, hit.y), ""
