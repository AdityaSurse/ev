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
_CACHE: dict[tuple[int, int], tuple[float, list[_El]]] = {}
_AX_REFS: dict[tuple[int, int, str, str, int, int], Any] = {}
_TTL_S = 15.0
_MAX_DEPTH = 25
_MAX_ELEMENTS = 400
_WALK_BUDGET_S = 1.5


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


def _ax_enable_web(ax_app: Any, bundle_id: str, app_name: str) -> None:
    """Ask Chromium and Electron apps to expose their accessibility tree."""
    _ax_set(ax_app, "AXManualAccessibility", True)
    ident = f"{bundle_id} {app_name}".lower()
    if any(h in ident for h in _CHROMIUM_HINTS):
        _ax_set(ax_app, "AXEnhancedUserInterface", True)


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


def _ax_window_for(win: Win) -> Any:
    """Return the AXUIElement for *win* (focused window or AXWindows[index])."""
    _, AS, _ = _imports()
    ax_app = AS.AXUIElementCreateApplication(win.pid)
    _ax_enable_web(ax_app, win.bundle_id, win.app_name)
    wins = _ax_get(ax_app, "AXWindows")
    if wins and 0 <= win.index < len(wins):
        return wins[win.index]
    focused = _ax_get(ax_app, "AXFocusedWindow")
    if focused is not None:
        return focused
    if wins:
        return wins[0]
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


def _quartz_windows() -> dict[int, list[dict[str, Any]]]:
    """On-screen normal layer-0 windows grouped by owning PID."""
    _, _, Quartz = _imports()
    info = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID
    ) or []
    by_pid: dict[int, list[dict[str, Any]]] = {}
    for item in info:
        if item.get("kCGWindowLayer", 0) != 0:
            continue
        pid = int(item.get("kCGWindowOwnerPID", 0) or 0)
        bounds = item.get("kCGWindowBounds") or {}
        w = int(bounds.get("Width", 0) or 0)
        h = int(bounds.get("Height", 0) or 0)
        if not pid or w < 40 or h < 40:
            continue
        by_pid.setdefault(pid, []).append(
            {
                "window_id": int(item.get("kCGWindowNumber", 0) or 0),
                "title": str(item.get("kCGWindowName", "") or ""),
                "owner": str(item.get("kCGWindowOwnerName", "") or ""),
                "x": int(bounds.get("X", 0) or 0),
                "y": int(bounds.get("Y", 0) or 0),
                "w": w,
                "h": h,
            }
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


def _make_win(app: Any, idx: int, meta: dict[str, Any]) -> Win:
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
    )


def _find_hwnd(want: str, alias: str, min_rank: int = 1) -> Win | None:
    """Find a running macOS app window by localized name (case-insensitive, fuzzy)."""
    want_l = want.lower().strip()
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
            cand = (rank, pid == fg_pid, _make_win(app, idx, meta))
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
            return _make_win(front, 0, entries[0])
    # Fallback: first visible non-EV window
    for pid, entries in qwins.items():
        if pid == my_pid or _automated(pid):
            continue
        app = Cocoa.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None:
            return _make_win(app, 0, entries[0])
    return None


def _window(app: str) -> Win | None:
    want = (app or "").lower().strip()
    if not want or want in {"active", "current", "this"}:
        return _front()
    return _find_hwnd(want, _APPS.get(want, want))


def app_window(app: str) -> Win | None:
    want = app.lower().strip()
    return _find_hwnd(want, _APPS.get(want, want), min_rank=2) if want else None


# -- focus -------------------------------------------------------------------------


def focus(win: Win | int) -> bool:
    """Activate *win*'s app and AXRaise/AXMain the window. True only if frontmost."""
    if not isinstance(win, Win):
        return False
    Cocoa, AS, _ = _imports()
    app = Cocoa.NSRunningApplication.runningApplicationWithProcessIdentifier_(win.pid)
    if app is None:
        return False
    app.activateWithOptions_(Cocoa.NSApplicationActivateIgnoringOtherApps)
    trusted, _ = check_accessibility()
    if trusted:
        ax_win = _ax_window_for(win)
        if ax_win is not None:
            try:
                AS.AXUIElementPerformAction(ax_win, "AXRaise")
            except Exception:
                pass
            _ax_set(ax_win, "AXMain", True)
    time.sleep(0.15)
    return _front_pid() == win.pid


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


def _snapshot(win: Win, fresh: bool = False, unnamed: bool = False) -> list[_El]:
    """Breadth-first AXUIElement walk: max depth 25, max 400 elements, 1.5 s budget."""
    trusted, _ = check_accessibility()
    if not trusted:
        return []
    key = win.NativeWindowHandle
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit and not fresh and not unnamed and now - hit[0] < _TTL_S:
        return hit[1]

    _, _, Quartz = _imports()
    ax_win = _ax_window_for(win)
    if ax_win is None:
        return []

    disp = Quartz.CGMainDisplayID()
    sw = Quartz.CGDisplayPixelsWide(disp)
    sh = Quartz.CGDisplayPixelsHigh(disp)
    wrect = _ax_rect(ax_win)
    if wrect:
        wl, wt, ww, wh = wrect
        wr, wb = wl + ww, wt + wh
    else:
        wl, wt, wr, wb = 0, 0, sw, sh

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
                    on_screen = (
                        rw > 0
                        and rh > 0
                        and 0 <= cx <= sw
                        and 0 <= cy <= sh
                        and wl - 8 <= cx <= wr + 8
                        and wt - 8 <= cy <= wb + 8
                    )
                    if on_screen:
                        kind = "Heading" if is_heading else _ROLE_MAP[role]
                        name = _ax_name(node)
                        is_pw = subrole == "AXSecureTextField"
                        if name or is_pw or (unnamed and kind in _CLICKABLE_KINDS):
                            el = _El(name, kind, cx, cy, is_pw, rw, rh)
                            els.append(el)
                            _AX_REFS[(win.pid, win.index, name, kind, cx, cy)] = node
        if depth < _MAX_DEPTH:
            kids = _ax_get(node, "AXChildren")
            if kids:
                for child in kids:
                    q.append((child, depth + 1))

    if not unnamed:
        _CACHE[key] = (now, els)
    return els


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


def _locate(win: Win, target: str) -> tuple[tuple[int, int] | None, str]:
    """Locate a described target via set-of-marks screenshot (single window only)."""
    from PIL import ImageDraw, ImageFont

    from ev.server import vision_mode

    img, err = _grab_window(win)
    if img is None:
        return None, err

    marks = [e for e in _snapshot(win, fresh=True, unnamed=True) if e.type != "Heading"][:150]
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
