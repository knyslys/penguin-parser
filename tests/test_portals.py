"""Tests for XDG GlobalShortcuts Portal lifecycle, signal routing, and desktop entry."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from dbus_next import Message, MessageType, Variant

from kde_overlay_translator import APP_ID
from kde_overlay_translator.portals import PortalManager, SHORTCUTS_IFACE, ensure_desktop_entry


def test_ensure_desktop_entry_creates_matching_app_id(tmp_path: Path) -> None:
    with patch.dict(os.environ, {"XDG_DATA_HOME": str(tmp_path)}):
        ensure_desktop_entry()
    desktop = tmp_path / "applications" / f"{APP_ID}.desktop"
    assert desktop.is_file()
    content = desktop.read_text(encoding="utf-8")
    assert f"StartupWMClass={APP_ID}" in content
    assert "run.sh" in content


def test_bind_shortcuts_always_called_on_new_session_and_configure_on_rebind() -> None:
    activated: list[str] = []
    changed: list[dict[str, str]] = []
    pm = PortalManager(
        on_shortcut_activated=activated.append,
        on_shortcuts_changed=changed.append,
    )

    calls: list[tuple[str, str]] = []

    async def fake_portal_request(interface, member, signature, body, options_index, timeout=120.0):
        calls.append((interface, member))
        if member == "CreateSession":
            return (0, {"session_handle": "/org/freedesktop/portal/desktop/session/1/kot_gs"})
        if member == "BindShortcuts":
            return (
                0,
                {
                    "shortcuts": [
                        ["read_zone", {"trigger_description": "Ctrl+Alt+T"}],
                        ["select_zone", {"trigger_description": "Ctrl+Alt+S"}],
                    ]
                },
            )
        if member == "ListShortcuts":
            return (
                0,
                {
                    "shortcuts": [
                        ["read_zone", {"trigger_description": "Ctrl+Alt+R"}],
                    ]
                },
            )
        return (0, {})

    fake_bus = MagicMock()
    fake_bus.call = AsyncMock(
        return_value=Message(message_type=MessageType.METHOD_RETURN, reply_serial=1, body=[])
    )
    pm._bus = fake_bus
    pm._call_portal_request = fake_portal_request  # type: ignore[method-assign]

    shortcuts = [
        ("read_zone", "Read Zone", "CTRL+ALT+t"),
        ("select_zone", "Select Zone", "CTRL+ALT+s"),
    ]

    # First registration on a new session MUST call CreateSession + BindShortcuts
    bound = asyncio.run(pm._async_register_global_shortcuts(shortcuts, force_bind_dialog=False))
    assert calls == [(SHORTCUTS_IFACE, "CreateSession"), (SHORTCUTS_IFACE, "BindShortcuts")]
    assert bound == {"read_zone": "Ctrl+Alt+T", "select_zone": "Ctrl+Alt+S"}

    # Re-opening configuration on an already-bound session MUST use ConfigureShortcuts (not BindShortcuts twice)
    updated = asyncio.run(pm._async_register_global_shortcuts(shortcuts, force_bind_dialog=True))
    assert updated == {"read_zone": "Ctrl+Alt+R"}
    cfg_msg = fake_bus.call.call_args.args[0]
    assert cfg_msg.interface == SHORTCUTS_IFACE
    assert cfg_msg.member == "ConfigureShortcuts"

    # Activated signal for this session dispatches; signal for a foreign session is ignored
    pm._handle_dbus_message(
        Message(
            message_type=MessageType.SIGNAL,
            path="/org/freedesktop/portal/desktop",
            interface=SHORTCUTS_IFACE,
            member="Activated",
            signature="osta{sv}",
            body=["/org/freedesktop/portal/desktop/session/1/kot_gs", "read_zone", 123, {}],
        )
    )
    pm._handle_dbus_message(
        Message(
            message_type=MessageType.SIGNAL,
            path="/org/freedesktop/portal/desktop",
            interface=SHORTCUTS_IFACE,
            member="Activated",
            signature="osta{sv}",
            body=["/org/freedesktop/portal/desktop/session/other/session", "select_zone", 124, {}],
        )
    )
    assert activated == ["read_zone"]

    # ShortcutsChanged signal updates live trigger descriptions
    pm._handle_dbus_message(
        Message(
            message_type=MessageType.SIGNAL,
            path="/org/freedesktop/portal/desktop",
            interface=SHORTCUTS_IFACE,
            member="ShortcutsChanged",
            signature="oa(sa{sv})",
            body=[
                "/org/freedesktop/portal/desktop/session/1/kot_gs",
                [["read_zone", {"trigger_description": Variant("s", "Ctrl+Shift+T")}]],
            ],
        )
    )
    assert changed == [{"read_zone": "Ctrl+Shift+T"}]


def test_kde_kglobalaccel_direct_binding_and_signal_dispatch() -> None:
    from kde_overlay_translator.portals import (
        KGLOBALACCEL_COMP_IFACE,
        KGLOBALACCEL_COMPONENT_ID,
        KGLOBALACCEL_IFACE,
        KGLOBALACCEL_SET_PRESENT_NO_AUTOLOADING,
    )

    activated: list[str] = []
    pm = PortalManager(on_shortcut_activated=activated.append)

    recorded_calls: list[tuple[str, list]] = []

    async def fake_call(msg: Message) -> Message:
        recorded_calls.append((msg.member or "", list(msg.body)))
        if msg.member == "setShortcut":
            # Echo back assigned keys (non-empty for first, empty for simulated conflict)
            keys = msg.body[1]
            return Message(message_type=MessageType.METHOD_RETURN, reply_serial=1, body=[keys])
        return Message(message_type=MessageType.METHOD_RETURN, reply_serial=1, body=[])

    fake_bus = MagicMock()
    fake_bus.call = fake_call
    pm._bus = fake_bus

    bound = asyncio.run(
        pm._async_register_kde_shortcuts(
            [
                ("read_zone", "Read Zone", "F8", 16777271),
                ("select_zone", "Select Zone", "", None),
            ]
        )
    )
    assert bound == {"read_zone": "F8", "select_zone": ""}
    set_calls = [body for member, body in recorded_calls if member == "setShortcut"]
    assert set_calls[0][1] == [16777271]
    assert set_calls[0][2] == KGLOBALACCEL_SET_PRESENT_NO_AUTOLOADING
    assert set_calls[1][1] == []

    # Simulate KDE KGlobalAccel globalShortcutPressed signal
    pm._handle_dbus_message(
        Message(
            message_type=MessageType.SIGNAL,
            path="/component/penguin_parser",
            interface=KGLOBALACCEL_COMP_IFACE,
            member="globalShortcutPressed",
            signature="ssx",
            body=[KGLOBALACCEL_COMPONENT_ID, "read_zone", 99999],
        )
    )
    pm._handle_dbus_message(
        Message(
            message_type=MessageType.SIGNAL,
            path="/component/other",
            interface=KGLOBALACCEL_COMP_IFACE,
            member="globalShortcutPressed",
            signature="ssx",
            body=["kwin", "Window Close", 99999],
        )
    )
    assert activated == ["read_zone"]
