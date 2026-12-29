"""KDE Plasma 6 Wayland LayerOverlay translation popup with auto-fit sizing and smooth scrolling."""

from __future__ import annotations

from PySide6.QtCore import QMargins, QRect, Qt, QTimer
from PySide6.QtGui import QFont, QFontMetrics, QGuiApplication, QScreen
from PySide6.QtWidgets import QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget

from .. import APP_NAME
from ..config import AppConfig, CaptureZone
from ..layer_shell import Anchor, KeyboardInteractivity, Layer, configure_layer_window


class TranslationOverlayWindow(QWidget):
    """Non-focusing Wayland LayerOverlay card with auto-fitting text and scrollable overflow."""

    def __init__(self, cfg: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._last_anchors: Anchor | None = None
        self._last_screen_name: str = ""
        self._current_accent: str = "#3daee9"
        self._current_click_through: bool | None = None
        self._is_scrollable: bool = False
        self._last_ocr_text: str = ""
        self._last_meta: str = APP_NAME
        self._last_zone: CaptureZone | None = None
        self._showing_translation: bool = False

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        self._card = QFrame(self)
        self._card.setObjectName("OverlayCard")
        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(16, 12, 16, 12)
        card_layout.setSpacing(6)

        self._meta_label = QLabel(self._card)
        self._meta_label.setObjectName("MetaLabel")
        self._meta_label.setWordWrap(True)

        # Scrollable container for translation text so walls of text never clip or overflow off-screen
        self._scroll = QScrollArea(self._card)
        self._scroll.setObjectName("OverlayScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self._scroll_content = QWidget()
        self._scroll_content.setObjectName("OverlayScrollContent")
        scroll_layout = QVBoxLayout(self._scroll_content)
        scroll_layout.setContentsMargins(0, 0, 4, 0)
        scroll_layout.setSpacing(0)

        self._translation_label = QLabel(self._scroll_content)
        self._translation_label.setObjectName("TranslationLabel")
        self._translation_label.setWordWrap(True)
        self._translation_label.setTextFormat(Qt.TextFormat.PlainText)
        self._translation_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        scroll_layout.addWidget(self._translation_label)
        scroll_layout.addStretch(1)

        self._scroll.setWidget(self._scroll_content)

        self._ocr_label = QLabel(self._card)
        self._ocr_label.setObjectName("OcrLabel")
        self._ocr_label.setWordWrap(True)
        self._ocr_label.setTextFormat(Qt.TextFormat.PlainText)

        card_layout.addWidget(self._meta_label)
        card_layout.addWidget(self._scroll, stretch=1)
        card_layout.addWidget(self._ocr_label)
        root.addWidget(self._card)

        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.timeout.connect(self.hide)

        self._apply_window_flags(cfg.overlay_click_through)
        self.apply_config(cfg)
        self._ensure_layer_shell(Anchor.BOTTOM, QMargins(0, 0, 0, 48), None)

    @property
    def is_scrollable(self) -> bool:
        return self._is_scrollable

    def _apply_window_flags(self, click_through: bool) -> None:
        if self._current_click_through is click_through:
            return
        was_visible = self.isVisible()
        if was_visible:
            self.hide()

        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        if click_through:
            flags |= Qt.WindowType.WindowTransparentForInput

        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, click_through)
        self._translation_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.NoTextInteraction
            if click_through
            else Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._current_click_through = click_through
        self._last_anchors = None  # Force LayerShellQt re-attachment on next show

        if was_visible:
            self._ensure_layer_shell(Anchor.BOTTOM, QMargins(0, 0, 0, 48), None)
            self.show()

    def apply_config(self, cfg: AppConfig) -> None:
        self._cfg = cfg
        self._apply_window_flags(bool(cfg.overlay_click_through))

        alpha = max(60, min(255, int(round(cfg.overlay_opacity * 255))))
        font_px = max(10, min(42, int(cfg.overlay_font_size)))

        self._set_translation_font_px(font_px)

        meta_font = QFont("Sans Serif")
        meta_font.setPixelSize(max(10, font_px - 5))
        meta_font.setWeight(QFont.Weight.DemiBold)
        self._meta_label.setFont(meta_font)

        ocr_font = QFont("Sans Serif")
        ocr_font.setPixelSize(max(10, font_px - 4))
        self._ocr_label.setFont(ocr_font)

        self._set_card_style(alpha=alpha, accent=self._current_accent)

    def _set_translation_font_px(self, px: int) -> None:
        tr_font = QFont("Sans Serif")
        tr_font.setPixelSize(max(10, px))
        tr_font.setWeight(QFont.Weight.Medium)
        self._translation_label.setFont(tr_font)

    def _set_card_style(self, *, alpha: int, accent: str) -> None:
        self._current_accent = accent
        self.setStyleSheet(
            f"""
            QFrame#OverlayCard {{
                background-color: rgba(16, 20, 28, {alpha});
                border: 1.5px solid {accent};
                border-radius: 12px;
            }}
            QScrollArea#OverlayScroll, QWidget#OverlayScrollContent {{
                background: transparent;
                border: none;
            }}
            QScrollBar:vertical {{
                background: rgba(255, 255, 255, 16);
                width: 8px;
                margin: 2px 0px 2px 0px;
                border-radius: 4px;
            }}
            QScrollBar::handle:vertical {{
                background: {accent};
                min-height: 24px;
                border-radius: 4px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: none;
            }}
            QLabel#MetaLabel {{
                color: {accent};
                background: transparent;
            }}
            QLabel#TranslationLabel {{
                color: #f4f7fc;
                background: transparent;
            }}
            QLabel#OcrLabel {{
                color: rgba(196, 206, 224, 190);
                background: transparent;
                border-top: 1px solid rgba(255, 255, 255, 30);
                padding-top: 5px;
            }}
            """
        )

    def scroll_by(self, delta_px: int) -> None:
        """Scroll the translation text vertically by delta_px (positive = down, negative = up)."""
        bar = self._scroll.verticalScrollBar()
        if bar is not None:
            bar.setValue(max(bar.minimum(), min(bar.maximum(), bar.value() + int(delta_px))))

    def _apply_ocr_label(self, ocr_text: str) -> None:
        if self._cfg.overlay_show_ocr_text and ocr_text.strip():
            preview = ocr_text.strip()
            if len(preview) > 180:
                preview = preview[:177] + "…"
            self._ocr_label.setText(f"OCR: {preview}")
            self._ocr_label.show()
        else:
            self._ocr_label.hide()

    def set_show_ocr_text(self, show: bool) -> None:
        """Live-toggle original extracted OCR text visibility on the overlay."""
        self._cfg.overlay_show_ocr_text = bool(show)
        if self._showing_translation:
            self._apply_ocr_label(self._last_ocr_text)
            if self.isVisible():
                self._present(self._last_zone, self._last_meta, auto_hide=False)

    def _find_screen_for_zone(self, zone: CaptureZone | None) -> QScreen | None:
        screens = QGuiApplication.screens()
        if zone and zone.screen_name:
            for s in screens:
                if s.name() == zone.screen_name:
                    return s
        return QGuiApplication.primaryScreen()

    def _measure_wrapped_height(self, font: QFont, text: str, width: int) -> int:
        if not text:
            return 0
        fm = QFontMetrics(font)
        rect = fm.boundingRect(
            QRect(0, 0, max(60, width), 20000),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
            text,
        )
        return rect.height() + 4

    def _fit_geometry(self, screen: QScreen | None, base_meta: str) -> tuple[int, int]:
        """Compute exact (width, height) for the overlay card, auto-fitting font and scroll height."""
        sg = screen.geometry() if screen else None
        sw = sg.width() if sg else 1920
        sh = sg.height() if sg else 1080

        max_w = max(280, min(sw - 32, int(self._cfg.overlay_max_width)))
        max_h = max(160, min(int(sh * 0.72), int(self._cfg.overlay_max_height)))

        # Choose a compact width for short text, expanding up to max_w for longer text
        base_font_px = max(10, min(42, int(self._cfg.overlay_font_size)))
        self._set_translation_font_px(base_font_px)

        tr_text = self._translation_label.text()
        ocr_text = self._ocr_label.text() if not self._ocr_label.isHidden() else ""

        fm_base = QFontMetrics(self._translation_label.font())
        single_line_w = max((fm_base.horizontalAdvance(ln) for ln in tr_text.splitlines()), default=240)
        meta_w = QFontMetrics(self._meta_label.font()).horizontalAdvance(base_meta) + 48
        desired_w = max(320, min(max_w, max(single_line_w + 52, meta_w)))

        inner_w = desired_w - 32  # left+right card margins (16+16)
        meta_h = self._measure_wrapped_height(self._meta_label.font(), base_meta, inner_w)
        ocr_h = (
            min(80, self._measure_wrapped_height(self._ocr_label.font(), ocr_text, inner_w) + 8)
            if ocr_text
            else 0
        )

        # Chrome overhead: top/bottom margins (12+12) + spacings + meta + ocr
        chrome_h = 24 + meta_h + 6 + (ocr_h + 6 if ocr_h else 0) + 6
        max_scroll_h = max(84, max_h - chrome_h)

        # Auto-fit: if translation overflows max_scroll_h, gently reduce font size up to 5px first
        chosen_px = base_font_px
        scroll_text_w = inner_w - 14  # leave room for scrollbar if needed
        text_h = self._measure_wrapped_height(self._translation_label.font(), tr_text, scroll_text_w)

        if self._cfg.overlay_auto_fit_font and text_h > max_scroll_h:
            min_px = max(11, base_font_px - 5)
            for px in range(base_font_px - 1, min_px - 1, -1):
                self._set_translation_font_px(px)
                chosen_px = px
                text_h = self._measure_wrapped_height(self._translation_label.font(), tr_text, scroll_text_w)
                if text_h <= max_scroll_h:
                    break

        self._set_translation_font_px(chosen_px)
        self._is_scrollable = text_h > max_scroll_h

        if self._is_scrollable:
            hint = "↕ Scroll" if not self._cfg.overlay_click_through else "↕ Scrollable"
            self._meta_label.setText(f"{base_meta}  •  {hint}")
            scroll_h = max_scroll_h
        else:
            self._meta_label.setText(base_meta)
            scroll_h = max(28, text_h + 4)

        self._scroll.setFixedHeight(scroll_h)
        if ocr_h:
            self._ocr_label.setMaximumHeight(80)

        total_h = min(max_h, chrome_h + scroll_h)
        self.setFixedSize(desired_w, total_h)
        self._card.setFixedSize(desired_w, total_h)
        self._scroll.verticalScrollBar().setValue(0)
        return (desired_w, total_h)

    def _compute_placement(
        self,
        zone: CaptureZone | None,
        ow: int,
        oh: int,
    ) -> tuple[Anchor, QMargins, QScreen | None, tuple[int, int]]:
        screen = self._find_screen_for_zone(zone)
        sg = screen.geometry() if screen else None
        sw = sg.width() if sg else 1920
        sh = sg.height() if sg else 1080
        sx = sg.x() if sg else 0
        sy = sg.y() if sg else 0

        pos = self._cfg.overlay_position
        if pos == "top_center" or zone is None or not zone.is_valid():
            if pos == "top_center":
                return (Anchor.TOP, QMargins(0, 42, 0, 0), screen, (sx + (sw - ow) // 2, sy + 42))
            return (Anchor.BOTTOM, QMargins(0, 0, 0, 48), screen, (sx + (sw - ow) // 2, sy + sh - oh - 48))

        if pos == "bottom_center":
            return (Anchor.BOTTOM, QMargins(0, 0, 0, 48), screen, (sx + (sw - ow) // 2, sy + sh - oh - 48))

        zx = zone.x - sx
        zy = zone.y - sy
        zw = zone.width
        zh = zone.height

        margin_left = max(12, min(sw - ow - 12, zx + (zw - ow) // 2))
        if pos == "above_zone":
            margin_top = zy - oh - 14
            if margin_top < 12:
                margin_top = min(sh - oh - 12, zy + zh + 14)
        else:  # "below_zone"
            margin_top = zy + zh + 14
            if margin_top + oh > sh - 12:
                margin_top = max(12, zy - oh - 14)

        margin_top = max(12, min(sh - oh - 12, margin_top))
        return (
            Anchor.TOP | Anchor.LEFT,
            QMargins(margin_left, margin_top, 0, 0),
            screen,
            (sx + margin_left, sy + margin_top),
        )

    def _ensure_layer_shell(self, anchors: Anchor, margins: QMargins, screen: QScreen | None) -> None:
        self.winId()
        qwin = self.windowHandle()
        if qwin is None:
            return
        configure_layer_window(
            qwin,
            layer=Layer.OVERLAY,
            anchors=anchors,
            margins=margins,
            exclusive_zone=-1,
            keyboard_interactivity=KeyboardInteractivity.NONE,
            activate_on_show=False,
            scope="kde-overlay-translator-popup",
            screen=screen,
            wants_active_screen=screen is None,
        )
        self._last_anchors = anchors
        self._last_screen_name = screen.name() if screen else ""

    def _present(self, zone: CaptureZone | None, base_meta: str, *, auto_hide: bool = True) -> None:
        self._auto_hide_timer.stop()
        screen = self._find_screen_for_zone(zone)
        ow, oh = self._fit_geometry(screen, base_meta)
        anchors, margins, screen, fallback_xy = self._compute_placement(zone, ow, oh)

        screen_name = screen.name() if screen else ""
        if self.isVisible() and (anchors != self._last_anchors or screen_name != self._last_screen_name):
            self.hide()

        self._ensure_layer_shell(anchors, margins, screen)
        self.move(fallback_xy[0], fallback_xy[1])
        self.show()

        if auto_hide and self._cfg.overlay_auto_hide_sec > 0:
            self._auto_hide_timer.start(int(self._cfg.overlay_auto_hide_sec) * 1000)

    def show_status(self, message: str, *, zone: CaptureZone | None = None) -> None:
        alpha = max(60, min(255, int(round(self._cfg.overlay_opacity * 255))))
        self._set_card_style(alpha=alpha, accent="#3daee9")
        self._showing_translation = False
        self._last_ocr_text = ""
        self._last_meta = APP_NAME
        self._last_zone = zone
        self._translation_label.setText(message)
        self._ocr_label.hide()
        self._present(zone, APP_NAME, auto_hide=False)

    def show_streaming(
        self,
        *,
        partial_text: str,
        ocr_text: str,
        meta: str,
        zone: CaptureZone | None = None,
    ) -> None:
        """Live-update the overlay as streamed LLM tokens arrive."""
        alpha = max(60, min(255, int(round(self._cfg.overlay_opacity * 255))))
        self._set_card_style(alpha=alpha, accent="#3daee9")
        self._showing_translation = True
        self._last_ocr_text = ocr_text
        self._last_meta = f"{meta} • Streaming…"
        self._last_zone = zone
        self._translation_label.setText(partial_text.strip() + " ▍")
        self._apply_ocr_label(ocr_text)
        self._present(zone, self._last_meta, auto_hide=False)

    def show_translation(
        self,
        *,
        translated_text: str,
        ocr_text: str,
        meta: str,
        zone: CaptureZone | None = None,
    ) -> None:
        alpha = max(60, min(255, int(round(self._cfg.overlay_opacity * 255))))
        self._set_card_style(alpha=alpha, accent="#3daee9")
        self._showing_translation = True
        self._last_ocr_text = ocr_text
        self._last_meta = meta
        self._last_zone = zone
        self._translation_label.setText(translated_text.strip())
        self._apply_ocr_label(ocr_text)
        self._present(zone, meta, auto_hide=True)

    def show_error(self, message: str, *, zone: CaptureZone | None = None) -> None:
        alpha = max(60, min(255, int(round(self._cfg.overlay_opacity * 255))))
        self._set_card_style(alpha=alpha, accent="#ed4c5c")
        self._showing_translation = False
        self._last_ocr_text = ""
        self._last_meta = "Translation Error"
        self._last_zone = zone
        self._translation_label.setText(message.strip())
        self._ocr_label.hide()
        self._present(zone, "Translation Error", auto_hide=True)
