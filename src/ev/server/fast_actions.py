"""Fast-path direct actions on macOS: AppleScript, direct URLs, and file creation.

Used by Pilot mode (and ev_brain when Pilot is active) before falling back to
the screenshot/AX click loop. Returns a spoken reply string if handled, or None
to let the normal Pilot loop run.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

logger = logging.getLogger(__name__)

# Minimal module metadata so ev_brain._approved() can execute confirmed drafts.
TOOLS: list[dict[str, Any]] = []
NAMES: set[str] = set()

_SEARCH_URLS = {
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "google": "https://www.google.com/search?q={q}",
    "amazon": "https://www.amazon.com/s?k={q}",
    "wikipedia": "https://en.wikipedia.org/wiki/Special:Search?search={q}",
    "github": "https://github.com/search?q={q}",
}
_SITE_NAMES = r"(?:youtube|google|amazon|wikipedia|github)"

_NEW_TAB_RE = re.compile(
    r"^(?:please\s+)?(?:open\s+(?:a\s+)?)?new\s+tab(?:\s+(?:in|on)\s+(?:(?:the|my)\s+)?(google\s+chrome|chrome|safari))?[.!?]*$",
    re.I,
)
_NEW_TAB_AND_SEARCH_RE = re.compile(
    r"^(?:please\s+)?(?:open\s+(?:a\s+)?)?new\s+tab(?:\s+(?:in|on)\s+(?:(?:the|my)\s+)?(google\s+chrome|chrome|safari))?\s*(?:,|\band\s+then\b|\band\b)\s*(.+?)[.!?]*$",
    re.I,
)
_SEARCH_ON_SITE_RE = re.compile(
    rf"^(?:please\s+)?(?:search|find|look\s+up)(?:\s+for)?\s+(.+?)\s+on\s+({_SITE_NAMES})(?:\s+(?:in|on|using|with)\s+(?:(?:the|my)\s+)?(google\s+chrome|chrome|safari))?[.!?]*$",
    re.I,
)
_SEARCH_SITE_FOR_RE = re.compile(
    rf"^(?:please\s+)?(?:search|find)\s+({_SITE_NAMES})\s+for\s+(.+?)(?:\s+(?:in|on|using|with)\s+(?:(?:the|my)\s+)?(google\s+chrome|chrome|safari))?[.!?]*$",
    re.I,
)
_PLAY_FIRST_VIDEO_RE = re.compile(
    r"^(?:please\s+)?(?:play|open|click)\s+(?:the\s+)?first\s+video(?:\s+(?:on|in)\s+(?:youtube|chrome|google\s+chrome))?[.!?]*$",
    re.I,
)
_VSCODE_FILE_RE = re.compile(
    r"^(?:please\s+)?(?:(?:in|with|using)\s+(?:vs\s*code|visual\s+studio\s+code|code)\s*[,:]?\s+)?"
    r"(?:make|create|write|new)\s+(?:a\s+)?(?:new\s+)?(?:file\s+)?(?:called\s+|named\s+)?"
    r"([A-Za-z0-9._-]+\.[A-Za-z0-9]{1,10})\s+"
    r"(?:that|to|which|and\s+write|with(?:\s+code)?|containing)\s+(.+?)[.!?]*$",
    re.I,
)
_VSCODE_CONTEXT_RE = re.compile(
    r"\b(?:vs\s*code|visual\s+studio\s+code|code)\b", re.I
)
_NOTE_RE = re.compile(
    r"^(?:please\s+)?(?:create|make|add|write|take)\s+(?:a\s+)?(?:new\s+)?note"
    r"(?:\s+(?:called|titled|named)\s+(.+?))?(?:\s*(?::|saying|with|that\s+says|about)\s+(.+))?[.!?]*$",
    re.I,
)
_REMINDER_RE = re.compile(
    r"^(?:please\s+)?(?:remind\s+me\s+to\s+(.+?)|(?:create|make|add|set)\s+(?:a\s+)?(?:new\s+)?reminder(?:\s+(?:to|called|titled|for))?\s+(.+?))[.!?]*$",
    re.I,
)
_CALENDAR_RE = re.compile(
    r"^(?:please\s+)?(?:create|make|add|schedule)\s+(?:a\s+)?(?:new\s+)?(?:calendar\s+)?event"
    r"(?:\s+(?:called|titled|named))?\s+(.+?)(?:\s+(today|tomorrow))?(?:\s+at\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?)?[.!?]*$",
    re.I,
)
_MAIL_DRAFT_RE = re.compile(
    r"^(?:please\s+)?(?:draft|compose|create|write)\s+(?:a\s+|an\s+)?(?:new\s+)?(?:e-?mail|mail)"
    r"(?:\s+to\s+(\S+@\S+|\S+))?"
    r"(?:\s+(?:with\s+)?subject\s+(.+?))?"
    r"(?:\s+(?:saying|body|message|about)\s+(.+))?[.!?]*$",
    re.I,
)

JS_DISABLED_MSG = (
    "Chrome has JavaScript from Apple Events turned off. "
    "Enable View > Developer > Allow JavaScript from Apple Events in Chrome, then try again."
)


def _as_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", "\\n")


def _run_osascript(script: str, timeout: float = 10.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def search_url_for(site: str, query: str) -> str | None:
    """Return the direct search URL for YouTube, Google, Amazon, Wikipedia, or GitHub."""
    tmpl = _SEARCH_URLS.get(site.lower().strip())
    if not tmpl:
        return None
    return tmpl.format(q=quote_plus(query.strip()))


def _parse_site_search(text: str) -> tuple[str, str, str | None] | None:
    """Return (site, query, browser_or_none) if *text* is a direct site search."""
    from ev.server.pc_control import normalize_browser

    t = text.strip()
    if m := _SEARCH_ON_SITE_RE.match(t):
        query = m.group(1).strip()
        site = m.group(2).lower()
        browser = normalize_browser(m.group(3))
        if query:
            return site, query, browser
    if m := _SEARCH_SITE_FOR_RE.match(t):
        site = m.group(1).lower()
        query = m.group(2).strip()
        browser = normalize_browser(m.group(3))
        if query:
            return site, query, browser
    return None


def open_new_tab(browser: str = "Google Chrome", url: str | None = None) -> str:
    """Create a new tab in Chrome (or Safari) via AppleScript, optionally loading *url*."""
    from ev.server.pc_control import normalize_browser

    app = normalize_browser(browser) or "Google Chrome"
    if app == "Safari":
        if url:
            safe = _as_escape(url)
            script = (
                'tell application "Safari"\n'
                "  activate\n"
                "  if (count of windows) = 0 then\n"
                f'    make new document with properties {{URL:"{safe}"}}\n'
                "  else\n"
                f'    tell front window to set current tab to (make new tab with properties {{URL:"{safe}"}})\n'
                "  end if\n"
                "end tell"
            )
        else:
            script = (
                'tell application "Safari"\n'
                "  activate\n"
                "  if (count of windows) = 0 then\n"
                "    make new document\n"
                "  else\n"
                "    tell front window to set current tab to (make new tab)\n"
                "  end if\n"
                "end tell"
            )
    else:
        if url:
            safe = _as_escape(url)
            script = (
                'tell application "Google Chrome"\n'
                "  activate\n"
                "  if (count of windows) = 0 then make new window\n"
                f'  make new tab at end of tabs of front window with properties {{URL:"{safe}"}}\n'
                "end tell"
            )
        else:
            script = (
                'tell application "Google Chrome"\n'
                "  activate\n"
                "  if (count of windows) = 0 then make new window\n"
                "  make new tab at end of tabs of front window\n"
                "end tell"
            )
    r = _run_osascript(script)
    if r.returncode != 0:
        err = (r.stderr or r.stdout).strip()
        return f"Couldn't open a new tab in {app}: {err}"
    return f"Opened a new tab in {app}."


def play_first_youtube_video() -> str:
    """Click the first YouTube video result in Chrome via AppleScript JS execution."""
    # Give YouTube results a brief moment to finish loading if Chrome is busy.
    load_script = (
        'tell application "Google Chrome"\n'
        "  if (count of windows) = 0 then return \"NO_WINDOW\"\n"
        "  return (loading of active tab of front window as text) & \"|\" & (URL of active tab of front window as text)\n"
        "end tell"
    )
    for _ in range(8):
        lr = _run_osascript(load_script)
        out = (lr.stdout or "").strip()
        if out == "NO_WINDOW":
            return "Chrome has no open window."
        if out.startswith("false|"):
            break
        time.sleep(0.3)

    js = (
        "(function(){"
        "var a=document.querySelector('ytd-video-renderer a#video-title, ytd-video-renderer a#thumbnail, a#video-title');"
        "if(!a) return 'NOT_FOUND';"
        "var href=a.href||'';"
        "a.click();"
        "return href||'CLICKED';"
        "})()"
    )
    safe_js = _as_escape(js)
    script = (
        'tell application "Google Chrome"\n'
        "  activate\n"
        f'  execute active tab of front window javascript "{safe_js}"\n'
        "end tell"
    )
    r = _run_osascript(script)
    if r.returncode != 0:
        err = (r.stderr or r.stdout).strip()
        if (
            "JavaScript" in err
            or "Apple Events" in err
            or "AppleScript is turned off" in err
            or "(-1728)" not in err
            and "12" in err
        ):
            return JS_DISABLED_MSG
        return f"Couldn't play the first video in Chrome: {err}"
    result = (r.stdout or "").strip()
    if result == "NOT_FOUND":
        return "I couldn't find a video link on the current YouTube page in Chrome."
    return "Playing the first YouTube video in Chrome."


def _vscode_open_folder() -> Path | None:
    """Best-effort detection of the folder open in VS Code from its window title."""
    try:
        from ev.server.desktop_control_mac import list_windows

        wins = list_windows(include_ax_titles=True)
    except Exception:
        return None
    for w in wins:
        if (
            "visual studio code" not in w.app_name.lower()
            and w.app_name.lower() != "code"
            and "vscode" not in w.bundle_id.lower()
        ):
            continue
        # Typical titles: "file.py — myfolder — Visual Studio Code" or "myfolder — Visual Studio Code"
        parts = [p.strip() for p in re.split(r"\s[—–-]\s", w.title) if p.strip()]
        parts = [
            p for p in parts if "visual studio code" not in p.lower() and p.lower() != "code"
        ]
        if not parts:
            continue
        folder_name = parts[-1]
        home = Path.home()
        for root in (
            home,
            home / "Desktop",
            home / "Documents",
            home / "Projects",
            home / "Developer",
            home / "code",
            Path.cwd(),
        ):
            cand = root / folder_name
            if cand.is_dir():
                return cand
    return None


def _strip_fences(text: str) -> str:
    cleaned = text.strip()
    m = re.match(r"^```[A-Za-z0-9_+-]*\n(.*?)```$", cleaned, re.S)
    if m:
        return m.group(1).rstrip() + "\n"
    return cleaned + ("\n" if cleaned and not cleaned.endswith("\n") else "")


def _generate_code(filename: str, instruction: str) -> str:
    """Generate file contents with the brain model (no markdown fences)."""
    import httpx

    from ev.server import ev_brain as b

    url, headers, model = b._endpoint(b.BRAIN_MODEL)
    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    f"Write only the complete raw code for the file '{filename}'. "
                    "Do not include markdown code fences, explanations, or commentary."
                ),
            },
            {"role": "user", "content": instruction},
        ],
        "max_tokens": 800,
        "temperature": 0.1,
        "stream": False,
    }
    if not headers:
        body["reasoning_effort"] = "none"
    r = httpx.post(url, json=body, headers=headers, timeout=30)
    r.raise_for_status()
    data = r.json()
    content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return _strip_fences(content)


def _open_in_vscode(path: Path) -> None:
    cli = shutil.which("code")
    if cli:
        subprocess.run([cli, str(path)], check=False)
        return
    subprocess.run(["open", "-a", "Visual Studio Code", str(path)], check=False)


def _write_vscode_file(path: Path, content: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    _open_in_vscode(path)
    if not path.exists():
        return f"I tried to create {path}, but it wasn't found on disk."
    return f"Created {path} and opened it in VS Code."


def handle_vscode_file(conv: str, filename: str, spec: str) -> str:
    """Generate code, ask before overwriting if the file exists, write, and open in VS Code."""
    from ev.server import ev_brain

    safe_name = Path(filename).name
    if not safe_name or safe_name in (".", "..") or "/" in filename or "\\" in filename:
        return "That doesn't look like a valid filename."
    folder = _vscode_open_folder() or (Path.home() / "EV-files")
    target = folder / safe_name

    # Generate code (fall back gracefully if LLM is unreachable and spec looks like code)
    try:
        code = _generate_code(safe_name, spec)
    except Exception as exc:
        logger.warning("Code generation failed for %s: %s", safe_name, exc)
        if re.search(r"print\(|def |class |import |console\.log|function |#include", spec):
            code = _strip_fences(spec)
        else:
            return f"I couldn't generate the code for {safe_name}: {exc}"

    if target.exists():
        ev_brain._DRAFTS[conv] = {
            "kind": "pc",
            "mod": "ev.server.fast_actions",
            "action": "write_vscode_file",
            "args": {"path": str(target), "content": code},
            "say": f"{target} already exists. Say yes to overwrite it, or cancel.",
            "ts": time.time(),
        }
        return ev_brain._DRAFTS[conv]["say"]

    return _write_vscode_file(target, code)


def _create_note(title: str, body: str) -> str:
    content = f"{title}\n\n{body}".strip() if title and body else (body or title)
    html_body = content.replace("\n", "<br>")
    safe_body = _as_escape(html_body)
    script = (
        'tell application "Notes"\n'
        "  activate\n"
        f'  make new note with properties {{body:"{safe_body}"}}\n'
        "end tell"
    )
    r = _run_osascript(script)
    if r.returncode != 0:
        return f"Couldn't create the note: {(r.stderr or r.stdout).strip()}"
    return f"Created note {title or body[:40]} in Notes."


def _create_reminder(text: str) -> str:
    safe = _as_escape(text.strip())
    script = (
        'tell application "Reminders"\n'
        "  activate\n"
        f'  make new reminder with properties {{name:"{safe}"}}\n'
        "end tell"
    )
    r = _run_osascript(script)
    if r.returncode != 0:
        return f"Couldn't create the reminder: {(r.stderr or r.stdout).strip()}"
    return f"Added reminder: {text.strip()}."


def _create_calendar_event(title: str, day_word: str = "", hour_s: str = "", min_s: str = "", ampm: str = "") -> str:
    now = datetime.now()
    target = now + timedelta(days=1 if (day_word or "").lower() == "tomorrow" else 0)
    if hour_s:
        hour = int(hour_s)
        minute = int(min_s or 0)
        if ampm and ampm.lower() == "pm" and hour < 12:
            hour += 12
        elif ampm and ampm.lower() == "am" and hour == 12:
            hour = 0
        start_dt = target.replace(hour=hour, minute=minute, second=0, microsecond=0)
    else:
        start_dt = (target + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    end_dt = start_dt + timedelta(hours=1)
    safe_title = _as_escape(title.strip())
    start_str = start_dt.strftime("%B %d, %Y %I:%M:%S %p")
    end_str = end_dt.strftime("%B %d, %Y %I:%M:%S %p")
    script = (
        'tell application "Calendar"\n'
        "  activate\n"
        "  set cal to first calendar whose writable is true\n"
        f'  set sDate to date "{start_str}"\n'
        f'  set eDate to date "{end_str}"\n'
        f'  make new event at end of events of cal with properties {{summary:"{safe_title}", start date:sDate, end date:eDate}}\n'
        "end tell"
    )
    r = _run_osascript(script)
    if r.returncode != 0:
        return f"Couldn't create the calendar event: {(r.stderr or r.stdout).strip()}"
    return f"Created calendar event '{title.strip()}' for {start_dt.strftime('%b %d at %I:%M %p')}."


def _create_mail_draft(to_addr: str, subject: str, body: str) -> str:
    props = [f'subject:"{_as_escape(subject or "")}"', f'content:"{_as_escape(body or "")}"', "visible:true"]
    to_block = ""
    if to_addr and "@" in to_addr:
        to_block = f'  make new to recipient at end of to recipients of msg with properties {{address:"{_as_escape(to_addr)}"}}\n'
    script = (
        'tell application "Mail"\n'
        "  activate\n"
        f'  set msg to make new outgoing message with properties {{{", ".join(props)}}}\n'
        f"{to_block}"
        "end tell"
    )
    r = _run_osascript(script)
    if r.returncode != 0:
        return f"Couldn't create the Mail draft: {(r.stderr or r.stdout).strip()}"
    return "Opened a Mail draft for you to review."


def execute(action: str, args: dict[str, Any]) -> str:
    """Execute a user-approved fast action (e.g. overwriting an existing file)."""
    if action == "write_vscode_file":
        return _write_vscode_file(Path(args["path"]), args["content"])
    return f"Unknown fast action {action}"


def try_handle(conv: str, said: str) -> str | None:
    """Attempt a direct macOS fast-path action without the Pilot click loop.

    Returns a reply string when matched and handled, or None to fall through.
    """
    if sys.platform != "darwin":
        return None
    from ev.server.pc_control import _open_in_browser, normalize_browser

    text = (said or "").strip()
    if not text:
        return None

    # Compound: "open a new tab in Chrome and search lofi music on YouTube"
    if m := _NEW_TAB_AND_SEARCH_RE.match(text):
        browser = normalize_browser(m.group(1)) or "Google Chrome"
        rest = m.group(2).strip()
        if parsed := _parse_site_search(rest):
            site, query, site_browser = parsed
            target_browser = site_browser or browser
            url = search_url_for(site, query)
            if url:
                res = open_new_tab(target_browser, url=url)
                if res.startswith("Couldn't"):
                    return res
                return f"Opened a new tab in {target_browser} and searched {site.title()} for {query}."
        return None

    # Single: "new tab in Chrome" / "open a new tab in Safari"
    if m := _NEW_TAB_RE.match(text):
        browser = normalize_browser(m.group(1)) or "Google Chrome"
        return open_new_tab(browser)

    # Direct site search: "search X on YouTube/Google/Amazon/Wikipedia/GitHub"
    if parsed := _parse_site_search(text):
        site, query, browser = parsed
        url = search_url_for(site, query)
        if url:
            _open_in_browser(url, browser)
            where = f" in {browser}" if browser else ""
            return f"Searching {site.title()} for {query}{where}."

    # "play the first video" via AppleScript JS in Chrome
    if _PLAY_FIRST_VIDEO_RE.match(text):
        return play_first_youtube_video()

    # VS Code file creation: "in VS Code make hello.py that prints hello world"
    if m := _VSCODE_FILE_RE.match(text):
        filename, spec = m.group(1), m.group(2).strip()
        # Require either VS Code mention or a clear file extension + code intent
        if _VSCODE_CONTEXT_RE.search(text) or re.match(r"^[A-Za-z0-9._-]+\.(py|js|ts|tsx|jsx|html|css|json|md|sh|rs|go|java|c|cpp|txt)$", filename, re.I):
            return handle_vscode_file(conv, filename, spec)

    # Notes via AppleScript
    if m := _NOTE_RE.match(text):
        title = (m.group(1) or "").strip()
        body = (m.group(2) or "").strip()
        if title or body:
            return _create_note(title, body)

    # Reminders via AppleScript
    if m := _REMINDER_RE.match(text):
        rem_text = (m.group(1) or m.group(2) or "").strip()
        if rem_text:
            return _create_reminder(rem_text)

    # Calendar event via AppleScript
    if m := _CALENDAR_RE.match(text):
        return _create_calendar_event(
            m.group(1),
            m.group(2) or "",
            m.group(3) or "",
            m.group(4) or "",
            m.group(5) or "",
        )

    # Mail draft via AppleScript
    if m := _MAIL_DRAFT_RE.match(text):
        return _create_mail_draft(
            (m.group(1) or "").strip(),
            (m.group(2) or "").strip(),
            (m.group(3) or "").strip(),
        )

    return None
