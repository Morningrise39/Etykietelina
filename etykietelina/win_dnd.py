"""Zero-dependency Windows native Drag & Drop (WM_DROPFILES) for Tkinter."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Callable

WM_DROPFILES = 0x0233
WM_COPYDATA = 0x004A
WM_COPYGLOBALDATA = 0x0049
MSGFLT_ALLOW = 1
GWL_WNDPROC = -4

# Pointer-sized integer types safe on both 64-bit and 32-bit Windows
LONG_PTR = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t

WNDPROCTYPE = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)


def enable_windows_file_drop(
    root,
    callback: Callable[[list[str]], None],
) -> Callable[[], None]:
    """Enable native Windows Explorer file drag-and-drop onto a Tk root window.

    Returns a cleanup function that restores the original WndProc.
    No-op on non-Windows platforms.
    """
    if sys.platform != "win32":
        return lambda: None

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32

    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND

    set_wnd_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
    set_wnd_long.argtypes = [wintypes.HWND, ctypes.c_int, LONG_PTR]
    set_wnd_long.restype = LONG_PTR

    user32.CallWindowProcW.argtypes = [
        LONG_PTR,
        wintypes.HWND,
        wintypes.UINT,
        WPARAM,
        LPARAM,
    ]
    user32.CallWindowProcW.restype = LRESULT

    shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    shell32.DragAcceptFiles.restype = None

    shell32.DragQueryFileW.argtypes = [
        wintypes.HANDLE,
        wintypes.UINT,
        wintypes.LPWSTR,
        wintypes.UINT,
    ]
    shell32.DragQueryFileW.restype = wintypes.UINT

    shell32.DragFinish.argtypes = [wintypes.HANDLE]
    shell32.DragFinish.restype = None

    root.update_idletasks()
    child_hwnd = root.winfo_id()
    hwnd = user32.GetParent(child_hwnd) or child_hwnd

    shell32.DragAcceptFiles(hwnd, True)

    # Allow drag-and-drop messages across integrity levels (Windows Vista+/10/11)
    try:
        user32.ChangeWindowMessageFilterEx.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        user32.ChangeWindowMessageFilterEx.restype = wintypes.BOOL
        for m in (WM_DROPFILES, WM_COPYDATA, WM_COPYGLOBALDATA):
            user32.ChangeWindowMessageFilterEx(hwnd, m, MSGFLT_ALLOW, None)
    except Exception:
        pass

    orig_wndproc: list[int] = [0]
    restored = [False]

    def _wndproc(h: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_DROPFILES:
            hdrop = wintypes.HANDLE(wparam)
            try:
                count = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
                paths: list[str] = []
                for idx in range(count):
                    length = shell32.DragQueryFileW(hdrop, idx, None, 0)
                    buf = ctypes.create_unicode_buffer(length + 1)
                    shell32.DragQueryFileW(hdrop, idx, buf, length + 1)
                    if buf.value:
                        paths.append(buf.value)
            finally:
                shell32.DragFinish(hdrop)
            if paths:
                # Defer to Tk main loop so we never run Tk UI code inside WndProc
                root.after(0, lambda p=paths: callback(p))
            return 0
        return user32.CallWindowProcW(orig_wndproc[0], h, msg, wparam, lparam)

    c_wndproc = WNDPROCTYPE(_wndproc)
    func_ptr = ctypes.cast(c_wndproc, ctypes.c_void_p).value
    orig_wndproc[0] = set_wnd_long(hwnd, GWL_WNDPROC, func_ptr)

    # Keep a strong reference on root so GC never frees the WndProc callback
    root._dnd_wndproc_ref = c_wndproc  # type: ignore[attr-defined]

    def cleanup() -> None:
        if not restored[0] and orig_wndproc[0]:
            restored[0] = True
            try:
                set_wnd_long(hwnd, GWL_WNDPROC, orig_wndproc[0])
            except Exception:
                pass

    return cleanup
