"""EV PC control (Windows): open/close apps, system status, temp cleanup,
startup apps.

Safety model (OWASP LLM06 "excessive agency"): read-only and low-risk actions
run directly. Anything that closes, deletes or changes settings is only
*prepared* here and returned as {"confirm": ...}; the brain holds it and runs
``execute()`` only after the user's next message is a clear yes. Websites the
user didn't name themselves also need a yes, so injected text can't use the
browser to leak data to an attacker's URL.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse

import psutil

from ev.core.utils import open_path

_MAC = sys.platform == "darwin"

# (browser, site) -> when open_website last opened it. Keying by browser ensures
# opening youtube.com in Safari doesn't block opening it in Chrome.
_OPENED: dict[Any, float] = {}

_BROWSER_ALIASES = {
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "safari": "Safari",
}
_BROWSER_NAME_RE = r"(?:google\s+chrome|chrome|safari)"
_BROWSER_PREP_LEAD = re.compile(
    rf"^\s*(?:please\s+)?(?:on|in|using|with|via)\s+(?:(?:the|my)\s+)?({_BROWSER_NAME_RE})\b(?:\s+browser)?(?:\s*[,:]|\s+)",
    re.I,
)
_BROWSER_PREP_TRAIL = re.compile(
    rf"\s+(?:on|in|using|with|via)\s+(?:(?:the|my)\s+)?({_BROWSER_NAME_RE})\b(?:\s+browser)?\s*[.!?]*$",
    re.I,
)
_BROWSER_PREP_ANY = re.compile(
    rf"\b(?:on|in|using|with|via)\s+(?:(?:the|my)\s+)?({_BROWSER_NAME_RE})\b(?:\s+browser)?",
    re.I,
)
_BROWSER_OPEN_CLAUSE = re.compile(
    rf"\b(?:open|launch|start|use)\s+(?:(?:the|my)\s+)?({_BROWSER_NAME_RE})\b(?:\s+browser)?\s*(?:,|and\b|then\b|to\b)",
    re.I,
)


def normalize_browser(name: str | None) -> str | None:
    """Map user/tool browser names to canonical macOS app names."""
    if not name:
        return None
    key = re.sub(
        r"^(?:the|my)\s+|\s+browser$", "", str(name).strip().lower()
    ).strip()
    return _BROWSER_ALIASES.get(key)


def detect_browser(text: str | None) -> str | None:
    """Detect an explicitly requested browser ('Google Chrome' or 'Safari') in *text*."""
    if not text:
        return None
    if m := _BROWSER_PREP_LEAD.search(text):
        return normalize_browser(m.group(1))
    if m := _BROWSER_PREP_TRAIL.search(text):
        return normalize_browser(m.group(1))
    if matches := list(_BROWSER_PREP_ANY.finditer(text)):
        return normalize_browser(matches[-1].group(1))
    if m := _BROWSER_OPEN_CLAUSE.search(text):
        return normalize_browser(m.group(1))
    return None


def strip_browser_clause(text: str) -> str:
    """Remove a leading or trailing 'on Chrome' / 'in Safari' clause from *text*."""
    cleaned = _BROWSER_PREP_LEAD.sub("", text).strip()
    cleaned = _BROWSER_PREP_TRAIL.sub("", cleaned).strip()
    return cleaned or text.strip()


def site_in_url(site: str, url: str) -> bool:
    """Return True if *url*'s host (and path, if specified) matches *site*."""
    if not site or not url:
        return False
    raw_url = url.strip().lower()
    if not raw_url.startswith(("http://", "https://")):
        return False
    parsed_url = urlparse(raw_url)
    actual_host = (parsed_url.hostname or "").lower().removeprefix("www.")
    if not actual_host:
        return False
    raw_site = site.strip().lower()
    site_with_scheme = (
        raw_site if raw_site.startswith(("http://", "https://")) else f"https://{raw_site}"
    )
    parsed_site = urlparse(site_with_scheme)
    want_host = (parsed_site.hostname or "").lower().removeprefix("www.")
    if not want_host:
        return False
    if "." in want_host:
        host_ok = actual_host == want_host or actual_host.endswith(f".{want_host}")
    else:
        host_ok = want_host in actual_host
    if not host_ok:
        return False
    want_path = parsed_site.path.rstrip("/")
    if want_path:
        return want_path in parsed_url.path.lower()
    return True


def _open_in_browser(url: str, browser: str | None = None) -> None:
    """Open *url* in the requested browser on macOS, else the default browser."""
    if _MAC and browser:
        subprocess.run(["open", "-a", browser, url], check=True)
        return
    webbrowser.open(url)


def _running(app: str) -> int | None:
    try:
        from ev.server.desktop_control import app_window
    except Exception:  # not on Windows
        return None
    return app_window(app)


def _switch_to_tab(site: str, browser: str | None = None) -> bool:
    try:
        from ev.server.desktop_control import switch_to_tab
    except Exception:  # not on Windows
        return False
    if browser is not None:
        try:
            return switch_to_tab(site, browser=browser)
        except TypeError:
            return False
    return switch_to_tab(site)


def _showing(site: str, browser: str | None = None) -> bool:
    """A window of the user's (not EV's) already shows this site, e.g. "GitHub - Edge"."""
    # On macOS when a specific browser is requested, window-title matching can hit
    # a tab in a different browser (e.g. Safari showing YouTube when Chrome was asked).
    if _MAC and browser:
        return False
    try:
        from ev.server.desktop_control import _HWNDS, _find_hwnd
    except Exception:  # not on Windows
        return False
    name = site.split(".")[0]
    _HWNDS.pop(name, None)  # the tab may have changed since: look again
    return len(name) > 2 and _find_hwnd(name, name) is not None


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "open_app",
            "description": "Open/launch an app on the user's computer by name (e.g. Safari, Chrome, Notes, VS Code, Spotify, Calculator, Finder, System Settings).",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_website",
            "description": (
                "Open a website in the USER'S OWN everyday browser (Safari/Chrome on Mac, Edge/Chrome on Windows, where they are signed in), or search "
                "Google when given plain words. If the user specifies a browser (e.g. 'on Chrome', 'in Safari'), pass it in browser. "
                "To read or click on that page afterwards, use desktop_elements and "
                "desktop_click with app 'Safari' or 'Chrome'. Never call this again for a site already open in that browser."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url_or_search": {"type": "string"},
                    "browser": {
                        "type": "string",
                        "description": "Optional browser requested by the user, e.g. 'Google Chrome' or 'Safari'.",
                    },
                },
                "required": ["url_or_search"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "volume",
            "description": "Get, set (0-100), raise, lower, mute or unmute system output volume.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["get", "set", "up", "down", "mute", "unmute"],
                    },
                    "level": {"type": "integer"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "media",
            "description": "Control media playback (play/pause, next track, previous track) for Music, Spotify, and browser video/audio.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["play_pause", "next", "previous"],
                    }
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "brightness",
            "description": "Raise, lower, or set screen brightness (0.0-1.0).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["up", "down", "set"]},
                    "level": {"type": "number"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lock_screen",
            "description": "Lock / turn off the display immediately.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sleep_computer",
            "description": "Put the computer to sleep (asks the user to confirm first).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "system_status",
            "description": "Current CPU, RAM and disk usage plus the apps using the most memory/CPU.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "close_app",
            "description": "Close a running app by name (asks the user to confirm first; unsaved work may be lost).",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "clean_temp_files",
            "description": "Free disk space by deleting temporary files older than a day (shows the size and asks the user to confirm first).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "startup_apps",
            "description": "List apps that start automatically with Windows and whether each is enabled.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_startup_app",
            "description": "Enable or disable an app starting with Windows (asks the user to confirm first).",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "enabled": {"type": "boolean"},
                },
                "required": ["name", "enabled"],
            },
        },
    },
]
NAMES = {t["function"]["name"] for t in TOOLS}

# Never offered for closing: killing these breaks Windows or EV itself.
_PROTECTED = {
    "system",
    "registry",
    "smss",
    "csrss",
    "wininit",
    "winlogon",
    "services",
    "lsass",
    "svchost",
    "dwm",
    "explorer",
    "fontdrvhost",
    "sihost",
    "ctfmon",
    "conhost",
    "audiodg",
    "memory compression",
    "python",
    "pythonw",
    "node",
    "uv",
    "ollama",
    "ollama app",
    "llama-server",
    "ev",
    "msmpeng",
}

_ALIASES = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "notepad": "notepad",
    "calculator": "calc",
    "calc": "calc",
    "paint": "mspaint",
    "file explorer": "explorer",
    "explorer": "explorer",
    "files": "explorer",
    "settings": "ms-settings:",
    "task manager": "taskmgr",
    "terminal": "wt",
    "cmd": "cmd",
    "command prompt": "cmd",
    "powershell": "powershell",
    "vs code": "code",
    "vscode": "code",
    "visual studio code": "code",
    "control panel": "control",
}


# -- helpers -------------------------------------------------------------------


def _app_dirs() -> list[Path]:
    """Where macOS keeps apps: the Start Menu's equivalent."""
    return [
        Path("/Applications"),
        Path("/System/Applications"),
        Path("/Applications/Utilities"),
        Path.home() / "Applications",
    ]


def _start_menu_shortcuts() -> dict[str, Path]:
    """App name -> what opens it: Start Menu shortcuts on Windows, installed apps on macOS."""
    if _MAC:
        # One level only: an .app bundle nests its own helper apps.
        found: dict[str, Path] = {}
        for root in _app_dirs():
            for app in root.glob("*.app"):
                found.setdefault(app.stem.lower(), app)
        return found
    roots = [
        Path(os.environ.get("ProgramData", r"C:\ProgramData"))
        / r"Microsoft\Windows\Start Menu\Programs",
        Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
    ]
    found: dict[str, Path] = {}
    for root in roots:
        if root.exists():
            for lnk in root.rglob("*.lnk"):
                found.setdefault(lnk.stem.lower(), lnk)
    return found


def _match_processes(name: str) -> list[psutil.Process]:
    """Running user apps whose exe or friendly name matches *name*."""
    from ev.server.app_tracker import _NAMES

    want = name.lower().strip().removesuffix(".exe")
    exe_targets = {k for k, v in _NAMES.items() if want in v.lower() or want == k}
    exe_targets.add(_ALIASES.get(want, want))
    procs = []
    for p in psutil.process_iter(["name", "username"]):
        exe = (p.info["name"] or "").lower().removesuffix(".exe")
        if exe in _PROTECTED or not p.info.get("username"):
            continue
        if exe in exe_targets or (len(want) >= 4 and want in exe):
            procs.append(p)
    return procs


def _dir_size(path: Path, older_than: float) -> tuple[int, int]:
    size = count = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                st = os.stat(os.path.join(root, f))
                if st.st_mtime < older_than:
                    size += st.st_size
                    count += 1
            except OSError:
                pass
    return size, count


# -- macOS instant controls (no AI call) ---------------------------------------

_NX_MEDIA = {
    "play_pause": 16,  # NX_KEYTYPE_PLAY
    "next": 17,        # NX_KEYTYPE_NEXT
    "previous": 18,    # NX_KEYTYPE_PREVIOUS
}


def volume_get() -> int | None:
    if _MAC:
        r = subprocess.run(
            ["osascript", "-e", "output volume of (get volume settings)"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r.returncode == 0 and r.stdout.strip().isdigit():
            return int(r.stdout.strip())
        return None
    return None


def volume_set(level: int) -> str:
    lvl = max(0, min(100, int(level)))
    if _MAC:
        r = subprocess.run(
            ["osascript", "-e", f"set volume output volume {lvl}"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return f"Volume set to {lvl}%." if r.returncode == 0 else f"Failed to set volume: {r.stderr.strip()}"
    return "Volume control is currently implemented for macOS."


def volume_mute(muted: bool = True) -> str:
    if _MAC:
        val = "true" if muted else "false"
        r = subprocess.run(
            ["osascript", "-e", f"set volume output muted {val}"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return ("Muted." if muted else "Unmuted.") if r.returncode == 0 else f"Failed: {r.stderr.strip()}"
    return "Volume mute is currently implemented for macOS."


def volume_step(delta: int) -> str:
    cur = volume_get()
    if cur is None:
        return "Couldn't read current volume."
    return volume_set(cur + delta)


def media_key(action: str) -> str:
    """Post NX_KEYTYPE_PLAY/NEXT/PREVIOUS system-defined media key event via Quartz."""
    key_type = _NX_MEDIA.get(action)
    if key_type is None:
        return f"Unknown media action: {action}"
    if _MAC:
        import Cocoa
        import Quartz

        def _post(down: bool) -> None:
            flags = 0x0A00 if down else 0x0B00
            data1 = (key_type << 16) | (flags << 0)
            ev = Cocoa.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                Cocoa.NSEventTypeSystemDefined,
                (0, 0),
                flags,
                0,
                0,
                None,
                8,
                data1,
                -1,
            )
            if ev is not None:
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev.CGEvent())

        _post(True)
        time.sleep(0.02)
        _post(False)
        return f"Sent media {action.replace('_', '/')}."
    return "Media key posting via Quartz is macOS-only."


def brightness_control(action: str, level: float | None = None) -> str:
    """Adjust screen brightness via `brightness` CLI, else CGEvent keys 144/145."""
    if not _MAC:
        return "Brightness control is currently implemented for macOS."
    cli = shutil.which("brightness")
    if cli:
        if action == "set" and level is not None:
            val = max(0.0, min(1.0, float(level)))
            r = subprocess.run([cli, f"{val:.2f}"], capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                return f"Brightness set to {round(val * 100)}%."
        elif action in ("up", "down"):
            cur_r = subprocess.run([cli, "-l"], capture_output=True, text=True, timeout=5)
            m = re.search(r"brightness\s+([0-9.]+)", cur_r.stdout or "")
            if m:
                cur = float(m.group(1))
                nxt = max(0.0, min(1.0, cur + (0.1 if action == "up" else -0.1)))
                r = subprocess.run([cli, f"{nxt:.2f}"], capture_output=True, text=True, timeout=5)
                if r.returncode == 0:
                    return f"Brightness set to {round(nxt * 100)}%."
    if action in ("up", "down"):
        try:
            import Quartz

            code = 144 if action == "up" else 145
            down_ev = Quartz.CGEventCreateKeyboardEvent(None, code, True)
            up_ev = Quartz.CGEventCreateKeyboardEvent(None, code, False)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, down_ev)
            time.sleep(0.02)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, up_ev)
            return f"Pressed brightness {action} key (requires Accessibility if ignored)."
        except Exception as exc:
            return f"Couldn't adjust brightness ({exc}). Install `brightness` CLI (brew install brightness) or grant Accessibility permission."
    return "Couldn't adjust brightness: `brightness` CLI is not installed on PATH. Install it with `brew install brightness`."


def lock_screen() -> str:
    if _MAC:
        r = subprocess.run(["pmset", "displaysleepnow"], capture_output=True, text=True, timeout=5)
        return "Screen locked (display sleeping)." if r.returncode == 0 else f"Failed to lock screen: {r.stderr.strip()}"
    return "Lock screen is currently implemented for macOS."


def _temp_dirs() -> list[Path]:
    if _MAC:
        return [Path(tempfile.gettempdir())]
    dirs = [Path(os.environ.get("TEMP", "")), Path(r"C:\Windows\Temp")]
    return [d for d in dict.fromkeys(dirs) if str(d) and d.exists()]


_RUN_KEYS = [
    ("HKCU", r"Software\Microsoft\Windows\CurrentVersion\Run"),
    ("HKLM", r"Software\Microsoft\Windows\CurrentVersion\Run"),
]
_APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def _startup_entries() -> list[dict[str, Any]]:
    if _MAC:
        from ev import ev_desktop

        return [
            {
                "name": "EV",
                "enabled": ev_desktop.autostart_on(),
                "scope": "LaunchAgent",
            }
        ]
    import winreg

    out = []
    for hive_name, key in _RUN_KEYS:
        hive = (
            winreg.HKEY_CURRENT_USER
            if hive_name == "HKCU"
            else winreg.HKEY_LOCAL_MACHINE
        )
        try:
            with winreg.OpenKey(hive, key) as k:
                i = 0
                while True:
                    try:
                        name, _cmd, _ = winreg.EnumValue(k, i)
                    except OSError:
                        break
                    i += 1
                    enabled = True
                    try:  # Task Manager's on/off flag: first byte 0x03 = disabled
                        with winreg.OpenKey(hive, _APPROVED) as a:
                            enabled = winreg.QueryValueEx(a, name)[0][0] != 3
                    except OSError:
                        pass
                    out.append({"name": name, "enabled": enabled, "scope": hive_name})
        except OSError:
            pass
    return out


# -- tools (called by the brain) ------------------------------------------------


def run(name: str, args: dict[str, Any], said: str) -> Any:
    """Run a tool. Returns a result, or {"confirm": text, "action": ..., "args": ...}."""
    if name == "open_app":
        target = str(args.get("name", "")).strip()
        # "the Edge browser", "Calculator app" -> "edge", "calculator"
        key = re.sub(
            r"^(the|my)\s+|\s+(browser|app|application|program)$", "", target.lower()
        ).strip()
        # Already open? Bring it forward rather than start one more copy each time.
        if not re.search(r"\bnew\b|\banother\b", said, re.I) and (
            hwnd := _running(key)
        ):
            from ev.server.desktop_control import focus

            focus(hwnd)
            return f"{target} was already open; I brought it to the front."
        if key in _ALIASES and not _MAC:  # the list holds Windows targets
            open_path(_ALIASES[key])  # a fixed allow-list target
            return f"Opened {target}."
        lnks = _start_menu_shortcuts()
        hit = lnks.get(key)
        if hit is None:
            partial = [p for n, p in lnks.items() if key in n]
            if _MAC:  # whole words first, then the shortest name: "codex" -> Codex, not CodexBar
                partial.sort(
                    key=lambda p: (
                        not re.search(rf"\b{re.escape(key)}\b", p.stem.lower()),
                        len(p.stem),
                    )
                )
            hit = partial[0] if partial else None
        if hit:
            open_path(str(hit))  # noqa: S606 -- a Start Menu shortcut / installed app
            return f"Opened {hit.stem}."
        return f"I couldn't find an app called {target} on this PC."

    if name == "open_website":
        raw = str(args.get("url_or_search", "")).strip()[:300]
        if not raw:
            return "Nothing to open."
        browser = (
            normalize_browser(args.get("browser"))
            or detect_browser(raw)
            or detect_browser(said)
        )
        target = strip_browser_clause(raw)
        if not target:
            return "Nothing to open."
        looks_url = "." in target.split()[0] and " " not in target
        if not looks_url:
            search_url = f"https://www.google.com/search?q={quote_plus(target)}"
            _open_in_browser(search_url, browser)
            suffix = f" in {browser}" if browser else ""
            return f"Searching Google for {target}{suffix}."
        url = (
            target if target.startswith(("http://", "https://")) else f"https://{target}"
        )
        host = (urlparse(url).hostname or "").lower()
        if urlparse(url).scheme not in ("http", "https") or not host:
            return "That isn't a web address I can open."
        base = host.removeprefix("www.")
        opened_key = (browser or "", base)
        # The site in a tab already (in the requested browser, if any): switch to it.
        # Only for the bare site: "github.com/x/y" may be another page of it.
        switched = (
            _switch_to_tab(base, browser=browser)
            if browser
            else _switch_to_tab(base)
        )
        if urlparse(url).path in ("", "/") and switched:
            where = f" in {browser}" if browser else ""
            return f"{host} was already open{where}; I switched to its tab."
        recently_opened = (
            time.monotonic() - _OPENED.get(opened_key, -1e9) < 180
            or (not browser and time.monotonic() - _OPENED.get(base, -1e9) < 180)
        )
        already_showing = _showing(base, browser=browser) if browser else _showing(base)
        if recently_opened or already_showing:  # no duplicate tabs in the same browser
            bname = browser or ("Safari' or 'Chrome" if _MAC else "Edge")
            return (
                f"{host} is already open in the user's browser. Use desktop_elements and "
                f"desktop_click with app '{bname}' to read or click on it."
            )
        if base.split(".")[0] in said.lower() or base in said.lower():
            _open_in_browser(url, browser)
            _OPENED[opened_key] = time.monotonic()
            suffix = f" in {browser}" if browser else ""
            return f"Opened {host}{suffix}."
        # Not named by the user: could be injected (data exfiltration via URL).
        confirm_args: dict[str, Any] = {"url": url}
        if browser:
            confirm_args["browser"] = browser
        return {
            "confirm": f"I'd like to open {host}. Say yes to open it, or cancel.",
            "action": "open_url",
            "args": confirm_args,
        }

    if name == "volume":
        act = str(args.get("action", "get")).lower()
        if act == "get":
            cur = volume_get()
            return f"Volume is {cur}%." if cur is not None else "Couldn't read volume."
        if act == "set":
            return volume_set(int(args.get("level", 50)))
        if act == "up":
            return volume_step(10)
        if act == "down":
            return volume_step(-10)
        if act == "mute":
            return volume_mute(True)
        if act == "unmute":
            return volume_mute(False)
        return f"Unknown volume action: {act}"

    if name == "media":
        return media_key(str(args.get("action", "play_pause")).lower())

    if name == "brightness":
        return brightness_control(
            str(args.get("action", "up")).lower(), args.get("level")
        )

    if name == "lock_screen":
        return lock_screen()

    if name == "sleep_computer":
        return {
            "confirm": "I'm about to put your Mac to sleep. Say yes to confirm, or cancel.",
            "action": "sleep_mac",
            "args": {},
        }

    if name == "system_status":
        disk = shutil.disk_usage("/" if _MAC else "C:\\")
        mem = psutil.virtual_memory()
        # ponytail: rank by memory only; timing CPU per process took ~10 s on
        # this laptop. Overall CPU % is still reported.
        heavy: dict[str, float] = {}
        for p in psutil.process_iter(["name", "memory_info"]):
            try:
                n = (p.info["name"] or "?").removesuffix(".exe")
                heavy[n] = heavy.get(n, 0.0) + p.info["memory_info"].rss / 2**20
            except (psutil.Error, AttributeError):
                pass
        top = sorted(heavy.items(), key=lambda kv: -kv[1])[:6]
        return {
            "cpu_pct": psutil.cpu_percent(0.3),
            "ram_used_pct": mem.percent,
            "ram_free_gb": round(mem.available / 2**30, 1),
            "disk_c_free_gb": round(disk.free / 2**30, 1),
            "disk_c_used_pct": round(disk.used / disk.total * 100),
            "top_apps_by_memory": [{"app": n, "ram_mb": round(m)} for n, m in top],
        }

    if name == "close_app":
        target = str(args.get("name", "")).strip()
        procs = _match_processes(target)
        if not procs:
            return f"{target} isn't running (or it's a protected system app I won't close)."
        exe = procs[0].info["name"].removesuffix(".exe")
        return {
            "confirm": f"I'm about to close {exe} ({len(procs)} process{'es' if len(procs) > 1 else ''}). "
            "Unsaved work there may be lost. Say yes to close it, or cancel.",
            "action": "close_app",
            "args": {"name": target},
        }

    if name == "clean_temp_files":
        cutoff = time.time() - 86400
        total = count = 0
        for d in _temp_dirs():
            s, c = _dir_size(d, cutoff)
            total, count = total + s, count + c
        if not count:
            return "There are no old temp files to clean."
        return {
            "confirm": f"I can delete {count} temp files older than a day, freeing about {total / 2**20:.0f} MB. "
            "Say yes to clean them, or cancel.",
            "action": "clean_temp",
            "args": {},
        }

    if name == "startup_apps":
        return {"startup_apps": _startup_entries()}

    if name == "set_startup_app":
        target = str(args.get("name", "")).strip().lower()
        enable = bool(args.get("enabled"))
        hit = next(
            (e for e in _startup_entries() if target and target in e["name"].lower()),
            None,
        )
        if hit is None:
            return f"No startup app matches {target}."
        if hit["scope"] == "HKLM":
            return f"{hit['name']} is set for all users; changing it needs administrator rights, so use Task Manager > Startup apps."
        verb = "enable" if enable else "disable"
        return {
            "confirm": f"I'm about to {verb} {hit['name']} starting with Windows. Say yes to confirm, or cancel.",
            "action": "set_startup",
            "args": {"name": hit["name"], "enabled": enable},
        }

    return f"Unknown PC tool {name}"


def execute(action: str, args: dict[str, Any]) -> str:
    """Run a user-approved action prepared by run()."""
    if action == "open_url":
        _open_in_browser(args["url"], args.get("browser"))
        return f"Opened {urlparse(args['url']).hostname}."

    if action == "close_app":
        procs = _match_processes(args["name"])
        for p in procs:
            try:
                p.terminate()
            except psutil.Error:
                pass
        _gone, alive = psutil.wait_procs(procs, timeout=5)
        return (
            f"Closed {args['name']}."
            if not alive
            else f"Asked {args['name']} to close; {len(alive)} process(es) are still running."
        )

    if action == "clean_temp":
        cutoff = time.time() - 86400
        freed = deleted = 0
        for d in _temp_dirs():
            for root, _dirs, files in os.walk(d):
                for f in files:
                    path = os.path.join(root, f)
                    try:
                        st = os.stat(path)
                        if st.st_mtime < cutoff:
                            os.remove(path)
                            freed += st.st_size
                            deleted += 1
                    except OSError:
                        pass  # in use or protected: skip
        return f"Done. Deleted {deleted} temp files and freed about {freed / 2**20:.0f} MB. Files in use were skipped."

    if action == "sleep_mac":
        if _MAC:
            r = subprocess.run(["pmset", "sleepnow"], capture_output=True, text=True, timeout=5)
            return "Putting your Mac to sleep." if r.returncode == 0 else f"Sleep failed: {r.stderr.strip()}"
        return "Sleep is currently implemented for macOS."

    if action == "set_startup":
        if _MAC:
            from ev import ev_desktop

            ev_desktop.set_autostart(bool(args["enabled"]))
            return f"EV will {'now' if args['enabled'] else 'no longer'} start at login."
        import winreg

        flag = (b"\x02" if args["enabled"] else b"\x03") + b"\x00" * 11
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _APPROVED) as k:
            winreg.SetValueEx(k, args["name"], 0, winreg.REG_BINARY, flag)
        return f"{args['name']} will {'now' if args['enabled'] else 'no longer'} start with Windows."

    return f"Unknown action {action}"


if __name__ == "__main__":  # read-only self-check
    import json

    print(json.dumps(run("system_status", {}, ""), indent=1)[:600])
    print(run("startup_apps", {}, ""))
    print(
        "chrome procs:",
        len(_match_processes("chrome")),
        "| explorer protected:",
        _match_processes("explorer") == [],
    )
    print(
        "unnamed site:",
        run(
            "open_website", {"url_or_search": "evil.example/steal?x=1"}, "open my mail"
        )["action"],
    )
