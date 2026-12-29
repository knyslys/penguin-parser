"""Tests for local Unix socket IPC control server and client."""

from __future__ import annotations

from pathlib import Path

from kde_overlay_translator.ipc import IpcServer, send_command


def test_ipc_roundtrip(tmp_path: Path) -> None:
    received: list[str] = []

    def handler(cmd: str) -> str:
        received.append(cmd)
        return f"OK handled:{cmd}"

    sock_path = tmp_path / "test.sock"
    server = IpcServer(handler=handler, socket_path=sock_path)
    server.start()
    try:
        reply = send_command("read", socket_path=sock_path)
        assert reply == "OK handled:read"
        reply2 = send_command("select", socket_path=sock_path)
        assert reply2 == "OK handled:select"
        assert received == ["read", "select"]
    finally:
        server.stop()
        assert not sock_path.exists()
