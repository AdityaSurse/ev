"""EV desktop app: a tray icon that keeps EV running in the background
and always listening for "EV".

Run:  .venv\\Scripts\\pythonw.exe -m ev.ev_desktop
(the tray menu can also make it start with Windows).

Privacy by design:
- Microphone audio never leaves this PC. The wake word (openWakeWord) and
  speech-to-text (faster-whisper) both run locally. Only the sentence you say
  after "EV" is sent, as text, to the EV server on 127.0.0.1.
- After a reply EV listens for a follow-up for a few seconds only, so
  nearby conversation isn't transcribed and sent to the cloud.
- "Private voice" in the tray speaks with the offline Windows voice, so reply
  text isn't sent to Microsoft's online neural voice either.
- The mic pauses while the HUD page is listening (no double answers), and
  "Listening" in the tray turns it off completely.
"""

from __future__ import annotations

import collections
import ctypes
import json
import logging
import os
import platform
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

import httpx
import numpy as np

from ev import voice_id
from ev.core.config import env as ev_env
from ev.core.paths import get_config_dir

ROOT = Path(__file__).resolve().parents[2]
HOME_DIR = get_config_dir()
KEYS = HOME_DIR / "cloud-keys.env"
SETTINGS = HOME_DIR / "desktop.json"
API = "http://127.0.0.1:8000"
HUD_PORT = 5173  # ensure_services moves API/HUD to free ports if other apps hold these
HUD = "http://localhost:5173/ev"  # vite binds IPv6 localhost; 127.0.0.1 gives a network error
SR = 16000
CHUNK = 1280  # 80 ms, openWakeWord's frame size
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

log = logging.getLogger("ev.desktop")

# Common speech-to-text spellings of "Hey EV". Bare "ev" and "tv" are excluded.
WAKE_PHRASES = [
    "hey ev",
    "hey evie",
    "hey eve",
    "hey e v",
    "a ev",
]
_WAKE_PATTERN = "|".join(re.escape(p) for p in WAKE_PHRASES)
_WAKE_PREFIX = re.compile(r"^\W*(?:" + _WAKE_PATTERN + r")\b\W*", re.I)
_WAKE_ANY = re.compile(r"\b(?:" + _WAKE_PATTERN + r")\b", re.I)

_DEFAULTS = {
    "listening": True,
    "private_voice": False,
    "mic": "",
    "voice": "",  # "" = EV voice
    "wake_threshold": float(ev_env("WAKE_THRESHOLD", "0.5")),
    "follow_up_s": 8,
    "pause_s": 1.1,
}
_HALLUCINATION = re.compile(
    r"^\W*(thank you|thanks for watching|you|bye|\.+|okay)\W*$", re.I
)
_STOP = re.compile(
    r"^\W*(stop|wait|enough|quiet|shut up|cancel|ruko|bas|chup)\b\W*$", re.I
)
_STT_HINTS = (
    "Hey EV, EV, pilot mode, Chrome, Safari, YouTube, VS Code, Anki, Notes, "
    "Calculator, Finder, Spotify, WhatsApp, Telegram, Gmail, calendar, reminder, weather."
)


def _default_stt_model() -> str:
    """Default to small.en on Apple Silicon, base.en elsewhere."""
    if sys.platform == "darwin" and platform.machine().lower() in ("arm64", "aarch64"):
        return "small.en"
    return "base.en"


def _stt_language() -> str:
    """Configured Whisper language (EV_STT_LANGUAGE, default 'en')."""
    return ev_env("STT_LANGUAGE", "en").strip() or "en"
_VIRTUAL = re.compile(
    r"virtual|oculus|vad|stereo mix|sound mapper|hands-free|cable|voicemeeter|aggregate|multi-output|blackhole",
    re.I,
)


# -- settings / environment --------------------------------------------------------


def load_settings() -> dict:
    try:
        s = {**_DEFAULTS, **json.loads(SETTINGS.read_text(encoding="utf-8"))}
        if s["voice"] == "en-GB-RyanNeural":  # the old EV voice -> EV's
            s["voice"] = ""
        return s
    except (OSError, ValueError):
        return dict(_DEFAULTS)


def save_settings(s: dict) -> None:
    SETTINGS.write_text(json.dumps(s, indent=1), encoding="utf-8")


def load_env() -> None:
    """Same environment as 'Start EV.cmd' (keys stay in memory, never logged)."""
    for k, v in {
        "OMNIROUTE_SERVER_HOST": "127.0.0.1",
        "EV_NUM_CTX": "8192",
        "EV_NUM_GPU": "999",
        "UV_NO_SYNC": "1",
    }.items():
        os.environ.setdefault(k, v)
    os.environ["PATH"] += os.pathsep + r"C:\Program Files\eSpeak NG"
    try:
        for line in KEYS.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if v.strip():
                    os.environ[k.strip()] = v.strip()
    except OSError:
        log.warning("No key file at %s", KEYS)


def _port_open(port: int) -> bool:
    # "localhost" resolves to both ::1 and 127.0.0.1, so this sees a server
    # bound to either family. Vite (the HUD) binds IPv6 localhost only, so a
    # 127.0.0.1-only check would wrongly report it down and open a dead URL.
    try:
        socket.create_connection(("localhost", port), 0.5).close()
        return True
    except OSError:
        return False


_CHILDREN: list[subprocess.Popen] = []


def _is_ev(port: int) -> bool:
    try:
        return (
            "available"
            in httpx.get(f"http://127.0.0.1:{port}/v1/speech/health", timeout=2).json()
        )
    except (httpx.HTTPError, ValueError, TypeError):
        return False


def _is_hud(port: int) -> bool:
    try:
        return (
            "<title>EV</title>"
            in httpx.get(f"http://localhost:{port}/", timeout=2).text
        )
    except httpx.HTTPError:
        return False


def _pick_port(first: int, ours, env: str) -> int:
    """`first`, unless another app already holds it: then the next free port. `env` pins it."""
    if os.environ.get(env, "").isdigit():
        return int(os.environ[env])
    for port in range(first, first + 10):
        if not _port_open(port) or ours(port):
            return port
    return first


def _api_port() -> int:
    return _pick_port(8000, _is_ev, "EV_API_PORT")


def _uses_local_omniroute() -> bool:
    """False when OMNIROUTE_URL points elsewhere or EV_PROVIDER skips OmniRoute."""
    if ev_env("PROVIDER"):
        return False
    url = urlparse(os.environ.get("OMNIROUTE_URL", "http://127.0.0.1:20128"))
    return url.hostname in ("127.0.0.1", "localhost", "::1") and url.port == 20128


def _popen_kwargs() -> dict:
    return {"creationflags": NOWIN} if sys.platform == "win32" else {}


def _venv_python() -> Path:
    if sys.platform == "win32":
        return ROOT / ".venv" / "Scripts" / "python.exe"
    return ROOT / ".venv" / "bin" / "python"


def _venv_ev() -> Path:
    if sys.platform == "win32":
        return ROOT / ".venv" / "Scripts" / "ev.exe"
    return ROOT / ".venv" / "bin" / "ev"


def ensure_services() -> None:
    """Start OmniRoute and the EV server (hidden) unless already running."""
    global API, HUD, HUD_PORT
    out = open(HOME_DIR / "desktop-services.log", "ab")  # noqa: SIM115 -- lives as long as the children
    if _uses_local_omniroute() and not _port_open(20128):
        if sys.platform == "win32":
            omni = Path(os.environ.get("APPDATA", "")) / "npm" / "omniroute.cmd"
            omni_cmd = [str(omni), "--no-open"] if omni.exists() else None
        else:
            found = shutil.which("omniroute")
            omni_cmd = [found, "--no-open"] if found else None
        if omni_cmd:
            log.info("Starting OmniRoute")
            _CHILDREN.append(
                subprocess.Popen(
                    omni_cmd,  # nosemgrep
                    cwd=Path.home(),
                    stdout=out,
                    stderr=out,
                    **_popen_kwargs(),
                )
            )
    port = _api_port()
    API = f"http://127.0.0.1:{port}"
    HUD_PORT = _pick_port(5173, _is_hud, "EV_HUD_PORT")
    HUD = f"http://localhost:{HUD_PORT}/ev"
    if (port, HUD_PORT) != (8000, 5173):
        log.info(
            "Default ports are used by another app; EV uses API %d, HUD %d",
            port,
            HUD_PORT,
        )
    if not _port_open(port):
        log.info("Starting EV server")
        _CHILDREN.append(
            subprocess.Popen(
                [str(_venv_python()), "-m", "ev.cli", "serve", "--port", str(port)],
                cwd=ROOT,
                stdout=out,
                stderr=out,
                **_popen_kwargs(),
            )
        )
    if not _is_hud(HUD_PORT):
        ev_bin = _venv_ev()
        hud_cmd = (
            [str(ev_bin)] if ev_bin.exists() else [str(_venv_python()), "-m", "ev.cli"]
        )
        log.info("Starting EV HUD")
        _CHILDREN.append(
            subprocess.Popen(
                [
                    *hud_cmd,
                    "gui",
                    "--no-browser",
                    "--no-server",
                    "--api-port",
                    str(port),
                    "--frontend-port",
                    str(HUD_PORT),
                ],
                cwd=ROOT,
                stdout=out,
                stderr=out,
                **_popen_kwargs(),
            )
        )
    for _ in range(180):
        if (not _uses_local_omniroute() or _port_open(20128)) and _port_open(port):
            return
        time.sleep(1)
    log.warning("Services did not come up in time")


def stop_server() -> None:
    """Stop EV's own server on its port (to load new code), whoever started it."""
    import psutil

    port = int(API.rsplit(":", 1)[1])
    for c in psutil.net_connections("tcp"):
        if c.laddr and c.laddr.port == port and c.status == "LISTEN" and c.pid:
            try:
                proc = psutil.Process(c.pid)
                if "ev.cli" in " ".join(proc.cmdline()):  # never another app's
                    for parent in proc.parents():  # the venv launcher above it
                        if "ev.cli" in " ".join(parent.cmdline()):
                            parent.terminate()
                    for child in proc.children(recursive=True):  # e.g. a self-dev agent
                        child.terminate()
                    proc.terminate()
            except psutil.Error:
                pass


def stop_services() -> None:
    import psutil

    for p in _CHILDREN:
        try:
            for c in psutil.Process(p.pid).children(recursive=True):
                c.terminate()
            p.terminate()
        except psutil.Error:
            pass


LAUNCH_AGENT_LABEL = "com.adityasurse.ev"
LAUNCH_AGENT_PLIST = (
    Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"
)
LAUNCH_WRAPPER = Path.home() / ".local" / "share" / "ev" / "launch_ev.sh"


def _write_launch_wrapper() -> Path:
    """Wrapper stored on the internal disk so launchd can wait up to 60s for the external drive."""
    logs_dir = HOME_DIR / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    LAUNCH_WRAPPER.parent.mkdir(parents=True, exist_ok=True)
    script = f"""#!/bin/zsh
# Wait up to 60 s for the external disk containing EV to mount; exit quietly if absent.
REPO="{ROOT}"
PY="{_venv_python()}"
for _i in $(seq 1 60); do
  if [ -d "$REPO" ] && [ -x "$PY" ]; then
    break
  fi
  sleep 1
done
if [ ! -d "$REPO" ] || [ ! -x "$PY" ]; then
  exit 0
fi
[ -f "$HOME/.zshrc" ] && source "$HOME/.zshrc" >/dev/null 2>&1 || true
cd "$REPO" || exit 0
exec "$PY" -m ev.ev_desktop
"""
    LAUNCH_WRAPPER.write_text(script, encoding="utf-8")
    LAUNCH_WRAPPER.chmod(0o755)
    return LAUNCH_WRAPPER


def set_autostart(on: bool) -> None:
    if sys.platform == "darwin":
        import plistlib

        if on:
            wrapper = _write_launch_wrapper()
            logs_dir = HOME_DIR / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            LAUNCH_AGENT_PLIST.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "Label": LAUNCH_AGENT_LABEL,
                "ProgramArguments": ["/bin/zsh", str(wrapper)],
                "RunAtLoad": True,
                "KeepAlive": False,
                "StandardOutPath": str(logs_dir / "ev-launchd.out.log"),
                "StandardErrorPath": str(logs_dir / "ev-launchd.err.log"),
            }
            LAUNCH_AGENT_PLIST.write_bytes(plistlib.dumps(data))
            subprocess.run(
                ["launchctl", "load", "-w", str(LAUNCH_AGENT_PLIST)],
                capture_output=True,
                check=False,
            )
        else:
            if LAUNCH_AGENT_PLIST.exists():
                subprocess.run(
                    ["launchctl", "unload", "-w", str(LAUNCH_AGENT_PLIST)],
                    capture_output=True,
                    check=False,
                )
                LAUNCH_AGENT_PLIST.unlink(missing_ok=True)
        return
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            exe = ROOT / ".venv" / "Scripts" / "pythonw.exe"
            winreg.SetValueEx(
                k, "EV", 0, winreg.REG_SZ, f'"{exe}" -m ev.ev_desktop'
            )
        else:
            try:
                winreg.DeleteValue(k, "EV")
            except FileNotFoundError:
                pass


def autostart_on() -> bool:
    if sys.platform == "darwin":
        return LAUNCH_AGENT_PLIST.exists()
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, "EV")
            return True
    except OSError:
        return False


# -- presence ------------------------------------------------------------------------------


def report_state(state: str) -> None:
    """Tell the API our voice state, so the humanoid look in the EV window follows it."""

    def post():
        try:
            httpx.post(f"{API}/v1/ev/presence", json={"state": state}, timeout=2)
        except Exception:
            pass

    threading.Thread(target=post, daemon=True).start()


# -- voice out ------------------------------------------------------------------------

# PortAudio is reset after a mic error; playback must not run while that happens.
AUDIO_LOCK = threading.Lock()


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", text.lower()) if len(w) > 2]


def is_echo(heard: str, said: list[str]) -> bool:
    """Most of what was heard is words EV just spoke."""
    words, spoken = _words(heard), set(_words(" ".join(said)))
    return len(words) >= 2 and sum(w in spoken for w in words) >= 0.7 * len(words)


def is_barge_in(heard: str, said: list[str]) -> bool:
    """The user talking over EV: 3+ real words, under 30% of them its own. Whisper
    invents words from short noise ("I'm sorry, I'm sorry"), so two isn't enough."""
    words, spoken = _words(heard), set(_words(" ".join(said)))
    return len(words) >= 3 and sum(w in spoken for w in words) < 0.3 * len(words)


class Mouth:
    """Speaks sentences in order on its own thread; stop() cuts it off at once."""

    def __init__(self, settings: dict):
        self.s = settings
        self.q: queue.Queue[tuple[int, str]] = queue.Queue()
        # Sentences are synthesized one ahead of playback, so there's no gap between them.
        self.ready: queue.Queue[tuple[int, str, object]] = queue.Queue()
        self.gen = 0
        self.busy = False
        self.last_spoke = 0.0
        self.said: collections.deque = collections.deque(maxlen=8)  # (time, sentence)
        self._sapi = None
        self._say_proc: subprocess.Popen | None = None
        from ev import ev_voice

        ev_voice.warm()  # so the first reply isn't held up by scipy's import
        threading.Thread(target=self._synth, daemon=True, name="ev-voice").start()
        threading.Thread(target=self._loop, daemon=True, name="ev-mouth").start()

    def say(self, text: str) -> None:
        if re.search(r"[a-z0-9]", text, re.I):
            self.q.put((self.gen, text))

    def stop(self) -> None:
        import sounddevice as sd

        self.gen += 1
        sd.stop()
        if self._say_proc is not None:
            try:
                self._say_proc.terminate()
            except Exception:
                pass
            self._say_proc = None
        if self._sapi is not None:
            try:
                self._sapi.Speak("", 3)  # SVSFlagsAsync | SVSFPurgeBeforeSpeak
            except Exception:
                pass

    def echo(self, heard: str) -> bool:
        """True when the mic only caught EV's own recent words (the desktop mic has no echo cancelling)."""
        return is_echo(heard, [t for at, t in self.said if time.time() - at < 20])

    @property
    def speaking(self) -> bool:
        return self.busy or not self.q.empty() or not self.ready.empty()

    def _edge(self, text: str) -> np.ndarray | None:
        from ev import ev_voice

        return ev_voice.synth(text, self.s.get("voice") or None)

    def _local(self, text: str, gen: int) -> None:
        if sys.platform == "darwin":
            voice = ev_env("LOCAL_VOICE", "Daniel").strip() or "Daniel"
            proc = subprocess.Popen(["say", "-v", voice, text])
            self._say_proc = proc
            try:
                while proc.poll() is None:
                    if gen != self.gen:
                        proc.terminate()
                        proc.wait(timeout=2)
                        break
                    time.sleep(0.05)
            finally:
                if self._say_proc is proc:
                    self._say_proc = None
            return
        import comtypes.client

        if self._sapi is None:
            self._sapi = comtypes.client.CreateObject("SAPI.SpVoice")
        self._sapi.Speak(text, 1)  # async
        while gen == self.gen and not self._sapi.WaitUntilDone(100):
            pass

    def _synth(self) -> None:
        while True:
            gen, text = self.q.get()
            if gen != self.gen:
                continue
            audio = None
            if not self.s["private_voice"]:
                try:
                    audio = self._edge(text)
                except Exception as exc:
                    log.warning(
                        "Online voice failed (%s); using the offline voice",
                        type(exc).__name__,
                    )
            self.ready.put((gen, text, audio))

    def _loop(self) -> None:
        import sounddevice as sd

        if sys.platform == "win32":
            import comtypes

            comtypes.CoInitialize()
        while True:
            gen, text, audio = self.ready.get()
            if gen != self.gen:
                continue
            self.busy = True
            self.said.append((time.time(), text))
            try:
                if gen == self.gen:
                    if audio is not None:
                        with AUDIO_LOCK:
                            sd.play(*audio)
                            sd.wait()
                    else:
                        self._local(text, gen)
            except Exception:
                log.warning("Speaking failed", exc_info=True)
            finally:
                self.busy = False
                self.last_spoke = time.time()


# -- brain --------------------------------------------------------------------------------


def _persona(text: str) -> str:
    from ev.engine.openai_compat_engines import OmniRouteEngine

    text = OmniRouteEngine._persona(text)
    creator = ev_env("CREATOR", "").strip()
    if creator:  # swapped in on this PC only, right before speaking
        text = re.sub(
            r"\bcreated by (my|your) creator\b",
            f"created by {creator}",
            text,
            flags=re.I,
        )
    return text


class Brain:
    SYSTEM = (
        "You are EV, the user's personal AI assistant, created by your creator. "
        "Your manner is calm, helpful, slightly witty, and never menacing. "
        "You are speaking out loud: answer in one to three short sentences, no lists or markdown."
    )

    def __init__(self, mouth: Mouth):
        self.mouth = mouth
        self.history: list[dict] = []

    def ask(self, text: str, on_text=None) -> str:
        self.history.append({"role": "user", "content": text})
        messages = [
            {"role": "system", "content": self.SYSTEM},
            {"role": "user", "content": "Who are you, and are you made by NVIDIA?"},
            {
                "role": "assistant",
                "content": "I am EV, an Artificial Intelligence created by your creator.",
            },
            *self.history[-12:],
        ]
        gen = self.mouth.gen
        full = pending = ""
        try:
            with httpx.stream(
                "POST",
                f"{API}/v1/ev/reply/stream",
                timeout=180,
                json={"conversation_id": "desktop", "messages": messages},
            ) as r:
                r.raise_for_status()
                for delta in r.iter_text():
                    if gen != self.mouth.gen:  # interrupted
                        break
                    full += delta
                    pending += delta
                    while m := re.match(r"^([\s\S]*?[.!?…।])(\s+)", pending):
                        self.mouth.say(_persona(m.group(1)))
                        pending = pending[m.end() :]
        except Exception as exc:
            log.warning("Brain request failed: %s", exc)
            full = full or "Sorry, I can't reach my brain right now."
            pending = pending or full
        if gen == self.mouth.gen:
            self.mouth.say(_persona(pending))
        # History goes back to the cloud, so it keeps "my creator" (no name).
        self.history.append({"role": "assistant", "content": full.strip()})
        return full


# -- ears ------------------------------------------------------------------------------------


def _input_devices() -> list[tuple[int, str]]:
    """Input devices for the platform host API (Core Audio on macOS, MME on Windows)."""
    import sounddevice as sd

    apis = sd.query_hostapis()
    if sys.platform == "darwin":
        target = next((i for i, h in enumerate(apis) if "core audio" in h["name"].lower()), None)
    else:
        target = next((i for i, h in enumerate(apis) if h["name"] == "MME"), None)
    return [
        (i, d["name"])
        for i, d in enumerate(sd.query_devices())
        if d["max_input_channels"] > 0 and (target is None or d["hostapi"] == target)
    ]


def pick_mic(wanted: str) -> int | None:
    import sounddevice as sd

    mics = _input_devices()
    if wanted:
        hit = next((i for i, n in mics if wanted.lower() in n.lower()), None)
        if hit is not None:
            return hit
    default = sd.default.device[0]
    if default is not None and default >= 0:
        info = sd.query_devices(default)
        if info["max_input_channels"] > 0 and not _VIRTUAL.search(info["name"]):
            return default
    return next((i for i, n in mics if not _VIRTUAL.search(n)), None)


def list_mics() -> list[str]:
    return [n for _, n in _input_devices() if not _VIRTUAL.search(n)]


# "Learn my voice" opens the voice setup in the window (recording there, never by ear:
# by ear it learned EV's own prompts). The server answers it and "forget my voice".
_LEARN = re.compile(r"\b(learn|train on|record|set up|remember) my voice\b", re.I)


class Ears:
    def __init__(self, app: EvApp):
        self.app = app
        self.restart = threading.Event()

    def _models(self):
        from faster_whisper import WhisperModel

        # No ready-made offline "Hey EV" detector exists, so a tiny Whisper model checks the
        # first moment of every burst of speech (~0.3 s on an idle CPU), then base.en hears the rest.
        wake = WhisperModel("tiny.en", device="cpu", compute_type="int8", cpu_threads=2)
        stt = WhisperModel(
            ev_env("DESKTOP_STT", _default_stt_model()),
            device="cpu",
            compute_type="int8",
        )
        return wake, stt

    @staticmethod
    def burst_text(wake, audio: np.ndarray) -> str:
        segs, _ = wake.transcribe(
            audio,
            language=_stt_language(),
            beam_size=1,
            hotwords="Hey EV",
            without_timestamps=True,
        )
        heard = " ".join(seg.text for seg in segs)
        log.info("Burst: %r", heard.strip()[:80])
        return heard

    def run(self) -> None:
        if sys.platform == "darwin":
            from ev import permissions_mac

            mic_ok, mic_msg = permissions_mac.check_microphone()
            if not mic_ok:
                log.warning(
                    "Microphone permission missing (%s); voice disabled — HUD text box still works.",
                    mic_msg,
                )
                self.app.set_state("paused")
                return
        import sounddevice as sd

        wake, stt = self._models()
        log.info("Ears ready")
        voice_id.ensure_model()  # first start: fetch it now, for the voice setup
        while True:
            self.restart.clear()
            dev = pick_mic(self.app.s["mic"])
            try:
                with sd.InputStream(
                    samplerate=SR,
                    channels=1,
                    dtype="int16",
                    blocksize=CHUNK,
                    device=dev,
                ) as stream:
                    log.info(
                        "Listening on %s",
                        sd.query_devices(dev)["name"]
                        if dev is not None
                        else "default mic",
                    )
                    self._loop(stream, wake, stt)
            except Exception:
                log.warning("Microphone error; retrying in 5 s", exc_info=True)
                self.app.set_state("error")
                time.sleep(5)
                # A dead stream (device reset, sleep, a mic unplugged) leaves PortAudio in a bad
                # state; reopening on top of it can corrupt memory and kill the app. Start it fresh.
                try:
                    with AUDIO_LOCK:
                        sd._terminate()
                        sd._initialize()
                except Exception:
                    log.warning("Audio reset failed", exc_info=True)

    def _loop(self, stream, wake, stt) -> None:
        s = self.app.s
        mouth = self.app.mouth
        noise = 300.0
        # The 0.4 s before the trigger: the soft start of "Hey EV" is under the
        # loudness bar, and Whisper hears nothing without it.
        pre: collections.deque = collections.deque(maxlen=5)
        while not self.restart.is_set():
            chunk = stream.read(CHUNK)[0][:, 0]
            if not s["listening"] or self.app.hud_listening:
                self.app.set_state("paused")
                continue
            level = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
            follow = (
                not mouth.speaking
                and time.time() - mouth.last_spoke < s["follow_up_s"]
                and self.app.conversing
            )
            # While EV talks (and for the room's echo just after) its own voice reaches the
            # mic, so only a much louder voice counts.
            echoing = mouth.speaking or time.time() - mouth.last_spoke < 0.6
            loud = level > max(noise * (6 if echoing else 3), 500)
            if follow and loud:
                self.app.set_state("hearing")
                self._hear(stream, stt, [*pre, chunk], noise, wake_word=False)
                pre.clear()
            elif loud:
                frames, quiet, peak = [chunk], 0, level
                # Up to 1.6 s, or until 0.48 s of silence. Staying in needs a lower bar than
                # getting in: a quiet laptop mic dips below the trigger level mid-word.
                while len(frames) < 20 and quiet < 6:
                    c = stream.read(CHUNK)[0][:, 0]
                    frames.append(c)
                    lv = float(np.sqrt(np.mean(c.astype(np.float32) ** 2)))
                    peak = max(peak, lv)
                    quiet = quiet + 1 if lv < max(noise * 1.8, 250) else 0
                audio = np.concatenate([*pre, *frames]).astype(np.float32) / 32768.0
                audio = np.concatenate(
                    [audio, np.zeros(SR // 4, np.float32)]
                )  # Whisper mishears clipped endings
                log.info(
                    "Wake burst %.2fs, peak %.0f, noise %.0f",
                    len(audio) / SR,
                    peak,
                    noise,
                )
                frames = [*pre, *frames]
                pre.clear()
                heard = self.burst_text(wake, audio)
                if _WAKE_ANY.search(heard) and voice_id.is_owner(audio):
                    mouth.stop()
                    self.app.set_state("hearing")
                    self._hear(stream, stt, frames, noise, wake_word=True)
                elif (
                    mouth.speaking
                    and is_barge_in(
                        heard, [t for at, t in mouth.said if time.time() - at < 20]
                    )
                    and voice_id.is_owner(audio)
                ):
                    # You talked over EV: stop and listen, no wake word needed.
                    log.info("Barge-in")
                    mouth.stop()
                    self.app.set_state("hearing")
                    self._hear(stream, stt, frames, noise, wake_word=False)
            else:
                pre.append(chunk)
                noise = noise * 0.98 + level * 0.02 if not mouth.speaking else noise
                self.app.set_state(
                    "speaking" if mouth.speaking else "follow" if follow else "idle"
                )

    def _hear(self, stream, stt, frames, noise, wake_word: bool) -> None:
        s = self.app.s
        start = last_voice = time.time()
        voiced = bool(frames)
        while time.time() - start < 20:
            chunk = stream.read(CHUNK)[0][:, 0]
            frames.append(chunk)
            if float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2))) > max(
                noise * 2.5, 400
            ):
                last_voice, voiced = time.time(), True
            if voiced and time.time() - last_voice > s["pause_s"]:
                break
            if not voiced and time.time() - start > 5:
                self.app.set_state("idle")
                if wake_word:
                    self.app.mouth.say("Yes?")
                    self.app.conversing = True
                return
        audio = np.concatenate(frames).astype(np.float32) / 32768.0
        self.app.set_state("thinking")
        # beam 5 + the words EV hears most: as fast as greedy here, fewer mishearings
        # ("bug boundary"). For more accuracy set EV_DESKTOP_STT=small (about 4x slower on CPU).
        segs, _ = stt.transcribe(
            audio,
            language=_stt_language(),
            beam_size=5,
            vad_filter=True,
            initial_prompt=_STT_HINTS,
            hotwords=ev_env("STT_HOTWORDS", "").strip() or None,
        )
        text = " ".join(seg.text for seg in segs).strip()
        text = _WAKE_PREFIX.sub("", text).strip()
        log.info("Heard: %s", text[:200])
        if not text or _HALLUCINATION.match(text):
            if wake_word:
                self.app.mouth.say("Yes?")
                self.app.conversing = True
            return
        if not voice_id.is_owner(audio):
            log.info("Ignored: not the owner's voice")
            return
        if _LEARN.search(text):
            open_hud()
        if self.app.mouth.echo(text):
            log.info("Ignored: EV's own voice")
            return
        if _STOP.match(text):
            self.app.mouth.stop()
            self.app.conversing = False
            return
        self.app.conversing = True
        threading.Thread(target=self.app.brain.ask, args=(text,), daemon=True).start()


# -- HUD window + floating widget ------------------------------------------------------------------

EDGE = next(
    (
        p
        for p in (
            Path(os.environ.get("ProgramFiles(x86)", ""))
            / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("ProgramFiles", ""))
            / "Microsoft/Edge/Application/msedge.exe",
        )
        if p.is_file()
    ),
    None,
)


def _hud_window() -> int:
    """The open HUD app window (Edge on Windows, titled just "EV"), or 0."""
    if sys.platform != "win32":
        return 0
    from ctypes import wintypes

    user32, found = ctypes.windll.user32, []

    def check(hwnd, _):
        title, cls = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(64)
        user32.GetWindowTextW(hwnd, title, 64)
        user32.GetClassNameW(hwnd, cls, 64)
        if title.value == "EV" and cls.value == "Chrome_WidgetWin_1":
            found.append(hwnd)
        return True

    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)(check)
    user32.EnumWindows(proc, 0)
    return found[0] if found else 0


def open_hud() -> None:
    """Open the HUD in its own app window (no tabs, no address bar) once the web server
    is up, or bring the one already open to the front."""
    if hwnd := _hud_window():
        user32 = ctypes.windll.user32
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        # Windows only lets a background app raise a window right after a key press.
        user32.keybd_event(0x12, 0, 0, 0)  # Alt down
        user32.keybd_event(0x12, 0, 2, 0)  # Alt up
        user32.SetForegroundWindow(hwnd)
        return

    def go():
        # Wait for EV's own HUD. Another app (e.g. a different vite site) may hold
        # the default port, so check the page itself, not just that the port is open.
        url = HUD
        for _ in range(120):
            port_env = ev_env("HUD_PORT", "")
            ports = [int(port_env)] if port_env.isdigit() else range(5173, 5183)
            port = next((p for p in ports if _is_hud(p)), None)
            if port:
                url = (
                    f"http://localhost:{port}/ev?app=1"  # app=1: the page can float
                )
                break
            time.sleep(1)
        if EDGE:  # fixed exe paths, arg lists, no shell (semgrep false positive)
            subprocess.Popen(
                [str(EDGE), f"--app={url}", "--window-size=1280,820"],  # nosemgrep
                creationflags=NOWIN,
            )
        else:
            webbrowser.open(url)

    threading.Thread(target=go, daemon=True, name="ev-open-hud").start()


_HUD_RECT: list[int] = []  # where the HUD window was before it floated


def float_hud(on: bool) -> None:
    """Vision mode while EV works on the PC: shrink the HUD window to a small camera
    that stays on top of every app (drag it by its title bar), then put it back."""
    if sys.platform != "win32":
        return
    from ctypes import wintypes

    user32, hwnd = ctypes.windll.user32, _hud_window()
    if not hwnd or on == bool(_HUD_RECT):
        return
    flags = 0x0010 | 0x0040  # SWP_NOACTIVATE | SWP_SHOWWINDOW: never steal focus
    pos = (
        ctypes.WINFUNCTYPE(  # typed, so HWND_TOPMOST (-1) reaches Windows as a pointer
            wintypes.BOOL,
            wintypes.HWND,
            wintypes.HWND,
            *[ctypes.c_int] * 4,
            wintypes.UINT,
        )(("SetWindowPos", user32))
    )
    if on:
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        _HUD_RECT[:] = [r.left, r.top, r.right - r.left, r.bottom - r.top]
        user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE: un-maximize first
        work = wintypes.RECT()
        user32.SystemParametersInfoW(0x30, 0, ctypes.byref(work), 0)  # SPI_GETWORKAREA
        k = user32.GetDpiForSystem() / 96
        w, h = round(400 * k), round(290 * k)
        x, y = work.right - w - round(16 * k), work.bottom - h - round(16 * k)
        pos(hwnd, -1, x, y, w, h, flags)  # HWND_TOPMOST
    else:
        pos(hwnd, -2, *_HUD_RECT, flags)  # HWND_NOTOPMOST
        _HUD_RECT.clear()


def orb_frames(state: str, size: int):
    """The floating orb: loops rendered from the HUD's v3 neural orb (scripts/make_widget_orb.py)."""
    from PIL import Image, ImageOps, ImageSequence

    look = {"follow": "hearing", "starting": "idle", "paused": "idle"}.get(state, state)
    frames = []
    with Image.open(Path(__file__).with_name("widget_orb") / f"{look}.webp") as im:
        for f in ImageSequence.Iterator(im):
            f = f.convert("RGBA").resize((size, size), Image.LANCZOS)
            if state in (
                "starting",
                "paused",
            ):  # grey while starting up or with the mic off
                f = Image.merge(
                    "RGBA",
                    (*ImageOps.grayscale(f).convert("RGB").split(), f.getchannel("A")),
                )
            frames.append(f)
    return frames


def widget_label_font(size: int) -> tuple[str, int, str]:
    """Font for the "EV" label under the orb, which is ``size`` pixels wide.

    ``size`` is already scaled to real pixels for the display DPI. Tk reads a
    positive font size as points and scales points by the DPI again, so the
    size is given in pixels instead (a negative size). At 96 DPI the 15 pt
    label is 20 px tall, and it keeps that share of the orb at any scale.
    """
    return ("Segoe UI", -max(13, round(size * 0.16 * 96 / 72)), "bold")


class Widget:
    """Small always-on-top orb: dim when idle, bright while you talk to EV. Click = open EV, drag = move."""

    KEY = "#010203"  # this colour is see-through on Windows
    ALPHA = {
        "idle": 0.9,
        "follow": 1.0,
        "hearing": 1.0,
        "thinking": 1.0,
        "speaking": 1.0,
        "paused": 0.55,
        "error": 0.9,
        "starting": 0.6,
    }
    ACTIVE = ("hearing", "thinking", "speaking", "follow")
    SIZE = 96

    def __init__(self, app: EvApp):
        import tkinter as tk

        self.app = app
        self.SIZE = round(
            96 * ctypes.windll.user32.GetDpiForSystem() / 96
        )  # same look at any display scale
        self.root = tk.Tk()
        self.root.withdraw()
        self.win = tk.Toplevel(self.root)
        self.win.overrideredirect(True)
        self.win.attributes(
            "-topmost", True, "-transparentcolor", self.KEY, "-alpha", 0.4
        )
        self.win.configure(bg=self.KEY)
        self.LABEL_H = round(self.SIZE * 0.3)
        self.canvas = tk.Canvas(
            self.win,
            width=self.SIZE,
            height=self.SIZE + self.LABEL_H,
            bg=self.KEY,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack()
        self.img = self.canvas.create_image(0, 0, anchor="nw")
        # "EV" under the orb — shadow first for legibility on any wallpaper.
        font = widget_label_font(self.SIZE)
        ty = self.SIZE + self.LABEL_H // 2
        self.canvas.create_text(
            self.SIZE // 2 + 1, ty + 1, text="EV", fill="#050B18", font=font
        )
        self.canvas.create_text(
            self.SIZE // 2, ty, text="EV", fill="#0A84FF", font=font
        )
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        x, y = app.s.get("widget_pos") or (sw - self.SIZE - 24, sh - self.SIZE - 90)
        # keep it on screen, counting every monitor (the virtual desktop)
        m = ctypes.windll.user32.GetSystemMetrics
        vx, vy, vw, vh = m(76), m(77), m(78), m(79)
        x, y = (
            min(max(vx, x), vx + vw - self.SIZE),
            min(max(vy, y), vy + vh - self.SIZE),
        )
        self.win.geometry(f"{self.SIZE}x{self.SIZE + self.LABEL_H}+{x}+{y}")
        self.frames: dict[str, list] = {}
        self.tick, self.press, self.shown = 0, None, None
        # Rendering all looks takes a few seconds, so do it off the UI thread.
        self.pil: dict[str, list] = {}

        def render():
            try:
                for st in (
                    "idle",
                    "starting",
                    "paused",
                    "hearing",
                    "speaking",
                    "thinking",
                    "follow",
                    "error",
                ):
                    self.pil[st] = orb_frames(st, self.SIZE)
            except Exception:
                log.exception("Orb rendering failed")

        threading.Thread(target=render, daemon=True, name="ev-orb").start()
        self._pill_init(tk, sw)
        self.menu = tk.Menu(self.win, tearoff=0)
        self.menu.add_command(label="EV", command=open_hud)
        self.menu.add_command(label="Hide this widget", command=app.toggle_widget)
        for ev, fn in (
            ("<ButtonPress-1>", self._down),
            ("<B1-Motion>", self._drag),
            ("<ButtonRelease-1>", self._up),
            ("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root)),
        ):
            self.canvas.bind(ev, fn)
        self._frame()

    def _pill_init(self, tk, sw: int) -> None:  # noqa: ANN001
        """Pilot mode's pill (drawn by pilot_pill): top centre, see-through to clicks."""
        from ev import pilot_pill

        self.pill_k = self.SIZE / 96
        w, h = round(pilot_pill.W * self.pill_k), round(pilot_pill.H * self.pill_k)
        self.pill = tk.Toplevel(self.root)
        self.pill.overrideredirect(True)
        self.pill.attributes("-topmost", True, "-transparentcolor", self.KEY)
        self.pill.configure(bg=self.KEY)
        self.pill_label = tk.Label(self.pill, bg=self.KEY, bd=0, highlightthickness=0)
        self.pill_label.pack()
        self.pill.geometry(f"{w}x{h}+{(sw - w) // 2}+{round(10 * self.pill_k)}")
        self.pill.withdraw()
        self.pill_shown = False
        self.pill_last: tuple = ()
        self.pill.update_idletasks()
        user32 = ctypes.windll.user32
        hwnd = user32.GetParent(self.pill.winfo_id())
        ex = user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE: layered, click-through
        user32.SetWindowLongW(hwnd, -20, ex | 0x80000 | 0x20)

    def _pill_frame(self) -> None:
        from PIL import ImageTk

        from ev import pilot_pill

        status, info = self.app.pilot, self.app.pilot_info
        if bool(status) != self.pill_shown:
            (self.pill.deiconify if status else self.pill.withdraw)()
            self.pill_shown = bool(status)
        if not status:
            return
        working = pilot_pill.mood(status) == "busy" and status != "ready"
        secs = (
            time.time() - info["since"] if working and info["since"] else info["took"]
        )
        frame = (status, info["step"], round(secs, 1), self.tick if working else 0)
        if frame == self.pill_last:  # idle: nothing moves, nothing to draw
            return
        self.pill_last = frame
        self.pill.attributes("-topmost", True)
        img = pilot_pill.render(status, info["step"], secs, self.tick, self.pill_k)
        self.pill_img = ImageTk.PhotoImage(img)  # kept: Tk drops unreferenced images
        self.pill_label.configure(image=self.pill_img)

    def _down(self, e):
        self.press = [e.x_root, e.y_root, self.win.winfo_x(), self.win.winfo_y(), False]

    def _drag(self, e):
        x0, y0, wx, wy, moved = self.press
        dx, dy = e.x_root - x0, e.y_root - y0
        if moved or abs(dx) + abs(dy) > 4:
            self.press[4] = True
            self.win.geometry(f"+{wx + dx}+{wy + dy}")

    def _up(self, _e):
        if self.press and self.press[4]:
            self.app.s["widget_pos"] = [self.win.winfo_x(), self.win.winfo_y()]
            save_settings(self.app.s)
        else:
            open_hud()
        self.press = None

    def _frame(self):
        if self.app.done:
            self.root.destroy()
            return
        self._pill_frame()
        state = self.app.state or "starting"
        visible = self.app.s.get("widget", True)
        if visible != self.shown:
            (self.win.deiconify if visible else self.win.withdraw)()
            self.shown = visible
        if visible:
            self.win.attributes("-topmost", True, "-alpha", self.ALPHA[state])
            from PIL import ImageTk

            for st in (
                state,
                "idle",
            ):  # the idle look stands in until this state's frames are drawn
                if st not in self.frames and st in self.pil:
                    self.frames[st] = [ImageTk.PhotoImage(f) for f in self.pil[st]]
            frames = self.frames.get(state) or self.frames.get("idle")
            if frames:
                self.tick += 1
                i = (
                    self.tick if state in self.ACTIVE else self.tick // 2
                )  # calm states turn slowly
                self.canvas.itemconfigure(self.img, image=frames[i % len(frames)])
        self.root.after(70, self._frame)

    def run(self):
        self.root.mainloop()


# -- tray app -----------------------------------------------------------------------------------


class EvApp:
    COLORS = {
        "idle": (10, 132, 255),      # #0A84FF
        "follow": (90, 200, 250),    # #5AC8FA
        "hearing": (90, 200, 250),   # #5AC8FA
        "thinking": (0, 96, 223),    # #0060DF
        "speaking": (10, 132, 255),  # #0A84FF
        "paused": (110, 120, 135),
        "error": (255, 159, 10),     # #FF9F0A amber
        "starting": (110, 120, 135),
    }
    TIPS = {
        "idle": 'EV: say "Hey EV"',
        "follow": "EV: listening for your follow-up",
        "hearing": "EV: hearing you",
        "thinking": "EV: thinking",
        "speaking": "EV: speaking",
        "paused": "EV: microphone off",
        "error": "EV: microphone problem (see desktop.log)",
        "starting": "EV: starting up",
    }

    def __init__(self):
        self.started = time.time()
        self.s = load_settings()
        self.mouth = Mouth(self.s)
        self.brain = Brain(self.mouth)
        self.ears = Ears(self)
        self.hud_listening = False
        self.pilot = ""  # Pilot mode's status while it is on ("" = off)
        self.pilot_info = {"step": 0, "since": 0.0, "took": 0.0}
        self.conversing = False
        self.state = ""
        self.icon = None
        self.done = False

    def _image(self, rgb):
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((4, 4, 60, 60), outline=rgb + (255,), width=6)
        d.ellipse((22, 22, 42, 42), fill=rgb + (255,))
        return img

    def set_state(self, state: str) -> None:
        if state == self.state:
            return
        self.state = state
        report_state(state)
        if self.icon is not None:
            if sys.platform == "darwin":
                from PyObjCTools import AppHelper

                AppHelper.callAfter(self.icon.update_state, state)
            else:
                self.icon.icon = self._image(self.COLORS[state])
                self.icon.title = self.TIPS[state]

    def _events(self) -> None:
        """Speak reminders / morning brief and pause while the HUD listens."""
        vision = False
        while True:
            try:
                d = httpx.get(
                    f"{API}/v1/ev/events", params={"client": "desktop"}, timeout=5
                ).json()
                self.hud_listening = bool(d.get("hud_listening"))
                vision = bool(d.get("vision_on"))
                float_hud(vision and bool(d.get("vision_mini")))
                self.pilot = (
                    (d.get("pilot_status") or "ready") if d.get("pilot_on") else ""
                )
                self.pilot_info = {
                    k: d.get(f"pilot_{k}") or 0 for k in ("step", "since", "took")
                }
                if d.get("restart_at", 0) > self.started:  # "EV, restart yourself"
                    self._restart()
                for ev in d.get("events", []):
                    if (
                        time.time() - ev.get("ts", 0) < 600
                    ):  # don't read out stale reminders
                        self.mouth.say(_persona(ev["text"]))
                        if self.icon is not None and sys.platform == "win32":
                            self.icon.notify(ev["text"][:250], "EV")
            except Exception:
                pass
            # the float and Pilot's pill follow quickly
            time.sleep(1 if vision or self.pilot else 2)

    def _restart(self) -> None:
        """Finish speaking, stop the services this app started, and exit: the watchdog
        starts a fresh copy, which starts the server again on the current code.
        ponytail: a server this app didn't start keeps running its old code."""
        end = time.time() + 15
        while self.mouth.speaking and time.time() < end:
            time.sleep(0.2)
        log.info("Restarting on request")
        stop_services()
        stop_server()
        os._exit(3)  # nonzero: the watchdog restarts us

    def _set_pilot(self, on: bool) -> None:
        try:
            r = httpx.post(f"{API}/v1/ev/pilot", params={"on": on}, timeout=5)
            self.pilot = ("ready" if r.json().get("on") else "") if r.is_success else ""
            self.mouth.say(r.json().get("say", ""))
        except Exception:
            log.warning("Couldn't switch Pilot mode", exc_info=True)

    def _toggle(self, key: str):
        def fn(_icon, _item):
            self.s[key] = not self.s[key]
            save_settings(self.s)
            if key == "listening" and not self.s[key]:
                self.mouth.stop()

        return fn

    def _set_mic(self, name: str):
        def fn(_icon, _item):
            self.s["mic"] = name
            save_settings(self.s)
            self.ears.restart.set()

        return fn

    def menu(self):
        import pystray
        from pystray import MenuItem as Item

        mics = [
            Item(
                n,
                self._set_mic(n),
                checked=lambda _i, n=n: self.s["mic"] == n,
                radio=True,
            )
            for n in list_mics()
        ]
        return pystray.Menu(
            Item("EV", lambda *_: open_hud(), default=True),
            Item(
                "Floating widget",
                lambda *_: self.toggle_widget(),
                checked=lambda _i: self.s.get("widget", True),
            ),
            Item(
                'Listening ("EV")',
                self._toggle("listening"),
                checked=lambda _i: self.s["listening"],
            ),
            Item(
                "Private voice (offline, robotic)",
                self._toggle("private_voice"),
                checked=lambda _i: self.s["private_voice"],
            ),
            Item("Microphone", pystray.Menu(*mics)),
            Item(
                "Start with Windows",
                lambda *_: set_autostart(not autostart_on()),
                checked=lambda _i: autostart_on(),
            ),
            Item(
                "Pilot mode (I drive the PC)",
                lambda *_: self._set_pilot(not self.pilot),
                checked=lambda _i: bool(self.pilot),
            ),
            pystray.Menu.SEPARATOR,
            Item(
                "Support EV",
                lambda *_: webbrowser.open(
                    "https://github.com/codeWithNitish01/OpenUltron#support-ultron"
                ),
            ),
            Item("Quit EV", self.quit),
        )

    def toggle_widget(self) -> None:
        self.s["widget"] = not self.s.get("widget", True)
        save_settings(self.s)

    def quit(self, icon, _item) -> None:
        self.mouth.stop()
        stop_services()
        self.done = True
        icon.stop()

    def _boot(self) -> None:
        self.set_state("starting")
        ensure_services()
        # Online as soon as the brain answers; the voice models keep loading in the background.
        self.set_state("idle")
        threading.Thread(target=self._events, daemon=True, name="ev-events").start()
        threading.Thread(target=self.ears.run, daemon=True, name="ev-ears").start()
        self.mouth.say("EV online.")

    def run(self) -> None:
        if sys.platform == "darwin":
            desktop = _MacEvDesktop(self)
            self.icon = desktop
            threading.Thread(target=self._boot, daemon=True, name="ev-boot").start()
            desktop.run()
            return
        import pystray

        self.icon = pystray.Icon(
            "ev",
            self._image(self.COLORS["starting"]),
            "EV: starting up",
            self.menu(),
        )
        threading.Thread(target=self._boot, daemon=True, name="ev-boot").start()
        self.icon.run_detached()  # tray runs in the background; the widget needs the main thread
        Widget(self).run()


# -- macOS Cocoa floating orb + NSStatusItem menu bar (ONE main-thread run loop) ----------


def _pil_to_nsimage(img, pt_w: float, pt_h: float):  # noqa: ANN001, ANN202
    import io

    from Cocoa import NSData, NSImage

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()
    data = NSData.dataWithBytes_length_(raw, len(raw))
    ns_img = NSImage.alloc().initWithData_(data)
    if ns_img is not None:
        ns_img.setSize_((pt_w, pt_h))
    return ns_img


class _MacEvDesktop:
    """macOS UI host: non-activating NSPanel orb + NSStatusItem menu bar + Pilot pill.

    Runs in ONE NSApplication run loop (NSApplicationActivationPolicyAccessory — hidden
    from the Dock). Background threads hand UI updates to the main thread with
    PyObjCTools.AppHelper.callAfter.
    """

    ORB_SIZE = 96
    LABEL_H = 26
    ALPHA = Widget.ALPHA
    ACTIVE = Widget.ACTIVE

    def __init__(self, app: EvApp) -> None:
        import Cocoa
        import objc
        from PIL import Image, ImageDraw
        from PyObjCTools import AppHelper

        from ev import pilot_pill

        self.app = app
        self._Cocoa = Cocoa
        self._AppHelper = AppHelper
        self.ns_app = Cocoa.NSApplication.sharedApplication()
        self.ns_app.setActivationPolicy_(Cocoa.NSApplicationActivationPolicyAccessory)

        self.tick = 0
        self.orb_frames_ns: dict[str, list] = {}
        self.pill = pilot_pill.MacPilotPill()
        self.shown = True

        # Pre-load blue orb frames once with Pillow -> Retina NSImage
        scale = float(Cocoa.NSScreen.mainScreen().backingScaleFactor() or 2.0) if Cocoa.NSScreen.mainScreen() else 2.0
        px = round(self.ORB_SIZE * scale)
        self._orb_scale = scale

        def _load_orb_frames() -> None:
            loaded: dict[str, list] = {}
            for st in ("idle", "starting", "paused", "hearing", "speaking", "thinking", "follow", "error"):
                try:
                    loaded[st] = [
                        _pil_to_nsimage(f, self.ORB_SIZE, self.ORB_SIZE)
                        for f in orb_frames(st, px)
                    ]
                except Exception:
                    log.exception("Failed loading orb frames for %s", st)
            AppHelper.callAfter(self._set_orb_frames, loaded)

        threading.Thread(target=_load_orb_frames, daemon=True, name="ev-orb-load").start()

        # Build shared menu delegate class once per process
        desktop_self = self

        class _EvMenuDelegate(Cocoa.NSObject):
            def openEv_(self, _sender) -> None:
                open_hud()

            def toggleOrb_(self, _sender) -> None:
                desktop_self.app.toggle_widget()
                desktop_self._rebuild_menu()

            def toggleListening_(self, _sender) -> None:
                desktop_self.app.s["listening"] = not desktop_self.app.s["listening"]
                save_settings(desktop_self.app.s)
                if not desktop_self.app.s["listening"]:
                    desktop_self.app.mouth.stop()
                desktop_self._rebuild_menu()

            def togglePrivateVoice_(self, _sender) -> None:
                desktop_self.app.s["private_voice"] = not desktop_self.app.s["private_voice"]
                save_settings(desktop_self.app.s)
                desktop_self._rebuild_menu()

            def selectMic_(self, sender) -> None:
                desktop_self.app.s["mic"] = str(sender.representedObject() or "")
                save_settings(desktop_self.app.s)
                desktop_self.app.ears.restart.set()
                desktop_self._rebuild_menu()

            def openVoiceId_(self, _sender) -> None:
                webbrowser.open(f"{HUD}?settings=voice")

            def checkPermissions_(self, _sender) -> None:
                desktop_self.show_permissions_panel(force=True)

            def grantPermission_(self, sender) -> None:
                from ev import permissions_mac

                key = str(sender.representedObject() or "")
                permissions_mac.open_pane(key)

            def refreshPermissions_(self, _timer) -> None:
                desktop_self._refresh_permissions_panel()

            def closePermissions_(self, _sender) -> None:
                desktop_self._close_permissions_panel()

            def togglePilot_(self, _sender) -> None:
                threading.Thread(
                    target=desktop_self.app._set_pilot,
                    args=(not bool(desktop_self.app.pilot),),
                    daemon=True,
                ).start()

            def toggleAutostart_(self, _sender) -> None:
                set_autostart(not autostart_on())
                desktop_self._rebuild_menu()

            def quitEv_(self, _sender) -> None:
                desktop_self.app.mouth.stop()
                stop_services()
                desktop_self.app.done = True
                desktop_self.ns_app.terminate_(None)

            def onTick_(self, _timer) -> None:
                desktop_self._on_tick()

        self._handler = _EvMenuDelegate.alloc().init()

        # Status bar item (menu bar icon)
        sb = Cocoa.NSStatusBar.systemStatusBar()
        self.status_item = sb.statusItemWithLength_(Cocoa.NSSquareStatusItemLength)
        self._status_imgs = {}
        for st, rgb in EvApp.COLORS.items():
            im = Image.new("RGBA", (36, 36), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            d.ellipse((3, 3, 33, 33), outline=rgb + (255,), width=4)
            d.ellipse((12, 12, 24, 24), fill=rgb + (255,))
            self._status_imgs[st] = _pil_to_nsimage(im, 18, 18)
        self.update_state("starting")

        # Floating non-activating NSPanel orb
        panel_w = self.ORB_SIZE
        panel_h = self.ORB_SIZE + self.LABEL_H
        scr = Cocoa.NSScreen.mainScreen()
        sw = float(scr.frame().size.width) if scr else 1440.0
        sh = float(scr.frame().size.height) if scr else 900.0
        saved = app.s.get("widget_pos")
        if saved and len(saved) == 2:
            ox, oy = float(saved[0]), float(saved[1])
        else:
            ox, oy = sw - panel_w - 24, sh - panel_h - 90
        ox = min(max(0.0, ox), max(0.0, sw - panel_w))
        oy = min(max(0.0, oy), max(0.0, sh - panel_h))
        y_cocoa = sh - oy - panel_h

        style = (
            Cocoa.NSWindowStyleMaskBorderless
            | Cocoa.NSWindowStyleMaskNonactivatingPanel
        )
        self.panel = Cocoa.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            Cocoa.NSMakeRect(ox, y_cocoa, panel_w, panel_h),
            style,
            Cocoa.NSBackingStoreBuffered,
            False,
        )
        self.panel.setFloatingPanel_(True)
        self.panel.setOpaque_(False)
        self.panel.setBackgroundColor_(Cocoa.NSColor.clearColor())
        self.panel.setHasShadow_(False)
        self.panel.setHidesOnDeactivate_(False)
        self.panel.setLevel_(Cocoa.NSStatusWindowLevel)
        self.panel.setCollectionBehavior_(
            Cocoa.NSWindowCollectionBehaviorCanJoinAllSpaces
            | Cocoa.NSWindowCollectionBehaviorFullScreenAuxiliary
            | Cocoa.NSWindowCollectionBehaviorStationary
        )

        # Custom NSView handling click (open HUD), drag (move & save pos), right-click (menu)
        class _EvOrbView(Cocoa.NSView):
            def initWithFrame_(self, frame):
                self = objc.super(_EvOrbView, self).initWithFrame_(frame)
                if self is None:
                    return None
                self._drag_origin = None
                self._panel_origin = None
                self._dragged = False
                self._image = None
                self._alpha = 0.9
                return self

            def drawRect_(self, _rect) -> None:
                if self._image is not None:
                    self._image.drawInRect_fromRect_operation_fraction_(
                        Cocoa.NSMakeRect(0, desktop_self.LABEL_H, desktop_self.ORB_SIZE, desktop_self.ORB_SIZE),
                        Cocoa.NSZeroRect,
                        Cocoa.NSCompositingOperationSourceOver,
                        self._alpha,
                    )
                # "EV" label under the orb in #0A84FF with subtle dark shadow
                font = Cocoa.NSFont.boldSystemFontOfSize_(14.0)
                shadow_attrs = {
                    Cocoa.NSFontAttributeName: font,
                    Cocoa.NSForegroundColorAttributeName: Cocoa.NSColor.colorWithRed_green_blue_alpha_(
                        5 / 255.0, 11 / 255.0, 24 / 255.0, 0.9
                    ),
                }
                fg_attrs = {
                    Cocoa.NSFontAttributeName: font,
                    Cocoa.NSForegroundColorAttributeName: Cocoa.NSColor.colorWithRed_green_blue_alpha_(
                        10 / 255.0, 132 / 255.0, 255 / 255.0, 1.0
                    ),
                }
                ns_str = Cocoa.NSString.stringWithString_("EV")
                sz = ns_str.sizeWithAttributes_(fg_attrs)
                tx = (desktop_self.ORB_SIZE - sz.width) / 2.0
                ty = (desktop_self.LABEL_H - sz.height) / 2.0
                ns_str.drawAtPoint_withAttributes_((tx + 1, ty - 1), shadow_attrs)
                ns_str.drawAtPoint_withAttributes_((tx, ty), fg_attrs)

            def mouseDown_(self, event) -> None:
                self._drag_origin = Cocoa.NSEvent.mouseLocation()
                self._panel_origin = self.window().frame().origin
                self._dragged = False

            def mouseDragged_(self, _event) -> None:
                if self._drag_origin is None or self._panel_origin is None:
                    return
                cur = Cocoa.NSEvent.mouseLocation()
                dx = cur.x - self._drag_origin.x
                dy = cur.y - self._drag_origin.y
                if self._dragged or abs(dx) + abs(dy) > 4:
                    self._dragged = True
                    self.window().setFrameOrigin_(
                        (self._panel_origin.x + dx, self._panel_origin.y + dy)
                    )

            def mouseUp_(self, _event) -> None:
                if self._dragged:
                    fr = self.window().frame()
                    s = self.window().screen() or Cocoa.NSScreen.mainScreen()
                    sh_ = float(s.frame().size.height) if s else 900.0
                    desktop_self.app.s["widget_pos"] = [
                        round(fr.origin.x),
                        round(sh_ - fr.origin.y - fr.size.height),
                    ]
                    save_settings(desktop_self.app.s)
                else:
                    open_hud()
                self._drag_origin = None
                self._dragged = False

            def rightMouseDown_(self, event) -> None:
                menu = desktop_self._build_menu()
                Cocoa.NSMenu.popUpContextMenu_withEvent_forView_(menu, event, self)

            def menuForEvent_(self, event):
                return desktop_self._build_menu()

        self.orb_view = _EvOrbView.alloc().initWithFrame_(
            Cocoa.NSMakeRect(0, 0, panel_w, panel_h)
        )
        self.panel.setContentView_(self.orb_view)
        self.panel.orderFrontRegardless()
        self._rebuild_menu()

        # Single main-thread timer driving orb frames + Pilot pill + Pilot cursor
        self._timer = Cocoa.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.07, self._handler, "onTick:", None, True
        )

        # First-run permissions panel (only when a permission is missing)
        self._perm_panel = None
        self._perm_timer = None
        self._perm_content = None
        self.show_permissions_panel(force=False)

    def _close_permissions_panel(self) -> None:
        if self._perm_timer is not None:
            self._perm_timer.invalidate()
            self._perm_timer = None
        if self._perm_panel is not None:
            self._perm_panel.orderOut_(None)

    def show_permissions_panel(self, force: bool = False) -> None:
        """Show the blue macOS permissions panel on first launch or from the menu."""
        from ev import permissions_mac

        items = permissions_mac.all_status()
        if not force and all(item["ok"] for item in items):
            return
        Cocoa = self._Cocoa
        W, H = 480, 355
        if self._perm_panel is None:
            style = (
                Cocoa.NSWindowStyleMaskTitled
                | Cocoa.NSWindowStyleMaskClosable
                | Cocoa.NSWindowStyleMaskUtilityWindow
            )
            scr = Cocoa.NSScreen.mainScreen()
            sw = float(scr.frame().size.width) if scr else 1440.0
            sh = float(scr.frame().size.height) if scr else 900.0
            self._perm_panel = Cocoa.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                Cocoa.NSMakeRect((sw - W) / 2, (sh - H) / 2, W, H),
                style,
                Cocoa.NSBackingStoreBuffered,
                False,
            )
            self._perm_panel.setTitle_("EV Permissions")
            self._perm_panel.setLevel_(Cocoa.NSFloatingWindowLevel)
            self._perm_panel.setBackgroundColor_(
                Cocoa.NSColor.colorWithRed_green_blue_alpha_(
                    5 / 255.0, 11 / 255.0, 24 / 255.0, 1.0
                )
            )
            self._perm_content = Cocoa.NSView.alloc().initWithFrame_(
                Cocoa.NSMakeRect(0, 0, W, H)
            )
            self._perm_panel.setContentView_(self._perm_content)
        self._refresh_permissions_panel()
        self._perm_panel.makeKeyAndOrderFront_(None)
        if self._perm_timer is None:
            self._perm_timer = Cocoa.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                2.0, self._handler, "refreshPermissions:", None, True
            )

    def _refresh_permissions_panel(self) -> None:
        from ev import permissions_mac

        if self._perm_content is None:
            return
        Cocoa = self._Cocoa
        for sub in list(self._perm_content.subviews()):
            sub.removeFromSuperview()

        items = permissions_mac.all_status()
        host = permissions_mac.host_app_name()
        W, H = 480, 355

        ice = Cocoa.NSColor.colorWithRed_green_blue_alpha_(230 / 255, 242 / 255, 1.0, 1.0)
        accent = Cocoa.NSColor.colorWithRed_green_blue_alpha_(90 / 255, 200 / 255, 250 / 255, 1.0)
        muted = Cocoa.NSColor.colorWithRed_green_blue_alpha_(143 / 255, 179 / 255, 217 / 255, 1.0)
        green = Cocoa.NSColor.colorWithRed_green_blue_alpha_(48 / 255, 209 / 255, 88 / 255, 1.0)
        panel_bg = Cocoa.NSColor.colorWithRed_green_blue_alpha_(11 / 255, 30 / 255, 63 / 255, 1.0)

        def _label(text: str, x: float, y: float, w: float, h: float, size: float, color, bold: bool = False):
            tf = Cocoa.NSTextField.alloc().initWithFrame_(Cocoa.NSMakeRect(x, y, w, h))
            tf.setStringValue_(text)
            tf.setBezeled_(False)
            tf.setDrawsBackground_(False)
            tf.setEditable_(False)
            tf.setSelectable_(False)
            tf.setTextColor_(color)
            tf.setFont_(Cocoa.NSFont.boldSystemFontOfSize_(size) if bold else Cocoa.NSFont.systemFontOfSize_(size))
            self._perm_content.addSubview_(tf)

        _label("EV macOS Permissions", 20, H - 40, W - 40, 24, 16, ice, bold=True)
        _label(f"Host app detected: {host}  ·  Re-checks every 2 s", 20, H - 62, W - 40, 18, 11.5, accent)

        y = H - 122
        for item in items:
            card = Cocoa.NSView.alloc().initWithFrame_(Cocoa.NSMakeRect(18, y, W - 36, 52))
            card.setWantsLayer_(True)
            card.layer().setBackgroundColor_(panel_bg.CGColor())
            card.layer().setCornerRadius_(8.0)
            self._perm_content.addSubview_(card)

            _label(item["label"], 32, y + 27, 260, 18, 13, ice, bold=True)
            _label(f"{item['reason']} ({item['hint']})", 32, y + 8, 330, 18, 10.5, muted)

            if item["ok"]:
                _label("✓ Granted", W - 110, y + 17, 84, 20, 12.5, green, bold=True)
            else:
                btn = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(W - 104, y + 12, 74, 28))
                btn.setTitle_("Grant")
                btn.setBezelStyle_(Cocoa.NSBezelStyleRounded)
                btn.setTarget_(self._handler)
                btn.setAction_("grantPermission:")
                btn.setRepresentedObject_(item["key"])
                self._perm_content.addSubview_(btn)
            y -= 60

        footer = (
            "All permissions granted — EV is ready!"
            if all(item["ok"] for item in items)
            else "Note: Screen Recording requires restarting EV after granting."
        )
        _label(footer, 20, 20, W - 110, 20, 11, green if all(item["ok"] for item in items) else muted)

        done_btn = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(W - 96, 14, 76, 28))
        done_btn.setTitle_("Close")
        done_btn.setBezelStyle_(Cocoa.NSBezelStyleRounded)
        done_btn.setTarget_(self._handler)
        done_btn.setAction_("closePermissions:")
        self._perm_content.addSubview_(done_btn)

    def _set_orb_frames(self, loaded: dict[str, list]) -> None:
        self.orb_frames_ns = loaded

    def _build_menu(self):  # noqa: ANN202
        Cocoa = self._Cocoa
        menu = Cocoa.NSMenu.alloc().init()
        menu.setAutoenablesItems_(False)

        def add(title: str, action: str, checked: bool | None = None):
            item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                title, action, ""
            )
            item.setTarget_(self._handler)
            if checked is not None:
                item.setState_(Cocoa.NSControlStateValueOn if checked else Cocoa.NSControlStateValueOff)
            menu.addItem_(item)
            return item

        add("Open EV", "openEv:")
        add("Floating orb", "toggleOrb:", bool(self.app.s.get("widget", True)))
        add('Listening ("Hey EV")', "toggleListening:", bool(self.app.s["listening"]))
        add("Private voice", "togglePrivateVoice:", bool(self.app.s["private_voice"]))

        # Microphone submenu
        mic_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Microphone", None, ""
        )
        sub = Cocoa.NSMenu.alloc().init()
        for nm in list_mics():
            mi = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                nm, "selectMic:", ""
            )
            mi.setTarget_(self._handler)
            mi.setRepresentedObject_(nm)
            mi.setState_(
                Cocoa.NSControlStateValueOn if self.app.s["mic"] == nm else Cocoa.NSControlStateValueOff
            )
            sub.addItem_(mi)
        mic_item.setSubmenu_(sub)
        menu.addItem_(mic_item)

        add("Voice ID", "openVoiceId:")
        add("Check permissions", "checkPermissions:")
        add("Pilot mode", "togglePilot:", bool(self.app.pilot))
        add("Start at login", "toggleAutostart:", autostart_on())
        menu.addItem_(Cocoa.NSMenuItem.separatorItem())
        add("Quit EV", "quitEv:")
        return menu

    def _rebuild_menu(self) -> None:
        self.status_item.setMenu_(self._build_menu())

    def update_state(self, state: str) -> None:
        btn = self.status_item.button()
        if btn is not None and state in self._status_imgs:
            btn.setImage_(self._status_imgs[state])
            btn.setToolTip_(EvApp.TIPS.get(state, "EV"))

    def _on_tick(self) -> None:
        if self.app.done:
            self.ns_app.terminate_(None)
            return

        # Pilot status pill
        status, info = self.app.pilot, self.app.pilot_info
        working = bool(status) and self.pill is not None
        secs = (
            time.time() - info["since"]
            if working and info.get("since") and status not in ("ready", "done", "stopped", "error")
            else info.get("took", 0.0)
        )
        self.pill.update(status, int(info.get("step", 0)), float(secs), self.tick)

        # Floating blue orb
        state = self.app.state or "starting"
        visible = bool(self.app.s.get("widget", True))
        if visible != self.shown:
            if visible:
                self.panel.orderFrontRegardless()
            else:
                self.panel.orderOut_(None)
            self.shown = visible
        if visible:
            frames = self.orb_frames_ns.get(state) or self.orb_frames_ns.get("idle")
            if frames:
                self.tick += 1
                idx = self.tick if state in self.ACTIVE else self.tick // 2
                self.orb_view._image = frames[idx % len(frames)]
                self.orb_view._alpha = self.ALPHA.get(state, 0.9)
                self.orb_view.setNeedsDisplay_(True)

    def run(self) -> None:
        self.ns_app.run()


def watchdog() -> None:
    """Run the app in a child process and start it again if it crashes.

    The audio and tray libraries are native code; a crash there (Windows heap corruption)
    can't be caught in Python. Quit from the tray exits with 0 and ends this too.
    """
    args = [a for a in sys.argv[1:] if a != "--child"]
    crashes: list[float] = []
    while True:
        rc = subprocess.call(
            [sys.executable, "-m", "ev.ev_desktop", "--child", *args]
        )
        if rc == 0:
            return
        now = time.time()
        crashes = [t for t in crashes if now - t < 300] + [now]
        log.error("EV desktop exited with code %#x; restarting", rc & 0xFFFFFFFF)
        if len(crashes) > 5:  # crashing over and over: stop instead of looping forever
            log.error("EV desktop keeps crashing; giving up")
            return
        time.sleep(3)


def main() -> None:
    HOME_DIR.mkdir(exist_ok=True)
    logging.basicConfig(
        filename=HOME_DIR / "desktop.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # no line per 4-second poll
    if sys.platform == "win32":
        if "--child" not in sys.argv:
            watchdog()
            return
        # One copy only (a second one would answer every question twice).
        ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\EvDesktop")
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            if "--open" in sys.argv:  # already running: the shortcut just opens the window
                open_hud()
                time.sleep(3)
            return
        try:  # draw the orb at real pixels (sharp) instead of letting Windows stretch it
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
    else:
        import fcntl

        lock_path = HOME_DIR / "ev_desktop.lock"
        _lock_fh = open(lock_path, "w")  # noqa: SIM115 -- held for process lifetime
        try:
            fcntl.flock(_lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if "--open" in sys.argv:
                open_hud()
            return
    load_env()
    open_hud()  # always show the window with the orb, also after a restart
    try:
        EvApp().run()
    except Exception:
        log.exception("EV desktop crashed")
        raise


if __name__ == "__main__":
    if "--check" in sys.argv:  # quick self-check, no mic or tray
        assert (
            _WAKE_PREFIX.sub("", "Hey EV, what's the time?").strip()
            == "what's the time?"
        )
        assert (
            _WAKE_ANY.search("Hey Evie, open Safari")
            and _WAKE_ANY.search("hey e v")
            and not _WAKE_ANY.search("ev")
            and not _WAKE_ANY.search("turn on the tv")
        )
        assert _HALLUCINATION.match("Thank you.") and not _HALLUCINATION.match(
            "thank you for the help"
        )
        assert _STOP.match("stop") and not _STOP.match("stop the music")
        print("mic:", pick_mic(""), list_mics())
        print("desktop checks ok")
    else:
        main()
