from __future__ import annotations

import asyncio
import json
import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import ConfigManager
from .models import ApprovalOption
from .push import PushDispatcher
from .store import BridgeStore, utc_now_iso

logger = logging.getLogger("agy_remote.acp")


_IPHONE_HANDOFF_MARKER = "[Mesaj nou de la utilizator de pe iPhone]:"


def _clean_display_user_text(text: str) -> str:
    if text.startswith("[Context preluat din sesiunea de pe laptop:") and _IPHONE_HANDOFF_MARKER in text:
        after = text.split(_IPHONE_HANDOFF_MARKER, 1)[1].strip()
        if after:
            return after
    return text


@dataclass
class AcpChatMessage:
    role: str  # user | assistant | thought | tool | system
    text: str
    timestamp: str = field(default_factory=utc_now_iso)
    tool_name: str = ""
    status: str = ""
    tool_call_id: str = ""


@dataclass
class AcpSessionRecord:
    session_id: str
    cwd: str
    title: str
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    running: bool = False
    loaded: bool = True
    linked_source_id: str = ""
    current_model_id: str = ""
    available_models: list[dict[str, str]] = field(default_factory=list)
    current_mode_id: str = ""
    available_modes: list[dict[str, str]] = field(default_factory=list)
    messages: list[AcpChatMessage] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "cwd": self.cwd,
            "project_name": Path(self.cwd).name if self.cwd else "",
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "running": self.running,
            "loaded": self.loaded,
            "linked_source_id": self.linked_source_id,
            "current_model_id": self.current_model_id,
            "available_models": self.available_models,
            "current_mode_id": self.current_mode_id,
            "available_modes": self.available_modes,
            "messages": [
                {
                    "role": m.role,
                    "text": _clean_display_user_text(m.text) if m.role == "user" else m.text,
                    "timestamp": m.timestamp,
                    "tool_name": m.tool_name,
                    "status": m.status,
                    "tool_call_id": m.tool_call_id,
                }
                for m in self.messages[-160:]
            ],
        }


class AcpManager:
    """Manages an Antigravity `agy acp` JSON-RPC 2.0 stdio server subprocess.

    Supports:
      - Persistent session listing (`session/list`) & reloading (`session/load`)
      - Creating new sessions (`session/new`) in any workspace directory
      - Live streaming (`user_message_chunk`, `agent_message_chunk`, `agent_thought_chunk`,
        `tool_call`, `session_info_update`)
      - Smart permission bridging (`session/request_permission`):
          * Turbo mode: auto-allows so bedside chats flow smoothly
          * Request Review mode: sends approval card to iPhone Inbox
    """

    def __init__(self, store: BridgeStore, push: PushDispatcher, cfg_mgr: ConfigManager | None = None) -> None:
        self.store = store
        self.push = push
        self.cfg_mgr = cfg_mgr
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._write_lock = asyncio.Lock()
        self._start_lock = asyncio.Lock()
        self._initialized = False
        self._agent_info: dict[str, Any] = {}
        self._auth_required = False
        self._last_error = ""
        self._sessions: dict[str, AcpSessionRecord] = {}
        self._hidden_ids: set[str] = set(self.store.get_meta("acp_hidden_ids") or [])
        saved_open = self.store.get_meta("acp_open_ids")
        self._has_open_prefs: bool = isinstance(saved_open, list)
        self._open_ids: set[str] = set(saved_open) if isinstance(saved_open, list) else set()
        self._synced_remote_list = False
        self._replaying_sessions: set[str] = set()
        cached_cat = self.store.get_meta("acp_catalog") or {}
        self._catalog_models: list[dict[str, str]] = list(cached_cat.get("models") or [])
        self._catalog_modes: list[dict[str, str]] = list(cached_cat.get("modes") or [])

    def _persist_tab_prefs(self) -> None:
        self._has_open_prefs = True
        self.store.set_meta("acp_open_ids", sorted(self._open_ids))
        self.store.set_meta("acp_hidden_ids", sorted(self._hidden_ids))

    @property
    def is_available(self) -> bool:
        return shutil.which("agy") is not None

    async def status(self) -> dict[str, Any]:
        running = self._proc is not None and self._proc.returncode is None
        return {
            "binary_found": self.is_available,
            "running": running,
            "initialized": self._initialized and running,
            "agent_info": self._agent_info,
            "auth_required": self._auth_required,
            "last_error": self._last_error,
            "session_count": len(self._sessions),
            "login_hint": "Run `agy login` in your terminal on Linux if ACP reports authentication required.",
        }

    async def ensure_started(self) -> bool:
        async with self._start_lock:
            if self._proc is not None and self._proc.returncode is None and self._initialized:
                return True
            if not self.is_available:
                self._last_error = "`agy` binary not found in PATH"
                return False

            await self.stop()
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    "agy",
                    "acp",
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    limit=32 * 1024 * 1024,
                )
            except Exception as exc:
                self._last_error = f"Failed to spawn `agy acp`: {exc}"
                return False

            self._reader_task = asyncio.create_task(self._read_stdout_loop())
            self._stderr_task = asyncio.create_task(self._read_stderr_loop())

            try:
                resp = await self._request(
                    "initialize",
                    {
                        "protocolVersion": 1,
                        "clientInfo": {"name": "AgyRemote", "version": "1.1.0"},
                        "clientCapabilities": {},
                    },
                    timeout=15.0,
                )
                self._agent_info = resp.get("agentInfo", {})
                self._initialized = True
                self._last_error = ""
                return True
            except Exception as exc:
                self._last_error = f"ACP initialize failed: {exc}"
                await self.stop()
                return False

    async def stop(self) -> None:
        self._initialized = False
        self._synced_remote_list = False
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(RuntimeError("ACP process stopped"))
        self._pending.clear()
        if self._reader_task:
            self._reader_task.cancel()
            self._reader_task = None
        if self._stderr_task:
            self._stderr_task.cancel()
            self._stderr_task = None
        if self._proc and self._proc.returncode is None:
            try:
                self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=3.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        self._proc = None

    async def _send_json(self, obj: dict[str, Any]) -> None:
        if not self._proc or not self._proc.stdin:
            raise RuntimeError("ACP process is not running")
        line = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            self._proc.stdin.write(line)
            await self._proc.stdin.drain()

    async def _request(self, method: str, params: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = fut
        await self._send_json({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(req_id, None)

    async def _read_stderr_loop(self) -> None:
        assert self._proc and self._proc.stderr
        try:
            while True:
                line = await self._proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    logger.debug("acp stderr: %s", text[:300])
        except asyncio.CancelledError:
            return

    async def _read_stdout_loop(self) -> None:
        assert self._proc and self._proc.stdout
        try:
            while True:
                raw = await self._proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                await self._handle_incoming(msg)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("ACP stdout reader error: %s", exc)
        finally:
            self._initialized = False

    async def _handle_incoming(self, msg: dict[str, Any]) -> None:
        if "id" in msg and ("result" in msg or "error" in msg) and "method" not in msg:
            req_id = msg["id"]
            fut = self._pending.get(req_id)
            if fut and not fut.done():
                if "error" in msg:
                    err = msg["error"]
                    err_msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                    if "auth" in err_msg.lower():
                        self._auth_required = True
                    fut.set_exception(RuntimeError(err_msg))
                else:
                    fut.set_result(msg.get("result") or {})
            return

        method = msg.get("method", "")
        params = msg.get("params") or {}

        if method == "session/request_permission" and "id" in msg:
            asyncio.create_task(self._handle_permission_request(msg["id"], params))
            return

        if method == "session/update":
            await self._handle_session_update(params)
            return

        if "id" in msg and method:
            await self._send_json(
                {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "error": {"code": -32601, "message": f"Unsupported client method: {method}"},
                }
            )

    def _is_turbo_mode(self) -> bool:
        if self.cfg_mgr is None:
            return False
        return self.cfg_mgr.config.hook_policy.execution_mode != "request_review"

    async def _handle_permission_request(self, rpc_id: Any, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        tool_call = params.get("toolCall") or {}
        raw_options = params.get("options") or []

        options: list[ApprovalOption] = []
        for opt in raw_options:
            if not isinstance(opt, dict):
                continue
            options.append(
                ApprovalOption(
                    id=str(opt.get("optionId") or opt.get("id") or ""),
                    label=str(opt.get("name") or opt.get("label") or opt.get("optionId") or "Option"),
                    kind=str(opt.get("kind") or "choice"),
                )
            )

        # In Turbo mode, auto-allow ACP tool calls so bedside chats never stall on routine actions
        if self._is_turbo_mode():
            chosen = next((o.id for o in options if "allow" in o.kind.lower()), options[0].id if options else "")
            if chosen:
                await self._send_json(
                    {"jsonrpc": "2.0", "id": rpc_id, "result": {"outcome": {"outcome": "selected", "optionId": chosen}}}
                )
                return

        tool_title = str(tool_call.get("title") or tool_call.get("name") or tool_call.get("kind") or "Tool Permission")
        tool_name = str(tool_call.get("name") or tool_call.get("kind") or "acp_tool")
        raw_input = tool_call.get("rawInput") or tool_call.get("args") or tool_call.get("content") or {}
        summary = json.dumps(raw_input, ensure_ascii=False)[:600] if raw_input else tool_title

        rec = self._sessions.get(session_id)
        proj_name = Path(rec.cwd).name if rec and rec.cwd else ""

        item = self.store.create_approval(
            kind="acp_permission",
            source="acp",
            conversation_id=session_id,
            project_name=proj_name,
            tool_name=tool_name,
            title=tool_title,
            summary=summary,
            args={"toolCall": tool_call},
            options=options,
            allow_freeform=False,
            risk_level="medium",
            timeout_s=300,
        )
        await self.store.ws.broadcast("inbox_updated", {"item": item.model_dump()})
        await self.push.notify(
            title=f"Permisiune ACP · {proj_name or 'Antigravity'}",
            body=tool_title,
            tag=f"perm-{item.id}",
            url="/#inbox",
        )

        resolved = await self.store.wait_for_decision(item.id, timeout_s=300)
        if not resolved or resolved.status != "resolved":
            result_payload: dict[str, Any] = {"outcome": {"outcome": "cancelled"}}
        else:
            chosen_id = resolved.option_id
            if not chosen_id and options:
                want_allow = resolved.decision == "allow"
                for opt in options:
                    if want_allow and "allow" in opt.kind.lower():
                        chosen_id = opt.id
                        break
                    if not want_allow and ("reject" in opt.kind.lower() or "deny" in opt.kind.lower()):
                        chosen_id = opt.id
                        break
                if not chosen_id:
                    chosen_id = options[0].id if want_allow else options[-1].id
            if chosen_id:
                result_payload = {"outcome": {"outcome": "selected", "optionId": chosen_id}}
            else:
                result_payload = {"outcome": {"outcome": "cancelled"}}

        try:
            await self._send_json({"jsonrpc": "2.0", "id": rpc_id, "result": result_payload})
        except Exception as exc:
            logger.warning("Failed sending ACP permission response: %s", exc)

    async def _handle_session_update(self, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId") or "")
        update = params.get("update") or {}
        u_type = str(update.get("sessionUpdate") or update.get("type") or "")

        rec = self._sessions.get(session_id)
        if not rec:
            rec = AcpSessionRecord(session_id=session_id, cwd="", title=f"Chat {session_id[:6]}")
            self._sessions[session_id] = rec

        if u_type == "session_info_update":
            new_title = str(update.get("title") or "").strip()
            if new_title:
                rec.title = new_title
                rec.updated_at = utc_now_iso()
                if session_id not in self._replaying_sessions:
                    await self.store.ws.broadcast("acp_session_updated", {"session_id": session_id, "title": new_title})
            return

        text_delta = ""
        content = update.get("content")
        if isinstance(content, dict) and content.get("type") == "text":
            text_delta = str(content.get("text") or "")
        elif isinstance(content, str):
            text_delta = content

        if u_type in ("user_message_chunk", "user_message"):
            if text_delta:
                if rec.messages and rec.messages[-1].role == "user" and session_id in self._replaying_sessions:
                    rec.messages[-1].text += text_delta
                else:
                    rec.messages.append(AcpChatMessage(role="user", text=text_delta))
        elif u_type in ("agent_message_chunk", "agent_message"):
            if rec.messages and rec.messages[-1].role == "assistant":
                rec.messages[-1].text += text_delta
            else:
                rec.messages.append(AcpChatMessage(role="assistant", text=text_delta))
        elif u_type in ("agent_thought_chunk", "agent_thought"):
            if rec.messages and rec.messages[-1].role == "thought":
                rec.messages[-1].text += text_delta
            else:
                rec.messages.append(AcpChatMessage(role="thought", text=text_delta))
        elif u_type in ("tool_call", "tool_call_update"):
            t_id = str(update.get("toolCallId") or "")
            t_title = str(update.get("title") or update.get("name") or update.get("kind") or "tool")
            t_status = str(update.get("status") or "running")
            t_name = str(update.get("name") or update.get("kind") or "")
            existing = None
            if t_id:
                for m in reversed(rec.messages[-20:]):
                    if m.role == "tool" and m.tool_call_id == t_id:
                        existing = m
                        break
            if existing is not None:
                if t_title and t_title != "tool":
                    existing.text = t_title
                if t_status:
                    existing.status = t_status
            else:
                rec.messages.append(
                    AcpChatMessage(
                        role="tool",
                        text=t_title,
                        tool_name=t_name,
                        status=t_status,
                        tool_call_id=t_id,
                    )
                )
        else:
            return

        rec.updated_at = utc_now_iso()
        if session_id not in self._replaying_sessions:
            await self.store.ws.broadcast(
                "acp_update",
                {
                    "session_id": session_id,
                    "update_type": u_type,
                    "delta": text_delta,
                    "update": update,
                },
            )

    async def sync_saved_sessions(self) -> None:
        """Syncs metadata for open ACP tabs without flooding the tab bar with old chats.

        - If the user already has persisted open tabs (`acp_open_ids`), only those tabs are restored.
        - On a fresh start with no saved open tabs yet, only the single most recent non-hidden
          session is opened by default; all older chats stay accessible under "Sesiuni laptop".
        """
        if not self.is_available:
            return
        ok = await self.ensure_started()
        if not ok:
            return
        try:
            res = await self._request("session/list", {}, timeout=10.0)
            self._auth_required = False
            self._synced_remote_list = True
            raw_list = [r for r in (res.get("sessions") or []) if isinstance(r, dict) and r.get("sessionId")]
            raw_list.sort(key=lambda r: str(r.get("updatedAt") or ""), reverse=True)

            # On first run with no persisted tab preferences, seed only the latest non-hidden session
            if not self._has_open_prefs and not self._sessions:
                for raw in raw_list:
                    sid = str(raw.get("sessionId") or "")
                    if sid and sid not in self._hidden_ids:
                        self._open_ids.add(sid)
                        self._persist_tab_prefs()
                        break

            for raw in raw_list:
                sid = str(raw.get("sessionId") or "")
                if not sid or sid in self._hidden_ids:
                    continue
                if sid not in self._sessions and sid not in self._open_ids:
                    continue
                cwd = str(raw.get("cwd") or "")
                title = str(raw.get("title") or Path(cwd).name or f"Chat {sid[:6]}")
                updated = str(raw.get("updatedAt") or utc_now_iso())
                link = self.store.get_session_link_by_acp(sid)
                linked_src = link["source_session_id"] if link else ""
                if sid not in self._sessions:
                    self._sessions[sid] = AcpSessionRecord(
                        session_id=sid,
                        cwd=cwd,
                        title=title,
                        created_at=updated,
                        updated_at=updated,
                        loaded=False,
                        linked_source_id=linked_src,
                    )
                else:
                    if title and self._sessions[sid].title == Path(cwd).name:
                        self._sessions[sid].title = title
                    if linked_src and not self._sessions[sid].linked_source_id:
                        self._sessions[sid].linked_source_id = linked_src
        except Exception as exc:
            logger.debug("session/list skipped: %s", exc)

    async def load_session(self, session_id: str, cwd: str = "", *, mark_open: bool = True) -> dict[str, Any]:
        """Loads an existing saved ACP/CLI session with its full message history."""
        ok = await self.ensure_started()
        if not ok:
            raise RuntimeError(self._last_error or "ACP server unavailable")

        rec = self._sessions.get(session_id)
        use_cwd = cwd or (rec.cwd if rec else "")
        if not use_cwd:
            roots = self.cfg_mgr.config.workspace_roots if self.cfg_mgr else []
            use_cwd = roots[0] if roots else str(Path.home())

        if rec and rec.loaded and rec.messages:
            if mark_open and (session_id not in self._open_ids or session_id in self._hidden_ids):
                self._hidden_ids.discard(session_id)
                self._open_ids.add(session_id)
                self._persist_tab_prefs()
            return rec.to_dict()

        if not rec:
            link = self.store.get_session_link_by_acp(session_id)
            rec = AcpSessionRecord(
                session_id=session_id,
                cwd=use_cwd,
                title=Path(use_cwd).name or f"Chat {session_id[:6]}",
                loaded=False,
                linked_source_id=link["source_session_id"] if link else "",
            )
            self._sessions[session_id] = rec
        else:
            rec.messages.clear()
            if not rec.linked_source_id:
                link = self.store.get_session_link_by_acp(session_id)
                if link:
                    rec.linked_source_id = link["source_session_id"]

        if mark_open:
            self._hidden_ids.discard(session_id)
            self._open_ids.add(session_id)
            self._persist_tab_prefs()
        self._replaying_sessions.add(session_id)
        try:
            res = await self._request(
                "session/load",
                {"sessionId": session_id, "cwd": use_cwd, "mcpServers": []},
                timeout=20.0,
            )
            self._apply_session_meta(rec, res)
            rec.loaded = True
            rec.cwd = use_cwd
            self._auth_required = False
        finally:
            self._replaying_sessions.discard(session_id)

        if mark_open:
            await self.store.ws.broadcast("acp_session_created", rec.to_dict())
        return rec.to_dict()

    async def list_sessions(self, sync: bool = False) -> list[dict[str, Any]]:
        if sync or not self._synced_remote_list:
            await self.sync_saved_sessions()
        return [
            r.to_dict()
            for r in sorted(self._sessions.values(), key=lambda x: x.updated_at, reverse=True)
        ]

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        rec = self._sessions.get(session_id)
        return rec.to_dict() if rec else None

    async def create_session(
        self,
        cwd: str,
        title: str = "",
        initial_prompt: str = "",
        linked_source_id: str = "",
    ) -> dict[str, Any]:
        ok = await self.ensure_started()
        if not ok:
            raise RuntimeError(self._last_error or "ACP server could not start")
        res = await self._request("session/new", {"cwd": cwd, "mcpServers": []}, timeout=25.0)
        self._auth_required = False
        sid = str(res.get("sessionId") or "")
        if not sid:
            raise RuntimeError(f"ACP session/new returned no sessionId: {res}")
        rec = AcpSessionRecord(
            session_id=sid,
            cwd=cwd,
            title=title or f"{Path(cwd).name or 'Workspace'}",
            loaded=True,
            linked_source_id=linked_source_id,
        )
        self._apply_session_meta(rec, res)
        self._sessions[sid] = rec
        self._hidden_ids.discard(sid)
        self._open_ids.add(sid)
        self._persist_tab_prefs()
        await self.store.ws.broadcast("acp_session_created", rec.to_dict())
        if initial_prompt.strip():
            await self.send_prompt(sid, initial_prompt.strip())
        return rec.to_dict()

    async def send_prompt(
        self,
        session_id: str,
        text: str,
        *,
        display_text: str | None = None,
    ) -> dict[str, Any]:
        rec = self._sessions.get(session_id)
        if not rec:
            raise KeyError("ACP session not found")
        ok = await self.ensure_started()
        if not ok:
            raise RuntimeError(self._last_error or "ACP server unavailable")
        if not rec.loaded:
            await self.load_session(session_id, rec.cwd)

        shown = display_text if display_text is not None else text
        rec.messages.append(AcpChatMessage(role="user", text=shown))
        rec.running = True
        rec.updated_at = utc_now_iso()
        await self.store.ws.broadcast("acp_turn_started", {"session_id": session_id, "text": shown})

        async def _run_turn() -> None:
            try:
                res = await self._request(
                    "session/prompt",
                    {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
                    timeout=900.0,
                )
                stop_reason = str(res.get("stopReason") or "end_turn")
                rec.updated_at = utc_now_iso()
                await self.store.ws.broadcast(
                    "acp_turn_finished",
                    {"session_id": session_id, "stop_reason": stop_reason},
                )
                last_reply = ""
                for m in reversed(rec.messages):
                    if m.role == "assistant" and m.text.strip():
                        last_reply = m.text.strip()
                        break
                ev = self.store.add_activity(
                    kind="acp_event",
                    project_name=Path(rec.cwd).name if rec.cwd else "",
                    conversation_id=session_id,
                    title=f"Gata · {rec.title}",
                    detail=last_reply[:240],
                    level="success",
                )
                await self.store.ws.broadcast("activity_event", ev.model_dump())
                await self.push.notify(
                    title=f"Răspuns nou · {Path(rec.cwd).name or rec.title}",
                    body=last_reply[:180] or "Agentul a terminat. Ce facem mai departe?",
                    tag=f"acp-{session_id[:8]}",
                    url="/#chat",
                )
            except Exception as exc:
                rec.messages.append(AcpChatMessage(role="system", text=f"Error: {exc}"))
                await self.store.ws.broadcast("acp_turn_error", {"session_id": session_id, "error": str(exc)})
            finally:
                rec.running = False

        asyncio.create_task(_run_turn())
        return {"accepted": True, "session_id": session_id}

    def _apply_session_meta(self, rec: AcpSessionRecord, res: dict[str, Any]) -> None:
        models = res.get("models") or {}
        if isinstance(models, dict):
            avail = models.get("availableModels") or []
            if isinstance(avail, list) and avail:
                rec.available_models = [
                    {"id": str(m.get("modelId") or ""), "name": str(m.get("name") or m.get("modelId") or "")}
                    for m in avail
                    if isinstance(m, dict) and m.get("modelId")
                ]
            cur_m = models.get("currentModelId") or ""
            if cur_m:
                rec.current_model_id = str(cur_m)
            elif rec.available_models and not rec.current_model_id:
                rec.current_model_id = rec.available_models[0]["id"]

        modes = res.get("modes") or {}
        if isinstance(modes, dict):
            avail_modes = modes.get("availableModes") or []
            if isinstance(avail_modes, list) and avail_modes:
                rec.available_modes = [
                    {"id": str(m.get("id") or ""), "name": str(m.get("name") or m.get("id") or "")}
                    for m in avail_modes
                    if isinstance(m, dict) and m.get("id")
                ]
            cur_mode = modes.get("currentModeId") or ""
            if cur_mode:
                rec.current_mode_id = str(cur_mode)

        changed_cat = False
        if rec.available_models and rec.available_models != self._catalog_models:
            self._catalog_models = list(rec.available_models)
            changed_cat = True
        if rec.available_modes and rec.available_modes != self._catalog_modes:
            self._catalog_modes = list(rec.available_modes)
            changed_cat = True
        if changed_cat:
            self.store.set_meta(
                "acp_catalog",
                {"models": self._catalog_models, "modes": self._catalog_modes},
            )

    async def get_catalog(self) -> dict[str, list[dict[str, str]]]:
        """Returns cached available models & modes, probing a saved ACP session once if needed."""
        for rec in self._sessions.values():
            if rec.available_models and not self._catalog_models:
                self._catalog_models = list(rec.available_models)
            if rec.available_modes and not self._catalog_modes:
                self._catalog_modes = list(rec.available_modes)

        if not self._catalog_models and self.is_available:
            try:
                await self.sync_saved_sessions()
                candidates = sorted(self._sessions.values(), key=lambda x: x.updated_at, reverse=True)
                if candidates:
                    await self.load_session(candidates[0].session_id, candidates[0].cwd, mark_open=False)
            except Exception as exc:
                logger.debug("Catalog probe skipped: %s", exc)

        return {
            "available_models": list(self._catalog_models),
            "available_modes": list(self._catalog_modes),
        }

    async def set_model(self, session_id: str, model_id: str) -> dict[str, Any]:
        rec = self._sessions.get(session_id)
        if not rec:
            raise KeyError("ACP session not found")
        ok = await self.ensure_started()
        if not ok:
            raise RuntimeError(self._last_error or "ACP server unavailable")
        if not rec.loaded:
            await self.load_session(session_id, rec.cwd)
        await self._request("session/set_model", {"sessionId": session_id, "modelId": model_id}, timeout=10.0)
        rec.current_model_id = model_id
        rec.updated_at = utc_now_iso()
        await self.store.ws.broadcast(
            "acp_session_updated",
            {
                "session_id": session_id,
                "current_model_id": rec.current_model_id,
                "current_mode_id": rec.current_mode_id,
            },
        )
        return rec.to_dict()

    async def set_mode(self, session_id: str, mode_id: str) -> dict[str, Any]:
        rec = self._sessions.get(session_id)
        if not rec:
            raise KeyError("ACP session not found")
        ok = await self.ensure_started()
        if not ok:
            raise RuntimeError(self._last_error or "ACP server unavailable")
        if not rec.loaded:
            await self.load_session(session_id, rec.cwd)
        await self._request("session/set_mode", {"sessionId": session_id, "modeId": mode_id}, timeout=10.0)
        rec.current_mode_id = mode_id
        rec.updated_at = utc_now_iso()
        await self.store.ws.broadcast(
            "acp_session_updated",
            {
                "session_id": session_id,
                "current_model_id": rec.current_model_id,
                "current_mode_id": rec.current_mode_id,
            },
        )
        return rec.to_dict()

    async def cancel_session(self, session_id: str) -> dict[str, Any]:
        if session_id not in self._sessions:
            raise KeyError("ACP session not found")
        await self._send_json({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session_id}})
        self._sessions[session_id].running = False
        return {"cancelled": True, "session_id": session_id}

    async def delete_session(self, session_id: str) -> dict[str, Any]:
        rec = self._sessions.pop(session_id, None)
        self._open_ids.discard(session_id)
        self._hidden_ids.add(session_id)
        self._persist_tab_prefs()
        if not rec:
            raise KeyError("ACP session not found")
        if rec.running and self._proc and self._proc.returncode is None:
            try:
                await self._send_json({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session_id}})
            except Exception:
                pass
        await self.store.ws.broadcast("acp_session_deleted", {"session_id": session_id})
        return {"deleted": True, "session_id": session_id}
