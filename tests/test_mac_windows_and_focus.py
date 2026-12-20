"""Tests for macOS multi-window listing, matching, verified focus, weak AX, and Pilot."""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock

from ev.server import desktop_control as dc
from ev.server import desktop_control_mac as mac
from ev.server import pilot_mode as p
from tests.desktop_fakes import fake_desktop_control


def _sample_windows():
    return [
        mac.Win(
            pid=101,
            index=0,
            title="project-a — Visual Studio Code",
            app_name="Code",
            bundle_id="com.microsoft.VSCode",
            window_id=1001,
            x=0,
            y=25,
            w=1200,
            h=800,
            frontmost=False,
        ),
        mac.Win(
            pid=101,
            index=1,
            title="hello.py — Visual Studio Code",
            app_name="Code",
            bundle_id="com.microsoft.VSCode",
            window_id=1002,
            x=60,
            y=40,
            w=1200,
            h=800,
            frontmost=False,
        ),
        mac.Win(
            pid=202,
            index=0,
            title="User 1 - Anki",
            app_name="Anki",
            bundle_id="net.ankiweb.dtop",
            window_id=2001,
            x=100,
            y=80,
            w=900,
            h=650,
            frontmost=False,
        ),
    ]


def test_list_windows_orders_front_to_back_and_merges_ax_titles(monkeypatch):
    class _FakeApp:
        def __init__(self, name, bundle):
            self._name = name
            self._bundle = bundle

        def localizedName(self):
            return self._name

        def bundleIdentifier(self):
            return self._bundle

    apps = {
        101: _FakeApp("Code", "com.microsoft.VSCode"),
        202: _FakeApp("Anki", "net.ankiweb.dtop"),
    }
    fake_cocoa = types.SimpleNamespace(
        NSRunningApplication=types.SimpleNamespace(
            runningApplicationWithProcessIdentifier_=lambda pid: apps.get(pid)
        )
    )
    monkeypatch.setattr(mac, "_imports", lambda: (fake_cocoa, None, None))
    monkeypatch.setattr(mac, "_front_pid", lambda: 202)
    monkeypatch.setattr(mac, "_automated", lambda pid: False)
    monkeypatch.setattr(
        mac,
        "_quartz_windows_ordered",
        lambda: [
            {"pid": 202, "window_id": 2001, "title": "", "owner": "Anki", "x": 100, "y": 80, "w": 900, "h": 650},
            {"pid": 101, "window_id": 1001, "title": "project-a", "owner": "Code", "x": 0, "y": 25, "w": 1200, "h": 800},
            {"pid": 101, "window_id": 1002, "title": "hello.py", "owner": "Code", "x": 60, "y": 40, "w": 1200, "h": 800},
        ],
    )
    monkeypatch.setattr(
        mac,
        "_ax_window_infos",
        lambda pid, bundle="", app_name="": (
            [{"el": object(), "index": 0, "title": "User 1 - Anki", "rect": (100, 80, 900, 650)}]
            if pid == 202
            else [
                {"el": object(), "index": 0, "title": "project-a — Visual Studio Code", "rect": (0, 25, 1200, 800)},
                {"el": object(), "index": 1, "title": "hello.py — Visual Studio Code", "rect": (60, 40, 1200, 800)},
            ]
        ),
    )

    wins = mac.list_windows()
    assert [w.app_name for w in wins] == ["Anki", "Code", "Code"]
    assert wins[0].title == "User 1 - Anki" and wins[0].frontmost is True
    assert wins[1].frontmost is False and wins[2].frontmost is False
    formatted = mac.format_windows(wins)
    assert formatted[0]["id"] == 1 and formatted[0]["frontmost"] is True
    assert formatted[2]["id"] == 3 and "hello.py" in formatted[2]["title"]


def test_match_windows_title_frontmost_and_ambiguity(monkeypatch):
    wins = _sample_windows()
    monkeypatch.setattr(mac, "_WINDOW_LIST", wins)

    # Specific title beats the other VS Code window.
    chosen, amb = mac.match_windows("hello.py", wins)
    assert chosen is wins[1] and amb == []

    # Direct #N lookup.
    chosen, amb = mac.match_windows("#3", wins)
    assert chosen is wins[2] and amb == []

    # Two VS Code windows tied and neither frontmost -> ambiguous!
    chosen, amb = mac.match_windows("VS Code", wins)
    assert chosen is None and len(amb) == 2
    prompt = mac.format_ambiguity_prompt(amb)
    assert "project-a" in prompt and "hello.py" in prompt and "Which one" in prompt

    # If one of the tied VS Code windows IS frontmost -> pick it!
    wins[0].frontmost = True
    chosen, amb = mac.match_windows("VS Code", wins)
    assert chosen is wins[0] and amb == []


def test_focus_verifies_ax_focused_window_retries_and_clicks_titlebar(monkeypatch):
    win = _sample_windows()[1]
    events = []
    ax_win = object()

    class _FakeApp:
        def activateWithOptions_(self, opt):
            events.append("activate")

    fake_cocoa = types.SimpleNamespace(
        NSRunningApplication=types.SimpleNamespace(
            runningApplicationWithProcessIdentifier_=lambda pid: _FakeApp()
        ),
        NSApplicationActivateIgnoringOtherApps=1,
    )
    fake_as = types.SimpleNamespace(
        AXUIElementPerformAction=lambda el, act: events.append(act) or 0
    )
    monkeypatch.setattr(mac, "_imports", lambda: (fake_cocoa, fake_as, None))
    monkeypatch.setattr(mac, "check_accessibility", lambda prompt=False: (True, ""))
    monkeypatch.setattr(mac, "_ax_window_for", lambda w: ax_win)
    monkeypatch.setattr(mac, "_ax_set", lambda el, attr, val: events.append((attr, val)) or True)
    monkeypatch.setattr(mac.time, "sleep", lambda s: None)

    # Fail all 3 AX attempts, succeed only after title-bar click!
    checks = iter([False, False, False, True])
    monkeypatch.setattr(mac, "_is_window_focused", lambda w, ax: next(checks))
    monkeypatch.setattr(mac, "click_at", lambda x, y, **kw: events.append(("click_title", x, y)))

    assert mac.focus(win) is True
    assert events.count("activate") == 3
    assert events.count("AXRaise") == 3
    assert events.count(("AXMain", True)) == 3
    assert events.count(("AXFocused", True)) == 3
    assert ("click_title", win.x + win.w // 2, win.y + 14) in events

    # If focus still fails after title-bar click -> returns False!
    monkeypatch.setattr(mac, "_is_window_focused", lambda w, ax: False)
    assert mac.focus(win) is False


def test_desktop_control_never_acts_when_focus_fails(monkeypatch):
    from ev import permissions_mac

    win = _sample_windows()[2]
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(permissions_mac, "check_accessibility", lambda prompt=False: (True, ""))
    monkeypatch.setattr(dc, "_check_ax", lambda: "")
    monkeypatch.setattr(dc, "match_windows", lambda q: (win, []))
    monkeypatch.setattr(dc, "focus", lambda w: False)
    pressed = []
    typed = []
    monkeypatch.setattr(dc, "press", pressed.append)
    monkeypatch.setattr(dc, "type_text", lambda text, newline="enter": typed.append(text))

    out_k = dc.execute("keys", {"keys": "cmd+n", "app": "Anki"})
    assert "Couldn't confirm focus" in out_k and pressed == []

    out_t = dc.run("desktop_type", {"app": "Anki", "text": "Test"}, "type Test")
    assert "Couldn't confirm focus" in out_t and typed == []


def test_electron_snapshot_waits_300ms_and_retries_when_sparse(monkeypatch):
    win = _sample_windows()[0]
    sleeps = []
    walks = [
        [mac._El("Close", "Button", 10, 10, False, 10, 10)],  # < 10 elements
        [mac._El(f"B{i}", "Button", i * 10, 10, False, 10, 10) for i in range(12)],
    ]
    ax_sets = []
    fake_as = types.SimpleNamespace(AXUIElementCreateApplication=lambda pid: object())
    monkeypatch.setattr(mac, "_imports", lambda: (None, fake_as, None))
    monkeypatch.setattr(mac, "check_accessibility", lambda prompt=False: (True, ""))
    monkeypatch.setattr(mac, "_ax_set", lambda el, attr, val: ax_sets.append((attr, val)) or True)
    monkeypatch.setattr(mac, "_ax_window_for", lambda w: object())
    monkeypatch.setattr(mac, "_walk_snapshot", lambda w, ax, unnamed=False: walks.pop(0))
    monkeypatch.setattr(mac.time, "sleep", sleeps.append)
    monkeypatch.setattr(mac, "_CACHE", {})

    els = mac._snapshot(win, fresh=True)
    assert ("AXManualAccessibility", True) in ax_sets
    assert sleeps == [0.3]
    assert len(els) == 12


def test_locate_falls_back_to_coords_when_ax_tree_is_empty(monkeypatch):
    from PIL import Image

    from ev.server import vision_mode

    win = _sample_windows()[2]  # 900x650 at (100, 80)
    monkeypatch.setattr(mac, "_grab_window", lambda w: (Image.new("RGB", (900, 650)), ""))
    monkeypatch.setattr(mac, "_snapshot", lambda w, fresh=False, unnamed=False: [])
    monkeypatch.setattr(vision_mode, "look", lambda *a, **kw: "450 610")

    at, err = mac._locate(win, "Create Deck button at the bottom")
    assert err == ""
    assert at == (100 + 450, 80 + 610)


def test_focus_editor_skips_dialogs_and_focuses_textarea(monkeypatch):
    win = _sample_windows()[0]
    monkeypatch.setattr(mac, "check_accessibility", lambda prompt=False: (True, ""))
    monkeypatch.setattr(mac, "is_browser_window", lambda w: False)
    monkeypatch.setattr(mac, "_focused_ax_element", lambda w: None)

    # Save dialog open over window -> leave focus alone!
    monkeypatch.setattr(mac, "_dialogs", lambda w: {"Save"})
    assert mac.focus_editor(win) is False

    # No dialog -> focus the AXTextArea!
    monkeypatch.setattr(mac, "_dialogs", lambda w: set())
    editor_ax = object()
    editor_el = mac._El("Editor", "Edit", 500, 400, False, 800, 600)
    monkeypatch.setattr(mac, "_snapshot", lambda w, fresh=False, unnamed=False: [editor_el])
    monkeypatch.setattr(
        mac,
        "_AX_REFS",
        {(win.pid, win.index, "Editor", "Edit", 500, 400): editor_ax},
    )
    monkeypatch.setattr(mac, "_ax_get", lambda el, attr: "AXTextArea" if el is editor_ax and attr == "AXRole" else None)
    focused = []
    monkeypatch.setattr(mac, "_ax_set", lambda el, attr, val: (focused.append((el, attr, val)), True)[1])

    assert mac.focus_editor(win) is True
    assert focused == [(editor_ax, "AXFocused", True)]


class _NoStop:
    why = ""
    quiet_until = 0.0

    def mark(self):
        pass

    def moved(self):
        return bool(self.why)

    def close(self):
        pass


def test_pilot_shows_window_list_and_handles_window_command(monkeypatch):
    from ev import permissions_mac

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(permissions_mac, "check_accessibility", lambda prompt=False: (True, ""))
    fake_desktop_control(monkeypatch, types.SimpleNamespace(GLIDE=False))
    monkeypatch.setattr(p, "_Stop", _NoStop)

    assert p.parse("window 2") == ("window", {"id": 2})
    assert p.parse("window #3") == ("window", {"id": 3})
    assert p.parse('window "Anki"') == ("window", {"text": "Anki"})

    seen_prompts = []
    replies = iter(
        [
            "window 2\n",
            'press cmd+n\ntype "print(\'hello world\')"\npress cmd+s\n',
            'done "Created and saved hello.py."\n',
        ]
    )

    def fake_stream(msgs):
        seen_prompts.append(msgs[1]["content"])
        return iter([next(replies)])

    monkeypatch.setattr(p, "_stream", fake_stream)
    calls = []

    def run_tool(conv, name, args, said=""):
        calls.append((name, args))
        if name == "desktop_windows" and not args:
            return '{"windows": [{"id": 1, "app": "Code", "title": "project-a"}, {"id": 2, "app": "Code", "title": "hello.py"}, {"id": 3, "app": "Anki", "title": "User 1 - Anki"}]}'
        if name == "desktop_windows" and args.get("select") == 2:
            return 'Focused window "hello.py" (Code).'
        if name == "desktop_elements":
            return '{"window": "hello.py", "elements": []}'
        return "ok"

    said = list(
        p.run(
            "t",
            "in VS Code make a new file and write a Python hello world program",
            run_tool,
        )
    )
    assert "Open windows (front to back):" in seen_prompts[0]
    assert seen_prompts[0].index("Open windows") < seen_prompts[0].index("Screen now:")
    assert ("desktop_windows", {"select": 2}) in calls
    assert ("desktop_keys", {"keys": "cmd+n", "app": "hello.py"}) in calls
    assert ("desktop_type", {"text": "print('hello world')", "app": "hello.py"}) in calls
    assert ("desktop_keys", {"keys": "cmd+s", "app": "hello.py"}) in calls
    assert said == ["Created and saved hello.py."]


def test_pilot_asks_when_window_selection_is_ambiguous(monkeypatch):
    from ev import permissions_mac

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(permissions_mac, "check_accessibility", lambda prompt=False: (True, ""))
    fake_desktop_control(monkeypatch, types.SimpleNamespace(GLIDE=False))
    monkeypatch.setattr(p, "_Stop", _NoStop)

    msg = 'Multiple matching windows are open: "project-a" (Code), "hello.py" (Code). Which one should I use?'
    replies = iter(["window \"VS Code\"\n"])
    monkeypatch.setattr(p, "_stream", lambda msgs: iter([next(replies)]))

    def run_tool(conv, name, args, said=""):
        if name == "desktop_windows" and not args:
            return '{"windows": []}'
        if name == "desktop_windows" and args.get("select"):
            return msg
        if name == "desktop_elements":
            return '{"window": "Anki", "elements": []}'
        return "ok"

    said = list(p.run("t", "switch to VS Code", run_tool))
    assert said == [msg]
