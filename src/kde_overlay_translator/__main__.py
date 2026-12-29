"""Entrypoint for KDE Overlay Translator."""

from __future__ import annotations

import argparse
import logging
import sys

from . import APP_ID, APP_NAME
from .config import load_config
from .ipc import cli_main as ipc_cli_main


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="penguin-parser",
        description="Penguin Parser — Wayland / KDE Plasma 6 game overlay translator (Tesseract OCR + Antigravity / ChatGPT).",
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start minimized in the KDE system tray.",
    )
    parser.add_argument(
        "--ctl",
        choices=["read", "select", "toggle", "toggle_ocr", "watch", "scroll_up", "scroll_down", "show", "status", "quit"],
        help="Send a control command to an already-running instance and exit.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable verbose debug logging.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.ctl:
        return ipc_cli_main([args.ctl])

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    from PySide6.QtWidgets import QApplication
    from .ui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName(APP_ID)
    app.setQuitOnLastWindowClosed(False)

    cfg = load_config()
    window = MainWindow(cfg, start_minimized=args.minimized)
    # Keep a strong reference for the lifetime of the Qt event loop
    app._kot_main_window = window  # type: ignore[attr-defined]
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
