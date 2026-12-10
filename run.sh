#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/ytmgnome/venv"

if [ ! -x "$VENV_DIR/bin/python" ]; then
    echo "Eerste keer opstarten: Python omgeving aanmaken in $VENV_DIR..."
    mkdir -p "$(dirname "$VENV_DIR")"
    python3 -m venv --system-site-packages "$VENV_DIR"
    "$VENV_DIR/bin/pip" install --quiet -r "$PROJECT_DIR/requirements.txt"
fi

export PYTHONPATH="$PROJECT_DIR${PYTHONPATH:+:$PYTHONPATH}"
exec "$VENV_DIR/bin/python" -m ytmgnome "$@"
