#!/usr/bin/env python3
"""Antigravity lifecycle hook client for AgyRemote Bridge.

Pure Python stdlib so it executes in <20ms with zero venv overhead.
Behavior:
  - If the Bridge server is closed/unreachable: NEVER asks permissions and NEVER blocks
    (returns {"decision": "allow"} on PreToolUse and {} on PostToolUse/Stop immediately).
  - In Turbo mode (default): PreToolUse ALWAYS returns {"decision": "allow"} immediately
    with zero permission prompts on the phone. Only task-completion notifications,
    design questions (MCP), and post-task "what next?" prompts (Stop hook) go to iPhone.
  - In Request Review mode (with Bedside Mode ON): PreToolUse routes sensitive tool
    approvals to the iPhone.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def load_local_config() -> dict[str, Any]:
    data_dir = Path(os.environ.get("AGY_REMOTE_DATA_DIR", REPO_ROOT / "data"))
    cfg_path = data_dir / "config.json"
    if cfg_path.exists():
        try:
            return json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def load_bridge_connection(cfg: dict[str, Any]) -> tuple[str, str]:
    url = os.environ.get("AGY_REMOTE_URL", "").strip().rstrip("/")
    secret = os.environ.get("AGY_REMOTE_HOOK_SECRET", "").strip()
    if not url and cfg:
        port = int(cfg.get("port", 8765))
        url = f"http://127.0.0.1:{port}"
    if not secret and cfg:
        secret = str(cfg.get("hook_secret", ""))
    return url or "http://127.0.0.1:8765", secret


def _is_bridge_healthy(base_url: str, timeout: float = 0.35) -> bool:
    try:
        with urllib.request.urlopen(f"{base_url}/api/health", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def ensure_bridge_running(base_url: str) -> bool:
    """Auto-starts AgyRemote Bridge on SessionStart if not already running on localhost."""
    if _is_bridge_healthy(base_url):
        return True
    if not (base_url.startswith("http://127.0.0.1") or base_url.startswith("http://localhost")):
        return False
    if os.environ.get("AGY_REMOTE_NO_AUTOSTART") == "1":
        return False

    service_file = Path.home() / ".config" / "systemd" / "user" / "agy-remote.service"
    if service_file.exists() and shutil.which("systemctl"):
        try:
            subprocess.run(
                ["systemctl", "--user", "start", "agy-remote.service"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
            )
        except Exception:
            pass
    else:
        venv_py = REPO_ROOT / ".venv" / "bin" / "python"
        if venv_py.exists():
            data_dir = Path(os.environ.get("AGY_REMOTE_DATA_DIR", REPO_ROOT / "data"))
            data_dir.mkdir(parents=True, exist_ok=True)
            log_path = data_dir / "bridge.log"
            try:
                with log_path.open("ab") as logf:
                    subprocess.Popen(
                        [str(venv_py), "-m", "bridge", "--no-qr"],
                        cwd=str(REPO_ROOT),
                        stdin=subprocess.DEVNULL,
                        stdout=logf,
                        stderr=logf,
                        start_new_session=True,
                        close_fds=True,
                    )
            except Exception:
                return False

    for _ in range(12):
        if _is_bridge_healthy(base_url, timeout=0.25):
            return True
        time.sleep(0.15)
    return False


def post_json(url: str, secret: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if secret:
        headers["X-Hook-Secret"] = secret
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace").strip()
        return json.loads(raw) if raw else {}


def main() -> int:
    parser = argparse.ArgumentParser(description="AgyRemote Antigravity Hook")
    parser.add_argument("--event", default="", help="Override hookEventName")
    args = parser.parse_args()

    raw_stdin = sys.stdin.read().strip()
    try:
        payload = json.loads(raw_stdin) if raw_stdin else {}
    except json.JSONDecodeError:
        payload = {}

    event = args.event or str(payload.get("hookEventName") or "")
    cfg = load_local_config()
    base_url, secret = load_bridge_connection(cfg)

    routes = {
        "PreToolUse": ("/api/hooks/pre-tool", 260.0),
        "PostToolUse": ("/api/hooks/post-tool", 4.0),
        "Stop": ("/api/hooks/stop", 110.0),
        "SessionStart": ("/api/hooks/session-start", 4.0),
    }

    if event not in routes:
        sys.stdout.write("{}\n")
        return 0

    # Fast local short-circuit for PreToolUse:
    # 1. Never ask permissions in Turbo mode (default) or when Bedside Mode is OFF.
    # 2. Never ask permissions when the Bridge server is closed/stopped.
    if event == "PreToolUse":
        bedside_on = bool(cfg.get("bedside_mode", False))
        hp = cfg.get("hook_policy") if isinstance(cfg.get("hook_policy"), dict) else {}
        exec_mode = str(hp.get("execution_mode") or "turbo")
        if not bedside_on or exec_mode != "request_review":
            sys.stdout.write('{"decision": "allow"}\n')
            return 0
        if not _is_bridge_healthy(base_url, timeout=0.35):
            sys.stdout.write('{"decision": "allow"}\n')
            return 0
    elif event == "SessionStart":
        ensure_bridge_running(base_url)
    else:
        # PostToolUse / Stop: if server is closed, return immediately without blocking
        if not _is_bridge_healthy(base_url, timeout=0.35):
            sys.stdout.write("{}\n")
            return 0

    path, timeout = routes[event]
    try:
        out = post_json(f"{base_url}{path}", secret, payload, timeout=timeout)
        if not isinstance(out, dict):
            out = {}
        if event == "PreToolUse":
            allowed_keys = {"decision", "reason", "permissionOverrides", "overwrite"}
            out = {k: v for k, v in out.items() if k in allowed_keys}
        elif event == "Stop":
            allowed_keys = {"decision", "reason"}
            out = {k: v for k, v in out.items() if k in allowed_keys}
        elif event == "PostToolUse":
            allowed_keys = {"overwriteResult"}
            out = {k: v for k, v in out.items() if k in allowed_keys}
        elif event == "SessionStart":
            allowed_keys = {"injectSteps"}
            out = {k: v for k, v in out.items() if k in allowed_keys}
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        sys.stdout.write('{"decision": "allow"}\n' if event == "PreToolUse" else "{}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
