"""Debug macOS window listing, AX titles, and element counts per app.

Prints the front-to-back window list and the element count per window for
VS Code, Anki, Chrome, and Finder.

Run:
    uv run python scripts/try_mac_windows.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ev.server import desktop_control_mac as mac

TARGETS = ("VS Code", "Anki", "Chrome", "Finder")


def _matches_target(win: mac.Win, target: str) -> bool:
    tl = target.lower()
    alias = mac._APPS.get(tl, tl)
    app_l = win.app_name.lower()
    bundle_l = win.bundle_id.lower()
    if tl == "vs code":
        return "visual studio code" in app_l or app_l == "code" or "vscode" in bundle_l
    return alias in app_l or tl in app_l or tl in bundle_l


def main() -> None:
    ok_ax, msg_ax = mac.check_accessibility(prompt=False)
    print(f"Accessibility trusted: {ok_ax}")
    if not ok_ax:
        print(" ", msg_ax)
        raise SystemExit(1)

    wins = mac.list_windows(include_ax_titles=True)
    print(f"\n=== Visible Windows ({len(wins)}, front to back) ===")
    for item in mac.format_windows(wins):
        flag = " [FRONT]" if item["frontmost"] else ""
        px, py = item["pos"]
        w, h = item["size"]
        print(
            f"  #{item['id']}: {item['app']} — {item['title']!r} "
            f"at ({px}, {py}) {w}x{h}{flag}"
        )

    print("\n=== Element Counts by Target App ===")
    for target in TARGETS:
        matched = [w for w in wins if _matches_target(w, target)]
        if not matched:
            print(f"\n{target}: (no visible windows)")
            continue
        print(f"\n{target} ({len(matched)} window{'s' if len(matched) != 1 else ''}):")
        for w in matched:
            els = mac._snapshot(w, fresh=True)
            hint = ""
            if mac._is_electron_app(w.bundle_id, w.app_name) and len(els) < 10:
                hint = " [weak AX tree -> use keyboard shortcuts]"
            elif mac._is_anki_app(w.bundle_id, w.app_name) and not els:
                hint = " [empty AX tree -> use desktop_point]"
            print(f"  - {w.title!r}: {len(els)} elements{hint}")
            for e in els[:8]:
                print(f"      {e.type}: {e.name!r} @ ({e.x}, {e.y})")


if __name__ == "__main__":
    main()
