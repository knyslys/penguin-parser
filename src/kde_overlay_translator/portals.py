"""Background D-Bus XDG Desktop Portal integration for KDE Plasma 6 Wayland.

Handles:
- org.freedesktop.portal.GlobalShortcuts (native KDE global hotkeys while in games)
- org.freedesktop.portal.ScreenCast (one-time permission + restore_token -> PipeWire fd + node_id)
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus

from . import APP_ID, APP_NAME

log = logging.getLogger(__name__)

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
REGISTRY_IFACE = "org.freedesktop.host.portal.Registry"
REQUEST_IFACE = "org.freedesktop.portal.Request"
SCREENCAST_IFACE = "org.freedesktop.portal.ScreenCast"
SHORTCUTS_IFACE = "org.freedesktop.portal.GlobalShortcuts"

KGLOBALACCEL_BUS = "org.kde.kglobalaccel"
KGLOBALACCEL_PATH = "/kglobalaccel"
KGLOBALACCEL_IFACE = "org.kde.KGlobalAccel"
KGLOBALACCEL_COMP_IFACE = "org.kde.kglobalaccel.Component"
KGLOBALACCEL_COMPONENT_ID = "penguin-parser"
KGLOBALACCEL_SET_PRESENT_NO_AUTOLOADING = 6  # SetPresent (0x02) | NoAutoloading (0x04)


class PortalError(RuntimeError):
    """Raised when an XDG Desktop Portal call fails or is cancelled."""


@dataclass
class ScreenCastInfo:
    pw_fd: int
    node_id: int
    restore_token: str
    session_handle: str
    width: int = 0
    height: int = 0


def _unwrap_variant(val: Any) -> Any:
    if isinstance(val, Variant):
        return _unwrap_variant(val.value)
    if isinstance(val, dict):
        return {k: _unwrap_variant(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [_unwrap_variant(v) for v in val]
    return val


def ensure_desktop_entry() -> None:
    """Install user .desktop file matching APP_ID when running outside Flatpak."""
    from pathlib import Path

    if Path("/.flatpak-info").is_file():
        return

    apps_dir = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "applications"
    desktop_file = apps_dir / f"{APP_ID}.desktop"
    pkg_dir = Path(__file__).resolve().parent
    project_root = pkg_dir.parents[1]
    run_sh = project_root / "run.sh"
    exec_cmd = str(run_sh) if run_sh.is_file() else "penguin-parser"

    icon_candidates = [
        pkg_dir / "assets" / "icons" / "256x256" / f"{APP_ID}.png",
        project_root / "penguin_parser_icon",
    ]
    icon_entry = next((str(p) for p in icon_candidates if p.is_file()), APP_ID)

    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        "Comment=Wayland KDE Plasma 6 game overlay translator with Tesseract OCR and Antigravity/ChatGPT LLMs\n"
        f"Exec={exec_cmd}\n"
        f"Icon={icon_entry}\n"
        "Terminal=false\n"
        "Categories=Utility;Game;Translation;\n"
        f"StartupWMClass={APP_ID}\n"
    )
    try:
        apps_dir.mkdir(parents=True, exist_ok=True)
        if not desktop_file.is_file() or desktop_file.read_text(encoding="utf-8", errors="ignore") != content:
            desktop_file.write_text(content, encoding="utf-8")
    except OSError as exc:
        log.debug("Could not write user desktop entry %s: %s", desktop_file, exc)


class PortalManager:
    """Runs an asyncio D-Bus loop in a daemon thread to talk to KDE's xdg-desktop-portal."""

    def __init__(
        self,
        on_shortcut_activated: Callable[[str], None] | None = None,
        on_shortcuts_changed: Callable[[dict[str, str]], None] | None = None,
    ) -> None:
        self._on_shortcut = on_shortcut_activated
        self._on_shortcuts_changed = on_shortcuts_changed
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._bus: MessageBus | None = None
        self._pending_requests: dict[str, asyncio.Future[tuple[int, dict[str, Any]]]] = {}
        self._shortcuts_session: str | None = None
        self._shortcuts_bound: bool = False
        self._screencast_session: str | None = None
        self._start_error: str = ""

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_loop, name="kot-portals", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=4.0)

    def stop(self) -> None:
        loop = self._loop
        if loop and loop.is_running():
            try:
                fut = asyncio.run_coroutine_threadsafe(self._async_shutdown(), loop)
                fut.result(timeout=2.0)
            except Exception:
                pass
            loop.call_soon_threadsafe(loop.stop)
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._async_connect())
        except Exception as exc:
            self._start_error = str(exc)
            log.warning("Could not connect to session D-Bus for XDG Portals: %s", exc)
        finally:
            self._ready.set()

        if self._bus is not None:
            try:
                loop.run_forever()
            finally:
                loop.close()

    async def _async_connect(self) -> None:
        ensure_desktop_entry()
        bus = await MessageBus(negotiate_unix_fd=True).connect()
        self._bus = bus
        bus.add_message_handler(self._handle_dbus_message)

        # Register unsandboxed app_id BEFORE any portal calls so KDE Plasma associates
        # GlobalShortcuts and ScreenCast sessions consistently with our application.
        try:
            reg_reply = await bus.call(
                Message(
                    destination=PORTAL_BUS,
                    path=PORTAL_PATH,
                    interface=REGISTRY_IFACE,
                    member="Register",
                    signature="sa{sv}",
                    body=[APP_ID, {}],
                )
            )
            if reg_reply.message_type == MessageType.ERROR:
                log.debug("Portal Registry.Register notice: %s %s", reg_reply.error_name, reg_reply.body)
            else:
                log.info("Registered app_id '%s' with xdg-desktop-portal Registry", APP_ID)
        except Exception as exc:
            log.debug("Portal Registry.Register skipped: %s", exc)

        # Subscribe explicitly to Portal Request::Response, GlobalShortcuts, and KDE KGlobalAccel signals
        for rule in (
            f"type='signal',interface='{REQUEST_IFACE}',member='Response'",
            f"type='signal',interface='{SHORTCUTS_IFACE}',member='Activated'",
            f"type='signal',interface='{SHORTCUTS_IFACE}',member='ShortcutsChanged'",
            f"type='signal',interface='{KGLOBALACCEL_COMP_IFACE}',member='globalShortcutPressed'",
        ):
            await bus.call(
                Message(
                    destination="org.freedesktop.DBus",
                    path="/org/freedesktop/DBus",
                    interface="org.freedesktop.DBus",
                    member="AddMatch",
                    signature="s",
                    body=[rule],
                )
            )

    async def _async_shutdown(self) -> None:
        if self._bus is None:
            return
        for session_path in (self._screencast_session, self._shortcuts_session):
            if session_path:
                try:
                    await self._bus.call(
                        Message(
                            destination=PORTAL_BUS,
                            path=session_path,
                            interface="org.freedesktop.portal.Session",
                            member="Close",
                        )
                    )
                except Exception:
                    pass
        try:
            self._bus.disconnect()
        except Exception:
            pass
        self._bus = None

    def _handle_dbus_message(self, msg: Message) -> bool:
        if msg.message_type != MessageType.SIGNAL:
            return False

        if msg.interface == REQUEST_IFACE and msg.member == "Response":
            fut = self._pending_requests.pop(msg.path, None)
            if fut and not fut.done():
                code = int(msg.body[0]) if msg.body else 2
                results = _unwrap_variant(msg.body[1]) if len(msg.body) > 1 else {}
                fut.set_result((code, results))
            return False

        if msg.interface == KGLOBALACCEL_COMP_IFACE and msg.member == "globalShortcutPressed":
            if len(msg.body) >= 2 and str(msg.body[0]) == KGLOBALACCEL_COMPONENT_ID:
                shortcut_id = str(msg.body[1])
                log.info("KGlobalAccel shortcut pressed: %s", shortcut_id)
                if self._on_shortcut:
                    try:
                        self._on_shortcut(shortcut_id)
                    except Exception as exc:
                        log.exception("KGlobalAccel handler failed for %s: %s", shortcut_id, exc)
            return False

        if msg.interface == SHORTCUTS_IFACE and msg.member == "Activated":
            if len(msg.body) >= 2:
                session_path = str(msg.body[0])
                shortcut_id = str(msg.body[1])
                if self._shortcuts_session and session_path != self._shortcuts_session:
                    return False
                log.info("GlobalShortcut activated: %s", shortcut_id)
                if self._on_shortcut:
                    try:
                        self._on_shortcut(shortcut_id)
                    except Exception as exc:
                        log.exception("Shortcut handler failed for %s: %s", shortcut_id, exc)
            return False

        if msg.interface == SHORTCUTS_IFACE and msg.member == "ShortcutsChanged":
            if len(msg.body) >= 2:
                session_path = str(msg.body[0])
                if self._shortcuts_session and session_path != self._shortcuts_session:
                    return False
                raw_shortcuts = _unwrap_variant(msg.body[1])
                updated: dict[str, str] = {}
                for entry in raw_shortcuts or []:
                    if len(entry) >= 2:
                        sid, props = entry[0], entry[1]
                        updated[str(sid)] = str(props.get("trigger_description", "")) if isinstance(props, dict) else ""
                log.info("GlobalShortcuts updated by KDE: %s", updated)
                if self._on_shortcuts_changed:
                    try:
                        self._on_shortcuts_changed(updated)
                    except Exception as exc:
                        log.exception("ShortcutsChanged handler failed: %s", exc)
            return False

        return False

    def _expected_request_path(self, handle_token: str) -> str:
        assert self._bus is not None
        unique = (self._bus.unique_name or "").lstrip(":").replace(".", "_")
        return f"/org/freedesktop/portal/desktop/request/{unique}/{handle_token}"

    async def _call_portal_request(
        self,
        interface: str,
        member: str,
        signature: str,
        body: list[Any],
        options_index: int,
        timeout: float = 120.0,
    ) -> tuple[int, dict[str, Any]]:
        if self._bus is None:
            raise PortalError(self._start_error or "D-Bus session bus is not connected.")

        token = f"kot_{uuid.uuid4().hex[:12]}"
        options: dict[str, Variant] = dict(body[options_index])
        options["handle_token"] = Variant("s", token)
        body = list(body)
        body[options_index] = options

        req_path = self._expected_request_path(token)
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[int, dict[str, Any]]] = loop.create_future()
        self._pending_requests[req_path] = fut

        try:
            reply = await self._bus.call(
                Message(
                    destination=PORTAL_BUS,
                    path=PORTAL_PATH,
                    interface=interface,
                    member=member,
                    signature=signature,
                    body=body,
                )
            )
            if reply.message_type == MessageType.ERROR:
                self._pending_requests.pop(req_path, None)
                raise PortalError(f"{interface}.{member} failed: {reply.error_name}: {reply.body}")

            actual_path = reply.body[0] if reply.body else req_path
            if actual_path != req_path:
                self._pending_requests.pop(req_path, None)
                self._pending_requests[actual_path] = fut

            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending_requests.pop(req_path, None)

    def _run_coro(self, coro: Any, timeout: float = 125.0) -> Any:
        if not self._loop or not self._loop.is_running() or self._bus is None:
            coro.close()
            raise PortalError(self._start_error or "XDG Desktop Portal D-Bus connection is not available.")
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=timeout)

    # ------------------------------------------------------------------
    # Native KDE KGlobalAccel Direct Binding (No KDE Popup Needed)
    # ------------------------------------------------------------------

    def register_kde_shortcuts(
        self,
        shortcuts: list[tuple[str, str, str, int | None]],
    ) -> dict[str, str]:
        """Bind global shortcuts directly via KDE Plasma's `org.kde.kglobalaccel` D-Bus daemon.

        `shortcuts` is a list of `(shortcut_id, description, display_trigger, qt_keycode)`.
        Returns a mapping of `shortcut_id -> active_display_trigger` (or conflict notice).
        """
        return self._run_coro(self._async_register_kde_shortcuts(shortcuts), timeout=15.0)

    async def _async_register_kde_shortcuts(
        self,
        shortcuts: list[tuple[str, str, str, int | None]],
    ) -> dict[str, str]:
        if self._bus is None:
            raise PortalError(self._start_error or "D-Bus session bus is not connected.")

        # Close any Portal GlobalShortcuts session so KDE doesn't double-fire shortcuts
        if self._shortcuts_session:
            await self._async_close_shortcuts_session()

        bound: dict[str, str] = {}
        for sid, desc, display_trigger, keycode in shortcuts:
            action_id = [KGLOBALACCEL_COMPONENT_ID, sid, APP_NAME, desc]
            reg_reply = await self._bus.call(
                Message(
                    destination=KGLOBALACCEL_BUS,
                    path=KGLOBALACCEL_PATH,
                    interface=KGLOBALACCEL_IFACE,
                    member="doRegister",
                    signature="as",
                    body=[action_id],
                )
            )
            if reg_reply.message_type == MessageType.ERROR:
                raise PortalError(f"KGlobalAccel.doRegister failed: {reg_reply.error_name}: {reg_reply.body}")

            keys = [int(keycode)] if keycode is not None else []
            set_reply = await self._bus.call(
                Message(
                    destination=KGLOBALACCEL_BUS,
                    path=KGLOBALACCEL_PATH,
                    interface=KGLOBALACCEL_IFACE,
                    member="setShortcut",
                    signature="asaiu",
                    body=[action_id, keys, KGLOBALACCEL_SET_PRESENT_NO_AUTOLOADING],
                )
            )
            if set_reply.message_type == MessageType.ERROR:
                raise PortalError(f"KGlobalAccel.setShortcut failed: {set_reply.error_name}: {set_reply.body}")

            assigned_keys = set_reply.body[0] if set_reply.body else []
            if not keys:
                bound[sid] = ""
            elif assigned_keys and any(int(k) != 0 for k in assigned_keys):
                bound[sid] = display_trigger
            else:
                bound[sid] = f"{display_trigger} (in use)"

        log.info("KGlobalAccel shortcuts active: %s", bound)
        return bound

    # ------------------------------------------------------------------
    # GlobalShortcuts Portal (Fallback for non-KDE compositors)
    # ------------------------------------------------------------------

    def register_global_shortcuts(
        self,
        shortcuts: list[tuple[str, str, str]],
        *,
        force_bind_dialog: bool = False,
    ) -> dict[str, str]:
        """Register shortcuts via KDE's XDG GlobalShortcuts portal.

        `shortcuts` is a list of `(shortcut_id, description, preferred_trigger)`.
        Returns a mapping of `shortcut_id -> trigger_description`.
        """
        return self._run_coro(
            self._async_register_global_shortcuts(shortcuts, force_bind_dialog=force_bind_dialog),
            timeout=90.0,
        )

    def configure_global_shortcuts(self) -> None:
        """Open KDE's native GlobalShortcuts configuration UI (Portal v2 ConfigureShortcuts)."""
        self._run_coro(self._async_configure_global_shortcuts(), timeout=30.0)

    async def _async_configure_global_shortcuts(self) -> None:
        if self._bus is None or not self._shortcuts_session:
            raise PortalError("GlobalShortcuts session is not active yet.")
        reply = await self._bus.call(
            Message(
                destination=PORTAL_BUS,
                path=PORTAL_PATH,
                interface=SHORTCUTS_IFACE,
                member="ConfigureShortcuts",
                signature="osa{sv}",
                body=[self._shortcuts_session, "", {}],
            )
        )
        if reply.message_type == MessageType.ERROR:
            raise PortalError(f"ConfigureShortcuts failed: {reply.error_name}: {reply.body}")

    async def _async_register_global_shortcuts(
        self,
        shortcuts: list[tuple[str, str, str]],
        *,
        force_bind_dialog: bool = False,
    ) -> dict[str, str]:
        # If already bound in this session and user asked to reconfigure, use v2 ConfigureShortcuts
        # (calling BindShortcuts twice on the same session violates the XDG spec and fails).
        if force_bind_dialog and self._shortcuts_session and self._shortcuts_bound:
            try:
                await self._async_configure_global_shortcuts()
                return await self._async_list_shortcuts()
            except PortalError as exc:
                log.debug("ConfigureShortcuts unavailable (%s); recreating session to rebind.", exc)
                await self._async_close_shortcuts_session()

        if not self._shortcuts_session:
            sess_tok = f"kot_gs_{uuid.uuid4().hex[:8]}"
            code, res = await self._call_portal_request(
                SHORTCUTS_IFACE,
                "CreateSession",
                "a{sv}",
                [{"session_handle_token": Variant("s", sess_tok)}],
                options_index=0,
                timeout=15.0,
            )
            if code != 0 or "session_handle" not in res:
                raise PortalError(f"GlobalShortcuts.CreateSession failed (code={code}).")
            self._shortcuts_session = str(res["session_handle"])
            self._shortcuts_bound = False

        # Per XDG GlobalShortcuts spec: BindShortcuts MUST be called on every new session
        # to activate shortcut listeners for this session (ListShortcuts before BindShortcuts
        # only reports shortcuts from a previous session without activating them!).
        if not self._shortcuts_bound:
            payload = [
                [
                    sid,
                    {
                        "description": Variant("s", desc),
                        "preferred_trigger": Variant("s", trigger),
                    },
                ]
                for sid, desc, trigger in shortcuts
            ]
            code, res = await self._call_portal_request(
                SHORTCUTS_IFACE,
                "BindShortcuts",
                "oa(sa{sv})sa{sv}",
                [self._shortcuts_session, payload, "", {}],
                options_index=3,
                timeout=90.0,
            )
            if code != 0:
                raise PortalError(f"GlobalShortcuts.BindShortcuts cancelled or failed (code={code}).")
            self._shortcuts_bound = True

            bound: dict[str, str] = {}
            for entry in res.get("shortcuts", []):
                if len(entry) >= 2:
                    sid, props = entry[0], entry[1]
                    bound[str(sid)] = str(props.get("trigger_description", "")) if isinstance(props, dict) else ""
            log.info("GlobalShortcuts bound for session %s: %s", self._shortcuts_session, bound)
            return bound

        return await self._async_list_shortcuts()

    async def _async_list_shortcuts(self) -> dict[str, str]:
        if not self._shortcuts_session:
            return {}
        code, res = await self._call_portal_request(
            SHORTCUTS_IFACE,
            "ListShortcuts",
            "oa{sv}",
            [self._shortcuts_session, {}],
            options_index=1,
            timeout=15.0,
        )
        listed: dict[str, str] = {}
        if code == 0 and "shortcuts" in res:
            for entry in res["shortcuts"]:
                if len(entry) >= 2:
                    sid, props = entry[0], entry[1]
                    listed[str(sid)] = str(props.get("trigger_description", "")) if isinstance(props, dict) else ""
        return listed

    async def _async_close_shortcuts_session(self) -> None:
        if self._bus and self._shortcuts_session:
            try:
                await self._bus.call(
                    Message(
                        destination=PORTAL_BUS,
                        path=self._shortcuts_session,
                        interface="org.freedesktop.portal.Session",
                        member="Close",
                    )
                )
            except Exception:
                pass
        self._shortcuts_session = None
        self._shortcuts_bound = False

    # ------------------------------------------------------------------
    # ScreenCast Portal
    # ------------------------------------------------------------------

    def start_screencast(self, restore_token: str = "") -> ScreenCastInfo:
        """Open a KDE ScreenCast Portal session and return PipeWire fd + node_id + restore_token."""
        return self._run_coro(self._async_start_screencast(restore_token=restore_token), timeout=120.0)

    async def _async_start_screencast(self, restore_token: str = "") -> ScreenCastInfo:
        assert self._bus is not None
        # Close any previous ScreenCast session cleanly
        if self._screencast_session:
            try:
                await self._bus.call(
                    Message(
                        destination=PORTAL_BUS,
                        path=self._screencast_session,
                        interface="org.freedesktop.portal.Session",
                        member="Close",
                    )
                )
            except Exception:
                pass
            self._screencast_session = None

        sess_tok = f"kot_sc_{uuid.uuid4().hex[:8]}"
        code, res = await self._call_portal_request(
            SCREENCAST_IFACE,
            "CreateSession",
            "a{sv}",
            [{"session_handle_token": Variant("s", sess_tok)}],
            options_index=0,
            timeout=15.0,
        )
        if code != 0 or "session_handle" not in res:
            raise PortalError(f"ScreenCast.CreateSession failed (code={code}).")
        session_handle = str(res["session_handle"])
        self._screencast_session = session_handle

        select_opts: dict[str, Variant] = {
            "types": Variant("u", 3),  # 1=Monitor | 2=Window
            "multiple": Variant("b", False),
            "cursor_mode": Variant("u", 1),  # 1=Hidden (don't pollute OCR with mouse cursor)
            "persist_mode": Variant("u", 2),  # 2=Persist until explicitly revoked
        }
        if restore_token.strip():
            select_opts["restore_token"] = Variant("s", restore_token.strip())

        code, _ = await self._call_portal_request(
            SCREENCAST_IFACE,
            "SelectSources",
            "oa{sv}",
            [session_handle, select_opts],
            options_index=1,
            timeout=30.0,
        )
        if code != 0:
            raise PortalError(f"ScreenCast.SelectSources failed or cancelled (code={code}).")

        code, res = await self._call_portal_request(
            SCREENCAST_IFACE,
            "Start",
            "osa{sv}",
            [session_handle, "", {}],
            options_index=2,
            timeout=120.0,
        )
        if code != 0:
            raise PortalError("Screen capture permission dialog was cancelled.")

        streams = res.get("streams") or []
        if not streams:
            raise PortalError("ScreenCast Portal returned no video streams.")

        node_id = int(streams[0][0])
        props = streams[0][1] if len(streams[0]) > 1 and isinstance(streams[0][1], dict) else {}
        size = props.get("size")
        width, height = (int(size[0]), int(size[1])) if isinstance(size, (list, tuple)) and len(size) == 2 else (0, 0)
        new_token = str(res.get("restore_token", "")) or restore_token

        reply = await self._bus.call(
            Message(
                destination=PORTAL_BUS,
                path=PORTAL_PATH,
                interface=SCREENCAST_IFACE,
                member="OpenPipeWireRemote",
                signature="oa{sv}",
                body=[session_handle, {}],
            )
        )
        if reply.message_type == MessageType.ERROR:
            raise PortalError(f"OpenPipeWireRemote failed: {reply.error_name}: {reply.body}")
        if not reply.unix_fds:
            raise PortalError("OpenPipeWireRemote did not return a PipeWire file descriptor.")

        pw_fd = os.dup(reply.unix_fds[0])
        # Close the original fd handed to us by dbus_next after duping
        for fd in reply.unix_fds:
            try:
                os.close(fd)
            except OSError:
                pass

        return ScreenCastInfo(
            pw_fd=pw_fd,
            node_id=node_id,
            restore_token=new_token,
            session_handle=session_handle,
            width=width,
            height=height,
        )
