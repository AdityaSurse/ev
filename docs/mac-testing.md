# EV macOS Manual Test Checklist

Use this checklist after setting up EV on macOS 13+ (Apple Silicon or Intel).

## 1. Environment & Doctor
- [ ] All cache vars point at your external disk (`OLLAMA_MODELS`, `HF_HOME`, `UV_CACHE_DIR`, `npm_config_cache`, `PLAYWRIGHT_BROWSERS_PATH`, `EV_HOME`).
- [ ] Run `uv run ev doctor` — verify macOS version, CPU arch, Python 3.11–3.13, free disk space on `/` and EV disk, Ollama, OmniRoute, all 4 permissions, and selected microphone.
- [ ] Run `uv run pytest tests/mac -q` — all tests pass.

## 2. Permissions Panel & Graceful Degradation
- [ ] Launch EV with a permission missing — verify the blue **EV Permissions** panel opens and names the correct host app (e.g., `Add Antigravity to Accessibility`).
- [ ] Click **Grant** on each row — verify the exact System Settings > Privacy & Security pane opens.
- [ ] Toggle a permission on — verify the panel updates automatically within 2 seconds.
- [ ] Verify Screen Recording displays the restart note.
- [ ] Without **Accessibility**: confirm Pilot explains it can't drive the Mac yet (no crash).
- [ ] Without **Screen Recording**: confirm `"what's on my screen"` and `desktop_point` explain Screen Recording is needed (no crash).
- [ ] Without **Microphone**: confirm HUD text box still works (no crash/loop).

## 3. Blue Theme & Assets
- [ ] Open HUD (`http://localhost:5173/ev?orbdemo`) — confirm blue palette (`#0A84FF`, `#0060DF`, `#5AC8FA`, `#E6F2FF`, `#050B18`, `#0B1E3F`) and amber `#FF9F0A` error state (no red).
- [ ] Confirm floating orb shows blue animations (`idle`, `hearing`, `thinking`, `speaking`, amber `error`) with `"EV"` label underneath.
- [ ] Confirm Dock has **no** EV icon (`NSApplicationActivationPolicyAccessory`).

## 4. Floating Orb & Menu Bar
- [ ] Double-click `Start EV.command` (or run `make start`) — Ollama starts if needed, blue orb and menu-bar icon appear.
- [ ] Drag the orb to another spot, switch Spaces, and enter a full-screen app — orb stays visible and position persists across restarts.
- [ ] Click orb — opens HUD without stealing focus unexpectedly during Pilot runs.
- [ ] Right-click orb — opens the same menu as the menu-bar icon (`Open EV`, `Floating orb`, `Listening ("Hey EV")`, `Private voice`, `Microphone`, `Voice ID`, `Check permissions`, `Pilot mode`, `Start at login`, `Quit EV`).

## 5. Desktop Control & Pilot Mode
- [ ] Run `uv run python scripts/try_mac_desktop.py` — Calculator clicks `1, 2, +, 3, 0, =` and reads `42`, Finder lists elements, TextEdit types `hello EV`.
- [ ] Say *"Hey EV, pilot mode. Open Calculator and add 12 and 30"* — blue AI cursor moves to buttons, pill updates, result is `42`.
- [ ] Press **Esc twice** mid-run — Pilot stops immediately.
- [ ] Move the mouse > 40 px mid-run — Pilot stops immediately.
- [ ] Verify risky actions (`cmd+q`, `cmd+delete`, `cmd+option+esc`, clicking Delete/Send/Buy) ask for `"yes"` first.

## 6. System Controls, Voice & Autostart
- [ ] Run `uv run python scripts/try_mac_system.py` — volume sets/restores, media play/pause posts, app tracker prints front app, `say` stops immediately when interrupted, LaunchAgent installs and uninstalls cleanly.
- [ ] Verify `LaunchAgent` plist is at `~/Library/LaunchAgents/com.adityasurse.ev.plist` with `RunAtLoad = true`, `KeepAlive = false`, and wrapper waiting up to 60 s for the external disk.
- [ ] Enable **Private voice** — EV speaks via macOS `say` (`EV_LOCAL_VOICE`, default `Daniel`) and stops instantly when interrupted.
