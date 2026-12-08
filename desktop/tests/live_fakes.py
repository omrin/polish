"""Fakes for the live controller: a text source, the system, a clock and a check executor."""
import time
from concurrent.futures import Future

from wa_desktop.live.ports import EDIT, FocusInfo, Snapshot

OWN_PID = 4242
APP_PID = 100
HWND = 0x1000
BOUNDS = (100, 190, 1100, 1400)


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


class RealClock:
    """For tests that run the real live thread: real time, and read delays are not simulated."""

    def __call__(self):
        return time.monotonic()

    def advance(self, dt):
        pass


class FakeElement:
    def __init__(self, key, text="", **info):
        self.key = key
        self.text = text
        self.info = dict(control_type=EDIT, pid=APP_PID, exe="notepad.exe", hwnd=HWND)
        self.info.update(info)
        self.scroll_y = 0
        self.selection = None
        self.caret = 0


class FakeSource:
    """Lays text out 10 px per character and 20 px per line, starting at (100, 200)."""

    def __init__(self, clock):
        self.clock = clock
        self.elements = {}
        self.focus = None
        self.calls = []
        self.read_delay = 0.0
        self.select_result = "auto"   # "auto": the span's text; or a fixed value
        self.set_value_ok = True

    def add(self, el: FakeElement, focus=True):
        self.elements[el.key] = el
        if focus:
            self.focus = el.key
        return el

    def _info(self, el):
        return FocusInfo(handle=el.key, key=el.key, rect=BOUNDS, **el.info)

    # TextSource
    def focused(self):
        self.calls.append(("focused",))
        if self.focus is None:
            return None
        return self._info(self.elements[self.focus])

    def element_from_hwnd(self, hwnd):
        return None

    def read(self, handle, max_chars):
        self.calls.append(("read", handle))
        self.clock.advance(self.read_delay)
        text = self.elements[handle].text
        if len(text) > max_chars:
            return Snapshot("", "too_long")
        return Snapshot(text, "full")

    def bounds(self, handle):
        self.calls.append(("bounds", handle))
        return BOUNDS

    def rects(self, handle, snapshot, spans):
        self.calls.append(("rects", handle, tuple(spans)))
        top = 200 - self.elements[handle].scroll_y
        text = snapshot.text
        out = []
        for s, e in spans:
            line = text.count("\n", 0, s)
            col = s - (text.rfind("\n", 0, s) + 1)
            y = top + 20 * line
            out.append([(100 + 10 * col, y, 100 + 10 * (col + e - s), y + 16)])
        return out

    def select(self, handle, snapshot, span):
        self.calls.append(("select", handle, span))
        el = self.elements[handle]
        el.selection = span
        if self.select_result == "auto":
            return snapshot.text[span[0]:span[1]]
        return self.select_result

    def set_value(self, handle, text):
        self.calls.append(("set_value", handle, text))
        if self.set_value_ok:
            self.elements[handle].text = text
        return self.set_value_ok

    def caret(self, handle, snapshot):
        self.calls.append(("caret", handle))
        return self.elements[handle].caret

    def uia_calls(self):
        return [c for c in self.calls]


class FakeSystem:
    def __init__(self, clock):
        self.clock = clock
        self.fg = (HWND, APP_PID, "notepad.exe")
        self.last_input = clock()
        self.rects = {HWND: (0, 0, 1200, 1500)}
        self.iconic = set()
        self.locked = False

    def type(self):
        self.last_input = self.clock()

    def foreground(self):
        return self.fg

    def input_age(self):
        return self.clock() - self.last_input

    def window_rect(self, hwnd):
        return self.rects.get(hwnd)

    def is_iconic(self, hwnd):
        return hwnd in self.iconic

    def is_locked(self):
        return self.locked


class ManualExecutor:
    """Holds each check until the test finishes it."""

    def __init__(self):
        self.jobs = []

    def submit(self, fn, *args):
        fut = Future()
        self.jobs.append((fn, args, fut))
        return fut

    def run_all(self):
        jobs, self.jobs = self.jobs, []
        for fn, args, fut in jobs:
            try:
                fut.set_result(fn(*args))
            except BaseException as exc:  # noqa: BLE001
                fut.set_exception(exc)


class Recorder:
    """LiveEvents that records everything."""

    def __init__(self):
        self.events = []
        self.shown = None

    def show(self, display):
        self.events.append(("show", [(i.original, i.type) for i in display.items]))
        self.shown = display

    def hide(self):
        self.events.append(("hide",))
        self.shown = None

    def status(self, st):
        self.events.append(("status", st))

    def toast(self, msg):
        self.events.append(("toast", msg))

    def open_card(self, item, display):
        self.events.append(("card", item.original))

    def count(self, kind):
        return sum(1 for e in self.events if e[0] == kind)

    def last_status(self):
        return next((e[1] for e in reversed(self.events) if e[0] == "status"), None)
