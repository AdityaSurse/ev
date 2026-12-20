#!/bin/zsh
# EV macOS launcher: double-click in Finder or run `make start`.
set -e

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$REPO_DIR"

# Verify external disk / repo directory is mounted and accessible
if [ ! -d "$REPO_DIR/src/ev" ]; then
  echo "EV directory not found at $REPO_DIR — is the external disk mounted?"
  exit 1
fi

# Load cache env vars (OLLAMA_MODELS, HF_HOME, UV_CACHE_DIR, npm_config_cache, PLAYWRIGHT_BROWSERS_PATH, EV_HOME)
if [ -f "$HOME/.zshrc" ]; then
  source "$HOME/.zshrc" >/dev/null 2>&1 || true
fi

# Start Ollama if it is installed and not already running
if ! pgrep -x "Ollama" >/dev/null 2>&1 && ! pgrep -x "ollama" >/dev/null 2>&1; then
  if [ -d "/Applications/Ollama.app" ]; then
    open -a Ollama
    sleep 2
  elif command -v ollama >/dev/null 2>&1; then
    nohup ollama serve >/dev/null 2>&1 &
    sleep 2
  fi
fi

# Prefer UV_PROJECT_ENVIRONMENT if set, else repo .venv
if [ -n "${UV_PROJECT_ENVIRONMENT:-}" ] && [ -x "$UV_PROJECT_ENVIRONMENT/bin/python" ]; then
  PY="$UV_PROJECT_ENVIRONMENT/bin/python"
else
  PY="$REPO_DIR/.venv/bin/python"
fi

if [ ! -x "$PY" ]; then
  echo "Python venv not found at $PY. Run uv sync first."
  exit 1
fi

exec "$PY" -m ev.ev_desktop --open
