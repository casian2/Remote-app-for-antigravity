from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        return ""


def get_system_telemetry() -> dict[str, Any]:
    """Collects lightweight Linux laptop telemetry (battery, CPU, RAM, disk, temp, uptime)."""
    # 1. Battery & AC power
    battery_pct: int | None = None
    battery_status: str = ""
    ac_online: bool | None = None
    ps_root = Path("/sys/class/power_supply")
    if ps_root.exists():
        for dev in sorted(ps_root.iterdir()):
            dtype = _read_text(dev / "type").lower()
            if dtype == "battery" and battery_pct is None:
                cap = _read_text(dev / "capacity")
                if cap.isdigit():
                    battery_pct = int(cap)
                battery_status = _read_text(dev / "status")
            elif dtype == "mains":
                on = _read_text(dev / "online")
                if on in ("0", "1"):
                    ac_online = on == "1"

    # 2. CPU load normalized to cores
    cpu_count = os.cpu_count() or 1
    load_1m = 0.0
    try:
        load_1m = os.getloadavg()[0]
    except OSError:
        pass
    cpu_pct = min(100, int(round((load_1m / cpu_count) * 100)))

    # 3. Memory from /proc/meminfo
    mem_total_mb = 0
    mem_avail_mb = 0
    try:
        for ln in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ln.startswith("MemTotal:"):
                mem_total_mb = int(ln.split()[1]) // 1024
            elif ln.startswith("MemAvailable:"):
                mem_avail_mb = int(ln.split()[1]) // 1024
    except Exception:
        pass
    mem_used_mb = max(0, mem_total_mb - mem_avail_mb)
    mem_pct = int(round((mem_used_mb / mem_total_mb) * 100)) if mem_total_mb > 0 else 0

    # 4. Disk usage on home directory
    disk_total_gb = 0.0
    disk_free_gb = 0.0
    disk_pct = 0
    try:
        du = shutil.disk_usage(str(Path.home()))
        disk_total_gb = round(du.total / (1024**3), 1)
        disk_free_gb = round(du.free / (1024**3), 1)
        disk_pct = int(round((du.used / du.total) * 100)) if du.total else 0
    except Exception:
        pass

    # 5. Uptime seconds
    uptime_s = 0
    try:
        uptime_s = int(float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0]))
    except Exception:
        pass

    # 6. CPU / Package temperature (°C)
    temp_c: int | None = None
    tz_root = Path("/sys/class/thermal")
    if tz_root.exists():
        temps: list[int] = []
        for tz in sorted(tz_root.glob("thermal_zone*")):
            t_raw = _read_text(tz / "temp")
            if t_raw.isdigit():
                val = int(t_raw) // 1000
                if 15 <= val <= 115:
                    temps.append(val)
        if temps:
            temp_c = max(temps)

    # 7. Optional GPU check (fast timeout, zero failure if no NVIDIA)
    gpu_summary: str | None = None
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu", "--format=csv,noheader,nounits"],
                text=True,
                timeout=1.0,
                stderr=subprocess.DEVNULL,
            ).strip()
            if out:
                parts = [p.strip() for p in out.splitlines()[0].split(",")]
                if len(parts) == 4:
                    gpu_summary = f"{parts[0]}% · {parts[1]}/{parts[2]} MB · {parts[3]}°C"
        except Exception:
            pass

    # 8. Listening local/dev TCP ports (fast non-privileged ss check)
    listening_ports: list[dict[str, Any]] = []
    if shutil.which("ss"):
        try:
            out = subprocess.check_output(["ss", "-tlnp"], text=True, timeout=1.0, stderr=subprocess.DEVNULL)
            seen_ports: set[int] = set()
            ignore_procs = {"language_server", "antigravity", "chrome", "chromium"}
            for ln in out.splitlines()[1:]:
                parts = ln.split()
                if len(parts) < 4:
                    continue
                local_addr = parts[3]
                port_str = local_addr.rsplit(":", 1)[-1]
                if not port_str.isdigit():
                    continue
                port = int(port_str)
                if port in seen_ports or port < 1024 or port >= 32768:
                    continue
                proc_name = ""
                if 'users:(("' in ln:
                    proc_name = ln.split('users:(("', 1)[1].split('"', 1)[0]
                if proc_name.lower() in ignore_procs:
                    continue
                seen_ports.add(port)
                listening_ports.append({"port": port, "process": proc_name or "service"})
            listening_ports.sort(key=lambda x: x["port"])
            listening_ports = listening_ports[:8]
        except Exception:
            pass

    vol_pct, vol_muted = get_volume_state()

    return {
        "battery_pct": battery_pct,
        "battery_status": battery_status,
        "ac_online": ac_online,
        "cpu_cores": cpu_count,
        "load_1m": round(load_1m, 2),
        "cpu_pct": cpu_pct,
        "mem_used_gb": round(mem_used_mb / 1024, 1),
        "mem_total_gb": round(mem_total_mb / 1024, 1),
        "mem_pct": mem_pct,
        "disk_free_gb": disk_free_gb,
        "disk_total_gb": disk_total_gb,
        "disk_pct": disk_pct,
        "temp_c": temp_c,
        "uptime_s": uptime_s,
        "gpu": gpu_summary,
        "listening_ports": listening_ports,
        "volume_pct": vol_pct,
        "volume_muted": vol_muted,
    }


def get_volume_state() -> tuple[int | None, bool | None]:
    """Reads current audio sink volume & mute state via WirePlumber (`wpctl`)."""
    if not shutil.which("wpctl"):
        return None, None
    try:
        out = subprocess.check_output(
            ["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"],
            text=True,
            timeout=1.5,
            stderr=subprocess.DEVNULL,
        ).strip()
        # Format: "Volume: 0.70" or "Volume: 0.70 [MUTED]"
        muted = "[MUTED]" in out.upper()
        pct: int | None = None
        for tok in out.replace("[MUTED]", "").split():
            try:
                val = float(tok)
                pct = max(0, min(150, int(round(val * 100))))
                break
            except ValueError:
                continue
        return pct, muted
    except Exception:
        return None, None


def run_system_action(action: str) -> dict[str, Any]:
    """Executes safe, non-privileged bedside laptop controls."""
    if action == "lock_screen":
        cmds: list[list[str]] = []
        if shutil.which("gdbus"):
            cmds.append(
                [
                    "gdbus",
                    "call",
                    "--session",
                    "--dest",
                    "org.gnome.ScreenSaver",
                    "--object-path",
                    "/org/gnome/ScreenSaver",
                    "--method",
                    "org.gnome.ScreenSaver.Lock",
                ]
            )
        if shutil.which("loginctl"):
            cmds.append(["loginctl", "lock-session"])
        for cmd in cmds:
            try:
                p = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
                if p.returncode == 0:
                    return {"ok": True, "action": action, "message": "Ecranul laptopului a fost blocat."}
            except Exception:
                continue
        return {"ok": False, "action": action, "message": "Nu am găsit comanda de blocare a ecranului."}

    if action in ("mute_toggle", "volume_down", "volume_up"):
        if not shutil.which("wpctl"):
            return {"ok": False, "action": action, "message": "`wpctl` nu este disponibil pe laptop."}
        if action == "mute_toggle":
            cmd = ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"]
        elif action == "volume_down":
            cmd = ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "5%-"]
        else:
            cmd = ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+"]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=False)
        if p.returncode != 0:
            return {"ok": False, "action": action, "message": p.stderr.strip() or "Eroare control volum."}
        pct, muted = get_volume_state()
        label = "Sunet oprit (Mute)" if muted else f"Volum: {pct}%" if pct is not None else "Volum actualizat"
        return {
            "ok": True,
            "action": action,
            "message": label,
            "volume_pct": pct,
            "volume_muted": muted,
        }

    raise ValueError(f"Acțiune de sistem necunoscută: {action}")


def spawn_detached_system_command(cmd: list[str]) -> bool:
    """Launches a detached host command (used for bridge restart / suspend after HTTP reply)."""
    if not cmd or not shutil.which(cmd[0]):
        return False
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return True
