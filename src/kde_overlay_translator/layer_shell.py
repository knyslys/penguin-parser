"""Native KDE Plasma 6 LayerShellQt bridge via ctypes + shiboken6.

Uses the system's libLayerShellQtInterface.so.6 so individual QWindows
(the click-through translation overlay and the fullscreen zone selector)
render on KWin's Wayland `zwlr_layer_shell_v1` `overlay` layer without
affecting normal Settings / Control Panel windows.
"""

from __future__ import annotations

import ctypes
import logging
from enum import IntEnum, IntFlag

from PySide6.QtCore import QMargins, QObject
from PySide6.QtGui import QGuiApplication, QScreen, QWindow

log = logging.getLogger(__name__)


class Layer(IntEnum):
    BACKGROUND = 0
    BOTTOM = 1
    TOP = 2
    OVERLAY = 3


class Anchor(IntFlag):
    NONE = 0
    TOP = 1
    BOTTOM = 2
    LEFT = 4
    RIGHT = 8
    ALL = TOP | BOTTOM | LEFT | RIGHT


class KeyboardInteractivity(IntEnum):
    NONE = 0
    EXCLUSIVE = 1
    ON_DEMAND = 2


class _LayerShellLib:
    """Lazy loader for libLayerShellQtInterface.so.6."""

    def __init__(self) -> None:
        self._loaded = False
        self._available = False
        self._lib: ctypes.CDLL | None = None
        self._get: ctypes._FuncPtr | None = None
        self._set_layer: ctypes._FuncPtr | None = None
        self._set_anchors: ctypes._FuncPtr | None = None
        self._set_exclusive_zone: ctypes._FuncPtr | None = None
        self._set_keyboard: ctypes._FuncPtr | None = None
        self._set_activate_on_show: ctypes._FuncPtr | None = None
        self._set_wants_active_screen: ctypes._FuncPtr | None = None
        self._set_screen: ctypes._FuncPtr | None = None

    def _ensure_loaded(self) -> bool:
        if self._loaded:
            return self._available
        self._loaded = True
        try:
            lib = ctypes.CDLL("libLayerShellQtInterface.so.6")
            self._get = lib._ZN12LayerShellQt6Window3getEP7QWindow
            self._get.argtypes = [ctypes.c_void_p]
            self._get.restype = ctypes.c_void_p

            self._set_layer = lib._ZN12LayerShellQt6Window8setLayerENS0_5LayerE
            self._set_layer.argtypes = [ctypes.c_void_p, ctypes.c_int]
            self._set_layer.restype = None

            self._set_anchors = lib._ZN12LayerShellQt6Window10setAnchorsE6QFlagsINS0_6AnchorEE
            self._set_anchors.argtypes = [ctypes.c_void_p, ctypes.c_int]
            self._set_anchors.restype = None

            self._set_exclusive_zone = lib._ZN12LayerShellQt6Window16setExclusiveZoneEi
            self._set_exclusive_zone.argtypes = [ctypes.c_void_p, ctypes.c_int]
            self._set_exclusive_zone.restype = None

            self._set_keyboard = lib._ZN12LayerShellQt6Window24setKeyboardInteractivityENS0_21KeyboardInteractivityE
            self._set_keyboard.argtypes = [ctypes.c_void_p, ctypes.c_int]
            self._set_keyboard.restype = None

            try:
                self._set_activate_on_show = lib._ZN12LayerShellQt6Window17setActivateOnShowEb
                self._set_activate_on_show.argtypes = [ctypes.c_void_p, ctypes.c_bool]
                self._set_activate_on_show.restype = None
            except AttributeError:
                self._set_activate_on_show = None

            try:
                self._set_wants_active_screen = lib._ZN12LayerShellQt6Window26setWantsToBeOnActiveScreenEb
                self._set_wants_active_screen.argtypes = [ctypes.c_void_p, ctypes.c_bool]
                self._set_wants_active_screen.restype = None
            except AttributeError:
                self._set_wants_active_screen = None

            try:
                self._set_screen = lib._ZN12LayerShellQt6Window9setScreenEP7QScreen
                self._set_screen.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                self._set_screen.restype = None
            except AttributeError:
                self._set_screen = None

            self._lib = lib
            self._available = True
        except Exception as exc:
            log.warning("LayerShellQt library unavailable (%s); falling back to normal Qt overlay flags.", exc)
            self._available = False
        return self._available

    @property
    def available(self) -> bool:
        return self._ensure_loaded()


_LIB = _LayerShellLib()


def is_wayland_session() -> bool:
    platform = QGuiApplication.platformName().lower()
    return "wayland" in platform


def configure_layer_window(
    window: QWindow,
    *,
    layer: Layer = Layer.OVERLAY,
    anchors: Anchor = Anchor.NONE,
    margins: QMargins | None = None,
    exclusive_zone: int = -1,
    keyboard_interactivity: KeyboardInteractivity = KeyboardInteractivity.NONE,
    activate_on_show: bool = False,
    scope: str = "kde-overlay-translator",
    screen: QScreen | None = None,
    wants_active_screen: bool = False,
) -> bool:
    """Attach LayerShellQt::Window properties to a QWindow BEFORE it is shown.

    Returns True if LayerShellQt was configured, False if falling back.
    """
    if not _LIB.available:
        return False

    try:
        import shiboken6

        qwin_ptr = shiboken6.getCppPointer(window)[0]
        ls_ptr = _LIB._get(qwin_ptr)
        if not ls_ptr:
            return False

        _LIB._set_layer(ls_ptr, int(layer))
        _LIB._set_anchors(ls_ptr, int(anchors))
        _LIB._set_exclusive_zone(ls_ptr, int(exclusive_zone))
        _LIB._set_keyboard(ls_ptr, int(keyboard_interactivity))

        if _LIB._set_activate_on_show is not None:
            _LIB._set_activate_on_show(ls_ptr, bool(activate_on_show))
        if _LIB._set_wants_active_screen is not None:
            _LIB._set_wants_active_screen(ls_ptr, bool(wants_active_screen))
        if screen is not None and _LIB._set_screen is not None:
            scr_ptr = shiboken6.getCppPointer(screen)[0]
            _LIB._set_screen(ls_ptr, scr_ptr)

        # Use QObject dynamic property API for QMargins and QString safely (no C++ ABI layout guesswork)
        qobj = shiboken6.wrapInstance(ls_ptr, QObject)
        if margins is not None:
            qobj.setProperty("margins", margins)
        if scope:
            qobj.setProperty("scope", scope)
        return True
    except Exception as exc:
        log.warning("Failed to configure LayerShellQt on QWindow: %s", exc)
        return False
