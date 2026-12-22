from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import WebSocket

from .models import ActivityEvent, ApprovalItem, ApprovalOption, RiskLevel


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


HIGH_RISK_PATTERNS = [
    re.compile(r"\brm\s+-[a-zA-Z]*[rf]"),
    re.compile(r"\bsudo\b"),
    re.compile(r"\bgit\s+push\b"),
    re.compile(r"\bgit\s+reset\s+--hard\b"),
    re.compile(r"\bgit\s+clean\s+-fd"),
    re.compile(r"\bchmod\b|\bchown\b"),
    re.compile(r"\bmkfs\b|\bdd\s+if="),
    re.compile(r"\bkill\s+-9\b|\bpkill\b|\bkillall\b"),
    re.compile(r"\bcurl\b.*\|\s*(?:ba)?sh\b"),
    re.compile(r"\bdrop\s+table\b|\bdelete\s+from\b", re.IGNORECASE),
    re.compile(r"\bdocker\s+(?:rm|rmi|system\s+prune)\b"),
]

READONLY_COMMAND_PREFIXES = (
    "ls",
    "pwd",
    "cat ",
    "head ",
    "tail ",
    "wc ",
    "git status",
    "git diff",
    "git log",
    "git branch",
    "which ",
    "echo ",
    "find ",
    "rg ",
    "grep ",
    "tree",
    "uname",
    "date",
)

READONLY_TOOLS = {
    "read_file",
    "view_file",
    "view_file_outline",
    "view_code_item",
    "list_dir",
    "find_by_name",
    "grep_search",
    "update_focus",
    "update_steps",
    "search_web",
}


def is_readonly_shell_command(cmd: str) -> bool:
    stripped = cmd.strip()
    if not stripped:
        return True
    # Any shell chaining, redirection, or subshell is treated as non-readonly
    for bad in (">", ">>", "|", ";", "&&", "||", "$(", "`", "\n"):
        if bad in stripped:
            return False
    return any(stripped == p.strip() or stripped.startswith(p) for p in READONLY_COMMAND_PREFIXES)


def classify_tool_risk(tool_name: str, args: dict[str, Any], workspace_paths: list[str] | None = None) -> RiskLevel:
    t = tool_name.lower()
    if t in READONLY_TOOLS:
        return "low"
    if t in ("delete_file",):
        return "high"
    if t == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "")
        for pat in HIGH_RISK_PATTERNS:
            if pat.search(cmd):
                return "high"
        if is_readonly_shell_command(cmd):
            return "low"
        return "medium"
    if t in ("write_file", "edit_file", "replace_file_content", "multi_replace_file_content"):
        target = str(args.get("Path") or args.get("TargetFile") or args.get("path") or "")
        if target and workspace_paths:
            try:
                resolved = str(Path(target).expanduser().resolve())
                if not any(resolved.startswith(str(Path(w).expanduser().resolve())) for w in workspace_paths):
                    return "high"
            except Exception:
                pass
        return "medium"
    return "medium"


def format_tool_summary(tool_name: str, args: dict[str, Any]) -> tuple[str, str]:
    t = tool_name.lower()
    if t == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "").strip()
        summary = str(args.get("toolSummary") or "")
        title = summary or f"Run command"
        return title, cmd[:600]
    if t in ("write_file", "edit_file", "replace_file_content", "multi_replace_file_content", "delete_file"):
        path = str(args.get("Path") or args.get("TargetFile") or args.get("path") or "file")
        short = Path(path).name if path else "file"
        return f"{tool_name}: {short}", path
    compact = json.dumps(args, ensure_ascii=False)
    return f"Tool: {tool_name}", compact[:400]


class ConnectionManager:
    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    @property
    def active_count(self) -> int:
        return len(self._clients)

    async def broadcast(self, event_type: str, payload: Any) -> None:
        msg = json.dumps({"type": event_type, "data": payload, "ts": utc_now_iso()}, ensure_ascii=False)
        async with self._lock:
            targets = list(self._clients)
        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_text(msg)
            except Exception:
                stale.append(ws)
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.discard(ws)

    async def close_all(self) -> None:
        async with self._lock:
            targets = list(self._clients)
            self._clients.clear()
        for ws in targets:
            try:
                await ws.close(code=1001)
            except Exception:
                pass


class BridgeStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._waiters: dict[str, asyncio.Event] = {}
        self.ws = ConnectionManager()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_approvals_status_created ON approvals(status, created_at DESC);

                CREATE TABLE IF NOT EXISTS activities (
                    id TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    timestamp TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_activities_ts ON activities(timestamp DESC);

                CREATE TABLE IF NOT EXISTS push_subscriptions (
                    endpoint TEXT PRIMARY KEY,
                    keys_json TEXT NOT NULL,
                    device_label TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS session_links (
                    source_session_id TEXT PRIMARY KEY,
                    acp_session_id TEXT NOT NULL,
                    cwd TEXT NOT NULL,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS session_prefs (
                    session_id TEXT PRIMARY KEY,
                    model_id TEXT NOT NULL DEFAULT '',
                    mode_id TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kv_meta (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS usage_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    captured_at REAL NOT NULL,
                    bucket_id TEXT NOT NULL,
                    group_name TEXT NOT NULL,
                    window TEXT NOT NULL,
                    remaining_fraction REAL NOT NULL,
                    reset_time TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_usage_bucket_ts ON usage_snapshots(bucket_id, captured_at DESC);

                CREATE TABLE IF NOT EXISTS usage_alerts (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    bucket_id TEXT NOT NULL,
                    group_name TEXT NOT NULL,
                    window TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    title TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    remaining_pct REAL NOT NULL,
                    drop_pct REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_usage_alerts_ts ON usage_alerts(created_at DESC);
                """
            )

    def create_approval(
        self,
        *,
        kind: str,
        source: str,
        title: str,
        summary: str = "",
        conversation_id: str = "",
        project_name: str = "",
        tool_name: str = "",
        args: dict[str, Any] | None = None,
        options: list[ApprovalOption] | None = None,
        allow_freeform: bool = True,
        multi_select: bool = False,
        risk_level: RiskLevel = "medium",
        timeout_s: int | None = None,
    ) -> ApprovalItem:
        item_id = uuid.uuid4().hex[:12]
        now = datetime.now(timezone.utc)
        expires = (now + timedelta(seconds=timeout_s)).isoformat() if timeout_s else None
        item = ApprovalItem(
            id=item_id,
            kind=kind,  # type: ignore[arg-type]
            source=source,  # type: ignore[arg-type]
            conversation_id=conversation_id,
            project_name=project_name,
            tool_name=tool_name,
            title=title,
            summary=summary,
            args=args or {},
            options=options or [],
            allow_freeform=allow_freeform,
            multi_select=multi_select,
            risk_level=risk_level,
            created_at=now.isoformat(),
            expires_at=expires,
            status="pending",
        )
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO approvals (id, payload_json, status, created_at) VALUES (?, ?, ?, ?)",
                (item.id, item.model_dump_json(), item.status, item.created_at),
            )
        self._waiters[item.id] = asyncio.Event()
        return item

    def get_approval(self, item_id: str) -> ApprovalItem | None:
        with self._conn() as conn:
            row = conn.execute("SELECT payload_json FROM approvals WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return None
        return ApprovalItem.model_validate_json(row["payload_json"])

    def list_approvals(self, limit: int = 60) -> list[ApprovalItem]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM approvals ORDER BY CASE WHEN status = 'pending' THEN 0 ELSE 1 END, created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [ApprovalItem.model_validate_json(r["payload_json"]) for r in rows]

    def resolve_approval(
        self,
        item_id: str,
        *,
        decision: str,
        option_id: str | None = None,
        answer_text: str | None = None,
        selected_options: list[str] | None = None,
        status: str = "resolved",
    ) -> ApprovalItem | None:
        item = self.get_approval(item_id)
        if not item:
            return None
        if item.status != "pending":
            return item
        item.status = status  # type: ignore[assignment]
        item.decision = decision
        item.option_id = option_id
        item.answer_text = answer_text
        item.selected_options = selected_options or []
        item.decided_at = utc_now_iso()
        with self._conn() as conn:
            conn.execute(
                "UPDATE approvals SET payload_json = ?, status = ? WHERE id = ?",
                (item.model_dump_json(), item.status, item.id),
            )
        ev = self._waiters.get(item_id)
        if ev is not None:
            ev.set()
        return item

    async def wait_for_decision(self, item_id: str, timeout_s: float) -> ApprovalItem | None:
        ev = self._waiters.get(item_id)
        if ev is None:
            return self.get_approval(item_id)
        try:
            await asyncio.wait_for(ev.wait(), timeout=timeout_s)
        except asyncio.TimeoutError:
            self.resolve_approval(item_id, decision="expired", status="expired")
        except asyncio.CancelledError:
            return None
        finally:
            self._waiters.pop(item_id, None)
        return self.get_approval(item_id)

    def wake_all_waiters(self) -> None:
        for ev in list(self._waiters.values()):
            ev.set()

    def add_activity(
        self,
        *,
        kind: str,
        title: str,
        detail: str = "",
        project_name: str = "",
        conversation_id: str = "",
        level: str = "info",
        meta: dict[str, Any] | None = None,
    ) -> ActivityEvent:
        ev = ActivityEvent(
            id=uuid.uuid4().hex[:12],
            timestamp=utc_now_iso(),
            kind=kind,
            project_name=project_name,
            conversation_id=conversation_id,
            title=title,
            detail=detail[:1200],
            level=level,  # type: ignore[arg-type]
            meta=meta or {},
        )
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO activities (id, payload_json, timestamp) VALUES (?, ?, ?)",
                (ev.id, ev.model_dump_json(), ev.timestamp),
            )
            # Keep last 500 activity events
            conn.execute(
                "DELETE FROM activities WHERE id NOT IN (SELECT id FROM activities ORDER BY timestamp DESC LIMIT 500)"
            )
        return ev

    def list_activities(self, limit: int = 80) -> list[ActivityEvent]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM activities ORDER BY timestamp DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [ActivityEvent.model_validate_json(r["payload_json"]) for r in rows]

    def clear_activities(self) -> int:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM activities")
            return cur.rowcount

    def save_push_subscription(self, endpoint: str, keys: dict[str, str], device_label: str) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO push_subscriptions (endpoint, keys_json, device_label, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(endpoint) DO UPDATE SET keys_json=excluded.keys_json, device_label=excluded.device_label
                """,
                (endpoint, json.dumps(keys), device_label, utc_now_iso()),
            )

    def list_push_subscriptions(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT endpoint, keys_json, device_label, created_at FROM push_subscriptions").fetchall()
        return [
            {
                "endpoint": r["endpoint"],
                "keys": json.loads(r["keys_json"]),
                "device_label": r["device_label"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def clear_approval_history(self) -> int:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM approvals WHERE status != 'pending'")
            return cur.rowcount

    def dismiss_approval(self, item_id: str) -> bool:
        item = self.get_approval(item_id)
        if not item:
            return False
        if item.status == "pending":
            self.resolve_approval(item_id, decision="dismissed", status="resolved")
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM approvals WHERE id = ?", (item_id,))
            return cur.rowcount > 0

    def clear_all_approvals(self, *, pending_only: bool = False) -> int:
        # Resolve & wake all pending waiters cleanly before deleting so hooks/MCP don't hang
        for item in self.list_approvals(limit=200):
            if item.status == "pending":
                self.resolve_approval(item.id, decision="dismissed", status="resolved")
        with self._conn() as conn:
            if pending_only:
                cur = conn.execute("DELETE FROM approvals WHERE status = 'pending' OR decision = 'dismissed'")
            else:
                cur = conn.execute("DELETE FROM approvals")
            return cur.rowcount

    def clear_push_subscriptions(self) -> int:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM push_subscriptions")
            return cur.rowcount

    def delete_push_subscription(self, endpoint: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))

    def save_session_link(self, source_session_id: str, acp_session_id: str, cwd: str, title: str) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO session_links (source_session_id, acp_session_id, cwd, title, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source_session_id) DO UPDATE SET
                    acp_session_id=excluded.acp_session_id,
                    cwd=excluded.cwd,
                    title=excluded.title
                """,
                (source_session_id, acp_session_id, cwd, title, utc_now_iso()),
            )

    def get_session_link(self, source_session_id: str) -> dict[str, str] | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT source_session_id, acp_session_id, cwd, title, created_at FROM session_links WHERE source_session_id = ?",
                (source_session_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_session_link_by_acp(self, acp_session_id: str) -> dict[str, str] | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT source_session_id, acp_session_id, cwd, title, created_at FROM session_links WHERE acp_session_id = ?",
                (acp_session_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_session_prefs(self, session_id: str) -> dict[str, str]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT model_id, mode_id FROM session_prefs WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if not row:
            return {"model_id": "", "mode_id": ""}
        return {"model_id": str(row["model_id"] or ""), "mode_id": str(row["mode_id"] or "")}

    def save_session_prefs(
        self,
        session_id: str,
        *,
        model_id: str | None = None,
        mode_id: str | None = None,
    ) -> dict[str, str]:
        cur = self.get_session_prefs(session_id)
        new_model = cur["model_id"] if model_id is None else model_id.strip()
        new_mode = cur["mode_id"] if mode_id is None else mode_id.strip()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO session_prefs (session_id, model_id, mode_id, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    model_id=excluded.model_id,
                    mode_id=excluded.mode_id,
                    updated_at=excluded.updated_at
                """,
                (session_id, new_model, new_mode, utc_now_iso()),
            )
        return {"model_id": new_model, "mode_id": new_mode}

    def get_meta(self, key: str) -> Any | None:
        with self._conn() as conn:
            row = conn.execute("SELECT value_json FROM kv_meta WHERE key = ?", (key,)).fetchone()
        if not row:
            return None
        try:
            return json.loads(row["value_json"])
        except Exception:
            return None

    def set_meta(self, key: str, value: Any) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO kv_meta (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json=excluded.value_json,
                    updated_at=excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), utc_now_iso()),
            )

    def add_usage_snapshots(self, captured_at: float, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        cutoff = captured_at - 8 * 86400
        with self._conn() as conn:
            conn.executemany(
                """
                INSERT INTO usage_snapshots (captured_at, bucket_id, group_name, window, remaining_fraction, reset_time)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        captured_at,
                        str(r["bucket_id"]),
                        str(r["group_name"]),
                        str(r["window"]),
                        float(r["remaining_fraction"]),
                        str(r.get("reset_time") or ""),
                    )
                    for r in rows
                ],
            )
            conn.execute("DELETE FROM usage_snapshots WHERE captured_at < ?", (cutoff,))

    def list_usage_snapshots(self, bucket_id: str, since_ts: float, limit: int = 120) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT captured_at, bucket_id, group_name, window, remaining_fraction, reset_time
                FROM usage_snapshots
                WHERE bucket_id = ? AND captured_at >= ?
                ORDER BY captured_at ASC
                LIMIT ?
                """,
                (bucket_id, since_ts, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def add_usage_alert(
        self,
        *,
        bucket_id: str,
        group_name: str,
        window: str,
        kind: str,
        severity: str,
        title: str,
        detail: str,
        remaining_pct: float,
        drop_pct: float = 0.0,
    ) -> dict[str, Any]:
        alert = {
            "id": uuid.uuid4().hex[:12],
            "created_at": utc_now_iso(),
            "bucket_id": bucket_id,
            "group_name": group_name,
            "window": window,
            "kind": kind,
            "severity": severity,
            "title": title,
            "detail": detail,
            "remaining_pct": round(remaining_pct, 1),
            "drop_pct": round(drop_pct, 1),
        }
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO usage_alerts (id, created_at, bucket_id, group_name, window, kind, severity, title, detail, remaining_pct, drop_pct)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    alert["id"],
                    alert["created_at"],
                    alert["bucket_id"],
                    alert["group_name"],
                    alert["window"],
                    alert["kind"],
                    alert["severity"],
                    alert["title"],
                    alert["detail"],
                    alert["remaining_pct"],
                    alert["drop_pct"],
                ),
            )
            conn.execute(
                "DELETE FROM usage_alerts WHERE id NOT IN (SELECT id FROM usage_alerts ORDER BY created_at DESC LIMIT 80)"
            )
        return alert

    def list_usage_alerts(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT id, created_at, bucket_id, group_name, window, kind, severity, title, detail, remaining_pct, drop_pct
                FROM usage_alerts
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def find_pending_stop_reply(self, conversation_id: str) -> ApprovalItem | None:
        for item in self.list_approvals(limit=40):
            if item.status == "pending" and item.kind == "stop_reply" and item.conversation_id == conversation_id:
                return item
        return None
