"""Wayland screen capture via PipeWire/GStreamer (ScreenCast portal) and Spectacle fallback."""

from __future__ import annotations

import io
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass

from PIL import Image

from .config import CaptureZone

log = logging.getLogger(__name__)


class CaptureError(RuntimeError):
    """Raised when screen capture fails."""


@dataclass
class DesktopBounds:
    """Bounding box of the entire virtual desktop in logical Qt coordinates."""

    x: int
    y: int
    width: int
    height: int


def crop_zone_from_image(
    image: Image.Image,
    zone: CaptureZone,
    *,
    full_desktop: DesktopBounds | None = None,
) -> Image.Image:
    """Crop the selected logical zone from a full-monitor or full-desktop capture.

    Handles HiDPI / fractional scaling by mapping proportionally against either
    the zone's screen geometry (for single-monitor PipeWire streams) or the
    virtual desktop bounding box (for full-desktop Spectacle captures).
    """
    if not zone.is_valid():
        raise CaptureError("Selected reading zone is too small. Please select a new zone.")

    img_w, img_h = image.size
    if img_w <= 0 or img_h <= 0:
        raise CaptureError("Captured frame is empty.")

    if full_desktop is not None and full_desktop.width > 0 and full_desktop.height > 0:
        rx = (zone.x - full_desktop.x) / full_desktop.width
        ry = (zone.y - full_desktop.y) / full_desktop.height
        rw = zone.width / full_desktop.width
        rh = zone.height / full_desktop.height
    else:
        rx, ry, rw, rh = zone.normalized_in_screen()

    left = max(0, min(img_w - 1, int(round(rx * img_w))))
    top = max(0, min(img_h - 1, int(round(ry * img_h))))
    right = max(left + 1, min(img_w, int(round((rx + rw) * img_w))))
    bottom = max(top + 1, min(img_h, int(round((ry + rh) * img_h))))

    return image.crop((left, top, right, bottom))


class PipeWireFrameGrabber:
    """Maintains a live PipeWire ScreenCast GStreamer pipeline and caches the latest frame.

    KWin's PipeWire ScreenCast stream is damage-driven (it only pushes buffers
    when pixels change). Caching the most recent frame via `appsink`'s
    `new-sample` callback ensures `grab_frame()` returns instantly even when the
    game is sitting on a static dialogue box.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._frame_ready = threading.Event()
        self._latest_rgb: bytes | None = None
        self._width: int = 0
        self._height: int = 0
        self._last_frame_ts: float = 0.0
        self._pipeline = None
        self._pw_fd: int | None = None
        self._node_id: int | None = None
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def frame_size(self) -> tuple[int, int]:
        with self._lock:
            return (self._width, self._height)

    def start(self, pw_fd: int, node_id: int) -> None:
        self.stop()
        try:
            import gi

            gi.require_version("Gst", "1.0")
            from gi.repository import Gst
        except Exception as exc:
            raise CaptureError(f"GStreamer / PyGObject is unavailable: {exc}") from exc

        Gst.init(None)

        dup_fd = os.dup(pw_fd)
        pipeline_desc = (
            f"pipewiresrc fd={dup_fd} path={int(node_id)} do-timestamp=true keepalive-time=1000 "
            "! videoconvert "
            "! video/x-raw,format=RGB "
            "! appsink name=kot_sink emit-signals=true max-buffers=1 drop=true sync=false"
        )
        try:
            pipeline = Gst.parse_launch(pipeline_desc)
        except Exception as exc:
            try:
                os.close(dup_fd)
            except OSError:
                pass
            raise CaptureError(f"Failed to create GStreamer PipeWire pipeline: {exc}") from exc

        sink = pipeline.get_by_name("kot_sink")
        if sink is None:
            pipeline.set_state(Gst.State.NULL)
            try:
                os.close(dup_fd)
            except OSError:
                pass
            raise CaptureError("GStreamer appsink element could not be found.")

        sink.connect("new-sample", self._on_new_sample)

        ret = pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            pipeline.set_state(Gst.State.NULL)
            try:
                os.close(dup_fd)
            except OSError:
                pass
            raise CaptureError("GStreamer failed to start PipeWire capture pipeline.")

        self._pipeline = pipeline
        self._pw_fd = dup_fd
        self._node_id = int(node_id)
        self._running = True
        self._frame_ready.clear()
        log.info("PipeWire GStreamer capture started (node_id=%s)", node_id)

    def _on_new_sample(self, sink):  # type: ignore[no-untyped-def]
        from gi.repository import Gst

        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK

        caps = sample.get_caps()
        buf = sample.get_buffer()
        if caps is None or buf is None:
            return Gst.FlowReturn.OK

        struct = caps.get_structure(0)
        ok_w, width = struct.get_int("width")
        ok_h, height = struct.get_int("height")
        if not (ok_w and ok_h) or width <= 0 or height <= 0:
            return Gst.FlowReturn.OK

        ok_map, map_info = buf.map(Gst.MapFlags.READ)
        if not ok_map:
            return Gst.FlowReturn.OK

        try:
            data = bytes(map_info.data)
            expected = width * height * 3
            if len(data) >= expected:
                # Handle possible row stride alignment cleanly
                if len(data) == expected:
                    rgb_bytes = data
                else:
                    stride = len(data) // height
                    row_bytes = width * 3
                    rgb_bytes = b"".join(
                        data[r * stride : r * stride + row_bytes] for r in range(height)
                    )
                with self._lock:
                    self._latest_rgb = rgb_bytes
                    self._width = width
                    self._height = height
                    self._last_frame_ts = time.monotonic()
                self._frame_ready.set()
        finally:
            buf.unmap(map_info)

        return Gst.FlowReturn.OK

    def grab_frame(self, timeout_sec: float = 3.0) -> Image.Image:
        if not self._running:
            raise CaptureError("PipeWire capture stream is not running.")
        if not self._frame_ready.wait(timeout=timeout_sec):
            raise CaptureError(
                "Timed out waiting for a frame from PipeWire ScreenCast. "
                "Try moving the mouse briefly or reconnecting Screen Capture."
            )
        with self._lock:
            if not self._latest_rgb or self._width <= 0 or self._height <= 0:
                raise CaptureError("No valid PipeWire frame available yet.")
            return Image.frombytes("RGB", (self._width, self._height), self._latest_rgb)

    def stop(self) -> None:
        self._running = False
        if self._pipeline is not None:
            try:
                from gi.repository import Gst

                self._pipeline.set_state(Gst.State.NULL)
            except Exception:
                pass
            self._pipeline = None
        if self._pw_fd is not None:
            try:
                os.close(self._pw_fd)
            except OSError:
                pass
            self._pw_fd = None
        with self._lock:
            self._latest_rgb = None
            self._width = 0
            self._height = 0
        self._frame_ready.clear()


def _is_flatpak() -> bool:
    """Return True when running inside a Flatpak sandbox."""
    return os.path.isfile("/.flatpak-info")


def _capture_via_host_spectacle(timeout_sec: int = 10) -> Image.Image:
    """Capture the full desktop via host KDE Spectacle from inside a Flatpak sandbox."""
    flatpak_spawn = shutil.which("flatpak-spawn")
    if not flatpak_spawn:
        raise CaptureError(
            "Running in Flatpak without `flatpak-spawn` access to KDE Spectacle. "
            "Click 'Connect Capture' to use PipeWire ScreenCast instead."
        )

    script = (
        "if ! command -v spectacle >/dev/null 2>&1; then exit 127; fi; "
        "dir=$(mktemp -d /tmp/kot_spec_XXXXXX) || exit 1; "
        "trap 'rm -rf \"$dir\"' EXIT; "
        "out=\"$dir/capture.png\"; "
        "spectacle -f -b -n -o \"$out\" >&2 && [ -s \"$out\" ] && cat \"$out\""
    )
    cmd = [flatpak_spawn, "--host", "sh", "-c", script]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout_sec, check=False)
    except subprocess.TimeoutExpired as exc:
        raise CaptureError(f"Spectacle capture timed out after {timeout_sec}s.") from exc
    except OSError as exc:
        raise CaptureError(f"Failed to launch host Spectacle via flatpak-spawn: {exc}") from exc

    err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
    if proc.returncode == 127:
        raise CaptureError(
            "KDE Spectacle binary not found on host system. "
            "Click 'Connect Capture' to use PipeWire ScreenCast instead."
        )
    if proc.returncode != 0 or not proc.stdout:
        raise CaptureError(
            f"Host Spectacle failed (code {proc.returncode}). "
            f"For reliable silent Wayland capture, click 'Connect Capture' to use PipeWire ScreenCast instead.\n{err[:300]}"
        )

    try:
        with Image.open(io.BytesIO(proc.stdout)) as img:
            return img.convert("RGB")
    except Exception as exc:
        raise CaptureError(
            f"Failed to decode screenshot from host Spectacle: {exc}\n{err[:300]}"
        ) from exc


def capture_via_spectacle(
    zone: CaptureZone,
    *,
    full_desktop: DesktopBounds | None = None,
    timeout_sec: int = 10,
) -> Image.Image:
    """Capture the screen using KDE's built-in Spectacle CLI and crop the selected zone."""
    spectacle = shutil.which("spectacle")
    if not spectacle:
        if _is_flatpak():
            full_img = _capture_via_host_spectacle(timeout_sec=timeout_sec)
            return crop_zone_from_image(full_img, zone, full_desktop=full_desktop)
        raise CaptureError(
            "KDE Spectacle binary not found in PATH. "
            "Click 'Connect Capture' to use PipeWire ScreenCast instead."
        )

    with tempfile.NamedTemporaryFile(prefix="kot_spec_", suffix=".png", delete=True) as tmp:
        # -f: entire desktop, -b: background (no GUI), -n: no notification, -o: output file
        cmd = [spectacle, "-f", "-b", "-n", "-o", tmp.name]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec, check=False)
        except subprocess.TimeoutExpired as exc:
            raise CaptureError(f"Spectacle capture timed out after {timeout_sec}s.") from exc
        except OSError as exc:
            raise CaptureError(f"Failed to launch Spectacle: {exc}") from exc

        if proc.returncode != 0 or not os.path.exists(tmp.name) or os.path.getsize(tmp.name) == 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise CaptureError(
                f"Spectacle failed (code {proc.returncode}). "
                f"For reliable silent Wayland capture, connect PipeWire ScreenCast instead.\n{err[:300]}"
            )

        with Image.open(tmp.name) as img:
            full_img = img.convert("RGB")

    return crop_zone_from_image(full_img, zone, full_desktop=full_desktop)
