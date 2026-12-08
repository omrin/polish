"""Real Windows checks (run on a Windows CI machine; skipped elsewhere).

Reproduces the reported bug: with the Hebrew keyboard layout active, shortcuts must still fire
and Ctrl+C / Ctrl+V must still be real key presses.
"""
import ctypes
import sys
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(not sys.platform.startswith("win"), reason="Windows only")

KEYEVENTF_KEYUP = 0x0002
VK_CONTROL, VK_MENU = 0x11, 0x12
KLF_ACTIVATE = 0x00000001
HEBREW = "0000040D"


@pytest.fixture
def hebrew_layout():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.LoadKeyboardLayoutW.restype = ctypes.c_void_p
    user32.ActivateKeyboardLayout.argtypes = (ctypes.c_void_p, ctypes.c_uint)
    user32.ActivateKeyboardLayout.restype = ctypes.c_void_p
    hkl = user32.LoadKeyboardLayoutW(HEBREW, KLF_ACTIVATE)
    assert hkl, "couldn't load the Hebrew layout"
    previous = user32.ActivateKeyboardLayout(hkl, 0)
    yield user32
    if previous:
        user32.ActivateKeyboardLayout(previous, 0)


def _tap(user32, vks):
    for vk in vks:
        user32.keybd_event(vk, 0, 0, 0)
        time.sleep(0.02)
    for vk in reversed(vks):
        user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.02)


def test_hebrew_layout_has_no_latin_c(hebrew_layout):
    """Why the old code failed: there is no key that types 'c' in Hebrew, so pynput typed it as text."""
    hebrew_layout.VkKeyScanW.argtypes = (ctypes.c_wchar,)
    hebrew_layout.VkKeyScanW.restype = ctypes.c_short
    assert hebrew_layout.VkKeyScanW("c") == -1


def test_shortcut_fires_with_hebrew_layout(hebrew_layout):
    from wa_desktop.hotkeys import Win32HotkeyBackend
    from wa_desktop.keys import parse_combo

    fired, errors, done = [], [], threading.Event()
    combos = {"fix": parse_combo("<ctrl>+<alt>+g"), "rephrase": parse_combo("<ctrl>+<alt>+r")}
    backend = Win32HotkeyBackend(combos, lambda m: (fired.append(m), done.set()), errors.append)
    backend.start()
    try:
        assert errors == [], errors
        _tap(hebrew_layout, [VK_CONTROL, VK_MENU, ord("G")])
        assert done.wait(5), "Ctrl+Alt+G didn't fire with the Hebrew layout active"
        assert fired == ["fix"]
        done.clear()
        _tap(hebrew_layout, [VK_CONTROL, VK_MENU, ord("R")])
        assert done.wait(5)
        assert fired == ["fix", "rephrase"]
    finally:
        backend.stop()


def test_copy_paste_keys_work_with_hebrew_layout(hebrew_layout):
    """PynputKeyboard.copy() must copy the selection even when the layout has no Latin letters."""
    from PySide6.QtWidgets import QApplication, QLineEdit

    from wa_desktop.platform_adapters import PynputKeyboard, PyperclipClipboard

    app = QApplication.instance() or QApplication([])
    field = QLineEdit("שלום עולם hello")
    field.show()
    field.raise_()
    field.activateWindow()
    deadline = time.time() + 5
    while time.time() < deadline and not field.hasFocus():
        app.processEvents()
        field.activateWindow()
        field.setFocus()
        time.sleep(0.05)
    if not field.hasFocus():
        pytest.skip("this CI desktop can't give a window keyboard focus")
    field.selectAll()
    clipboard = PyperclipClipboard()
    clipboard.set("before")
    kb = PynputKeyboard()
    kb.copy()
    for _ in range(40):
        app.processEvents()
        time.sleep(0.025)
    assert clipboard.get() == "שלום עולם hello"

    clipboard.set("pasted!")
    field.selectAll()
    kb.paste()
    for _ in range(40):
        app.processEvents()
        time.sleep(0.025)
    assert field.text() == "pasted!"
    field.close()
