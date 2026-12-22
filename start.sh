#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
  echo "[AgyRemote] Creating Python virtualenv..."
  PYTHON_BIN="${PYTHON_BIN:-$(command -v python3)}"
  if [ -z "$PYTHON_BIN" ] || [ ! -x "$PYTHON_BIN" ]; then
    echo "[AgyRemote] Error: python3 not found in PATH (requires Python 3.10+)." >&2
    exit 1
  fi
  "$PYTHON_BIN" -m venv .venv
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt
fi

exec .venv/bin/python -m bridge "$@"
