"""Qt side of live checking: the overlay and card paint, the consent text, Settings, and the live thread
wired to fakes (offscreen on Linux/macOS, real windows on Windows)."""
import os
import sys
import time

import pytest

if not sys.platform.startswith("win"):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from live_fakes import FakeElement, FakeSource, FakeSystem, RealClock  # noqa: E402
from wa_core.config import Config  # noqa: E402
from wa_desktop.live.ports import Display, DisplayItem  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _items():
    return [DisplayItem("1", 2, 6, "spelling", "wnat", "want", "Misspelled word.", rects=[(20, 10, 60, 30)]),
            DisplayItem("2", 10, 19, "style", "very very", "very", "Repeated word.", rects=[(80, 10, 150, 30)])]


def _has_color(img: QImage, rgb, region):
    x0, y0, x1, y1 = region
    want = QColor(rgb)
    for x in range(x0, x1):
        for y in range(y0, y1):
            c = img.pixelColor(x, y)
            if c.alpha() > 80 and abs(c.red() - want.red()) < 60 and abs(c.green() - want.green()) < 60 \
                    and abs(c.blue() - want.blue()) < 60:
                return True
    return False


def test_overlay_paints_red_and_blue_squiggles(qapp):
    from wa_desktop.live.overlay import BLUE, RED, OverlayWindow
    ov = OverlayWindow()
    ov.resize(200, 50)
    ov.display = Display(clip=(0, 0, 200, 50), items=_items())
    img = ov.grab().toImage()
    dpr = img.devicePixelRatio() or 1
    scale = lambda r: tuple(int(v * dpr) for v in r)  # noqa: E731
    assert _has_color(img, RED, scale((18, 24, 62, 32)))
    assert _has_color(img, BLUE, scale((78, 24, 152, 32)))
    assert not _has_color(img, RED, scale((78, 24, 152, 32)))
    assert not _has_color(img, RED, scale((20, 0, 60, 20)))  # only under the text, not over it
    ov.close()


def test_card_shows_change_tag_reason_and_buttons(qapp, tmp_path):
    from wa_desktop.live.overlay import IssueCard
    card = IssueCard()
    got = []
    card.accepted.connect(got.append)
    card.dismissed.connect(lambda i: got.append(("dismissed", i.id)))
    item = _items()[0]
    card.set_item(item)
    assert "wnat" in card.change.text() and "want" in card.change.text()
    assert card.tag.text() == "Spelling" and card.reason.text() == "Misspelled word."
    card.show_at(item, (100, 100, 140, 120))
    qapp.processEvents()
    card.grab().save(str(tmp_path / "card_en.png"))
    card.accept_btn.click()
    assert got == [item] and not card.isVisible()
    card.show_at(item, (100, 100, 140, 120))
    card.dismiss_btn.click()
    assert got[-1] == ("dismissed", "1")
    card.close()


def test_card_hebrew_is_rtl(qapp, tmp_path):
    from PySide6.QtCore import Qt

    from wa_desktop.live.overlay import IssueCard
    card = IssueCard()
    card.set_item(DisplayItem("3", 0, 4, "grammar", "הלך", "הלכו", "התאמה במספר בין הנושא לפועל."))
    assert card.layoutDirection() == Qt.RightToLeft and "←" in card.change.text()
    card.grab().save(str(tmp_path / "card_he.png"))
    card.close()


def test_consent_text_names_the_destination(qapp):
    from wa_desktop.ui.live_consent import consent_text, make_consent_box
    acct = consent_text(True)
    key = consent_text(False)
    assert "the Polish service, which passes them to Claude (Anthropic) and doesn't store them" in acct
    assert "Claude (Anthropic) with your API key" in key
    for t in (acct, key):
        assert t.startswith("Turn on live checking?")
        assert "password fields" in t and "6,000 characters" in t and "patient-identifiable" in t
    box = make_consent_box(True)
    assert box.turn_on.text() == "Turn on" and box.not_now.text() == "Not now"
    assert box.defaultButton() is box.not_now
    box.close()


def test_settings_live_rows(qapp, tmp_path, monkeypatch):
    from wa_core import config as config_mod
    from wa_desktop.ui.settings_dialog import SettingsDialog
    monkeypatch.setattr(config_mod, "default_path", lambda: tmp_path / "config.json")
    cfg = Config(auth_mode="api_key", api_key="k")
    dlg = SettingsDialog(cfg, show_live=True)
    assert dlg.hk["live_next"].text() == "<ctrl>+<alt>+n"
    assert not dlg.live_enabled.isChecked() and not dlg.live_style.isEnabled()
    dlg.live_enabled.setChecked(True)
    dlg.live_style.setChecked(False)
    c = dlg.apply()
    assert c.live_enabled and not c.live_style and c.hotkeys["live_next"] == "<ctrl>+<alt>+n"
    dlg.close()
    hidden = SettingsDialog(Config(auth_mode="api_key", api_key="k"), show_live=False)
    assert "live_next" not in hidden.hk
    assert hidden.apply().hotkeys["live_next"] == "<ctrl>+<alt>+n"  # kept, just not shown
    hidden.close()


def test_live_service_end_to_end_with_fakes(qapp):
    """The real LiveThread + LiveService, with the fake text source: type, wait, get underlines, accept."""
    from wa_desktop.live.service import LiveService

    real = time.monotonic
    src = FakeSource(RealClock())
    sys_ = FakeSystem(RealClock())
    sys_.rects = {0x1000: (0, 0, 1200, 1500)}
    el = src.add(FakeElement("e1", "Start here please."))
    pasted = []

    def checker_issues(plan, cfg):
        return [{"block": b["id"], "before": "I ", "original": "wnat", "replacement": "want", "type": "spelling",
                 "explanation": "Typo."} for b in plan if "wnat" in b["text"]]

    cfg = Config(live_enabled=True, live_consent_at="x", auth_mode="api_key", api_key="k")
    svc = LiveService(cfg, paste=lambda t, h: pasted.append(t) or True, copy=lambda t: None,
                      source_factory=lambda: src, system_factory=lambda: sys_)
    svc.thread._check = checker_issues
    shown = []
    svc.thread.show_display.connect(lambda d: shown.append(d))
    svc.start()
    try:
        deadline = real() + 3
        while real() < deadline and svc.thread.controller is None:
            sys_.type()
            qapp.processEvents()
            time.sleep(0.05)
        el.text = "Start here please.\nI wnat to go."
        typing_until = real() + 0.5
        deadline = real() + 6
        while real() < deadline and not shown:
            if real() < typing_until:
                sys_.type()
            qapp.processEvents()
            time.sleep(0.05)
        assert shown, "no underlines arrived from the live thread"
        assert [i.original for i in shown[-1].items] == ["wnat"]
        assert svc.overlay.display is shown[-1]
        assert svc.status is not None and "1 spelling/grammar" in svc.status.tooltip()
        sys_.type()
        svc._accept(shown[-1].items[0])
        deadline = real() + 3
        while real() < deadline and not pasted:
            qapp.processEvents()
            time.sleep(0.05)
        assert pasted == ["want"]
    finally:
        svc.stop()
    assert not svc.thread.isRunning()
