"""Live checking against real Windows UI Automation (Windows CI; skipped elsewhere).

A child process (win_edit_host.py) owns a top-level multiline Win32 EDIT window. Text goes in with
WM_SETTEXT and the element is found with element_from_hwnd, so most checks need no keyboard focus.
All UI Automation calls run on one thread in the multithreaded apartment, as in the app.
"""
import ctypes
import os
import subprocess
import sys
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not sys.platform.startswith("win"), reason="Windows only")

HOST = Path(__file__).with_name("win_edit_host.py")
WM_SETTEXT, WM_GETTEXT, WM_GETTEXTLENGTH = 0x000C, 0x000D, 0x000E
EM_GETSEL, EM_SETSEL = 0x00B0, 0x00B1

TEXT = "Hello there, team.\r\nI wnat to go home today.\r\nשלום עולם יקר מאוד"


def note(msg):
    """Shown in the pytest warnings summary, so CI logs say what the probes saw."""
    warnings.warn(f"[live probe] {msg}", stacklevel=2)


@pytest.fixture(scope="module")
def win():
    from ctypes import wintypes
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    u.SendMessageW.restype = ctypes.c_ssize_t
    proto = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR)
    set_text_fn = proto(("SendMessageW", u))
    proto_buf = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPWSTR)
    get_text_fn = proto_buf(("SendMessageW", u))

    class W:
        user32 = u

        @staticmethod
        def set_text(hwnd, text):
            set_text_fn(hwnd, WM_SETTEXT, 0, text)

        @staticmethod
        def get_text(hwnd):
            n = u.SendMessageW(hwnd, WM_GETTEXTLENGTH, 0, 0)
            buf = ctypes.create_unicode_buffer(n + 1)
            get_text_fn(hwnd, WM_GETTEXT, n + 1, buf)
            return buf.value

        @staticmethod
        def get_sel(hwnd):
            v = u.SendMessageW(hwnd, EM_GETSEL, 0, 0)
            return v & 0xFFFF, (v >> 16) & 0xFFFF

        @staticmethod
        def set_sel(hwnd, a, b):
            u.SendMessageW(hwnd, EM_SETSEL, a, b)
    return W


@pytest.fixture(scope="module")
def mta():
    """Run calls on one MTA thread that owns every UI Automation object (like the live thread)."""
    from wa_desktop.live.uia import init_com_mta
    pool = ThreadPoolExecutor(max_workers=1, initializer=init_com_mta)

    def call(fn, *args):
        return pool.submit(fn, *args).result(timeout=30)
    yield call
    pool.shutdown(wait=True)


@pytest.fixture(scope="module")
def source(mta):
    from wa_desktop.live.uia import UiaTextSource
    return mta(UiaTextSource)


def _start_host(*args):
    proc = subprocess.Popen([sys.executable, str(HOST), *args], stdout=subprocess.PIPE, text=True)
    line = proc.stdout.readline().strip()
    if not line.isdigit():
        proc.kill()
        pytest.fail(f"test window didn't start: {line!r}")
    return proc, int(line)


@pytest.fixture
def edit(win):
    proc, hwnd = _start_host()
    time.sleep(0.3)
    yield proc, hwnd
    proc.kill()
    proc.wait(5)


def _window_rect(hwnd):
    from wa_desktop.live import win32util
    return win32util.window_rect(hwnd)


def _inside(r, outer):
    return outer[0] <= r[0] and outer[1] <= r[1] and r[2] <= outer[2] and r[3] <= outer[3]


def _center_x(rects):
    r = rects[0]
    return (r[0] + r[2]) / 2


def test_read_rects_select_and_value_fallback(edit, win, mta, source):
    from wa_desktop.live.ports import DOCUMENT, EDIT
    proc, hwnd = edit
    win.set_text(hwnd, TEXT)
    info = mta(source.element_from_hwnd, hwnd)
    # UI Automation reports a multiline Win32 EDIT as a Document.
    assert info is not None and info.control_type in (EDIT, DOCUMENT) and info.has_text, info
    assert info.pid == proc.pid and info.exe.lower().startswith("python")
    assert info.hwnd == hwnd and not info.is_password and not info.read_only
    note(f"EDIT element: exe={info.exe} value_writable={info.value_writable} rect={info.rect}")

    snap = mta(source.read, info.handle, 6000)
    assert snap.mode == "full"
    assert snap.text.replace("\r\n", "\n") == TEXT.replace("\r\n", "\n")
    note(f"EDIT GetText keeps CRLF: {chr(13) in snap.text}")

    text = snap.text
    wr = _window_rect(hwnd)
    spans = {w: (text.index(w), text.index(w) + len(w)) for w in ("wnat", "home", "שלום", "עולם", "יקר")}
    rects = dict(zip(spans, mta(source.rects, info.handle, snap, list(spans.values()))))
    for w, rs in rects.items():
        assert rs, f"no rectangle for {w!r}"
        assert all(_inside(r, wr) for r in rs), (w, rs, wr)
    note(f"rects: wnat={rects['wnat']} home={rects['home']} שלום={rects['שלום']} עולם={rects['עולם']}")
    assert _center_x(rects["wnat"]) < _center_x(rects["home"])            # LTR line: left to right
    assert _center_x(rects["שלום"]) > _center_x(rects["עולם"]) > _center_x(rects["יקר"])  # Hebrew: right to left
    assert rects["wnat"][0][1] < rects["שלום"][0][1]                       # line order

    a, b = spans["wnat"]
    selected = mta(source.select, info.handle, snap, (a, b))
    assert selected == "wnat"
    from wa_core.live import utf16_offset
    assert win.get_sel(hwnd) == (utf16_offset(text, a), utf16_offset(text, b))

    # The plain-Edit fallback: replace the whole value.
    assert info.value_writable
    new = text[:a] + "want" + text[b:]
    assert mta(source.set_value, info.handle, new)
    assert win.get_text(hwnd).replace("\r\n", "\n") == new.replace("\r\n", "\n")


def test_utf16_offsets_with_emoji(edit, win, mta, source):
    proc, hwnd = edit
    text = "😀😀 I wnat it.\r\nאני הולכת הביתה 😀 עכשיו"
    win.set_text(hwnd, text)
    info = mta(source.element_from_hwnd, hwnd)
    snap = mta(source.read, info.handle, 6000)
    t = snap.text
    from wa_core.live import utf16_offset
    words = ("wnat", "it.", "אני", "הביתה", "עכשיו")
    spans = [(t.index(w), t.index(w) + len(w)) for w in words]
    rects = mta(source.rects, info.handle, snap, spans)
    note("emoji line rects: " + ", ".join(f"{w}={r}" for w, r in zip(words, rects)))
    raw = mta(lambda: [tuple(source.range_for(snap, sp).GetBoundingRectangles()) for sp in spans])
    note("emoji line raw UIA rects: " + ", ".join(f"{w}={r}" for w, r in zip(words, raw)))
    for word, (a, b) in zip(words, spans):
        assert mta(source.select, info.handle, snap, (a, b)) == word
        assert win.get_sel(hwnd) == (utf16_offset(t, a), utf16_offset(t, b))
    for word, r in zip(words, rects):
        assert r, f"no rectangle for {word!r}"


def test_over_6000_chars_uses_visible_paragraphs(edit, win, mta, source):
    proc, hwnd = edit
    lines = [f"Line {n}: this is a fairly ordinary sentence with some words in it." for n in range(150)]
    full = "\r\n".join(lines)
    assert len(full) > 6000
    win.set_text(hwnd, full)
    info = mta(source.element_from_hwnd, hwnd)
    snap = mta(source.read, info.handle, 6000)
    note(f"over 6000: mode={snap.mode} visible_chars={len(snap.text)}")
    assert snap.mode in ("visible", "too_long")
    if snap.mode == "visible":
        assert 0 < len(snap.text) <= 6000 and snap.text.startswith("Line 0:")
        assert snap.text.replace("\r\n", "\n") in full.replace("\r\n", "\n")
        a = snap.text.index("Line 1:")
        assert mta(source.rects, info.handle, snap, [(a, a + 4)])[0]


def _try_focus(hwnd):
    from wa_desktop.platform_adapters import Win32Focus
    f = Win32Focus()
    for _ in range(10):
        f.restore(hwnd)
        time.sleep(0.1)
        if f.get_foreground() == hwnd:
            return True
    return False


def test_focused_element_and_caret(edit, win, mta, source):
    proc, hwnd = edit
    win.set_text(hwnd, TEXT)
    if not _try_focus(hwnd):
        pytest.skip("this CI desktop can't give a window keyboard focus")
    info = mta(source.focused)
    assert info is not None and info.pid == proc.pid and info.hwnd == hwnd
    assert info.key == mta(source.element_from_hwnd, hwnd).key
    snap = mta(source.read, info.handle, 6000)
    pos = snap.text.index("home")
    win.set_sel(hwnd, pos, pos)
    assert mta(source.caret, info.handle, snap) == pos


def test_overlay_is_click_through(qapp_win):
    from wa_desktop.live import win32util
    from wa_desktop.live.overlay import OverlayWindow
    from wa_desktop.live.ports import Display, DisplayItem
    ov = OverlayWindow()
    clip = (300, 300, 700, 500)
    ov.show_display(Display(clip=clip, items=[DisplayItem("1", 0, 4, "spelling", "wnat", "want", "",
                                                          rects=[(320, 320, 380, 345)])]))
    for _ in range(20):
        qapp_win.processEvents()
        time.sleep(0.02)
    try:
        hwnd = ov.hwnd
        ex = win32util.get_ex_style(hwnd)
        assert ex & win32util.OVERLAY_EX_STYLES == win32util.OVERLAY_EX_STYLES, hex(ex)
        assert ex & win32util.WS_EX_TOPMOST
        assert win32util.window_rect(hwnd) == clip
        under = win32util.window_from_point(500, 400)  # clicks at its centre go to whatever is below
        assert under != hwnd
        if under:
            assert win32util.root_window(under) != hwnd
        note(f"overlay ex-style=0x{ex:08x}, window under its centre=0x{under:x}")
    finally:
        ov.close()


@pytest.fixture(scope="module")
def qapp_win():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class _TypingSystem:
    """Real Win32 foreground/window state, but reports recent input (CI has no keyboard)."""

    def __init__(self):
        from wa_desktop.live.win32util import Win32System
        self.real = Win32System()

    def foreground(self):
        return self.real.foreground()

    def input_age(self):
        return 0.05

    def window_rect(self, hwnd):
        return self.real.window_rect(hwnd)

    def is_iconic(self, hwnd):
        return self.real.is_iconic(hwnd)

    def is_locked(self):
        return False


def test_end_to_end_live_thread_draws_underline(edit, win, qapp_win):
    """The real live thread, real UI Automation and the real overlay; only the network check is faked."""
    from wa_core.config import Config
    from wa_desktop.live.service import LiveService
    from wa_desktop.live.uia import UiaTextSource
    proc, hwnd = edit
    win.set_text(hwnd, "Hello there, team.")
    if not _try_focus(hwnd):
        pytest.skip("this CI desktop can't give a window keyboard focus")
    cfg = Config(live_enabled=True, live_consent_at="x", auth_mode="api_key", api_key="k")
    svc = LiveService(cfg, paste=lambda t, h: False, copy=lambda t: None,
                      source_factory=UiaTextSource, system_factory=_TypingSystem)
    svc.thread._check = lambda plan, c: [
        {"block": b["id"], "before": "I ", "original": "wnat", "replacement": "want", "type": "spelling",
         "explanation": "Typo."} for b in plan if "wnat" in b["text"]]
    shown = []
    svc.thread.show_display.connect(shown.append)
    svc.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline:
            qapp_win.processEvents()
            time.sleep(0.05)
        win.set_text(hwnd, "Hello there, team.\r\nI wnat to go home today.")
        deadline = time.time() + 10
        while time.time() < deadline and not shown:
            qapp_win.processEvents()
            time.sleep(0.05)
        assert shown, f"no underline; status={svc.status}"
        item = shown[-1].items[0]
        assert item.original == "wnat" and item.rects
        assert _inside(item.rects[0], _window_rect(hwnd))
        assert svc.overlay.isVisible()
        note(f"end-to-end: underline at {item.rects}, overlay at {shown[-1].clip}, status={svc.status.tooltip()}")
    finally:
        svc.stop()


@pytest.mark.xfail(strict=False, reason="probe: Qt's UI Automation support varies by version")
def test_probe_qt_plaintextedit(mta, source):
    proc, hwnd = _start_host("qt")
    try:
        time.sleep(1.5)
        info = mta(source.element_from_hwnd, hwnd)
        note(f"Qt probe: control={info and info.control_type} has_text={info and info.has_text} "
             f"exe={info and info.exe}")
        assert info is not None and info.has_text
        snap = mta(source.read, info.handle, 6000)
        note(f"Qt probe: read {snap.mode} {snap.text!r}")
        assert "wnat" in snap.text
        a = snap.text.index("wnat")
        rects = mta(source.rects, info.handle, snap, [(a, a + 4)])[0]
        note(f"Qt probe: rects={rects}")
        el = info.handle.el
        note(f"Qt probe: ControlType={mta(lambda: el.CurrentControlType)} "
             f"LocalizedControlType={mta(lambda: el.CurrentLocalizedControlType)!r} "
             f"ClassName={mta(lambda: el.CurrentClassName)!r}")
        if _try_focus(hwnd):
            focused = mta(source.focused)
            note(f"Qt probe: focused element control={focused and focused.control_type} "
                 f"has_text={focused and focused.has_text} (live checking needs edit/document)")
        assert rects
    finally:
        proc.kill()


@pytest.mark.xfail(strict=False, reason="probe: Notepad differs across Windows versions (classic Edit vs WinUI)")
def test_probe_notepad(mta, source):
    from wa_desktop.live import win32util
    proc = subprocess.Popen(["notepad.exe"])
    try:
        hwnd = 0
        deadline = time.time() + 10
        find = ctypes.windll.user32.FindWindowW
        find.restype = ctypes.c_void_p
        while time.time() < deadline and not hwnd:
            hwnd = find("Notepad", None) or 0
            time.sleep(0.2)
        note(f"Notepad probe: window=0x{hwnd or 0:x}")
        assert hwnd
        info = mta(source.element_from_hwnd, hwnd)
        note(f"Notepad probe: control={info and info.control_type} has_text={info and info.has_text} "
             f"exe={info and info.exe} value_writable={info and info.value_writable}")
        assert info is not None and info.has_text
        wrote = mta(source.set_value, info.handle, "I wnat to go home.")
        note(f"Notepad probe: SetValue worked={wrote}")
        snap = mta(source.read, info.handle, 6000)
        note(f"Notepad probe: read {snap.mode} {snap.text!r}")
        assert "wnat" in snap.text
        a = snap.text.index("wnat")
        rects = mta(source.rects, info.handle, snap, [(a, a + 4)])[0]
        note(f"Notepad probe: rects={rects} window={win32util.window_rect(hwnd)}")
        assert rects
    finally:
        subprocess.run(["taskkill", "/F", "/IM", "notepad.exe"], capture_output=True)
        proc.kill()


def test_uia_selftest_runs():
    out = []
    from wa_desktop.live import uia
    code = None

    def run():
        nonlocal code
        code = uia.selftest(out.append)
    import threading
    t = threading.Thread(target=run)
    t.start()
    t.join(30)
    assert code == 0, out
    assert out[0].startswith("OK ")
    note(out[0])


def test_polish_main_selftest_flag(tmp_path):
    """polish_main.py --uia-selftest <file> runs before Qt and writes OK."""
    out = tmp_path / "selftest.txt"
    root = Path(__file__).resolve().parent.parent
    res = subprocess.run([sys.executable, str(root / "polish_main.py"), "--uia-selftest", str(out)],
                         cwd=root, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, (res.stdout, res.stderr, out.read_text() if out.exists() else "")
    assert out.read_text(encoding="utf-8").startswith("OK ")


@pytest.mark.skipif(not (os.environ.get("POLISH_TEST_FREEZE") or os.environ.get("GITHUB_ACTIONS")),
                    reason="set POLISH_TEST_FREEZE=1 to build with PyInstaller")
def test_frozen_app_selftest(tmp_path):
    """Builds the app with PyInstaller and runs Polish.exe --uia-selftest (slow; release.yml does this too)."""
    root = Path(__file__).resolve().parent.parent
    subprocess.run([sys.executable, "-c", "import comtypes.client as c; c.GetModule('UIAutomationCore.dll')"],
                   check=True, cwd=root)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", str(tmp_path / "dist"),
                    "--workpath", str(tmp_path / "build"), "polish.spec"], check=True, cwd=root, timeout=900)
    exe = tmp_path / "dist" / "Polish" / "Polish.exe"
    out = tmp_path / "selftest.txt"
    res = subprocess.run([str(exe), "--uia-selftest", str(out)], timeout=120)
    text = out.read_text(encoding="utf-8") if out.exists() else ""
    note(f"frozen selftest: exit={res.returncode} {text.strip()}")
    assert res.returncode == 0 and text.startswith("OK "), text
