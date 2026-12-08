"""The overlay that draws squiggles over another app's text box, and the small suggestion card.

OverlayWindow never takes clicks or focus: it is a transparent, click-through, topmost tool window placed
exactly over the target text box (physical pixels on Windows). IssueCard is a separate small window that is
clickable but doesn't take focus when hovered; with the keyboard shortcut it does take focus.
"""
import sys

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from wa_core.textutil import detect_direction

from . import geometry

IS_WIN = sys.platform.startswith("win")

RED = "#e5484d"    # spelling, grammar, punctuation
BLUE = "#3b8beb"   # style
TYPE_LABELS = {"spelling": "Spelling", "grammar": "Grammar", "punctuation": "Punctuation", "style": "Style"}


def color_for(issue_type: str) -> str:
    return BLUE if issue_type == "style" else RED


def wavy_path(x: float, y: float, width: float, amplitude: float = 1.25, wavelength: float = 4.0) -> QPainterPath:
    """A squiggle from (x, y) to (x + width, y), centred on y."""
    path = QPainterPath(QPointF(x, y))
    half = wavelength / 2
    n = max(1, int(round(width / half)))
    step = width / n
    for k in range(n):
        x0 = x + k * step
        up = -amplitude if k % 2 == 0 else amplitude
        path.quadTo(QPointF(x0 + step / 2, y + 2 * up), QPointF(x0 + step, y))
    return path


class OverlayWindow(QWidget):
    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.NoFocus)
        self.setWindowTitle("Polish live overlay")
        self.display = None
        self._styled = False

    @property
    def hwnd(self) -> int:
        return int(self.winId())

    def show_display(self, display):
        """Cover display.clip (physical px) and draw display.items' underlines."""
        self.display = display
        l, t, r, b = display.clip
        if IS_WIN:
            from . import win32util
            if not self.isVisible():
                self.show()
            if not self._styled:
                win32util.add_ex_style(self.hwnd, win32util.OVERLAY_EX_STYLES)
                self._styled = True
            for _ in range(2):  # a second pass if Qt rescaled us when crossing to a monitor with another DPI
                win32util.place_topmost(self.hwnd, l, t, r - l, b - t)
                if win32util.window_rect(self.hwnd) == (l, t, r, b):
                    break
        else:
            dpr = self.devicePixelRatioF() or 1.0
            self.setGeometry(int(l / dpr), int(t / dpr), max(1, int((r - l) / dpr)), max(1, int((b - t) / dpr)))
            if not self.isVisible():
                self.show()
        self.update()

    def clear(self):
        self.display = None
        self.hide()

    def paintEvent(self, _event):
        if not self.display:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        dpr = self.devicePixelRatioF() or 1.0
        origin = self.display.clip[:2]
        for item in self.display.items:
            pen = QPen(QColor(color_for(item.type)))
            pen.setWidthF(1.6)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            for rect in item.rects:
                x, y, w, h = geometry.to_local(rect, origin, dpr)
                p.drawPath(wavy_path(x, y + h - 1.75, max(w, 4.0)))
        p.end()


class IssueCard(QWidget):
    """original → replacement, a type tag, a one-line reason, and Accept / Dismiss."""

    accepted = Signal(object)    # DisplayItem
    dismissed = Signal(object)
    closed = Signal()

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("Polish suggestion")
        self.item = None
        self.keyboard = False
        self.setStyleSheet("""
            #card { background:#ffffff; border:1px solid #cfd8dc; border-radius:10px; }
            QLabel#tag { border-radius:8px; padding:1px 8px; font-size:11px; font-weight:600; color:white; }
            QLabel#change { font-size:14px; color:#263238; }
            QLabel#reason { color:#607d8b; font-size:12px; }
            QPushButton { padding:4px 14px; border-radius:6px; border:1px solid #b0bec5; background:#f5f7f8; }
            QPushButton#primary { background:qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #4fd3c0, stop:0.5 #3b8beb,
                                  stop:1 #6a4ce0); color:white; border:none; font-weight:600; }
        """)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        frame = QFrame()
        frame.setObjectName("card")
        outer.addWidget(frame)
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)
        top = QHBoxLayout()
        self.tag = QLabel()
        self.tag.setObjectName("tag")
        self.brand = QLabel("Polish")
        self.brand.setStyleSheet("color:#90a4ae;font-size:11px;")
        top.addWidget(self.tag)
        top.addStretch(1)
        top.addWidget(self.brand)
        lay.addLayout(top)
        self.change = QLabel()
        self.change.setObjectName("change")
        self.change.setTextFormat(Qt.RichText)
        lay.addWidget(self.change)
        self.reason = QLabel()
        self.reason.setObjectName("reason")
        lay.addWidget(self.reason)
        buttons = QHBoxLayout()
        self.accept_btn = QPushButton("Accept")
        self.accept_btn.setObjectName("primary")
        self.dismiss_btn = QPushButton("Dismiss")
        for b in (self.accept_btn, self.dismiss_btn):
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
        buttons.addWidget(self.accept_btn)
        buttons.addWidget(self.dismiss_btn)
        buttons.addStretch(1)
        lay.addLayout(buttons)
        self.accept_btn.clicked.connect(self._accept)
        self.dismiss_btn.clicked.connect(self._dismiss)
        QShortcut(QKeySequence(Qt.Key_Return), self, activated=self._accept)
        QShortcut(QKeySequence(Qt.Key_Enter), self, activated=self._accept)
        QShortcut(QKeySequence(Qt.Key_D), self, activated=self._dismiss)
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self._close)
        self.setFixedWidth(340)

    def set_item(self, item):
        self.item = item
        rtl = detect_direction(f"{item.original} {item.replacement} {item.explanation}") == "rtl"
        self.setLayoutDirection(Qt.RightToLeft if rtl else Qt.LeftToRight)
        align = Qt.AlignRight if rtl else Qt.AlignLeft
        color = color_for(item.type)
        self.tag.setText(TYPE_LABELS.get(item.type, item.type.title()))
        self.tag.setStyleSheet(f"background:{color};")
        arrow = "←" if rtl else "→"
        self.change.setText(f'<span style="color:#90a4ae"><s>{_esc(item.original)}</s></span> {arrow} '
                            f'<b style="color:{color}">{_esc(item.replacement)}</b>')
        self.change.setAlignment(align)
        reason = (item.explanation or "").strip().splitlines()[0] if item.explanation else ""
        fm = self.reason.fontMetrics()
        self.reason.setText(fm.elidedText(reason, Qt.ElideRight, 300))
        self.reason.setToolTip(reason)
        self.reason.setAlignment(align)
        self.reason.setVisible(bool(reason))
        self.adjustSize()

    def show_at(self, item, anchor, keyboard: bool = False):
        """Show for item next to anchor (physical px). keyboard=True takes focus (Enter / D / Esc)."""
        self.keyboard = keyboard
        self.setWindowFlag(Qt.WindowDoesNotAcceptFocus, not keyboard)
        self.set_item(item)
        dpr = self.devicePixelRatioF() or 1.0
        size = (int(self.width() * dpr), int(self.sizeHint().height() * dpr))
        screen = None
        if IS_WIN:
            from . import win32util
            screen = win32util.work_area(anchor[0], anchor[3])
        x, y = geometry.card_position(anchor, size, screen)
        if IS_WIN:
            from . import win32util
            self.show()
            win32util.place_topmost(int(self.winId()), x, y, size[0], size[1])
        else:
            self.move(int(x / dpr), int(y / dpr))
            self.show()
        self.raise_()
        if keyboard:
            self.activateWindow()
            if IS_WIN:
                from ..platform_adapters import Win32Focus
                Win32Focus().restore(int(self.winId()))
            self.setFocus()

    def physical_rect(self):
        if IS_WIN:
            from . import win32util
            return win32util.window_rect(int(self.winId()))
        dpr = self.devicePixelRatioF() or 1.0
        g = self.frameGeometry()
        return (int(g.left() * dpr), int(g.top() * dpr), int((g.right() + 1) * dpr), int((g.bottom() + 1) * dpr))

    def _accept(self):
        if self.item is not None and self.isVisible():
            item = self.item
            self.hide()
            self.accepted.emit(item)

    def _dismiss(self):
        if self.item is not None and self.isVisible():
            item = self.item
            self.hide()
            self.dismissed.emit(item)

    def _close(self):
        if self.isVisible():
            self.hide()
            self.closed.emit()


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


__all__ = ["OverlayWindow", "IssueCard", "wavy_path", "color_for", "RED", "BLUE"]
