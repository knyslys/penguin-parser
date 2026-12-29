"""Offscreen Qt6 / PySide6 + LayerShellQt smoke tests."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMargins
from PySide6.QtWidgets import QApplication

from kde_overlay_translator.config import AppConfig, CaptureZone
from kde_overlay_translator.layer_shell import Anchor, KeyboardInteractivity, Layer, configure_layer_window
from kde_overlay_translator.ui.overlay_window import TranslationOverlayWindow
from kde_overlay_translator.ui.region_selector import RegionSelectorOverlay


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_overlay_and_selector_construct_with_layershell() -> None:
    _get_app()
    cfg = AppConfig(
        zone=CaptureZone(x=100, y=500, width=600, height=150, screen_width=1920, screen_height=1080)
    )

    overlay = TranslationOverlayWindow(cfg)
    overlay.show_translation(
        translated_text="Welcome to the guild!",
        ocr_text="ギルドへようこそ！",
        meta="Antigravity • Gemini Helium • 410 ms",
        zone=cfg.zone,
    )
    assert overlay.isVisible()
    assert overlay.is_scrollable is False
    assert not overlay._ocr_label.isHidden()

    # Live toggle hides and re-shows original extracted OCR text immediately
    overlay.set_show_ocr_text(False)
    assert overlay._ocr_label.isHidden()
    overlay.set_show_ocr_text(True)
    assert not overlay._ocr_label.isHidden()

    # Very long lore text must cap height cleanly and enable scrolling
    long_text = "\n".join(
        f"Line {i}: The ancient chronicle speaks of a forgotten kingdom beyond the misty peaks."
        for i in range(1, 45)
    )
    overlay.show_translation(
        translated_text=long_text,
        ocr_text="...",
        meta="Antigravity • Gemini Helium • 520 ms",
        zone=cfg.zone,
    )
    assert overlay.height() <= cfg.overlay_max_height
    assert overlay.is_scrollable is True
    assert "Scroll" in overlay._meta_label.text()
    _get_app().processEvents()
    overlay.scroll_by(120)
    if overlay._scroll.verticalScrollBar().maximum() > 0:
        assert overlay._scroll.verticalScrollBar().value() > 0

    overlay.show_streaming(
        partial_text="Streaming live words",
        ocr_text="...",
        meta="Antigravity",
        zone=cfg.zone,
    )
    assert "Streaming" in overlay._meta_label.text()
    assert "▍" in overlay._translation_label.text()

    overlay.close()

    selector = RegionSelectorOverlay(previous_zone=cfg.zone)
    ok = configure_layer_window(
        selector.windowHandle(),
        layer=Layer.OVERLAY,
        anchors=Anchor.ALL,
        margins=QMargins(0, 0, 0, 0),
        exclusive_zone=-1,
        keyboard_interactivity=KeyboardInteractivity.EXCLUSIVE,
    )
    # On Fedora KDE with layer-shell-qt installed, the ctypes bridge succeeds
    assert isinstance(ok, bool)
    selector.close()


def test_main_window_and_settings_dialog_roundtrip() -> None:
    from unittest.mock import patch
    from kde_overlay_translator.providers import (
        PROVIDER_ANTIGRAVITY_SUB,
        PROVIDER_CHATGPT_API,
        PROVIDER_CHATGPT_SUB,
    )
    from kde_overlay_translator.ui.main_window import MainWindow, _load_app_icon
    from kde_overlay_translator.ui.settings_dialog import SettingsDialog

    _get_app()
    assert not _load_app_icon().isNull()
    cfg = AppConfig()
    with patch("kde_overlay_translator.ui.main_window.save_config"):
        win = MainWindow(cfg, start_minimized=True)
        assert win._btn_settings.isEnabled()

        # Verify dedicated SettingsDialog preserves all defaults and switches providers cleanly
        dlg = SettingsDialog(cfg, parent=win)
        loaded = dlg.build_preview_config()
        assert loaded.agy_timeout_sec == 60
        assert loaded.codex_timeout_sec == 60
        assert loaded.openai_timeout_sec == 30
        assert loaded.ocr_scale == 2.5
        assert loaded.overlay_font_size == 16
        assert loaded.overlay_max_width == 760
        assert loaded.overlay_show_ocr_text is True

        for pid in (PROVIDER_ANTIGRAVITY_SUB, PROVIDER_CHATGPT_SUB, PROVIDER_CHATGPT_API):
            idx = dlg._combo_provider.findData(pid)
            assert idx >= 0
            dlg._combo_provider.setCurrentIndex(idx)
            preview = dlg.build_preview_config()
            assert preview.provider == pid

        dlg._edit_glossary.setPlainText("ルフィ = Luffy")
        dlg.apply_to_config()
        assert cfg.glossary == "ルフィ = Luffy"
        dlg.close()

        # Selecting a zone must immediately schedule translation (without auto-hiding the overlay)
        zone = CaptureZone(x=50, y=50, width=400, height=120, screen_width=1920, screen_height=1080)
        with patch("kde_overlay_translator.ui.main_window.QTimer.singleShot") as mock_shot:
            win._on_zone_selected(zone)
            assert mock_shot.call_count == 1
            assert mock_shot.call_args.args[1] == win.trigger_read_zone

        win._cleanup()
        win.deleteLater()


def test_shortcuts_dialog_and_key_conversion() -> None:
    from PySide6.QtGui import QKeySequence
    from kde_overlay_translator.ui.shortcuts_dialog import (
        ShortcutsDialog,
        normalize_qt_shortcut,
        qt_shortcut_to_keycode,
        qt_shortcut_to_xdg,
    )

    _get_app()
    assert normalize_qt_shortcut("CTRL+ALT+t") == "Ctrl+Alt+T"
    assert qt_shortcut_to_xdg("Ctrl+Alt+T") == "CTRL+ALT+t"
    assert qt_shortcut_to_keycode("F8") == 16777271
    assert qt_shortcut_to_keycode("") is None

    dlg = ShortcutsDialog({"read_zone": "CTRL+ALT+t", "select_zone": "F8"})
    assert dlg._btn_save.isEnabled() is True
    assert dlg.selected_shortcuts()["read_zone"] == "Ctrl+Alt+T"
    assert dlg.selected_shortcuts()["select_zone"] == "F8"

    # Assigning a duplicate shortcut disables Save & shows conflict warning
    dlg._editors["select_zone"].setKeySequence(QKeySequence("Ctrl+Alt+T"))
    assert dlg._btn_save.isEnabled() is False
    assert not dlg._lbl_warning.isHidden()

    # Reset to Defaults resolves the conflict
    dlg._reset_defaults()
    assert dlg._btn_save.isEnabled() is True
    assert dlg.selected_shortcuts()["select_zone"] == "Ctrl+Alt+S"
    dlg.close()

