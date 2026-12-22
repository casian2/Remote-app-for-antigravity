from __future__ import annotations

import asyncio
import io
import json
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .acp_manager import AcpManager
from .config import BASE_DIR, ConfigManager, build_pairing_urls, detect_network_addresses
from .models import (
    AcpCreateSessionRequest,
    AcpPromptRequest,
    AcpSetModeRequest,
    AcpSetModelRequest,
    ApprovalOption,
    CreateProjectRequest,
    DecisionRequest,
    McpAskRequest,
    McpProgressRequest,
    ModeUpdateRequest,
    PairExchangeRequest,
    PairExchangeResponse,
    PostToolHookRequest,
    PreToolHookRequest,
    ProjectActionRequest,
    ProjectExecRequest,
    PushSubscriptionRequest,
    ScreenStartRequest,
    SessionReplyRequest,
    SessionStartHookRequest,
    StopHookRequest,
    SuggestionsRequest,
    SystemActionRequest,
)
from .push import PushDispatcher
from .screen import ScreenManager
from .store import BridgeStore, classify_tool_risk, format_tool_summary
from .system_info import get_system_telemetry, run_system_action, spawn_detached_system_command
from .usage import UsageMonitor
from .watcher import WorkspaceWatcher

PWA_DIR = BASE_DIR / "pwa"


def _project_name_from_paths(paths: list[str], cwd: str) -> str:
    for p in paths:
        if p:
            return Path(p).name
    if cwd:
        return Path(cwd).name
    return ""


def create_app(data_dir: Path | None = None) -> FastAPI:
    cfg_mgr = ConfigManager(data_dir=data_dir)
    store = BridgeStore(cfg_mgr.data_dir / "state.db")
    push = PushDispatcher(cfg_mgr, store)
    watcher = WorkspaceWatcher(cfg_mgr)
    acp = AcpManager(store, push, cfg_mgr)
    screen = ScreenManager(store)
    usage = UsageMonitor(store, push, cfg_mgr)
    done_steps_cache: dict[str, set[str]] = {}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        usage.start_background()
        yield
        store.wake_all_waiters()
        await store.ws.close_all()
        await usage.stop()
        await screen.stop()
        await acp.stop()

    app = FastAPI(title="AgyRemote Bridge", version="1.0.0", lifespan=lifespan)
    app.state.cfg_mgr = cfg_mgr
    app.state.store = store
    app.state.push = push
    app.state.watcher = watcher
    app.state.acp = acp
    app.state.screen = screen
    app.state.usage = usage

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def require_auth(
        authorization: str | None = Header(default=None),
        token: str | None = Query(default=None),
    ) -> str:
        provided = ""
        if authorization and authorization.lower().startswith("bearer "):
            provided = authorization[7:].strip()
        elif token:
            provided = token.strip()
        if not provided or not secrets.compare_digest(provided, cfg_mgr.config.api_token):
            raise HTTPException(status_code=401, detail="Invalid or missing bearer token")
        return provided

    def require_hook_auth(
        request: Request,
        x_hook_secret: str | None = Header(default=None),
    ) -> None:
        client_host = request.client.host if request.client else ""
        if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise HTTPException(status_code=403, detail="Hook endpoints are localhost-only")
        if x_hook_secret and not secrets.compare_digest(x_hook_secret, cfg_mgr.config.hook_secret):
            raise HTTPException(status_code=401, detail="Invalid hook secret")

    # ── Health & Pairing ────────────────────────────────────────────────────────
    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "machine_name": cfg_mgr.config.machine_name,
            "bedside_mode": cfg_mgr.config.bedside_mode,
            "ws_clients": store.ws.active_count,
        }

    @app.post("/api/pair/exchange", response_model=PairExchangeResponse)
    async def pair_exchange(req: PairExchangeRequest) -> PairExchangeResponse:
        if not secrets.compare_digest(req.code.strip(), cfg_mgr.config.pairing_code):
            raise HTTPException(status_code=401, detail="Cod de împerechere invalid")
        ev = store.add_activity(
            kind="pair",
            title=f"Dispozitiv conectat: {req.device_name}",
            detail="Împerechere reușită cu AgyRemote Bridge.",
            level="success",
        )
        await store.ws.broadcast("activity_event", ev.model_dump())
        return PairExchangeResponse(
            token=cfg_mgr.config.api_token,
            machine_name=cfg_mgr.config.machine_name,
            bedside_mode=cfg_mgr.config.bedside_mode,
        )

    @app.get("/api/info")
    async def info(_: str = Depends(require_auth)) -> dict[str, Any]:
        net = detect_network_addresses(cfg_mgr.config.port)
        pair_urls = build_pairing_urls(net["primary_url"], cfg_mgr.config.pairing_code)
        sys_stats = await asyncio.to_thread(get_system_telemetry)
        return {
            "machine_name": cfg_mgr.config.machine_name,
            "bedside_mode": cfg_mgr.config.bedside_mode,
            "hook_policy": cfg_mgr.config.hook_policy.__dict__,
            "network": net,
            "pairing": {
                "code": cfg_mgr.config.pairing_code,
                **pair_urls,
            },
            "ws_clients": store.ws.active_count,
            "push_subscriptions": len(store.list_push_subscriptions()),
            "acp": await acp.status(),
            "system": sys_stats,
            "screen": screen.status(),
            "usage": usage.summary_badge(),
        }

    @app.get("/api/system")
    async def system_telemetry(_: str = Depends(require_auth)) -> dict[str, Any]:
        return await asyncio.to_thread(get_system_telemetry)

    @app.post("/api/system/action")
    async def system_action(
        req: SystemActionRequest,
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        action = req.action
        if action in ("restart_bridge", "sleep"):
            cmd = (
                ["systemctl", "--user", "restart", "agy-remote.service"]
                if action == "restart_bridge"
                else ["systemctl", "suspend"]
            )
            title = "Restart AgyRemote Bridge" if action == "restart_bridge" else "Laptop pus în Sleep"
            msg = "Se repornește serviciul (~1s)…" if action == "restart_bridge" else "Laptopul intră în modul Sleep…"
            ev = store.add_activity(kind="system_action", title=title, detail="Declanșat de pe iPhone.", level="warning")
            await store.ws.broadcast("activity_event", ev.model_dump())

            async def _delayed_exec() -> None:
                await asyncio.sleep(0.35)
                try:
                    spawn_detached_system_command(cmd)
                except Exception:
                    pass

            asyncio.create_task(_delayed_exec())
            return {"ok": True, "action": action, "restarting": action == "restart_bridge", "message": msg}

        try:
            res = await asyncio.to_thread(run_system_action, action)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        ev = store.add_activity(
            kind="system_action",
            title=f"Control laptop · {action}",
            detail=res.get("message", ""),
            level="info" if res.get("ok") else "warning",
        )
        await store.ws.broadcast("activity_event", ev.model_dump())
        return res

    @app.get("/api/usage")
    async def get_ai_usage(
        refresh: bool = Query(default=False),
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        return await usage.get_usage(force_refresh=refresh)

    # ── Laptop Screen Live View (Wayland ScreenCast Portal + MJPEG) ─────────────
    @app.get("/api/screen/status")
    async def screen_status(_: str = Depends(require_auth)) -> dict[str, Any]:
        return screen.status()

    @app.post("/api/screen/start")
    async def screen_start(req: ScreenStartRequest, _: str = Depends(require_auth)) -> dict[str, Any]:
        return await screen.start(
            fps=req.fps,
            width=req.width,
            quality=req.quality,
            force_picker=req.force_picker,
        )

    @app.post("/api/screen/stop")
    async def screen_stop(_: str = Depends(require_auth)) -> dict[str, Any]:
        return await screen.stop()

    @app.delete("/api/screen/token")
    async def screen_clear_token(_: str = Depends(require_auth)) -> dict[str, Any]:
        screen.clear_restore_token()
        return screen.status()

    @app.get("/api/screen/frame.jpg")
    async def screen_frame(_: str = Depends(require_auth)) -> Response:
        frame = await screen.get_latest_frame(wait_s=3.0)
        if not frame:
            raise HTTPException(status_code=503, detail="Niciun frame disponibil încă. Pornește Live View mai întâi.")
        return Response(
            content=frame,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @app.get("/api/screen/stream")
    async def screen_stream(_: str = Depends(require_auth)) -> StreamingResponse:
        st = screen.status()
        if not st["active"]:
            raise HTTPException(status_code=503, detail="Live View nu este pornit.")
        return StreamingResponse(
            screen.mjpeg_stream(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "Pragma": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/pair/rotate")
    async def rotate_pair_code(_: str = Depends(require_auth)) -> dict[str, Any]:
        new_code = cfg_mgr.rotate_pairing_code()
        net = detect_network_addresses(cfg_mgr.config.port)
        return {"code": new_code, **build_pairing_urls(net["primary_url"], new_code)}

    @app.get("/api/pair/qr.png")
    async def pair_qr_png(
        request: Request,
        mode: str = Query(default="web"),
        token: str | None = Query(default=None),
        authorization: str | None = Header(default=None),
    ) -> Response:
        client_host = request.client.host if request.client else ""
        if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            require_auth(authorization=authorization, token=token)
        import qrcode

        net = detect_network_addresses(cfg_mgr.config.port)
        urls = build_pairing_urls(net["primary_url"], cfg_mgr.config.pairing_code)
        target = urls["ios_deep_link"] if mode == "ios" else urls["web_pair_url"]
        img = qrcode.make(target)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return Response(content=buf.getvalue(), media_type="image/png")

    @app.get("/pair", response_class=HTMLResponse)
    async def pair_desktop_page(request: Request) -> HTMLResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise HTTPException(status_code=403, detail="Open /pair on the host machine to scan the QR code")
        net = detect_network_addresses(cfg_mgr.config.port)
        urls = build_pairing_urls(net["primary_url"], cfg_mgr.config.pairing_code)
        html = f"""<!doctype html>
<html lang="ro"><head><meta charset="utf-8"><title>AgyRemote • Pairing</title>
<style>
body{{margin:0;background:#090b10;color:#f3f5f9;font-family:-apple-system,BlinkMacSystemFont,'SF Pro Display',sans-serif;display:flex;min-height:100vh;align-items:center;justify-content:center}}
.card{{background:#121620;border:1px solid #242b3a;border-radius:24px;padding:32px;max-width:760px;width:92%;box-shadow:0 24px 60px rgba(0,0,0,.6)}}
h1{{margin:0 0 6px;font-size:26px}} p{{color:#9aa4b8;margin:0 0 22px}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:24px}}
.box{{background:#0b0e15;border:1px solid #1f2635;border-radius:18px;padding:20px;text-align:center}}
.box img{{width:210px;height:210px;border-radius:12px;background:#fff;padding:10px}}
.code{{font-size:34px;letter-spacing:8px;font-weight:700;color:#6ee7b7;margin:14px 0 4px;font-family:ui-monospace,monospace}}
.url{{font-size:12px;color:#8fa0bf;word-break:break-all;font-family:ui-monospace,monospace}}
</style></head><body><div class="card">
<h1>AgyRemote • Împerechere iPhone</h1>
<p>Scanează cu camera iPhone-ului (Safari / Add to Home Screen) sau din aplicația nativă SwiftUI.</p>
<div class="grid">
  <div class="box"><h3>iOS Web App (Safari)</h3><img src="/api/pair/qr.png?mode=web" alt="Web QR"><div class="url">{urls['web_pair_url']}</div></div>
  <div class="box"><h3>Native SwiftUI App</h3><img src="/api/pair/qr.png?mode=ios" alt="iOS QR"><div class="url">{urls['ios_deep_link']}</div></div>
</div>
<div style="text-align:center;margin-top:20px"><div>Cod manual de împerechere:</div><div class="code">{cfg_mgr.config.pairing_code}</div></div>
</div></body></html>"""
        return HTMLResponse(html)

    # ── Bedside Mode & Policy ───────────────────────────────────────────────────
    @app.get("/api/mode")
    async def get_mode(_: str = Depends(require_auth)) -> dict[str, Any]:
        return {
            "bedside_mode": cfg_mgr.config.bedside_mode,
            "hook_policy": cfg_mgr.config.hook_policy.__dict__,
        }

    @app.post("/api/mode")
    async def update_mode(req: ModeUpdateRequest, _: str = Depends(require_auth)) -> dict[str, Any]:
        cfg = cfg_mgr.update_mode(**req.model_dump())
        payload = {
            "bedside_mode": cfg.bedside_mode,
            "hook_policy": cfg.hook_policy.__dict__,
        }
        await store.ws.broadcast("mode_changed", payload)
        ev = store.add_activity(
            kind="mode",
            title=f"Bedside Mode {'ACTIVAT' if cfg.bedside_mode else 'DEZACTIVAT'}",
            detail="Permisiunile și întrebările sunt rutate către iPhone." if cfg.bedside_mode else "Hook-urile rulează pasiv (mod birou).",
            level="info",
        )
        await store.ws.broadcast("activity_event", ev.model_dump())
        return payload

    # ── Inbox (Permissions & Questions) ─────────────────────────────────────────
    @app.get("/api/inbox")
    async def list_inbox(_: str = Depends(require_auth)) -> dict[str, Any]:
        items = store.list_approvals(limit=60)
        pending_count = sum(1 for i in items if i.status == "pending")
        return {
            "pending_count": pending_count,
            "items": [i.model_dump() for i in items],
        }

    @app.post("/api/inbox/{item_id}/decide")
    async def decide_inbox_item(
        item_id: str,
        req: DecisionRequest,
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        existing = store.get_approval(item_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Approval item not found")

        # Graceful recovery: if a stop_reply card expired while the user was still typing a custom task,
        # forward their instruction directly to the session instead of losing their typed message!
        if (
            existing.status == "expired"
            and existing.kind == "stop_reply"
            and req.decision in ("continue", "answer")
            and (req.answer_text or "").strip()
            and existing.conversation_id
        ):
            fwd_text = (req.answer_text or "").strip()
            try:
                rep = await reply_to_laptop_session(
                    existing.conversation_id,
                    SessionReplyRequest(text=fwd_text),
                    _=_,
                )
                payload = existing.model_dump()
                payload["forwarded_to_session"] = True
                payload["forwarded_acp_session_id"] = rep.get("acp_session_id")
                payload["answer_text"] = fwd_text
                return payload
            except Exception:
                pass

        item = store.resolve_approval(
            item_id,
            decision=req.decision,
            option_id=req.option_id,
            answer_text=req.answer_text,
            selected_options=req.selected_options,
        )
        if not item:
            raise HTTPException(status_code=404, detail="Approval item not found")
        await store.ws.broadcast("inbox_updated", {"item": item.model_dump()})
        ev = store.add_activity(
            kind="approval_decided",
            project_name=item.project_name,
            conversation_id=item.conversation_id,
            title=f"Decizie iPhone: {req.decision.upper()} • {item.title}",
            detail=req.answer_text or ", ".join(req.selected_options) or "",
            level="success" if req.decision in ("allow", "answer", "continue") else "warning",
        )
        await store.ws.broadcast("activity_event", ev.model_dump())
        return item.model_dump()

    @app.post("/api/inbox/clear-history")
    async def clear_inbox_history(_: str = Depends(require_auth)) -> dict[str, Any]:
        removed = store.clear_approval_history()
        await store.ws.broadcast("inbox_updated", {"cleared": removed})
        return {"cleared": removed}

    @app.post("/api/inbox/clear-all")
    async def clear_inbox_all(
        pending_only: bool = Query(default=False),
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        removed = store.clear_all_approvals(pending_only=pending_only)
        await store.ws.broadcast("inbox_updated", {"cleared": removed, "all": not pending_only})
        return {"cleared": removed}

    @app.post("/api/inbox/{item_id}/dismiss")
    async def dismiss_inbox_item(
        item_id: str,
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        ok = store.dismiss_approval(item_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Approval item not found")
        await store.ws.broadcast("inbox_updated", {"dismissed": item_id})
        return {"dismissed": True, "id": item_id}

    @app.post("/api/inbox/simulate")
    async def simulate_inbox_item(_: str = Depends(require_auth)) -> dict[str, Any]:
        """Creates a demo permission card so the user can test bedside alerts right away."""
        item = store.create_approval(
            kind="permission",
            source="manual",
            project_name="remote-app",
            tool_name="run_command",
            title="Test permisiune din pat",
            summary="pytest -q && git status",
            args={"CommandLine": "pytest -q && git status"},
            options=[
                ApprovalOption(id="allow", label="Permite", kind="allow_once"),
                ApprovalOption(id="deny", label="Refuză", kind="reject_once"),
            ],
            risk_level="medium",
            timeout_s=180,
        )
        await store.ws.broadcast("inbox_updated", {"item": item.model_dump()})
        await push.notify(
            title="Test Permisiune • remote-app",
            body="pytest -q && git status",
            tag=f"perm-{item.id}",
            url="/#inbox",
        )
        return item.model_dump()

    # ── Activity & Notifications Feed ───────────────────────────────────────────
    @app.get("/api/activity")
    async def list_activity(_: str = Depends(require_auth)) -> dict[str, Any]:
        return {"events": [e.model_dump() for e in store.list_activities(limit=100)]}

    @app.post("/api/activity/clear")
    async def clear_activity(_: str = Depends(require_auth)) -> dict[str, Any]:
        removed = store.clear_activities()
        await store.ws.broadcast("activity_cleared", {"cleared": removed})
        return {"cleared": removed}

    @app.get("/api/tasks/live")
    async def list_live_tasks(_: str = Depends(require_auth)) -> dict[str, Any]:
        """Aggregates all currently running, queued, and recently finished checklists across all projects."""
        from datetime import datetime, timezone

        now_ts = datetime.now(timezone.utc).timestamp()
        sessions = await asyncio.to_thread(watcher.list_sessions, 30)
        sessions_by_id = {s.id: s for s in sessions}

        tasks: list[dict[str, Any]] = []
        covered_ids: set[str] = set()

        def _parse_ts(iso: str) -> float:
            try:
                return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
            except Exception:
                return 0.0

        def _step_stats(steps_list: list[Any]) -> dict[str, Any]:
            step_dicts = [{"title": st.title, "status": st.status} for st in steps_list]
            done_cnt = sum(1 for st in steps_list if st.status == "done")
            in_prog = [st.title for st in steps_list if st.status == "in_progress"]
            pend = [st.title for st in steps_list if st.status == "pending"]
            total = len(steps_list)
            pct = int(round((done_cnt / total) * 100)) if total else None
            return {
                "steps": step_dicts,
                "step_done": done_cnt,
                "step_in_progress": len(in_prog),
                "step_queued": len(pend),
                "step_total": total,
                "all_done": total > 0 and done_cnt == total,
                "progress_percent": pct,
                "in_progress_steps": in_prog,
                "pending_steps": pend,
            }

        # 1. Live running ACP sessions
        for rec_dict in await acp.list_sessions(sync=False):
            sid = str(rec_dict.get("session_id") or "")
            is_running = bool(rec_dict.get("running"))
            if not sid or not is_running:
                continue
            linked_src = str(rec_dict.get("linked_source_id") or "")
            covered_ids.add(sid)
            if linked_src:
                covered_ids.add(linked_src)

            current_action = "Se generează răspuns…"
            for m in reversed(rec_dict.get("messages") or []):
                if m.get("role") == "tool" and m.get("text"):
                    st = m.get("status") or ""
                    prefix = "Rulează: " if st not in ("completed", "done") else "Ultimul tool: "
                    current_action = f"{prefix}{str(m['text']).splitlines()[0][:90]}"
                    break

            sess_direct = sessions_by_id.get(sid)
            sess_linked = sessions_by_id.get(linked_src) if linked_src else None
            matched_sess = sess_direct if (sess_direct and sess_direct.steps) else (sess_linked or sess_direct)
            st_info = _step_stats(matched_sess.steps if matched_sess else [])
            # If the agent is actively running a new turn while previous steps were all done,
            # don't label the active turn as "Gata" — show the live running tool/action instead!
            if st_info["all_done"]:
                st_info["all_done"] = False
                st_info["stale_completed_steps"] = True
            else:
                st_info["stale_completed_steps"] = False
            in_prog = st_info["in_progress_steps"]

            tasks.append(
                {
                    "id": f"acp:{sid}",
                    "kind": "acp",
                    "session_id": sid,
                    "linked_source_id": linked_src,
                    "project_name": str(rec_dict.get("project_name") or (matched_sess.project_name if matched_sess else "") or "workspace"),
                    "title": str(rec_dict.get("title") or (matched_sess.title if matched_sess else sid[:8])),
                    "current_action": in_prog[0] if in_prog else current_action,
                    "detail": current_action if in_prog else "",
                    "is_running": True,
                    "updated_at": str(rec_dict.get("updated_at") or ""),
                    **st_info,
                }
            )

        # 2. Active laptop Desktop/CLI sessions or unfinished checklists (<6h) across all projects
        # Completed tasks (all_done and not actively running in ACP) are immediately excluded.
        for s in sessions:
            if s.id in covered_ids:
                continue
            st_info = _step_stats(s.steps)
            if st_info["all_done"]:
                continue
            age_s = max(0.0, now_ts - _parse_ts(s.updated_at)) if s.updated_at else 999999.0
            has_open_steps = (st_info["step_in_progress"] > 0 or st_info["step_queued"] > 0) and age_s < 6 * 3600
            if not s.is_active and not has_open_steps:
                continue

            in_prog = st_info["in_progress_steps"]
            current_action = (
                in_prog[0]
                if in_prog
                else (s.focus or s.last_message_preview or "Lucrează pe laptop…")
            )
            tasks.append(
                {
                    "id": f"session:{s.id}",
                    "kind": "session",
                    "session_id": s.id,
                    "linked_source_id": "",
                    "project_name": s.project_name or "workspace",
                    "title": s.title,
                    "current_action": current_action[:110],
                    "detail": s.focus if in_prog and s.focus and s.focus != in_prog[0] else "",
                    "is_running": bool(s.is_active),
                    "updated_at": s.updated_at,
                    **st_info,
                }
            )

        tasks.sort(
            key=lambda t: (t["is_running"], t["step_in_progress"] > 0, t["step_queued"] > 0, t["updated_at"]),
            reverse=True,
        )
        return {
            "active_count": len(tasks),
            "running_count": sum(1 for t in tasks if t["is_running"]),
            "total_done": sum(int(t["step_done"]) for t in tasks),
            "total_queued": sum(int(t["step_queued"]) for t in tasks),
            "total_steps": sum(int(t["step_total"]) for t in tasks),
            "tasks": tasks,
        }

    def _extract_message_suggestions(last_text: str) -> list[dict[str, str]]:
        """Extracts real follow-up options/suggestions written by the agent at the end of its reply."""
        import re

        text = (last_text or "").strip()
        if not text:
            return []
        lines = text.splitlines()
        # Scan backwards through the final ~28 lines for a trailing bulleted/numbered list
        tail = lines[-28:]
        bullet_re = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.+)$")
        bold_lead_re = re.compile(r"^\*\*([^*]{3,90})\*\*\s*(?:[:—–\-]\s*(.*))?$")
        md_strip_re = re.compile(r"\*\*|\*|`|\[([^\]]+)\]\([^)]+\)")

        def _strip_md(s: str) -> str:
            return md_strip_re.sub(lambda m: m.group(1) if m.group(1) else "", s).strip()

        # Find the last contiguous group of bullets near the end of the message
        groups: list[tuple[int, list[str]]] = []
        cur_start = -1
        cur_items: list[str] = []
        for idx, raw in enumerate(tail):
            m = bullet_re.match(raw)
            if m:
                if cur_start < 0:
                    cur_start = idx
                cur_items.append(m.group(1).strip())
            else:
                if cur_items:
                    groups.append((cur_start, cur_items))
                    cur_start = -1
                    cur_items = []
        if cur_items:
            groups.append((cur_start, cur_items))

        if not groups:
            return []

        # Inspect the last bullet group if it's introduced by a question or next-step heading
        g_start, g_items = groups[-1]
        header_lines = [ln.strip() for ln in tail[max(0, g_start - 3) : g_start] if ln.strip()]
        header_txt = " ".join(header_lines).lower()
        is_handoff = (
            "?" in header_txt
            or any(
                kw in header_txt
                for kw in (
                    "ce vrei",
                    "cum vrei",
                    "ce facem",
                    "mai departe",
                    "continu",
                    "următor",
                    "urmator",
                    "opțiun",
                    "optiun",
                    "sugest",
                    "next step",
                    "what next",
                    "choose",
                    "alege",
                )
            )
        )
        # Only treat trailing bullets as continuation options when they look like a handoff (2-5 items)
        if not is_handoff or not (2 <= len(g_items) <= 5):
            return []

        out: list[dict[str, str]] = []
        for item in g_items[:4]:
            bm = bold_lead_re.match(item)
            clean_full = _strip_md(item)
            if not clean_full:
                continue
            if bm:
                label = _strip_md(bm.group(1)).rstrip(":—–- ")
                prompt = clean_full
            else:
                # Split on colon/dash if short prefix exists
                if ":" in clean_full and len(clean_full.split(":", 1)[0]) <= 56:
                    label = clean_full.split(":", 1)[0].strip()
                else:
                    label = clean_full[:68] + ("…" if len(clean_full) > 68 else "")
                prompt = clean_full
            out.append({"label": label[:72], "prompt": prompt[:320], "tag": "reply"})
        return out

    def _resolve_full_last_assistant_text(conversation_id: str, provided_text: str = "") -> str:
        """Gets the freshest complete latest assistant message (following linked ACP chats first)."""
        candidates: list[str] = []

        def _collect_from_id(cid: str) -> None:
            if not cid:
                return
            acp_rec = acp.get_session(cid)
            if acp_rec:
                for m in reversed(acp_rec.get("messages") or []):
                    if m.get("role") == "assistant" and str(m.get("text") or "").strip():
                        candidates.append(str(m["text"]).strip())
                        break
            sess = watcher.get_session(cid)
            if sess:
                for m in reversed(sess.messages or []):
                    if m.role == "assistant" and m.text.strip():
                        candidates.append(m.text.strip())
                        break

        if conversation_id:
            # If this laptop session is linked to a live ACP chat, check the live ACP chat FIRST!
            link = store.get_session_link(conversation_id)
            if link and link.get("acp_session_id"):
                _collect_from_id(link["acp_session_id"])
            _collect_from_id(conversation_id)

        prov = (provided_text or "").strip()
        if prov:
            candidates.append(prov)

        for c in candidates:
            if _extract_message_suggestions(c):
                return c
        return candidates[0] if candidates else ""

    def _build_project_suggestions(
        project_name: str = "",
        conversation_id: str = "",
        last_text: str = "",
    ) -> list[dict[str, str]]:
        """Generates 3-4 contextual next-step suggestions, prioritizing the agent's own handoff options."""
        full_last = _resolve_full_last_assistant_text(conversation_id, last_text)
        if not full_last:
            full_last = (last_text or "").strip()

        # 0. Prioritize explicit suggestions/options written by the agent at the end of its last message!
        msg_sugs = _extract_message_suggestions(full_last)
        if len(msg_sugs) >= 2:
            return msg_sugs[:4]

        suggestions: list[dict[str, str]] = list(msg_sugs)
        seen: set[str] = {s["prompt"].strip().lower() for s in suggestions}

        def _add(label: str, prompt: str, tag: str = "next") -> None:
            key = prompt.strip().lower()
            if not key or key in seen or len(suggestions) >= 4:
                return
            seen.add(key)
            suggestions.append({"label": label.strip()[:72], "prompt": prompt.strip(), "tag": tag})

        # 1. Next pending / in-progress checklist step from the session or project
        steps = []
        if conversation_id:
            sess = watcher.get_session(conversation_id)
            if sess and sess.steps:
                steps = sess.steps
                if not project_name and sess.project_name:
                    project_name = sess.project_name
        proj = watcher.get_project(project_name) if project_name else None
        if not steps and proj and proj.steps:
            steps = proj.steps

        for st in steps:
            if st.status in ("in_progress", "pending"):
                _add(
                    f"Continuă: {st.title}",
                    f"Continuă cu următorul pas din plan: {st.title}",
                    "step",
                )
                break

        # 2. Contextual hints from the agent's last message (strictly project-agnostic)
        low = full_last.lower()
        if any(
            k in low
            for k in (
                "systemctl",
                "restart bridge",
                "repornește serviciul",
                "repornest",
                "restart service",
                "restart server",
            )
        ):
            _add(
                "Verifică live după restart",
                f"Verifică endpoint-urile live și logurile serviciului pentru {project_name or 'proiect'} ca să ne asigurăm că totul merge fără erori.",
                "verify",
            )
        has_error_hint = any(k in low for k in ("eroare", "error", "failed", "eșuat"))
        has_no_error_phrase = any(k in low for k in ("fără erori", "fara erori", "0 erori", "no error", "without error"))
        if has_error_hint and not has_no_error_phrase:
            _add(
                "Investighează și repară eroarea",
                f"Investighează cauza exactă a erorii din {project_name or 'proiect'}, aplică fix-ul și rulează testele.",
                "fix",
            )

        # 3. Real Git / workspace state of the project
        if proj:
            if proj.dirty_count > 0:
                _add(
                    f"Rulează testele în {proj.name}",
                    f"Rulează suita completă de teste în {proj.name} și repară orice problemă găsită.",
                    "test",
                )
                _add(
                    f"Verifică diff ({proj.dirty_count} fișiere)",
                    f"Fă un review rapid pe git diff în {proj.name} pentru cele {proj.dirty_count} fișiere modificate și verifică dacă lipsește ceva.",
                    "diff",
                )
                _add(
                    f"Pregătește commit ({proj.dirty_count} fișiere)",
                    f"Verifică git status & diff în {proj.name} și propune un mesaj curat de commit (fără push fără aprobare).",
                    "git",
                )
            else:
                _add(
                    f"Propune 3 îmbunătățiri pentru {proj.name}",
                    f"Analizează starea actuală a proiectului {proj.name} și propune 3 îmbunătățiri concrete cu impact mare din care să aleg.",
                    "idea",
                )
                _add(
                    f"Audit rapid de bug-uri în {proj.name}",
                    f"Fă un audit rapid de bug-uri, edge-case-uri și UI în {proj.name} și listează ce merită reparat.",
                    "audit",
                )

        # 4. Crisp fallback suggestions if still fewer than 3
        _add(
            "Rulează testele și verifică statusul",
            "Rulează testele automate și verifică dacă mai sunt probleme sau edge-case-uri rămase.",
            "test",
        )
        _add(
            "Rezumat scurt + următorul pas",
            "Fă un rezumat scurt cu ce s-a făcut și propune 3 direcții concrete pentru următorul pas.",
            "idea",
        )
        return suggestions[:4]

    @app.get("/api/suggestions")
    async def get_suggestions(
        project: str = Query(default=""),
        session_id: str = Query(default=""),
        last_text: str = Query(default=""),
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        items = await asyncio.to_thread(_build_project_suggestions, project, session_id, last_text[-2500:])
        return {"suggestions": items}

    @app.post("/api/suggestions")
    async def post_suggestions(
        req: SuggestionsRequest,
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        items = await asyncio.to_thread(_build_project_suggestions, req.project, req.session_id, req.last_text[-2500:])
        return {"suggestions": items}

    # ── Projects & Antigravity Sessions Progress ────────────────────────────────
    @app.get("/api/projects")
    async def list_projects(_: str = Depends(require_auth)) -> dict[str, Any]:
        projects = await asyncio.to_thread(watcher.list_projects)
        return {"projects": [p.model_dump() for p in projects]}

    @app.post("/api/projects")
    async def create_project(req: CreateProjectRequest, _: str = Depends(require_auth)) -> dict[str, Any]:
        try:
            new_dir = await asyncio.to_thread(
                watcher.create_project,
                req.name,
                init_git=req.init_git,
                install_hooks=req.install_hooks,
            )
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

        detail = await asyncio.to_thread(watcher.get_project, new_dir.name)
        ev = store.add_activity(
            kind="project_created",
            project_name=new_dir.name,
            title=f"Folder nou · {new_dir.name}",
            detail=str(new_dir),
            level="success",
        )
        await store.ws.broadcast("activity_event", ev.model_dump())

        acp_session = None
        if req.start_session:
            try:
                acp_session = await acp.create_session(
                    str(new_dir),
                    title=new_dir.name,
                    initial_prompt=req.initial_prompt,
                )
            except Exception as exc:
                raise HTTPException(status_code=503, detail=f"Folder creat ({new_dir.name}), dar ACP a dat eroare: {exc}")

        return {
            "project": detail.model_dump() if detail else {"name": new_dir.name, "path": str(new_dir)},
            "acp_session": acp_session,
        }

    @app.get("/api/projects/{name}")
    async def get_project(name: str, _: str = Depends(require_auth)) -> dict[str, Any]:
        detail = await asyncio.to_thread(watcher.get_project, name)
        if not detail:
            raise HTTPException(status_code=404, detail="Project not found")
        return detail.model_dump()

    @app.get("/api/projects/{name}/diff")
    async def get_project_diff(
        name: str,
        file: str | None = Query(default=None),
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        diff_text = await asyncio.to_thread(watcher.get_project_diff, name, file)
        return {"project": name, "file": file, "diff": diff_text}

    @app.get("/api/projects/{name}/files")
    async def list_project_files(
        name: str,
        dir: str = Query(default=""),
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(watcher.list_project_files, name, dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/projects/{name}/file")
    async def read_project_file(
        name: str,
        path: str = Query(...),
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(watcher.read_project_file, name, path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/projects/{name}/search")
    async def search_project_files(
        name: str,
        q: str = Query(default=""),
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(watcher.search_project, name, q)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/projects/{name}/action")
    async def project_action(
        name: str,
        req: ProjectActionRequest,
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            res = await asyncio.to_thread(watcher.run_project_action, name, req.action, req.message)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        ev = store.add_activity(
            kind="project_action",
            project_name=name,
            title=f"{req.action} · {name} ({'OK' if res['ok'] else 'ERR'})",
            detail=res.get("output", "")[:240],
            level="success" if res["ok"] else "error",
        )
        await store.ws.broadcast("activity_event", ev.model_dump())
        return res

    @app.post("/api/projects/{name}/exec")
    async def project_exec(
        name: str,
        req: ProjectExecRequest,
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            res = await asyncio.to_thread(watcher.exec_project_command, name, req.command, req.timeout_s)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        ev = store.add_activity(
            kind="project_exec",
            project_name=name,
            title=f"$ {req.command[:60]}",
            detail=res.get("output", "")[:240],
            level="success" if res["ok"] else "warning",
        )
        await store.ws.broadcast("activity_event", ev.model_dump())
        return res

    def _resolve_session_acp_target(session_id: str, detail: Any) -> tuple[str | None, str]:
        proj_path = watcher.resolve_project_path(detail.project_name)
        default_cwd = str(proj_path) if proj_path else (cfg_mgr.config.workspace_roots[0] if cfg_mgr.config.workspace_roots else str(Path.home()))
        if detail.source_dir == "antigravity-cli":
            return session_id, default_cwd
        link = store.get_session_link(session_id)
        if link:
            return link["acp_session_id"], link["cwd"] or default_cwd
        return None, default_cwd

    async def _apply_acp_preferences(
        acp_sid: str,
        session_dict: dict[str, Any],
        *,
        model_id: str = "",
        mode_id: str = "",
    ) -> dict[str, Any]:
        updated = session_dict
        if model_id and model_id != updated.get("current_model_id"):
            avail_ids = {m["id"] for m in updated.get("available_models") or []}
            if not avail_ids or model_id in avail_ids:
                try:
                    updated = await acp.set_model(acp_sid, model_id)
                except Exception:
                    pass
        if mode_id and mode_id != updated.get("current_mode_id"):
            avail_modes = {m["id"] for m in updated.get("available_modes") or []}
            if not avail_modes or mode_id in avail_modes:
                try:
                    updated = await acp.set_mode(acp_sid, mode_id)
                except Exception:
                    pass
        return updated

    @app.get("/api/sessions")
    async def list_sessions(_: str = Depends(require_auth)) -> dict[str, Any]:
        sessions = await asyncio.to_thread(watcher.list_sessions, 35)
        return {"sessions": [s.model_dump() for s in sessions]}

    @app.get("/api/sessions/{session_id}")
    async def get_session(session_id: str, _: str = Depends(require_auth)) -> dict[str, Any]:
        detail = await asyncio.to_thread(watcher.get_session, session_id)
        if not detail:
            raise HTTPException(status_code=404, detail="Session not found")
        payload = detail.model_dump()
        link = store.get_session_link(session_id)
        pending_stop = store.find_pending_stop_reply(session_id)
        linked_acp_id = link["acp_session_id"] if link else (session_id if detail.source_dir == "antigravity-cli" else None)
        payload["linked_acp_session_id"] = linked_acp_id
        payload["has_pending_stop_reply"] = pending_stop is not None

        prefs = store.get_session_prefs(session_id)
        linked_rec = acp.get_session(linked_acp_id) if linked_acp_id else None
        if linked_rec and linked_rec.get("available_models"):
            avail_models = list(linked_rec["available_models"])
            avail_modes = list(linked_rec.get("available_modes") or [])
        else:
            cat = await acp.get_catalog()
            avail_models = list(cat.get("available_models") or [])
            avail_modes = list(cat.get("available_modes") or [])

        cur_model = ""
        if linked_rec and linked_rec.get("current_model_id"):
            cur_model = str(linked_rec["current_model_id"])
        elif prefs.get("model_id"):
            cur_model = prefs["model_id"]
        elif detail.model:
            cur_model = detail.model
        elif avail_models:
            cur_model = avail_models[0]["id"]

        if cur_model and avail_models and not any(m["id"] == cur_model for m in avail_models):
            avail_models = [{"id": cur_model, "name": cur_model}, *avail_models]

        cur_mode = ""
        if linked_rec and linked_rec.get("current_mode_id"):
            cur_mode = str(linked_rec["current_mode_id"])
        elif prefs.get("mode_id"):
            cur_mode = prefs["mode_id"]
        elif avail_modes:
            cur_mode = avail_modes[0]["id"]

        payload["available_models"] = avail_models
        payload["current_model_id"] = cur_model
        payload["available_modes"] = avail_modes
        payload["current_mode_id"] = cur_mode
        payload["model_live_linked"] = bool(linked_acp_id)
        return payload

    @app.post("/api/sessions/{session_id}/model")
    async def set_laptop_session_model(
        session_id: str,
        req: AcpSetModelRequest,
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        model_id = req.model_id.strip()
        if not model_id:
            raise HTTPException(status_code=400, detail="model_id nu poate fi gol")
        detail = await asyncio.to_thread(watcher.get_session, session_id)
        if not detail:
            raise HTTPException(status_code=404, detail="Sesiunea nu a fost găsită")

        prefs = store.save_session_prefs(session_id, model_id=model_id)
        target_acp_id, target_cwd = _resolve_session_acp_target(session_id, detail)

        if target_acp_id:
            try:
                await acp.load_session(target_acp_id, cwd=target_cwd)
                updated = await acp.set_model(target_acp_id, model_id)
                return {
                    "session_id": session_id,
                    "acp_session_id": target_acp_id,
                    "current_model_id": updated["current_model_id"],
                    "current_mode_id": updated.get("current_mode_id", prefs["mode_id"]),
                    "applied_live": True,
                    "acp_session": updated,
                }
            except Exception as exc:
                raise HTTPException(status_code=400, detail=str(exc))

        await store.ws.broadcast(
            "session_prefs_updated",
            {"session_id": session_id, "current_model_id": prefs["model_id"], "current_mode_id": prefs["mode_id"]},
        )
        return {
            "session_id": session_id,
            "acp_session_id": None,
            "current_model_id": prefs["model_id"],
            "current_mode_id": prefs["mode_id"],
            "applied_live": False,
            "acp_session": None,
        }

    @app.post("/api/sessions/{session_id}/mode")
    async def set_laptop_session_mode(
        session_id: str,
        req: AcpSetModeRequest,
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        mode_id = req.mode_id.strip()
        if not mode_id:
            raise HTTPException(status_code=400, detail="mode_id nu poate fi gol")
        detail = await asyncio.to_thread(watcher.get_session, session_id)
        if not detail:
            raise HTTPException(status_code=404, detail="Sesiunea nu a fost găsită")

        prefs = store.save_session_prefs(session_id, mode_id=mode_id)
        target_acp_id, target_cwd = _resolve_session_acp_target(session_id, detail)

        if target_acp_id:
            try:
                await acp.load_session(target_acp_id, cwd=target_cwd)
                updated = await acp.set_mode(target_acp_id, mode_id)
                return {
                    "session_id": session_id,
                    "acp_session_id": target_acp_id,
                    "current_model_id": updated.get("current_model_id", prefs["model_id"]),
                    "current_mode_id": updated["current_mode_id"],
                    "applied_live": True,
                    "acp_session": updated,
                }
            except Exception as exc:
                raise HTTPException(status_code=400, detail=str(exc))

        await store.ws.broadcast(
            "session_prefs_updated",
            {"session_id": session_id, "current_model_id": prefs["model_id"], "current_mode_id": prefs["mode_id"]},
        )
        return {
            "session_id": session_id,
            "acp_session_id": None,
            "current_model_id": prefs["model_id"],
            "current_mode_id": prefs["mode_id"],
            "applied_live": False,
            "acp_session": None,
        }

    @app.post("/api/sessions/{session_id}/reply")
    async def reply_to_laptop_session(
        session_id: str,
        req: SessionReplyRequest,
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        text = req.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Mesajul nu poate fi gol")

        if req.model_id.strip() or req.mode_id.strip():
            store.save_session_prefs(
                session_id,
                model_id=req.model_id.strip() or None,
                mode_id=req.mode_id.strip() or None,
            )

        # 1. If this laptop Desktop conversation is currently waiting on a Stop hook, continue it live!
        pending_stop = store.find_pending_stop_reply(session_id)
        if pending_stop:
            store.resolve_approval(pending_stop.id, decision="continue", answer_text=text)
            await store.ws.broadcast("inbox_updated", {"resolved_id": pending_stop.id})
            return {"mode": "desktop_hook", "continued": True, "session_id": session_id}

        detail = await asyncio.to_thread(watcher.get_session, session_id)
        if not detail:
            raise HTTPException(status_code=404, detail="Sesiunea nu a fost găsită")

        proj_path = watcher.resolve_project_path(detail.project_name)
        cwd = str(proj_path) if proj_path else cfg_mgr.config.workspace_roots[0]
        prefs = store.get_session_prefs(session_id)
        desired_model = req.model_id.strip() or prefs.get("model_id", "") or detail.model
        desired_mode = req.mode_id.strip() or prefs.get("mode_id", "")

        # 2. If this is already a CLI/ACP session, load it natively via `agy acp` and send prompt
        if detail.source_dir == "antigravity-cli":
            try:
                loaded = await acp.load_session(session_id, cwd=cwd)
                await _apply_acp_preferences(
                    session_id,
                    loaded,
                    model_id=req.model_id.strip() or prefs.get("model_id", ""),
                    mode_id=desired_mode,
                )
                await acp.send_prompt(session_id, text)
                return {
                    "mode": "acp_native",
                    "acp_session_id": session_id,
                    "session": acp.get_session(session_id),
                }
            except Exception as exc:
                raise HTTPException(status_code=503, detail=str(exc))

        # 3. Laptop Desktop conversation -> reuse linked ACP session or create one seeded with its context
        link = store.get_session_link(session_id)
        if link:
            acp_sid = link["acp_session_id"]
            try:
                loaded = await acp.load_session(acp_sid, cwd=link["cwd"])
                await _apply_acp_preferences(
                    acp_sid,
                    loaded,
                    model_id=req.model_id.strip() or prefs.get("model_id", ""),
                    mode_id=desired_mode,
                )
                await acp.send_prompt(acp_sid, text)
                return {
                    "mode": "acp_linked",
                    "acp_session_id": acp_sid,
                    "session": acp.get_session(acp_sid),
                }
            except Exception:
                # Fall through to create a fresh linked session if previous one was cleaned
                pass

        # Build concise context handoff from the laptop conversation transcript
        ctx_lines = [
            f"[Context preluat din sesiunea de pe laptop: '{detail.title}' (proiect: {detail.project_name or Path(cwd).name})]"
        ]
        if detail.focus:
            ctx_lines.append(f"Focus curent: {detail.focus}")
        if detail.steps:
            steps_txt = ", ".join(f"{s.title} [{s.status}]" for s in detail.steps)
            ctx_lines.append(f"Checklist: {steps_txt}")
        if detail.artifacts:
            ctx_lines.append("Artefacte: " + ", ".join(a.name for a in detail.artifacts[:8]))
        recent_msgs = [m for m in detail.messages if m.text.strip()][-6:]
        if recent_msgs:
            ctx_lines.append("Ultimele mesaje din conversație:")
            for m in recent_msgs:
                role = "User" if m.role == "user" else "Agent"
                ctx_lines.append(f"- {role}: {m.text.strip()[:350]}")
        ctx_lines.append("\n[Mesaj nou de la utilizator de pe iPhone]:\n" + text)
        seeded_prompt = "\n".join(ctx_lines)

        try:
            created = await acp.create_session(
                cwd=cwd,
                title=detail.title[:56] or (detail.project_name or "Sesiune"),
                linked_source_id=session_id,
            )
            acp_sid = created["session_id"]
            store.save_session_link(session_id, acp_sid, cwd, created["title"])
            await _apply_acp_preferences(acp_sid, created, model_id=desired_model, mode_id=desired_mode)
            await acp.send_prompt(acp_sid, seeded_prompt, display_text=text)
            return {
                "mode": "acp_linked",
                "acp_session_id": acp_sid,
                "session": acp.get_session(acp_sid),
            }
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc))

    @app.get("/api/sessions/{session_id}/artifacts/{filename}")
    async def get_artifact(
        session_id: str,
        filename: str,
        _: str = Depends(require_auth),
    ) -> Response:
        path = watcher.resolve_artifact_path(session_id, filename)
        if not path:
            raise HTTPException(status_code=404, detail="Artifact not found")
        if path.suffix.lower() in (".md", ".markdown", ".txt", ".json", ".log"):
            return PlainTextResponse(path.read_text(encoding="utf-8", errors="replace"))
        return FileResponse(path)

    # ── ACP Live Chat (`agy acp`) ───────────────────────────────────────────────
    @app.get("/api/acp/status")
    async def acp_status(_: str = Depends(require_auth)) -> dict[str, Any]:
        return await acp.status()

    @app.get("/api/acp/catalog")
    async def acp_catalog(_: str = Depends(require_auth)) -> dict[str, Any]:
        return await acp.get_catalog()

    @app.get("/api/acp/sessions")
    async def acp_list_sessions(
        sync: bool = Query(default=False),
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        return {"sessions": await acp.list_sessions(sync=sync), "status": await acp.status()}

    @app.post("/api/acp/sessions")
    async def acp_create_session(req: AcpCreateSessionRequest, _: str = Depends(require_auth)) -> dict[str, Any]:
        cwd = Path(req.cwd).expanduser().resolve()
        if not cwd.exists() or not cwd.is_dir():
            raise HTTPException(status_code=400, detail="Project directory does not exist")
        try:
            created = await acp.create_session(
                str(cwd),
                title=req.title,
            )
            sid = created["session_id"]
            if req.model_id.strip() or req.mode_id.strip():
                created = await _apply_acp_preferences(
                    sid,
                    created,
                    model_id=req.model_id.strip(),
                    mode_id=req.mode_id.strip(),
                )
            if req.initial_prompt.strip():
                await acp.send_prompt(sid, req.initial_prompt.strip())
                created = acp.get_session(sid) or created
            return created
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc))

    @app.post("/api/acp/sessions/{session_id}/load")
    async def acp_load_session(
        session_id: str,
        cwd: str = Query(default=""),
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            return await acp.load_session(session_id, cwd=cwd)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc))

    @app.get("/api/acp/sessions/{session_id}")
    async def acp_get_session(session_id: str, _: str = Depends(require_auth)) -> dict[str, Any]:
        rec = acp.get_session(session_id)
        if not rec:
            raise HTTPException(status_code=404, detail="ACP session not found")
        return rec

    @app.post("/api/acp/sessions/{session_id}/prompt")
    async def acp_send_prompt(
        session_id: str,
        req: AcpPromptRequest,
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            return await acp.send_prompt(session_id, req.text)
        except KeyError:
            raise HTTPException(status_code=404, detail="ACP session not found")
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc))

    @app.post("/api/acp/sessions/{session_id}/cancel")
    async def acp_cancel(session_id: str, _: str = Depends(require_auth)) -> dict[str, Any]:
        try:
            return await acp.cancel_session(session_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="ACP session not found")

    @app.post("/api/acp/sessions/{session_id}/model")
    async def acp_set_model(
        session_id: str,
        req: AcpSetModelRequest,
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            updated = await acp.set_model(session_id, req.model_id)
            store.save_session_prefs(session_id, model_id=req.model_id)
            link = store.get_session_link_by_acp(session_id)
            if link:
                store.save_session_prefs(link["source_session_id"], model_id=req.model_id)
            return updated
        except KeyError:
            raise HTTPException(status_code=404, detail="ACP session not found")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/acp/sessions/{session_id}/mode")
    async def acp_set_mode(
        session_id: str,
        req: AcpSetModeRequest,
        _: str = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            updated = await acp.set_mode(session_id, req.mode_id)
            store.save_session_prefs(session_id, mode_id=req.mode_id)
            link = store.get_session_link_by_acp(session_id)
            if link:
                store.save_session_prefs(link["source_session_id"], mode_id=req.mode_id)
            return updated
        except KeyError:
            raise HTTPException(status_code=404, detail="ACP session not found")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.delete("/api/acp/sessions/{session_id}")
    async def acp_delete(session_id: str, _: str = Depends(require_auth)) -> dict[str, Any]:
        try:
            return await acp.delete_session(session_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="ACP session not found")

    # ── Web Push (iOS Safari 16.4+ PWA) ─────────────────────────────────────────
    @app.get("/api/push/vapid-public-key")
    async def get_vapid_key(_: str = Depends(require_auth)) -> dict[str, Any]:
        return {"publicKey": cfg_mgr.config.vapid_public_key}

    @app.post("/api/push/subscribe")
    async def push_subscribe(req: PushSubscriptionRequest, _: str = Depends(require_auth)) -> dict[str, Any]:
        store.save_push_subscription(req.endpoint, req.keys, req.device_label)
        return {"subscribed": True, "total": len(store.list_push_subscriptions())}

    @app.delete("/api/push/subscriptions")
    async def push_clear(_: str = Depends(require_auth)) -> dict[str, Any]:
        removed = store.clear_push_subscriptions()
        return {"cleared": removed}

    @app.post("/api/push/test")
    async def push_test(_: str = Depends(require_auth)) -> dict[str, Any]:
        return await push.notify(
            title="AgyRemote • Notificare test",
            body="Conexiunea push cu iPhone-ul funcționează perfect!",
            tag="agy-test",
            url="/#inbox",
        )

    # ── Localhost Antigravity Hooks & MCP Endpoints ─────────────────────────────
    @app.post("/api/hooks/session-start")
    async def hook_session_start(
        req: SessionStartHookRequest,
        _: None = Depends(require_hook_auth),
    ) -> dict[str, Any]:
        proj = _project_name_from_paths(req.workspacePaths, req.cwd)
        ev = store.add_activity(
            kind="session_start",
            project_name=proj,
            conversation_id=req.conversationId,
            title=f"Sesiune pornită • {proj or 'workspace'}",
            detail=f"Model: {req.modelName or 'auto'}",
            level="info",
        )
        await store.ws.broadcast("activity_event", ev.model_dump())
        return {}

    @app.post("/api/hooks/pre-tool")
    async def hook_pre_tool(
        req: PreToolHookRequest,
        _: None = Depends(require_hook_auth),
    ) -> dict[str, Any]:
        tc = req.toolCall or {}
        tool_name = str(tc.get("name") or "")
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        proj = _project_name_from_paths(req.workspacePaths, req.cwd)
        risk = classify_tool_risk(tool_name, args, req.workspacePaths)
        title, summary = format_tool_summary(tool_name, args)

        cfg = cfg_mgr.config
        policy = cfg.hook_policy

        # Never gate in Turbo mode, when Bedside Mode is OFF, for our own mobile MCP tools,
        # or when no iPhone is reachable (no WS clients and no Push subscriptions).
        if (
            not cfg.bedside_mode
            or policy.execution_mode != "request_review"
            or "agy_remote" in tool_name.lower()
            or "mobile" in tool_name.lower()
        ):
            return {"decision": "allow"}

        if store.ws.active_count == 0 and len(store.list_push_subscriptions()) == 0:
            return {"decision": "allow"}

        should_gate = policy.strict_mode or (tool_name in policy.gate_tools)
        if risk == "low" and policy.auto_allow_readonly_commands and not policy.strict_mode:
            should_gate = False

        if not should_gate:
            return {"decision": "allow"}

        item = store.create_approval(
            kind="permission",
            source="hook",
            conversation_id=req.conversationId,
            project_name=proj,
            tool_name=tool_name,
            title=title,
            summary=summary,
            args=args,
            options=[
                ApprovalOption(id="allow", label="Permite", kind="allow_once"),
                ApprovalOption(id="deny", label="Refuză", kind="reject_once"),
            ],
            allow_freeform=True,
            risk_level=risk,
            timeout_s=policy.permission_timeout_s,
        )
        await store.ws.broadcast("inbox_updated", {"item": item.model_dump()})
        ev = store.add_activity(
            kind="approval_requested",
            project_name=proj,
            conversation_id=req.conversationId,
            title=f"Așteaptă aprobare: {title}",
            detail=summary,
            level="warning" if risk == "high" else "info",
        )
        await store.ws.broadcast("activity_event", ev.model_dump())
        await push.notify(
            title=f"Permisiune ({risk.upper()}) • {proj or 'Antigravity'}",
            body=f"{title}: {summary[:140]}",
            tag=f"perm-{item.id}",
            url="/#inbox",
        )

        resolved = await store.wait_for_decision(item.id, timeout_s=policy.permission_timeout_s)
        if not resolved or resolved.status != "resolved":
            return {
                "decision": policy.timeout_fallback,
                "reason": "AgyRemote timed out waiting for iPhone response.",
            }

        if resolved.decision == "allow":
            resp: dict[str, Any] = {"decision": "allow"}
            if resolved.answer_text:
                resp["reason"] = f"Approved from iPhone: {resolved.answer_text}"
            return resp
        return {
            "decision": "deny",
            "reason": resolved.answer_text or "Denied from iPhone via AgyRemote.",
        }

    @app.post("/api/hooks/post-tool")
    async def hook_post_tool(
        req: PostToolHookRequest,
        _: None = Depends(require_hook_auth),
    ) -> dict[str, Any]:
        tc = req.toolCall or {}
        tool_name = str(tc.get("name") or "")
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        proj = _project_name_from_paths(req.workspacePaths, req.cwd)

        # Special task-completion Push notifications whenever update_steps marks tasks done
        if tool_name == "update_steps":
            raw_steps = args.get("steps")
            if isinstance(raw_steps, str):
                try:
                    raw_steps = json.loads(raw_steps)
                except Exception:
                    raw_steps = []
            if isinstance(raw_steps, list) and raw_steps:
                conv_key = req.conversationId or proj or "default"
                prev_done = done_steps_cache.setdefault(conv_key, set())
                now_done = [str(s.get("title", "")).strip() for s in raw_steps if isinstance(s, dict) and s.get("status") == "done" and s.get("title")]
                newly_done = [t for t in now_done if t not in prev_done]
                prev_done.update(now_done)
                total = len(raw_steps)
                done_cnt = len(now_done)
                if newly_done:
                    all_done = done_cnt >= total
                    notif_title = (
                        f"🎉 Toate taskurile gata ({done_cnt}/{total}) • {proj or 'Antigravity'}"
                        if all_done
                        else f"✅ Task gata ({done_cnt}/{total}) • {proj or 'Antigravity'}"
                    )
                    notif_body = newly_done[-1] if not all_done else "Toți pașii au fost finalizați. Intră să alegi ce facem mai departe!"
                    ev = store.add_activity(
                        kind="progress",
                        project_name=proj,
                        conversation_id=req.conversationId,
                        title=notif_title,
                        detail=notif_body,
                        level="success",
                        meta={"done": done_cnt, "total": total},
                    )
                    await store.ws.broadcast("activity_event", ev.model_dump())
                    if cfg_mgr.config.bedside_mode:
                        await push.notify(
                            title=notif_title,
                            body=notif_body,
                            tag=f"steps-{conv_key[:8]}",
                            url="/#projects",
                        )
            return {}

        title, summary = format_tool_summary(tool_name, args)
        ev = store.add_activity(
            kind="tool_done",
            project_name=proj,
            conversation_id=req.conversationId,
            title=f"{'Eroare ' if req.error else ''}{title}",
            detail=req.error or summary,
            level="error" if req.error else "info",
        )
        await store.ws.broadcast("activity_event", ev.model_dump())
        return {}

    @app.post("/api/hooks/stop")
    async def hook_stop(
        req: StopHookRequest,
        _: None = Depends(require_hook_auth),
    ) -> dict[str, Any]:
        proj = _project_name_from_paths(req.workspacePaths, req.cwd)
        cfg = cfg_mgr.config

        # Extract the agent's latest message from transcriptPath if available
        last_agent_msg = ""
        if req.transcriptPath:
            tpath = Path(req.transcriptPath)
            if tpath.exists():
                try:
                    lines = tpath.read_text(encoding="utf-8", errors="replace").splitlines()[-20:]
                    for ln in reversed(lines):
                        obj = json.loads(ln)
                        if obj.get("type") == "PLANNER_RESPONSE" and obj.get("content"):
                            last_agent_msg = str(obj["content"]).strip()
                            break
                except Exception:
                    pass

        ev = store.add_activity(
            kind="turn_stopped",
            project_name=proj,
            conversation_id=req.conversationId,
            title=f"Agentul s-a oprit • {proj or 'Antigravity'}",
            detail=last_agent_msg[:300] or req.terminationReason,
            level="success" if req.terminationReason == "NO_TOOL_CALL" else "warning",
        )
        await store.ws.broadcast("activity_event", ev.model_dump())

        # Active ACP live chat sessions already stream responses & push notifications via acp_manager;
        # avoid creating duplicate Stop-hook Inbox cards or duplicate Push alerts for them.
        if req.conversationId and acp.get_session(req.conversationId) is not None:
            return {}

        if not cfg.bedside_mode or not cfg.hook_policy.stop_hook_enabled or req.continuationActive:
            if cfg.bedside_mode:
                await push.notify(
                    title=f"Gata • {proj or 'Antigravity'}",
                    body=last_agent_msg[:180] or "Sesiunea s-a încheiat.",
                    tag=f"stop-{req.conversationId[:8]}",
                    url="/#projects",
                )
            return {}

        # Don't block Stop hook if no phone is reachable via WS or Push
        if store.ws.active_count == 0 and len(store.list_push_subscriptions()) == 0:
            return {}

        # Auto-expire any older pending stop_reply card for the same conversation so Inbox never piles up
        if req.conversationId:
            for old in store.list_approvals(limit=40):
                if (
                    old.status == "pending"
                    and old.kind == "stop_reply"
                    and old.conversation_id == req.conversationId
                ):
                    store.resolve_approval(old.id, decision="superseded", status="expired")

        custom_sugs = await asyncio.to_thread(_build_project_suggestions, proj, req.conversationId, last_agent_msg)
        stop_options = [
            ApprovalOption(id=f"sug_{i}", label=s["label"], kind="suggestion", description=s["prompt"])
            for i, s in enumerate(custom_sugs[:3])
        ]
        stop_options.append(ApprovalOption(id="stop", label="OK, lasă în pauză", kind="stop"))

        item = store.create_approval(
            kind="stop_reply",
            source="hook",
            conversation_id=req.conversationId,
            project_name=proj,
            tool_name="stop_hook",
            title=f"Task gata • {proj or 'Antigravity'} — Ce facem mai departe?",
            summary=last_agent_msg[:1000] or f"Am terminat taskurile ({req.terminationReason}). Alege o sugestie sau scrie ce vrei să fac în continuare.",
            options=stop_options,
            allow_freeform=True,
            risk_level="low",
            timeout_s=cfg.hook_policy.stop_hook_wait_s,
        )
        await store.ws.broadcast("inbox_updated", {"item": item.model_dump()})
        await push.notify(
            title=f"Gata • {proj or 'Antigravity'} — Ce facem după?",
            body=last_agent_msg[:180] or "Am terminat taskurile. Spune-mi ce vrei să fac mai departe!",
            tag=f"stop-{item.id}",
            url="/#inbox",
        )

        resolved = await store.wait_for_decision(item.id, timeout_s=cfg.hook_policy.stop_hook_wait_s)
        if resolved and resolved.status == "resolved" and resolved.decision in ("continue", "answer") and resolved.answer_text:
            return {
                "decision": "continue",
                "reason": f"User replied from iPhone (what to do next): {resolved.answer_text}",
            }
        return {}

    @app.post("/api/mcp/ask")
    async def mcp_ask(
        req: McpAskRequest,
        _: None = Depends(require_hook_auth),
    ) -> dict[str, Any]:
        options = [ApprovalOption(id=f"opt_{i}", label=opt, kind="choice") for i, opt in enumerate(req.options)]
        if req.kind == "permission" and not options:
            options = [
                ApprovalOption(id="allow", label="Permite", kind="allow_once"),
                ApprovalOption(id="deny", label="Refuză", kind="reject_once"),
            ]
        item = store.create_approval(
            kind=req.kind,
            source="mcp",
            conversation_id=req.conversation_id,
            project_name=req.project_name,
            tool_name="ask_user_mobile" if req.kind == "question" else "request_mobile_approval",
            title=req.question,
            summary=req.context,
            options=options,
            allow_freeform=req.allow_freeform,
            multi_select=req.multi_select,
            risk_level=req.risk_level,
            timeout_s=req.timeout_s,
        )
        await store.ws.broadcast("inbox_updated", {"item": item.model_dump()})
        await push.notify(
            title=f"Întrebare • {req.project_name or 'Antigravity'}",
            body=req.question[:180],
            tag=f"ask-{item.id}",
            url="/#inbox",
        )
        resolved = await store.wait_for_decision(item.id, timeout_s=req.timeout_s)
        if not resolved or resolved.status != "resolved":
            return {"status": "timeout", "answered": False, "decision": "expired"}
        return {
            "status": "answered",
            "answered": True,
            "decision": resolved.decision,
            "answer_text": resolved.answer_text or "",
            "selected_options": resolved.selected_options,
        }

    @app.post("/api/mcp/progress")
    async def mcp_progress(
        req: McpProgressRequest,
        _: None = Depends(require_hook_auth),
    ) -> dict[str, Any]:
        title = f"Progres {req.percent}% • {req.project_name or 'Proiect'}" if req.percent is not None else f"Progres • {req.project_name or 'Proiect'}"
        ev = store.add_activity(
            kind="progress",
            project_name=req.project_name,
            conversation_id=req.conversation_id,
            title=title,
            detail=req.summary,
            level=req.status,
            meta={"percent": req.percent} if req.percent is not None else {},
        )
        await store.ws.broadcast("activity_event", ev.model_dump())
        await push.notify(title=title, body=req.summary[:180], tag=f"prog-{req.project_name or 'all'}", url="/#projects")
        return {"ok": True, "event_id": ev.id}

    # ── WebSocket Live Stream ───────────────────────────────────────────────────
    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket, token: str = Query(default="")) -> None:
        if not token or not secrets.compare_digest(token, cfg_mgr.config.api_token):
            await ws.close(code=4401)
            return
        await store.ws.connect(ws)
        try:
            await ws.send_text(
                json.dumps(
                    {
                        "type": "hello",
                        "data": {
                            "machine_name": cfg_mgr.config.machine_name,
                            "bedside_mode": cfg_mgr.config.bedside_mode,
                            "pending_count": sum(1 for i in store.list_approvals(50) if i.status == "pending"),
                        },
                    }
                )
            )
            while True:
                msg = await ws.receive_text()
                if msg == "ping":
                    await ws.send_text(json.dumps({"type": "pong"}))
        except WebSocketDisconnect:
            pass
        finally:
            await store.ws.disconnect(ws)

    # ── iOS PWA Static Serving ──────────────────────────────────────────────────
    if PWA_DIR.exists():
        @app.get("/manifest.webmanifest")
        async def pwa_manifest() -> FileResponse:
            return FileResponse(PWA_DIR / "manifest.webmanifest", media_type="application/manifest+json")

        @app.get("/sw.js")
        async def pwa_sw() -> FileResponse:
            return FileResponse(
                PWA_DIR / "sw.js",
                media_type="application/javascript",
                headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
            )

        app.mount("/static", StaticFiles(directory=str(PWA_DIR)), name="pwa_static")

        @app.get("/", response_class=FileResponse)
        async def pwa_index() -> FileResponse:
            return FileResponse(PWA_DIR / "index.html")

    return app
