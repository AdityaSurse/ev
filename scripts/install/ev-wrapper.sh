#!/usr/bin/env bash
# ev-wrapper.sh — symlinked to ~/.local/bin/ev.
# Activates the managed venv and execs the real ev CLI.

OPENJARVIS_HOME="${OPENJARVIS_HOME:-$HOME/.openjarvis}"
VENV="$OPENJARVIS_HOME/.venv"

if [[ ! -d "$VENV" ]]; then
    echo "ev: venv not found at $VENV" >&2
    echo "Re-run the installer: curl -fsSL https://codeWithNitish01.github.io/EV/install.sh | bash" >&2
    exit 1
fi

exec "$VENV/bin/ev" "$@"
