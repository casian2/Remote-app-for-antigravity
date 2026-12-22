#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT_FILE="$UNIT_DIR/agy-remote.service"

mkdir -p "$UNIT_DIR"

cat > "$UNIT_FILE" <<EOF
[Unit]
Description=AgyRemote Bridge (Bedside iOS Companion for Antigravity)
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$REPO_DIR
ExecStart=$REPO_DIR/.venv/bin/python -m bridge --no-qr
Restart=on-failure
RestartSec=3
TimeoutStopSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable agy-remote.service

echo "[OK] Installed and enabled $UNIT_FILE"
echo "Commands:"
echo "  systemctl --user status agy-remote.service"
echo "  systemctl --user restart agy-remote.service"
echo "  systemctl --user stop agy-remote.service"
echo "  journalctl --user -u agy-remote.service -f"
