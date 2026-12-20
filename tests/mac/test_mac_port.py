"""macOS-specific unit tests for EV (Phase 7).

Skipped automatically when not running on macOS (darwin).
"""

from __future__ import annotations

import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")


def test_mac_keycodes() -> None:
    from ev.server import desktop_control_mac as mac

    assert mac._KEYCODES["enter"] == 36
    assert mac._KEYCODES["return"] == 36
    assert mac._KEYCODES["tab"] == 48
    assert mac._KEYCODES["esc"] == 53
    assert mac._KEYCODES["space"] == 49
    assert mac._KEYCODES["backspace"] == 51
    assert mac._KEYCODES["delete"] == 117
    assert mac._KEYCODES["left"] == 123
    assert mac._KEYCODES["right"] == 124
    assert mac._KEYCODES["down"] == 125
    assert mac._KEYCODES["up"] == 126
    for i in range(1, 13):
        assert f"f{i}" in mac._KEYCODES
    for ch in "abcdefghijklmnopqrstuvwxyz0123456789":
        assert ch in mac._KEYCODES


@pytest.mark.parametrize(
    ("win_combo", "expected"),
    [
        ("ctrl+c", ["cmd", "c"]),
        ("ctrl+v", ["cmd", "v"]),
        ("ctrl+a", ["cmd", "a"]),
        ("ctrl+z", ["cmd", "z"]),
        ("ctrl+s", ["cmd", "s"]),
        ("ctrl+f", ["cmd", "f"]),
        ("ctrl+t", ["cmd", "t"]),
        ("ctrl+w", ["cmd", "w"]),
        ("ctrl+l", ["cmd", "l"]),
        ("alt+f4", ["cmd", "q"]),
        ("alt+tab", ["cmd", "tab"]),
        ("win", ["cmd", "space"]),
        ("option+esc", ["alt", "esc"]),
        ("command+shift+delete", ["cmd", "shift", "delete"]),
    ],
)
def test_windows_to_mac_combo_translation(win_combo: str, expected: list[str]) -> None:
    from ev.server import desktop_control_mac as mac

    assert mac._translate_combo(win_combo) == expected


@pytest.mark.parametrize(
    "phrase",
    [
        "hey ev",
        "Hey EV, what time is it?",
        "hey evie",
        "Hey Evie open Calculator",
        "hey eve",
        "hey e v",
        "a ev",
    ],
)
def test_wake_phrase_accepts(phrase: str) -> None:
    from ev import ev_desktop

    assert ev_desktop._WAKE_ANY.search(phrase), f"Expected wake match for {phrase!r}"


@pytest.mark.parametrize(
    "phrase",
    [
        "ev",
        "tv",
        "turn on the tv",
        "every",
        "every morning",
        "heavy",
        "heavy rain today",
        "never mind",
        "evening",
    ],
)
def test_wake_phrase_rejects(phrase: str) -> None:
    from ev import ev_desktop

    assert not ev_desktop._WAKE_ANY.search(phrase), f"Did not expect wake match for {phrase!r}"


@pytest.mark.parametrize(
    ("screen_h", "y_top", "box_h", "expected_cocoa_y"),
    [
        (900.0, 0.0, 240.0, 660.0),
        (900.0, 660.0, 240.0, 0.0),
        (1080.0, 10.0, 44.0, 1026.0),
        (1440.0, 300.0, 122.0, 1018.0),
    ],
)
def test_cocoa_quartz_coordinate_flip(
    screen_h: float, y_top: float, box_h: float, expected_cocoa_y: float
) -> None:
    y_cocoa = screen_h - y_top - box_h
    assert y_cocoa == expected_cocoa_y
    # Round-trip back to Quartz top-left origin
    assert screen_h - y_cocoa - box_h == y_top


@pytest.mark.parametrize(
    "combo",
    [
        "cmd+q",
        "command+q",
        "cmd+w",
        "cmd+shift+w",
        "cmd+delete",
        "cmd+backspace",
        "cmd+shift+delete",
        "cmd+option+esc",
        "cmd+alt+esc",
        "alt+f4",
        "f4+alt",
        "ctrl+w",
        "shift+del",
    ],
)
def test_risky_mac_combos_require_confirmation(combo: str) -> None:
    from ev.server import desktop_control as dc

    assert dc._risky_combo(combo), f"Expected risky combo: {combo}"


@pytest.mark.parametrize("combo", ["cmd+n", "cmd+c", "cmd+v", "enter", "f12", "cmd+tab"])
def test_safe_mac_combos_allowed(combo: str) -> None:
    from ev.server import desktop_control as dc

    assert not dc._risky_combo(combo), f"Expected safe combo: {combo}"


def test_permissions_mac_checks_are_prompt_free_structure() -> None:
    from ev import permissions_mac

    assert permissions_mac.host_app_name()
    assert "Privacy_Microphone" in permissions_mac.PANES["microphone"]
    assert "Privacy_Accessibility" in permissions_mac.PANES["accessibility"]
    assert "Privacy_ScreenCapture" in permissions_mac.PANES["screen_recording"]
    assert "Privacy_Automation" in permissions_mac.PANES["automation"]
