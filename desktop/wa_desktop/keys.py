"""Keyboard shortcuts as physical keys, independent of the active keyboard layout.

Shortcuts are written like "<ctrl>+<alt>+g". Matching by *character* breaks when a
non-Latin layout is active (with Hebrew, the G key types "ע"), so everything here
works with virtual key codes (Windows) and hardware key codes (macOS) instead.
"""
from dataclasses import dataclass

MODIFIER_ALIASES = {
    "ctrl": "ctrl", "control": "ctrl",
    "alt": "alt", "option": "alt", "opt": "alt",
    "shift": "shift",
    "cmd": "cmd", "command": "cmd", "win": "cmd", "super": "cmd", "meta": "cmd",
}
MODIFIER_ORDER = ("ctrl", "alt", "shift", "cmd")


@dataclass(frozen=True)
class Combo:
    mods: frozenset  # subset of {"ctrl", "alt", "shift", "cmd"}
    key: str         # "a".."z", "0".."9", "f1".."f24" or "space"

    def label(self, mac: bool = False) -> str:
        names = {"ctrl": "Control" if mac else "Ctrl", "alt": "Option" if mac else "Alt",
                 "shift": "Shift", "cmd": "Cmd" if mac else "Win"}
        parts = [names[m] for m in MODIFIER_ORDER if m in self.mods]
        parts.append(self.key.upper() if len(self.key) == 1 else self.key.capitalize())
        return "+".join(parts)

    def pynput_string(self) -> str:
        return "+".join([f"<{m}>" for m in MODIFIER_ORDER if m in self.mods]
                        + [self.key if len(self.key) == 1 else f"<{self.key}>"])


def _valid_key(k: str) -> bool:
    if len(k) == 1 and (k.isascii() and k.isalnum()):
        return True
    if k == "space":
        return True
    return k.startswith("f") and k[1:].isdigit() and 1 <= int(k[1:]) <= 24


def parse_combo(text: str) -> Combo:
    """Parse "<ctrl>+<alt>+g" (also "Ctrl+Alt+G"). Raises ValueError with a readable message."""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("The shortcut is empty.")
    mods, keys = set(), []
    for token in raw.split("+"):
        t = token.strip().strip("<>").strip().lower()
        if not t:
            raise ValueError(f"\"{raw}\" isn't a valid shortcut.")
        if t in MODIFIER_ALIASES:
            mods.add(MODIFIER_ALIASES[t])
        else:
            keys.append(t)
    if len(keys) != 1:
        raise ValueError(f"\"{raw}\" needs exactly one key besides Ctrl/Alt/Shift, like <ctrl>+<alt>+g.")
    key = keys[0]
    if not _valid_key(key):
        raise ValueError(f"\"{key}\" can't be used in a shortcut. Use a letter, a digit or F1-F24.")
    if not mods & {"ctrl", "alt", "cmd"}:
        raise ValueError(f"\"{raw}\" needs Ctrl, Alt or Cmd, or it would fire while you type.")
    return Combo(frozenset(mods), key)


def shortcut_label(text: str) -> str:
    """Readable form for messages and menus: "<ctrl>+<alt>+g" -> "Ctrl+Alt+G" (macOS: "Control+Option+G")."""
    import sys
    try:
        return parse_combo(text).label(mac=sys.platform == "darwin")
    except ValueError:
        return text


# ---- Windows virtual-key codes (the same on every keyboard layout) -------------------------
WIN_MOD_FLAGS = {"alt": 0x0001, "ctrl": 0x0002, "shift": 0x0004, "cmd": 0x0008}
WIN_MOD_NOREPEAT = 0x4000
WIN_MOD_VKS = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "cmd": 0x5B}


def win_vk(key: str) -> int:
    if len(key) == 1:
        return ord(key.upper())  # VK_A..VK_Z = 'A'..'Z', VK_0..VK_9 = '0'..'9'
    if key == "space":
        return 0x20
    return 0x6F + int(key[1:])  # VK_F1 = 0x70


def win_modifier_flags(combo: Combo) -> int:
    flags = WIN_MOD_NOREPEAT
    for m in combo.mods:
        flags |= WIN_MOD_FLAGS[m]
    return flags


# ---- macOS hardware key codes (kVK_ANSI_*: the key's position, not its character) ----------
MAC_KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11,
    "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21,
    "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29, "o": 31, "u": 32, "i": 34, "p": 35,
    "l": 37, "j": 38, "k": 40, "n": 45, "m": 46, "space": 49,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111, "f13": 105, "f14": 107, "f15": 113,
    "f16": 106, "f17": 64, "f18": 79, "f19": 80, "f20": 90,
}


def mac_keycode(key: str) -> int:
    if key not in MAC_KEYCODES:
        raise ValueError(f"{key.upper()} isn't supported in shortcuts on macOS.")
    return MAC_KEYCODES[key]


class ComboMatcher:
    """Pure state machine: feed it modifier/key presses and releases, it reports which shortcut fired.

    A shortcut fires when its key is *released* after being pressed with exactly its modifiers.
    Firing on release means the key can't auto-repeat into the document while Polish copies the text.
    """

    def __init__(self, bindings: dict):
        # bindings: name -> (frozenset(mods), keycode)
        self.bindings = bindings
        self.mods: set = set()
        self.armed: dict = {}  # keycode -> name, set on a matching press

    def press_modifier(self, mod: str):
        self.mods.add(mod)

    def release_modifier(self, mod: str):
        self.mods.discard(mod)

    def press_key(self, code) -> None:
        for name, (mods, kc) in self.bindings.items():
            if kc == code and mods == frozenset(self.mods):
                self.armed[code] = name
                return
        self.armed.pop(code, None)

    def release_key(self, code):
        return self.armed.pop(code, None)
