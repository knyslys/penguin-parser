"""Penguin Parser — Compact Main Control Window, System Tray, and Capture -> OCR -> LLM -> Overlay coordinator."""

from __future__ import annotations

import logging
import threading
from collections import deque

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent, QColor, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .. import APP_ID, APP_NAME, __version__
from ..capture import CaptureError, DesktopBounds, PipeWireFrameGrabber, capture_via_spectacle, crop_zone_from_image
from ..config import AppConfig, CaptureZone, CONFIG_PATH, GameProfile, save_config
from ..ipc import IpcServer
from ..ocr import OcrError, check_tesseract, run_ocr
from ..portals import PortalError, PortalManager
from ..providers import (
    PROVIDER_LABELS,
    ProviderError,
    TranslationResult,
    create_provider,
    parse_glossary_lines,
)
from ..watcher import ZoneChangeDetector
from .overlay_window import TranslationOverlayWindow
from .region_selector import RegionSelectorOverlay
from .settings_dialog import SettingsDialog
from .shortcuts_dialog import (
    SHORTCUT_SPECS,
    ShortcutsDialog,
    normalize_qt_shortcut,
    qt_shortcut_to_keycode,
    qt_shortcut_to_xdg,
)

log = logging.getLogger(__name__)


def _load_app_icon() -> QIcon:
    """Load penguin_parser_icon for the window and KDE system tray."""
    from pathlib import Path

    pkg_dir = Path(__file__).resolve().parents[1]
    repo_root = pkg_dir.parents[1]
    candidates = [
        pkg_dir / "assets" / "icons" / "256x256" / f"{APP_ID}.png",
        pkg_dir / "assets" / "icons" / "128x128" / f"{APP_ID}.png",
        pkg_dir / "assets" / "icons" / "48x48" / f"{APP_ID}.png",
        repo_root / "penguin_parser_icon",
    ]
    for path in candidates:
        if path.is_file():
            icon = QIcon(str(path))
            if not icon.isNull():
                return icon

    themed = QIcon.fromTheme(APP_ID)
    if not themed.isNull():
        return themed

    # Fallback programmatic badge if no icon asset is present
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#3daee9"))
    p.drawRoundedRect(6, 6, 52, 52, 11, 11)
    p.end()
    return QIcon(pix)


class _AppSignals(QObject):
    """Thread-safe signal bridge from background workers, portals, and IPC to Qt GUI thread."""

    action_requested = Signal(str)  # "read" | "select" | "toggle" | "toggle_ocr" | "watch" | "show" | "quit"
    pipeline_status = Signal(str)
    pipeline_ocr_ready = Signal(str)
    pipeline_stream_chunk = Signal(str, str, str)  # partial_text, ocr_text, provider_label
    pipeline_done = Signal(str, object)  # ocr_text, TranslationResult
    pipeline_error = Signal(str)
    watch_text_detected = Signal(str)
    screencast_connected = Signal(str, int, int)  # restore_token, width, height
    screencast_failed = Signal(str)
    shortcuts_bound = Signal(object)  # dict[str, str]
    shortcuts_failed = Signal(str)


class MainWindow(QMainWindow):
    """Compact Penguin Parser control window with dedicated Settings & Shortcuts dialogs."""

    def __init__(self, cfg: AppConfig, *, start_minimized: bool = False) -> None:
        super().__init__()
        self._cfg = cfg
        self._loading_ui = False
        self._quitting = False
        self._busy_translating = False
        self._watch_enabled = False
        self._watch_polling = False
        self._overlay_was_visible_before_select = False
        self._selector: RegionSelectorOverlay | None = None
        self._history: deque[tuple[str, str]] = deque(maxlen=max(1, cfg.context_history_size or 5))
        self._bound_shortcuts: dict[str, str] = {}
        self._watcher = ZoneChangeDetector(sensitivity=cfg.auto_watch_sensitivity)

        self._signals = _AppSignals(self)
        self._signals.action_requested.connect(self._handle_action)
        self._signals.pipeline_status.connect(self._on_pipeline_status)
        self._signals.pipeline_ocr_ready.connect(self._on_pipeline_ocr_ready)
        self._signals.pipeline_stream_chunk.connect(self._on_pipeline_stream_chunk)
        self._signals.pipeline_done.connect(self._on_pipeline_done)
        self._signals.pipeline_error.connect(self._on_pipeline_error)
        self._signals.watch_text_detected.connect(self._on_watch_text_detected)
        self._signals.screencast_connected.connect(self._on_screencast_connected)
        self._signals.screencast_failed.connect(self._on_screencast_failed)
        self._signals.shortcuts_bound.connect(self._on_shortcuts_bound)
        self._signals.shortcuts_failed.connect(self._on_shortcuts_failed)

        self._watch_timer = QTimer(self)
        self._watch_timer.timeout.connect(self._on_watch_tick)

        self._grabber = PipeWireFrameGrabber()
        self._portals = PortalManager(
            on_shortcut_activated=self._on_portal_shortcut,
            on_shortcuts_changed=self._on_portal_shortcuts_changed,
        )
        self._ipc = IpcServer(handler=self._on_ipc_command)
        self._overlay = TranslationOverlayWindow(self._cfg)

        self.setWindowTitle(f"{APP_NAME} v{__version__}")
        self.setWindowIcon(_load_app_icon())
        self.resize(720, 440)

        self._build_ui()
        self._build_tray()
        self._refresh_profile_selector()
        self._sync_ocr_toggle_controls(self._cfg.overlay_show_ocr_text)
        self._refresh_status_indicators()

        QTimer.singleShot(150, self._start_services)

        if not start_minimized:
            self.show()

    # ------------------------------------------------------------------
    # Compact Main Window UI
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        # Top Bar: Game Profile Selector + Dedicated Settings Button
        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)

        lbl_prof = QLabel("Game Profile:")
        lbl_prof.setStyleSheet("font-weight: bold;")
        self._combo_profile = QComboBox()
        self._combo_profile.setMinimumWidth(180)
        self._combo_profile.currentTextChanged.connect(self._on_profile_selected)

        btn_prof_new = QPushButton("New…")
        btn_prof_new.clicked.connect(self._create_profile)
        btn_prof_dup = QPushButton("Duplicate")
        btn_prof_dup.clicked.connect(self._duplicate_profile)
        self._btn_prof_del = QPushButton("Delete")
        self._btn_prof_del.clicked.connect(self._delete_profile)

        self._btn_settings = QPushButton("⚙ Settings…")
        self._btn_settings.setMinimumHeight(32)
        self._btn_settings.setStyleSheet("font-weight: bold; padding: 0 14px;")
        self._btn_settings.setToolTip("Configure LLM Providers, Translation & OCR, Capture, Overlay & Shortcuts")
        self._btn_settings.clicked.connect(self.open_settings_dialog)

        top_bar.addWidget(lbl_prof)
        top_bar.addWidget(self._combo_profile, stretch=1)
        top_bar.addWidget(btn_prof_new)
        top_bar.addWidget(btn_prof_dup)
        top_bar.addWidget(self._btn_prof_del)
        top_bar.addSpacing(8)
        top_bar.addWidget(self._btn_settings)
        root.addLayout(top_bar)

        # Quick Action Bar
        action_bar = QHBoxLayout()
        action_bar.setSpacing(8)

        self._btn_select = QPushButton("Select Reading Zone")
        self._btn_select.setMinimumHeight(36)
        self._btn_select.clicked.connect(self.start_zone_selection)

        self._btn_read = QPushButton("Read Selected Zone")
        self._btn_read.setMinimumHeight(36)
        self._btn_read.setStyleSheet("font-weight: bold;")
        self._btn_read.clicked.connect(self.trigger_read_zone)

        self._btn_watch = QPushButton("Auto-Watch: OFF")
        self._btn_watch.setMinimumHeight(36)
        self._btn_watch.setCheckable(True)
        self._btn_watch.clicked.connect(self.toggle_auto_watch)

        self._btn_toggle = QPushButton("Toggle Overlay")
        self._btn_toggle.setMinimumHeight(36)
        self._btn_toggle.clicked.connect(self.toggle_overlay)

        self._btn_toggle_ocr = QPushButton("OCR Text: ON")
        self._btn_toggle_ocr.setMinimumHeight(36)
        self._btn_toggle_ocr.setCheckable(True)
        self._btn_toggle_ocr.setToolTip("Show or hide original extracted OCR text in the overlay")
        self._btn_toggle_ocr.clicked.connect(lambda checked: self.set_show_ocr_text(checked))

        self._btn_connect_pw = QPushButton("Connect Capture")
        self._btn_connect_pw.setMinimumHeight(36)
        self._btn_connect_pw.clicked.connect(lambda: self.connect_screencast(force_picker=True))

        action_bar.addWidget(self._btn_select)
        action_bar.addWidget(self._btn_read)
        action_bar.addWidget(self._btn_watch)
        action_bar.addWidget(self._btn_toggle)
        action_bar.addWidget(self._btn_toggle_ocr)
        action_bar.addWidget(self._btn_connect_pw)
        root.addLayout(action_bar)

        # Live Status Summary Card
        status_group = QGroupBox("Status")
        status_form = QFormLayout(status_group)
        status_form.setContentsMargins(10, 8, 10, 8)
        status_form.setSpacing(5)

        self._lbl_active_cfg = QLabel()
        self._lbl_active_cfg.setWordWrap(True)
        self._lbl_zone = QLabel()
        self._lbl_capture = QLabel()
        self._lbl_ocr = QLabel()
        self._lbl_ocr.setWordWrap(True)
        self._lbl_shortcuts = QLabel()
        self._lbl_shortcuts.setWordWrap(True)

        shortcuts_row = QHBoxLayout()
        shortcuts_row.setContentsMargins(0, 0, 0, 0)
        shortcuts_row.addWidget(self._lbl_shortcuts, stretch=1)
        btn_edit_shortcuts = QPushButton("Edit Shortcuts…")
        btn_edit_shortcuts.clicked.connect(self.open_shortcuts_dialog)
        shortcuts_row.addWidget(btn_edit_shortcuts)

        status_form.addRow("Provider & Lang:", self._lbl_active_cfg)
        status_form.addRow("Reading Zone:", self._lbl_zone)
        status_form.addRow("Screen Capture:", self._lbl_capture)
        status_form.addRow("Tesseract OCR:", self._lbl_ocr)
        status_form.addRow("Global Shortcuts:", shortcuts_row)
        root.addWidget(status_group)

        # Last Translation Box
        out_group = QGroupBox("Last Translation")
        out_layout = QVBoxLayout(out_group)
        out_layout.setContentsMargins(8, 6, 8, 8)
        self._log_output = QPlainTextEdit()
        self._log_output.setReadOnly(True)
        self._log_output.setPlaceholderText(
            "Select a reading zone to translate immediately, or press your Read Zone hotkey while playing."
        )
        out_layout.addWidget(self._log_output)
        root.addWidget(out_group, stretch=1)

        # Footer
        footer = QHBoxLayout()
        self._lbl_save_status = QLabel(f"Config: {CONFIG_PATH}")
        self._lbl_save_status.setStyleSheet("color: gray; font-size: 11px;")
        btn_quit = QPushButton("Quit App")
        btn_quit.clicked.connect(self.quit_application)
        footer.addWidget(self._lbl_save_status, stretch=1)
        footer.addWidget(btn_quit)
        root.addLayout(footer)

    def _build_tray(self) -> None:
        self._tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(_load_app_icon(), self)
        tray.setToolTip(APP_NAME)
        menu = QMenu()

        act_read = QAction("Read Selected Zone", self)
        act_read.triggered.connect(self.trigger_read_zone)
        act_select = QAction("Select Reading Zone", self)
        act_select.triggered.connect(self.start_zone_selection)
        self._act_tray_watch = QAction("Auto-Watch: OFF", self)
        self._act_tray_watch.triggered.connect(self.toggle_auto_watch)
        act_toggle = QAction("Toggle Translation Overlay", self)
        act_toggle.triggered.connect(self.toggle_overlay)
        self._act_tray_ocr = QAction("Show Original OCR Text", self)
        self._act_tray_ocr.setCheckable(True)
        self._act_tray_ocr.setChecked(self._cfg.overlay_show_ocr_text)
        self._act_tray_ocr.triggered.connect(lambda checked: self.set_show_ocr_text(checked))

        act_settings = QAction("Settings…", self)
        act_settings.triggered.connect(self.open_settings_dialog)
        act_shortcuts = QAction("Change Global Shortcuts…", self)
        act_shortcuts.triggered.connect(self.open_shortcuts_dialog)
        act_show = QAction(f"Open {APP_NAME}", self)
        act_show.triggered.connect(self._bring_to_front)
        act_quit = QAction("Quit", self)
        act_quit.triggered.connect(self.quit_application)

        menu.addAction(act_read)
        menu.addAction(act_select)
        menu.addAction(self._act_tray_watch)
        menu.addAction(act_toggle)
        menu.addAction(self._act_tray_ocr)
        menu.addSeparator()
        menu.addAction(act_settings)
        menu.addAction(act_shortcuts)
        menu.addAction(act_show)
        menu.addAction(act_quit)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray = tray

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._bring_to_front()

    def _bring_to_front(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------------------------
    # Dedicated Settings & Shortcuts Windows
    # ------------------------------------------------------------------

    def open_settings_dialog(self) -> None:
        """Open Penguin Parser's dedicated Settings window."""
        dlg = SettingsDialog(
            self._cfg,
            on_connect_screencast=lambda: self.connect_screencast(force_picker=True),
            on_reset_screencast_token=self._reset_screencast_token,
            on_clear_history=self._clear_history,
            on_open_shortcuts=self.open_shortcuts_dialog,
            parent=self,
        )
        dlg.settings_applied.connect(self._on_settings_applied)
        dlg.exec()

    def _on_settings_applied(self) -> None:
        cfg = self._cfg
        old_items = list(self._history)
        self._history = deque(old_items[-max(1, cfg.context_history_size) :], maxlen=max(1, cfg.context_history_size))
        self._watcher.sensitivity = cfg.auto_watch_sensitivity
        if self._watch_enabled:
            self._watch_timer.setInterval(max(300, int(cfg.auto_watch_interval_ms)))
        save_config(cfg)
        self._overlay.apply_config(cfg)
        self._sync_ocr_toggle_controls(cfg.overlay_show_ocr_text)
        self._refresh_status_indicators()
        self._lbl_save_status.setText(f"Saved settings for profile '{cfg.active_profile}'.")

    def open_shortcuts_dialog(self) -> None:
        """Open Penguin Parser's dedicated Shortcuts window and apply changes immediately."""
        current = {
            spec.shortcut_id: normalize_qt_shortcut(getattr(self._cfg, spec.config_attr, spec.default_qt))
            for spec in SHORTCUT_SPECS
        }
        dlg = ShortcutsDialog(current, parent=self)
        if dlg.exec() != ShortcutsDialog.DialogCode.Accepted:
            return

        chosen = dlg.selected_shortcuts()
        for spec in SHORTCUT_SPECS:
            setattr(self._cfg, spec.config_attr, chosen.get(spec.shortcut_id, ""))
        save_config(self._cfg)
        self._register_shortcuts(force_dialog=False)
        self._lbl_save_status.setText("Global shortcuts updated and applied.")

    # ------------------------------------------------------------------
    # Per-Game Profile Management
    # ------------------------------------------------------------------

    def _refresh_profile_selector(self) -> None:
        self._loading_ui = True
        try:
            self._combo_profile.clear()
            for pname in sorted(self._cfg.profiles.keys(), key=lambda s: (s != "Default", s.lower())):
                self._combo_profile.addItem(pname)
            p_idx = self._combo_profile.findText(self._cfg.active_profile)
            self._combo_profile.setCurrentIndex(max(0, p_idx))
            self._btn_prof_del.setEnabled(len(self._cfg.profiles) > 1)
        finally:
            self._loading_ui = False

    def _on_profile_selected(self, profile_name: str) -> None:
        if self._loading_ui or not profile_name or profile_name == self._cfg.active_profile:
            return
        self._cfg.sync_active_profile()
        if self._cfg.apply_profile(profile_name):
            self._history.clear()
            self._watcher.reset()
            save_config(self._cfg)
            self._refresh_profile_selector()
            self._refresh_status_indicators()
            self._lbl_save_status.setText(f"Switched to game profile '{profile_name}'.")

    def _create_profile(self) -> None:
        name, ok = QInputDialog.getText(self, "New Game Profile", "Profile name (e.g. Persona 5, Elden Ring):")
        name = name.strip()
        if not ok or not name:
            return
        if name in self._cfg.profiles:
            QMessageBox.information(self, "Profile Exists", f"A profile named '{name}' already exists.")
            return
        self._cfg.sync_active_profile()
        self._cfg.profiles[name] = GameProfile(
            name=name,
            source_language=self._cfg.source_language,
            target_language=self._cfg.target_language,
            ocr_lang=self._cfg.ocr_lang,
            ocr_preprocess=self._cfg.ocr_preprocess,
            ocr_scale=self._cfg.ocr_scale,
            ocr_psm=self._cfg.ocr_psm,
        )
        self._cfg.apply_profile(name)
        self._history.clear()
        self._watcher.reset()
        save_config(self._cfg)
        self._refresh_profile_selector()
        self._refresh_status_indicators()
        self._lbl_save_status.setText(f"Created game profile '{name}'.")

    def _duplicate_profile(self) -> None:
        base = self._cfg.active_profile
        name, ok = QInputDialog.getText(
            self,
            "Duplicate Game Profile",
            f"New profile name (copying '{base}'):",
            text=f"{base} Copy",
        )
        name = name.strip()
        if not ok or not name:
            return
        if name in self._cfg.profiles:
            QMessageBox.information(self, "Profile Exists", f"A profile named '{name}' already exists.")
            return
        self._cfg.sync_active_profile()
        self._cfg.profiles[name] = self._cfg.export_current_as_profile(name)
        self._cfg.apply_profile(name)
        self._history.clear()
        self._watcher.reset()
        save_config(self._cfg)
        self._refresh_profile_selector()
        self._refresh_status_indicators()
        self._lbl_save_status.setText(f"Duplicated profile to '{name}'.")

    def _delete_profile(self) -> None:
        if len(self._cfg.profiles) <= 1:
            return
        name = self._cfg.active_profile
        reply = QMessageBox.question(
            self,
            "Delete Game Profile",
            f"Delete profile '{name}' and its saved reading zone & glossary?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._cfg.profiles.pop(name, None)
        next_name = "Default" if "Default" in self._cfg.profiles else next(iter(self._cfg.profiles))
        self._cfg.apply_profile(next_name)
        self._history.clear()
        self._watcher.reset()
        save_config(self._cfg)
        self._refresh_profile_selector()
        self._refresh_status_indicators()
        self._lbl_save_status.setText(f"Deleted profile '{name}'. Active: '{next_name}'.")

    # ------------------------------------------------------------------
    # Status Indicators
    # ------------------------------------------------------------------

    def _refresh_status_indicators(self) -> None:
        cfg = self._cfg
        prov_label = PROVIDER_LABELS.get(cfg.provider, cfg.provider)
        glossary_count = len(parse_glossary_lines(cfg.glossary))
        glossary_tag = f"  •  Glossary: {glossary_count} terms" if glossary_count else ""
        self._lbl_active_cfg.setText(
            f"<b>{prov_label}</b>  •  {cfg.source_language} → {cfg.target_language}  •  OCR: <code>{cfg.ocr_lang}</code>{glossary_tag}"
        )

        z = cfg.zone
        if z and z.is_valid():
            scr_tag = f" on {z.screen_name}" if z.screen_name else ""
            self._lbl_zone.setText(f"({z.x}, {z.y})  {z.width} × {z.height} px{scr_tag}")
        else:
            self._lbl_zone.setText("<span style='color:#e67e22;'>Not set — click 'Select Reading Zone'</span>")

        if self._grabber.is_running:
            fw, fh = self._grabber.frame_size
            dim = f" ({fw}×{fh})" if fw > 0 else ""
            self._lbl_capture.setText(f"<b style='color:#2ecc71;'>PipeWire ScreenCast Connected{dim}</b>")
        elif cfg.capture_backend == "spectacle":
            self._lbl_capture.setText("KDE Spectacle one-shot mode")
        else:
            self._lbl_capture.setText(
                "<span style='color:#e67e22;'>PipeWire not connected yet (click 'Connect Capture' once, or Spectacle fallback will be used)</span>"
            )

        ocr_st = check_tesseract(cfg.tesseract_binary)
        if ocr_st.available:
            langs_preview = ", ".join((ocr_st.languages or [])[:8])
            if ocr_st.languages and len(ocr_st.languages) > 8:
                langs_preview += f" (+{len(ocr_st.languages) - 8} more)"
            self._lbl_ocr.setText(f"<b style='color:#2ecc71;'>{ocr_st.message}</b> — langs: {langs_preview or 'default'}")
        else:
            self._lbl_ocr.setText(f"<span style='color:#e74c3c;'>{ocr_st.message.replace(chr(10), '<br>')}</span>")

        if self._bound_shortcuts:
            short_names = {
                "read_zone": "Read",
                "select_zone": "Select",
                "toggle_watch": "Watch",
                "toggle_overlay": "Overlay",
                "toggle_ocr": "OCR",
            }
            parts = [f"{short_names.get(k, k)}: <b>{v or 'unbound'}</b>" for k, v in self._bound_shortcuts.items()]
            self._lbl_shortcuts.setText("  |  ".join(parts))
        else:
            self._lbl_shortcuts.setText(
                f"Read: <b>{normalize_qt_shortcut(cfg.shortcut_read_zone) or 'unbound'}</b>  |  "
                f"Select: <b>{normalize_qt_shortcut(cfg.shortcut_select_zone) or 'unbound'}</b>  |  "
                f"Watch: <b>{normalize_qt_shortcut(cfg.shortcut_toggle_watch) or 'unbound'}</b>"
            )

    # ------------------------------------------------------------------
    # Background Services (Portals + KGlobalAccel + IPC)
    # ------------------------------------------------------------------

    def _start_services(self) -> None:
        try:
            self._ipc.start()
        except Exception as exc:
            log.warning("Failed to start IPC socket: %s", exc)

        self._portals.start()
        self._register_shortcuts(force_dialog=False)

        if self._cfg.capture_backend == "pipewire" and self._cfg.screencast_restore_token:
            self.connect_screencast(force_picker=False)

    def _on_portal_shortcut(self, shortcut_id: str) -> None:
        mapping = {
            "read_zone": "read",
            "select_zone": "select",
            "toggle_overlay": "toggle",
            "toggle_watch": "watch",
            "toggle_ocr": "toggle_ocr",
        }
        action = mapping.get(shortcut_id)
        if action:
            self._signals.action_requested.emit(action)

    def _on_portal_shortcuts_changed(self, updated: dict[str, str]) -> None:
        self._signals.shortcuts_bound.emit(updated)

    def _on_ipc_command(self, cmd: str) -> str:
        c = cmd.strip().lower()
        if c in ("read", "select", "toggle", "toggle_ocr", "watch", "show", "quit", "scroll_up", "scroll_down"):
            self._signals.action_requested.emit(c)
            return f"OK {c}"
        if c == "status":
            zone_ok = bool(self._cfg.zone and self._cfg.zone.is_valid())
            return (
                f"OK profile={self._cfg.active_profile} provider={self._cfg.provider} "
                f"pipewire={self._grabber.is_running} watch={self._watch_enabled} "
                f"show_ocr={self._cfg.overlay_show_ocr_text} zone={zone_ok}"
            )
        return f"ERR unknown command: {cmd}"

    def _handle_action(self, action: str) -> None:
        if action == "read":
            self.trigger_read_zone()
        elif action == "select":
            self.start_zone_selection()
        elif action == "toggle":
            self.toggle_overlay()
        elif action == "toggle_ocr":
            self.toggle_show_ocr_text()
        elif action == "watch":
            self.toggle_auto_watch()
        elif action == "scroll_up":
            self._overlay.scroll_by(-100)
        elif action == "scroll_down":
            self._overlay.scroll_by(100)
        elif action == "show":
            self._bring_to_front()
        elif action == "quit":
            self.quit_application()

    def _register_shortcuts(self, *, force_dialog: bool) -> None:
        kde_payload: list[tuple[str, str, str, int | None]] = []
        xdg_payload: list[tuple[str, str, str]] = []
        for spec in SHORTCUT_SPECS:
            raw = getattr(self._cfg, spec.config_attr, spec.default_qt)
            qt_str = normalize_qt_shortcut(raw)
            kde_payload.append((spec.shortcut_id, spec.label, qt_str, qt_shortcut_to_keycode(qt_str)))
            xdg_payload.append((spec.shortcut_id, spec.label, qt_shortcut_to_xdg(qt_str)))

        def worker() -> None:
            try:
                bound = self._portals.register_kde_shortcuts(kde_payload)
                self._signals.shortcuts_bound.emit(bound)
                return
            except Exception as kde_exc:
                log.info("KGlobalAccel direct registration unavailable (%s); falling back to XDG Portal.", kde_exc)

            try:
                bound = self._portals.register_global_shortcuts(xdg_payload, force_bind_dialog=force_dialog)
                self._signals.shortcuts_bound.emit(bound)
            except Exception as exc:
                self._signals.shortcuts_failed.emit(str(exc))

        threading.Thread(target=worker, name="kot-shortcuts", daemon=True).start()

    def _on_shortcuts_bound(self, bound: dict[str, str]) -> None:
        self._bound_shortcuts = bound
        self._refresh_status_indicators()

    def _on_shortcuts_failed(self, err: str) -> None:
        log.warning("Global shortcut registration notice: %s", err)
        self._lbl_shortcuts.setText(
            f"<span style='color:#e67e22;'>Global shortcuts unavailable ({err[:100]}). "
            "Use `./run.sh --ctl read` / `select`.</span>"
        )

    # ------------------------------------------------------------------
    # PipeWire ScreenCast Connection
    # ------------------------------------------------------------------

    def connect_screencast(self, *, force_picker: bool = True) -> None:
        token = "" if force_picker else self._cfg.screencast_restore_token
        self._lbl_capture.setText("Connecting to KDE ScreenCast Portal…")

        def worker() -> None:
            try:
                info = self._portals.start_screencast(restore_token=token)
                self._grabber.start(info.pw_fd, info.node_id)
                self._signals.screencast_connected.emit(info.restore_token, info.width, info.height)
            except Exception as exc:
                self._signals.screencast_failed.emit(str(exc))

        threading.Thread(target=worker, name="kot-screencast", daemon=True).start()

    def _on_screencast_connected(self, restore_token: str, width: int, height: int) -> None:
        if restore_token and restore_token != self._cfg.screencast_restore_token:
            self._cfg.screencast_restore_token = restore_token
            save_config(self._cfg)
        self._refresh_status_indicators()
        if not self._busy_translating:
            self._log_output.setPlainText(
                f"PipeWire ScreenCast connected ({width}×{height}). Ready for instant zone capture!"
            )

    def _on_screencast_failed(self, err: str) -> None:
        log.warning("ScreenCast connection failed: %s", err)
        self._refresh_status_indicators()
        self._log_output.setPlainText(f"ScreenCast notice: {err}")

    def _reset_screencast_token(self) -> None:
        self._grabber.stop()
        self._cfg.screencast_restore_token = ""
        save_config(self._cfg)
        self._refresh_status_indicators()

    # ------------------------------------------------------------------
    # Zone Selection & Overlay Toggles
    # ------------------------------------------------------------------

    def start_zone_selection(self) -> None:
        if self._selector is not None:
            return
        self._overlay_was_visible_before_select = self._overlay.isVisible()
        self._overlay.hide()
        self._selector = RegionSelectorOverlay(previous_zone=self._cfg.zone)
        self._selector.zone_selected.connect(self._on_zone_selected)
        self._selector.selection_cancelled.connect(self._on_zone_cancelled)
        self._selector.destroyed.connect(self._on_selector_destroyed)
        self._selector.show()

    def _on_zone_selected(self, zone: CaptureZone) -> None:
        self._cfg.zone = zone
        self._cfg.sync_active_profile()
        self._watcher.reset()
        save_config(self._cfg)
        self._refresh_status_indicators()
        QTimer.singleShot(150, self.trigger_read_zone)

    def _on_zone_cancelled(self) -> None:
        if self._overlay_was_visible_before_select:
            self._overlay.show()

    def _on_selector_destroyed(self) -> None:
        self._selector = None

    def toggle_overlay(self) -> None:
        if self._overlay.isVisible():
            self._overlay.hide()
        else:
            self._overlay.show()

    def _sync_ocr_toggle_controls(self, enabled: bool) -> None:
        self._btn_toggle_ocr.blockSignals(True)
        self._btn_toggle_ocr.setChecked(enabled)
        self._btn_toggle_ocr.setText("OCR Text: ON" if enabled else "OCR Text: OFF")
        self._btn_toggle_ocr.blockSignals(False)

        if hasattr(self, "_act_tray_ocr"):
            self._act_tray_ocr.blockSignals(True)
            self._act_tray_ocr.setChecked(enabled)
            self._act_tray_ocr.blockSignals(False)

    def toggle_show_ocr_text(self) -> None:
        self.set_show_ocr_text(not self._cfg.overlay_show_ocr_text)

    def set_show_ocr_text(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self._cfg.overlay_show_ocr_text = enabled
        self._sync_ocr_toggle_controls(enabled)
        self._overlay.set_show_ocr_text(enabled)
        save_config(self._cfg)
        state = "shown" if enabled else "hidden"
        self._lbl_save_status.setText(f"Original extracted OCR text {state} in overlay.")

    # ------------------------------------------------------------------
    # Auto-Watch / Continuous Subtitle Mode
    # ------------------------------------------------------------------

    def toggle_auto_watch(self) -> None:
        self.set_auto_watch(not self._watch_enabled)

    def set_auto_watch(self, enabled: bool) -> None:
        cfg = self._cfg
        if enabled:
            if cfg.zone is None or not cfg.zone.is_valid():
                self._btn_watch.setChecked(False)
                self._overlay.show_status("Select a reading zone first to use Auto-Watch.")
                self.start_zone_selection()
                return
            self._watch_enabled = True
            self._watcher.sensitivity = cfg.auto_watch_sensitivity
            self._watcher.reset()
            self._watch_timer.start(max(300, int(cfg.auto_watch_interval_ms)))
            self._btn_watch.setChecked(True)
            self._btn_watch.setText("Auto-Watch: ON")
            self._btn_watch.setStyleSheet("font-weight: bold; color: #2ecc71;")
            if hasattr(self, "_act_tray_watch"):
                self._act_tray_watch.setText("Auto-Watch: ON")
            if self._tray is not None:
                self._tray.setToolTip(f"{APP_NAME} (Auto-Watch ON)")
            self._lbl_save_status.setText(
                f"Auto-Watch ON (polling every {cfg.auto_watch_interval_ms} ms)."
                + ("" if self._grabber.is_running else " Tip: connect PipeWire Capture for lowest latency.")
            )
        else:
            self._watch_enabled = False
            self._watch_timer.stop()
            self._btn_watch.setChecked(False)
            self._btn_watch.setText("Auto-Watch: OFF")
            self._btn_watch.setStyleSheet("")
            if hasattr(self, "_act_tray_watch"):
                self._act_tray_watch.setText("Auto-Watch: OFF")
            if self._tray is not None:
                self._tray.setToolTip(APP_NAME)
            self._lbl_save_status.setText("Auto-Watch OFF.")

    def _grab_pipewire_crop(self, zone: CaptureZone, desktop_bounds: DesktopBounds):
        full_frame = self._grabber.grab_frame(timeout_sec=3.0)
        fw, _ = full_frame.size
        if desktop_bounds.width > zone.screen_width * 1.15 and fw > zone.screen_width * 1.15:
            return crop_zone_from_image(full_frame, zone, full_desktop=desktop_bounds)
        return crop_zone_from_image(full_frame, zone, full_desktop=None)

    def _capture_zone_crop(
        self,
        cfg: AppConfig,
        desktop_bounds: DesktopBounds,
        *,
        allow_screencast_connect: bool = False,
    ):
        zone = cfg.zone
        assert zone is not None
        if cfg.capture_backend == "pipewire" and self._grabber.is_running:
            return self._grab_pipewire_crop(zone, desktop_bounds)
        try:
            return capture_via_spectacle(zone, full_desktop=desktop_bounds)
        except CaptureError as spec_err:
            if cfg.capture_backend != "pipewire" or not allow_screencast_connect:
                raise
            log.info(
                "Spectacle fallback unavailable (%s); connecting PipeWire ScreenCast portal.",
                spec_err,
            )
            self._signals.pipeline_status.emit("Requesting screen capture permission…")
            info = self._portals.start_screencast(restore_token=cfg.screencast_restore_token)
            self._grabber.start(info.pw_fd, info.node_id)
            self._signals.screencast_connected.emit(info.restore_token, info.width, info.height)
            return self._grab_pipewire_crop(zone, desktop_bounds)

    def _on_watch_tick(self) -> None:
        if not self._watch_enabled or self._busy_translating or self._watch_polling or self._selector is not None:
            return
        cfg = self._cfg
        if cfg.zone is None or not cfg.zone.is_valid():
            return

        self._watch_polling = True
        desktop_bounds = self._virtual_desktop_bounds()
        cfg_snap = AppConfig.from_dict(cfg.to_dict())

        def poll_worker() -> None:
            try:
                crop_img = self._capture_zone_crop(cfg_snap, desktop_bounds)
                if not self._watcher.should_run_ocr(crop_img):
                    return
                ocr_text = run_ocr(
                    crop_img,
                    lang=cfg_snap.ocr_lang,
                    psm=cfg_snap.ocr_psm,
                    preprocess_mode=cfg_snap.ocr_preprocess,
                    scale=cfg_snap.ocr_scale,
                    binary=cfg_snap.tesseract_binary,
                )
                if self._watcher.is_new_ocr_text(ocr_text):
                    self._signals.watch_text_detected.emit(ocr_text)
            except Exception as exc:
                log.debug("Auto-Watch poll skipped: %s", exc)
            finally:
                self._watch_polling = False

        threading.Thread(target=poll_worker, name="kot-watch-poll", daemon=True).start()

    def _on_watch_text_detected(self, ocr_text: str) -> None:
        if not self._watch_enabled or self._busy_translating:
            return
        self._start_translation_from_ocr(ocr_text)

    # ------------------------------------------------------------------
    # Capture -> OCR -> LLM -> Overlay Pipeline
    # ------------------------------------------------------------------

    def _virtual_desktop_bounds(self) -> DesktopBounds:
        screens = QGuiApplication.screens()
        if not screens:
            return DesktopBounds(0, 0, 1920, 1080)
        xs = [s.geometry().left() for s in screens]
        ys = [s.geometry().top() for s in screens]
        rs = [s.geometry().right() + 1 for s in screens]
        bs = [s.geometry().bottom() + 1 for s in screens]
        return DesktopBounds(min(xs), min(ys), max(rs) - min(xs), max(bs) - min(ys))

    def _start_translation_from_ocr(self, ocr_text: str) -> None:
        if self._busy_translating:
            return
        cfg = self._cfg
        self._overlay.apply_config(cfg)
        self._busy_translating = True
        self._btn_read.setEnabled(False)

        provider_label = PROVIDER_LABELS.get(cfg.provider, cfg.provider)
        self._signals.pipeline_ocr_ready.emit(ocr_text)
        self._overlay.show_status(f"Translating via {provider_label}…", zone=cfg.zone)

        history_snapshot = list(self._history)[-cfg.context_history_size :] if cfg.context_history_size > 0 else []
        cfg_snap = AppConfig.from_dict(cfg.to_dict())

        def worker() -> None:
            try:
                provider = create_provider(cfg_snap)
                result = provider.translate(
                    ocr_text,
                    source_language=cfg_snap.source_language,
                    target_language=cfg_snap.target_language,
                    history=history_snapshot,
                    game_context_hint=cfg_snap.game_context_hint,
                    glossary=cfg_snap.glossary,
                    on_chunk=lambda partial: self._signals.pipeline_stream_chunk.emit(
                        partial, ocr_text, provider_label
                    ),
                )
                self._signals.pipeline_done.emit(ocr_text, result)
            except (CaptureError, OcrError, ProviderError, PortalError) as exc:
                self._signals.pipeline_error.emit(str(exc))
            except Exception as exc:
                log.exception("Unexpected error in translation pipeline")
                self._signals.pipeline_error.emit(f"Unexpected error: {exc}")

        threading.Thread(target=worker, name="kot-translate", daemon=True).start()

    def trigger_read_zone(self) -> None:
        if self._busy_translating:
            return

        cfg = self._cfg
        self._overlay.apply_config(cfg)

        zone = cfg.zone
        if zone is None or not zone.is_valid():
            self._overlay.show_status("No reading zone selected yet — drag a box to select one.")
            self.start_zone_selection()
            return

        self._busy_translating = True
        self._btn_read.setEnabled(False)
        self._overlay.show_status("Capturing zone & running Tesseract OCR…", zone=zone)

        desktop_bounds = self._virtual_desktop_bounds()
        history_snapshot = list(self._history)[-cfg.context_history_size :] if cfg.context_history_size > 0 else []
        cfg_snap = AppConfig.from_dict(cfg.to_dict())

        def worker() -> None:
            try:
                crop_img = self._capture_zone_crop(
                    cfg_snap, desktop_bounds, allow_screencast_connect=True
                )
                ocr_text = run_ocr(
                    crop_img,
                    lang=cfg_snap.ocr_lang,
                    psm=cfg_snap.ocr_psm,
                    preprocess_mode=cfg_snap.ocr_preprocess,
                    scale=cfg_snap.ocr_scale,
                    binary=cfg_snap.tesseract_binary,
                )
                if not ocr_text:
                    self._signals.pipeline_error.emit(
                        "No readable text detected in the selected zone.\n"
                        "Try adjusting the zone or switching OCR Preprocessing in Settings."
                    )
                    return

                self._watcher.mark_ocr_seen(crop_img, ocr_text)
                self._signals.pipeline_ocr_ready.emit(ocr_text)
                provider_label = PROVIDER_LABELS.get(cfg_snap.provider, cfg_snap.provider)
                self._signals.pipeline_status.emit(f"Translating via {provider_label}…")

                provider = create_provider(cfg_snap)
                result = provider.translate(
                    ocr_text,
                    source_language=cfg_snap.source_language,
                    target_language=cfg_snap.target_language,
                    history=history_snapshot,
                    game_context_hint=cfg_snap.game_context_hint,
                    glossary=cfg_snap.glossary,
                    on_chunk=lambda partial: self._signals.pipeline_stream_chunk.emit(
                        partial, ocr_text, provider_label
                    ),
                )
                self._signals.pipeline_done.emit(ocr_text, result)
            except (CaptureError, OcrError, ProviderError, PortalError) as exc:
                self._signals.pipeline_error.emit(str(exc))
            except Exception as exc:
                log.exception("Unexpected error in translation pipeline")
                self._signals.pipeline_error.emit(f"Unexpected error: {exc}")

        threading.Thread(target=worker, name="kot-translate", daemon=True).start()

    def _on_pipeline_status(self, message: str) -> None:
        self._overlay.show_status(message, zone=self._cfg.zone)

    def _on_pipeline_ocr_ready(self, ocr_text: str) -> None:
        self._log_output.setPlainText(f"[OCR]\n{ocr_text}\n\n[Translating…]")

    def _on_pipeline_stream_chunk(self, partial_text: str, ocr_text: str, provider_label: str) -> None:
        if not self._busy_translating:
            return
        self._overlay.show_streaming(
            partial_text=partial_text,
            ocr_text=ocr_text,
            meta=provider_label,
            zone=self._cfg.zone,
        )

    def _on_pipeline_done(self, ocr_text: str, result: TranslationResult) -> None:
        self._busy_translating = False
        self._btn_read.setEnabled(True)

        if self._cfg.context_history_size > 0:
            self._history.append((ocr_text, result.translated_text))

        meta = f"{result.provider_label} • {result.model} • {result.elapsed_ms} ms"
        self._overlay.show_translation(
            translated_text=result.translated_text,
            ocr_text=ocr_text,
            meta=meta,
            zone=self._cfg.zone,
        )
        self._log_output.setPlainText(
            f"[{meta}]\n{result.translated_text}\n\n[OCR Source]\n{ocr_text}"
        )

    def _on_pipeline_error(self, message: str) -> None:
        self._busy_translating = False
        self._btn_read.setEnabled(True)
        self._overlay.show_error(message, zone=self._cfg.zone)
        self._log_output.setPlainText(f"[Error]\n{message}")

    def _clear_history(self) -> None:
        self._history.clear()
        self._lbl_save_status.setText("Cleared dialogue context memory.")

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._quitting and self._tray is not None and self._tray.isVisible():
            save_config(self._cfg)
            self.hide()
            self._tray.showMessage(
                APP_NAME,
                "Running in system tray. Use your global hotkeys while gaming!",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )
            event.ignore()
            return
        self._cleanup()
        event.accept()

    def quit_application(self) -> None:
        self._quitting = True
        save_config(self._cfg)
        self._cleanup()
        app = QGuiApplication.instance()
        if app is not None:
            app.quit()

    def _cleanup(self) -> None:
        self._watch_timer.stop()
        self._watch_enabled = False
        if self._selector is not None:
            try:
                self._selector.close()
            except Exception:
                pass
        self._overlay.close()
        self._grabber.stop()
        self._portals.stop()
        self._ipc.stop()
        if self._tray is not None:
            self._tray.hide()
