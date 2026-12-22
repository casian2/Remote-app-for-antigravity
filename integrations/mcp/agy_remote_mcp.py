#!/usr/bin/env python3
"""Minimal, zero-dependency MCP stdio server for AgyRemote.

Exposes three mobile companion tools to Antigravity:
  - ask_user_mobile: Push a structured question to iPhone and wait for answer.
  - request_mobile_approval: Ask explicit Allow/Deny confirmation on iPhone.
  - send_mobile_progress: Push a non-blocking project milestone update to iPhone.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

TOOLS = [
    {
        "name": "ask_user_mobile",
        "description": (
            "Ask the user a question directly on their iPhone via AgyRemote and wait for their reply. "
            "Use this when the user is away from their desk / in Bedside Mode and you need a decision or clarification."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "Short, clear question to display on iPhone."},
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional tappable answer choices for one-handed iPhone replies.",
                },
                "context": {"type": "string", "description": "Brief background context or diff summary."},
                "project_name": {"type": "string", "description": "Project name (e.g. remote-app)."},
                "allow_freeform": {"type": "boolean", "default": True},
                "multi_select": {"type": "boolean", "default": False},
                "timeout_s": {"type": "integer", "default": 300, "description": "Seconds to wait for reply."},
            },
            "required": ["question"],
        },
    },
    {
        "name": "request_mobile_approval",
        "description": (
            "Request explicit Allow / Deny permission from the user on their iPhone before performing a risky action."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Action title (e.g. Deploy to staging)."},
                "details": {"type": "string", "description": "Command, file changes, or impact summary."},
                "project_name": {"type": "string", "description": "Project name."},
                "risk_level": {
                    "type": "string",
                    "enum": ["low", "medium", "high"],
                    "default": "medium",
                },
                "timeout_s": {"type": "integer", "default": 300},
            },
            "required": ["title", "details"],
        },
    },
    {
        "name": "send_mobile_progress",
        "description": "Send a non-blocking progress milestone notification to the user's iPhone.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_name": {"type": "string", "description": "Project name."},
                "summary": {"type": "string", "description": "Short 1-2 sentence progress update."},
                "percent": {"type": "integer", "minimum": 0, "maximum": 100},
                "status": {
                    "type": "string",
                    "enum": ["info", "success", "warning", "error"],
                    "default": "info",
                },
            },
            "required": ["summary"],
        },
    },
]


def _bridge_conn() -> tuple[str, str]:
    url = os.environ.get("AGY_REMOTE_URL", "").strip().rstrip("/")
    secret = os.environ.get("AGY_REMOTE_HOOK_SECRET", "").strip()
    data_dir = Path(os.environ.get("AGY_REMOTE_DATA_DIR", REPO_ROOT / "data"))
    cfg_path = data_dir / "config.json"
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if not url:
                url = f"http://127.0.0.1:{int(cfg.get('port', 8765))}"
            if not secret:
                secret = str(cfg.get("hook_secret", ""))
        except Exception:
            pass
    return url or "http://127.0.0.1:8765", secret


def _post(path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    base_url, secret = _bridge_conn()
    headers = {"Content-Type": "application/json"}
    if secret:
        headers["X-Hook-Secret"] = secret
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _write_msg(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    conv_id = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "")
    try:
        if name == "ask_user_mobile":
            timeout_s = int(args.get("timeout_s", 300))
            res = _post(
                "/api/mcp/ask",
                {
                    "question": str(args.get("question", "")),
                    "options": list(args.get("options") or []),
                    "context": str(args.get("context", "")),
                    "project_name": str(args.get("project_name", "")),
                    "conversation_id": conv_id,
                    "allow_freeform": bool(args.get("allow_freeform", True)),
                    "multi_select": bool(args.get("multi_select", False)),
                    "kind": "question",
                    "risk_level": "low",
                    "timeout_s": timeout_s,
                },
                timeout=timeout_s + 15,
            )
            return {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}], "isError": False}

        if name == "request_mobile_approval":
            timeout_s = int(args.get("timeout_s", 300))
            res = _post(
                "/api/mcp/ask",
                {
                    "question": str(args.get("title", "Approval requested")),
                    "context": str(args.get("details", "")),
                    "project_name": str(args.get("project_name", "")),
                    "conversation_id": conv_id,
                    "kind": "permission",
                    "risk_level": str(args.get("risk_level", "medium")),
                    "timeout_s": timeout_s,
                },
                timeout=timeout_s + 15,
            )
            return {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}], "isError": False}

        if name == "send_mobile_progress":
            res = _post(
                "/api/mcp/progress",
                {
                    "project_name": str(args.get("project_name", "")),
                    "conversation_id": conv_id,
                    "summary": str(args.get("summary", "")),
                    "percent": args.get("percent"),
                    "status": str(args.get("status", "info")),
                },
                timeout=10,
            )
            return {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}], "isError": False}

        return {"content": [{"type": "text", "text": f"Unknown tool: {name}"}], "isError": True}
    except Exception as exc:
        return {
            "content": [{"type": "text", "text": f"AgyRemote Bridge unreachable or error: {exc}"}],
            "isError": True,
        }


def main() -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue

        req_id = msg.get("id")
        method = msg.get("method", "")
        params = msg.get("params") or {}

        if method == "initialize":
            _write_msg(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": params.get("protocolVersion", "2024-11-05"),
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "agy-remote-mcp", "version": "1.0.0"},
                    },
                }
            )
        elif method == "notifications/initialized":
            continue
        elif method == "ping":
            _write_msg({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "tools/list":
            _write_msg({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            result = _handle_tool_call(str(params.get("name", "")), params.get("arguments") or {})
            _write_msg({"jsonrpc": "2.0", "id": req_id, "result": result})
        elif req_id is not None:
            _write_msg(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
