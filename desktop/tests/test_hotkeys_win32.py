"""Drives the Windows hotkey backend with a fake user32, so it runs on any OS."""
import ctypes
import threading

from wa_desktop.hotkeys import WM_HOTKEY, WM_QUIT, Win32HotkeyBackend
from wa_desktop.keys import parse_combo


class FakeUser32:
    def __init__(self, taken=()):
        self.taken = set(taken)          # (flags, vk) pairs another app owns
        self.registered = {}
        self.unregistered = []
        self.queue = []                  # (message, wParam)
        self.cv = threading.Condition()
        self.key_down_polls = 0          # GetAsyncKeyState reports "down" this many times

    def RegisterHotKey(self, hwnd, i, flags, vk):
        if (flags, vk) in self.taken:
            return 0
        self.registered[i] = (flags, vk)
        return 1

    def UnregisterHotKey(self, hwnd, i):
        self.unregistered.append(i)
        return 1

    def post(self, message, wparam=0):
        with self.cv:
            self.queue.append((message, wparam))
            self.cv.notify()

    def PostThreadMessageW(self, tid, message, wparam, lparam):
        self.post(message, wparam)
        return 1

    def GetMessageW(self, pmsg, hwnd, lo, hi):
        with self.cv:
            self.cv.wait_for(lambda: self.queue, timeout=5)
            message, wparam = self.queue.pop(0)
        msg = pmsg._obj
        msg.message, msg.wParam = message, wparam
        return 0 if message == WM_QUIT else 1

    def GetAsyncKeyState(self, vk):
        if self.key_down_polls > 0:
            self.key_down_polls -= 1
            return -32768  # high bit set: key is down
        return 0


class FakeKernel32:
    def GetCurrentThreadId(self):
        return 1234


def run_backend(user32, hotkeys):
    combos = {mode: parse_combo(text) for mode, text in hotkeys.items()}
    fired, errors, done = [], [], threading.Event()
    b = Win32HotkeyBackend(combos, lambda m: (fired.append(m), done.set()), errors.append,
                           user32=user32, kernel32=FakeKernel32(), sleep=lambda s: None)
    b.start()
    return b, fired, errors, done


DEFAULTS = {"fix": "<ctrl>+<alt>+g", "fix_instant": "<ctrl>+<alt>+<shift>+g", "rephrase": "<ctrl>+<alt>+r"}


def test_registers_physical_keys_and_dispatches():
    u = FakeUser32()
    b, fired, errors, done = run_backend(u, DEFAULTS)
    assert errors == []
    assert sorted(u.registered.values()) == sorted([(0x4003, 0x47), (0x4007, 0x47), (0x4003, 0x52)])
    rephrase_id = next(i for i, v in u.registered.items() if v == (0x4003, 0x52))
    u.key_down_polls = 3  # user still holding the keys for a moment
    u.post(WM_HOTKEY, rephrase_id)
    assert done.wait(3)
    assert fired == ["rephrase"]
    assert u.key_down_polls == 0  # waited for the keys to be released before triggering
    b.stop()
    assert sorted(u.unregistered) == sorted(u.registered)


def test_reports_shortcuts_owned_by_another_program():
    u = FakeUser32(taken={(0x4003, 0x52)})
    b, fired, errors, done = run_backend(u, DEFAULTS)
    assert len(errors) == 1 and "Ctrl+Alt+R is already used by another program" in errors[0]
    assert len(u.registered) == 2
    b.stop()


def test_ignores_unknown_hotkey_ids():
    u = FakeUser32()
    b, fired, errors, done = run_backend(u, DEFAULTS)
    u.post(WM_HOTKEY, 99)
    assert not done.wait(0.3)
    b.stop()
    assert fired == []
