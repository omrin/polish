"""Global hotkeys that work in any application and with any keyboard layout (Hebrew included).

- Windows: RegisterHotKey, the system's own shortcut mechanism. It matches physical keys
  (virtual-key codes), so it works whatever layout is active, and it tells us when another
  app already owns a shortcut.
- macOS: a pynput listener matched by hardware key code (key position), not by character.
- Linux: pynput's GlobalHotKeys (X11).
"""
import ctypes
import logging
import sys
import threading
import time

from PySide6.QtCore import QObject, Signal

from .keys import (WIN_MOD_VKS, ComboMatcher, mac_keycode, parse_combo, win_modifier_flags,
                   win_vk)

log = logging.getLogger(__name__)
IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012


class Win32HotkeyBackend:
    """Registers shortcuts with Windows on a dedicated thread that runs a message loop."""

    def __init__(self, combos: dict, on_trigger, on_error, user32=None, kernel32=None, sleep=time.sleep):
        self.combos = combos  # mode -> Combo
        self.on_trigger = on_trigger
        self.on_error = on_error
        self.user32 = user32
        self.kernel32 = kernel32
        self.sleep = sleep
        self.thread = None
        self.thread_id = None
        self.registered: dict = {}  # hotkey id -> mode
        self._ready = threading.Event()

    def start(self):
        self.thread = threading.Thread(target=self._run, name="polish-hotkeys", daemon=True)
        self.thread.start()
        self._ready.wait(2)

    def stop(self):
        if self.thread_id is not None:
            self.user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
        if self.thread is not None:
            self.thread.join(2)
        self.thread = None

    def _run(self):
        from ctypes import wintypes
        if self.user32 is None:
            self.user32 = ctypes.WinDLL("user32", use_last_error=True)
            self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self.user32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
            self.user32.RegisterHotKey.restype = wintypes.BOOL
            self.user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
            self.user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
            self.user32.GetMessageW.restype = wintypes.BOOL
            self.user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
            self.user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
            self.user32.GetAsyncKeyState.restype = ctypes.c_short
            self.kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        u = self.user32
        self.thread_id = self.kernel32.GetCurrentThreadId()
        try:
            for i, (mode, combo) in enumerate(self.combos.items(), start=1):
                if u.RegisterHotKey(None, i, win_modifier_flags(combo), win_vk(combo.key)):
                    self.registered[i] = mode
                else:
                    self.on_error(f"{combo.label()} is already used by another program. "
                                  "Pick a different shortcut in Polish Settings.")
            self._ready.set()
            msg = wintypes.MSG()
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in self.registered:
                    mode = self.registered[msg.wParam]
                    self._wait_for_keys_up(self.combos[mode])
                    self.on_trigger(mode)
        finally:
            for i in self.registered:
                u.UnregisterHotKey(None, i)
            self.registered.clear()
            self._ready.set()

    def _wait_for_keys_up(self, combo, timeout=1.5):
        """Let the user lift their fingers before we send Ctrl+C, so held keys can't leak into the copy
        or auto-repeat into the document."""
        vks = [win_vk(combo.key)] + [WIN_MOD_VKS[m] for m in combo.mods]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not any(self.user32.GetAsyncKeyState(vk) & 0x8000 for vk in vks):
                return
            self.sleep(0.02)


class MacHotkeyBackend:
    """pynput listener matched by key position (hardware key code), not by the typed character."""

    def __init__(self, combos: dict, on_trigger, on_error):
        self.matcher = ComboMatcher({mode: (c.mods, mac_keycode(c.key)) for mode, c in combos.items()})
        self.on_trigger = on_trigger
        self.on_error = on_error
        self.listener = None

    def _mod_name(self, key):
        from pynput.keyboard import Key
        groups = {"ctrl": (Key.ctrl, Key.ctrl_l, Key.ctrl_r), "alt": (Key.alt, Key.alt_l, Key.alt_r, Key.alt_gr),
                  "shift": (Key.shift, Key.shift_l, Key.shift_r), "cmd": (Key.cmd, Key.cmd_l, Key.cmd_r)}
        for name, keys in groups.items():
            if key in keys:
                return name
        return None

    def _on_press(self, key):
        mod = self._mod_name(key)
        if mod:
            self.matcher.press_modifier(mod)
        elif getattr(key, "vk", None) is not None:
            self.matcher.press_key(key.vk)

    def _on_release(self, key):
        mod = self._mod_name(key)
        if mod:
            self.matcher.release_modifier(mod)
        elif getattr(key, "vk", None) is not None:
            mode = self.matcher.release_key(key.vk)
            if mode:
                self.on_trigger(mode)

    def start(self):
        from pynput import keyboard
        self.listener = keyboard.Listener(on_press=self._on_press, on_release=self._on_release)
        self.listener.daemon = True
        self.listener.start()

    def stop(self):
        if self.listener is not None:
            self.listener.stop()
            self.listener = None


class PynputHotkeyBackend:
    """Linux (X11) fallback."""

    def __init__(self, combos: dict, on_trigger, on_error):
        self.mapping = {c.pynput_string(): (lambda m=mode: on_trigger(m)) for mode, c in combos.items()}
        self.listener = None

    def start(self):
        from pynput import keyboard
        self.listener = keyboard.GlobalHotKeys(self.mapping)
        self.listener.daemon = True
        self.listener.start()

    def stop(self):
        if self.listener is not None:
            self.listener.stop()
            self.listener = None


def make_backend(combos, on_trigger, on_error):
    if IS_WIN:
        return Win32HotkeyBackend(combos, on_trigger, on_error)
    if IS_MAC:
        return MacHotkeyBackend(combos, on_trigger, on_error)
    return PynputHotkeyBackend(combos, on_trigger, on_error)


class HotkeyManager(QObject):
    triggered = Signal(str)   # mode: fix | fix_instant | rephrase
    failed = Signal(str)

    def __init__(self, hotkeys: dict, parent=None):
        super().__init__(parent)
        self._backend = None
        self.start(hotkeys)

    def start(self, hotkeys: dict) -> None:
        self.stop()
        combos = {}
        for mode, text in hotkeys.items():
            if not text:
                continue
            try:
                combos[mode] = parse_combo(text)
            except ValueError as exc:
                self.failed.emit(f"Shortcut for {mode.replace('_', ' ')}: {exc}")
        try:
            # Signals are thread-safe: emitting from the hotkey thread queues the call onto the Qt thread.
            self._backend = make_backend(combos, self.triggered.emit, self.failed.emit)
            self._backend.start()
        except Exception as exc:  # no X server, missing macOS permission...
            log.exception("hotkey registration failed")
            self._backend = None
            self.failed.emit(f"Couldn't set up keyboard shortcuts: {exc}")

    def stop(self) -> None:
        if self._backend is not None:
            self._backend.stop()
            self._backend = None
