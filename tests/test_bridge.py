from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from bridge.app import create_app
from bridge.store import classify_tool_risk, is_readonly_shell_command

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_risk_classification() -> None:
    assert classify_tool_risk("read_file", {"Path": "/tmp/a"}) == "low"
    assert classify_tool_risk("run_command", {"CommandLine": "git status"}) == "low"
    assert classify_tool_risk("run_command", {"CommandLine": "pytest -q"}) == "medium"
    assert classify_tool_risk("run_command", {"CommandLine": "rm -rf build/"}) == "high"
    assert classify_tool_risk("run_command", {"CommandLine": "git push origin main"}) == "high"
    assert classify_tool_risk("write_file", {"Path": "/etc/hosts"}, ["/home/user/proj"]) == "high"
    assert is_readonly_shell_command("git status") is True
    assert is_readonly_shell_command("git status && rm -rf /") is False


def test_tailscale_https_preferred_as_primary_url(monkeypatch: pytest.MonkeyPatch) -> None:
    from bridge import config as cfg_mod

    monkeypatch.setattr(
        cfg_mod,
        "_detect_tailscale_status",
        lambda: {
            "tailscale_ip": "100.64.0.10",
            "tailscale_dns": "laptop.tail1234.ts.net",
            "tailscale_https_url": "https://laptop.tail1234.ts.net",
            "tailscale_serve_active": True,
        },
    )
    net = cfg_mod.detect_network_addresses(8765)
    assert net["primary_url"] == "https://laptop.tail1234.ts.net"
    assert net["tailscale_https_url"] == "https://laptop.tail1234.ts.net"
    assert net["tailscale_serve_active"] is True


def test_pairing_auth_and_mode(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path)
    client = TestClient(app)
    cfg = app.state.cfg_mgr.config

    # Unauthenticated request rejected
    assert client.get("/api/inbox").status_code == 401

    # Wrong pairing code rejected
    assert client.post("/api/pair/exchange", json={"code": "000000"}).status_code == 401

    # Valid pairing code succeeds
    r = client.post("/api/pair/exchange", json={"code": cfg.pairing_code, "device_name": "Test iPhone"})
    assert r.status_code == 200
    token = r.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Info, PWA assets, VAPID key, and QR PNG work
    info = client.get("/api/info", headers=headers)
    assert info.status_code == 200
    assert info.json()["bedside_mode"] is False

    vapid = client.get("/api/push/vapid-public-key", headers=headers)
    assert vapid.status_code == 200
    assert len(vapid.json()["publicKey"]) > 40

    # Verify generated VAPID PEM parses cleanly into Vapid01 for pywebpush
    from py_vapid import Vapid, Vapid01
    v_obj = Vapid.from_pem(cfg.vapid_private_key.encode("utf-8"))
    assert isinstance(v_obj, Vapid01)
    signed = v_obj.sign({"sub": "mailto:agyremote@example.com", "aud": "https://web.push.apple.com"})
    assert "Authorization" in signed

    qr = client.get("/api/pair/qr.png", headers=headers)
    assert qr.status_code == 200
    assert qr.headers["content-type"] == "image/png"

    assert client.get("/").status_code == 200
    assert client.get("/manifest.webmanifest").status_code == 200
    assert client.get("/sw.js").status_code == 200

    # Toggle Bedside Mode
    m = client.post("/api/mode", headers=headers, json={"bedside_mode": True, "stop_hook_wait_s": 45})
    assert m.status_code == 200
    assert m.json()["bedside_mode"] is True
    assert m.json()["hook_policy"]["stop_hook_wait_s"] == 45

    # Simulate, decide, and clear inbox history
    sim = client.post("/api/inbox/simulate", headers=headers).json()
    client.post(f"/api/inbox/{sim['id']}/decide", headers=headers, json={"decision": "allow"}).raise_for_status()
    clr = client.post("/api/inbox/clear-history", headers=headers)
    assert clr.status_code == 200
    assert clr.json()["cleared"] >= 1

    # Dismiss single pending card & clear-all inbox (pending + history)
    sim2 = client.post("/api/inbox/simulate", headers=headers).json()
    dis = client.post(f"/api/inbox/{sim2['id']}/dismiss", headers=headers)
    assert dis.status_code == 200
    assert dis.json()["dismissed"] is True
    assert client.post(f"/api/inbox/{sim2['id']}/dismiss", headers=headers).status_code == 404

    sim3 = client.post("/api/inbox/simulate", headers=headers).json()
    sim4 = client.post("/api/inbox/simulate", headers=headers).json()
    client.post(f"/api/inbox/{sim3['id']}/decide", headers=headers, json={"decision": "allow"}).raise_for_status()
    clr_all = client.post("/api/inbox/clear-all", headers=headers)
    assert clr_all.status_code == 200
    assert clr_all.json()["cleared"] >= 2
    assert client.get("/api/inbox", headers=headers).json()["items"] == []

    # Push clear endpoint works
    assert client.delete("/api/push/subscriptions", headers=headers).status_code == 200

    # WebSocket live handshake & ping/pong
    with client.websocket_connect(f"/ws?token={token}") as ws:
        hello = json.loads(ws.receive_text())
        assert hello["type"] == "hello"
        assert hello["data"]["bedside_mode"] is True
        ws.send_text("ping")
        pong = json.loads(ws.receive_text())
        assert pong["type"] == "pong"


def test_watcher_reads_transcript_steps_and_git_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj_dir = tmp_path / "workspaces" / "demo_proj"
    proj_dir.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=proj_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=proj_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=proj_dir, check=True)
    (proj_dir / "main.py").write_text("print('hello')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=proj_dir, check=True)
    subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=proj_dir, check=True, capture_output=True)
    (proj_dir / "main.py").write_text("print('hello bedside')\n", encoding="utf-8")

    brain_dir = tmp_path / "brain"
    conv_dir = brain_dir / "conv-12345"
    logs_dir = conv_dir / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True)
    (conv_dir / "plan.md").write_text("# Plan\n- Step 1\n", encoding="utf-8")

    transcript_lines = [
        {
            "step_index": 0,
            "type": "USER_INPUT",
            "created_at": "2026-12-21T20:00:00Z",
            "content": "<USER_REQUEST>\nBuild bedside app\n</USER_REQUEST>",
        },
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-21T20:00:05Z",
            "model": "gemini-4-neon",
            "content": "Working on demo_proj now!",
            "tool_calls": [
                {"name": "update_focus", "args": {"focus": '"Building API endpoints"'}},
                {
                    "name": "update_steps",
                    "args": {
                        "steps": json.dumps(
                            [
                                {"title": "Init repo", "status": "done"},
                                {"title": "Build server", "status": "in_progress"},
                            ]
                        )
                    },
                },
                {"name": "read_file", "args": {"Path": json.dumps(str(proj_dir / "main.py"))}},
            ],
        },
    ]
    (logs_dir / "transcript.jsonl").write_text(
        "\n".join(json.dumps(x) for x in transcript_lines) + "\n", encoding="utf-8"
    )

    monkeypatch.setenv("AGY_REMOTE_WORKSPACE_ROOTS", str(tmp_path / "workspaces"))
    monkeypatch.setenv("AGY_REMOTE_BRAIN_DIRS", str(brain_dir))
    app = create_app(data_dir=tmp_path / "data")
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {app.state.cfg_mgr.config.api_token}"}

    projs = client.get("/api/projects", headers=headers).json()["projects"]
    assert len(projs) == 1
    p = projs[0]
    assert p["name"] == "demo_proj"
    assert p["dirty_count"] == 1
    assert p["progress_percent"] == 50
    assert p["latest_focus"] == "Building API endpoints"

    diff = client.get("/api/projects/demo_proj/diff", headers=headers).json()["diff"]
    assert "+print('hello bedside')" in diff

    sess = client.get("/api/sessions/conv-12345", headers=headers).json()
    assert sess["step_done"] == 1
    assert sess["step_total"] == 2
    assert len(sess["artifacts"]) == 1

    art = client.get("/api/sessions/conv-12345/artifacts/plan.md", headers=headers)
    assert art.status_code == 200
    assert "# Plan" in art.text

    # Create a new project folder from phone API
    cp = client.post(
        "/api/projects",
        headers=headers,
        json={"name": "bedside-idea", "init_git": True, "install_hooks": True, "start_session": False},
    )
    assert cp.status_code == 200
    created_dir = tmp_path / "workspaces" / "bedside-idea"
    assert created_dir.is_dir()
    assert (created_dir / ".git").exists()
    assert (created_dir / ".agents" / "hooks.json").exists()

    # Reject path traversal and duplicate folder names
    assert client.post("/api/projects", headers=headers, json={"name": "../evil"}).status_code == 400
    assert client.post("/api/projects", headers=headers, json={"name": "bedside-idea"}).status_code == 409

    # Replying to a laptop session while a Stop hook is pending resolves it directly!
    stop_item = app.state.store.create_approval(
        kind="stop_reply",
        source="hook",
        conversation_id="conv-12345",
        project_name="demo_proj",
        title="Task gata",
    )
    rep = client.post("/api/sessions/conv-12345/reply", headers=headers, json={"text": "Continuă cu testele"})
    assert rep.status_code == 200
    assert rep.json()["mode"] == "desktop_hook"
    updated_item = app.state.store.get_approval(stop_item.id)
    assert updated_item is not None and updated_item.decision == "continue"
    assert updated_item.answer_text == "Continuă cu testele"

    # System telemetry endpoint
    sys_r = client.get("/api/system", headers=headers)
    assert sys_r.status_code == 200
    assert sys_r.json()["cpu_cores"] >= 1
    assert sys_r.json()["mem_total_gb"] > 0
    assert isinstance(sys_r.json().get("listening_ports"), list)

    # Project file browser, code search & code reader + path traversal blocked
    files_r = client.get("/api/projects/demo_proj/files", headers=headers)
    assert files_r.status_code == 200
    assert any(e["name"] == "main.py" for e in files_r.json()["entries"])

    search_r = client.get("/api/projects/demo_proj/search", params={"q": "bedside"}, headers=headers)
    assert search_r.status_code == 200
    sdata = search_r.json()
    assert any(m["path"] == "main.py" and m["line"] == 1 and "bedside" in m["text"] for m in sdata["matches"])

    file_r = client.get("/api/projects/demo_proj/file", params={"path": "main.py"}, headers=headers)
    assert file_r.status_code == 200
    assert "hello bedside" in file_r.json()["content"]
    assert client.get("/api/projects/demo_proj/file", params={"path": "../../etc/passwd"}, headers=headers).status_code == 404

    # Quick shell exec & git commit action
    ex_r = client.post("/api/projects/demo_proj/exec", headers=headers, json={"command": "echo bedside_ok"})
    assert ex_r.status_code == 200
    assert ex_r.json()["ok"] is True
    assert "bedside_ok" in ex_r.json()["output"]

    cm_r = client.post("/api/projects/demo_proj/action", headers=headers, json={"action": "git_commit", "message": "From phone"})
    assert cm_r.status_code == 200
    assert cm_r.json()["ok"] is True


@pytest.fixture()
def live_bridge(tmp_path: Path):
    """Starts a real Uvicorn server on an ephemeral localhost port for hook & MCP E2E tests."""
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    app = create_app(data_dir=tmp_path)
    cfg = app.state.cfg_mgr.config
    cfg.port = port
    cfg.bedside_mode = True
    cfg.hook_policy.execution_mode = "request_review"
    cfg.hook_policy.permission_timeout_s = 15
    cfg.hook_policy.stop_hook_wait_s = 15
    app.state.cfg_mgr.save()
    # Register a dummy push subscription so server knows a phone is reachable
    app.state.store.save_push_subscription(
        "https://web.push.apple.com/test-sub",
        {"p256dh": "test", "auth": "test"},
        "Test iPhone",
    )

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    for _ in range(40):
        try:
            if httpx.get(f"{base_url}/api/health", timeout=0.5).status_code == 200:
                break
        except Exception:
            time.sleep(0.1)

    yield {"base_url": base_url, "token": cfg.api_token, "hook_secret": cfg.hook_secret, "data_dir": tmp_path}
    server.should_exit = True
    thread.join(timeout=3)


def test_hook_pre_tool_and_stop_end_to_end(live_bridge: dict) -> None:
    base = live_bridge["base_url"]
    headers = {"Authorization": f"Bearer {live_bridge['token']}"}
    env = dict(os.environ)
    env["AGY_REMOTE_URL"] = base
    env["AGY_REMOTE_HOOK_SECRET"] = live_bridge["hook_secret"]
    env["AGY_REMOTE_DATA_DIR"] = str(live_bridge["data_dir"])
    hook_py = str(REPO_ROOT / "integrations" / "hooks" / "agy_remote_hook.py")

    # 1. Start PreToolUse hook subprocess for a risky command; it should block waiting for iPhone
    pre_payload = {
        "hookEventName": "PreToolUse",
        "conversationId": "conv-e2e",
        "workspacePaths": [str(REPO_ROOT)],
        "toolCall": {"id": "t1", "name": "run_command", "args": {"CommandLine": "rm -rf dist/"}},
    }
    proc = subprocess.Popen(
        [sys.executable, hook_py, "--event", "PreToolUse"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(pre_payload))
    proc.stdin.close()

    # Poll inbox until pending card appears, then deny with note from iPhone
    item_id = None
    for _ in range(30):
        items = httpx.get(f"{base}/api/inbox", headers=headers, timeout=2).json()["items"]
        pending = [i for i in items if i["status"] == "pending"]
        if pending:
            item_id = pending[0]["id"]
            assert pending[0]["risk_level"] == "high"
            break
        time.sleep(0.1)
    assert item_id is not None

    httpx.post(
        f"{base}/api/inbox/{item_id}/decide",
        headers=headers,
        json={"decision": "deny", "answer_text": "Nu șterge dist încă"},
        timeout=2,
    ).raise_for_status()

    assert proc.stdout is not None and proc.stderr is not None
    proc.wait(timeout=5)
    out = proc.stdout.read()
    err = proc.stderr.read()
    assert proc.returncode == 0, err
    decision = json.loads(out)
    assert decision == {"decision": "deny", "reason": "Nu șterge dist încă"}

    # 2. Stop hook -> reply from iPhone -> returns {"decision": "continue", "reason": ...}
    stop_payload = {
        "hookEventName": "Stop",
        "conversationId": "conv-e2e",
        "workspacePaths": [str(REPO_ROOT)],
        "terminationReason": "NO_TOOL_CALL",
        "continuationActive": False,
    }
    proc2 = subprocess.Popen(
        [sys.executable, hook_py, "--event", "Stop"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc2.stdin is not None
    proc2.stdin.write(json.dumps(stop_payload))
    proc2.stdin.close()

    stop_id = None
    for _ in range(30):
        items = httpx.get(f"{base}/api/inbox", headers=headers, timeout=2).json()["items"]
        pending = [i for i in items if i["status"] == "pending" and i["kind"] == "stop_reply"]
        if pending:
            stop_id = pending[0]["id"]
            break
        time.sleep(0.1)
    assert stop_id is not None

    httpx.post(
        f"{base}/api/inbox/{stop_id}/decide",
        headers=headers,
        json={"decision": "continue", "answer_text": "Continuă și rulează testele"},
        timeout=2,
    ).raise_for_status()

    assert proc2.stdout is not None
    proc2.wait(timeout=5)
    out2 = proc2.stdout.read()
    stop_resp = json.loads(out2)
    assert stop_resp["decision"] == "continue"
    assert "Continuă și rulează testele" in stop_resp["reason"]

    # 3. Switch to Turbo mode -> PreToolUse MUST immediately return allow without blocking
    httpx.post(f"{base}/api/mode", headers=headers, json={"execution_mode": "turbo"}, timeout=2).raise_for_status()
    turbo_res = subprocess.run(
        [sys.executable, hook_py, "--event", "PreToolUse"],
        input=json.dumps(pre_payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=3,
        check=True,
    )
    assert json.loads(turbo_res.stdout) == {"decision": "allow"}

    # 4. Closed server -> PreToolUse MUST immediately return allow without blocking
    closed_env = dict(env)
    closed_env["AGY_REMOTE_URL"] = "http://127.0.0.1:1"
    closed_res = subprocess.run(
        [sys.executable, hook_py, "--event", "PreToolUse"],
        input=json.dumps(pre_payload),
        capture_output=True,
        text=True,
        env=closed_env,
        timeout=3,
        check=True,
    )
    assert json.loads(closed_res.stdout) == {"decision": "allow"}

    # 5. PostToolUse with update_steps records task-completion progress
    post_steps = {
        "hookEventName": "PostToolUse",
        "conversationId": "conv-e2e",
        "workspacePaths": [str(REPO_ROOT)],
        "toolCall": {
            "name": "update_steps",
            "args": {"steps": [{"title": "Build backend", "status": "done"}, {"title": "Deploy", "status": "in_progress"}]},
        },
    }
    r_post = httpx.post(
        f"{base}/api/hooks/post-tool",
        headers={"X-Hook-Secret": live_bridge["hook_secret"]},
        json=post_steps,
        timeout=3,
    )
    assert r_post.status_code == 200
    acts = httpx.get(f"{base}/api/activity", headers=headers, timeout=2).json()["events"]
    assert any("Task gata (1/2)" in a["title"] for a in acts)


def test_acp_permission_request_bridge(tmp_path: Path) -> None:
    import asyncio
    from bridge.acp_manager import AcpManager
    from bridge.config import ConfigManager
    from bridge.push import PushDispatcher
    from bridge.store import BridgeStore

    async def run() -> None:
        cfg_mgr = ConfigManager(data_dir=tmp_path)
        cfg_mgr.update_mode(execution_mode="request_review")
        store = BridgeStore(tmp_path / "state.db")
        push = PushDispatcher(cfg_mgr, store)
        acp = AcpManager(store, push, cfg_mgr)
        sent: list[dict] = []

        async def fake_send(obj: dict) -> None:
            sent.append(obj)

        acp._send_json = fake_send  # type: ignore[method-assign]

        # 1. Request Review mode -> routes permission card to Inbox
        task = asyncio.create_task(
            acp._handle_permission_request(
                42,
                {
                    "sessionId": "acp-s1",
                    "toolCall": {"title": "Run pytest", "kind": "execute", "rawInput": {"cmd": "pytest"}},
                    "options": [
                        {"optionId": "allow_once", "name": "Allow Once", "kind": "allow_once"},
                        {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
                    ],
                },
            )
        )
        await asyncio.sleep(0.05)
        items = store.list_approvals()
        assert len(items) == 1
        assert items[0].kind == "acp_permission"
        store.resolve_approval(items[0].id, decision="allow", option_id="allow_once")
        await task
        assert len(sent) == 1
        assert sent[0]["id"] == 42
        assert sent[0]["result"] == {"outcome": {"outcome": "selected", "optionId": "allow_once"}}

        # 2. Turbo mode -> auto-allows immediately without creating Inbox card
        cfg_mgr.update_mode(execution_mode="turbo")
        await acp._handle_permission_request(
            43,
            {
                "sessionId": "acp-s1",
                "toolCall": {"title": "Edit file", "kind": "edit"},
                "options": [
                    {"optionId": "allow_once", "name": "Allow Once", "kind": "allow_once"},
                    {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
                ],
            },
        )
        assert len(sent) == 2
        assert sent[1]["id"] == 43
        assert sent[1]["result"] == {"outcome": {"outcome": "selected", "optionId": "allow_once"}}
        assert len(store.list_approvals()) == 1

    asyncio.run(run())


def test_mcp_stdio_ask_user_mobile(live_bridge: dict) -> None:
    base = live_bridge["base_url"]
    headers = {"Authorization": f"Bearer {live_bridge['token']}"}
    env = dict(os.environ)
    env["AGY_REMOTE_URL"] = base
    env["AGY_REMOTE_HOOK_SECRET"] = live_bridge["hook_secret"]
    env["AGY_REMOTE_DATA_DIR"] = str(live_bridge["data_dir"])
    mcp_py = str(REPO_ROOT / "integrations" / "mcp" / "agy_remote_mcp.py")

    proc = subprocess.Popen(
        [sys.executable, mcp_py],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdin and proc.stdout

    def send(obj: dict) -> dict:
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        return json.loads(line)

    init_resp = send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
    assert init_resp["result"]["serverInfo"]["name"] == "agy-remote-mcp"

    tools_resp = send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert {"ask_user_mobile", "request_mobile_approval", "send_mobile_progress"}.issubset(names)

    # Call ask_user_mobile asynchronously while answering from "iPhone"
    proc.stdin.write(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "ask_user_mobile",
                    "arguments": {
                        "question": "Deploy staging?",
                        "options": ["Da, acum", "Mai târziu"],
                        "project_name": "remote-app",
                        "timeout_s": 15,
                    },
                },
            }
        )
        + "\n"
    )
    proc.stdin.flush()

    q_id = None
    for _ in range(30):
        items = httpx.get(f"{base}/api/inbox", headers=headers, timeout=2).json()["items"]
        pending = [i for i in items if i["status"] == "pending" and i["kind"] == "question"]
        if pending:
            q_id = pending[0]["id"]
            break
        time.sleep(0.1)
    assert q_id is not None

    httpx.post(
        f"{base}/api/inbox/{q_id}/decide",
        headers=headers,
        json={"decision": "answer", "answer_text": "Da, acum", "selected_options": ["Da, acum"]},
        timeout=2,
    ).raise_for_status()

    call_resp = json.loads(proc.stdout.readline())
    payload = json.loads(call_resp["result"]["content"][0]["text"])
    assert payload["answered"] is True
    assert payload["answer_text"] == "Da, acum"

    proc.terminate()
    proc.wait(timeout=3)


def test_laptop_session_live_model_and_mode_switching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj_dir = tmp_path / "workspaces" / "demo_proj"
    proj_dir.mkdir(parents=True)

    brain_dir = tmp_path / "antigravity" / "brain"
    conv_dir = brain_dir / "laptop-conv-1"
    logs_dir = conv_dir / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True)
    transcript_lines = [
        {
            "step_index": 0,
            "type": "USER_INPUT",
            "created_at": "2026-12-21T20:00:00Z",
            "content": "<USER_REQUEST>\nRefactor API\n</USER_REQUEST>",
        },
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-21T20:00:05Z",
            "model": "gemini-4-neon-xhigh",
            "content": "Sure!",
            "tool_calls": [{"name": "read_file", "args": {"Path": json.dumps(str(proj_dir / "app.py"))}}],
        },
    ]
    (logs_dir / "transcript.jsonl").write_text(
        "\n".join(json.dumps(x) for x in transcript_lines) + "\n", encoding="utf-8"
    )

    monkeypatch.setenv("AGY_REMOTE_WORKSPACE_ROOTS", str(tmp_path / "workspaces"))
    monkeypatch.setenv("AGY_REMOTE_BRAIN_DIRS", str(brain_dir))

    app = create_app(data_dir=tmp_path / "data")
    acp = app.state.acp
    catalog_models = [
        {"id": "gemini-4-neon-high", "name": "Gemini Neon (High)"},
        {"id": "gemini-4-neon-xhigh", "name": "Gemini Neon (XHigh)"},
        {"id": "claude-opus-5-5-high", "name": "Claude Opus 5.5 (High)"},
    ]
    catalog_modes = [
        {"id": "default", "name": "Default"},
        {"id": "plan", "name": "Plan"},
    ]
    acp._catalog_models = list(catalog_models)
    acp._catalog_modes = list(catalog_modes)
    app.state.store.set_meta("acp_catalog", {"models": catalog_models, "modes": catalog_modes})

    from bridge.acp_manager import AcpSessionRecord

    set_model_calls: list[tuple[str, str]] = []
    set_mode_calls: list[tuple[str, str]] = []
    prompt_calls: list[tuple[str, str]] = []

    async def fake_create_session(cwd: str, title: str = "", initial_prompt: str = "", linked_source_id: str = ""):
        rec = AcpSessionRecord(
            session_id="acp-linked-99",
            cwd=cwd,
            title=title or "demo_proj",
            loaded=True,
            linked_source_id=linked_source_id,
            current_model_id="gemini-4-neon-high",
            available_models=list(catalog_models),
            current_mode_id="default",
            available_modes=list(catalog_modes),
        )
        acp._sessions[rec.session_id] = rec
        return rec.to_dict()

    async def fake_load_session(session_id: str, cwd: str = ""):
        rec = acp._sessions[session_id]
        rec.loaded = True
        return rec.to_dict()

    async def fake_set_model(session_id: str, model_id: str):
        set_model_calls.append((session_id, model_id))
        rec = acp._sessions[session_id]
        rec.current_model_id = model_id
        return rec.to_dict()

    async def fake_set_mode(session_id: str, mode_id: str):
        set_mode_calls.append((session_id, mode_id))
        rec = acp._sessions[session_id]
        rec.current_mode_id = mode_id
        return rec.to_dict()

    async def fake_send_prompt(session_id: str, text: str, *, display_text: str | None = None):
        prompt_calls.append((session_id, display_text or text))
        return {"accepted": True, "session_id": session_id}

    monkeypatch.setattr(acp, "create_session", fake_create_session)
    monkeypatch.setattr(acp, "load_session", fake_load_session)
    monkeypatch.setattr(acp, "set_model", fake_set_model)
    monkeypatch.setattr(acp, "set_mode", fake_set_mode)
    monkeypatch.setattr(acp, "send_prompt", fake_send_prompt)

    client = TestClient(app)
    headers = {"Authorization": f"Bearer {app.state.cfg_mgr.config.api_token}"}

    # 1. Opening unlinked laptop session returns full catalog + transcript's current model
    s1 = client.get("/api/sessions/laptop-conv-1", headers=headers)
    assert s1.status_code == 200
    d1 = s1.json()
    assert d1["current_model_id"] == "gemini-4-neon-xhigh"
    assert len(d1["available_models"]) == 3
    assert len(d1["available_modes"]) == 2
    assert d1["model_live_linked"] is False

    # 2. Change model & mode on unlinked laptop session -> persisted for next reply
    m1 = client.post("/api/sessions/laptop-conv-1/model", headers=headers, json={"model_id": "claude-opus-5-5-high"})
    assert m1.status_code == 200
    assert m1.json()["applied_live"] is False
    assert m1.json()["current_model_id"] == "claude-opus-5-5-high"

    md1 = client.post("/api/sessions/laptop-conv-1/mode", headers=headers, json={"mode_id": "plan"})
    assert md1.status_code == 200
    assert md1.json()["applied_live"] is False
    assert md1.json()["current_mode_id"] == "plan"

    # Re-reading session reflects persisted model & mode
    s2 = client.get("/api/sessions/laptop-conv-1", headers=headers).json()
    assert s2["current_model_id"] == "claude-opus-5-5-high"
    assert s2["current_mode_id"] == "plan"

    # 3. Replying links ACP session and applies chosen model & mode BEFORE sending prompt
    rep = client.post("/api/sessions/laptop-conv-1/reply", headers=headers, json={"text": "Continuă!"})
    assert rep.status_code == 200
    assert rep.json()["acp_session_id"] == "acp-linked-99"
    assert ("acp-linked-99", "claude-opus-5-5-high") in set_model_calls
    assert ("acp-linked-99", "plan") in set_mode_calls
    assert prompt_calls[-1] == ("acp-linked-99", "Continuă!")

    # 4. Now that it's linked, changing model/mode from the laptop session applies LIVE immediately!
    m2 = client.post("/api/sessions/laptop-conv-1/model", headers=headers, json={"model_id": "gemini-4-neon-high"})
    assert m2.status_code == 200
    assert m2.json()["applied_live"] is True
    assert m2.json()["acp_session_id"] == "acp-linked-99"
    assert m2.json()["current_model_id"] == "gemini-4-neon-high"
    assert set_model_calls[-1] == ("acp-linked-99", "gemini-4-neon-high")

    # 5. Changing model from ACP Chat activ syncs back to the laptop session view!
    m3 = client.post("/api/acp/sessions/acp-linked-99/model", headers=headers, json={"model_id": "gemini-4-neon-xhigh"})
    assert m3.status_code == 200
    s3 = client.get("/api/sessions/laptop-conv-1", headers=headers).json()
    assert s3["current_model_id"] == "gemini-4-neon-xhigh"
    assert s3["model_live_linked"] is True

    # 6. Catalog endpoint works
    cat = client.get("/api/acp/catalog", headers=headers)
    assert cat.status_code == 200
    assert len(cat.json()["available_models"]) == 3

    # 7. Creating an ACP session with explicit model_id & mode_id applies them before initial_prompt
    cr = client.post(
        "/api/acp/sessions",
        headers=headers,
        json={
            "cwd": str(proj_dir),
            "initial_prompt": "Salut!",
            "model_id": "claude-opus-5-5-high",
            "mode_id": "plan",
        },
    )
    assert cr.status_code == 200
    assert cr.json()["current_model_id"] == "claude-opus-5-5-high"
    assert cr.json()["current_mode_id"] == "plan"
    assert prompt_calls[-1][1] == "Salut!"


def test_screen_live_view_endpoints_and_mjpeg_stream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import bridge.screen as screen_mod

    # Create a tiny fake screen helper that emits restore_token, streaming status, and 2 valid JPEG-like frames
    fake_helper = tmp_path / "fake_screen_helper.py"
    fake_helper.write_text(
        "\n".join(
            [
                "import json, struct, sys, time",
                "sys.stderr.write(json.dumps({'event': 'awaiting_consent', 'has_restore_token': False}) + '\\n')",
                "sys.stderr.write(json.dumps({'event': 'restore_token', 'token': 'tok-persist-123'}) + '\\n')",
                "sys.stderr.write(json.dumps({'event': 'streaming', 'width': 1280, 'height': 800, 'fps': 4}) + '\\n')",
                "sys.stderr.flush()",
                "jpg = b'\\xff\\xd8\\xff\\xe0FAKEJPEG\\xff\\xd9'",
                "for _ in range(20):",
                "    sys.stdout.buffer.write(struct.pack('>I', len(jpg)) + jpg)",
                "    sys.stdout.buffer.flush()",
                "    time.sleep(0.05)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(screen_mod, "HELPER_PATH", fake_helper)

    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {app.state.cfg_mgr.config.api_token}"}

        # Status when idle
        st0 = client.get("/api/screen/status", headers=headers)
        assert st0.status_code == 200
        assert st0.json()["state"] == "idle"
        assert st0.json()["has_restore_token"] is False

        # Start capture
        st1 = client.post("/api/screen/start", headers=headers, json={"fps": 4, "width": 1280, "quality": 70})
        assert st1.status_code == 200

        # Snapshot JPEG frame arrives and restore_token is persisted
        fr = client.get("/api/screen/frame.jpg", headers=headers)
        assert fr.status_code == 200
        assert fr.headers["content-type"] == "image/jpeg"
        assert fr.content.startswith(b"\xff\xd8")

        st2 = client.get("/api/screen/status", headers=headers).json()
        assert st2["state"] == "streaming"
        assert st2["has_restore_token"] is True
        assert st2["width"] == 1280
        assert st2["height"] == 800

        # MJPEG stream yields multipart JPEG boundary frames
        with client.stream("GET", f"/api/screen/stream?token={app.state.cfg_mgr.config.api_token}") as resp:
            assert resp.status_code == 200
            assert "multipart/x-mixed-replace" in resp.headers["content-type"]
            buf = b""
            for chunk in resp.iter_bytes():
                buf += chunk
                if b"--frame\r\n" in buf and b"\xff\xd8" in buf and b"\xff\xd9" in buf:
                    break
            assert b"Content-Type: image/jpeg" in buf

        # Stop capture cleanly
        st3 = client.post("/api/screen/stop", headers=headers)
        assert st3.status_code == 200
        assert st3.json()["state"] == "idle"

        # Clear restore token
        st4 = client.delete("/api/screen/token", headers=headers)
        assert st4.status_code == 200
        assert st4.json()["has_restore_token"] is False


def test_acp_sync_does_not_flood_open_tabs_and_persists_closed(tmp_path: Path) -> None:
    import asyncio
    from bridge.acp_manager import AcpManager
    from bridge.config import ConfigManager
    from bridge.push import PushDispatcher
    from bridge.store import BridgeStore

    async def run() -> None:
        cfg_mgr = ConfigManager(data_dir=tmp_path)
        store = BridgeStore(tmp_path / "state.db")
        push = PushDispatcher(cfg_mgr, store)

        remote_sessions = [
            {"sessionId": "old-1", "cwd": "/tmp/a", "title": "Old 1", "updatedAt": "2026-12-20T10:00:00Z"},
            {"sessionId": "old-2", "cwd": "/tmp/b", "title": "Old 2", "updatedAt": "2026-12-21T10:00:00Z"},
            {"sessionId": "newest-3", "cwd": "/tmp/c", "title": "Newest 3", "updatedAt": "2026-12-21T23:00:00Z"},
        ]

        async def fake_ensure() -> bool:
            return True

        async def fake_req(method: str, params: dict, timeout: float = 10.0) -> dict:
            if method == "session/list":
                return {"sessions": remote_sessions}
            return {}

        # 1. Fresh manager -> opens ONLY the 1 most recent session, NOT all 3 old ones
        acp1 = AcpManager(store, push, cfg_mgr)
        acp1.ensure_started = fake_ensure  # type: ignore[method-assign]
        acp1._request = fake_req  # type: ignore[method-assign]
        listed1 = await acp1.list_sessions(sync=True)
        assert [s["session_id"] for s in listed1] == ["newest-3"]

        # 2. Closing newest-3 persists across server restart (new AcpManager instance)
        await acp1.delete_session("newest-3")
        acp2 = AcpManager(store, push, cfg_mgr)
        acp2.ensure_started = fake_ensure  # type: ignore[method-assign]
        acp2._request = fake_req  # type: ignore[method-assign]
        listed2 = await acp2.list_sessions(sync=True)
        assert listed2 == []

        # 3. Explicitly loading an old session reopens only that one and persists it
        await acp2.load_session("old-2", cwd="/tmp/b")
        acp3 = AcpManager(store, push, cfg_mgr)
        acp3.ensure_started = fake_ensure  # type: ignore[method-assign]
        acp3._request = fake_req  # type: ignore[method-assign]
        listed3 = await acp3.list_sessions(sync=True)
        assert [s["session_id"] for s in listed3] == ["old-2"]

    asyncio.run(run())


def test_ai_usage_endpoint_spike_detection_and_local_model_activity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import datetime, timezone

    brain_dir = tmp_path / "brain"
    conv_dir = brain_dir / "conv-usage"
    logs_dir = conv_dir / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True)
    now_iso = datetime.now(timezone.utc).isoformat()
    (logs_dir / "transcript.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": now_iso,
                        "model": "gemini-4-neon-xhigh",
                        "tool_calls": [{"name": "read_file"}, {"name": "edit_file"}],
                    }
                ),
                json.dumps(
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": now_iso,
                        "model": "claude-opus-5-5-high",
                        "tool_calls": [{"name": "run_command"}],
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("AGY_REMOTE_BRAIN_DIRS", str(brain_dir))
    app = create_app(data_dir=tmp_path / "data")

    # Seed an earlier snapshot 15 minutes ago with 50% remaining on gemini-5h
    t_old = time.time() - 15 * 60
    app.state.store.add_usage_snapshots(
        t_old,
        [
            {
                "bucket_id": "gemini-5h",
                "group_name": "Gemini Models",
                "window": "5h",
                "remaining_fraction": 0.50,
                "reset_time": "2026-12-22T05:00:00Z",
            },
            {
                "bucket_id": "gemini-weekly",
                "group_name": "Gemini Models",
                "window": "weekly",
                "remaining_fraction": 0.42,
                "reset_time": "2026-12-27T15:00:00Z",
            },
        ],
    )

    async def fake_cli() -> dict:
        return {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "description": "Shared quota",
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "description": "Models within this group: Gemini Neon, Gemini Carbon",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 0.40,
                                    "reset_time": "2026-12-27T15:00:00Z",
                                },
                                {
                                    "id": "gemini-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 0.34,
                                    "reset_time": "2026-12-22T05:00:00Z",
                                },
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "description": "Models within this group: Claude Opus 5.5, Claude Sonnet 5.5",
                            "buckets": [
                                {
                                    "id": "3p-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 1.0,
                                }
                            ],
                        },
                    ],
                },
            },
        }

    monkeypatch.setattr(app.state.usage, "_fetch_raw_cli", fake_cli)

    client = TestClient(app)
    headers = {"Authorization": f"Bearer {app.state.cfg_mgr.config.api_token}"}

    res = client.get("/api/usage?refresh=true", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert len(body["groups"]) == 2

    gem = body["groups"][0]
    b5h = gem["buckets"][0]
    assert b5h["window"] == "5h"
    assert b5h["remaining_pct"] == 34.0
    assert b5h["drop_30m_pct"] == 16.0
    assert b5h["is_high_burn"] is True
    assert body["summary"]["high_burn"] is True

    # Alert recorded in DB
    assert any(a["kind"] == "high_burn" and a["bucket_id"] == "gemini-5h" for a in body["alerts"])

    # Local per-model activity captured
    m_ids = {m["model_id"]: m for m in body["model_activity"]}
    assert m_ids["gemini-4-neon-xhigh"]["turns_5h"] == 1
    assert m_ids["gemini-4-neon-xhigh"]["tools_5h"] == 2
    assert m_ids["claude-opus-5-5-high"]["turns_5h"] == 1


def test_activity_clear_and_project_suggestions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj_dir = tmp_path / "workspaces" / "cool_app"
    proj_dir.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=proj_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=proj_dir, check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=proj_dir, check=True)
    (proj_dir / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=proj_dir, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=proj_dir, check=True, capture_output=True)
    (proj_dir / "app.py").write_text("x = 2\n", encoding="utf-8")

    brain_dir = tmp_path / "brain"
    conv_dir = brain_dir / "conv-sug-1"
    logs_dir = conv_dir / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True)
    (logs_dir / "transcript.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "<USER_REQUEST>Build cool_app</USER_REQUEST>"}),
                json.dumps(
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "content": "Done step 1",
                        "tool_calls": [
                            {
                                "name": "update_steps",
                                "args": {
                                    "steps": json.dumps(
                                        [
                                            {"title": "Setup backend", "status": "done"},
                                            {"title": "Add auth screen", "status": "pending"},
                                        ]
                                    )
                                },
                            },
                            {"name": "read_file", "args": {"Path": json.dumps(str(proj_dir / "app.py"))}},
                        ],
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("AGY_REMOTE_WORKSPACE_ROOTS", str(tmp_path / "workspaces"))
    monkeypatch.setenv("AGY_REMOTE_BRAIN_DIRS", str(brain_dir))
    app = create_app(data_dir=tmp_path / "data")
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {app.state.cfg_mgr.config.api_token}"}

    # 1. Contextual suggestions include the pending checklist step AND dirty-file actions
    r = client.get(
        "/api/suggestions",
        params={"project": "cool_app", "session_id": "conv-sug-1", "last_text": "Am terminat backend-ul"},
        headers=headers,
    )
    assert r.status_code == 200
    sugs = r.json()["suggestions"]
    assert len(sugs) >= 3
    assert any("Add auth screen" in s["label"] for s in sugs)
    assert any("cool_app" in s["label"] for s in sugs)

    # 2. Activity clear works cleanly
    app.state.store.add_activity(kind="progress", title="Test notif", detail="ok", level="success")
    assert len(client.get("/api/activity", headers=headers).json()["events"]) >= 1
    clr = client.post("/api/activity/clear", headers=headers)
    assert clr.status_code == 200
    assert clr.json()["cleared"] >= 1
    assert client.get("/api/activity", headers=headers).json()["events"] == []


def test_live_tasks_aggregates_acp_and_laptop_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from bridge.acp_manager import AcpChatMessage, AcpSessionRecord

    proj_a = tmp_path / "workspaces" / "proj_alpha"
    proj_b = tmp_path / "workspaces" / "proj_beta"
    proj_a.mkdir(parents=True)
    proj_b.mkdir(parents=True)

    brain_dir = tmp_path / "brain"
    conv_a = brain_dir / "conv-alpha"
    (conv_a / ".system_generated" / "logs").mkdir(parents=True)
    (conv_a / ".system_generated" / "logs" / "transcript.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "<USER_REQUEST>Build alpha</USER_REQUEST>"}),
                json.dumps(
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "content": "Working on alpha",
                        "tool_calls": [
                            {"name": "read_file", "args": {"Path": json.dumps(str(proj_a / "main.py"))}},
                            {
                                "name": "update_steps",
                                "args": {
                                    "steps": json.dumps(
                                        [
                                            {"title": "Init", "status": "done"},
                                            {"title": "Train model", "status": "in_progress"},
                                            {"title": "Evaluate", "status": "pending"},
                                        ]
                                    )
                                },
                            },
                        ],
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("AGY_REMOTE_WORKSPACE_ROOTS", str(tmp_path / "workspaces"))
    monkeypatch.setenv("AGY_REMOTE_BRAIN_DIRS", str(brain_dir))
    app = create_app(data_dir=tmp_path / "data")

    # Add a live running ACP session on proj_beta
    app.state.acp._synced_remote_list = True
    app.state.acp._sessions["acp-beta-1"] = AcpSessionRecord(
        session_id="acp-beta-1",
        cwd=str(proj_b),
        title="Fix beta API",
        running=True,
        loaded=True,
        messages=[AcpChatMessage(role="tool", text="pytest -q", tool_name="run_command", status="running")],
    )

    client = TestClient(app)
    headers = {"Authorization": f"Bearer {app.state.cfg_mgr.config.api_token}"}

    res = client.get("/api/tasks/live", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["active_count"] == 2
    assert body["running_count"] >= 1
    projs = {t["project_name"]: t for t in body["tasks"]}
    assert "proj_alpha" in projs
    assert "proj_beta" in projs
    assert projs["proj_alpha"]["current_action"] == "Train model"
    assert projs["proj_alpha"]["step_done"] == 1
    assert projs["proj_alpha"]["step_queued"] == 1
    assert projs["proj_alpha"]["step_total"] == 3
    assert len(projs["proj_alpha"]["steps"]) == 3
    assert body["total_done"] == 1
    assert body["total_queued"] == 1
    assert body["total_steps"] == 3
    assert projs["proj_beta"]["is_running"] is True
    assert "pytest -q" in projs["proj_beta"]["current_action"]


def test_system_actions_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import bridge.app as app_mod

    app = create_app(data_dir=tmp_path / "data")
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {app.state.cfg_mgr.config.api_token}"}

    called: list[str] = []
    spawned: list[list[str]] = []

    def fake_run_action(action: str) -> dict:
        called.append(action)
        if action == "mute_toggle":
            return {"ok": True, "action": action, "message": "Sunet oprit (Mute)", "volume_pct": 70, "volume_muted": True}
        return {"ok": True, "action": action, "message": "Ecran blocat"}

    def fake_spawn(cmd: list[str]) -> bool:
        spawned.append(cmd)
        return True

    monkeypatch.setattr(app_mod, "run_system_action", fake_run_action)
    monkeypatch.setattr(app_mod, "spawn_detached_system_command", fake_spawn)

    # Lock screen
    r1 = client.post("/api/system/action", headers=headers, json={"action": "lock_screen"})
    assert r1.status_code == 200
    assert r1.json()["ok"] is True
    assert "lock_screen" in called

    # Volume mute
    r2 = client.post("/api/system/action", headers=headers, json={"action": "mute_toggle"})
    assert r2.status_code == 200
    assert r2.json()["volume_muted"] is True

    # Restart bridge returns cleanly before detached spawn
    r3 = client.post("/api/system/action", headers=headers, json={"action": "restart_bridge"})
    assert r3.status_code == 200
    assert r3.json()["restarting"] is True

    # Invalid action rejected with 422
    assert client.post("/api/system/action", headers=headers, json={"action": "rm_rf"}).status_code == 422


def test_message_end_suggestions_extraction_and_token_redaction(tmp_path: Path) -> None:
    import logging
    from bridge.__main__ import _RedactTokenFilter

    app = create_app(data_dir=tmp_path / "data")
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {app.state.cfg_mgr.config.api_token}"}

    # 1. Long assistant reply ending with custom project-specific options -> extracted verbatim!
    long_intro = "Am rezolvat toate punctele.\n" * 40
    reply_with_options = (
        long_intro
        + "\n**Ce vrei să facem acum?**\n"
        + "- **Control touch peste Live View**: click, scroll și taste rapide pe laptop.\n"
        + "- **Adaugă dark theme custom**: culori OLED personalizabile.\n"
        + "- **Commit Git curat**: verificăm diff-ul și facem commit.\n"
    )
    r = client.post(
        "/api/suggestions",
        headers=headers,
        json={"project": "remote-app", "session_id": "", "last_text": reply_with_options},
    )
    assert r.status_code == 200
    sugs = r.json()["suggestions"]
    assert len(sugs) == 3
    assert sugs[0]["label"] == "Control touch peste Live View"
    assert sugs[1]["label"] == "Adaugă dark theme custom"
    assert sugs[2]["label"] == "Commit Git curat"
    assert all(s["tag"] == "reply" for s in sugs)

    # 2. Token redaction filter masks query tokens in uvicorn access logs
    filt = _RedactTokenFilter()
    rec = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("100.95.0.1:0", "GET", "/ws?token=SUPER_SECRET_123&foo=1", "1.1", 200),
        exc_info=None,
    )
    assert filt.filter(rec) is True
    formatted = rec.getMessage()
    assert "SUPER_SECRET_123" not in formatted
    assert "/ws?token=***&foo=1" in formatted


def test_completed_tasks_excluded_from_live_and_linked_suggestions_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from bridge.acp_manager import AcpChatMessage, AcpSessionRecord

    proj_dir = tmp_path / "workspaces" / "my_proj"
    proj_dir.mkdir(parents=True)

    brain_dir = tmp_path / "brain"
    conv_done = brain_dir / "conv-done-1"
    (conv_done / ".system_generated" / "logs").mkdir(parents=True)
    (conv_done / ".system_generated" / "logs" / "transcript.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "<USER_REQUEST>Finish job</USER_REQUEST>"}),
                json.dumps(
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "content": "Old laptop reply without bullets.",
                        "tool_calls": [
                            {"name": "read_file", "args": {"Path": json.dumps(str(proj_dir / "a.py"))}},
                            {
                                "name": "update_steps",
                                "args": {
                                    "steps": json.dumps(
                                        [
                                            {"title": "Step 1", "status": "done"},
                                            {"title": "Step 2", "status": "done"},
                                        ]
                                    )
                                },
                            },
                        ],
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("AGY_REMOTE_WORKSPACE_ROOTS", str(tmp_path / "workspaces"))
    monkeypatch.setenv("AGY_REMOTE_BRAIN_DIRS", str(brain_dir))
    app = create_app(data_dir=tmp_path / "data")
    app.state.acp._synced_remote_list = True

    # Link conv-done-1 -> acp-live-1 (not running, with newer suggestions!)
    app.state.store.save_session_link("conv-done-1", "acp-live-1", str(proj_dir), "my_proj")
    app.state.acp._sessions["acp-live-1"] = AcpSessionRecord(
        session_id="acp-live-1",
        cwd=str(proj_dir),
        title="my_proj",
        running=False,
        loaded=True,
        linked_source_id="conv-done-1",
        messages=[
            AcpChatMessage(
                role="assistant",
                text="Gata!\n\n**Ce facem mai departe?**\n- **Adaugă widget iOS**: rezumat pe Lock Screen.\n- **Publică build TestFlight**: pregătește arhiva.",
            )
        ],
    )

    client = TestClient(app)
    headers = {"Authorization": f"Bearer {app.state.cfg_mgr.config.api_token}"}

    # 1. Completed checklist (2/2 done, not running) MUST NOT appear in /api/tasks/live!
    lt = client.get("/api/tasks/live", headers=headers).json()
    assert lt["active_count"] == 0
    assert lt["tasks"] == []

    # 2. Suggestions for laptop session conv-done-1 MUST match linked ACP session acp-live-1!
    s_lap = client.post(
        "/api/suggestions",
        headers=headers,
        json={"project": "my_proj", "session_id": "conv-done-1", "last_text": "Old laptop reply without bullets."},
    ).json()["suggestions"]
    s_acp = client.post(
        "/api/suggestions",
        headers=headers,
        json={"project": "my_proj", "session_id": "acp-live-1", "last_text": ""},
    ).json()["suggestions"]
    assert [s["label"] for s in s_lap] == [s["label"] for s in s_acp]
    assert s_lap[0]["label"] == "Adaugă widget iOS"
    assert s_lap[1]["label"] == "Publică build TestFlight"


def test_expired_stop_reply_gracefully_forwards_to_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from bridge.acp_manager import AcpSessionRecord

    proj_dir = tmp_path / "workspaces" / "demo_proj"
    proj_dir.mkdir(parents=True)
    brain_dir = tmp_path / "brain"
    conv_dir = brain_dir / "conv-exp-1"
    (conv_dir / ".system_generated" / "logs").mkdir(parents=True)
    (conv_dir / ".system_generated" / "logs" / "transcript.jsonl").write_text(
        json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "<USER_REQUEST>Hi</USER_REQUEST>"}) + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("AGY_REMOTE_WORKSPACE_ROOTS", str(tmp_path / "workspaces"))
    monkeypatch.setenv("AGY_REMOTE_BRAIN_DIRS", str(brain_dir))
    app = create_app(data_dir=tmp_path / "data")

    forwarded: list[tuple[str, str]] = []

    async def fake_create(cwd: str, title: str = "", initial_prompt: str = "", linked_source_id: str = ""):
        rec = AcpSessionRecord(session_id="acp-fwd-1", cwd=cwd, title=title or "demo_proj", loaded=True)
        app.state.acp._sessions[rec.session_id] = rec
        return rec.to_dict()

    async def fake_send(session_id: str, text: str, *, display_text: str | None = None):
        forwarded.append((session_id, display_text or text))
        return {"accepted": True, "session_id": session_id}

    monkeypatch.setattr(app.state.acp, "create_session", fake_create)
    monkeypatch.setattr(app.state.acp, "send_prompt", fake_send)

    # Create a stop_reply card and expire it before user taps Continuă
    item = app.state.store.create_approval(
        kind="stop_reply",
        source="hook",
        conversation_id="conv-exp-1",
        project_name="demo_proj",
        title="Task gata",
    )
    app.state.store.resolve_approval(item.id, decision="expired", status="expired")

    client = TestClient(app)
    headers = {"Authorization": f"Bearer {app.state.cfg_mgr.config.api_token}"}

    res = client.post(
        f"/api/inbox/{item.id}/decide",
        headers=headers,
        json={"decision": "continue", "answer_text": "Scrie și testul nou pentru API"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["forwarded_to_session"] is True
    assert body["forwarded_acp_session_id"] == "acp-fwd-1"
    assert forwarded == [("acp-fwd-1", "Scrie și testul nou pentru API")]


def test_inbox_clear_and_dismiss_wake_waiters_cleanly(tmp_path: Path) -> None:
    import asyncio
    from bridge.store import BridgeStore

    async def run() -> None:
        store = BridgeStore(tmp_path / "state.db")

        # 1. Dismissing a pending approval wakes waiter immediately
        item1 = store.create_approval(kind="question", source="mcp", title="Q1")
        waiter1 = asyncio.create_task(store.wait_for_decision(item1.id, timeout_s=10))
        await asyncio.sleep(0.02)
        assert store.dismiss_approval(item1.id) is True
        res1 = await asyncio.wait_for(waiter1, timeout=1.0)
        assert res1 is None
        assert store.get_approval(item1.id) is None

        # 2. Clear-all wakes pending waiter immediately and clears all rows
        item2 = store.create_approval(kind="stop_reply", source="hook", title="Q2")
        waiter2 = asyncio.create_task(store.wait_for_decision(item2.id, timeout_s=10))
        await asyncio.sleep(0.02)
        removed = store.clear_all_approvals(pending_only=False)
        assert removed == 1
        res2 = await asyncio.wait_for(waiter2, timeout=1.0)
        assert res2 is None
        assert store.list_approvals() == []

        # 3. Cancelling a waiter task returns None cleanly instead of raising
        item3 = store.create_approval(kind="permission", source="hook", title="Q3")
        waiter3 = asyncio.create_task(store.wait_for_decision(item3.id, timeout_s=10))
        await asyncio.sleep(0.02)
        waiter3.cancel()
        res3 = await asyncio.wait_for(waiter3, timeout=1.0)
        assert res3 is None

    asyncio.run(run())


def test_stop_hook_dedupe_active_acp_skip_and_token_redaction(tmp_path: Path) -> None:
    import logging
    from bridge.__main__ import _RedactTokenFilter
    from bridge.acp_manager import AcpSessionRecord

    # 1. _RedactTokenFilter masks query tokens in both uvicorn.access and uvicorn.error log formats
    flt = _RedactTokenFilter()
    rec_err = logging.LogRecord(
        name="uvicorn.error",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="%s - %s",
        args=("WebSocket /ws?token=SECRET_WS_TOKEN_123", "[accepted]"),
        exc_info=None,
    )
    assert flt.filter(rec_err) is True
    assert "SECRET_WS_TOKEN_123" not in rec_err.getMessage()
    assert "token=***" in rec_err.getMessage()

    app = create_app(data_dir=tmp_path / "data")
    app.state.cfg_mgr.config.bedside_mode = True
    app.state.cfg_mgr.config.hook_policy.stop_hook_wait_s = 1
    app.state.cfg_mgr.save()
    # Register a dummy push subscription and stub push.notify so hook_stop proceeds without network I/O
    app.state.store.save_push_subscription(
        endpoint="https://push.example/sub1",
        keys={"p256dh": "k1", "auth": "a1"},
        device_label="iPhone Test",
    )

    async def fake_notify(**kwargs):
        return 1

    app.state.push.notify = fake_notify  # type: ignore[method-assign]
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {app.state.cfg_mgr.config.api_token}"}

    # 2. Active ACP session conversationId should NOT create a duplicate stop_reply card
    app.state.acp._sessions["acp-live-1"] = AcpSessionRecord(
        session_id="acp-live-1", cwd=str(tmp_path), title="remote-app", loaded=True
    )
    res_acp = client.post(
        "/api/hooks/stop",
        headers=headers,
        json={"conversationId": "acp-live-1", "cwd": str(tmp_path)},
    )
    assert res_acp.status_code == 200
    assert res_acp.json() == {}
    assert [i for i in app.state.store.list_approvals() if i.kind == "stop_reply"] == []

    # 3. Non-ACP conversation supersedes older pending stop_reply card instead of piling up duplicates
    old_item = app.state.store.create_approval(
        kind="stop_reply",
        source="hook",
        conversation_id="desktop-conv-42",
        project_name="remote-app",
        title="Old stop card",
    )
    res_desk = client.post(
        "/api/hooks/stop",
        headers=headers,
        json={"conversationId": "desktop-conv-42", "cwd": str(tmp_path)},
    )
    assert res_desk.status_code == 200
    refreshed_old = app.state.store.get_approval(old_item.id)
    assert refreshed_old is not None
    assert refreshed_old.status == "expired"
    assert refreshed_old.decision == "superseded"
    stop_items = [i for i in app.state.store.list_approvals() if i.conversation_id == "desktop-conv-42"]
    assert len(stop_items) == 2
    assert sum(1 for i in stop_items if i.status == "pending") == 0  # timed out after 1s without duplicate pile-up

    # 4. Suggestions for other projects mentioning "click"/"control" must never leak Live View suggestions
    sugs_res = client.post(
        "/api/suggestions",
        headers=headers,
        json={
            "project": "demo_sim_project",
            "session_id": "",
            "last_text": "Am redeschis simulatorul 3D. Dă click direct pe link pentru control PID fără erori.",
        },
    )
    assert sugs_res.status_code == 200
    sugs = sugs_res.json()["suggestions"]
    assert sugs
    for s in sugs:
        combined = f"{s['label']} {s['prompt']}".lower()
        assert "live view" not in combined
        assert "repară eroarea" not in combined
