"""In-app Qt6 dialog for browser-based OAuth sign-in (Antigravity & ChatGPT subscriptions)."""

from __future__ import annotations

import logging
import subprocess
import threading
from typing import Mapping

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..auth import extract_auth_url, strip_ansi

log = logging.getLogger(__name__)


class _ProcSignals(QObject):
    output_line = Signal(str)
    url_detected = Signal(str)
    finished = Signal(int, str)  # returncode, error_message


class WebLoginDialog(QDialog):
    """Runs an official browser OAuth flow (or local helper install) without a terminal window."""

    def __init__(
        self,
        *,
        title: str,
        description: str,
        command: list[str],
        env: Mapping[str, str],
        cwd: str | None = None,
        success_text: str = "Signed in successfully!",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._command = list(command)
        self._env = dict(env)
        self._cwd = cwd
        self._success_text = success_text
        self._proc: subprocess.Popen[str] | None = None
        self._cancelled = False
        self._detected_url: str = ""
        self._finished = False

        self._signals = _ProcSignals(self)
        self._signals.output_line.connect(self._on_output_line)
        self._signals.url_detected.connect(self._on_url_detected)
        self._signals.finished.connect(self._on_finished)

        self.setWindowTitle(title)
        self.setModal(True)
        self.resize(520, 300)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        self._lbl_desc = QLabel(description)
        self._lbl_desc.setWordWrap(True)
        layout.addWidget(self._lbl_desc)

        self._progress = QProgressBar()
        self._progress.setRange(0, 0)  # indeterminate busy indicator
        layout.addWidget(self._progress)

        self._lbl_state = QLabel("Opening your default web browser…")
        self._lbl_state.setWordWrap(True)
        self._lbl_state.setStyleSheet("font-weight: bold;")
        layout.addWidget(self._lbl_state)

        self._log_box = QPlainTextEdit()
        self._log_box.setReadOnly(True)
        self._log_box.setMaximumHeight(130)
        self._log_box.setPlaceholderText("Waiting for sign-in response…")
        layout.addWidget(self._log_box, stretch=1)

        btn_row = QHBoxLayout()
        self._btn_open_browser = QPushButton("Open Sign-in Page in Browser")
        self._btn_open_browser.setEnabled(False)
        self._btn_open_browser.clicked.connect(self._open_detected_url)

        self._btn_cancel = QPushButton("Cancel")
        self._btn_cancel.clicked.connect(self._cancel_and_close)

        btn_row.addWidget(self._btn_open_browser)
        btn_row.addStretch(1)
        btn_row.addWidget(self._btn_cancel)
        layout.addLayout(btn_row)

    def start(self) -> None:
        """Start the background browser-login process."""
        if self._proc is not None:
            return
        threading.Thread(target=self._run_worker, name="kot-web-login", daemon=True).start()

    def _run_worker(self) -> None:
        try:
            proc = subprocess.Popen(
                self._command,
                cwd=self._cwd,
                env=self._env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            self._proc = proc
        except OSError as exc:
            self._signals.finished.emit(-1, f"Failed to launch login helper: {exc}")
            return

        assert proc.stdout is not None
        try:
            for raw_line in proc.stdout:
                clean = strip_ansi(raw_line).rstrip("\r\n")
                if clean:
                    self._signals.output_line.emit(clean)
                    url = extract_auth_url(clean)
                    if url:
                        self._signals.url_detected.emit(url)
            rc = proc.wait()
            self._signals.finished.emit(rc, "")
        except Exception as exc:
            self._signals.finished.emit(-1, str(exc))

    def _on_output_line(self, line: str) -> None:
        self._log_box.appendPlainText(line)

    def _on_url_detected(self, url: str) -> None:
        if not self._detected_url:
            self._detected_url = url
            self._btn_open_browser.setEnabled(True)
            self._lbl_state.setText("Complete sign-in in your web browser (or click 'Open Sign-in Page in Browser').")

    def _open_detected_url(self) -> None:
        if self._detected_url:
            QDesktopServices.openUrl(QUrl(self._detected_url))

    def _on_finished(self, returncode: int, err: str) -> None:
        self._finished = True
        self._progress.setRange(0, 1)
        self._progress.setValue(1)

        if self._cancelled:
            self.reject()
            return

        if returncode == 0:
            self._lbl_state.setStyleSheet("font-weight: bold; color: #2ecc71;")
            self._lbl_state.setText(self._success_text)
            QTimer.singleShot(350, self.accept)
        else:
            self._lbl_state.setStyleSheet("font-weight: bold; color: #e74c3c;")
            msg = err or f"Sign-in did not complete (exit code {returncode})."
            self._lbl_state.setText(msg)
            self._btn_cancel.setText("Close")

    def _terminate_proc(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _cancel_and_close(self) -> None:
        self._cancelled = True
        self._terminate_proc()
        self.reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._finished:
            self._cancelled = True
            self._terminate_proc()
        super().closeEvent(event)
