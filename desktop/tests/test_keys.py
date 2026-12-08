import pytest

from wa_desktop.keys import (ComboMatcher, Combo, mac_keycode, parse_combo, shortcut_label, win_modifier_flags,
                             win_vk)


def test_parse_default_shortcuts():
    assert parse_combo("<ctrl>+<alt>+g") == Combo(frozenset({"ctrl", "alt"}), "g")
    assert parse_combo("<ctrl>+<alt>+<shift>+g") == Combo(frozenset({"ctrl", "alt", "shift"}), "g")
    assert parse_combo("Ctrl + Alt + R") == Combo(frozenset({"ctrl", "alt"}), "r")
    assert parse_combo("<cmd>+<shift>+<f5>").key == "f5"


@pytest.mark.parametrize("bad", ["", "g", "<ctrl>+<alt>", "<ctrl>+gg", "<ctrl>+<alt>+ש", "<shift>+g", "<ctrl>+<f30>"])
def test_parse_rejects(bad):
    with pytest.raises(ValueError):
        parse_combo(bad)


def test_labels_and_pynput_roundtrip():
    c = parse_combo("<ctrl>+<alt>+<shift>+g")
    assert c.label() == "Ctrl+Alt+Shift+G"
    assert c.label(mac=True) == "Control+Option+Shift+G"
    assert parse_combo(c.pynput_string()) == c
    assert shortcut_label("<ctrl>+<alt>+r") in ("Ctrl+Alt+R", "Control+Option+R")
    assert shortcut_label("garbage") == "garbage"


def test_windows_codes_are_layout_independent_vks():
    assert win_vk("g") == 0x47 and win_vk("c") == 0x43 and win_vk("v") == 0x56
    assert win_vk("5") == 0x35 and win_vk("f1") == 0x70 and win_vk("f12") == 0x7B
    # MOD_CONTROL | MOD_ALT | MOD_NOREPEAT
    assert win_modifier_flags(parse_combo("<ctrl>+<alt>+g")) == 0x0002 | 0x0001 | 0x4000


def test_mac_codes_are_key_positions():
    assert mac_keycode("g") == 5 and mac_keycode("c") == 8 and mac_keycode("v") == 9 and mac_keycode("r") == 15


def test_matcher_fires_on_release_with_exact_modifiers():
    m = ComboMatcher({"fix": (frozenset({"ctrl", "alt"}), 5), "fix_instant": (frozenset({"ctrl", "alt", "shift"}), 5)})
    m.press_modifier("ctrl"); m.press_modifier("alt"); m.press_key(5)
    assert m.release_key(5) == "fix"
    m.press_modifier("shift"); m.press_key(5)
    assert m.release_key(5) == "fix_instant"
    m.release_modifier("shift"); m.release_modifier("alt")
    m.press_key(5)  # Ctrl+G only: no shortcut
    assert m.release_key(5) is None
    m.release_modifier("ctrl")
    m.press_key(5)  # plain typing
    assert m.release_key(5) is None
