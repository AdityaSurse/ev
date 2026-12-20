"""macOS permission checks (prompt-free) and System Settings launchers.

Python + pyobjc only. Check functions never trigger macOS permission dialogs.
Request functions open the exact System Settings > Privacy & Security pane.
"""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import psutil

PANES = {
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "screen_recording": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "automation": "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation",
}

_KNOWN_HOSTS = (
    ("antigravity", "Antigravity"),
    ("iterm2", "iTerm2"),
    ("iterm", "iTerm2"),
    ("terminal", "Terminal"),
    ("warp", "Warp"),
    ("cursor", "Cursor"),
    ("visual studio code", "Visual Studio Code"),
    ("code helper", "Visual Studio Code"),
    ("code", "Visual Studio Code"),
    ("kitty", "kitty"),
    ("alacritty", "Alacritty"),
    ("wezterm", "WezTerm"),
)


def host_app_name() -> str:
    """Detect the parent host app running EV (Terminal, iTerm2, Antigravity, ...)."""
    try:
        proc = psutil.Process()
        for parent in proc.parents():
            name = (parent.name() or "").strip()
            low = name.lower()
            for needle, friendly in _KNOWN_HOSTS:
                if needle in low:
                    return friendly
            # Also inspect executable path inside *.app/Contents/...
            try:
                exe = parent.exe() or ""
            except psutil.Error:
                exe = ""
            for part in exe.split("/"):
                if part.endswith(".app"):
                    app = part[:-4]
                    low_app = app.lower()
                    for needle, friendly in _KNOWN_HOSTS:
                        if needle in low_app:
                            return friendly
                    if app and app.lower() not in ("python", "python3"):
                        return app
    except psutil.Error:
        pass
    return "your terminal app"


def check_microphone() -> tuple[bool, str]:
    """Check Microphone permission without prompting.

    Uses AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio).
    3 = AVAuthorizationStatusAuthorized.
    """
    if sys.platform != "darwin":
        return True, "not macOS"
    try:
        import AVFoundation

        status = int(
            AVFoundation.AVCaptureDevice.authorizationStatusForMediaType_(
                AVFoundation.AVMediaTypeAudio
            )
        )
        names = {
            0: "not determined",
            1: "restricted",
            2: "denied",
            3: "authorized",
        }
        return status == 3, names.get(status, f"status {status}")
    except ImportError:
        return False, "pyobjc-framework-AVFoundation missing"
    except Exception as exc:
        return False, str(exc)


def check_accessibility() -> tuple[bool, str]:
    """Check Accessibility permission via AXIsProcessTrusted() without prompting."""
    if sys.platform != "darwin":
        return True, "not macOS"
    try:
        import ApplicationServices as AS

        ok = bool(AS.AXIsProcessTrusted())
        return ok, "authorized" if ok else "denied or not added"
    except ImportError:
        return False, "pyobjc-framework-ApplicationServices missing"
    except Exception as exc:
        return False, str(exc)


def check_screen_recording() -> tuple[bool, str]:
    """Check Screen Recording via CGPreflightScreenCaptureAccess() without prompting."""
    if sys.platform != "darwin":
        return True, "not macOS"
    try:
        import Quartz

        ok = bool(Quartz.CGPreflightScreenCaptureAccess())
        return ok, "authorized" if ok else "denied or not added"
    except ImportError:
        return False, "pyobjc-framework-Quartz missing"
    except Exception as exc:
        return False, str(exc)


def check_automation() -> tuple[bool, str]:
    """Check Automation (Apple Events) permission via a harmless osascript call.

    Catches error -1743 (errAEEventNotPermitted).
    """
    if sys.platform != "darwin":
        return True, "not macOS"
    try:
        r = subprocess.run(
            [
                "osascript",
                "-e",
                'tell application "System Events" to get name of first process whose frontmost is true',
            ],
            capture_output=True,
            text=True,
            timeout=4,
        )
        err = (r.stderr or "").strip()
        if "-1743" in err or "not authorized to send apple events" in err.lower():
            return False, "denied (-1743)"
        if r.returncode == 0:
            return True, "authorized"
        return False, err or f"exit {r.returncode}"
    except subprocess.TimeoutExpired:
        return False, "timed out (awaiting prompt)"
    except Exception as exc:
        return False, str(exc)


def _open_pane(key: str) -> bool:
    url = PANES.get(key)
    if not url or sys.platform != "darwin":
        return False
    r = subprocess.run(["open", url], check=False)
    return r.returncode == 0


def request_microphone() -> bool:
    return _open_pane("microphone")


def request_accessibility() -> bool:
    return _open_pane("accessibility")


def request_screen_recording() -> bool:
    return _open_pane("screen_recording")


def request_automation() -> bool:
    return _open_pane("automation")


def open_pane(key: str) -> bool:
    return _open_pane(key)


def all_status() -> list[dict[str, Any]]:
    """Return status dicts for all four macOS permissions."""
    host = host_app_name()
    mic_ok, mic_msg = check_microphone()
    ax_ok, ax_msg = check_accessibility()
    sr_ok, sr_msg = check_screen_recording()
    auto_ok, auto_msg = check_automation()
    return [
        {
            "key": "microphone",
            "label": "Microphone",
            "ok": mic_ok,
            "detail": mic_msg,
            "reason": "Listens locally for 'Hey EV', speech-to-text, and Voice ID.",
            "hint": f"Add {host} to Microphone",
            "restart_required": False,
        },
        {
            "key": "accessibility",
            "label": "Accessibility",
            "ok": ax_ok,
            "detail": ax_msg,
            "reason": "Reads front window buttons and sends clicks/keys in Pilot mode.",
            "hint": f"Add {host} to Accessibility",
            "restart_required": False,
        },
        {
            "key": "screen_recording",
            "label": "Screen Recording",
            "ok": sr_ok,
            "detail": sr_msg,
            "reason": "Powers 'what's on my screen' and unnamed icon clicks (restart required).",
            "hint": f"Add {host} to Screen Recording (restart required)",
            "restart_required": True,
        },
        {
            "key": "automation",
            "label": "Automation",
            "ok": auto_ok,
            "detail": auto_msg,
            "reason": "Switches Safari and Chrome tabs and controls macOS apps.",
            "hint": f"Allow {host} in Automation",
            "restart_required": False,
        },
    ]


def missing_permissions() -> list[dict[str, Any]]:
    return [item for item in all_status() if not item["ok"]]


if __name__ == "__main__":
    print(f"Host app: {host_app_name()}")
    for item in all_status():
        mark = "OK" if item["ok"] else "MISSING"
        print(f"  [{mark}] {item['label']}: {item['detail']} — {item['hint']}")
