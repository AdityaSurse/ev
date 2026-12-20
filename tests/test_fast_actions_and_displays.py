"""Tests for multi-display coordinates, fast-path direct actions, Pilot settle/verify, and STT config."""

from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

from ev import ev_desktop, pilot_cursor
from ev.server import desktop_control as dc
from ev.server import desktop_control_mac as mac
from ev.server import ev_brain, fast_actions
from ev.server import pilot_mode as p
from tests.desktop_fakes import fake_desktop_control


def _two_displays():
    return [
        {
            "display_id": 1,
            "label": "MacBook",
            "is_builtin": True,
            "is_main": True,
            "x": 0,
            "y": 0,
            "w": 1440,
            "h": 900,
            "cocoa_x": 0.0,
            "cocoa_y": 0.0,
            "cocoa_w": 1440.0,
            "cocoa_h": 900.0,
            "scale": 2.0,
        },
        {
            "display_id": 2,
            "label": "Monitor",
            "is_builtin": False,
            "is_main": False,
            "x": -2560,
            "y": -540,
            "w": 2560,
            "h": 1440,
            "cocoa_x": -2560.0,
            "cocoa_y": 0.0,
            "cocoa_w": 2560.0,
            "cocoa_h": 1440.0,
            "scale": 1.0,
        },
    ]


def test_per_display_cocoa_flip_and_bounds():
    displays = _two_displays()
    macbook, monitor = displays

    assert mac.virtual_desktop_bounds(displays) == (-2560, -540, 1440, 900)
    assert mac.display_for_point(100, 100, displays)["label"] == "MacBook"
    assert mac.display_for_point(-1000, -200, displays)["label"] == "Monitor"
    assert mac.display_for_rect(-2000, -400, 1200, 800, displays)["label"] == "Monitor"
    assert mac.display_for_rect(200, 100, 900, 700, displays)["label"] == "MacBook"

    # Main display: top=100, box_h=240 -> 900 - 100 - 240 = 560
    assert mac.quartz_to_cocoa_y(100, 240, macbook) == 560.0
    # External monitor (height=1440, Quartz y=-540..900, Cocoa y=0..1440):
    # top=-440 (100px down from monitor top), box_h=240 -> 1440 - 100 - 240 = 1100
    assert mac.quartz_to_cocoa_y(-440, 240, monitor) == 1100.0
    # External monitor positioned BELOW main (Quartz y=900..1980, Cocoa y=-1080..0)
    below = {
        "y": 900,
        "cocoa_y": -1080.0,
        "cocoa_h": 1080.0,
    }
    assert mac.quartz_to_cocoa_y(1000, 240, below) == -340.0


def test_list_windows_tags_display_label(monkeypatch):
    displays = _two_displays()
    monkeypatch.setattr(mac, "list_displays", lambda: displays)
    monkeypatch.setattr(mac, "_front_pid", lambda: 10)
    monkeypatch.setattr(mac, "_automated", lambda pid: False)
    monkeypatch.setattr(
        mac,
        "_ax_window_infos",
        lambda pid, b="", a="": [],
    )
    apps = {
        10: types.SimpleNamespace(
            localizedName=lambda: "Google Chrome",
            bundleIdentifier=lambda: "com.google.Chrome",
        ),
        20: types.SimpleNamespace(
            localizedName=lambda: "Code",
            bundleIdentifier=lambda: "com.microsoft.VSCode",
        ),
    }
    fake_cocoa = types.SimpleNamespace(
        NSRunningApplication=types.SimpleNamespace(
            runningApplicationWithProcessIdentifier_=lambda pid: apps.get(pid)
        )
    )
    monkeypatch.setattr(mac, "_imports", lambda: (fake_cocoa, None, None))
    monkeypatch.setattr(
        mac,
        "_quartz_windows_ordered",
        lambda: [
            {"pid": 10, "window_id": 1, "title": "YouTube", "owner": "Google Chrome", "x": -2000, "y": -300, "w": 1600, "h": 900},
            {"pid": 20, "window_id": 2, "title": "EV", "owner": "Code", "x": 100, "y": 50, "w": 1000, "h": 700},
            {"pid": 20, "window_id": 3, "title": "app.py — ev", "owner": "Code", "x": 100, "y": 50, "w": 1000, "h": 700},
        ],
    )
    wins = mac.list_windows(include_ax_titles=False)
    assert wins[0].display == "Monitor" and wins[0].app_name == "Google Chrome"
    assert wins[1].display == "MacBook" and wins[1].title == "app.py — ev"
    fmt = mac.format_windows(wins)
    assert fmt[0]["display"] == "Monitor"
    assert fmt[1]["display"] == "MacBook"


def test_pilot_cursor_uses_target_display_frame_and_scale(monkeypatch):
    displays = _two_displays()
    monkeypatch.setattr(mac, "list_displays", lambda: displays)
    monkeypatch.setattr(pilot_cursor, "_visible", lambda: True)
    monkeypatch.setattr(pilot_cursor, "_pil_to_nsimage", lambda img, w, h: ("img", w, h))
    monkeypatch.setattr(dc, "CURSOR", {
        "x": -1000.0,
        "y": -380.0,
        "state": "click",
        "verb": "click",
        "label": "Play",
        "step": 1,
        "typed": "",
        "target": None,
        "target_t": 0.0,
        "click_t": 0.0,
        "hidden": False,
        "linger": 0.0,
    })

    frames = []
    ordered = []
    cur = object.__new__(pilot_cursor.MacPilotCursor)
    cur.win = types.SimpleNamespace(
        screen=lambda: None,
        setFrame_display_=lambda rect, disp: frames.append(rect),
        orderFrontRegardless=lambda: ordered.append(True),
        orderOut_=lambda _: None,
    )
    cur.view = types.SimpleNamespace(setImage_=lambda img: None)
    cur.trail = []
    cur.shown = False
    cur._screen_cls = types.SimpleNamespace(mainScreen=lambda: None)
    cur._rect_fn = lambda x, y, w, h: (x, y, w, h)

    cur.tick()
    ox = -1000.0 - pilot_cursor.TIP[0]
    oy = -380.0 - pilot_cursor.TIP[1]
    expected_y = 0.0 + 1440.0 - (oy - (-540.0)) - pilot_cursor.BOX[1]
    assert frames == [(ox, expected_y, pilot_cursor.BOX[0], pilot_cursor.BOX[1])]
    assert ordered == [True]


def test_fast_actions_new_tab_and_site_searches(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    scripts = []
    opened = []

    def fake_osa(script, timeout=10.0):
        scripts.append(script)
        return subprocess.CompletedProcess(["osascript"], 0, stdout="", stderr="")

    monkeypatch.setattr(fast_actions, "_run_osascript", fake_osa)
    monkeypatch.setattr(
        "ev.server.pc_control._open_in_browser",
        lambda url, browser=None: opened.append((url, browser)),
    )

    # Compound: new tab in Chrome + YouTube search
    res = fast_actions.try_handle(
        "t", "open a new tab in Chrome and search lofi music on YouTube"
    )
    assert "new tab" in res and "Youtube" in res and "lofi music" in res
    assert 'make new tab at end of tabs of front window with properties {URL:"https://www.youtube.com/results?search_query=lofi+music"}' in scripts[-1]

    # Single: new tab in Chrome
    res2 = fast_actions.try_handle("t", "new tab in Chrome")
    assert res2 == "Opened a new tab in Google Chrome."
    assert 'tell application "Google Chrome"' in scripts[-1]
    assert "make new tab at end of tabs of front window" in scripts[-1]

    # Direct search URLs
    assert fast_actions.search_url_for("youtube", "lofi music") == "https://www.youtube.com/results?search_query=lofi+music"
    assert fast_actions.search_url_for("google", "cats") == "https://www.google.com/search?q=cats"
    assert fast_actions.search_url_for("amazon", "usb c hub") == "https://www.amazon.com/s?k=usb+c+hub"
    assert fast_actions.search_url_for("wikipedia", "python") == "https://en.wikipedia.org/wiki/Special:Search?search=python"
    assert fast_actions.search_url_for("github", "openjarvis") == "https://github.com/search?q=openjarvis"

    res3 = fast_actions.try_handle("t", "search rust async on GitHub in Safari")
    assert "Github" in res3 and "Safari" in res3
    assert opened[-1] == ("https://github.com/search?q=rust+async", "Safari")


def test_fast_actions_play_first_video_and_js_disabled_hint(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(fast_actions.time, "sleep", lambda s: None)

    def fake_disabled(script, timeout=10.0):
        if "loading of active tab" in script:
            return subprocess.CompletedProcess(["osascript"], 0, stdout="false|https://www.youtube.com/results?search_query=lofi\n", stderr="")
        return subprocess.CompletedProcess(
            ["osascript"],
            1,
            stdout="",
            stderr="Executing JavaScript through AppleScript is turned off. To turn it on, from the menu bar, go to View > Developer > Allow JavaScript from Apple Events.",
        )

    monkeypatch.setattr(fast_actions, "_run_osascript", fake_disabled)
    msg = fast_actions.try_handle("t", "play the first video")
    assert "View > Developer > Allow JavaScript from Apple Events" in msg

    def fake_ok(script, timeout=10.0):
        if "loading of active tab" in script:
            return subprocess.CompletedProcess(["osascript"], 0, stdout="false|https://www.youtube.com/results?search_query=lofi\n", stderr="")
        return subprocess.CompletedProcess(["osascript"], 0, stdout="https://www.youtube.com/watch?v=abc\n", stderr="")

    monkeypatch.setattr(fast_actions, "_run_osascript", fake_ok)
    assert fast_actions.try_handle("t", "play the first video") == "Playing the first YouTube video in Chrome."


def test_fast_actions_vscode_file_create_and_overwrite_confirm(monkeypatch, tmp_path=None):
    import tempfile

    monkeypatch.setattr(sys, "platform", "darwin")
    with tempfile.TemporaryDirectory() as td:
        folder = Path(td)
        launched = []
        monkeypatch.setattr(fast_actions, "_vscode_open_folder", lambda: folder)
        monkeypatch.setattr(fast_actions, "_generate_code", lambda fn, spec: 'print("hello world")\n')
        monkeypatch.setattr(fast_actions.shutil, "which", lambda cmd: "/usr/local/bin/code")
        monkeypatch.setattr(fast_actions.subprocess, "run", lambda cmd, **kw: launched.append(cmd))
        monkeypatch.setattr(ev_brain, "log_action", lambda *a, **kw: None)
        ev_brain._DRAFTS.clear()

        out = fast_actions.try_handle(
            "c1", "in VS Code make hello.py that prints hello world"
        )
        target = folder / "hello.py"
        assert target.exists() and target.read_text(encoding="utf-8") == 'print("hello world")\n'
        assert launched == [["/usr/local/bin/code", str(target)]]
        assert "Opened" in out or "opened it in VS Code" in out

        # Second time -> file exists, MUST ask before overwriting!
        monkeypatch.setattr(fast_actions, "_generate_code", lambda fn, spec: 'print("updated")\n')
        ask = fast_actions.try_handle(
            "c1", "in VS Code make hello.py that prints updated"
        )
        assert "already exists" in ask and "yes" in ask.lower()
        assert target.read_text(encoding="utf-8") == 'print("hello world")\n'
        assert "c1" in ev_brain._DRAFTS

        # Approve overwrite via ev_brain._approved()
        done = ev_brain._approved("c1", ev_brain._DRAFTS.pop("c1"), "yes")
        assert target.read_text(encoding="utf-8") == 'print("updated")\n'
        assert "opened it in VS Code" in done


def test_fast_actions_notes_reminders_calendar_mail(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    scripts = []

    def fake_osa(script, timeout=10.0):
        scripts.append(script)
        return subprocess.CompletedProcess(["osascript"], 0, stdout="", stderr="")

    monkeypatch.setattr(fast_actions, "_run_osascript", fake_osa)

    assert "Created note" in fast_actions.try_handle("t", "create a note called Groceries saying milk and eggs")
    assert 'tell application "Notes"' in scripts[-1]

    assert "Added reminder" in fast_actions.try_handle("t", "remind me to call mom")
    assert 'tell application "Reminders"' in scripts[-1]

    assert "Created calendar event" in fast_actions.try_handle("t", "create a calendar event Dentist tomorrow at 10 am")
    assert 'tell application "Calendar"' in scripts[-1]

    assert "Mail draft" in fast_actions.try_handle("t", "draft an email to bob@example.com subject Hello saying Hi Bob")
    assert 'tell application "Mail"' in scripts[-1]
    assert "bob@example.com" in scripts[-1] and "visible:true" in scripts[-1]


def test_pilot_runs_fast_path_without_click_loop(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(fast_actions, "try_handle", lambda conv, said: "Opened a new tab in Google Chrome and searched Youtube for lofi music.")
    monkeypatch.setattr(p, "_stream", lambda msgs: (_ for _ in ()).throw(AssertionError("click loop should not run")))

    said = list(p.run("t", "open a new tab in Chrome and search lofi music on YouTube"))
    assert said == ["Opened a new tab in Google Chrome and searched Youtube for lofi music."]


def test_pilot_settle_and_file_done_verification(monkeypatch):
    from ev import permissions_mac

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(permissions_mac, "check_accessibility", lambda prompt=False: (True, ""))
    monkeypatch.setattr(fast_actions, "try_handle", lambda conv, said: None)
    fake_desktop_control(monkeypatch, types.SimpleNamespace(GLIDE=False))

    class _NoStop:
        why = ""
        quiet_until = 0.0
        def mark(self): pass
        def moved(self): return False
        def close(self): pass

    monkeypatch.setattr(p, "_Stop", _NoStop)
    sleeps = []
    monkeypatch.setattr(p.time, "sleep", sleeps.append)
    exists = {"ok": False}
    monkeypatch.setattr(p, "_file_exists_somewhere", lambda fn: fn == "demo.py" and exists["ok"])

    replies = iter([
        'done "Saved demo.py."\n',  # rejected: file does not exist yet!
        'press cmd+s\n',
        'done "Saved demo.py."\n',
    ])
    monkeypatch.setattr(p, "_stream", lambda msgs: iter([next(replies)]))

    def run_tool(conv, name, args, said=""):
        if name == "desktop_windows":
            return '{"windows": []}'
        if name == "desktop_elements":
            return '{"window": "Code", "elements": []}'
        if name == "desktop_keys":
            exists["ok"] = True
            return "Pressed cmd+s"
        return "ok"

    said = list(p.run("t", "save the file demo.py in the editor", run_tool))
    assert any(0.3 <= s <= 0.8 for s in sleeps)
    assert said == ["Saved demo.py."]


def test_stt_defaults_and_hints(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(ev_desktop.platform, "machine", lambda: "arm64")
    monkeypatch.delenv("EV_STT_LANGUAGE", raising=False)

    assert ev_desktop._default_stt_model() == "small.en"
    assert ev_desktop._stt_language() == "en"

    monkeypatch.setenv("EV_STT_LANGUAGE", "en-IN")
    assert ev_desktop._stt_language() == "en-IN"

    for word in (
        "EV",
        "pilot mode",
        "Chrome",
        "Safari",
        "YouTube",
        "VS Code",
        "Anki",
        "Notes",
        "Calculator",
        "Finder",
        "Spotify",
        "WhatsApp",
    ):
        assert word in ev_desktop._STT_HINTS, word
