# AgyRemote — Bedside iOS Companion for Antigravity

Control your [Antigravity](https://antigravity.google) coding sessions from your **iPhone** — answer agent questions, approve commands, continue desktop conversations, inspect diffs/code, stream your laptop screen live, and monitor progress without getting up from bed.

> **Built specifically for iOS (iPhone PWA)** — no Mac, no Xcode, and no App Store signing required. Runs as a full-screen OLED black iOS app directly from Safari (`Add to Home Screen`) with native **iOS Web Push notifications (iOS 16.4+)** over a private **Tailscale HTTPS** link.
> *(Note: The current PWA interface strings are in Romanian and easy to localize in [`pwa/`](pwa/).)*

---

## Why iOS + Tailscale?

### Built for iPhone (PWA, zero Mac required)
- **Full-screen iOS feel**: pure OLED `#000000` UI, iOS notch/Dynamic Island & Home Indicator safe-area support (`viewport-fit=cover`), one-handed tap targets, and persistent bottom composer dock.
- **Native iOS Push Notifications**: uses standard Web Push (auto-generated EC P-256 VAPID keys). On **iOS 16.4+**, adding the site to your Home Screen unlocks lock-screen notifications when a task finishes, when Antigravity asks you a question, or when a command needs approval.

### Why Tailscale? (The HTTPS & Remote Access Problem Solved)
Apple iOS Safari has a strict rule: **Web Push notifications and Service Workers only work over valid HTTPS**.
- Plain local Wi-Fi (`http://192.168.x.x:8765`) works for viewing and chatting on LAN, **but iOS refuses to enable Push notifications over HTTP**.
- Free quick tunnels (like ephemeral Cloudflare URLs) generate a **different URL every time you restart**, which breaks your iPhone Home Screen shortcut and invalidates Push subscriptions — and exposes your endpoint to the public internet.

**[Tailscale](https://tailscale.com) + `tailscale serve` solves all of this permanently:**
1. **Permanent HTTPS URL** (`https://<your-machine>.<your-tailnet>.ts.net`) with automatic valid TLS certificates — your iPhone Home Screen app and Push notifications never break across laptop reboots.
2. **100% Private (Zero Public Exposure)** — traffic stays inside your encrypted WireGuard tailnet. Only devices logged into *your* Tailscale account can reach the bridge; no router port forwarding needed.
3. **Works Anywhere** — seamlessly switches between home Wi-Fi and 4G/5G cellular when you leave home.

---

## Features

- **Bedside Mode (`Turbo` vs `Request Review`)**
  - **Desk Mode (Bedside OFF)** or **Bridge stopped**: hooks fail open immediately (`allow`) — zero interruptions on your laptop.
  - **Turbo Mode (default)**: routine commands/edits run uninterrupted; your iPhone receives task-completion milestones, structured agent questions (`ask_user_mobile`), and post-task *"What's next?"* prompts with context-aware quick suggestions.
  - **Request Review Mode**: sensitive commands and file edits are routed to your iPhone Inbox for one-tap **Allow / Deny** with risk badges.
- **Inbox**: answer questions, approve/reject commands, dismiss individual cards (`×`), or clear everything in one tap (`Clear All`) without hanging active hooks.
- **Universal Live Chat (`agy acp`) & Laptop Sessions**:
  - Continue existing Antigravity desktop conversations from your phone or start brand-new sessions in any project.
  - Universal bottom composer dock with **live Model & Mode pickers**, quick prompt presets (`+`), collapsible tool calls, and one-tap reply copy.
- **Projects & Developer Tools**:
  - Live Git status (branch, modified files, `+ins/-del`, colored diffs, commit history), progress checklists, and artifact viewer (Markdown & images).
  - File explorer, full-project **file & code search** (jumps straight to highlighted line), one-tap **Run Tests / Git Pull / Git Push / Quick Commit**, quick shell console, and **Create New Project Folder** (with optional `git init` + hooks + chat launch).
- **Live Laptop Screen View** *(Linux Wayland)*:
  - Streams your laptop screen over MJPEG via the XDG ScreenCast Portal + GStreamer (`Eco` / `Normal` / `HD` presets, `2× Zoom`, persistent restore token so you only approve once).
- **Laptop Telemetry, AI Usage & System Controls**:
  - Battery/AC, CPU & temperature, RAM, Disk, NVIDIA GPU stats, active dev server ports (`1024–32767`), AI quota/usage overview, and safe system actions.

---

## Quick Start (Recommended: iPhone + Tailscale HTTPS)

### Prerequisites
- **Host machine**: Linux (Ubuntu/Debian/Fedora/Arch; macOS works for everything except `systemd` autostart and Wayland screen streaming) with **Python 3.10+** and [Antigravity CLI (`agy`)](https://antigravity.google).
- **Phone**: iPhone with **iOS 16.4+** (for Home Screen Web Push) and the free [Tailscale iOS app](https://apps.apple.com/app/tailscale/id1470499037).

### 1. Clone the repository
```bash
git clone https://github.com/casian2/Remote-app-for-antigravity.git
cd Remote-app-for-antigravity
```

### 2. Set up Tailscale HTTPS & background service (one-time)
1. Install **Tailscale** on your iPhone and sign in.
2. In your [Tailscale Admin Console → DNS](https://login.tailscale.com/admin/dns), make sure **MagicDNS** and **HTTPS Certificates** are enabled.
3. On your Linux host, run:
```bash
./scripts/setup_tailscale.sh
```
This script automatically:
- creates `.venv` and installs Python dependencies,
- installs/connects Tailscale on your host (`sudo tailscale up --operator="$USER"`),
- enables permanent private HTTPS via `tailscale serve --bg http://127.0.0.1:8765`,
- installs & starts the `agy-remote.service` user `systemd` service,
- prints a **permanent QR code** and 6-digit pairing code in your terminal (also viewable locally at `http://127.0.0.1:8765/pair`).

> **Local Wi-Fi only (no Tailscale)?** Run `./start.sh` instead. Note that iOS Push requires HTTPS; for a temporary HTTPS test without Tailscale, you can run `./start-https.sh` (uses a temporary Cloudflare tunnel).

### 3. Pair & Install on iPhone
1. Make sure **Tailscale** is toggled ON on your iPhone.
2. Scan the QR code with the iPhone Camera app — **Safari** opens already paired to your host.
3. Tap **Share → Add to Home Screen** to install **AgyRemote** as a full-screen iOS app.
4. Open **AgyRemote** from your Home Screen → go to **Settings → Enable Push** to allow lock-screen notifications.
5. Toggle **Bedside** ON in the top-right corner when stepping away from your desk.

### 4. Connect Antigravity Hooks, MCP & Live Chat
Install the universal `always_on` bedside rule globally so it applies automatically to **all** Antigravity projects (existing and future):
```bash
python3 scripts/install_integrations.py --global
```
Install the lifecycle hooks (`SessionStart`, `PreToolUse`, `PostToolUse`, `Stop`) into any project you want to monitor/control (or pass `--global --with-hooks` to enable hooks globally instead of per project):
```bash
python3 scripts/install_integrations.py --project /path/to/your-project
```
Register the optional MCP server globally so Antigravity can send questions (`ask_user_mobile`) and progress milestones (`send_mobile_progress`) directly to your iPhone:
```bash
agy mcp add agy-remote -- python3 "$(pwd)/integrations/mcp/agy_remote_mcp.py"
```
Log in to the Antigravity CLI once to enable interactive ACP chat from your phone:
```bash
agy login
```

---

## Configuration & Environment Variables

By default, AgyRemote automatically detects your project folder (parent directory of this repo, plus standard directories like `~/projects`, `~/Projects`, `~/code`, `~/dev`, `~/workspace` if present) and stores runtime state/keys in `./data/` (gitignored).

You can override defaults with environment variables:

| Variable | Description | Default |
|---|---|---|
| `AGY_REMOTE_WORKSPACE_ROOTS` | Colon-separated directories containing your Git projects (e.g. `~/projects:~/work`) | Auto-detected |
| `AGY_REMOTE_BRAIN_DIRS` | Colon-separated Antigravity `brain/` session directories | `~/.gemini/antigravity*/brain` |
| `AGY_REMOTE_DATA_DIR` | Where `config.json`, `state.db`, and VAPID keys are stored | `./data` |
| `PORT` | Bridge HTTP/WebSocket port (used by `setup_tailscale.sh`) | `8765` |
| `PYTHON_BIN` | Custom Python 3.10+ interpreter for `./start.sh` | `python3` in `PATH` |

---

## Architecture

```text
Remote-app-for-antigravity/
├── bridge/                  # FastAPI + WebSocket + SQLite + Web Push server
│   ├── app.py               # REST & WebSocket API
│   ├── acp_manager.py       # Antigravity `agy acp` JSON-RPC 2.0 client
│   ├── watcher.py           # Git status/diff/code-search & transcript watcher
│   ├── screen.py            # Wayland XDG ScreenCast Portal MJPEG streamer
│   ├── system_info.py       # Battery, CPU/Temp, RAM, Disk, GPU, dev ports
│   ├── usage.py             # AI usage telemetry
│   ├── push.py              # EC P-256 VAPID iOS Web Push dispatcher
│   ├── store.py             # SQLite state + async decision waiters
│   └── config.py            # Zero-config setup + Tailscale Serve detection
├── pwa/                     # iOS-first OLED black Progressive Web App
├── integrations/            # Zero-dependency (Python stdlib) Antigravity bridges
│   ├── hooks/agy_remote_hook.py
│   └── mcp/agy_remote_mcp.py
├── scripts/                 # Tailscale, systemd autostart & hook installers
└── tests/                   # End-to-end pytest suite
```

## Security Model
- **Zero secrets in Git**: `data/config.json` (API bearer token, `hook_secret`, 6-digit pairing code, VAPID private key) and `data/state.db` are created locally with `0600` permissions and excluded via `.gitignore`.
- **Token-protected API & WebSockets**: every API route and WebSocket connection requires the paired Bearer token; pairing codes can be rotated anytime from Settings.
- **Private transport**: with Tailscale Serve, the server listens locally and is reachable only by devices authenticated to your personal Tailscale tailnet.

## Running Tests
```bash
.venv/bin/pytest -v
```
