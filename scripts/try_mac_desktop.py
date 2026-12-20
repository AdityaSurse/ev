"""Verify EV's macOS desktop control backend without running Pilot.

Steps:
1. Open/focus Calculator, list its elements, click 1, 2, +, 3, 0, =, read result (42).
2. Open/focus Finder and list its elements.
3. Open/focus TextEdit, create a new document (cmd+n), and type "hello EV".

Run:
    uv run python scripts/try_mac_desktop.py
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ev.server import desktop_control as dc
from ev.server import desktop_control_mac as mac


def _open_app(name: str, wait_s: float = 1.2) -> None:
    subprocess.run(["open", "-a", name], check=False)
    time.sleep(wait_s)


def _step_calculator() -> None:
    print("\n=== Step 1: Calculator (12 + 30 = 42) ===")
    _open_app("Calculator")
    res = dc.run("desktop_elements", {"app": "Calculator"}, "")
    if isinstance(res, str):
        print("Calculator error:", res)
        return
    page = res["page"]
    print(f"Window: {page['window']} ({len(page['elements'])} elements)")
    for item in page["elements"][:25]:
        print(" ", item)

    # Clear first if a Clear/AC button exists
    for clear_name in ("All Clear", "Clear"):
        r = dc.run("desktop_click", {"app": "Calculator", "name": clear_name}, "")
        if "Clicked" in str(r):
            print("Cleared:", r)
            break

    seq = ["1", "2", "+", "3", "0", "="]
    # Also accept macOS localized button descriptions ("Add", "Equals")
    fallbacks = {"+": "Add", "=": "Equals"}
    for key in seq:
        r = dc.run("desktop_click", {"app": "Calculator", "name": key}, "")
        if "couldn't find" in str(r) and key in fallbacks:
            r = dc.run("desktop_click", {"app": "Calculator", "name": fallbacks[key]}, "")
        print(f"Click {key!r}: {r}")
        time.sleep(0.15)

    after = dc.run("desktop_elements", {"app": "Calculator"}, "")
    texts = after["page"].get("text", []) if isinstance(after, dict) else []
    print("Display text:", texts)
    if any("42" in t for t in texts):
        print("PASS: read 42 from Calculator!")
    else:
        print("CHECK: did not see '42' in extracted text:", texts)


def _step_finder() -> None:
    print("\n=== Step 2: Finder ===")
    _open_app("Finder")
    res = dc.run("desktop_elements", {"app": "Finder"}, "")
    if isinstance(res, str):
        print("Finder error:", res)
        return
    page = res["page"]
    print(f"Window: {page['window']} ({len(page['elements'])} elements)")
    for item in page["elements"][:20]:
        print(" ", item)


def _step_textedit() -> None:
    print("\n=== Step 3: TextEdit ('hello EV') ===")
    _open_app("TextEdit")
    print("New document:", dc.run("desktop_keys", {"app": "TextEdit", "keys": "cmd+n"}, ""))
    time.sleep(0.8)
    print("Type:", dc.run("desktop_type", {"app": "TextEdit", "text": "hello EV"}, ""))


def main() -> None:
    ok_ax, msg_ax = mac.check_accessibility(prompt=False)
    ok_sr, msg_sr = mac.check_screen_recording()
    print(f"Accessibility trusted: {ok_ax}")
    if not ok_ax:
        print(" ", msg_ax)
    print(f"Screen Recording allowed: {ok_sr}")
    if not ok_sr:
        print(" ", msg_sr)
    if not ok_ax:
        print("\nGrant Accessibility permission to your terminal app and re-run.")
        raise SystemExit(1)

    _step_calculator()
    _step_finder()
    _step_textedit()
    print("\nDone.")


if __name__ == "__main__":
    main()
