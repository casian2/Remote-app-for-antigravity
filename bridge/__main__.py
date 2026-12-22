from __future__ import annotations

import argparse
import logging
import os
import re
import sys

import uvicorn

from .app import create_app
from .config import ConfigManager, build_pairing_urls, detect_network_addresses

_TOKEN_QS_RE = re.compile(r"([?&]token=)[^&\s\"']+", re.IGNORECASE)


class _RedactTokenFilter(logging.Filter):
    """Prevents Bearer/query tokens from appearing in uvicorn access and error logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "token=" in record.msg:
            record.msg = _TOKEN_QS_RE.sub(r"\1***", record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    _TOKEN_QS_RE.sub(r"\1***", a) if isinstance(a, str) and "token=" in a else a
                    for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: (_TOKEN_QS_RE.sub(r"\1***", v) if isinstance(v, str) and "token=" in v else v)
                    for k, v in record.args.items()
                }
        return True


def print_banner(host: str, port: int) -> None:
    cfg_mgr = ConfigManager()
    cfg = cfg_mgr.config
    net = detect_network_addresses(port)
    urls = build_pairing_urls(net["primary_url"], cfg.pairing_code)

    print("\n" + "=" * 64)
    print("  AgyRemote Bridge • Bedside iOS Companion for Antigravity")
    print("=" * 64)
    print(f"  Machine       : {cfg.machine_name}")
    print(f"  LAN URL       : {net['primary_url']}")
    if net.get("tailscale_url"):
        print(f"  Tailscale URL : {net['tailscale_url']}")
    print(f"  Desktop QR UI : http://127.0.0.1:{port}/pair")
    print(f"  Pairing Code  : {cfg.pairing_code}")
    print(f"  Bedside Mode  : {'ON' if cfg.bedside_mode else 'OFF'} (toggle anytime from iPhone)")
    print("-" * 64)
    print("  Scan with iPhone Camera (opens Safari PWA paired automatically):")
    try:
        import qrcode

        qr = qrcode.QRCode(border=1)
        qr.add_data(urls["web_pair_url"])
        qr.make(fit=True)
        qr.print_ascii(invert=True)
    except Exception:
        print(f"  Open on iPhone: {urls['web_pair_url']}")
    print("=" * 64 + "\n", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run AgyRemote Bridge server")
    parser.add_argument("--host", default=os.environ.get("AGY_REMOTE_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("AGY_REMOTE_PORT", "8765")))
    parser.add_argument("--no-qr", action="store_true", help="Skip terminal QR banner")
    args = parser.parse_args()

    cfg_mgr = ConfigManager()
    if cfg_mgr.config.port != args.port:
        cfg_mgr.config.port = args.port
        cfg_mgr.save()

    if not args.no_qr:
        print_banner(args.host, args.port)

    app = create_app()
    token_filter = _RedactTokenFilter()
    logging.getLogger("uvicorn.access").addFilter(token_filter)
    logging.getLogger("uvicorn.error").addFilter(token_filter)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info", timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
