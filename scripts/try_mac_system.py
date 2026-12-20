"""Verify Phase 6 macOS system features (no AI calls).

Checks:
1. Volume: read current volume, set to 30, verify, restore original.
2. Media: send play/pause (NX_KEYTYPE_PLAY).
3. Lock screen: asks confirmation first (or pass --lock to run).
4. App tracker: prints frontmost app and idle seconds.
5. Offline `say`: speaks with EV_LOCAL_VOICE (default Daniel) and stops when interrupted.
6. LaunchAgent: installs com.adityasurse.ev.plist cleanly, verifies keys, uninstalls cleanly.
"""

from __future__ import annotations

import plistlib
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ev import ev_desktop
from ev.server import app_tracker, pc_control


def main() -> None:
    print("=== 1. Volume ===")
    orig_vol = pc_control.volume_get()
    print("Current volume:", orig_vol)
    print("Set 30:", pc_control.volume_set(30))
    time.sleep(0.3)
    print("Read back:", pc_control.volume_get())
    if orig_vol is not None:
        print("Restore:", pc_control.volume_set(orig_vol))

    print("\n=== 2. Media (play/pause) ===")
    print(pc_control.media_key("play_pause"))

    print("\n=== 3. Lock screen ===")
    if "--lock" in sys.argv:
        ans = input("Lock screen now with pmset displaysleepnow? [y/N]: ").strip().lower()
        if ans == "y":
            print(pc_control.lock_screen())
        else:
            print("Skipped lock.")
    else:
        print("Skipped lock (pass --lock and confirm 'y' to test pmset displaysleepnow).")

    print("\n=== 4. App tracker ===")
    import Quartz

    idle_s = Quartz.CGEventSourceSecondsSinceLastEventType(
        Quartz.kCGEventSourceStateCombinedSessionState,
        Quartz.kCGAnyInputEventType,
    )
    print(f"Front app: {app_tracker._foreground_app()!r} (idle: {idle_s:.1f}s)")

    print("\n=== 5. Offline `say` voice + instant interrupt ===")
    voice = "Daniel"
    proc = subprocess.Popen(
        ["say", "-v", voice, "Testing EV offline voice. This sentence should stop right away when interrupted."]
    )
    time.sleep(0.8)
    was_running = proc.poll() is None
    proc.terminate()
    proc.wait(timeout=2)
    print(f"say running before interrupt: {was_running}, returncode after terminate(): {proc.returncode}")

    print("\n=== 6. LaunchAgent install & uninstall ===")
    ev_desktop.set_autostart(True)
    plist_path = ev_desktop.LAUNCH_AGENT_PLIST
    assert plist_path.exists(), f"Missing plist at {plist_path}"
    data = plistlib.loads(plist_path.read_bytes())
    print("Installed plist:", plist_path)
    print("  Label:", data["Label"])
    print("  RunAtLoad:", data["RunAtLoad"], "KeepAlive:", data["KeepAlive"])
    print("  ProgramArguments:", data["ProgramArguments"])
    print("  Logs:", data["StandardOutPath"])
    assert data["RunAtLoad"] is True and data["KeepAlive"] is False
    assert ev_desktop.autostart_on() is True
    assert ev_desktop.LAUNCH_WRAPPER.exists()
    ev_desktop.set_autostart(False)
    assert not ev_desktop.autostart_on()
    print("Uninstalled LaunchAgent cleanly.")

    print("\n=== 7. CoreAudio microphones ===")
    print("Mics:", ev_desktop.list_mics())
    print("Default pick:", ev_desktop.pick_mic(""))
    print("\nPhase 6 checks complete.")


if __name__ == "__main__":
    main()
