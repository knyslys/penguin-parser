"""Dedicated Penguin Parser Shortcuts configuration dialog and key-sequence helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass

from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


@dataclass(frozen=True)
class ShortcutSpec:
    shortcut_id: str
    config_attr: str
    label: str
    default_qt: str


SHORTCUT_SPECS: tuple[ShortcutSpec, ...] = (
    ShortcutSpec("read_zone", "shortcut_read_zone", "Read & Translate Selected Zone", "Ctrl+Alt+T"),
    ShortcutSpec("select_zone", "shortcut_select_zone", "Select New Reading Zone", "Ctrl+Alt+S"),
    ShortcutSpec("toggle_watch", "shortcut_toggle_watch", "Toggle Auto-Watch Mode", "Ctrl+Alt+W"),
    ShortcutSpec("toggle_overlay", "shortcut_toggle_overlay", "Show / Hide Translation Overlay", "Ctrl+Alt+H"),
    ShortcutSpec("toggle_ocr", "shortcut_toggle_ocr_text", "Show / Hide Original OCR Text", "Ctrl+Alt+O"),
)


_XDG_MOD_MAP = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "alt": "Alt",
    "shift": "Shift",
    "logo": "Meta",
    "super": "Meta",
    "meta": "Meta",
}


def normalize_qt_shortcut(raw: str) -> str:
    """Convert XDG-style ('CTRL+ALT+t') or Qt-style ('Ctrl+Alt+T') triggers to canonical Qt format."""
    text = (raw or "").strip()
    if not text:
        return ""
    tokens = [t.strip() for t in re.split(r"\+", text) if t.strip()]
    normalized_tokens: list[str] = []
    for tok in tokens:
        mapped = _XDG_MOD_MAP.get(tok.lower())
        if mapped:
            normalized_tokens.append(mapped)
        elif len(tok) == 1:
            normalized_tokens.append(tok.upper())
        else:
            normalized_tokens.append(tok)
    seq = QKeySequence("+".join(normalized_tokens))
    return seq.toString(QKeySequence.SequenceFormat.PortableText)


def qt_shortcut_to_keycode(raw: str) -> int | None:
    """Return signed 32-bit Qt combined keycode for KDE KGlobalAccel, or None if empty/invalid."""
    norm = normalize_qt_shortcut(raw)
    if not norm:
        return None
    seq = QKeySequence(norm)
    if seq.isEmpty() or seq.count() == 0:
        return None
    combined = int(seq[0].toCombined())
    if combined == 0:
        return None
    # Convert to signed 32-bit int for D-Bus 'i' type if needed
    if combined >= 0x80000000:
        combined -= 0x100000000
    return combined


def qt_shortcut_to_xdg(raw: str) -> str:
    """Convert Qt key sequence ('Ctrl+Alt+T') to XDG Shortcuts spec ('CTRL+ALT+t') for portal fallback."""
    norm = normalize_qt_shortcut(raw)
    if not norm:
        return ""
    parts = [p.strip() for p in norm.split("+") if p.strip()]
    out: list[str] = []
    for p in parts:
        low = p.lower()
        if low == "ctrl":
            out.append("CTRL")
        elif low == "alt":
            out.append("ALT")
        elif low == "shift":
            out.append("SHIFT")
        elif low == "meta":
            out.append("LOGO")
        elif len(p) == 1:
            out.append(p.lower())
        else:
            out.append(p)
    return "+".join(out)


class ShortcutsDialog(QDialog):
    """Dedicated Penguin Parser window for customizing global hotkeys directly."""

    def __init__(self, current_shortcuts: dict[str, str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Penguin Parser — Global Shortcuts")
        self.setModal(True)
        self.resize(520, 310)

        self._editors: dict[str, QKeySequenceEdit] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        intro = QLabel(
            "Click any box below and press your desired key combination (e.g. F8, Alt+Q, Ctrl+Alt+T).\n"
            "Changes apply immediately to KDE Plasma global shortcuts."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()
        form.setSpacing(8)

        for spec in SHORTCUT_SPECS:
            row = QHBoxLayout()
            row.setSpacing(6)

            edit = QKeySequenceEdit()
            if hasattr(edit, "setMaximumSequenceLength"):
                edit.setMaximumSequenceLength(1)
            norm = normalize_qt_shortcut(current_shortcuts.get(spec.shortcut_id, spec.default_qt))
            if norm:
                edit.setKeySequence(QKeySequence(norm))
            edit.keySequenceChanged.connect(self._validate_duplicates)

            btn_clear = QPushButton("Clear")
            btn_clear.setFixedWidth(58)
            btn_clear.clicked.connect(edit.clear)

            row.addWidget(edit, stretch=1)
            row.addWidget(btn_clear)
            form.addRow(f"{spec.label}:", row)
            self._editors[spec.shortcut_id] = edit

        layout.addLayout(form)

        self._lbl_warning = QLabel()
        self._lbl_warning.setWordWrap(True)
        self._lbl_warning.setStyleSheet("color: #e74c3c; font-weight: bold;")
        self._lbl_warning.hide()
        layout.addWidget(self._lbl_warning)

        layout.addStretch(1)

        footer = QHBoxLayout()
        btn_defaults = QPushButton("Reset to Defaults")
        btn_defaults.clicked.connect(self._reset_defaults)
        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        self._btn_save = QPushButton("Save & Apply")
        self._btn_save.setDefault(True)
        self._btn_save.setStyleSheet("font-weight: bold;")
        self._btn_save.clicked.connect(self.accept)

        footer.addWidget(btn_defaults)
        footer.addStretch(1)
        footer.addWidget(btn_cancel)
        footer.addWidget(self._btn_save)
        layout.addLayout(footer)

        self._validate_duplicates()

    def _reset_defaults(self) -> None:
        for spec in SHORTCUT_SPECS:
            self._editors[spec.shortcut_id].setKeySequence(QKeySequence(spec.default_qt))
        self._validate_duplicates()

    def _validate_duplicates(self) -> None:
        seen: dict[str, str] = {}
        conflicts: list[str] = []
        for spec in SHORTCUT_SPECS:
            seq_str = self._editors[spec.shortcut_id].keySequence().toString(
                QKeySequence.SequenceFormat.PortableText
            )
            if not seq_str:
                continue
            if seq_str in seen:
                conflicts.append(f"'{seq_str}' is assigned to both '{seen[seq_str]}' and '{spec.label}'.")
            else:
                seen[seq_str] = spec.label

        if conflicts:
            self._lbl_warning.setText("\n".join(conflicts))
            self._lbl_warning.show()
            self._btn_save.setEnabled(False)
        else:
            self._lbl_warning.hide()
            self._btn_save.setEnabled(True)

    def selected_shortcuts(self) -> dict[str, str]:
        """Return mapping of shortcut_id -> Qt portable key sequence string (or '' if cleared)."""
        return {
            spec.shortcut_id: self._editors[spec.shortcut_id].keySequence().toString(
                QKeySequence.SequenceFormat.PortableText
            )
            for spec in SHORTCUT_SPECS
        }
