<div align="center">

# EV

### Talk to your Mac. It answers. Then it does the work.

[![License](https://img.shields.io/badge/license-Apache%202.0-0A84FF)](LICENSE)
[![Platform](https://img.shields.io/badge/macOS-13%2B-0B1E3F)](#requirements)
[![Local-only](https://img.shields.io/badge/servers-127.0.0.1%20only-5AC8FA)](#privacy)
[![Port Status](https://img.shields.io/badge/port-Phase%206%20of%207-0A84FF)](#port-status)

[What EV is](#what-ev-is) · [Requirements](#requirements) · [Install](#install) · [Permissions](#macos-permissions) · [What you can say](#what-you-can-say) · [Architecture](#a-architecture) · [Privacy](#privacy) · [Port status](#port-status)

</div>

---

## What EV is

**EV** is a macOS-only voice assistant with **Pilot** mode — an AI that drives your Mac with real clicks and keystrokes.

Wake it with **"Hey EV"**. Ask a question and it answers out loud in a second or two. Say **"pilot mode"** and it reads the active window's Accessibility tree, plans one command per line, and clicks the real buttons for you. The visual theme moves from OpenUltron's red to a **blue** palette (`#0A84FF`, `#5AC8FA`, `#0B1E3F`, `#E6F2FF`).

### Based on

EV is a macOS port and fork of **[OpenUltron](https://github.com/codeWithNitish01/OpenUltron)**, which itself is built on Stanford's **[OpenJarvis](https://github.com/open-jarvis/OpenJarvis)** (Apache License 2.0, Hazy Research & Scaling Intelligence Lab, arXiv:2605.17172). Both [LICENSE](LICENSE) and [NOTICE](NOTICE) are kept untouched in this repository.

- **OpenJarvis** provides the core agent framework, inference engine layer, tools, memory backends, skills, CLI, and base server/UI.
- **OpenUltron** added the voice assistant layer, offline wake word, Voice ID, OmniRoute free-model routing, Pilot mode, holographic HUD, and desktop orb.
- **Voice ID** uses the local [WeSpeaker](https://github.com/wenet-e2e/wespeaker) ResNet34 speaker model (CC BY 4.0) via `onnxruntime`.
- **Pilot's** one-command-per-line design was inspired by [Freefall](https://github.com/walidboulanouar/freefall) (MIT).

> **Note:** EV is in **Phase 6 of 7** (see [Port status](#port-status)). README, rename (`ev`, `"Hey EV"`, `EV_HOME`), the blue theme, macOS desktop control, Cocoa orb/menu bar/Pilot overlays, and macOS system controls/voice/LaunchAgent/launcher are in place; first-run permissions flow and test suite arrive in Phase 7.

---

## Requirements

| Requirement | Details |
|---|---|
| OS | **macOS 13 (Ventura) or newer** |
| CPU | **Apple Silicon** (M1–M4) or **Intel** (`x86_64`) |
| Python | **3.11 – 3.13** |
| Package manager | **[uv](https://docs.astral.sh/uv/getting-started/installation/)** |
| JavaScript runtime | **[Node.js 22+](https://nodejs.org)** (for the HUD frontend and OmniRoute) |
| Local LLM | **[Ollama](https://ollama.com/download)** (local fallback + local vision) |
| Audio | **A microphone** (built-in or external) |

> **No Xcode, no Swift, and no Rust are needed.** EV targets pure Python (with `pyobjc` / Quartz bindings on macOS) and Node.js. Skip `--group desktop-native` when syncing dependencies.

---

## Install

All large model weights, browser binaries, package caches, and EV state can live on an **external disk** so your internal SSD stays clean.

### 1. Point all caches and EV state to your external disk

Replace `/Volumes/ExternalDisk/ev-cache` with the path on your external drive. Add these exports to `~/.zshrc` so every terminal session picks them up:

```bash
export EV_EXTERNAL_ROOT="/Volumes/ExternalDisk/ev-cache"

export OLLAMA_MODELS="$EV_EXTERNAL_ROOT/ollama-models"
export HF_HOME="$EV_EXTERNAL_ROOT/huggingface"
export UV_CACHE_DIR="$EV_EXTERNAL_ROOT/uv-cache"
export npm_config_cache="$EV_EXTERNAL_ROOT/npm-cache"
export PLAYWRIGHT_BROWSERS_PATH="$EV_EXTERNAL_ROOT/playwright-browsers"
export EV_HOME="$EV_EXTERNAL_ROOT/ev-home"

mkdir -p "$OLLAMA_MODELS" "$HF_HOME" "$UV_CACHE_DIR" "$npm_config_cache" "$PLAYWRIGHT_BROWSERS_PATH" "$EV_HOME"
```

### 2. Clone and install Python + frontend dependencies

```bash
git clone <your-ev-repo-url> ev
cd ev

uv sync --extra desktop --extra voice --extra ev-desktop --extra browser
cd frontend && npm install && cd ..
```

*(Optional, for browser automation)* Install Playwright's browser into `PLAYWRIGHT_BROWSERS_PATH`:

```bash
uv run playwright install chromium
```

### 3. Pull the local fallback model (Ollama)

With `OLLAMA_MODELS` exported, start Ollama and pull the default local model (used for offline fallback and local `"what's on my screen"` vision):

```bash
ollama pull qwen3.5:2b
```

Verify it responds:

```bash
ollama run qwen3.5:2b "Say hi in five words"
```

### 4. Set up free cloud routing (OmniRoute)

OmniRoute runs locally on `127.0.0.1:20128` and routes requests across free NVIDIA and OpenRouter models with automatic failover:

```bash
npm install -g omniroute
OMNIROUTE_SERVER_HOST=127.0.0.1 omniroute --no-open
```

1. Set a stable `STORAGE_ENCRYPTION_KEY` in `~/.omniroute/.env` (for example, output of `openssl rand -hex 32`) so saved keys survive restarts.
2. Open **http://127.0.0.1:20128** in your browser.
3. Add a free **NVIDIA** API key (`nvapi-...` from [build.nvidia.com](https://build.nvidia.com)) and optionally a free **OpenRouter** key (`sk-or-...` from [openrouter.ai](https://openrouter.ai)).
4. Create a combo named **`ev-free`** with NVIDIA Nemotron fast models first and OpenRouter `:free` models second.
5. Leave client API-key auth **off** for local-only calls from `127.0.0.1`.

### 5. Create your keys file

Config lives under `$EV_HOME` (falling back to `$OPENJARVIS_HOME`, then `~/.openjarvis`). Put your keys in `$EV_HOME/cloud-keys.env`:

```ini
NVIDIA_API_KEY=nvapi-xxxxxxxx
OPENROUTER_API_KEY=sk-or-xxxxxxxx

# Optional
GMAIL_ADDRESS=
GMAIL_APP_PASSWORD=
GOOGLE_CALENDAR_ICS=
TELEGRAM_BOT_TOKEN=
OMNIROUTE_LOCAL_FALLBACK=qwen3.5:2b
```

### 6. Run the server and HUD

Start the server and HUD:

```bash
uv run ev gui
```

Then open **http://localhost:5173/ev**. The macOS desktop orb and `LaunchAgent` autostart arrive in Phases 5 and 6.

---

## macOS Permissions

EV runs entirely on your Mac and requests four standard macOS permissions under **System Settings → Privacy & Security**:

| Permission | Why EV needs it |
|---|---|
| **Microphone** | Captures audio locally for the `"Hey EV"` wake word, `faster-whisper` speech-to-text, and Voice ID verification. |
| **Accessibility** | Lets Pilot read the active window's `AXUIElement` tree, emit real `Quartz CGEvent` clicks and keystrokes, and detect double-Esc aborts. |
| **Screen Recording** | Captures the front window for `"what's on my screen"` (local Ollama vision model) and for rare unlabelled-icon lookups in Pilot mode. |
| **Automation** | Allows EV to send Apple Events (via `NSWorkspace` / scripting) to open, switch, and control macOS apps like Finder, Calculator, Music, and browsers. |

See [Diagram E: First-run permissions flow](#e-first-run-permissions-flow) for how EV checks and opens the exact System Settings pane on first launch.

---

## What You Can Say

Wake EV with **"Hey EV"**. Say **"pilot mode"** whenever you want EV to operate the active app or browser with real clicks.

| You say | What happens |
|---|---|
| *"Hey EV, what's the weather?"* | Checks the forecast and answers out loud. |
| *"Hey EV, remind me to call Mom at 7."* | Saves the reminder and notifies you at 7. |
| *"Hey EV, what's on my screen?"* | A **local** vision model inspects the front window and explains it. The screenshot never leaves your Mac. |
| *"Hey EV, any new mail from my boss?"* | Reads Gmail and can draft a reply. Never sends email on its own. |
| *"Hey EV, pilot mode. open Calculator and add 12 and 30"* | Opens Calculator, reads its Accessibility tree, and clicks `1`, `2`, `+`, `3`, `0`, `=` with real `CGEvent` clicks to get `42`. |

---

## How EV Works

### A. Architecture

Everything runs locally on `127.0.0.1` except outbound LLM requests routed through OmniRoute (with Ollama as the local fallback). The floating orb window and browser HUD connect directly to the EV server.

```mermaid
flowchart LR
    classDef primary fill:#0A84FF,stroke:#5AC8FA,color:#E6F2FF,stroke-width:2px
    classDef accent fill:#5AC8FA,stroke:#0A84FF,color:#0B1E3F,stroke-width:2px
    classDef dark fill:#0B1E3F,stroke:#0A84FF,color:#E6F2FF,stroke-width:1.5px

    subgraph sg_audio_in ["Audio Input (Local)"]
        direction TB
        mic("Microphone"):::accent
        wake("openWakeWord 'Hey EV'"):::dark
        stt("faster-whisper STT"):::dark
        vid("Voice ID Check"):::dark
        mic --> wake --> stt --> vid
    end

    subgraph sg_core ["EV Local Core (127.0.0.1)"]
        direction TB
        srv("EV Server (127.0.0.1:8000)"):::primary
        orb("Orb Window (NSWindow)"):::accent
        hud("Browser HUD (localhost:5173)"):::accent
        tools("Tools / Pilot / macOS Actions"):::dark
        srv --- orb
        srv --- hud
        srv --> tools
    end

    subgraph sg_llm ["Model Routing"]
        direction TB
        omni("OmniRoute (127.0.0.1:20128)"):::primary
        cloud("NVIDIA / OpenRouter Free Models"):::dark
        ollama("Ollama Local Fallback (127.0.0.1:11434)"):::dark
        omni --> cloud
    end

    subgraph sg_audio_out ["Audio Output (Local)"]
        direction TB
        tts("edge-tts / macOS 'say'"):::dark
        spk("Speaker"):::accent
        tts --> spk
    end

    vid --> srv
    srv --> omni
    srv -.->|"Local fallback"| ollama
    cloud --> srv
    ollama --> srv
    tools --> tts

    style sg_audio_in fill:#0B1E3F,stroke:#5AC8FA,color:#E6F2FF,stroke-width:1.5px
    style sg_core fill:#0B1E3F,stroke:#5AC8FA,color:#E6F2FF,stroke-width:1.5px
    style sg_llm fill:#0B1E3F,stroke:#5AC8FA,color:#E6F2FF,stroke-width:1.5px
    style sg_audio_out fill:#0B1E3F,stroke:#5AC8FA,color:#E6F2FF,stroke-width:1.5px
```

### B. Voice Request Lifecycle

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'primaryColor': '#0B1E3F', 'primaryTextColor': '#E6F2FF', 'primaryBorderColor': '#0A84FF', 'lineColor': '#5AC8FA', 'actorBkg': '#0B1E3F', 'actorBorder': '#0A84FF', 'actorTextColor': '#E6F2FF', 'actorLineColor': '#5AC8FA', 'signalColor': '#0A84FF', 'signalTextColor': '#0A84FF', 'labelBoxBkgColor': '#0B1E3F', 'labelBoxBorderColor': '#0A84FF', 'labelTextColor': '#E6F2FF', 'loopTextColor': '#0A84FF', 'noteBkgColor': '#0A84FF', 'noteTextColor': '#E6F2FF', 'noteBorderColor': '#5AC8FA', 'activationBkgColor': '#5AC8FA', 'activationBorderColor': '#0A84FF', 'sequenceNumberColor': '#E6F2FF'}}}%%
sequenceDiagram
    autonumber
    participant User as user
    participant Orb as orb
    participant STT as STT (faster-whisper)
    participant Brain as brain (EV Server)
    participant Tool as tool
    participant TTS as TTS (edge-tts / say)

    User->>Orb: Says "Hey EV" + request
    activate Orb
    Orb->>STT: Stream audio locally
    activate STT
    STT-->>Orb: Transcript + Voice ID OK
    deactivate STT
    Orb->>Brain: Send text (127.0.0.1:8000)
    activate Brain
    opt Tool or Pilot action needed
        Brain->>Tool: Execute tool call
        activate Tool
        Tool-->>Brain: Scrubbed result
        deactivate Tool
    end
    Brain-->>Orb: Reply text
    deactivate Brain
    Orb->>TTS: Synthesize speech
    activate TTS
    TTS-->>User: Play spoken answer
    deactivate TTS
    deactivate Orb
```

### C. Pilot Loop

Pilot inspects the front window through macOS Accessibility, streams one action per line, pauses before risky actions, stops immediately if you press **Esc twice** or move the mouse, and asks **"keep going?"** after 8 screens.

```mermaid
flowchart TD
    classDef primary fill:#0A84FF,stroke:#5AC8FA,color:#E6F2FF,stroke-width:2px
    classDef accent fill:#5AC8FA,stroke:#0A84FF,color:#0B1E3F,stroke-width:2px
    classDef dark fill:#0B1E3F,stroke:#0A84FF,color:#E6F2FF,stroke-width:1.5px

    start(["Start Pilot Request"]):::accent

    subgraph sg_read ["1. Read Front Window"]
        direction TB
        ax("Read Accessibility tree of front window"):::dark
        num("Number interactive elements"):::dark
        send("Send element names to model"):::primary
        ax --> num --> send
    end

    subgraph sg_exec ["2. Stream and Run Commands"]
        direction TB
        stream("Model streams one command per line"):::primary
        esc{"Esc twice or mouse moved?"}:::accent
        risk{"Risky action? (delete, send, buy, install)"}:::accent
        ask_yes("Ask user 'yes' first"):::dark
        approved{"User said 'yes'?"}:::accent
        run("Run real CGEvent click / keypress"):::primary
        stream --> esc
        esc -->|"No"| risk
        risk -->|"Yes"| ask_yes --> approved
        risk -->|"No"| run
        approved -->|"Yes"| run
    end

    subgraph sg_guard ["3. Screen Limit Check"]
        direction TB
        limit{"Max 8 screens reached?"}:::accent
        ask_keep("Ask 'keep going?'"):::dark
        cont{"Keep going?"}:::accent
        limit -->|"Yes"| ask_keep --> cont
    end

    stop(["Stop Pilot"]):::dark
    done(["Task Complete"]):::accent

    start --> ax
    send --> stream
    esc -->|"Yes"| stop
    approved -->|"No"| stop
    run -->|"Next command line"| stream
    run -->|"Next screen"| limit
    run -->|"Goal done"| done
    limit -->|"No"| ax
    cont -->|"Yes"| ax
    cont -->|"No"| stop

    style sg_read fill:#0B1E3F,stroke:#5AC8FA,color:#E6F2FF,stroke-width:1.5px
    style sg_exec fill:#0B1E3F,stroke:#5AC8FA,color:#E6F2FF,stroke-width:1.5px
    style sg_guard fill:#0B1E3F,stroke:#5AC8FA,color:#E6F2FF,stroke-width:1.5px
```

### D. Windows-to-macOS Mapping

Every Windows-only API from OpenUltron maps directly to a native macOS replacement used in EV:

```mermaid
flowchart LR
    classDef primary fill:#0A84FF,stroke:#5AC8FA,color:#E6F2FF,stroke-width:2px
    classDef accent fill:#5AC8FA,stroke:#0A84FF,color:#0B1E3F,stroke-width:2px
    classDef dark fill:#0B1E3F,stroke:#0A84FF,color:#E6F2FF,stroke-width:1.5px

    subgraph sg_win ["Windows (OpenUltron)"]
        direction TB
        w1("UI Automation"):::dark
        w2("user32 SendInput"):::dark
        w3("layered window"):::dark
        w4("SAPI"):::dark
        w5("winreg Run key"):::dark
        w6("GetForegroundWindow"):::dark
    end

    subgraph sg_mac ["macOS (EV)"]
        direction TB
        m1("AXUIElement via pyobjc"):::primary
        m2("Quartz CGEvent"):::primary
        m3("borderless NSWindow"):::primary
        m4("say"):::primary
        m5("LaunchAgent plist"):::primary
        m6("NSWorkspace"):::primary
    end

    w1 --> m1
    w2 --> m2
    w3 --> m3
    w4 --> m4
    w5 --> m5
    w6 --> m6

    style sg_win fill:#0B1E3F,stroke:#5AC8FA,color:#E6F2FF,stroke-width:1.5px
    style sg_mac fill:#0B1E3F,stroke:#5AC8FA,color:#E6F2FF,stroke-width:1.5px
```

### E. First-Run Permissions Flow

```mermaid
flowchart TD
    classDef primary fill:#0A84FF,stroke:#5AC8FA,color:#E6F2FF,stroke-width:2px
    classDef accent fill:#5AC8FA,stroke:#0A84FF,color:#0B1E3F,stroke-width:2px
    classDef dark fill:#0B1E3F,stroke:#0A84FF,color:#E6F2FF,stroke-width:1.5px

    start(["First Run Setup"]):::accent

    subgraph sg_checks ["Check Each Permission"]
        direction TB
        p1("Microphone"):::dark
        p2("Accessibility"):::dark
        p3("Screen Recording"):::dark
        p4("Automation"):::dark
        p1 --> p2 --> p3 --> p4
    end

    check{"Any permission missing?"}:::accent

    subgraph sg_fix ["Grant Missing Permission"]
        direction TB
        open("Open right System Settings pane"):::primary
        wait("Wait for user toggle"):::dark
        recheck("Re-check permissions"):::primary
        open --> wait --> recheck
    end

    ready(["Ready"]):::accent

    start --> p1
    p4 --> check
    check -->|"Yes"| open
    recheck --> check
    check -->|"No"| ready

    style sg_checks fill:#0B1E3F,stroke:#5AC8FA,color:#E6F2FF,stroke-width:1.5px
    style sg_fix fill:#0B1E3F,stroke:#5AC8FA,color:#E6F2FF,stroke-width:1.5px
```

---

## Privacy

- **Loopback only:** EV Server (`127.0.0.1:8000`), OmniRoute (`127.0.0.1:20128`), and Ollama (`127.0.0.1:11434`) bind exclusively to `127.0.0.1`. Upstream telemetry is disabled.
- **Voice stays local:** `openWakeWord` (`"Hey EV"`), `faster-whisper` speech-to-text, and the `WeSpeaker` Voice ID voiceprint all run locally on your Mac. Raw microphone audio is never uploaded.
- **Local screen reading:** `"what's on my screen"` uses your local Ollama vision model; those screenshots never leave your Mac.
- **Secret scrubbing:** API keys, one-time codes, and card numbers are scrubbed before any prompt is sent to a cloud model.
- **Pilot guardrails:** Pilot sends element **names** as text. Only when an icon has no Accessibility label does it capture one window image for a vision model — never while a password field is visible. Pilot asks before destructive actions (delete, send, buy, install) and refuses to type passwords or card numbers.
- **Security details:** See [SECURITY-ASSESSMENT.md](SECURITY-ASSESSMENT.md).

---

## Port Status

- [x] **Phase 1:** README rewrite (EV branding, macOS setup, external disk caches, 5 Mermaid diagrams)
- [x] **Phase 2:** Rename (`ev`, wake phrase `"Hey EV"`, `EV_HOME`, `EV_*` env vars with `ULTRON_*` fallback)
- [x] **Phase 3:** Blue theme (`#0A84FF` / `#0060DF` / `#5AC8FA` / `#E6F2FF` / `#050B18` / `#0B1E3F`, amber `#FF9F0A` errors)
- [x] **Phase 4:** macOS screen reading and clicks (`AXUIElement` via `pyobjc`, `Quartz CGEvent`, `NSWorkspace`)
- [x] **Phase 5:** Pilot overlay + orb (borderless `NSWindow` / `NSPanel`, `NSStatusItem` menu bar)
- [x] **Phase 6:** System controls + voice (`say`) + autostart (`LaunchAgent` plist) + `Start EV.command`
- [ ] **Phase 7:** Permissions flow + tests

---

## Credits & License

- **OpenUltron:** [github.com/codeWithNitish01/OpenUltron](https://github.com/codeWithNitish01/OpenUltron)
- **OpenJarvis:** [github.com/open-jarvis/OpenJarvis](https://github.com/open-jarvis/OpenJarvis) (Stanford Hazy Research & Scaling Intelligence Lab)
- **License:** [Apache License 2.0](LICENSE) — see [NOTICE](NOTICE) for full upstream attribution.
