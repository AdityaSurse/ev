"""Tests for explicit macOS browser targeting (Chrome / Safari)."""

from __future__ import annotations

import subprocess
import sys
import time
import types
from unittest.mock import MagicMock

from ev.server import browser_control, desktop_control_mac, pc_control, pilot_mode
from tests.desktop_fakes import fake_desktop_control


def test_detect_and_strip_browser():
    assert pc_control.detect_browser("open youtube.com on Chrome") == "Google Chrome"
    assert pc_control.detect_browser("open youtube.com in google chrome") == "Google Chrome"
    assert pc_control.detect_browser("open youtube.com using the Chrome browser") == "Google Chrome"
    assert pc_control.detect_browser("open youtube.com in Safari") == "Safari"
    assert pc_control.detect_browser("search safari wildlife on Chrome") == "Google Chrome"
    assert pc_control.detect_browser("search chrome extensions on Safari") == "Safari"
    assert pc_control.detect_browser("on Chrome, open youtube.com") == "Google Chrome"
    assert pc_control.detect_browser("open Chrome and search cats") == "Google Chrome"
    assert pc_control.detect_browser("open youtube.com") is None
    assert pc_control.detect_browser("open youtube.com in my browser") is None
    assert pc_control.detect_browser("search safari") is None
    assert pc_control.strip_browser_clause("youtube.com on Chrome") == "youtube.com"
    assert pc_control.strip_browser_clause("cats in Safari") == "cats"
    assert pc_control.strip_browser_clause("on Chrome youtube.com") == "youtube.com"


def test_site_in_url():
    assert pc_control.site_in_url("youtube.com", "https://www.youtube.com/")
    assert pc_control.site_in_url("youtube.com", "https://m.youtube.com/watch?v=abc")
    assert not pc_control.site_in_url(
        "youtube.com", "https://www.google.com/search?q=youtube.com"
    )
    assert not pc_control.site_in_url("youtube.com", "https://notyoutube.com/")
    assert pc_control.site_in_url(
        "https://github.com/org/repo", "https://github.com/org/repo/issues"
    )
    assert not pc_control.site_in_url(
        "https://github.com/org/repo", "https://github.com/"
    )
    assert not pc_control.site_in_url("youtube.com", "")


def test_open_youtube_on_chrome_ignores_safari_tab_and_opens_chrome(monkeypatch):
    cmds = []
    web_opened = []
    monkeypatch.setattr(pc_control, "_MAC", True)
    monkeypatch.setattr(pc_control, "_OPENED", {("Safari", "youtube.com"): time.monotonic()})
    monkeypatch.setattr(pc_control.webbrowser, "open", web_opened.append)
    monkeypatch.setattr(
        pc_control.subprocess,
        "run",
        lambda cmd, **kw: (cmds.append(cmd), types.SimpleNamespace(returncode=0))[1],
    )

    # Simulate Safari having youtube.com open, while Chrome does not.
    checked = []

    def fake_switch(site, browser=None):
        checked.append((site, browser))
        return browser == "Safari"

    monkeypatch.setattr(pc_control, "_switch_to_tab", fake_switch)

    out = pc_control.run(
        "open_website",
        {"url_or_search": "youtube.com"},
        "open youtube.com on Chrome",
    )
    assert checked == [("youtube.com", "Google Chrome")]
    assert cmds == [["open", "-a", "Google Chrome", "https://youtube.com"]]
    assert web_opened == []
    assert out == "Opened youtube.com in Google Chrome."


def test_search_on_specific_browser_uses_google_search_and_open_a(monkeypatch):
    cmds = []
    monkeypatch.setattr(pc_control, "_MAC", True)
    monkeypatch.setattr(pc_control, "_OPENED", {})
    monkeypatch.setattr(
        pc_control.subprocess,
        "run",
        lambda cmd, **kw: (cmds.append(cmd), types.SimpleNamespace(returncode=0))[1],
    )

    out = pc_control.run(
        "open_website",
        {"url_or_search": "python tutorials on Chrome"},
        "search python tutorials on Chrome",
    )
    assert cmds == [
        [
            "open",
            "-a",
            "Google Chrome",
            "https://www.google.com/search?q=python+tutorials",
        ]
    ]
    assert out == "Searching Google for python tutorials in Google Chrome."

    out2 = pc_control.run(
        "open_website",
        {"url_or_search": "cats"},
        "search cats in Safari",
    )
    assert cmds[-1] == ["open", "-a", "Safari", "https://www.google.com/search?q=cats"]
    assert out2 == "Searching Google for cats in Safari."


def test_open_website_confirm_preserves_browser(monkeypatch):
    cmds = []
    monkeypatch.setattr(pc_control, "_MAC", True)
    monkeypatch.setattr(pc_control, "_OPENED", {})
    monkeypatch.setattr(pc_control, "_switch_to_tab", lambda site, browser=None: False)
    monkeypatch.setattr(
        pc_control.subprocess,
        "run",
        lambda cmd, **kw: (cmds.append(cmd), types.SimpleNamespace(returncode=0))[1],
    )

    draft = pc_control.run(
        "open_website",
        {"url_or_search": "evil.example/x"},
        "open my mail on Chrome",
    )
    assert draft["action"] == "open_url"
    assert draft["args"] == {
        "url": "https://evil.example/x",
        "browser": "Google Chrome",
    }
    pc_control.execute("open_url", draft["args"])
    assert cmds == [["open", "-a", "Google Chrome", "https://evil.example/x"]]


def test_browser_control_uses_requested_browser_on_mac(monkeypatch):
    cmds = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(pc_control, "_MAC", True)
    monkeypatch.setattr(
        pc_control.subprocess,
        "run",
        lambda cmd, **kw: (cmds.append(cmd), types.SimpleNamespace(returncode=0))[1],
    )

    out = browser_control.run(
        "browser_open",
        {"url": "youtube.com"},
        "open youtube.com on Chrome",
    )
    assert cmds == [["open", "-a", "Google Chrome", "https://youtube.com"]]
    assert out == "Opened youtube.com in Google Chrome."

    out2 = browser_control.run(
        "browser_open",
        {"url": "cats"},
        "search cats on Safari",
    )
    assert cmds[-1] == ["open", "-a", "Safari", "https://www.google.com/search?q=cats"]
    assert out2 == "Searching Google for cats in Safari."


def test_switch_to_tab_scopes_to_requested_browser_and_can_open_new(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if cmd[0] == "osascript":
            # Only Safari would have matched, never Chrome.
            if 'tell application "Safari"' in cmd[2]:
                return subprocess.CompletedProcess(cmd, 0, stdout="OK\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="NO\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(desktop_control_mac.subprocess, "run", fake_run)

    assert not desktop_control_mac.switch_to_tab("youtube.com", browser="Chrome")
    assert all('tell application "Safari"' not in c[2] for c in calls if c[0] == "osascript")
    assert any('tell application "Google Chrome"' in c[2] for c in calls if c[0] == "osascript")

    calls.clear()
    assert desktop_control_mac.switch_to_tab(
        "youtube.com", browser="Chrome", open_if_missing=True
    )
    assert ["open", "-a", "Google Chrome", "https://youtube.com"] in calls
    assert all('tell application "Safari"' not in c[2] for c in calls if c[0] == "osascript")


def test_is_site_active_requires_frontmost_browser_and_matching_url(monkeypatch):
    state = {"front": "Safari", "urls": {"Safari": "https://www.youtube.com/", "Google Chrome": "https://www.google.com/search?q=youtube.com"}}

    def fake_run(cmd, **kw):
        script = cmd[2]
        if "frontmost is true" in script:
            return subprocess.CompletedProcess(cmd, 0, stdout=state["front"] + "\n", stderr="")
        if 'tell application "Safari"' in script:
            return subprocess.CompletedProcess(cmd, 0, stdout=state["urls"]["Safari"] + "\n", stderr="")
        if 'tell application "Google Chrome"' in script:
            return subprocess.CompletedProcess(cmd, 0, stdout=state["urls"]["Google Chrome"] + "\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    monkeypatch.setattr(desktop_control_mac.subprocess, "run", fake_run)

    # YouTube is open in Safari, NOT Chrome.
    assert not desktop_control_mac.is_site_active("youtube.com", "Google Chrome")
    assert desktop_control_mac.is_site_active("youtube.com", "Safari")

    # Chrome is frontmost, but on a Google search results page mentioning youtube.com.
    state["front"] = "Google Chrome"
    assert not desktop_control_mac.is_site_active("youtube.com", "Google Chrome")

    # Chrome is frontmost on YouTube itself.
    state["urls"]["Google Chrome"] = "https://www.youtube.com/watch?v=123"
    assert desktop_control_mac.is_site_active("youtube.com", "Google Chrome")


class _NoStop:
    why = ""
    quiet_until = 0.0

    def mark(self):
        pass

    def moved(self):
        return bool(self.why)

    def close(self):
        pass


def test_pilot_rejects_premature_done_until_requested_browser_is_active(monkeypatch):
    from ev import permissions_mac

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(permissions_mac, "check_accessibility", lambda: (True, ""))
    fake_desktop_control(monkeypatch, types.SimpleNamespace(GLIDE=False))
    monkeypatch.setattr(pilot_mode, "_Stop", _NoStop)

    active = {"chrome_youtube": False}
    monkeypatch.setattr(
        pilot_mode,
        "_browser_site_confirmed",
        lambda site, browser=None: (
            browser == "Google Chrome"
            and site == "youtube.com"
            and active["chrome_youtube"]
        ),
    )

    replies = iter(
        [
            'done "YouTube is already open."\n',  # premature! Safari has YouTube, not Chrome
            'open "youtube.com on Chrome"\n',
            'done "Opened YouTube in Chrome."\n',
        ]
    )
    monkeypatch.setattr(pilot_mode, "_stream", lambda msgs: iter([next(replies)]))

    calls = []

    def run_tool(conv, name, args, said=""):
        calls.append((name, args))
        if name == "desktop_elements":
            return '{"window": "Safari - YouTube", "elements": ["YouTube (Heading)"]}'
        if name == "open_website":
            assert args == {
                "url_or_search": "youtube.com",
                "browser": "Google Chrome",
            }
            active["chrome_youtube"] = True
            return "Opened youtube.com in Google Chrome."
        return "ok"

    # Use a phrasing that goes through the model loop (not _OPEN_FIRST) to test
    # rejection of a premature `done` on round 1 when Safari already shows YouTube.
    said = list(
        pilot_mode.run("t", "can you pull up youtube.com on Chrome", run_tool)
    )
    assert ("open_website", {"url_or_search": "youtube.com", "browser": "Google Chrome"}) in calls
    assert said == ["Opened YouTube in Chrome."]


def test_pilot_open_first_waits_for_chrome_verification(monkeypatch):
    from ev import permissions_mac

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(permissions_mac, "check_accessibility", lambda: (True, ""))
    fake_desktop_control(monkeypatch, types.SimpleNamespace(GLIDE=False))
    monkeypatch.setattr(pilot_mode, "_Stop", _NoStop)
    monkeypatch.setattr(pilot_mode, "_wait_browser_site", lambda site, browser=None, **kw: site == "youtube.com" and browser == "Google Chrome")
    monkeypatch.setattr(pilot_mode, "_stream", lambda msgs: iter([]))

    calls = []

    def run_tool(conv, name, args, said=""):
        calls.append((name, args))
        return "Opened youtube.com in Google Chrome."

    said = list(pilot_mode.run("t", "open youtube.com on Chrome", run_tool))
    assert calls == [
        ("open_website", {"url_or_search": "youtube.com", "browser": "Google Chrome"})
    ]
    assert said == ["Opened youtube.com in Google Chrome."]


def test_pilot_search_on_chrome(monkeypatch):
    from ev import permissions_mac

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(permissions_mac, "check_accessibility", lambda: (True, ""))
    fake_desktop_control(monkeypatch, types.SimpleNamespace(GLIDE=False))
    monkeypatch.setattr(pilot_mode, "_Stop", _NoStop)
    monkeypatch.setattr(pilot_mode, "_stream", lambda msgs: iter([]))

    calls = []

    def run_tool(conv, name, args, said=""):
        calls.append((name, args))
        return "Searching Google for cats in Google Chrome."

    said = list(pilot_mode.run("t", "search cats on Chrome", run_tool))
    assert calls == [
        ("open_website", {"url_or_search": "cats", "browser": "Google Chrome"})
    ]
    assert said == ["Searching Google for cats in Google Chrome."]
