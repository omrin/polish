"""Interfaces between the live controller and the OS, so the controller can be tested with fakes on any OS.

Rectangles are (left, top, right, bottom) in physical screen pixels. Text offsets are Python string
indexes (code points) into Snapshot.text; a TextSource converts to UTF-16 where the OS needs it.
"""
from dataclasses import dataclass, field
from typing import Any, Hashable, Protocol

Rect = tuple  # (left, top, right, bottom), physical px

EDIT, DOCUMENT, OTHER = "edit", "document", "other"


@dataclass
class FocusInfo:
    """What the focused element is, read in one cheap call, before any text is read."""
    handle: Any                 # opaque; owned by the TextSource (and its thread)
    key: Hashable               # stable identity of the element (UIA runtime id + window)
    hwnd: int = 0               # its top-level window
    pid: int = 0
    exe: str = ""
    control_type: str = OTHER   # EDIT, DOCUMENT or OTHER
    is_password: bool = False
    read_only: bool = False
    has_text: bool = True       # supports reading text with offsets (UIA TextPattern)
    value_writable: bool = False  # a plain single-value Edit (ValuePattern can replace its whole text)
    rect: Rect | None = None


@dataclass
class Snapshot:
    text: str
    mode: str = "full"          # "full": the whole field; "visible": the paragraphs on screen; "too_long"
    segments: Any = None        # the TextSource's own data for mapping offsets back to the document


class TextSource(Protocol):
    def focused(self) -> FocusInfo | None: ...
    def element_from_hwnd(self, hwnd: int) -> FocusInfo | None: ...
    def read(self, handle, max_chars: int) -> Snapshot: ...
    def bounds(self, handle) -> Rect | None: ...
    def rects(self, handle, snapshot: Snapshot, spans: list) -> list: ...  # one list of Rect per (start, end)
    def select(self, handle, snapshot: Snapshot, span: tuple) -> str | None: ...  # the selected text after
    def set_value(self, handle, text: str) -> bool: ...
    def caret(self, handle, snapshot: Snapshot) -> int | None: ...


class SystemPort(Protocol):
    def foreground(self) -> tuple: ...           # (hwnd, pid, exe)
    def input_age(self) -> float: ...            # seconds since the last keyboard/mouse input
    def window_rect(self, hwnd: int) -> Rect | None: ...
    def is_iconic(self, hwnd: int) -> bool: ...
    def is_locked(self) -> bool: ...


@dataclass
class DisplayItem:
    id: str
    start: int
    end: int
    type: str
    original: str
    replacement: str
    explanation: str
    before: str = ""
    rects: list = field(default_factory=list)

    @property
    def red(self) -> bool:
        """Spelling, grammar and punctuation are red; style is blue."""
        return self.type != "style"

    @property
    def ignore_key(self) -> str:
        return f"{self.type}|{self.original}|{self.replacement}"


@dataclass
class Display:
    """What the overlay draws: underlines for items, clipped to `clip` (the element's visible area)."""
    clip: Rect
    items: list
    hwnd: int = 0
    generation: int = 0
