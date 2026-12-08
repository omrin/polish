"""Small Win32 helpers over ctypes (Windows only; import lazily)."""
import ctypes
import os
from ctypes import wintypes
from functools import lru_cache

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
OVERLAY_EX_STYLES = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW

HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x4, 0x10, 0x40
SWP_FRAMECHANGED = 0x20
GA_ROOT = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetLastInputInfo.argtypes = (ctypes.POINTER(LASTINPUTINFO),)
user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
user32.IsIconic.argtypes = (wintypes.HWND,)
user32.IsWindow.argtypes = (wintypes.HWND,)
user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetAncestor.restype = wintypes.HWND
user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, wintypes.UINT)
user32.WindowFromPoint.argtypes = (wintypes.POINT,)
user32.WindowFromPoint.restype = wintypes.HWND
if hasattr(user32, "GetWindowLongPtrW"):
    _get_long = user32.GetWindowLongPtrW
    _set_long = user32.SetWindowLongPtrW
else:  # 32-bit Python
    _get_long = user32.GetWindowLongW
    _set_long = user32.SetWindowLongW
_get_long.argtypes = (wintypes.HWND, ctypes.c_int)
_get_long.restype = ctypes.c_ssize_t
_set_long.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
_set_long.restype = ctypes.c_ssize_t
kernel32.GetTickCount.restype = wintypes.DWORD
kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD))
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)


def foreground_hwnd() -> int:
    return user32.GetForegroundWindow() or 0


def window_pid(hwnd) -> int:
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


@lru_cache(maxsize=256)
def _exe_name(pid: int) -> str:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return ""
        return os.path.basename(buf.value)
    finally:
        kernel32.CloseHandle(h)


def exe_name(pid: int) -> str:
    return _exe_name(pid) if pid else ""


def input_age() -> float:
    """Seconds since the last keyboard or mouse input in this session."""
    info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0


def cursor_pos():
    pt = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        return None
    return (pt.x, pt.y)


def window_rect(hwnd):
    r = wintypes.RECT()
    if not hwnd or not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return (r.left, r.top, r.right, r.bottom)


def is_iconic(hwnd) -> bool:
    return bool(user32.IsIconic(hwnd))


def root_window(hwnd) -> int:
    return user32.GetAncestor(hwnd, GA_ROOT) or hwnd


def window_from_point(x, y) -> int:
    return user32.WindowFromPoint(wintypes.POINT(int(x), int(y))) or 0


def get_ex_style(hwnd) -> int:
    return _get_long(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF


def add_ex_style(hwnd, flags: int) -> None:
    _set_long(hwnd, GWL_EXSTYLE, get_ex_style(hwnd) | flags)
    user32.SetWindowPos(hwnd, None, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)


def place_topmost(hwnd, x, y, w, h, show=True) -> bool:
    """Move and size a window in physical pixels, above other windows, without activating it."""
    flags = SWP_NOACTIVATE | (SWP_SHOWWINDOW if show else 0)
    return bool(user32.SetWindowPos(hwnd, HWND_TOPMOST, int(x), int(y), int(w), int(h), flags))


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


user32.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
user32.MonitorFromPoint.restype = wintypes.HMONITOR
user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MONITORINFO))


def work_area(x, y):
    """The work area (physical px) of the monitor at a point."""
    mon = user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)  # MONITOR_DEFAULTTONEAREST
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if not mon or not user32.GetMonitorInfoW(mon, ctypes.byref(info)):
        return None
    r = info.rcWork
    return (r.left, r.top, r.right, r.bottom)


LOCK_APPS = {"lockapp.exe", "logonui.exe"}


class Win32System:
    """SystemPort for the live controller."""

    def foreground(self):
        hwnd = foreground_hwnd()
        pid = window_pid(hwnd) if hwnd else 0
        return hwnd, pid, exe_name(pid)

    def input_age(self) -> float:
        return input_age()

    def window_rect(self, hwnd):
        return window_rect(hwnd)

    def is_iconic(self, hwnd) -> bool:
        return is_iconic(hwnd)

    def is_locked(self) -> bool:
        hwnd = foreground_hwnd()
        if not hwnd:
            return True
        return exe_name(window_pid(hwnd)).lower() in LOCK_APPS
