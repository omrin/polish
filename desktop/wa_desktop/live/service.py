"""LiveService: the GUI-thread side of live checking (overlay, hover, card, tray status)."""
import logging
import sys

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QCursor

from . import geometry
from .overlay import IssueCard, OverlayWindow
from .thread import LiveThread

log = logging.getLogger(__name__)
IS_WIN = sys.platform.startswith("win")

HOVER_POLL_MS = 80
HOVER_DWELL_MS = 350
LEAVE_HIDE_MS = 400


def cursor_physical():
    if IS_WIN:
        from . import win32util
        return win32util.cursor_pos()
    pos = QCursor.pos()
    return (pos.x(), pos.y())


class LiveService(QObject):
    status_changed = Signal(object)   # LiveStatus
    toast = Signal(str)

    def __init__(self, cfg, account_client=None, paste=None, copy=None, fix_hotkey_label="Ctrl+Alt+G",
                 focus_restore=None, parent=None, **thread_kw):
        super().__init__(parent)
        self.cfg = cfg
        self.overlay = OverlayWindow()
        self.card = IssueCard()
        self.card.accepted.connect(self._accept)
        self.card.dismissed.connect(self._dismiss)
        self.card.closed.connect(self._card_closed)
        self.focus_restore = focus_restore
        self.display = None
        self.last_app = ""
        self.status = None
        self._hover_idx = None
        self._hover_since = 0
        self._outside_ms = 0
        self._card_hwnd = 0
        self.hover = QTimer(self)
        self.hover.setInterval(HOVER_POLL_MS)
        self.hover.timeout.connect(self._poll_hover)
        self.thread = LiveThread(cfg, account_client, paste=paste, copy=copy, fix_hotkey_label=fix_hotkey_label,
                                 **thread_kw)
        self.thread.show_display.connect(self._show)
        self.thread.hide_overlay.connect(self._hide)
        self.thread.status_changed.connect(self._status)
        self.thread.toast.connect(self.toast.emit)
        self.thread.open_card.connect(self._open_card_keyboard)
        self.thread.last_app_changed.connect(self._last_app)

    # ---- lifecycle ---------------------------------------------------------
    def start(self):
        self.thread.start()

    def stop(self):
        self.thread.stop()
        self._hide()

    def update_config(self, cfg):
        self.cfg = cfg
        self.thread.post("config", cfg)

    def resume(self):
        self.thread.post("resume")

    def next_issue(self):
        self.thread.post("next")

    # ---- from the live thread ------------------------------------------------
    def _show(self, display):
        self.display = display
        self.overlay.show_display(display)
        if not self.hover.isActive():
            self.hover.start()
        if self.card.isVisible() and not self.card.keyboard:
            if not any(i.id == getattr(self.card.item, "id", None) for i in display.items):
                self.card.hide()

    def _hide(self):
        self.display = None
        self.overlay.clear()
        self.hover.stop()
        self._hover_idx = None
        if self.card.isVisible() and not self.card.keyboard:
            self.card.hide()

    def _status(self, status):
        self.status = status
        self.status_changed.emit(status)

    def _last_app(self, exe):
        self.last_app = exe

    # ---- hover ---------------------------------------------------------------
    def _poll_hover(self):
        if not self.display or not self.display.items:
            return
        pt = cursor_physical()
        if pt is None:
            return
        items = self.display.items
        idx = geometry.hit_test([i.rects for i in items], pt, pad=3)
        if self.card.isVisible() and not self.card.keyboard:
            over_card = self.card.physical_rect()
            if (over_card and geometry.contains(over_card, pt)) or (idx is not None and items[idx] is self.card.item):
                self._outside_ms = 0
                return
            self._outside_ms += HOVER_POLL_MS
            if self._outside_ms >= LEAVE_HIDE_MS:
                self.card.hide()
                self._outside_ms = 0
            return
        if idx is None:
            self._hover_idx = None
            return
        if idx != self._hover_idx:
            self._hover_idx = idx
            self._hover_since = 0
            return
        self._hover_since += HOVER_POLL_MS
        if self._hover_since >= HOVER_DWELL_MS and not self.card.isVisible():
            item = items[idx]
            self._outside_ms = 0
            self.card.show_at(item, geometry.union(item.rects), keyboard=False)

    def _open_card_keyboard(self, item, display):
        self._card_hwnd = display.hwnd
        self.card.show_at(item, geometry.union(item.rects), keyboard=True)

    # ---- card actions ----------------------------------------------------------
    def _restore_target(self):
        if self.card.keyboard and self.focus_restore and self._card_hwnd:
            self.focus_restore(self._card_hwnd)

    def _accept(self, item):
        self._restore_target()
        self.thread.post("apply", item)

    def _dismiss(self, item):
        self._restore_target()
        self.thread.post("dismiss", item)

    def _card_closed(self):
        self._restore_target()
