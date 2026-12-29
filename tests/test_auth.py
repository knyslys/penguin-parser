"""Tests for browser-based OAuth auth helpers and WebLoginDialog."""

from __future__ import annotations

import os
import subprocess
import sys
from unittest.mock import patch

from kde_overlay_translator.auth import (
    PROVIDER_ANTIGRAVITY_SUB,
    PROVIDER_CHATGPT_SUB,
    build_web_login_command,
    check_auth_status,
    extract_auth_url,
    logout_subscription,
    strip_ansi,
)
from kde_overlay_translator.config import AppConfig


def test_strip_ansi_and_extract_auth_url() -> None:
    line = "\x1b[32mOpen browser:\x1b[0m https://auth.openai.com/oauth/authorize?client_id=abc123.\n"
    assert strip_ansi(line).startswith("Open browser: https://")
    assert extract_auth_url(line) == "https://auth.openai.com/oauth/authorize?client_id=abc123"
    assert extract_auth_url("no url here") is None


def test_flatpak_host_command_wrapping() -> None:
    from kde_overlay_translator.auth import wrap_host_command

    with patch("kde_overlay_translator.auth.is_flatpak", return_value=False):
        assert wrap_host_command(["agy", "login"]) == ["agy", "login"]
    with patch("kde_overlay_translator.auth.is_flatpak", return_value=True):
        with patch("kde_overlay_translator.auth.shutil.which", return_value="/usr/bin/flatpak-spawn"):
            assert wrap_host_command(["agy", "login"]) == ["flatpak-spawn", "--host", "agy", "login"]


def test_build_web_login_commands_and_env_isolation() -> None:
    cfg = AppConfig()
    with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-should-be-stripped"}):
        with patch("kde_overlay_translator.auth.resolve_agy_binary", return_value="/usr/bin/agy"):
            cmd, _ = build_web_login_command(PROVIDER_ANTIGRAVITY_SUB, cfg)
            assert cmd == ["/usr/bin/agy", "login"]

        with patch("kde_overlay_translator.auth.resolve_codex_binary", return_value="/usr/bin/codex"):
            cmd, env = build_web_login_command(PROVIDER_CHATGPT_SUB, cfg)
            assert cmd == ["/usr/bin/codex", "login"]
            assert "OPENAI_API_KEY" not in env


def test_check_auth_status_and_logout() -> None:
    cfg = AppConfig()

    ok_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout="Signed in as user@example.com\n", stderr="")
    not_ok_proc = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="Not logged in\n")

    with patch("kde_overlay_translator.auth.resolve_agy_binary", return_value="/usr/bin/agy"):
        with patch("kde_overlay_translator.auth.subprocess.run", return_value=ok_proc) as mock_run:
            st = check_auth_status(PROVIDER_ANTIGRAVITY_SUB, cfg)
            assert st.logged_in is True
            assert mock_run.call_args.args[0] == ["/usr/bin/agy", "login", "--status"]

        with patch("kde_overlay_translator.auth.subprocess.run", return_value=ok_proc) as mock_run:
            ok, _ = logout_subscription(PROVIDER_ANTIGRAVITY_SUB, cfg)
            assert ok is True
            assert mock_run.call_args.args[0] == ["/usr/bin/agy", "logout"]

    with patch("kde_overlay_translator.auth.resolve_codex_binary", return_value="/usr/bin/codex"):
        with patch("kde_overlay_translator.auth.subprocess.run", return_value=not_ok_proc) as mock_run:
            st = check_auth_status(PROVIDER_CHATGPT_SUB, cfg)
            assert st.logged_in is False
            assert mock_run.call_args.args[0] == ["/usr/bin/codex", "login", "status"]
            assert "OPENAI_API_KEY" not in mock_run.call_args.kwargs["env"]


def test_web_login_dialog_detects_url_and_succeeds() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from kde_overlay_translator.ui.auth_dialog import WebLoginDialog

    app = QApplication.instance() or QApplication([])
    script = "import sys; print('Visit https://accounts.google.com/o/oauth2/auth?x=1'); sys.stdout.flush()"
    dlg = WebLoginDialog(
        title="Test Web Login",
        description="Testing browser login dialog",
        command=[sys.executable, "-c", script],
        env=os.environ.copy(),
    )
    dlg.start()
    result = dlg.exec()
    assert result == WebLoginDialog.DialogCode.Accepted
    assert dlg._detected_url == "https://accounts.google.com/o/oauth2/auth?x=1"
    assert dlg._btn_open_browser.isEnabled()
