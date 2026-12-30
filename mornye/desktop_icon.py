"""Download progress on the desktop window's icon.

A bar on the Dock tile (macOS), the taskbar button's progress (Windows), or
the Unity LauncherEntry signal that Ubuntu's dock, KDE Plasma and others
listen for (Linux). What is shown is decided by core/desktop_progress.py,
whose one thread makes every call here.
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import sys
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Any

from .core.desktop_progress import Adapter, ProgressTracker
from .desktop_branding import _native_hwnd

logger = logging.getLogger(__name__)


class DockIcon:
    """macOS. AppKit is only touched on the main thread, never waited for."""

    def __init__(self, appkit: Any = None, call_after: Any = None) -> None:
        self._appkit = appkit
        self._call_after = call_after
        self._view: Any = None
        self._previous: Any = None
        self._error: Exception | None = None

    def open(self) -> None:
        if self._appkit is None:
            import AppKit

            self._appkit = AppKit
        if self._call_after is None:
            from PyObjCTools import AppHelper

            self._call_after = AppHelper.callAfter

    def show(self, state: str, percent: int) -> bool:
        if self._error is not None:
            raise self._error
        self._call_after(self._apply, state, percent)
        return True

    def close(self) -> None:
        pass

    def _apply(self, state: str, percent: int) -> None:
        """On the main thread; a failure is raised by the next show()."""
        if self._error is not None:
            return
        tile = None
        try:
            tile = self._appkit.NSApplication.sharedApplication().dockTile()
            if state == "none":
                self._restore(tile)
                return
            size = tile.size()
            image = self._draw(size.width, size.height, state, percent)
            if self._view is None:
                view = self._appkit.NSImageView.alloc().initWithFrame_(
                    ((0, 0), (size.width, size.height))
                )
                view.setImage_(image)
                self._previous = tile.contentView()
                tile.setContentView_(view)
                self._view = view
            else:
                self._view.setImage_(image)
            tile.display()
        except Exception as exc:
            self._error = exc
            logger.debug("Could not draw on the Dock icon", exc_info=True)
            with contextlib.suppress(Exception):
                self._restore(tile)

    def _restore(self, tile: Any) -> None:
        if self._view is None:
            return
        tile.setContentView_(self._previous)
        tile.display()
        self._view = self._previous = None

    def _draw(self, width: float, height: float, state: str, percent: int) -> Any:
        appkit = self._appkit
        image = appkit.NSImage.alloc().initWithSize_((width, height))
        image.lockFocus()
        try:
            icon = appkit.NSApplication.sharedApplication().applicationIconImage()
            icon.drawInRect_(((0, 0), (width, height)))
            thick = height * 0.055
            x, y, long = width * 0.2, height * 0.16, width * 0.6
            pill = appkit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_
            appkit.NSColor.blackColor().colorWithAlphaComponent_(0.6).setFill()
            pill(((x, y), (long, thick)), thick / 2, thick / 2).fill()
            inset = thick * 0.18
            inner = thick - 2 * inset
            filled = max(inner, (long - 2 * inset) * percent / 100)
            color = {
                "paused": appkit.NSColor.systemGrayColor,
                "failing": appkit.NSColor.systemRedColor,
            }.get(state, appkit.NSColor.whiteColor)
            color().setFill()
            rect = ((x + inset, y + inset), (filled, inner))
            pill(rect, inner / 2, inner / 2).fill()
        finally:
            image.unlockFocus()
        return image


#: WINFUNCTYPE exists only on Windows; the tests build a fake vtable elsewhere.
_FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)

_CLSID_TASKBAR_LIST = uuid.UUID("56FDF344-FD6D-11D0-958A-006097C9A090")
_IID_TASKBAR_LIST3 = uuid.UUID("EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF")
# ITaskbarList3: method numbers in its vtable, and TBPFLAG values.
_RELEASE, _HR_INIT, _SET_VALUE, _SET_STATE = 2, 3, 9, 10
_TBPF = {"none": 0, "running": 2, "failing": 4, "paused": 8}
_GUID = ctypes.c_ubyte * 16


class TaskbarIcon:
    """Windows: ITaskbarList3, all of it on the one thread that opened it."""

    def __init__(self, window: Any, ole32: Any = None) -> None:
        self._window = window
        self._ole32 = ole32
        self._taskbar: ctypes.c_void_p | None = None
        self._initialised = False
        self._hwnd = 0

    def open(self) -> None:
        if self._ole32 is None:
            self._ole32 = getattr(ctypes, "windll").ole32
        ole32 = self._ole32
        ole32.CoInitialize.argtypes = [ctypes.c_void_p]
        ole32.CoInitialize.restype = ctypes.c_long
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None
        ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(_GUID),
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        ole32.CoCreateInstance.restype = ctypes.c_long
        _check(ole32.CoInitialize(None))
        self._initialised = True
        try:
            taskbar = ctypes.c_void_p()
            clsid = _GUID.from_buffer_copy(_CLSID_TASKBAR_LIST.bytes_le)
            iid = _GUID.from_buffer_copy(_IID_TASKBAR_LIST3.bytes_le)
            _check(
                ole32.CoCreateInstance(
                    ctypes.byref(clsid),
                    None,
                    1,  # CLSCTX_INPROC_SERVER
                    ctypes.byref(iid),
                    ctypes.byref(taskbar),
                )
            )
            self._taskbar = taskbar
            _check(self._call(_HR_INIT))
        except Exception:
            self.close()
            raise

    def show(self, state: str, percent: int) -> bool:
        self._hwnd = self._hwnd or _native_hwnd(self._window)
        if not self._hwnd:
            return state == "none"
        # The value alone would mean the normal state, so the state goes last.
        if state != "none":
            _check(
                self._call(
                    _SET_VALUE,
                    (wintypes.HWND, self._hwnd),
                    (ctypes.c_ulonglong, percent),
                    (ctypes.c_ulonglong, 100),
                )
            )
        _check(
            self._call(
                _SET_STATE,
                (wintypes.HWND, self._hwnd),
                (ctypes.c_int, _TBPF[state]),
            )
        )
        return True

    def close(self) -> None:
        if self._taskbar is not None:
            if self._hwnd:  # a bar left behind by a failed call
                with contextlib.suppress(Exception):
                    self._call(
                        _SET_STATE,
                        (wintypes.HWND, self._hwnd),
                        (ctypes.c_int, _TBPF["none"]),
                    )
            self._call(_RELEASE)
            self._taskbar = None
        if self._initialised:
            self._ole32.CoUninitialize()
            self._initialised = False

    def _call(self, index: int, *args: tuple[Any, Any]) -> int:
        assert self._taskbar is not None
        vtable = ctypes.cast(
            self._taskbar, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
        ).contents
        types = [kind for kind, _ in args]
        method = _FUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(vtable[index])
        return method(self._taskbar, *(value for _, value in args))


def _check(hresult: int) -> None:
    if hresult < 0:
        raise OSError(f"HRESULT 0x{hresult & 0xFFFFFFFF:08X}")


def _desktop_entry() -> str:
    """The name of the .desktop file the docks know this app by."""
    flatpak = os.environ.get("FLATPAK_ID")
    if not flatpak and Path("/.flatpak-info").exists():
        flatpak = "app.mornye.Mornye"
    return f"{flatpak or 'mornye'}.desktop"


class LauncherIcon:
    """Linux: com.canonical.Unity.LauncherEntry, over the session bus."""

    def __init__(self) -> None:
        self._connection: Any = None

    def open(self) -> None:
        from jeepney.io.blocking import open_dbus_connection

        self._connection = open_dbus_connection(bus="SESSION", auth_timeout=1.0)

    def show(self, state: str, percent: int) -> bool:
        from jeepney import DBusAddress, new_signal

        source = DBusAddress(
            "/com/canonical/unity/launcherentry/mornye",
            interface="com.canonical.Unity.LauncherEntry",
        )
        properties = {
            "progress": ("d", percent / 100),
            "progress-visible": ("b", state != "none"),
        }
        self._connection.send(
            new_signal(
                source,
                "Update",
                "sa{sv}",
                (f"application://{_desktop_entry()}", properties),
            )
        )
        return True

    def close(self) -> None:
        if self._connection is not None:
            with contextlib.suppress(Exception):  # a bar left by a failed send
                self.show("none", 0)
            self._connection.close()


def _adapter(window: Any, platform: str) -> Adapter | None:
    if platform == "darwin":
        return DockIcon()
    if platform == "win32":
        return TaskbarIcon(window)
    if platform.startswith("linux"):
        return LauncherIcon()
    return None


def start_desktop_progress(
    queue: Any, window: Any, *, owner: str = "", platform: str | None = None
) -> ProgressTracker | None:
    """For the desktop window only. Never raises."""
    try:
        adapter = _adapter(window, platform or sys.platform)
        if adapter is None:
            return None
        tracker = ProgressTracker(queue, adapter, owner=owner)
        tracker.start()
        return tracker
    except Exception:
        logger.debug("Could not start the icon progress", exc_info=True)
        return None
