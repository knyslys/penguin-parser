"""Tests for Wayland screen capture, Flatpak host Spectacle bridge, and PipeWire fallback."""

from __future__ import annotations

import io
import os
import subprocess
from unittest.mock import MagicMock, patch

from PIL import Image

from kde_overlay_translator.capture import (
    CaptureError,
    DesktopBounds,
    capture_via_spectacle,
)
from kde_overlay_translator.config import AppConfig, CaptureZone
from kde_overlay_translator.portals import ScreenCastInfo


def _make_png_bytes(width: int = 200, height: int = 100, color: tuple[int, int, int] = (10, 20, 30)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color=color)
    # Paint a distinct pixel in the bottom-right quadrant to verify cropping
    img.paste((250, 120, 60), (100, 50, 200, 100))
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_capture_via_spectacle_in_flatpak_uses_host_spawn_and_crops() -> None:
    png_bytes = _make_png_bytes(200, 100)
    zone = CaptureZone(x=100, y=50, width=100, height=50, screen_width=200, screen_height=100)
    desktop = DesktopBounds(0, 0, 200, 100)

    def fake_which(name: str) -> str | None:
        if name == "spectacle":
            return None
        if name == "flatpak-spawn":
            return "/usr/bin/flatpak-spawn"
        return None

    proc = subprocess.CompletedProcess(args=[], returncode=0, stdout=png_bytes, stderr=b"")
    with patch("kde_overlay_translator.capture.shutil.which", side_effect=fake_which):
        with patch("kde_overlay_translator.capture._is_flatpak", return_value=True):
            with patch("kde_overlay_translator.capture.subprocess.run", return_value=proc) as mock_run:
                cropped = capture_via_spectacle(zone, full_desktop=desktop)

    cmd = mock_run.call_args.args[0]
    assert cmd[:3] == ["/usr/bin/flatpak-spawn", "--host", "sh"]
    assert "spectacle -f -b -n -o" in cmd[4]
    assert cropped.size == (100, 50)
    assert cropped.getpixel((10, 10)) == (250, 120, 60)


def test_capture_via_spectacle_in_flatpak_reports_missing_host_spectacle() -> None:
    zone = CaptureZone(x=0, y=0, width=50, height=50, screen_width=200, screen_height=100)

    def fake_which(name: str) -> str | None:
        return "/usr/bin/flatpak-spawn" if name == "flatpak-spawn" else None

    proc = subprocess.CompletedProcess(args=[], returncode=127, stdout=b"", stderr=b"")
    with patch("kde_overlay_translator.capture.shutil.which", side_effect=fake_which):
        with patch("kde_overlay_translator.capture._is_flatpak", return_value=True):
            with patch("kde_overlay_translator.capture.subprocess.run", return_value=proc):
                try:
                    capture_via_spectacle(zone)
                    raise AssertionError("Expected CaptureError when host spectacle is missing")
                except CaptureError as exc:
                    assert "Connect Capture" in str(exc)


def test_capture_via_spectacle_in_flatpak_reports_missing_flatpak_spawn() -> None:
    zone = CaptureZone(x=0, y=0, width=50, height=50, screen_width=200, screen_height=100)
    with patch("kde_overlay_translator.capture.shutil.which", return_value=None):
        with patch("kde_overlay_translator.capture._is_flatpak", return_value=True):
            try:
                capture_via_spectacle(zone)
                raise AssertionError("Expected CaptureError when flatpak-spawn is missing")
            except CaptureError as exc:
                assert "Connect Capture" in str(exc)


def test_main_window_auto_connects_pipewire_when_spectacle_unavailable() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from kde_overlay_translator.ui.main_window import MainWindow

    QApplication.instance() or QApplication([])
    zone = CaptureZone(x=0, y=0, width=100, height=50, screen_width=200, screen_height=100)
    cfg = AppConfig(capture_backend="pipewire", zone=zone)
    desktop = DesktopBounds(0, 0, 200, 100)

    with patch("kde_overlay_translator.ui.main_window.save_config"):
        win = MainWindow(cfg, start_minimized=True)
        try:
            fake_frame = Image.new("RGB", (200, 100), color=(42, 84, 126))
            win._portals.start_screencast = MagicMock(
                return_value=ScreenCastInfo(
                    pw_fd=99,
                    node_id=7,
                    restore_token="tok-123",
                    session_handle="/session/1",
                    width=200,
                    height=100,
                )
            )
            win._grabber.start = MagicMock()
            win._grabber.grab_frame = MagicMock(return_value=fake_frame)

            with patch(
                "kde_overlay_translator.ui.main_window.capture_via_spectacle",
                side_effect=CaptureError("no spectacle"),
            ):
                # Background Auto-Watch poll (allow_screencast_connect=False) must NOT prompt portal
                try:
                    win._capture_zone_crop(cfg, desktop, allow_screencast_connect=False)
                    raise AssertionError("Expected CaptureError when allow_screencast_connect=False")
                except CaptureError:
                    pass
                assert win._portals.start_screencast.call_count == 0

                # Explicit zone read (allow_screencast_connect=True) connects PipeWire ScreenCast
                cropped = win._capture_zone_crop(cfg, desktop, allow_screencast_connect=True)
                assert win._portals.start_screencast.call_count == 1
                assert win._grabber.start.call_count == 1
                assert cropped.size == (100, 50)
                assert cropped.getpixel((5, 5)) == (42, 84, 126)
        finally:
            win._cleanup()
            win.deleteLater()
