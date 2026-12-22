#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x ".venv/bin/cloudflared" ]; then
  ARCH="$(uname -m)"
  BIN="cloudflared-linux-amd64"
  [ "$ARCH" != "x86_64" ] && BIN="cloudflared-linux-arm64"
  echo "[AgyRemote] Downloading cloudflared..."
  mkdir -p .venv/bin
  curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/${BIN}" -o .venv/bin/cloudflared
  chmod +x .venv/bin/cloudflared
fi

./start.sh --no-qr &
BRIDGE_PID=$!
trap 'kill $BRIDGE_PID 2>/dev/null || true' EXIT

sleep 2
echo "[AgyRemote] Starting Cloudflare HTTPS Tunnel (required for iOS Safari Web Push)..."
exec .venv/bin/cloudflared tunnel --url http://127.0.0.1:8765 --no-autoupdate
