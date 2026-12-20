"""EV desktop control: real clicks and key presses across macOS and Windows.

Shared facade holding:
- Tool schemas (TOOLS / NAMES) with Mac app examples
- Safety rules (OWASP LLM06): risky-word confirmations, risky key combos
  (macOS + Windows), submit-on-Enter checks, and password field refusal
- Element numbering/formatting (_SHOWN, _elements, _numbered, _find)
- Backend selection at import: desktop_control_mac on darwin, desktop_control_win on win32
"""

from __future__ import annotations

import re
import sys
import time
from typing import Any, NamedTuple

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "desktop_windows",
            "description": "List every visible window ordered front to back, numbered with app name, title, "
            "position/size, and whether it is frontmost. Pass select (number or app/title) to focus that window.",
            "parameters": {
                "type": "object",
                "properties": {
                    "select": {
                        "description": "Optional 1-based window number or app/title query to focus."
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_elements",
            "description": "List the buttons, links, menus, fields and section headings visible in a desktop app window "
            "(any app, incl. the browser's own prompts), numbered in page order. Use before desktop_click. The numbers are only ids: "
            "'the first result/video' is the first one under the matching heading, not #1.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app": {
                        "type": "string",
                        "description": "App name, e.g. Safari, Finder, System Settings, Notes, Calculator; empty = the active window",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_click",
            "description": "Really click (AXPress or mouse) an item in a desktop app window: its number "
            "from desktop_elements (id, preferred: exact) or its visible name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "name": {"type": "string"},
                    "app": {"type": "string"},
                    "double": {"type": "boolean"},
                    "right": {"type": "boolean"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_point",
            "description": "Last resort, by sight: when what you need isn't in desktop_elements (an icon "
            "without a name, a picture, something only visible) or clicks there do nothing, describe "
            "it and EV looks at the front window and clicks it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "What it looks like and where, e.g. 'the heart icon under the video'",
                    },
                    "app": {"type": "string"},
                    "double": {"type": "boolean"},
                    "right": {"type": "boolean"},
                },
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_type",
            "description": "Type text with the real keyboard into a field (its number from desktop_elements "
            "as id, or its name) or the focused field of a desktop app (e.g. Notes, Safari, TextEdit).",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "id": {"type": "integer"},
                    "field": {"type": "string"},
                    "app": {"type": "string"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_keys",
            "description": "Press a real key or shortcut in a desktop app, e.g. 'f12', 'cmd+s', 'cmd+option+i', 'enter', 'cmd+tab' (Windows combos like 'ctrl+s' are translated on macOS).",
            "parameters": {
                "type": "object",
                "properties": {"keys": {"type": "string"}, "app": {"type": "string"}},
                "required": ["keys"],
            },
        },
    },
]
NAMES = {t["function"]["name"] for t in TOOLS}

_RISKY = re.compile(
    r"\b(delete|remove|erase|format|uninstall|install|send|post|publish|submit|buy|pay|purchase|order|"
    r"transfer|empty recycle|empty trash|reset|sign out|log ?out|shut ?down|restart|turn off|allow|grant|accept|agree)\b"
    r"|^close( tab| window)?$",
    re.I,
)
_TEXT_BOXES = {"Edit", "Document", "ComboBox"}
_RISKY_KEYS = {
    # Windows
    "alt+f4",
    "ctrl+w",
    "ctrl+shift+w",
    "shift+delete",
    "delete",
    "ctrl+shift+delete",
    "ctrl+alt+delete",
    "win+l",
    # macOS
    "cmd+q",
    "cmd+w",
    "cmd+shift+w",
    "cmd+delete",
    "cmd+backspace",
    "cmd+shift+delete",
    "cmd+shift+backspace",
    "cmd+alt+esc",
    "cmd+option+esc",
}
_SUBMIT_KEYS = {
    "enter",
    "return",
    "ctrl+enter",
    "ctrl+return",
    "cmd+enter",
    "cmd+return",
}
_OUTBOUND = re.compile(
    r"\b(send|post|publish|submit|reply|tweet|comment|share|buy|pay|purchase|"
    r"place order|checkout|check out|transfer)\b",
    re.I,
)
_SEARCH_BOX = re.compile(r"search|address|find|filter|url|go to", re.I)

_KEY_ALIASES = {
    "control": "ctrl",
    "del": "delete",
    "command": "cmd",
    "super": "cmd",
    "meta": "cmd",
    "option": "alt",
    "opt": "alt",
    "escape": "esc",
}
_MODIFIERS = ("cmd", "ctrl", "shift", "alt", "win")


def _risky_combo(combo: str) -> bool:
    """Is this a key combo that needs the user's yes? Normalizes aliases and modifier order."""
    keys = [
        _KEY_ALIASES.get(k.strip().lower(), k.strip().lower())
        for k in combo.split("+")
        if k.strip()
    ]
    mods = sorted((k for k in keys if k in _MODIFIERS), key=_MODIFIERS.index)
    rest = [k for k in keys if k not in _MODIFIERS]
    norm = "+".join(mods + rest)
    if norm in _RISKY_KEYS:
        return True
    # Also check macOS translation (e.g. ctrl+w -> cmd+w, alt+f4 -> cmd+q)
    if norm == "alt+f4":
        return True
    if "ctrl" in mods and len(rest) == 1 and rest[0] == "w":
        return True
    return False


GLIDE = False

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


class _El(NamedTuple):
    name: str
    type: str
    x: int
    y: int
    password: bool
    w: int = 0
    h: int = 0


# Select platform backend at import
_backend: Any
if sys.platform == "darwin":
    from ev.server import desktop_control_mac as _backend
elif sys.platform == "win32":
    from ev.server import desktop_control_win as _backend
else:
    raise ImportError(
        f"EV desktop control is supported on macOS and Windows (got {sys.platform})."
    )

# Share the single mutable CURSOR dict between facade and backend
_backend.CURSOR = CURSOR

# Re-export platform backend handles & functions for existing callers
Win = getattr(_backend, "Win", None)
_HWNDS = _backend._HWNDS
_find_hwnd = _backend._find_hwnd
_window = _backend._window
_front = _backend._front
_snapshot = _backend._snapshot
_texts = _backend._texts
_dialogs = _backend._dialogs
app_window = _backend.app_window
switch_to_tab = _backend.switch_to_tab
focus = _backend.focus
press = _backend.press
click_at = _backend.click_at
type_text = _backend.type_text
aim = _backend.aim
list_windows = getattr(_backend, "list_windows", None)
format_windows = getattr(_backend, "format_windows", None)
window_by_number = getattr(_backend, "window_by_number", None)
match_windows = getattr(_backend, "match_windows", None)
format_ambiguity_prompt = getattr(_backend, "format_ambiguity_prompt", None)
focus_editor = getattr(_backend, "focus_editor", None)


def _sync_glide() -> None:
    if hasattr(_backend, "GLIDE"):
        _backend.GLIDE = GLIDE


def _check_ax() -> str:
    if sys.platform == "darwin":
        ok, msg = _backend.check_accessibility()
        if not ok:
            return msg
    return ""


# -- shared element numbering & lookup ---------------------------------------------

_SHOWN: dict[Any, list[Any]] = {}


def _elements(win: Any, limit: int = 120) -> list[Any]:
    return _snapshot(win, fresh=True)[:limit]


def _numbered(win: Any, n: Any) -> tuple[Any | None, str]:
    shown = _SHOWN.get(win.NativeWindowHandle) or []
    if not isinstance(n, int) or not 1 <= n <= len(shown):
        return (
            None,
            f"There is no item #{n}. Call desktop_elements to see the numbered list.",
        )
    was = shown[n - 1]
    now = next(
        (
            e
            for e in _snapshot(win, fresh=True)
            if (e.name, e.type) == (was.name, was.type)
            and abs(e.x - was.x) <= 12
            and abs(e.y - was.y) <= 12
        ),
        None,
    )
    if now is None:
        return None, (
            f"#{n} “{was.name}” is no longer there: the page changed. "
            "Call desktop_elements again and use the new numbers."
        )
    return now, ""


def _find(win: Any, name: str) -> Any | None:
    want = name.lower().strip()
    for fresh in (False, True):
        exact = partial = None
        for el in _snapshot(win, fresh=fresh):
            label = el.name.lower().strip()
            if label == want:
                exact = el
                break
            if want in label and (partial is None or len(label) < len(partial.name)):
                partial = el
        if exact or (partial and fresh):
            return exact or partial
    return None


def shown_name(app: str, n: Any) -> str:
    win = _window(app)
    shown = _SHOWN.get(win.NativeWindowHandle, []) if win else []
    return shown[n - 1].name if isinstance(n, int) and 1 <= n <= len(shown) else ""


def _enter_sends(win: Any) -> str:
    if sys.platform == "win32":
        return _backend._enter_sends(win)
    kind, name = _backend.focused_edit_info(win)
    if kind not in ("Edit", "Document"):
        return ""
    if _SEARCH_BOX.search(name):
        return ""
    if _backend.is_browser_window(win):
        return f"the text box “{name[:40]}”" if name else "this text box"
    send = next(
        (
            e.name
            for e in _snapshot(win)
            if e.type not in _TEXT_BOXES and _OUTBOUND.search(e.name)
        ),
        "",
    )
    return f"the “{send[:40]}” button" if send else ""


def _point(win: Any, app: str, args: dict[str, Any]) -> Any:
    target = str(args.get("target", "")).strip()[:200]
    if not target:
        return "Say what to click."
    if any(e.password for e in _snapshot(win, fresh=True)):
        return "A password field is on screen, so I won't send a picture of it. Click it yourself."
    if sys.platform == "darwin":
        at, err = _backend._locate(win, target)
        if err:
            return err
    else:
        at = _backend._locate(win, target)
    if at is None:
        return f"I looked but couldn't see “{target}” in {win.Name}."
    payload = {
        "name": target,
        "app": app,
        "at": list(at),
        "double": bool(args.get("double")),
        "right": bool(args.get("right")),
    }
    if _RISKY.search(target):
        return {
            "confirm": f"I'm about to click “{target}” in {win.Name}. That may delete, send, buy, "
            "install or change something. Say yes to click it, or cancel.",
            "action": "click",
            "args": payload,
        }
    return execute("click", payload)


# -- tools -------------------------------------------------------------------------


def run(name: str, args: dict[str, Any], said: str) -> Any:
    if sys.platform == "win32":
        _sync_glide()
        return _backend.run(name, args, said)

    if err := _check_ax():
        return err

    app = str(args.get("app", "") or "")
    if name == "desktop_windows":
        if list_windows is None or format_windows is None:
            return "Window listing is currently implemented for macOS."
        sel = args.get("select")
        if sel is not None and str(sel).strip() != "":
            s_str = str(sel).strip()
            win = None
            ambiguous: list[Any] = []
            if isinstance(sel, int) or re.fullmatch(r"#?\d+", s_str):
                num = int(s_str.lstrip("#"))
                win = window_by_number(num) if window_by_number else None
                if win is None:
                    return f"There is no window #{num}. Call desktop_windows to see the numbered list."
            elif match_windows is not None:
                win, ambiguous = match_windows(s_str)
            if ambiguous and format_ambiguity_prompt is not None:
                return format_ambiguity_prompt(ambiguous)
            if win is None:
                return f"I can't see a window matching {s_str}."
            if not focus(win):
                return f"Couldn't confirm focus on {win.Name}, so I didn't switch."
            return f'Focused window "{win.title}" ({win.app_name}).'
        return {"windows": format_windows()}

    if (
        sys.platform == "darwin"
        and app
        and not re.fullmatch(r"#\d+", app.strip())
        and app.lower().strip() not in {"active", "current", "this"}
        and match_windows is not None
        and format_ambiguity_prompt is not None
    ):
        matched_win, ambiguous = match_windows(app)
        if ambiguous:
            return format_ambiguity_prompt(ambiguous)
        win_override = matched_win
    else:
        win_override = None

    if name == "desktop_keys":
        combo = str(args.get("keys", "")).strip().lower().replace(" ", "")
        if _risky_combo(combo):
            return {
                "confirm": f"I'm about to press {combo} in {app or 'the active window'}. That can close or delete "
                "things. Say yes to press it, or cancel.",
                "action": "keys",
                "args": {"keys": combo, "app": app},
            }
        if combo in _SUBMIT_KEYS:
            win = win_override if win_override is not None else _window(app)
            why = _enter_sends(win) if win is not None else ""
            if why:
                return {
                    "confirm": f"I'm about to press {combo} in {win.Name}. With {why} "
                    "there, that may send, post or submit what's typed. Say yes to "
                    "press it, or cancel.",
                    "action": "keys",
                    "args": {"keys": combo, "app": app},
                }
        return execute("keys", {"keys": combo, "app": app})

    win = win_override if win_override is not None else _window(app)
    if win is None:
        return f"I can't see a window for {app}. Is it open?"

    if name == "desktop_elements":
        shown = _SHOWN[win.NativeWindowHandle] = _elements(win)
        items = [f"#{i} {e.type} {e.name[:60]}" for i, e in enumerate(shown, 1)]
        page: dict[str, Any] = {"window": win.Name, "elements": items}
        if texts := _texts(win):
            page["text"] = texts
        return {"page": page}

    if name == "desktop_click":
        if args.get("id") is not None:
            ctrl, why = _numbered(win, args["id"])
            if ctrl is None:
                return why
            target = ctrl.name
        else:
            target = str(args.get("name", "")).strip()[:100]
            ctrl = _find(win, target) if target else None
        if ctrl is None:
            return (
                f"I couldn't find “{target}” in {win.Name}. Try desktop_elements to see "
                "what's there, or desktop_point to find it by sight."
            )
        payload = {
            "name": ctrl.name,
            "app": app,
            "double": bool(args.get("double")),
            "right": bool(args.get("right")),
        }
        if ctrl.type not in _TEXT_BOXES and _RISKY.search(ctrl.name or target):
            return {
                "confirm": f"I'm about to click “{ctrl.name}” in {win.Name}. That may delete, send, buy, install "
                "or change something. Say yes to click it, or cancel.",
                "action": "click",
                "args": payload,
            }
        aim(ctrl)
        return execute("click", {**payload, "at": [ctrl.x, ctrl.y], "type": ctrl.type})

    if name == "desktop_point":
        return _point(win, app, args)

    if name == "desktop_type":
        text, field = (
            str(args.get("text", ""))[:2000],
            str(args.get("field", "") or "").strip(),
        )
        if re.search(r"pass(word|code)|\bpin\b|otp|cvv|card number", field, re.I):
            return "I don't type passwords, PINs, codes or card numbers. Please type that yourself."
        ctrl = None
        if args.get("id") is not None:
            ctrl, why = _numbered(win, args["id"])
            if ctrl is None:
                return why
            field = ctrl.name
        elif field:
            ctrl = _find(win, field)
        if field:
            if ctrl is None:
                return f"I couldn't find a field called {field} in {win.Name}."
            if ctrl.password:
                return "That's a password field, so I won't type into it. Please type it yourself."
            if not focus(win):
                return f"Couldn't confirm focus on {win.Name}, so I didn't type."
            _backend.click_element(win, ctrl)
        elif not focus(win):
            return f"Couldn't confirm focus on {win.Name}, so I didn't type."
        elif focus_editor is not None:
            focus_editor(win)
        if _backend.is_focused_password(win):
            return "The focused field is a password field, so I won't type into it."
        if GLIDE and not field:
            rect = _backend.focused_rect(win)
            if rect and rect[2] > 0:
                rx, ry, rw, rh = rect
                el = _El("", "", rx + rw // 2, ry + rh // 2, False, rw, rh)
                aim(el)
                _backend._glide(el.x, el.y)
        newline = "shift+enter" if "\n" in text and _enter_sends(win) else "enter"
        type_text(text, newline=newline)
        return f"Typed into {field or win.Name}."

    return f"Unknown desktop tool {name}"


def execute(action: str, args: dict[str, Any]) -> str:
    if sys.platform == "win32":
        _sync_glide()
        return _backend.execute(action, args)

    if err := _check_ax():
        return err

    app_arg = str(args.get("app", "") or "")
    win = None
    if (
        sys.platform == "darwin"
        and app_arg
        and not re.fullmatch(r"#\d+", app_arg.strip())
        and app_arg.lower().strip() not in {"active", "current", "this"}
        and match_windows is not None
        and format_ambiguity_prompt is not None
    ):
        win, ambiguous = match_windows(app_arg)
        if ambiguous:
            return format_ambiguity_prompt(ambiguous)
    else:
        win = _window(app_arg)

    if action == "keys":
        if app_arg and win is None:
            return f"I can't see a window for {app_arg}, so I didn't press {args['keys']}."
        if win is not None and not focus(win):
            return f"Couldn't confirm focus on {win.Name}, so I didn't press {args['keys']}."
        press(args["keys"])
        return f"Pressed {args['keys']}" + (f" in {win.Name}." if win is not None else ".")

    if action == "click":
        if win is None:
            return "That window is gone."
        if args.get("at"):
            ctrl = _El(args["name"], args.get("type", ""), *args["at"], False)
        else:
            ctrl = _find(win, args["name"])
        if ctrl is None:
            return f"“{args['name']}” is no longer there."
        before = [] if GLIDE else [e.name for e in _snapshot(win)]
        dialogs = _dialogs(win)
        if not focus(win):
            return f"Couldn't confirm focus on {win.Name}, so I didn't click."
        _backend.click_element(
            win,
            ctrl,
            double=args.get("double", False),
            right=args.get("right", False),
        )
        changed = False
        for _ in range(0 if GLIDE else 5):
            time.sleep(0.5)
            changed = [e.name for e in _snapshot(win, fresh=True)] != before
            if changed:
                break
        new = _dialogs(win) - dialogs
        if new:
            return (
                f"Clicked “{ctrl.name}”; a window “{sorted(new)[0]}” opened over the page. If "
                "the user didn't ask for that, close it with desktop_keys esc."
            )
        if GLIDE:
            return f"Clicked “{ctrl.name}” in {win.Name}."
        return f"Clicked “{ctrl.name}” in {win.Name}" + (
            "; the page changed. If that was all the user asked, stop and say so."
            if changed
            else ", but nothing on the page changed."
        )

    return f"Unknown desktop action {action}"
