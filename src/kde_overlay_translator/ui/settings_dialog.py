"""Dedicated Penguin Parser Settings window (LLM Providers, Translation & OCR, Capture/Overlay/Shortcuts)."""

from __future__ import annotations

import os
import threading
from typing import Callable

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..auth import (
    build_codex_local_install_command,
    build_web_login_command,
    logout_subscription,
    resolve_codex_binary,
)
from ..config import AppConfig
from ..ocr import check_tesseract
from ..providers import (
    PROVIDER_ANTIGRAVITY_SUB,
    PROVIDER_CHATGPT_API,
    PROVIDER_CHATGPT_SUB,
    PROVIDER_LABELS,
    create_provider,
)
from .auth_dialog import WebLoginDialog


class _SettingsSignals(QObject):
    provider_status_ready = Signal(str, bool, str, str)
    logout_done = Signal(str, bool, str)
    test_provider_done = Signal(bool, str)


class SettingsDialog(QDialog):
    """Dedicated Settings dialog for LLM Providers, Translation & OCR, and Capture/Overlay/Shortcuts."""

    settings_applied = Signal()

    def __init__(
        self,
        cfg: AppConfig,
        *,
        on_connect_screencast: Callable[[], None] | None = None,
        on_reset_screencast_token: Callable[[], None] | None = None,
        on_clear_history: Callable[[], None] | None = None,
        on_open_shortcuts: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._loading_ui = False
        self._on_connect_screencast = on_connect_screencast
        self._on_reset_screencast_token = on_reset_screencast_token
        self._on_clear_history = on_clear_history
        self._on_open_shortcuts = on_open_shortcuts

        self._signals = _SettingsSignals(self)
        self._signals.provider_status_ready.connect(self._on_provider_status_ready)
        self._signals.logout_done.connect(self._on_logout_done)
        self._signals.test_provider_done.connect(self._on_test_provider_done)

        self.setWindowTitle(f"Penguin Parser — Settings (Profile: {cfg.active_profile})")
        self.setModal(True)
        self.resize(760, 620)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        tabs = QTabWidget()
        tabs.addTab(self._build_provider_tab(), "LLM Providers")
        tabs.addTab(self._build_translation_ocr_tab(), "Translation & OCR")
        tabs.addTab(self._build_capture_overlay_tab(), "Capture, Overlay & Shortcuts")
        root.addWidget(tabs, stretch=1)

        footer = QHBoxLayout()
        self._lbl_notice = QLabel(f"Editing settings for active profile: {cfg.active_profile}")
        self._lbl_notice.setStyleSheet("color: gray; font-size: 11px;")

        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        btn_apply = QPushButton("Apply")
        btn_apply.clicked.connect(self._apply_only)
        btn_save = QPushButton("Save & Close")
        btn_save.setDefault(True)
        btn_save.setStyleSheet("font-weight: bold;")
        btn_save.clicked.connect(self._save_and_close)

        footer.addWidget(self._lbl_notice, stretch=1)
        footer.addWidget(btn_cancel)
        footer.addWidget(btn_apply)
        footer.addWidget(btn_save)
        root.addLayout(footer)

        self._populate_installed_ocr_langs()
        self._load_config_into_ui()

    # ------------------------------------------------------------------
    # Tabs
    # ------------------------------------------------------------------

    def _build_provider_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(10)

        top_form = QFormLayout()
        self._combo_provider = QComboBox()
        for pid, label in PROVIDER_LABELS.items():
            self._combo_provider.addItem(label, pid)
        self._combo_provider.currentIndexChanged.connect(self._on_provider_changed)
        top_form.addRow("Active LLM Provider:", self._combo_provider)
        layout.addLayout(top_form)

        self._provider_stack = QStackedWidget()

        # 0: Antigravity (Subscription via Web Login)
        p_agy = QGroupBox("Antigravity (Subscription)")
        agy_form = QFormLayout(p_agy)

        agy_auth_row = QHBoxLayout()
        self._btn_agy_login = QPushButton("Sign in via Web Browser…")
        self._btn_agy_login.setStyleSheet("font-weight: bold;")
        self._btn_agy_login.clicked.connect(lambda: self._start_web_login(PROVIDER_ANTIGRAVITY_SUB))
        self._btn_agy_logout = QPushButton("Sign Out")
        self._btn_agy_logout.clicked.connect(lambda: self._sign_out_subscription(PROVIDER_ANTIGRAVITY_SUB))
        agy_auth_row.addWidget(self._btn_agy_login)
        agy_auth_row.addWidget(self._btn_agy_logout)
        agy_auth_row.addStretch(1)

        self._edit_agy_bin = QLineEdit()
        self._edit_agy_bin.setPlaceholderText("Auto-detect (`agy` or ~/.local/bin/agy)")
        self._combo_agy_model = QComboBox()
        self._combo_agy_model.setEditable(True)
        self._combo_agy_model.addItems(["", "Gemini Helium", "Gemini Neon", "Gemini Carbon", "Gemini Hydrogen"])
        self._combo_agy_effort = QComboBox()
        self._combo_agy_effort.addItems(["low", "none", "medium", "high"])
        self._spin_agy_timeout = QSpinBox()
        self._spin_agy_timeout.setRange(5, 180)
        self._spin_agy_timeout.setSuffix(" s")
        agy_note = QLabel(
            "Sign in with your Google / Antigravity account in your web browser. "
            "Leave Model blank to use your default model, or choose Gemini Helium with Low effort for fastest translations."
        )
        agy_note.setWordWrap(True)
        agy_note.setStyleSheet("color: gray; font-size: 11px;")
        agy_form.addRow("Account:", agy_auth_row)
        agy_form.addRow("Model (optional):", self._combo_agy_model)
        agy_form.addRow("Reasoning Effort:", self._combo_agy_effort)
        agy_form.addRow("Timeout:", self._spin_agy_timeout)
        agy_form.addRow("agy Binary (optional):", self._edit_agy_bin)
        agy_form.addRow(agy_note)
        self._provider_stack.addWidget(p_agy)

        # 1: ChatGPT (Subscription via Web Login)
        p_codex = QGroupBox("ChatGPT (Subscription)")
        codex_form = QFormLayout(p_codex)

        codex_auth_row = QHBoxLayout()
        self._btn_codex_login = QPushButton("Sign in with ChatGPT (Web Browser)…")
        self._btn_codex_login.setStyleSheet("font-weight: bold;")
        self._btn_codex_login.clicked.connect(lambda: self._start_web_login(PROVIDER_CHATGPT_SUB))
        self._btn_codex_logout = QPushButton("Sign Out")
        self._btn_codex_logout.clicked.connect(lambda: self._sign_out_subscription(PROVIDER_CHATGPT_SUB))
        codex_auth_row.addWidget(self._btn_codex_login)
        codex_auth_row.addWidget(self._btn_codex_logout)
        codex_auth_row.addStretch(1)

        self._edit_codex_bin = QLineEdit()
        self._edit_codex_bin.setPlaceholderText("Auto-detect (installed locally automatically on sign-in)")
        self._combo_codex_model = QComboBox()
        self._combo_codex_model.setEditable(True)
        self._combo_codex_model.addItems(["", "gpt-5.4-mini", "gpt-5.3-codex", "gpt-5.2"])
        self._spin_codex_timeout = QSpinBox()
        self._spin_codex_timeout.setRange(5, 180)
        self._spin_codex_timeout.setSuffix(" s")
        codex_note = QLabel(
            "Opens ChatGPT sign-in directly in your web browser via OpenAI's official OAuth flow. "
            "OPENAI_API_KEY is ignored in this mode so your ChatGPT subscription quota is used instead of API billing."
        )
        codex_note.setWordWrap(True)
        codex_note.setStyleSheet("color: gray; font-size: 11px;")
        codex_form.addRow("Account:", codex_auth_row)
        codex_form.addRow("Model (optional):", self._combo_codex_model)
        codex_form.addRow("Timeout:", self._spin_codex_timeout)
        codex_form.addRow("Helper Binary (optional):", self._edit_codex_bin)
        codex_form.addRow(codex_note)
        self._provider_stack.addWidget(p_codex)

        # 2: ChatGPT (OpenAI API)
        p_api = QGroupBox("ChatGPT (OpenAI API Key)")
        api_form = QFormLayout(p_api)
        key_row = QHBoxLayout()
        self._edit_openai_key = QLineEdit()
        self._edit_openai_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._edit_openai_key.setPlaceholderText("sk-... (or leave empty to use OPENAI_API_KEY env var)")
        self._chk_show_key = QCheckBox("Show")
        self._chk_show_key.toggled.connect(
            lambda checked: self._edit_openai_key.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        key_row.addWidget(self._edit_openai_key, stretch=1)
        key_row.addWidget(self._chk_show_key)

        self._combo_openai_model = QComboBox()
        self._combo_openai_model.setEditable(True)
        self._combo_openai_model.addItems(["gpt-4o-mini", "gpt-5-mini", "gpt-4.1-mini", "gpt-4.1-nano", "gpt-4o"])
        self._edit_openai_base = QLineEdit()
        self._edit_openai_base.setPlaceholderText("https://api.openai.com/v1")
        self._spin_openai_timeout = QSpinBox()
        self._spin_openai_timeout.setRange(5, 180)
        self._spin_openai_timeout.setSuffix(" s")
        api_form.addRow("API Key:", key_row)
        api_form.addRow("Model:", self._combo_openai_model)
        api_form.addRow("Base URL:", self._edit_openai_base)
        api_form.addRow("Timeout:", self._spin_openai_timeout)
        self._provider_stack.addWidget(p_api)

        layout.addWidget(self._provider_stack)

        status_row = QHBoxLayout()
        self._lbl_provider_status = QLabel()
        self._lbl_provider_status.setWordWrap(True)
        self._btn_test_provider = QPushButton("Test Active Provider")
        self._btn_test_provider.clicked.connect(self._test_active_provider)
        status_row.addWidget(self._lbl_provider_status, stretch=1)
        status_row.addWidget(self._btn_test_provider)
        layout.addLayout(status_row)
        layout.addStretch(1)
        return tab

    def _build_translation_ocr_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        tr_group = QGroupBox("Translation")
        tr_form = QFormLayout(tr_group)
        self._combo_src_lang = QComboBox()
        self._combo_src_lang.setEditable(True)
        self._combo_src_lang.addItems(
            ["Auto-detect", "Japanese", "Chinese", "Korean", "Russian", "German", "French", "Spanish", "English", "Lithuanian"]
        )
        self._combo_tgt_lang = QComboBox()
        self._combo_tgt_lang.setEditable(True)
        self._combo_tgt_lang.addItems(
            ["English", "Lithuanian", "German", "French", "Spanish", "Japanese", "Polish", "Ukrainian"]
        )
        self._edit_game_hint = QLineEdit()
        self._edit_game_hint.setPlaceholderText("Optional: e.g. 'JRPG medieval fantasy' or 'Visual novel'")

        self._edit_glossary = QPlainTextEdit()
        self._edit_glossary.setMaximumHeight(92)
        self._edit_glossary.setPlaceholderText(
            "Optional per-game glossary (one term per line):\n"
            "ルフィ = Luffy\n"
            "魔王 = Demon Lord"
        )

        hist_row = QHBoxLayout()
        self._spin_history = QSpinBox()
        self._spin_history.setRange(0, 20)
        self._spin_history.setSuffix(" recent lines")
        btn_clear_hist = QPushButton("Clear Dialogue Context")
        btn_clear_hist.clicked.connect(self._handle_clear_history)
        hist_row.addWidget(self._spin_history)
        hist_row.addWidget(btn_clear_hist)
        hist_row.addStretch(1)

        tr_form.addRow("Source Language:", self._combo_src_lang)
        tr_form.addRow("Target Language:", self._combo_tgt_lang)
        tr_form.addRow("Game Context Hint:", self._edit_game_hint)
        tr_form.addRow("Game Glossary:", self._edit_glossary)
        tr_form.addRow("Context Memory:", hist_row)
        layout.addWidget(tr_group)

        ocr_group = QGroupBox("Tesseract OCR")
        ocr_form = QFormLayout(ocr_group)
        self._combo_ocr_lang = QComboBox()
        self._combo_ocr_lang.setEditable(True)
        self._combo_ocr_lang.addItems(
            ["eng", "jpn", "jpn_vert", "chi_sim", "chi_tra", "kor", "rus", "deu", "fra", "spa", "lit", "eng+jpn"]
        )

        self._combo_ocr_pre = QComboBox()
        for code, desc in (
            ("auto", "Auto (detects dark/light game box)"),
            ("light_on_dark", "Light text on dark box (invert)"),
            ("dark_on_light", "Dark text on light box"),
            ("high_contrast", "High contrast binarize (noisy backgrounds)"),
            ("raw", "Raw (upscale + padding only)"),
        ):
            self._combo_ocr_pre.addItem(desc, code)

        self._spin_ocr_scale = QDoubleSpinBox()
        self._spin_ocr_scale.setRange(1.0, 4.5)
        self._spin_ocr_scale.setSingleStep(0.5)
        self._spin_ocr_scale.setSuffix("×")

        self._combo_ocr_psm = QComboBox()
        for psm, desc in (
            (6, "6 — Uniform block of text (best for dialogue boxes)"),
            (7, "7 — Single text line (best for HUD / banners)"),
            (3, "3 — Fully automatic page segmentation"),
            (11, "11 — Sparse text (scattered labels)"),
        ):
            self._combo_ocr_psm.addItem(desc, psm)

        ocr_form.addRow("Tesseract Language (-l):", self._combo_ocr_lang)
        ocr_form.addRow("Image Preprocessing:", self._combo_ocr_pre)
        ocr_form.addRow("Upscale Factor:", self._spin_ocr_scale)
        ocr_form.addRow("Page Segmentation (--psm):", self._combo_ocr_psm)
        layout.addWidget(ocr_group)
        layout.addStretch(1)
        return tab

    def _build_capture_overlay_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        cap_group = QGroupBox("Wayland Screen Capture & Auto-Watch")
        cap_form = QFormLayout(cap_group)
        self._combo_capture = QComboBox()
        self._combo_capture.addItem("PipeWire ScreenCast Portal (Instant, Recommended)", "pipewire")
        self._combo_capture.addItem("KDE Spectacle (One-shot CLI fallback)", "spectacle")

        pw_btns = QHBoxLayout()
        btn_pick = QPushButton("Connect / Re-pick ScreenCast Source")
        btn_pick.clicked.connect(self._handle_connect_screencast)
        btn_reset_tok = QPushButton("Reset Saved Token")
        btn_reset_tok.clicked.connect(self._handle_reset_token)
        pw_btns.addWidget(btn_pick)
        pw_btns.addWidget(btn_reset_tok)
        pw_btns.addStretch(1)

        watch_row = QHBoxLayout()
        self._spin_watch_interval = QSpinBox()
        self._spin_watch_interval.setRange(300, 5000)
        self._spin_watch_interval.setSingleStep(100)
        self._spin_watch_interval.setSuffix(" ms")
        self._spin_watch_sens = QDoubleSpinBox()
        self._spin_watch_sens.setRange(0.5, 15.0)
        self._spin_watch_sens.setSingleStep(0.5)
        self._spin_watch_sens.setToolTip("Lower = more sensitive to small text changes; higher = ignores background motion.")
        watch_row.addWidget(QLabel("Poll every:"))
        watch_row.addWidget(self._spin_watch_interval)
        watch_row.addWidget(QLabel("Change sensitivity:"))
        watch_row.addWidget(self._spin_watch_sens)
        watch_row.addStretch(1)

        cap_form.addRow("Capture Backend:", self._combo_capture)
        cap_form.addRow("PipeWire Portal:", pw_btns)
        cap_form.addRow("Auto-Watch Mode:", watch_row)
        layout.addWidget(cap_group)

        ov_group = QGroupBox("Translation Overlay")
        ov_form = QFormLayout(ov_group)
        self._combo_ov_pos = QComboBox()
        for code, desc in (
            ("below_zone", "Below Selected Zone"),
            ("above_zone", "Above Selected Zone"),
            ("bottom_center", "Bottom Center of Screen"),
            ("top_center", "Top Center of Screen"),
        ):
            self._combo_ov_pos.addItem(desc, code)

        self._spin_font_size = QSpinBox()
        self._spin_font_size.setRange(10, 40)
        self._spin_font_size.setSuffix(" px")

        op_row = QHBoxLayout()
        self._slider_opacity = QSlider(Qt.Orientation.Horizontal)
        self._slider_opacity.setRange(35, 100)
        self._lbl_opacity_val = QLabel("88%")
        self._slider_opacity.valueChanged.connect(lambda v: self._lbl_opacity_val.setText(f"{v}%"))
        op_row.addWidget(self._slider_opacity, stretch=1)
        op_row.addWidget(self._lbl_opacity_val)

        size_row = QHBoxLayout()
        self._spin_max_width = QSpinBox()
        self._spin_max_width.setRange(300, 1500)
        self._spin_max_width.setSingleStep(40)
        self._spin_max_width.setSuffix(" px")
        self._spin_max_height = QSpinBox()
        self._spin_max_height.setRange(160, 900)
        self._spin_max_height.setSingleStep(40)
        self._spin_max_height.setSuffix(" px")
        size_row.addWidget(QLabel("Max W:"))
        size_row.addWidget(self._spin_max_width)
        size_row.addWidget(QLabel("Max H:"))
        size_row.addWidget(self._spin_max_height)
        size_row.addStretch(1)

        self._chk_auto_fit = QCheckBox("Auto-fit long text (shrink font slightly before scrolling)")
        self._chk_click_through = QCheckBox("Click-through overlay (ignore mouse wheel/clicks on overlay)")
        self._chk_show_ocr = QCheckBox("Show original extracted OCR text in overlay")

        self._spin_auto_hide = QSpinBox()
        self._spin_auto_hide.setRange(0, 120)
        self._spin_auto_hide.setSpecialValueText("Stay visible")
        self._spin_auto_hide.setSuffix(" s")

        ov_form.addRow("Overlay Position:", self._combo_ov_pos)
        ov_form.addRow("Font Size:", self._spin_font_size)
        ov_form.addRow("Background Opacity:", op_row)
        ov_form.addRow("Max Size:", size_row)
        ov_form.addRow(self._chk_auto_fit)
        ov_form.addRow(self._chk_click_through)
        ov_form.addRow(self._chk_show_ocr)
        ov_form.addRow("Auto-Hide After:", self._spin_auto_hide)
        layout.addWidget(ov_group)

        sc_group = QGroupBox("Global Shortcuts")
        sc_layout = QVBoxLayout(sc_group)
        btn_rebind = QPushButton("Change Shortcuts…")
        btn_rebind.setStyleSheet("font-weight: bold;")
        btn_rebind.clicked.connect(self._handle_open_shortcuts)
        sc_hint = QLabel(
            "You can also trigger Penguin Parser from scripts or gamepad macros:\n"
            "  • ./run.sh --ctl read | select | watch | toggle | toggle_ocr"
        )
        sc_hint.setWordWrap(True)
        sc_hint.setStyleSheet("color: gray; font-size: 11px;")
        sc_layout.addWidget(btn_rebind)
        sc_layout.addWidget(sc_hint)
        layout.addWidget(sc_group)
        layout.addStretch(1)
        return tab

    # ------------------------------------------------------------------
    # Config <-> UI Sync
    # ------------------------------------------------------------------

    def _populate_installed_ocr_langs(self) -> None:
        st = check_tesseract(self._cfg.tesseract_binary)
        if st.available and st.languages:
            for code in st.languages:
                if self._combo_ocr_lang.findText(code) < 0:
                    self._combo_ocr_lang.addItem(code)

    def _load_config_into_ui(self) -> None:
        cfg = self._cfg
        self._loading_ui = True
        try:
            idx = self._combo_provider.findData(cfg.provider)
            self._combo_provider.setCurrentIndex(max(0, idx))

            self._edit_agy_bin.setText(cfg.agy_binary)
            self._combo_agy_model.setCurrentText(cfg.agy_model)
            eff_idx = self._combo_agy_effort.findText(cfg.agy_effort)
            self._combo_agy_effort.setCurrentIndex(max(0, eff_idx))
            self._spin_agy_timeout.setValue(cfg.agy_timeout_sec)

            self._edit_codex_bin.setText(cfg.codex_binary)
            self._combo_codex_model.setCurrentText(cfg.codex_model)
            self._spin_codex_timeout.setValue(cfg.codex_timeout_sec)

            self._edit_openai_key.setText(cfg.openai_api_key)
            self._combo_openai_model.setCurrentText(cfg.openai_model)
            self._edit_openai_base.setText(cfg.openai_base_url)
            self._spin_openai_timeout.setValue(cfg.openai_timeout_sec)

            self._combo_src_lang.setCurrentText(cfg.source_language)
            self._combo_tgt_lang.setCurrentText(cfg.target_language)
            self._edit_game_hint.setText(cfg.game_context_hint)
            self._edit_glossary.setPlainText(cfg.glossary)
            self._spin_history.setValue(cfg.context_history_size)

            self._combo_ocr_lang.setCurrentText(cfg.ocr_lang)
            pre_idx = self._combo_ocr_pre.findData(cfg.ocr_preprocess)
            self._combo_ocr_pre.setCurrentIndex(max(0, pre_idx))
            self._spin_ocr_scale.setValue(cfg.ocr_scale)
            psm_idx = self._combo_ocr_psm.findData(cfg.ocr_psm)
            self._combo_ocr_psm.setCurrentIndex(max(0, psm_idx))

            cap_idx = self._combo_capture.findData(cfg.capture_backend)
            self._combo_capture.setCurrentIndex(max(0, cap_idx))
            self._spin_watch_interval.setValue(cfg.auto_watch_interval_ms)
            self._spin_watch_sens.setValue(cfg.auto_watch_sensitivity)

            pos_idx = self._combo_ov_pos.findData(cfg.overlay_position)
            self._combo_ov_pos.setCurrentIndex(max(0, pos_idx))
            self._spin_font_size.setValue(cfg.overlay_font_size)
            self._slider_opacity.setValue(int(round(cfg.overlay_opacity * 100)))
            self._spin_max_width.setValue(cfg.overlay_max_width)
            self._spin_max_height.setValue(cfg.overlay_max_height)
            self._chk_auto_fit.setChecked(cfg.overlay_auto_fit_font)
            self._chk_click_through.setChecked(cfg.overlay_click_through)
            self._chk_show_ocr.setChecked(cfg.overlay_show_ocr_text)
            self._spin_auto_hide.setValue(cfg.overlay_auto_hide_sec)
        finally:
            self._loading_ui = False

        self._on_provider_changed()

    def build_preview_config(self) -> AppConfig:
        """Return a copy of config with current dialog values (without mutating self._cfg)."""
        cfg = AppConfig.from_dict(self._cfg.to_dict())
        if self._loading_ui:
            return cfg
        self._write_ui_to_config(cfg)
        return cfg

    def _write_ui_to_config(self, cfg: AppConfig) -> None:
        cfg.provider = str(self._combo_provider.currentData())

        cfg.agy_binary = self._edit_agy_bin.text().strip()
        cfg.agy_model = self._combo_agy_model.currentText().strip()
        cfg.agy_effort = self._combo_agy_effort.currentText().strip()
        cfg.agy_timeout_sec = self._spin_agy_timeout.value()

        cfg.codex_binary = self._edit_codex_bin.text().strip()
        cfg.codex_model = self._combo_codex_model.currentText().strip()
        cfg.codex_timeout_sec = self._spin_codex_timeout.value()

        cfg.openai_api_key = self._edit_openai_key.text().strip()
        cfg.openai_model = self._combo_openai_model.currentText().strip() or "gpt-4o-mini"
        cfg.openai_base_url = self._edit_openai_base.text().strip() or "https://api.openai.com/v1"
        cfg.openai_timeout_sec = self._spin_openai_timeout.value()

        cfg.source_language = self._combo_src_lang.currentText().strip() or "Auto-detect"
        cfg.target_language = self._combo_tgt_lang.currentText().strip() or "English"
        cfg.game_context_hint = self._edit_game_hint.text().strip()
        cfg.glossary = self._edit_glossary.toPlainText().strip()
        cfg.context_history_size = self._spin_history.value()

        cfg.ocr_lang = self._combo_ocr_lang.currentText().strip() or "eng"
        cfg.ocr_preprocess = str(self._combo_ocr_pre.currentData())
        cfg.ocr_scale = float(self._spin_ocr_scale.value())
        cfg.ocr_psm = int(self._combo_ocr_psm.currentData())

        cfg.capture_backend = str(self._combo_capture.currentData())
        cfg.auto_watch_interval_ms = self._spin_watch_interval.value()
        cfg.auto_watch_sensitivity = float(self._spin_watch_sens.value())

        cfg.overlay_position = str(self._combo_ov_pos.currentData())
        cfg.overlay_font_size = self._spin_font_size.value()
        cfg.overlay_opacity = self._slider_opacity.value() / 100.0
        cfg.overlay_max_width = self._spin_max_width.value()
        cfg.overlay_max_height = self._spin_max_height.value()
        cfg.overlay_auto_fit_font = self._chk_auto_fit.isChecked()
        cfg.overlay_click_through = self._chk_click_through.isChecked()
        cfg.overlay_show_ocr_text = self._chk_show_ocr.isChecked()
        cfg.overlay_auto_hide_sec = self._spin_auto_hide.value()
        cfg.sync_active_profile()

    def apply_to_config(self) -> AppConfig:
        """Commit dialog edits into the live AppConfig object."""
        self._write_ui_to_config(self._cfg)
        return self._cfg

    def _apply_only(self) -> None:
        self.apply_to_config()
        self.settings_applied.emit()
        self._lbl_notice.setText(f"Applied settings for profile '{self._cfg.active_profile}'.")

    def _save_and_close(self) -> None:
        self.apply_to_config()
        self.settings_applied.emit()
        self.accept()

    # ------------------------------------------------------------------
    # Provider Status, Browser Login & Self-Test
    # ------------------------------------------------------------------

    def _on_provider_changed(self) -> None:
        if self._loading_ui:
            return
        pid = str(self._combo_provider.currentData())
        index_map = {
            PROVIDER_ANTIGRAVITY_SUB: 0,
            PROVIDER_CHATGPT_SUB: 1,
            PROVIDER_CHATGPT_API: 2,
        }
        self._provider_stack.setCurrentIndex(index_map.get(pid, 0))
        self._update_provider_status_label()

    def _update_provider_status_label(self) -> None:
        cfg_snap = self.build_preview_config()
        pid = cfg_snap.provider
        if pid == PROVIDER_CHATGPT_API:
            try:
                st = create_provider(cfg_snap).check_status()
                self._on_provider_status_ready(pid, st.ready, st.summary, st.hint)
            except Exception as exc:
                self._lbl_provider_status.setText(f"<b style='color:#e74c3c;'>{exc}</b>")
            return

        self._lbl_provider_status.setText("<span style='color:gray;'>Checking subscription sign-in status…</span>")

        def worker() -> None:
            try:
                st = create_provider(cfg_snap).check_status()
                self._signals.provider_status_ready.emit(pid, st.ready, st.summary, st.hint)
            except Exception as exc:
                self._signals.provider_status_ready.emit(pid, False, str(exc), "")

        threading.Thread(target=worker, name="kot-auth-status", daemon=True).start()

    def _on_provider_status_ready(self, provider_id: str, ready: bool, summary: str, hint: str) -> None:
        if str(self._combo_provider.currentData()) != provider_id:
            return
        color = "#2ecc71" if ready else "#e67e22"
        text = f"<b style='color:{color};'>{summary}</b>"
        if hint:
            text += f"<br><span style='color:gray;font-size:11px;'>{hint}</span>"
        self._lbl_provider_status.setText(text)
        if provider_id == PROVIDER_ANTIGRAVITY_SUB:
            self._btn_agy_logout.setEnabled(ready)
        elif provider_id == PROVIDER_CHATGPT_SUB:
            self._btn_codex_logout.setEnabled(ready)

    def _start_web_login(self, provider_id: str) -> None:
        cfg_snap = self.build_preview_config()

        if provider_id == PROVIDER_CHATGPT_SUB and not resolve_codex_binary(cfg_snap):
            install_info = build_codex_local_install_command()
            if install_info is None:
                QMessageBox.warning(
                    self,
                    "Node.js / npm Required",
                    "To sign in with ChatGPT in the browser, Node.js (`npm`) is needed to install "
                    "OpenAI's official Codex helper (`@openai/codex`).",
                )
                return

            reply = QMessageBox.question(
                self,
                "Install ChatGPT Web-Login Helper",
                "ChatGPT browser sign-in uses OpenAI's official Codex helper (`@openai/codex`).\n\n"
                "Install it locally for your user now (no sudo required) and open ChatGPT sign-in in your browser?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

            install_cmd, install_prefix = install_info
            install_dlg = WebLoginDialog(
                title="Installing ChatGPT Web-Login Helper",
                description=(
                    f"Downloading OpenAI's official `@openai/codex` helper into:\n{install_prefix}\n\n"
                    "Browser sign-in will open automatically once installation completes."
                ),
                command=install_cmd,
                env=os.environ.copy(),
                success_text="Installed successfully! Opening ChatGPT sign-in…",
                parent=self,
            )
            install_dlg._lbl_state.setText("Installing `@openai/codex`…")
            install_dlg.start()
            if install_dlg.exec() != WebLoginDialog.DialogCode.Accepted:
                self._update_provider_status_label()
                return

        try:
            cmd, env = build_web_login_command(provider_id, cfg_snap)
        except Exception as exc:
            QMessageBox.warning(self, "Cannot Start Web Sign-in", str(exc))
            return

        if provider_id == PROVIDER_ANTIGRAVITY_SUB:
            title = "Sign in to Antigravity (Web Browser)"
            desc = (
                "Your default web browser will open Google sign-in for your Antigravity subscription.\n"
                "Finish signing in on the web page — this window will close automatically."
            )
        else:
            title = "Sign in to ChatGPT (Web Browser)"
            desc = (
                "Your default web browser will open ChatGPT sign-in (auth.openai.com).\n"
                "Finish signing in on the web page — this window will close automatically."
            )

        dlg = WebLoginDialog(title=title, description=desc, command=cmd, env=env, parent=self)
        dlg.start()
        dlg.exec()
        self._update_provider_status_label()

    def _sign_out_subscription(self, provider_id: str) -> None:
        cfg_snap = self.build_preview_config()
        self._lbl_provider_status.setText("<span style='color:gray;'>Signing out…</span>")

        def worker() -> None:
            ok, msg = logout_subscription(provider_id, cfg_snap)
            self._signals.logout_done.emit(provider_id, ok, msg)

        threading.Thread(target=worker, name="kot-logout", daemon=True).start()

    def _on_logout_done(self, provider_id: str, ok: bool, msg: str) -> None:
        if ok:
            self._lbl_notice.setText(f"Signed out ({PROVIDER_LABELS.get(provider_id, provider_id)}).")
        else:
            QMessageBox.warning(self, "Sign Out Notice", msg)
        self._update_provider_status_label()

    def _test_active_provider(self) -> None:
        cfg_snap = self.build_preview_config()
        self._btn_test_provider.setEnabled(False)
        self._btn_test_provider.setText("Testing…")

        def worker() -> None:
            try:
                prov = create_provider(cfg_snap)
                res = prov.translate(
                    "Press START to begin your adventure.",
                    source_language="English",
                    target_language=cfg_snap.target_language,
                    game_context_hint=cfg_snap.game_context_hint,
                    glossary=cfg_snap.glossary,
                )
                msg = (
                    f"Success ({res.elapsed_ms} ms, {res.model})!\n\n"
                    f"Sample input: Press START to begin your adventure.\n"
                    f"Translation ({cfg_snap.target_language}): {res.translated_text}"
                )
                self._signals.test_provider_done.emit(True, msg)
            except Exception as exc:
                self._signals.test_provider_done.emit(False, str(exc))

        threading.Thread(target=worker, name="kot-test-provider", daemon=True).start()

    def _on_test_provider_done(self, ok: bool, msg: str) -> None:
        self._btn_test_provider.setEnabled(True)
        self._btn_test_provider.setText("Test Active Provider")
        self._update_provider_status_label()
        if ok:
            QMessageBox.information(self, "Provider Test Succeeded", msg)
        else:
            QMessageBox.warning(self, "Provider Test Failed", msg)

    # ------------------------------------------------------------------
    # Delegated Actions
    # ------------------------------------------------------------------

    def _handle_connect_screencast(self) -> None:
        if self._on_connect_screencast:
            self._on_connect_screencast()

    def _handle_reset_token(self) -> None:
        if self._on_reset_screencast_token:
            self._on_reset_screencast_token()
            self._lbl_notice.setText("Saved ScreenCast token cleared.")

    def _handle_clear_history(self) -> None:
        if self._on_clear_history:
            self._on_clear_history()
            self._lbl_notice.setText("Cleared dialogue context memory.")

    def _handle_open_shortcuts(self) -> None:
        if self._on_open_shortcuts:
            self._on_open_shortcuts()
