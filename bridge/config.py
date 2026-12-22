from __future__ import annotations

import base64
import json
import os
import secrets
import socket
import subprocess
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any
from urllib.parse import quote


BASE_DIR = Path(__file__).resolve().parent.parent


def get_data_dir() -> Path:
    env_dir = os.environ.get("AGY_REMOTE_DATA_DIR")
    if env_dir:
        d = Path(env_dir).expanduser().resolve()
    else:
        d = BASE_DIR / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _generate_vapid_keys() -> tuple[str, str]:
    """Generate an EC P-256 VAPID keypair (private PEM, urlsafe base64 public key)."""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        private_key = ec.generate_private_key(ec.SECP256R1())
        priv_pem = private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("utf-8")
        pub_raw = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.X962,
            format=serialization.PublicFormat.UncompressedPoint,
        )
        pub_b64 = base64.urlsafe_b64encode(pub_raw).rstrip(b"=").decode("ascii")
        return priv_pem, pub_b64
    except Exception:
        return "", ""


@dataclass
class HookPolicy:
    execution_mode: str = "turbo"  # "turbo" | "request_review"
    gate_tools: list[str] = field(
        default_factory=lambda: [
            "run_command",
            "write_file",
            "edit_file",
            "delete_file",
            "replace_file_content",
            "multi_replace_file_content",
            "send_command_input",
        ]
    )
    auto_allow_readonly_commands: bool = True
    strict_mode: bool = False
    permission_timeout_s: int = 240
    stop_hook_wait_s: int = 180
    stop_hook_enabled: bool = True
    timeout_fallback: str = "ask"  # "ask" | "deny"


@dataclass
class BridgeConfig:
    api_token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    hook_secret: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    pairing_code: str = field(default_factory=lambda: f"{secrets.randbelow(1_000_000):06d}")
    host: str = "0.0.0.0"
    port: int = 8765
    workspace_roots: list[str] = field(default_factory=lambda: _default_workspace_roots())
    brain_dirs: list[str] = field(default_factory=lambda: _default_brain_dirs())
    bedside_mode: bool = False
    hook_policy: HookPolicy = field(default_factory=HookPolicy)
    vapid_private_key: str = ""
    vapid_public_key: str = ""
    vapid_subject: str = "mailto:agyremote@example.com"
    machine_name: str = field(default_factory=socket.gethostname)

    def ensure_vapid(self) -> bool:
        if not self.vapid_private_key or not self.vapid_public_key:
            priv, pub = _generate_vapid_keys()
            if priv and pub:
                self.vapid_private_key = priv
                self.vapid_public_key = pub
                return True
        return False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BridgeConfig":
        hp_raw = data.get("hook_policy") or {}
        hp = HookPolicy(**{k: v for k, v in hp_raw.items() if k in HookPolicy.__dataclass_fields__})
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__ and k != "hook_policy"}
        return cls(hook_policy=hp, **valid)


def _default_workspace_roots() -> list[str]:
    env_roots = os.environ.get("AGY_REMOTE_WORKSPACE_ROOTS")
    if env_roots:
        return [str(Path(p).expanduser().resolve()) for p in env_roots.split(":") if p.strip()]
    home = Path.home().resolve()
    candidates = [
        BASE_DIR.parent,
        home / "projects",
        home / "Projects",
        home / "proiecte",
        home / "code",
        home / "dev",
        home / "workspace",
    ]
    roots: list[str] = []
    for c in candidates:
        try:
            resolved = c.resolve()
        except OSError:
            continue
        if resolved != home and resolved.is_dir() and str(resolved) not in roots:
            roots.append(str(resolved))
    return roots or [str(BASE_DIR)]


def _default_brain_dirs() -> list[str]:
    env_dirs = os.environ.get("AGY_REMOTE_BRAIN_DIRS")
    if env_dirs:
        return [str(Path(p).expanduser()) for p in env_dirs.split(":") if p.strip()]
    home = Path.home()
    dirs = [
        str(home / ".gemini" / "antigravity" / "brain"),
        str(home / ".gemini" / "antigravity-cli" / "brain"),
        str(home / ".gemini" / "antigravity-ide" / "brain"),
    ]
    snap_cli_brain = home / "snap" / "antigravity-cli" / "common" / ".gemini" / "antigravity-cli" / "brain"
    if snap_cli_brain.exists():
        dirs.append(str(snap_cli_brain))
    return dirs


class ConfigManager:
    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir or get_data_dir()
        self.config_path = self.data_dir / "config.json"
        self.config = self._load_or_create()

    def _load_or_create(self) -> BridgeConfig:
        if self.config_path.exists():
            try:
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                cfg = BridgeConfig.from_dict(raw)
                changed = cfg.ensure_vapid()
                if not os.environ.get("AGY_REMOTE_BRAIN_DIRS"):
                    snap_cli_brain = Path.home() / "snap" / "antigravity-cli" / "common" / ".gemini" / "antigravity-cli" / "brain"
                    if snap_cli_brain.exists() and str(snap_cli_brain) not in cfg.brain_dirs:
                        cfg.brain_dirs.append(str(snap_cli_brain))
                        changed = True
                if changed:
                    self._save(cfg)
                return cfg
            except Exception:
                pass
        cfg = BridgeConfig()
        cfg.ensure_vapid()
        self._save(cfg)
        return cfg

    def _save(self, cfg: BridgeConfig) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.config_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg.to_dict(), indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.config_path)

    def save(self) -> None:
        self._save(self.config)

    def rotate_pairing_code(self) -> str:
        self.config.pairing_code = f"{secrets.randbelow(1_000_000):06d}"
        self.save()
        return self.config.pairing_code

    def update_mode(
        self,
        bedside_mode: bool | None = None,
        execution_mode: str | None = None,
        strict_mode: bool | None = None,
        auto_allow_readonly_commands: bool | None = None,
        permission_timeout_s: int | None = None,
        stop_hook_wait_s: int | None = None,
        stop_hook_enabled: bool | None = None,
        timeout_fallback: str | None = None,
        gate_tools: list[str] | None = None,
    ) -> BridgeConfig:
        if bedside_mode is not None:
            self.config.bedside_mode = bedside_mode
        hp = self.config.hook_policy
        if execution_mode in ("turbo", "request_review"):
            hp.execution_mode = execution_mode
        if strict_mode is not None:
            hp.strict_mode = strict_mode
        if auto_allow_readonly_commands is not None:
            hp.auto_allow_readonly_commands = auto_allow_readonly_commands
        if permission_timeout_s is not None:
            hp.permission_timeout_s = max(15, min(600, permission_timeout_s))
        if stop_hook_wait_s is not None:
            hp.stop_hook_wait_s = max(10, min(300, stop_hook_wait_s))
        if stop_hook_enabled is not None:
            hp.stop_hook_enabled = stop_hook_enabled
        if timeout_fallback in ("ask", "deny"):
            hp.timeout_fallback = timeout_fallback
        if gate_tools is not None:
            hp.gate_tools = gate_tools
        self.save()
        return self.config


def _detect_tailscale_status() -> dict[str, Any]:
    """Query local tailscale CLI (zero-sudo) for Tailscale IP, MagicDNS, and Serve HTTPS URL."""
    info: dict[str, Any] = {
        "tailscale_ip": None,
        "tailscale_dns": None,
        "tailscale_https_url": None,
        "tailscale_serve_active": False,
    }
    try:
        raw = subprocess.check_output(["tailscale", "status", "--json"], text=True, timeout=2.5, stderr=subprocess.DEVNULL)
        data = json.loads(raw)
        self_node = data.get("Self") or {}
        if data.get("BackendState") == "Running":
            ips = self_node.get("TailscaleIPs") or []
            for ip in ips:
                if "." in ip:
                    info["tailscale_ip"] = ip
                    break
            dns = str(self_node.get("DNSName") or "").rstrip(".")
            if dns:
                info["tailscale_dns"] = dns
    except Exception:
        return info

    if info["tailscale_dns"]:
        try:
            serve_raw = subprocess.check_output(
                ["tailscale", "serve", "status", "--json"],
                text=True,
                timeout=2.5,
                stderr=subprocess.DEVNULL,
            )
            serve_data = json.loads(serve_raw) if serve_raw.strip() else {}
            if isinstance(serve_data, dict) and (serve_data.get("Web") or serve_data.get("TCP")):
                info["tailscale_serve_active"] = True
                info["tailscale_https_url"] = f"https://{info['tailscale_dns']}"
        except Exception:
            pass
    return info


def detect_network_addresses(port: int) -> dict[str, Any]:
    """Detect primary LAN IPv4 and Tailscale IP / Serve HTTPS URL for QR pairing."""
    lan_ip = "127.0.0.1"
    all_ips: list[str] = []
    tailscale_ip: str | None = None

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            lan_ip = s.getsockname()[0]
    except OSError:
        pass

    try:
        out = subprocess.check_output(["hostname", "-I"], text=True, timeout=2).strip()
        for tok in out.split():
            if ":" in tok or tok.startswith("127."):
                continue
            if tok not in all_ips:
                all_ips.append(tok)
            if tok.startswith("100.") and tailscale_ip is None:
                tailscale_ip = tok
    except Exception:
        pass

    if lan_ip != "127.0.0.1" and lan_ip not in all_ips:
        all_ips.insert(0, lan_ip)
    elif lan_ip == "127.0.0.1" and all_ips:
        lan_ip = all_ips[0]

    ts = _detect_tailscale_status()
    if ts["tailscale_ip"]:
        tailscale_ip = ts["tailscale_ip"]

    lan_url = f"http://{lan_ip}:{port}"
    tailscale_url = ts["tailscale_https_url"] or (f"http://{tailscale_ip}:{port}" if tailscale_ip else None)
    primary_url = ts["tailscale_https_url"] or lan_url
    return {
        "lan_ip": lan_ip,
        "lan_url": lan_url,
        "all_ipv4": all_ips,
        "tailscale_ip": tailscale_ip,
        "tailscale_dns": ts["tailscale_dns"],
        "tailscale_https_url": ts["tailscale_https_url"],
        "tailscale_serve_active": ts["tailscale_serve_active"],
        "primary_url": primary_url,
        "tailscale_url": tailscale_url,
        "localhost_url": f"http://127.0.0.1:{port}",
    }


def build_pairing_urls(base_url: str, pairing_code: str) -> dict[str, str]:
    clean_base = base_url.rstrip("/")
    return {
        "web_pair_url": f"{clean_base}/?pair={quote(pairing_code)}",
        "ios_deep_link": f"agyremote://pair?url={quote(clean_base, safe='')}&code={quote(pairing_code)}",
    }
