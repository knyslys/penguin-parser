"""Fullscreen Wayland LayerShellQt zone selection overlay (screenshot-like rubber band)."""

from __future__ import annotations

from PySide6.QtCore import QMargins, QPoint, QRect, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QScreen,
)
from PySide6.QtWidgets import QWidget

from ..config import CaptureZone
from ..layer_shell import Anchor, KeyboardInteractivity, Layer, configure_layer_window


class RegionSelectorOverlay(QWidget):
    """Transparent fullscreen overlay where the player drags a box to designate the OCR zone."""

    zone_selected = Signal(object)  # emits CaptureZone
    selection_cancelled = Signal()

    def __init__(
        self,
        *,
        screen: QScreen | None = None,
        previous_zone: CaptureZone | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._target_screen = screen or QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        self._previous_zone = previous_zone
        self._dragging = False
        self._origin = QPoint()
        self._current = QPoint()

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)

        if self._target_screen is not None:
            geom = self._target_screen.geometry()
            self.setGeometry(geom)

        # Ensure backing QWindow exists and attach LayerShellQt BEFORE show()
        self.winId()
        qwin = self.windowHandle()
        if qwin is not None:
            configure_layer_window(
                qwin,
                layer=Layer.OVERLAY,
                anchors=Anchor.ALL,
                margins=QMargins(0, 0, 0, 0),
                exclusive_zone=-1,
                keyboard_interactivity=KeyboardInteractivity.EXCLUSIVE,
                activate_on_show=True,
                scope="kde-overlay-translator-selector",
                screen=self._target_screen,
                wants_active_screen=self._target_screen is None,
            )

    def _selection_rect(self) -> QRect:
        return QRect(self._origin, self._current).normalized()

    def _previous_local_rect(self) -> QRect | None:
        z = self._previous_zone
        if z is None or not z.is_valid():
            return None
        scr_geom = self._target_screen.geometry() if self._target_screen else QRect(0, 0, self.width(), self.height())
        if z.screen_name and self._target_screen and z.screen_name != self._target_screen.name():
            return None
        return QRect(z.x - scr_geom.x(), z.y - scr_geom.y(), z.width, z.height)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        full_rect = self.rect()
        dim_color = QColor(10, 14, 24, 115)

        sel = self._selection_rect() if self._dragging else QRect()

        # Dim everything outside the dragged selection so game text inside stays completely clear
        if self._dragging and sel.width() > 2 and sel.height() > 2:
            path = QPainterPath()
            path.addRect(full_rect)
            hole = QPainterPath()
            hole.addRect(sel)
            painter.fillPath(path.subtracted(hole), dim_color)
        else:
            painter.fillRect(full_rect, dim_color)

        # Draw previous zone as subtle dashed outline when not dragging yet
        prev_rect = self._previous_local_rect()
        if prev_rect is not None and not self._dragging:
            prev_pen = QPen(QColor(61, 174, 233, 180), 1.5, Qt.PenStyle.DashLine)
            painter.setPen(prev_pen)
            painter.setBrush(QColor(61, 174, 233, 24))
            painter.drawRect(prev_rect)

        # Top instruction pill
        banner_text = "Drag to select the game text reading zone   •   Esc or Right-Click to cancel"
        font = QFont("Sans Serif", 11, QFont.Weight.DemiBold)
        painter.setFont(font)
        fm = painter.fontMetrics()
        tw = fm.horizontalAdvance(banner_text) + 36
        th = fm.height() + 18
        banner_rect = QRect((self.width() - tw) // 2, 24, tw, th)
        painter.setPen(QPen(QColor(61, 174, 233, 180), 1.5))
        painter.setBrush(QColor(18, 22, 32, 225))
        painter.drawRoundedRect(banner_rect, 10, 10)
        painter.setPen(QColor(238, 244, 255))
        painter.drawText(banner_rect, Qt.AlignmentFlag.AlignCenter, banner_text)

        # Active selection rectangle & size badge
        if self._dragging and sel.width() > 1 and sel.height() > 1:
            border_pen = QPen(QColor(61, 174, 233, 255), 2.0)
            painter.setPen(border_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(sel)

            # Corner accents
            corner = 10
            accent_pen = QPen(QColor(140, 220, 255), 3.0)
            painter.setPen(accent_pen)
            x1, y1, x2, y2 = sel.left(), sel.top(), sel.right(), sel.bottom()
            for cx, cy, dx, dy in (
                (x1, y1, corner, corner),
                (x2, y1, -corner, corner),
                (x1, y2, corner, -corner),
                (x2, y2, -corner, -corner),
            ):
                painter.drawLine(cx, cy, cx + dx, cy)
                painter.drawLine(cx, cy, cx, cy + dy)

            dim_label = f"{sel.width()} × {sel.height()} px"
            badge_font = QFont("Monospace", 10, QFont.Weight.Bold)
            painter.setFont(badge_font)
            bfm = painter.fontMetrics()
            bw = bfm.horizontalAdvance(dim_label) + 18
            bh = bfm.height() + 10
            bx = max(8, min(self.width() - bw - 8, sel.left()))
            by = sel.top() - bh - 8 if sel.top() - bh - 8 >= 8 else min(self.height() - bh - 8, sel.bottom() + 8)
            badge_rect = QRect(bx, by, bw, bh)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(18, 22, 32, 230))
            painter.drawRoundedRect(badge_rect, 6, 6)
            painter.setPen(QColor(140, 220, 255))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, dim_label)

        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.selection_cancelled.emit()
            self.close()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._origin = event.position().toPoint()
            self._current = self._origin
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self._current = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or not self._dragging:
            return
        self._dragging = False
        self._current = event.position().toPoint()
        sel = self._selection_rect()
        if sel.width() < 8 or sel.height() < 8:
            self.update()
            return

        scr = self.screen() or self._target_screen or QGuiApplication.primaryScreen()
        if scr is not None:
            sg = scr.geometry()
            zone = CaptureZone(
                x=sg.x() + sel.x(),
                y=sg.y() + sel.y(),
                width=sel.width(),
                height=sel.height(),
                screen_name=scr.name(),
                screen_x=sg.x(),
                screen_y=sg.y(),
                screen_width=sg.width(),
                screen_height=sg.height(),
                device_pixel_ratio=float(scr.devicePixelRatio()),
            )
        else:
            zone = CaptureZone(
                x=sel.x(),
                y=sel.y(),
                width=sel.width(),
                height=sel.height(),
                screen_width=max(1, self.width()),
                screen_height=max(1, self.height()),
            )

        self.zone_selected.emit(zone)
        self.close()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.selection_cancelled.emit()
            self.close()
            return
        super().keyPressEvent(event)
