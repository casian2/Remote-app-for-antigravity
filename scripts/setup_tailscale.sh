#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${PORT:-8765}"
cd "$REPO_DIR"

echo "=== [1/5] Ensure Python virtualenv is ready ==="
if [ ! -x ".venv/bin/python" ]; then
  PYTHON_BIN="${PYTHON_BIN:-$(command -v python3)}"
  "$PYTHON_BIN" -m venv .venv
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt
fi

echo ""
echo "=== [2/5] Install Tailscale (if not already installed) ==="
if ! command -v tailscale >/dev/null 2>&1; then
  curl -fsSL https://tailscale.com/install.sh | sh
else
  echo "Tailscale already installed: $(tailscale version | head -n 1)"
fi

echo ""
echo "=== [3/5] Sign in to Tailscale (use the SAME account as on your iPhone) ==="
sudo tailscale up --operator="$USER"

echo ""
echo "=== [4/5] Enable permanent private HTTPS (tailscale serve -> 127.0.0.1:${PORT}) ==="
echo "(If Tailscale asks you to enable MagicDNS / HTTPS Certificates / Serve in your Admin Console,"
echo " open the URL it prints, enable it once, and re-run this script.)"
tailscale serve --bg "http://127.0.0.1:${PORT}"

echo ""
echo "=== [5/5] Enable background service & print permanent iPhone QR code ==="
pkill -x cloudflared 2>/dev/null || true
if command -v systemctl >/dev/null 2>&1; then
  "$REPO_DIR/scripts/install_autostart.sh"
  systemctl --user restart agy-remote.service
  sleep 1.5
else
  echo "[Note] systemd not detected — start the bridge manually with: ./start.sh --no-qr"
fi

"$REPO_DIR/.venv/bin/python" - <<'PY'
import qrcode
from bridge.config import ConfigManager, detect_network_addresses, build_pairing_urls

cfg = ConfigManager().config
net = detect_network_addresses(cfg.port)
url = net.get("tailscale_https_url") or net["primary_url"]
urls = build_pairing_urls(url, cfg.pairing_code)

print("\n" + "=" * 68)
print("  AgyRemote • Permanent Tailscale HTTPS Ready for iPhone!")
print("=" * 68)
print(f"  Tailscale HTTPS : {url}")
print(f"  Auto-Pair Link  : {urls['web_pair_url']}")
print(f"  Manual Code     : {cfg.pairing_code}")
print(f"  Desktop QR Page : http://127.0.0.1:{cfg.port}/pair")
print("-" * 68)
qr = qrcode.QRCode(border=1)
qr.add_data(urls["web_pair_url"])
qr.make(fit=True)
qr.print_ascii(invert=True)
print("=" * 68 + "\n")
PY
