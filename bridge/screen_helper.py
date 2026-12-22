#!/usr/bin/env python3
"""Wayland XDG Desktop Portal ScreenCast + GStreamer MJPEG frame producer.

Runs under host `/usr/bin/python3` (which has PyGObject + GStreamer bindings)
and streams length-prefixed JPEG frames (`>I` byte length + JPEG payload) to
stdout while emitting newline-delimited JSON status events to stderr.
"""

from __future__ import annotations

import argparse
import json
import signal
import struct
import sys
import uuid

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstApp", "1.0")
from gi.repository import Gio, GLib, Gst  # noqa: E402

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST_IFACE = "org.freedesktop.portal.ScreenCast"
REQUEST_IFACE = "org.freedesktop.portal.Request"
SESSION_IFACE = "org.freedesktop.portal.Session"


def emit(event: str, **kwargs: object) -> None:
    payload = {"event": event, **kwargs}
    sys.stderr.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stderr.flush()


class PortalScreenStreamer:
    def __init__(self, *, fps: int, max_width: int, quality: int, restore_token: str) -> None:
        self.fps = max(1, min(15, fps))
        self.max_width = max(320, min(2560, max_width))
        self.quality = max(25, min(95, quality))
        self.restore_token = restore_token.strip()

        self.loop = GLib.MainLoop()
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.sender = self.bus.get_unique_name().lstrip(":").replace(".", "_")
        self.session_handle: str = ""
        self.pipeline: Gst.Element | None = None
        self.stopping = False
        self.out_fd = sys.stdout.buffer

    def _await_request(self, expected_path: str, call_fn, timeout_s: int = 120) -> tuple[int, dict]:
        result_box: dict[str, object] = {}
        inner_loop = GLib.MainLoop()
        sub_ids: list[int] = []

        def on_response(_conn, _sender, _path, _iface, _sig, params):
            resp_code, results = params.unpack()
            result_box["code"] = int(resp_code)
            result_box["results"] = results
            if inner_loop.is_running():
                inner_loop.quit()

        sub_ids.append(
            self.bus.signal_subscribe(
                PORTAL_BUS,
                REQUEST_IFACE,
                "Response",
                expected_path,
                None,
                Gio.DBusSignalFlags.NONE,
                on_response,
            )
        )

        def on_timeout():
            result_box["timeout"] = True
            if inner_loop.is_running():
                inner_loop.quit()
            return False

        timer_id = GLib.timeout_add_seconds(timeout_s, on_timeout)
        try:
            actual_handle = call_fn()
            if actual_handle and actual_handle != expected_path:
                sub_ids.append(
                    self.bus.signal_subscribe(
                        PORTAL_BUS,
                        REQUEST_IFACE,
                        "Response",
                        actual_handle,
                        None,
                        Gio.DBusSignalFlags.NONE,
                        on_response,
                    )
                )
            inner_loop.run()
        finally:
            GLib.source_remove(timer_id)
            for sid in sub_ids:
                self.bus.signal_unsubscribe(sid)

        if result_box.get("timeout"):
            raise TimeoutError("Timed out waiting for GNOME ScreenCast portal response")
        return int(result_box.get("code", 2)), dict(result_box.get("results") or {})

    def _new_token(self) -> tuple[str, str]:
        tok = f"agy_{uuid.uuid4().hex[:12]}"
        path = f"/org/freedesktop/portal/desktop/request/{self.sender}/{tok}"
        return tok, path

    def start(self) -> None:
        Gst.init(None)

        # 1. CreateSession
        tok, req_path = self._new_token()
        sess_tok = f"agy_sess_{uuid.uuid4().hex[:10]}"

        def call_create():
            res = self.bus.call_sync(
                PORTAL_BUS,
                PORTAL_PATH,
                SCREENCAST_IFACE,
                "CreateSession",
                GLib.Variant(
                    "(a{sv})",
                    (
                        {
                            "handle_token": GLib.Variant("s", tok),
                            "session_handle_token": GLib.Variant("s", sess_tok),
                        },
                    ),
                ),
                GLib.VariantType("(o)"),
                Gio.DBusCallFlags.NONE,
                15_000,
                None,
            )
            return res.unpack()[0]

        code, results = self._await_request(req_path, call_create, timeout_s=15)
        if code != 0 or "session_handle" not in results:
            raise RuntimeError(f"CreateSession failed (code={code})")
        self.session_handle = str(results["session_handle"])

        # 2. SelectSources (Monitor | Window, embedded cursor, persistent restore token)
        tok2, req_path2 = self._new_token()
        sel_opts: dict[str, GLib.Variant] = {
            "handle_token": GLib.Variant("s", tok2),
            "types": GLib.Variant("u", 3),  # 1=Monitor | 2=Window
            "multiple": GLib.Variant("b", False),
            "cursor_mode": GLib.Variant("u", 2),  # 2=Embedded
            "persist_mode": GLib.Variant("u", 2),  # 2=Persist until revoked
        }
        if self.restore_token:
            sel_opts["restore_token"] = GLib.Variant("s", self.restore_token)

        def call_select():
            res = self.bus.call_sync(
                PORTAL_BUS,
                PORTAL_PATH,
                SCREENCAST_IFACE,
                "SelectSources",
                GLib.Variant("(oa{sv})", (self.session_handle, sel_opts)),
                GLib.VariantType("(o)"),
                Gio.DBusCallFlags.NONE,
                15_000,
                None,
            )
            return res.unpack()[0]

        code2, _ = self._await_request(req_path2, call_select, timeout_s=15)
        if code2 != 0:
            raise RuntimeError(f"SelectSources failed (code={code2})")

        # 3. Start (may show native GNOME Share Screen dialog on first run)
        emit("awaiting_consent", has_restore_token=bool(self.restore_token))
        tok3, req_path3 = self._new_token()

        def call_start():
            res = self.bus.call_sync(
                PORTAL_BUS,
                PORTAL_PATH,
                SCREENCAST_IFACE,
                "Start",
                GLib.Variant(
                    "(osa{sv})",
                    (self.session_handle, "", {"handle_token": GLib.Variant("s", tok3)}),
                ),
                GLib.VariantType("(o)"),
                Gio.DBusCallFlags.NONE,
                120_000,
                None,
            )
            return res.unpack()[0]

        code3, res3 = self._await_request(req_path3, call_start, timeout_s=120)
        if code3 == 1:
            emit("error", code="cancelled", message="Partajarea ecranului a fost anulată pe laptop.")
            self.cleanup()
            return
        if code3 != 0:
            raise RuntimeError(f"Start failed (code={code3})")

        new_token = str(res3.get("restore_token") or "")
        if new_token:
            emit("restore_token", token=new_token)

        streams = res3.get("streams") or []
        if not streams:
            raise RuntimeError("Portal returned no PipeWire streams")
        node_id, stream_props = streams[0]
        node_id = int(node_id)
        size = stream_props.get("size") if isinstance(stream_props, dict) else None
        src_w, src_h = (int(size[0]), int(size[1])) if size and len(size) == 2 else (0, 0)

        # 4. OpenPipeWireRemote -> grab PipeWire FD
        pw_res, fd_list = self.bus.call_with_unix_fd_list_sync(
            PORTAL_BUS,
            PORTAL_PATH,
            SCREENCAST_IFACE,
            "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (self.session_handle, {})),
            GLib.VariantType("(h)"),
            Gio.DBusCallFlags.NONE,
            15_000,
            None,
            None,
        )
        fd_idx = int(pw_res.unpack()[0])
        fds = fd_list.steal_fds()
        pw_fd = int(fds[fd_idx])

        # Compute aspect-preserving target dimensions
        scale_caps = ""
        out_w, out_h = src_w, src_h
        if src_w > 0 and src_h > 0:
            if src_w > self.max_width:
                out_w = max(320, (self.max_width // 2) * 2)
                out_h = max(180, (int(round(src_h * out_w / src_w)) // 2) * 2)
            scale_caps = f" ! videoscale ! video/x-raw,width={out_w},height={out_h}"

        pipeline_desc = (
            f"pipewiresrc fd={pw_fd} path={node_id} do-timestamp=true keepalive-time=1000 "
            f"! videorate drop-only=true max-rate={self.fps} "
            f"! videoconvert"
            f"{scale_caps} "
            f"! jpegenc quality={self.quality} "
            f"! appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false"
        )

        self.pipeline = Gst.parse_launch(pipeline_desc)
        sink = self.pipeline.get_by_name("sink")
        sink.connect("new-sample", self._on_new_sample)

        gst_bus = self.pipeline.get_bus()
        gst_bus.add_signal_watch()
        gst_bus.connect("message", self._on_gst_message)

        ret = self.pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("Failed to start GStreamer PipeWire pipeline")

        emit("streaming", node_id=node_id, width=out_w, height=out_h, fps=self.fps, quality=self.quality)
        self.loop.run()

    def _on_new_sample(self, sink) -> Gst.FlowReturn:
        if self.stopping:
            return Gst.FlowReturn.EOS
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        buf = sample.get_buffer()
        ok, mapinfo = buf.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            data = bytes(mapinfo.data)
            if data:
                self.out_fd.write(struct.pack(">I", len(data)))
                self.out_fd.write(data)
                self.out_fd.flush()
        except BrokenPipeError:
            self.stop()
            return Gst.FlowReturn.EOS
        finally:
            buf.unmap(mapinfo)
        return Gst.FlowReturn.OK

    def _on_gst_message(self, _bus, msg) -> None:
        mtype = msg.type
        if mtype == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            emit("error", code="gst_error", message=f"{err.message} ({dbg or ''})")
            self.stop()
        elif mtype == Gst.MessageType.EOS:
            emit("stopped", reason="eos")
            self.stop()

    def stop(self) -> None:
        if self.stopping:
            return
        self.stopping = True
        if self.loop.is_running():
            self.loop.quit()

    def cleanup(self) -> None:
        if self.pipeline is not None:
            try:
                self.pipeline.set_state(Gst.State.NULL)
            except Exception:
                pass
            self.pipeline = None
        if self.session_handle:
            try:
                self.bus.call_sync(
                    PORTAL_BUS,
                    self.session_handle,
                    SESSION_IFACE,
                    "Close",
                    None,
                    None,
                    Gio.DBusCallFlags.NONE,
                    2_000,
                    None,
                )
            except Exception:
                pass
            self.session_handle = ""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fps", type=int, default=4)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--quality", type=int, default=72)
    parser.add_argument("--restore-token", type=str, default="")
    args = parser.parse_args()

    streamer = PortalScreenStreamer(
        fps=args.fps,
        max_width=args.width,
        quality=args.quality,
        restore_token=args.restore_token,
    )

    def _handle_sig(_signum, _frame):
        streamer.stop()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    try:
        streamer.start()
    except Exception as exc:
        emit("error", code="portal_error", message=str(exc))
        return 1
    finally:
        streamer.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
