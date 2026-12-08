"""The live controller with a fake text source, a fake clock and a fake checker (runs on any OS)."""
import pytest

from live_fakes import (APP_PID, HWND, OWN_PID, FakeClock, FakeElement, FakeSource, FakeSystem,
                        ManualExecutor, Recorder)
from wa_core import live as core
from wa_core.config import Config
from wa_core.errors import ApiNetwork, NoCredits, SignedOut
from wa_desktop.live import geometry
from wa_desktop.live.controller import LiveController, LiveStatus
from wa_desktop.live.ports import DOCUMENT, OTHER, DisplayItem

RULES = {"wnat": ("want", "spelling"), "teh": ("the", "spelling"), "very very": ("very", "style"),
         "תלמידים הלך": ("תלמידים הלכו", "grammar")}


class Checker:
    def __init__(self, rules=RULES, error=None):
        self.rules = rules
        self.calls = []
        self.error = error

    def __call__(self, plan, cfg):
        self.calls.append([b["text"] for b in plan])
        if self.error:
            raise self.error
        out = []
        for b in plan:
            for orig, (rep, typ) in self.rules.items():
                i = b["text"].find(orig)
                if i >= 0:
                    out.append({"block": b["id"], "before": b["text"][max(0, i - 20):i], "original": orig,
                                "replacement": rep, "type": typ, "explanation": "Fix it."})
        return out


class H:
    """Harness: ticks every 200 ms on a fake clock."""

    def __init__(self, text="Dear team,\nThanks for the update on the plan.", cfg=None, executor=None,
                 checker=None, **elinfo):
        self.clock = FakeClock()
        self.src = FakeSource(self.clock)
        self.sys = FakeSystem(self.clock)
        self.el = self.src.add(FakeElement("e1", text, **elinfo))
        self.checker = checker or Checker()
        self.ev = Recorder()
        self.pasted = []
        self.copied = []
        self.cfg = cfg or Config(live_enabled=True, live_consent_at="x")
        self.c = LiveController(self.src, self.sys, self.checker, self.cfg, self.ev, clock=self.clock,
                                wall=lambda: 1_000_000.0, executor=executor, own_pid=OWN_PID,
                                paste=lambda text, hwnd: self.pasted.append((text, hwnd)) or True,
                                copy=self.copied.append)

    def run(self, seconds, typing=False):
        for _ in range(int(round(seconds / 0.2))):
            self.clock.advance(0.2)
            if typing:
                self.sys.type()
            self.c.tick()

    def type_text(self, text, seconds=0.4):
        self.el.text = text
        self.sys.type()
        self.run(seconds, typing=True)

    def reads(self):
        return sum(1 for c in self.src.calls if c[0] == "read")


def test_debounce_one_second_after_last_change():
    h = H()
    h.run(0.6, typing=True)  # focus + baseline
    assert h.checker.calls == []
    h.el.text += "\nI wnat to go home now."
    for _ in range(10):  # keep typing for 2 s (the text changes every tick)
        h.el.text += " x"
        h.sys.type()
        h.run(0.2, typing=True)
    assert h.checker.calls == []
    h.run(0.8)
    assert h.checker.calls == []
    h.run(0.6)
    assert len(h.checker.calls) == 1
    assert h.checker.calls[0] == ["I wnat to go home now." + " x" * 10]


def test_baseline_text_is_not_sent_only_changed_paragraphs():
    h = H("First paragraph with teh typo.\nSecond paragraph is fine here.")
    h.run(3, typing=True)
    h.run(3)
    assert h.checker.calls == []  # text that was there when focused isn't checked
    h.type_text("First paragraph with teh typo.\nSecond paragraph is wnat here.")
    h.run(2)
    assert h.checker.calls == [["Second paragraph is wnat here."]]
    assert h.ev.shown is not None and [i.original for i in h.ev.shown.items] == ["wnat"]


def test_cache_hit_for_unchanged_and_repeated_paragraphs():
    h = H("Hello there my friend.")
    h.run(0.6, typing=True)
    h.type_text("Hello there my friend.\nI wnat this one checked.")
    h.run(2)
    assert len(h.checker.calls) == 1
    # Edit a different paragraph: only it is sent; the cached one keeps its underline.
    h.type_text("Hello there my good friend.\nI wnat this one checked.")
    h.run(2)
    assert h.checker.calls[1] == ["Hello there my good friend."]
    assert [i.original for i in h.ev.shown.items] == ["wnat"]
    # Change a paragraph, then change it back to text that was checked before: no request for that.
    h.type_text("Hello there my good friend.\nI wnat this one checked!")
    h.run(2)
    assert len(h.checker.calls) == 3
    h.type_text("Hello there my good friend.\nI wnat this one checked.")
    h.run(2)
    assert len(h.checker.calls) == 3
    assert [i.original for i in h.ev.shown.items] == ["wnat"]


def test_request_caps_six_blocks():
    h = H("Start here please.")
    h.run(0.6, typing=True)
    paras = [f"Paragraph number {n} is here." for n in range(9)]
    h.type_text("Start here please.\n" + "\n".join(paras))
    h.run(1.2)
    assert len(h.checker.calls[0]) == 6
    h.run(0.4)
    assert len(h.checker.calls) == 2 and len(h.checker.calls[1]) == 3


def test_rate_cap_ten_per_minute():
    h = H("Start here please.")
    h.run(0.6, typing=True)
    for n in range(14):
        h.type_text(f"Start here please.\nThis is change number {n} now.")
        h.run(1.4)
    assert len(h.checker.calls) == 10
    assert h.c.status.kind == "rate"
    h.run(60)
    assert len(h.checker.calls) == 11


def test_one_request_at_a_time_and_stale_results_cached_not_drawn():
    ex = ManualExecutor()
    h = H("Start here please.", executor=ex)
    h.run(0.6, typing=True)
    h.type_text("Start here please.\nI wnat to go.")
    h.run(1.2)
    assert len(ex.jobs) == 1
    h.type_text("Start here please.\nI wnat to go now.")  # changes while the first check is out
    h.run(2)
    assert len(ex.jobs) == 1  # still only one in flight
    shows = h.ev.count("show")
    ex.run_all()
    h.run(0.2)
    assert h.ev.count("show") == shows  # stale: not drawn
    assert h.c.cache.has(core.cache_key(h.cfg, "I wnat to go."))  # ...but cached
    h.run(0.4)
    assert len(ex.jobs) == 1  # the newer text goes out next
    ex.run_all()
    h.run(0.2)
    assert [i.original for i in h.ev.shown.items] == ["wnat"]


def test_hide_on_text_change_then_redraw_with_carry_over():
    h = H("Start here please.")
    h.run(0.6, typing=True)
    h.type_text("Start here please.\nI wnat to go home today.")
    h.run(2)
    assert h.ev.shown is not None
    hides = h.ev.count("hide")
    h.el.text = "Start here please.\nI wnat to go home today and"
    h.sys.type()
    h.run(0.2, typing=True)
    assert h.ev.count("hide") == hides + 1 and h.ev.shown is None
    h.run(0.4)  # text stable for 300 ms: the untouched issue is carried over and redrawn before the check
    assert h.ev.shown is not None and [i.original for i in h.ev.shown.items] == ["wnat"]
    item = h.ev.shown.items[0]
    assert h.el.text[item.start:item.end] == "wnat"


def test_carry_over_across_several_edits_before_a_redraw():
    h = H("Start here please.")
    h.run(0.6, typing=True)
    h.type_text("Start here please.\nI wnat to go home today.")
    h.run(2)
    base = "Start here please.\n"
    for prefix in ("O", "Oh", "Oh,", "Oh, "):  # typed before the issue, one snapshot each, no pause
        h.el.text = base + prefix + "I wnat to go home today."
        h.sys.type()
        h.run(0.2, typing=True)
    h.run(0.8, typing=True)
    assert len(h.checker.calls) == 1  # redrawn from the carried-over issue, before any new check
    assert h.ev.shown is not None
    item = h.ev.shown.items[0]
    assert h.el.text[item.start:item.end] == "wnat"


def test_hide_on_focus_change():
    h = H("Start here please.")
    h.run(0.6, typing=True)
    h.type_text("Start here please.\nI wnat to go.")
    h.run(2)
    assert h.ev.shown is not None
    h.src.add(FakeElement("e2", "Another box"))
    h.sys.type()
    h.run(0.6, typing=True)
    assert h.ev.shown is None and h.c.target.key == "e2"


def test_hide_on_foreground_change_and_window_move():
    h = H("Start here please.")
    h.run(0.6, typing=True)
    h.type_text("Start here please.\nI wnat to go.")
    h.run(2)
    assert h.ev.shown is not None
    h.sys.rects[HWND] = (50, 50, 1250, 850)
    h.sys.type()
    h.run(0.2, typing=True)
    assert h.ev.shown is None
    h.run(0.6, typing=True)  # still for 300 ms: drawn again
    assert h.ev.shown is not None
    h.sys.iconic.add(HWND)
    h.run(0.2, typing=True)
    assert h.ev.shown is None
    h.sys.iconic.clear()
    h.run(0.6, typing=True)
    assert h.ev.shown is not None
    h.sys.fg = (0x2000, 555, "OUTLOOK.EXE")
    h.run(0.2, typing=True)
    assert h.ev.shown is None and h.c.last_app == "OUTLOOK.EXE"


def test_own_window_in_front_keeps_state_and_reads_nothing():
    h = H("Start here please.")
    h.run(0.6, typing=True)
    h.src.calls.clear()
    h.sys.fg = (0x3000, OWN_PID, "Polish.exe")
    h.run(2, typing=True)
    assert h.src.calls == [] and h.c.target is not None and h.c.last_app == "notepad.exe"


def test_password_field_never_read():
    h = H("secret password", is_password=True)
    h.run(3, typing=True)
    assert h.reads() == 0 and ("focused",) in h.src.calls
    assert h.c.status.kind == "password"


def test_excluded_app_never_queried_or_read():
    h = H("Some text in a browser.")
    h.sys.fg = (HWND, APP_PID, "CHROME.EXE")
    h.run(3, typing=True)
    assert h.src.calls == []
    assert h.c.status.kind == "excluded" and "CHROME.EXE" in h.c.status.text()


def test_excluded_by_element_process_too():
    h = H("Some text.", exe="KeePass.exe")
    h.run(3, typing=True)
    assert h.reads() == 0


def test_unsupported_control_and_read_only():
    h = H("x", control_type=OTHER)
    h.run(2, typing=True)
    assert h.reads() == 0 and h.c.status.kind == "unsupported"
    assert h.c.status.tooltip() == ("Polish - Live checking isn't available in this app - "
                                    "select text and press Ctrl+Alt+G")
    h = H("x", control_type=DOCUMENT, read_only=True)
    h.run(2, typing=True)
    assert h.reads() == 0


def test_over_6000_chars_reports_too_long_and_sends_nothing():
    h = H("word " * 1300)
    h.run(3, typing=True)
    h.run(2)
    assert h.checker.calls == [] and h.ev.shown is None
    assert h.c.status.kind == "too_long"
    assert h.c.read_interval == 2.0


def test_idle_means_zero_reads():
    h = H("Start here please.")
    h.run(0.6, typing=True)
    h.type_text("Start here please.\nI wnat to go.")
    h.run(3)  # check done and drawn while idle
    assert h.ev.shown is not None
    h.src.calls.clear()
    h.run(60)
    assert h.src.calls == []
    h.sys.locked = True
    h.sys.type()
    h.run(5, typing=True)
    assert h.src.calls == []


def test_backoff_and_disable_slow_element():
    h = H("Start here please.")
    h.run(0.6, typing=True)
    h.src.read_delay = 0.2
    h.run(0.6, typing=True)
    assert h.c.read_interval > 0.3
    before = h.reads()
    h.run(4, typing=True)
    slow_reads = h.reads() - before
    assert slow_reads < 4 * 5 / 1.5  # far fewer than one read per tick
    h.src.read_delay = 0.6
    h.run(30, typing=True)
    assert "e1" in h.c.disabled and h.c.status.kind == "slow"
    n = h.reads()
    h.run(10, typing=True)
    assert h.reads() == n


def test_errors_are_silent_and_retry_later():
    chk = Checker(error=ApiNetwork())
    h = H("Start here please.", checker=chk)
    h.run(0.6, typing=True)
    h.type_text("Start here please.\nI wnat to go.")
    h.run(2)
    assert len(chk.calls) == 1 and h.c.status.kind == "error"
    assert not any(e[0] == "toast" for e in h.ev.events)
    h.run(10)
    assert len(chk.calls) == 1
    chk.error = None
    h.run(15)
    assert len(chk.calls) == 2 and h.ev.shown is not None


@pytest.mark.parametrize("err,text", [(NoCredits(), "paused: out of credits"),
                                      (SignedOut(), "paused: sign in to Polish")])
def test_no_credits_or_signed_out_pause(err, text):
    chk = Checker(error=err)
    h = H("Start here please.", checker=chk)
    h.run(0.6, typing=True)
    h.type_text("Start here please.\nI wnat to go.")
    h.run(2)
    assert h.c.status.text() == text
    h.src.calls.clear()
    h.type_text("Start here please.\nI wnat to go there.")
    h.run(5)
    assert h.src.calls == [] and len(chk.calls) == 1
    chk.error = None
    h.c.resume()
    h.sys.type()
    h.run(3, typing=True)
    h.run(2)
    assert len(chk.calls) == 2


def test_pause_for_an_hour():
    h = H("Start here please.", cfg=Config(live_enabled=True, live_consent_at="x", live_paused_until=1_000_100.0))
    h.run(3, typing=True)
    assert h.src.calls == [] and h.c.status.kind == "paused"


def _ready(h, text="Start here please.\nI wnat to go."):
    h.run(0.6, typing=True)
    h.type_text(text)
    h.run(2)
    return h.ev.shown.items[0]


def test_apply_pastes_over_verified_selection():
    h = H("Start here please.")
    item = _ready(h)
    assert h.c.apply(item) == "pasted"
    assert h.pasted == [("want", HWND)]
    sel = h.el.selection
    assert h.el.text[sel[0]:sel[1]] == "wnat"


def test_apply_relocates_after_edits_elsewhere():
    h = H("Start here please.")
    item = _ready(h)
    h.el.text = "Oh. " + h.el.text  # text moved since the underline was drawn
    assert h.c.apply(item) == "pasted"
    sel = h.el.selection
    assert h.el.text[sel[0]:sel[1]] == "wnat"


def test_apply_falls_back_to_set_value_then_copy():
    h = H("Start here please.", value_writable=True)
    item = _ready(h)
    h.src.select_result = "something else"  # the app didn't select what we asked for
    assert h.c.apply(item) == "set_value"
    assert h.el.text == "Start here please.\nI want to go."

    h = H("Start here please.")
    item = _ready(h)
    h.src.select_result = None
    assert h.c.apply(item) == "copied"
    assert h.copied == ["want"] and ("toast", "Copied - press Ctrl+V") in h.ev.events

    h = H("Start here please.")
    item = _ready(h)
    h.el.text = "Everything was rewritten."
    assert h.c.apply(item) == "copied"


def test_dismiss_hides_issue_for_the_session():
    h = H("Start here please.")
    _ready(h, "Start here please.\nI wnat to fix teh thing.")
    items = h.ev.shown.items
    assert [i.original for i in items] == ["wnat", "teh"]
    h.c.dismiss(items[0])
    assert [i.original for i in h.ev.shown.items] == ["teh"]
    h.type_text("Start here please.\nYou wnat to fix teh thing.")
    h.run(2)
    assert [i.original for i in h.ev.shown.items] == ["teh"]  # same type|original|replacement stays ignored


def test_next_issue_after_caret():
    h = H("Start here please.")
    _ready(h, "Start here please.\nI wnat to fix teh thing.")
    h.el.caret = h.el.text.index("to fix")
    assert h.c.next_issue().original == "teh"
    h.el.caret = len(h.el.text)
    assert h.c.next_issue().original == "wnat"  # wraps


def test_max_40_issues_shown():
    h = H("Start here please.")
    h.run(0.6, typing=True)
    text = "Start here please.\n" + "\n".join(["I wnat it, teh end, very very good."] * 1)
    text += "\n" + "\n".join(f"Line {n}: wnat teh very very" for n in range(20))
    h.type_text(text)
    h.run(8)
    assert len(h.ev.shown.items) == 40


def test_red_and_blue_and_status_counts():
    h = H("Start here please.")
    _ready(h, "Start here please.\nI wnat it to be very very good.")
    items = h.ev.shown.items
    assert [(i.type, i.red) for i in items] == [("spelling", True), ("style", False)]
    st = h.c.status
    assert st.tooltip() == "Polish - Live: 1 spelling/grammar, 1 style (notepad.exe)"
    assert LiveStatus("ok", exe="OUTLOOK.EXE").tooltip() == "Polish - Live: no issues (OUTLOOK.EXE)"
    assert LiveStatus("ok", exe="OUTLOOK.EXE", red=2, blue=1).text() == "2 spelling/grammar, 1 style (OUTLOOK.EXE)"


def test_scroll_probe_hides_then_redraws_when_two_probes_agree():
    h = H("Start here please.")
    _ready(h)
    first = h.ev.shown.items[0].rects
    h.el.scroll_y = 10  # the app scrolled; the text did not change
    h.sys.type()
    h.run(0.2, typing=True)
    assert h.ev.shown is None
    h.run(0.4, typing=True)
    assert h.ev.shown is not None
    moved = h.ev.shown.items[0].rects
    assert moved[0][1] == first[0][1] - 10


def test_emoji_and_hebrew_spans_are_code_points():
    h = H("Start here please.")
    _ready(h, "Start here please.\n😀😀 I wnat it.\nה תלמידים הלך הביתה מוקדם.")
    items = h.ev.shown.items
    text = h.el.text
    assert [text[i.start:i.end] for i in items] == ["wnat", "תלמידים הלך"]
    i = items[0]
    assert core.utf16_offset(text, i.start) == i.start + 2  # two astral emoji before it
    assert core.utf16_offset(text, items[1].start) == items[1].start + 2


def test_geometry_dpi_maths():
    origin = (1000, 500)
    assert geometry.to_local((1150, 530, 1250, 560), origin, 1.5) == (100.0, 20.0, 100 / 1.5, 20.0)
    assert geometry.to_local((1010, 510, 1020, 520), origin, 1.0) == (10, 10, 10, 10)
    assert geometry.from_uia_doubles([10.2, 20.0, 30.5, 15.0, 0, 0, 0, 0]) == [(10, 20, 41, 35)]
    assert geometry.from_uia_doubles([100, 20, -30, 15]) == [(70, 20, 100, 35)]  # RTL run measured backwards
    assert geometry.intersect((0, 0, 10, 10), (5, 5, 20, 20)) == (5, 5, 10, 10)
    assert geometry.intersect((0, 0, 10, 10), (10, 0, 20, 10)) is None
    assert geometry.clip_rects([(0, 0, 10, 10), (50, 50, 60, 60)], (5, 5, 20, 20)) == [(5, 5, 10, 10)]
    assert geometry.hit_test([[(10, 10, 20, 20)], [(30, 10, 40, 20)]], (8, 9)) == 0
    assert geometry.hit_test([[(10, 10, 20, 20)], [(30, 10, 40, 20)]], (42, 22)) == 1
    assert geometry.hit_test([[(10, 10, 20, 20)]], (5, 5)) is None
    # A card below the word, flipped above when it would leave the screen.
    assert geometry.card_position((100, 100, 150, 120), (300, 120), (0, 0, 1920, 1080)) == (100, 126)
    assert geometry.card_position((100, 1000, 150, 1020), (300, 120), (0, 0, 1920, 1080)) == (100, 874)
    assert geometry.card_position((1800, 100, 1850, 120), (300, 120), (0, 0, 1920, 1080)) == (1620, 126)


def test_status_texts():
    assert LiveStatus("paused", detail="out of credits").tooltip() == "Polish - Live: paused: out of credits"
    assert LiveStatus("excluded", exe="chrome.exe").text() == "off in chrome.exe"


def test_display_item_ignore_key():
    i = DisplayItem("1", 0, 4, "spelling", "wnat", "want", "Typo.")
    assert i.ignore_key == "spelling|wnat|want" and i.red
