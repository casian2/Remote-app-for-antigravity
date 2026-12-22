from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import struct
import time
from pathlib import Path
from typing import Any, AsyncIterator

from .store import BridgeStore

logger = logging.getLogger("agy_remote.screen")

HELPER_PATH = Path(__file__).resolve().parent / "screen_helper.py"
RESTORE_TOKEN_KEY = "screen_restore_token"


class ScreenManager:
    """Manages live laptop screen streaming via Wayland XDG ScreenCast Portal + GStreamer."""

    def __init__(self, store: BridgeStore) -> None:
        self.store = store
        self._proc: asyncio.subprocess.Process | None = None
        self._stdout_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._idle_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

        self._state: str = "idle"  # idle | starting | awaiting_consent | streaming | error
        self._error: str = ""
        self._fps: int = 4
        self._width: int = 1280
        self._quality: int = 72
        self._out_width: int = 0
        self._out_height: int = 0

        self._latest_frame: bytes | None = None
        self._frame_seq: int = 0
        self._last_frame_ts: float = 0.0
        self._last_access_ts: float = 0.0
        self._viewer_count: int = 0
        self._frame_cond = asyncio.Condition()

    @property
    def is_available(self) -> bool:
        return Path("/usr/bin/python3").exists() and shutil.which("gst-launch-1.0") is not None and HELPER_PATH.exists()

    def _get_restore_token(self) -> str:
        val = self.store.get_meta(RESTORE_TOKEN_KEY)
        return str(val) if isinstance(val, str) else ""

    def clear_restore_token(self) -> None:
        self.store.set_meta(RESTORE_TOKEN_KEY, "")

    def status(self) -> dict[str, Any]:
        running = self._proc is not None and self._proc.returncode is None
        return {
            "available": self.is_available,
            "active": running and self._state in ("starting", "awaiting_consent", "streaming"),
            "state": self._state if running or self._state == "error" else "idle",
            "error": self._error,
            "has_restore_token": bool(self._get_restore_token()),
            "fps": self._fps,
            "width": self._out_width or self._width,
            "height": self._out_height,
            "target_width": self._width,
            "quality": self._quality,
            "frame_seq": self._frame_seq,
            "has_frame": self._latest_frame is not None,
            "viewer_count": self._viewer_count,
        }

    async def _broadcast_status(self) -> None:
        await self.store.ws.broadcast("screen_status", self.status())

    async def start(
        self,
        *,
        fps: int = 4,
        width: int = 1280,
        quality: int = 72,
        force_picker: bool = False,
    ) -> dict[str, Any]:
        async with self._lock:
            if not self.is_available:
                self._state = "error"
                self._error = "GStreamer / PyGObject indisponibil pe acest sistem."
                return self.status()

            fps = max(1, min(10, int(fps)))
            width = max(480, min(1920, int(width)))
            quality = max(30, min(92, int(quality)))

            running = self._proc is not None and self._proc.returncode is None
            if (
                running
                and not force_picker
                and self._state in ("starting", "awaiting_consent", "streaming")
                and self._fps == fps
                and self._width == width
                and self._quality == quality
            ):
                self._last_access_ts = time.monotonic()
                return self.status()

            await self._stop_locked(broadcast=False)

            self._fps = fps
            self._width = width
            self._quality = quality
            self._out_width = 0
            self._out_height = 0
            self._error = ""
            self._latest_frame = None
            self._state = "starting"
            self._last_access_ts = time.monotonic()

            restore_token = "" if force_picker else self._get_restore_token()
            if force_picker:
                self.clear_restore_token()

            cmd = [
                "/usr/bin/python3",
                str(HELPER_PATH),
                "--fps",
                str(fps),
                "--width",
                str(width),
                "--quality",
                str(quality),
            ]
            if restore_token:
                cmd.extend(["--restore-token", restore_token])

            env = dict(os.environ)
            env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
            if "DBUS_SESSION_BUS_ADDRESS" not in env:
                bus_sock = Path(env["XDG_RUNTIME_DIR"]) / "bus"
                if bus_sock.exists():
                    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus_sock}"

            try:
                self._proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                    limit=16 * 1024 * 1024,
                )
            except Exception as exc:
                self._state = "error"
                self._error = f"Nu s-a putut porni captura ecranului: {exc}"
                await self._broadcast_status()
                return self.status()

            self._stdout_task = asyncio.create_task(self._read_frames_loop(self._proc))
            self._stderr_task = asyncio.create_task(self._read_events_loop(self._proc))
            self._idle_task = asyncio.create_task(self._idle_watchdog())
            await self._broadcast_status()
            return self.status()

    async def stop(self) -> dict[str, Any]:
        async with self._lock:
            await self._stop_locked(broadcast=True)
            return self.status()

    async def _stop_locked(self, *, broadcast: bool) -> None:
        for task in (self._idle_task, self._stdout_task, self._stderr_task):
            if task and not task.done():
                task.cancel()
        self._idle_task = None
        self._stdout_task = None
        self._stderr_task = None

        proc = self._proc
        self._proc = None
        if proc and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=2.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

        self._state = "idle"
        self._error = ""
        async with self._frame_cond:
            self._frame_cond.notify_all()
        if broadcast:
            await self._broadcast_status()

    async def _read_frames_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while True:
                hdr = await proc.stdout.readexactly(4)
                (size,) = struct.unpack(">I", hdr)
                if size <= 0 or size > 20 * 1024 * 1024:
                    break
                frame = await proc.stdout.readexactly(size)
                self._latest_frame = frame
                self._frame_seq += 1
                self._last_frame_ts = time.monotonic()
                if self._state != "streaming":
                    self._state = "streaming"
                    await self._broadcast_status()
                async with self._frame_cond:
                    self._frame_cond.notify_all()
        except (asyncio.IncompleteReadError, asyncio.CancelledError):
            pass
        except Exception as exc:
            logger.debug("Screen frame reader ended: %s", exc)
        finally:
            if self._proc is proc:
                if self._state not in ("error", "idle"):
                    self._state = "idle"
                async with self._frame_cond:
                    self._frame_cond.notify_all()
                await self._broadcast_status()

    async def _read_events_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        try:
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    logger.debug("screen_helper stderr: %s", line[:240])
                    continue
                etype = ev.get("event")
                if etype == "awaiting_consent":
                    self._state = "awaiting_consent"
                    await self._broadcast_status()
                elif etype == "restore_token":
                    tok = str(ev.get("token") or "").strip()
                    if tok:
                        self.store.set_meta(RESTORE_TOKEN_KEY, tok)
                        await self._broadcast_status()
                elif etype == "streaming":
                    self._state = "streaming"
                    self._out_width = int(ev.get("width") or 0)
                    self._out_height = int(ev.get("height") or 0)
                    await self._broadcast_status()
                elif etype == "error":
                    self._state = "error"
                    self._error = str(ev.get("message") or "Eroare captură ecran")
                    # If a saved restore token became invalid, clear it so next try opens picker cleanly
                    if ev.get("code") == "portal_error" and self._get_restore_token():
                        self.clear_restore_token()
                    await self._broadcast_status()
                elif etype == "stopped":
                    self._state = "idle"
                    await self._broadcast_status()
        except asyncio.CancelledError:
            return

    async def _idle_watchdog(self) -> None:
        """Stops screen capture automatically if no phone has watched for 45 seconds."""
        try:
            while True:
                await asyncio.sleep(10)
                if self._state == "awaiting_consent":
                    continue
                if self._viewer_count == 0 and (time.monotonic() - self._last_access_ts) > 45.0:
                    logger.info("Auto-stopping idle laptop screen capture")
                    await self.stop()
                    return
        except asyncio.CancelledError:
            return

    async def get_latest_frame(self, wait_s: float = 3.0) -> bytes | None:
        self._last_access_ts = time.monotonic()
        if self._latest_frame is not None:
            return self._latest_frame
        if self._proc is None or self._proc.returncode is not None:
            return None
        deadline = time.monotonic() + wait_s
        async with self._frame_cond:
            while self._latest_frame is None and self._proc is not None and self._proc.returncode is None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                try:
                    await asyncio.wait_for(self._frame_cond.wait(), timeout=rem)
                except asyncio.TimeoutError:
                    break
        return self._latest_frame

    async def mjpeg_stream(self) -> AsyncIterator[bytes]:
        self._viewer_count += 1
        self._last_access_ts = time.monotonic()
        last_sent_seq = -1
        try:
            while True:
                self._last_access_ts = time.monotonic()
                if self._proc is None or self._proc.returncode is not None:
                    break
                frame: bytes | None = None
                async with self._frame_cond:
                    if self._latest_frame is not None and self._frame_seq != last_sent_seq:
                        frame = self._latest_frame
                        last_sent_seq = self._frame_seq
                    else:
                        try:
                            await asyncio.wait_for(self._frame_cond.wait(), timeout=1.5)
                        except asyncio.TimeoutError:
                            # Re-send latest frame as keepalive so Safari keeps the MJPEG stream open
                            if self._latest_frame is not None:
                                frame = self._latest_frame
                        else:
                            if self._latest_frame is not None and self._frame_seq != last_sent_seq:
                                frame = self._latest_frame
                                last_sent_seq = self._frame_seq
                if frame is not None:
                    header = (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(frame)}\r\n\r\n".encode("ascii")
                    )
                    yield header + frame + b"\r\n"
        except asyncio.CancelledError:
            return
        finally:
            self._viewer_count = max(0, self._viewer_count - 1)
            self._last_access_ts = time.monotonic()
