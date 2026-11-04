"""Runtime Blender window inventory and explicit Windows OS restore/focus.

RNA pointers are ephemeral handles, not persistent identifiers.  A command must
resolve one against the current WindowManager inventory before using it.
"""

import os
import sys

from . import core


def runtime_id(item):
    return "0x%x" % item.as_pointer()


def _windows(context):
    manager = getattr(context, "window_manager", None)
    return list(manager.windows) if manager is not None else []


def resolve_window(context, identifier):
    if not isinstance(identifier, str):
        core.fail("schema", "window_id must be a runtime ID from window.inspect")
    for window in _windows(context):
        if runtime_id(window) == identifier:
            return window
    core.fail("stale_window", "Blender window ID is no longer active; inspect again")


def _os_windows():
    """Enumerate only this process's top-level GHOST windows; no focus change."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetForegroundWindow.restype = wintypes.HWND
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value != os.getpid() or user32.GetWindow(hwnd, 4):  # GW_OWNER
            return True
        klass = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, klass, len(klass))
        if klass.value != "GHOST_WindowClass":
            return True
        length = min(user32.GetWindowTextLengthW(hwnd), 1024)
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, len(title))
        found.append({"hwnd": "0x%x" % hwnd, "title": title.value,
                      "visible": bool(user32.IsWindowVisible(hwnd)),
                      "minimized": bool(user32.IsIconic(hwnd)),
                      "foreground": hwnd == user32.GetForegroundWindow(),
                      "pid": pid.value, "class": klass.value})
        return True

    if not user32.EnumWindows(visit, 0):
        core.fail("os_window", "Win32 window enumeration failed")
    return found


def inspect(context):
    from . import view
    return {"pid": os.getpid(), "platform": sys.platform,
            "blender_windows": view.inspect(context)["windows"],
            "os_windows": _os_windows(),
            "mapping": "OS HWND and bpy Window IDs cannot be paired reliably by standard Blender API"}


def restore(hwnd=None):
    """Restore a verified window owned by this Blender process, then request focus."""
    if sys.platform != "win32":
        core.fail("unsupported_platform", "OS window restore is supported on Windows only")
    candidates = _os_windows()
    if hwnd is None:
        if len(candidates) != 1:
            core.fail("ambiguous_window", "Pass an HWND from window.inspect when there is not exactly one Blender OS window")
        item = candidates[0]
    else:
        if not isinstance(hwnd, str) or not hwnd.startswith("0x"):
            core.fail("schema", "hwnd must be a hex ID from window.inspect")
        item = next((entry for entry in candidates if entry["hwnd"] == hwnd), None)
        if item is None:
            core.fail("stale_window", "HWND is not a current top-level Blender window owned by this process")
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    handle = int(item["hwnd"], 16)
    if not user32.IsWindow(handle):
        core.fail("stale_window", "HWND disappeared before restore")
    pid = wintypes.DWORD()
    klass = ctypes.create_unicode_buffer(256)
    user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
    user32.GetClassNameW(handle, klass, len(klass))
    if pid.value != os.getpid() or klass.value != "GHOST_WindowClass":
        core.fail("stale_window", "HWND ownership changed before restore")
    if item["minimized"] or not item["visible"]:
        user32.ShowWindow(handle, 9 if item["minimized"] else 5)  # SW_RESTORE / SW_SHOW
    focus_request_accepted = bool(user32.SetForegroundWindow(handle))
    current = next((entry for entry in _os_windows() if entry["hwnd"] == item["hwnd"]), None)
    if current is None:
        core.fail("stale_window", "HWND disappeared during restore")
    return {"hwnd": item["hwnd"], "pid": os.getpid(),
            "restore_succeeded": current["visible"] and not current["minimized"],
            "focus_requested": True,
            "focus_request_accepted": focus_request_accepted,
            "foreground": current["foreground"], "minimized": current["minimized"],
            "visible": current["visible"]}
