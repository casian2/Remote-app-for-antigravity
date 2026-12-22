from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ConfigManager
from .push import PushDispatcher
from .store import BridgeStore, utc_now_iso

logger = logging.getLogger("agy_remote.usage")

MODEL_DISPLAY_NAMES: dict[str, str] = {
    "gemini-4-neon-xhigh": "Gemini Neon (XHigh)",
    "gemini-4-neon-high": "Gemini Neon (High)",
    "gemini-4-neon-medium": "Gemini Neon (Medium)",
    "gemini-4-neon-low": "Gemini Neon (Low)",
    "gemini-4-carbon-high": "Gemini Carbon (High)",
    "gemini-4-carbon-medium": "Gemini Carbon (Medium)",
    "gemini-4-carbon-low": "Gemini Carbon (Low)",
    "gemini-helium-xhigh": "Gemini Helium (XHigh)",
    "gemini-helium-high": "Gemini Helium (High)",
    "gemini-helium-medium": "Gemini Helium (Medium)",
    "gemini-helium-low": "Gemini Helium (Low)",
    "gemini-4-hydrogen-xhigh": "Gemini Hydrogen (XHigh)",
    "gemini-4-hydrogen-high": "Gemini Hydrogen (High)",
    "gemini-4-hydrogen-medium": "Gemini Hydrogen (Medium)",
    "gemini-4-hydrogen-low": "Gemini Hydrogen (Low)",
    "gemini-pro-orchestrator-neon": "Orchestrator (Neon)",
    "gemini-pro-orchestrator": "Orchestrator (Carbon)",
    "claude-opus-5-5-high": "Claude Opus 5.5 (High)",
    "claude-opus-5-5-medium": "Claude Opus 5.5 (Medium)",
    "claude-opus-5-5-low": "Claude Opus 5.5 (Low)",
    "claude-sonnet-5-5-high": "Claude Sonnet 5.5 (High)",
    "claude-sonnet-5-5-medium": "Claude Sonnet 5.5 (Medium)",
    "claude-sonnet-5-5-low": "Claude Sonnet 5.5 (Low)",
}


def _parse_iso_ts(raw: str) -> float | None:
    if not raw:
        return None
    try:
        s = raw.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return None


def _format_duration_ro(seconds: float) -> str:
    sec = max(0, int(seconds))
    if sec < 60:
        return "<1m"
    mins = sec // 60
    hours = mins // 60
    days = hours // 24
    if days > 0:
        rem_h = hours % 24
        return f"{days}z {rem_h}h" if rem_h else f"{days}z"
    if hours > 0:
        rem_m = mins % 60
        return f"{hours}h {rem_m}m" if rem_m else f"{hours}h"
    return f"{mins}m"


def _friendly_model_name(model_id: str) -> str:
    if model_id in MODEL_DISPLAY_NAMES:
        return MODEL_DISPLAY_NAMES[model_id]
    cleaned = model_id.replace("-tiered-", "-")
    if cleaned in MODEL_DISPLAY_NAMES:
        return MODEL_DISPLAY_NAMES[cleaned]
    return model_id


def _model_group_hint(model_id: str) -> str:
    low = model_id.lower()
    if "claude" in low or "gpt" in low:
        return "Claude and GPT models"
    return "Gemini Models"


def scan_local_model_activity(brain_dirs: list[str], now_ts: float | None = None) -> list[dict[str, Any]]:
    """Counts per-model planner responses & tool calls over the last 5h and 7d from local transcripts."""
    now = now_ts if now_ts is not None else time.time()
    cutoff_5h = now - 5 * 3600
    cutoff_7d = now - 7 * 86400

    stats: dict[str, dict[str, Any]] = {}
    seen_files: set[str] = set()

    for bdir_str in brain_dirs:
        bdir = Path(bdir_str).expanduser()
        if not bdir.exists() or not bdir.is_dir():
            continue
        try:
            children = list(bdir.iterdir())
        except PermissionError:
            continue
        for conv_dir in children:
            if not conv_dir.is_dir() or conv_dir.name.startswith("."):
                continue
            tpath = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
            if not tpath.exists():
                continue
            key = str(tpath.resolve())
            if key in seen_files:
                continue
            seen_files.add(key)
            try:
                st = tpath.stat()
                if st.st_mtime < cutoff_7d:
                    continue
                with tpath.open("r", encoding="utf-8", errors="replace") as f:
                    for raw_line in f:
                        if '"PLANNER_RESPONSE"' not in raw_line:
                            continue
                        try:
                            entry = json.loads(raw_line)
                        except json.JSONDecodeError:
                            continue
                        if entry.get("type") != "PLANNER_RESPONSE":
                            continue
                        model = str(entry.get("model") or "").strip()
                        if not model:
                            continue
                        ets = _parse_iso_ts(str(entry.get("created_at") or ""))
                        if ets is None:
                            ets = st.st_mtime
                        if ets < cutoff_7d:
                            continue
                        tc_count = len(entry.get("tool_calls") or [])
                        rec = stats.get(model)
                        if rec is None:
                            rec = {
                                "model_id": model,
                                "name": _friendly_model_name(model),
                                "group_name": _model_group_hint(model),
                                "turns_5h": 0,
                                "tools_5h": 0,
                                "turns_7d": 0,
                                "tools_7d": 0,
                                "last_used_ts": 0.0,
                            }
                            stats[model] = rec
                        rec["turns_7d"] += 1
                        rec["tools_7d"] += tc_count
                        if ets >= cutoff_5h:
                            rec["turns_5h"] += 1
                            rec["tools_5h"] += tc_count
                        if ets > rec["last_used_ts"]:
                            rec["last_used_ts"] = ets
            except OSError:
                continue

    items = list(stats.values())
    items.sort(key=lambda x: (x["turns_5h"], x["turns_7d"], x["last_used_ts"]), reverse=True)
    for item in items:
        ts = item.pop("last_used_ts", 0.0)
        item["last_used_at"] = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat() if ts else ""
    return items


class UsageMonitor:
    """Tracks Antigravity 5h & weekly AI quota per model group + detects heavy burn spikes."""

    CACHE_TTL_S = 35.0
    POLL_INTERVAL_S = 180.0
    ALERT_COOLDOWN_S = 1800.0  # 30 min per (bucket_id, alert_kind)

    # Spike & low-quota thresholds
    SPIKE_DROP_5H_PCT = 10.0        # >= 10% drop on 5h bucket within 35 min
    SPIKE_RATE_5H_PER_HR = 25.0     # >= 25%/h burn rate on 5h bucket
    SPIKE_DROP_WEEKLY_PCT = 5.0     # >= 5% drop on weekly bucket within 35 min
    LOW_WARN_PCT = 20.0
    LOW_CRIT_PCT = 10.0

    def __init__(self, store: BridgeStore, push: PushDispatcher, cfg_mgr: ConfigManager) -> None:
        self.store = store
        self.push = push
        self.cfg_mgr = cfg_mgr
        self._lock = asyncio.Lock()
        self._poll_task: asyncio.Task[None] | None = None
        self._last_fetch_ts: float = 0.0
        self._last_payload: dict[str, Any] | None = None
        self._last_error: str = ""
        self._cooldowns: dict[str, float] = {}

    @property
    def is_available(self) -> bool:
        return shutil.which("agy") is not None

    def start_background(self) -> None:
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        if self._poll_task and not self._poll_task.done():
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
        self._poll_task = None

    async def _poll_loop(self) -> None:
        # Initial quiet warm-up after boot
        await asyncio.sleep(8.0)
        while True:
            try:
                await self.get_usage(force_refresh=True)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                logger.debug("Usage background poll error: %s", exc)
            try:
                await asyncio.sleep(self.POLL_INTERVAL_S)
            except asyncio.CancelledError:
                return

    async def _fetch_raw_cli(self) -> dict[str, Any]:
        if not self.is_available:
            raise RuntimeError("`agy` CLI nu este disponibil în PATH.")
        proc = await asyncio.create_subprocess_exec(
            "agy",
            "usage",
            "--json",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            raise RuntimeError("`agy usage --json` a expirat (timeout 20s).")

        out_text = stdout.decode("utf-8", errors="replace").strip()
        if proc.returncode != 0 or not out_text:
            err_text = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(err_text or f"`agy usage --json` a eșuat (exit {proc.returncode}).")

        # Parse JSON (ignore any leading spinner text if present)
        start = out_text.find("{")
        if start > 0:
            out_text = out_text[start:]
        data = json.loads(out_text)
        if data.get("status") != "SUCCESS":
            raise RuntimeError(str(data.get("response") or "Eroare la citirea usage-ului."))
        return data

    def _compute_bucket_metrics(self, bucket: dict[str, Any], group_name: str, now_ts: float) -> dict[str, Any]:
        bid = str(bucket.get("id") or "")
        window = str(bucket.get("window") or "")
        rem_frac = max(0.0, min(1.0, float(bucket.get("remaining_fraction") or 0.0)))
        rem_pct = round(rem_frac * 100.0, 1)
        used_pct = round(max(0.0, 100.0 - rem_pct), 1)
        reset_time = str(bucket.get("reset_time") or "")
        reset_ts = _parse_iso_ts(reset_time)
        reset_in_s = max(0, int(reset_ts - now_ts)) if reset_ts else None
        reset_in_label = _format_duration_ro(reset_in_s) if reset_in_s is not None else ""

        # Compute recent drop & burn rate from SQLite snapshots (last 18 min active window)
        hist = self.store.list_usage_snapshots(bid, since_ts=now_ts - 6 * 3600, limit=120)
        recent_cutoff = now_ts - 18 * 60
        recent_pts = [p for p in hist if p["captured_at"] >= recent_cutoff]

        drop_30m_pct = 0.0
        burn_pct_per_hr = 0.0
        sample_span_min = 0.0

        if len(recent_pts) >= 2:
            oldest = recent_pts[0]
            baseline = oldest
            for idx in range(1, len(recent_pts)):
                if recent_pts[idx]["remaining_fraction"] - recent_pts[idx - 1]["remaining_fraction"] > 0.05:
                    baseline = recent_pts[idx]
            dt_s = max(1.0, now_ts - float(baseline["captured_at"]))
            diff_pct = (float(baseline["remaining_fraction"]) - rem_frac) * 100.0
            if diff_pct > 0.05:
                drop_30m_pct = round(diff_pct, 1)
                sample_span_min = round(dt_s / 60.0, 1)
                if dt_s >= 60.0:
                    burn_pct_per_hr = round(diff_pct / (dt_s / 3600.0), 1)

        is_high_burn = False
        if window == "5h":
            is_high_burn = drop_30m_pct >= self.SPIKE_DROP_5H_PCT or (
                sample_span_min >= 4.0 and burn_pct_per_hr >= self.SPIKE_RATE_5H_PER_HR
            )
        elif window == "weekly":
            is_high_burn = drop_30m_pct >= self.SPIKE_DROP_WEEKLY_PCT

        eta_empty_label = ""
        if burn_pct_per_hr >= 3.0 and rem_pct > 0:
            eta_s = (rem_pct / burn_pct_per_hr) * 3600.0
            if eta_s < 48 * 3600:
                eta_empty_label = _format_duration_ro(eta_s)

        level = "ok"
        if rem_pct <= self.LOW_CRIT_PCT:
            level = "critical"
        elif rem_pct <= self.LOW_WARN_PCT or is_high_burn:
            level = "warning"

        # Compact sparkline (last 24 samples over 6h)
        spark = [
            {
                "ts": int(p["captured_at"]),
                "pct": round(float(p["remaining_fraction"]) * 100.0, 1),
            }
            for p in hist[-24:]
        ]

        return {
            "id": bid,
            "group_name": group_name,
            "name": str(bucket.get("name") or ("Limită 5 ore" if window == "5h" else "Limită săptămânală")),
            "window": window,
            "window_label": "5 ore" if window == "5h" else "Săptămână" if window == "weekly" else window,
            "remaining_fraction": rem_frac,
            "remaining_pct": rem_pct,
            "used_pct": used_pct,
            "reset_time": reset_time,
            "reset_in_s": reset_in_s,
            "reset_in_label": reset_in_label,
            "description": str(bucket.get("description") or ""),
            "drop_30m_pct": drop_30m_pct,
            "burn_pct_per_hr": burn_pct_per_hr,
            "eta_empty_label": eta_empty_label,
            "is_high_burn": is_high_burn,
            "level": level,
            "history": spark,
        }

    async def _evaluate_alerts(self, buckets: list[dict[str, Any]], now_ts: float) -> list[dict[str, Any]]:
        fired: list[dict[str, Any]] = []
        for b in buckets:
            bid = b["id"]
            gname = b["group_name"]
            wlabel = b["window_label"]
            rem = b["remaining_pct"]
            drop = b["drop_30m_pct"]

            checks: list[tuple[str, str, str, str]] = []
            if b["is_high_burn"]:
                checks.append(
                    (
                        "high_burn",
                        "warning" if rem > self.LOW_CRIT_PCT else "critical",
                        f"Consum rapid · {gname} ({wlabel})",
                        f"-{drop}% în ultimele 30m (~{b['burn_pct_per_hr']}%/h) · Mai ai {rem}%",
                    )
                )
            if rem <= self.LOW_CRIT_PCT:
                checks.append(
                    (
                        "low_critical",
                        "critical",
                        f"Quota critică · {gname} ({wlabel})",
                        f"Mai ai doar {rem}% rămas" + (f" · Reset în {b['reset_in_label']}" if b["reset_in_label"] else ""),
                    )
                )
            elif rem <= self.LOW_WARN_PCT:
                checks.append(
                    (
                        "low_warning",
                        "warning",
                        f"Quota scăzută · {gname} ({wlabel})",
                        f"Mai ai {rem}% rămas" + (f" · Reset în {b['reset_in_label']}" if b["reset_in_label"] else ""),
                    )
                )

            for kind, severity, title, detail in checks:
                cd_key = f"{bid}:{kind}"
                last_at = self._cooldowns.get(cd_key, 0.0)
                if now_ts - last_at < self.ALERT_COOLDOWN_S:
                    continue
                self._cooldowns[cd_key] = now_ts
                alert = self.store.add_usage_alert(
                    bucket_id=bid,
                    group_name=gname,
                    window=b["window"],
                    kind=kind,
                    severity=severity,
                    title=title,
                    detail=detail,
                    remaining_pct=rem,
                    drop_pct=drop,
                )
                fired.append(alert)
                ev = self.store.add_activity(
                    kind="usage_alert",
                    title=title,
                    detail=detail,
                    level="error" if severity == "critical" else "warning",
                )
                await self.store.ws.broadcast("activity_event", ev.model_dump())
                await self.store.ws.broadcast("usage_alert", alert)
                if self.cfg_mgr.config.bedside_mode:
                    await self.push.notify(
                        title=title,
                        body=detail,
                        tag=f"usage-{bid}-{kind}",
                        url="/#usage",
                    )
        return fired

    def summary_badge(self) -> dict[str, Any]:
        """Compact summary for /api/info without blocking on CLI calls."""
        if not self._last_payload:
            return {"loaded": False, "level": "ok", "min_5h_pct": None, "min_weekly_pct": None, "high_burn": False}
        return dict(self._last_payload.get("summary") or {})

    async def get_usage(self, *, force_refresh: bool = False) -> dict[str, Any]:
        async with self._lock:
            now = time.time()
            if not force_refresh and self._last_payload and (now - self._last_fetch_ts) < self.CACHE_TTL_S:
                # Refresh local model activity & alerts list lightly
                model_activity = await asyncio.to_thread(
                    scan_local_model_activity, self.cfg_mgr.config.brain_dirs, now
                )
                payload = dict(self._last_payload)
                payload["model_activity"] = model_activity
                payload["alerts"] = self.store.list_usage_alerts(limit=20)
                return payload

            try:
                raw = await self._fetch_raw_cli()
                self._last_error = ""
            except Exception as exc:
                self._last_error = str(exc)
                model_activity = await asyncio.to_thread(
                    scan_local_model_activity, self.cfg_mgr.config.brain_dirs, now
                )
                if self._last_payload:
                    stale = dict(self._last_payload)
                    stale["error"] = self._last_error
                    stale["stale"] = True
                    stale["model_activity"] = model_activity
                    stale["alerts"] = self.store.list_usage_alerts(limit=20)
                    return stale
                return {
                    "ok": False,
                    "error": self._last_error,
                    "updated_at": utc_now_iso(),
                    "description": "",
                    "groups": [],
                    "model_activity": model_activity,
                    "alerts": self.store.list_usage_alerts(limit=20),
                    "summary": {"loaded": False, "level": "ok", "min_5h_pct": None, "min_weekly_pct": None, "high_burn": False},
                }

            cmd_data = (raw.get("command") or {}).get("data") or {}
            raw_groups = cmd_data.get("groups") or []

            # Persist raw snapshot points before computing deltas
            snap_rows: list[dict[str, Any]] = []
            for g in raw_groups:
                gname = str(g.get("name") or "")
                for b in g.get("buckets") or []:
                    if not b.get("id"):
                        continue
                    snap_rows.append(
                        {
                            "bucket_id": str(b["id"]),
                            "group_name": gname,
                            "window": str(b.get("window") or ""),
                            "remaining_fraction": float(b.get("remaining_fraction") or 0.0),
                            "reset_time": str(b.get("reset_time") or ""),
                        }
                    )
            self.store.add_usage_snapshots(now, snap_rows)

            groups_out: list[dict[str, Any]] = []
            all_buckets: list[dict[str, Any]] = []
            for g in raw_groups:
                gname = str(g.get("name") or "")
                gdesc = str(g.get("description") or "")
                models_list: list[str] = []
                if ":" in gdesc:
                    models_list = [m.strip() for m in gdesc.split(":", 1)[1].split(",") if m.strip()]
                buckets_out = [self._compute_bucket_metrics(b, gname, now) for b in (g.get("buckets") or [])]
                # Order 5h first, then weekly
                buckets_out.sort(key=lambda x: (0 if x["window"] == "5h" else 1 if x["window"] == "weekly" else 2))
                all_buckets.extend(buckets_out)
                groups_out.append(
                    {
                        "name": gname,
                        "description": gdesc,
                        "models": models_list,
                        "buckets": buckets_out,
                    }
                )

            await self._evaluate_alerts(all_buckets, now)

            five_h = [b["remaining_pct"] for b in all_buckets if b["window"] == "5h"]
            weekly = [b["remaining_pct"] for b in all_buckets if b["window"] == "weekly"]
            high_burn = any(b["is_high_burn"] for b in all_buckets)
            overall_level = "ok"
            if any(b["level"] == "critical" for b in all_buckets):
                overall_level = "critical"
            elif any(b["level"] == "warning" for b in all_buckets):
                overall_level = "warning"

            model_activity = await asyncio.to_thread(
                scan_local_model_activity, self.cfg_mgr.config.brain_dirs, now
            )

            payload = {
                "ok": True,
                "error": "",
                "stale": False,
                "updated_at": utc_now_iso(),
                "description": str(cmd_data.get("description") or ""),
                "groups": groups_out,
                "model_activity": model_activity,
                "alerts": self.store.list_usage_alerts(limit=20),
                "thresholds": {
                    "spike_5h_drop_pct": self.SPIKE_DROP_5H_PCT,
                    "spike_5h_rate_per_hr": self.SPIKE_RATE_5H_PER_HR,
                    "spike_weekly_drop_pct": self.SPIKE_DROP_WEEKLY_PCT,
                    "low_warning_pct": self.LOW_WARN_PCT,
                    "low_critical_pct": self.LOW_CRIT_PCT,
                },
                "summary": {
                    "loaded": True,
                    "level": overall_level,
                    "min_5h_pct": min(five_h) if five_h else None,
                    "min_weekly_pct": min(weekly) if weekly else None,
                    "high_burn": high_burn,
                },
            }
            self._last_fetch_ts = now
            self._last_payload = payload
            await self.store.ws.broadcast("usage_updated", payload["summary"])
            return payload
