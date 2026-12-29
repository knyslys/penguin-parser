"""Local Unix domain socket IPC server and CLI controller (`kot-ctl`).

Allows triggering actions (`read`, `select`, `toggle`, `show`, `status`, `quit`)
from KDE System Settings custom shortcuts, scripts, or gamepad mappers.
"""

from __future__ import annotations

import logging
import os
import socket
import sys
import threading
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)


def default_socket_path() -> Path:
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir and os.path.isdir(runtime_dir):
        return Path(runtime_dir) / "penguin-parser.sock"
    return Path("/tmp") / f"penguin-parser-{os.getuid()}.sock"


class IpcServer:
    """Lightweight newline-delimited Unix socket server running in a daemon thread."""

    def __init__(
        self,
        handler: Callable[[str], str],
        socket_path: Path | None = None,
    ) -> None:
        self.socket_path = socket_path or default_socket_path()
        self._handler = handler
        self._stop_event = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        sock.listen(8)
        sock.settimeout(0.5)
        self._sock = sock
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._serve_loop, name="kot-ipc", daemon=True)
        self._thread.start()
        log.info("IPC socket listening at %s", self.socket_path)

    def _serve_loop(self) -> None:
        assert self._sock is not None
        while not self._stop_event.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(2.0)
                try:
                    data = conn.recv(4096).decode("utf-8", errors="replace").strip()
                    reply = self._handler(data) if data else "ERR empty command"
                    conn.sendall((reply.strip() + "\n").encode("utf-8"))
                except Exception as exc:
                    log.debug("IPC client error: %s", exc)

    def stop(self) -> None:
        self._stop_event.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass


def send_command(command: str, socket_path: Path | None = None, timeout: float = 3.0) -> str:
    path = socket_path or default_socket_path()
    if not path.exists():
        raise ConnectionRefusedError(
            f"Penguin Parser is not running (socket not found: {path})."
        )
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(path))
        sock.sendall((command.strip() + "\n").encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            part = sock.recv(4096)
            if not part:
                break
            chunks.append(part)
            if b"\n" in part:
                break
    return b"".join(chunks).decode("utf-8", errors="replace").strip()


def cli_main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    valid = ("read", "select", "toggle", "toggle_ocr", "watch", "scroll_up", "scroll_down", "show", "status", "quit")
    if not args or args[0] in ("-h", "--help"):
        print("Usage: penguin-ctl <read|select|toggle|toggle_ocr|watch|scroll_up|scroll_down|show|status|quit>")
        return 0
    cmd = args[0].lower()
    if cmd not in valid:
        print(f"Unknown command '{cmd}'. Valid commands: {', '.join(valid)}", file=sys.stderr)
        return 2
    try:
        reply = send_command(cmd)
        print(reply)
        return 0 if reply.startswith("OK") else 1
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(cli_main())
