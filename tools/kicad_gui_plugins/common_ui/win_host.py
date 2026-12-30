"""Windows/Cross-Platform Floating Tool Window Ownership for KiCad IPC Plugins.

Attaches a `wx.Frame` to the active KiCad editor window via Win32 `GWLP_HWNDPARENT` so:
1. Clicking anywhere inside KiCad NEVER sends the plugin window behind KiCad.
2. Switching to another application (browser, terminal, IDE) lets that app cover both KiCad
   and the plugin cleanly (unlike raw global `wx.STAY_ON_TOP`).
3. The plugin does not clutter the Windows taskbar as a separate top-level application.
"""

from __future__ import annotations

import sys
from typing import Any

import wx


def _find_kicad_hwnd_windows(title_hints: tuple[str, ...] = ("PCB Editor", "Schematic Editor", "KiCad")) -> int:
    """Locate the best matching visible KiCad editor HWND on Windows using Win32 API."""
    if sys.platform != "win32":
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

        matches: list[tuple[int, int]] = []  # (priority, hwnd)
        fg_hwnd = user32.GetForegroundWindow()

        def _proc_basename(pid: int) -> str:
            hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not hproc:
                return ""
            try:
                buf = ctypes.create_unicode_buffer(512)
                size = wintypes.DWORD(len(buf))
                if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                    return buf.value.rsplit("\\", 1)[-1].lower()
            finally:
                kernel32.CloseHandle(hproc)
            return ""

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            exe = _proc_basename(pid.value)
            if exe not in ("kicad.exe", "pcbnew.exe", "eeschema.exe", "pl_editor.exe"):
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
            prio = 100
            for idx, hint in enumerate(title_hints):
                if hint.lower() in title.lower():
                    prio = idx
                    break
            if hwnd == fg_hwnd:
                prio -= 10
            matches.append((prio, int(hwnd)))
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        if not matches:
            return 0
        matches.sort(key=lambda x: x[0])
        return matches[0][1]
    except Exception:
        return 0


def attach_to_kicad_window(
    frame: wx.Frame,
    *,
    title_hints: tuple[str, ...] = ("PCB Editor", "Schematic Editor", "KiCad"),
    hide_from_taskbar: bool = True,
) -> dict[str, Any]:
    """Make `frame` a native owned floating tool window of the running KiCad editor on Windows.

    Must be called after the native HWND exists (e.g., right after `super().__init__` / before or right after `Show()`).
    """
    if sys.platform != "win32":
        return {"attached": False, "platform": sys.platform}
    try:
        import ctypes

        hwnd = int(frame.GetHandle())
        if not hwnd:
            return {"attached": False, "reason": "no_hwnd"}
        owner_hwnd = _find_kicad_hwnd_windows(title_hints)
        if not owner_hwnd or owner_hwnd == hwnd:
            return {"attached": False, "reason": "kicad_window_not_found"}

        user32 = ctypes.windll.user32
        GWLP_HWNDPARENT = -8
        GWL_EXSTYLE = -20
        WS_EX_APPWINDOW = 0x00040000
        WS_EX_TOOLWINDOW = 0x00000080

        if hasattr(user32, "SetWindowLongPtrW"):
            set_long = user32.SetWindowLongPtrW
            get_long = user32.GetWindowLongPtrW
            set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            set_long.restype = ctypes.c_void_p
            get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
            get_long.restype = ctypes.c_void_p
        else:
            set_long = user32.SetWindowLongW
            get_long = user32.GetWindowLongW

        # Set KiCad editor as the Win32 owner window -> stays above KiCad when clicking KiCad!
        set_long(hwnd, GWLP_HWNDPARENT, owner_hwnd)

        # Remove WS_EX_APPWINDOW so it does not appear as a separate app in the Windows taskbar
        if hide_from_taskbar:
            ex = int(get_long(hwnd, GWL_EXSTYLE) or 0)
            ex = (ex & ~WS_EX_APPWINDOW) | WS_EX_TOOLWINDOW
            set_long(hwnd, GWL_EXSTYLE, ex)

        return {"attached": True, "owner_hwnd": owner_hwnd}
    except Exception as exc:
        return {"attached": False, "error": str(exc)}


def set_always_on_top(frame: wx.Frame, enabled: bool) -> None:
    """Toggle global `wx.STAY_ON_TOP` cleanly without recreating the frame."""
    style = frame.GetWindowStyleFlag()
    if enabled:
        frame.SetWindowStyleFlag(style | wx.STAY_ON_TOP)
    else:
        frame.SetWindowStyleFlag(style & ~wx.STAY_ON_TOP)
    frame.Refresh()
