"""Test helper (Windows): a top-level multiline Win32 EDIT window. Prints its HWND, then runs a message loop.

    python win_edit_host.py            -> plain EDIT
    python win_edit_host.py qt         -> a Qt QPlainTextEdit window instead (prints the top-level HWND)
"""
import ctypes
import sys
from ctypes import wintypes


def run_edit():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32")
    kernel32 = ctypes.WinDLL("kernel32")
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
    user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.SendMessageW.restype = ctypes.c_ssize_t
    gdi32.CreateFontW.restype = wintypes.HFONT
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    WS_OVERLAPPEDWINDOW, WS_VISIBLE, WS_VSCROLL = 0x00CF0000, 0x10000000, 0x00200000
    ES_MULTILINE, ES_AUTOVSCROLL, ES_WANTRETURN = 0x0004, 0x0040, 0x1000
    hwnd = user32.CreateWindowExW(0, "EDIT", "Polish live test", WS_OVERLAPPEDWINDOW | WS_VISIBLE | WS_VSCROLL
                                  | ES_MULTILINE | ES_AUTOVSCROLL | ES_WANTRETURN,
                                  120, 120, 760, 420, None, None, kernel32.GetModuleHandleW(None), None)
    if not hwnd:
        print(f"ERROR {ctypes.get_last_error()}", flush=True)
        return 1
    font = gdi32.CreateFontW(-22, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
    user32.SendMessageW(hwnd, 0x0030, font, 1)  # WM_SETFONT
    print(int(hwnd), flush=True)
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    return 0


def run_qt():
    from PySide6.QtWidgets import QApplication, QPlainTextEdit, QVBoxLayout, QWidget
    app = QApplication(sys.argv)
    top = QWidget()  # a text box inside a window, as in a real app
    top.setWindowTitle("Polish live test (Qt)")
    ed = QPlainTextEdit(top)
    QVBoxLayout(top).addWidget(ed)
    ed.setPlainText("Hello from Qt.\nI wnat to go home.")
    top.resize(600, 300)
    top.move(150, 150)
    top.show()
    ed.setFocus()
    print(int(top.winId()), flush=True)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(run_qt() if "qt" in sys.argv[1:] else run_edit())
