"""UiaTextSource: reads the focused text box through Windows UI Automation (comtypes + UIAutomationCore.dll).

Every object here belongs to the thread that created the source. That thread must be in the multithreaded
apartment: call init_com_mta() first on it (the live thread does), before anything imports comtypes.
"""
import ctypes
import logging
import sys

from wa_core.live import utf16_offset

from . import geometry
from .ports import DOCUMENT, EDIT, OTHER, FocusInfo, Snapshot

log = logging.getLogger(__name__)

# UI Automation ids (UIAutomationClient.h)
UIA_TextPatternId = 10014
UIA_TextPattern2Id = 10024
UIA_ValuePatternId = 10002
UIA_RuntimeIdPropertyId = 30000
UIA_BoundingRectanglePropertyId = 30001
UIA_ProcessIdPropertyId = 30002
UIA_ControlTypePropertyId = 30003
UIA_ClassNamePropertyId = 30012
UIA_IsPasswordPropertyId = 30019
UIA_NativeWindowHandlePropertyId = 30020
UIA_IsTextPatternAvailablePropertyId = 30040
UIA_IsValuePatternAvailablePropertyId = 30043
UIA_ValueIsReadOnlyPropertyId = 30046
UIA_EditControlTypeId = 50004
UIA_DocumentControlTypeId = 50030
TreeScope_Descendants = 4
TextUnit_Character = 0
TextUnit_Paragraph = 4
Start, End = 0, 1  # TextPatternRangeEndpoint

CACHED_PROPS = (UIA_RuntimeIdPropertyId, UIA_BoundingRectanglePropertyId, UIA_ProcessIdPropertyId,
                UIA_ControlTypePropertyId, UIA_ClassNamePropertyId, UIA_IsPasswordPropertyId,
                UIA_NativeWindowHandlePropertyId, UIA_IsTextPatternAvailablePropertyId,
                UIA_IsValuePatternAvailablePropertyId, UIA_ValueIsReadOnlyPropertyId)
TIMEOUT_MS = 1000

_COM_READY = False


def init_com_mta() -> None:
    """Join the multithreaded apartment on this thread, then load comtypes so it agrees (it calls
    CoInitializeEx with sys.coinit_flags on import)."""
    global _COM_READY
    hr = ctypes.windll.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED; S_FALSE if already in the MTA
    if hr not in (0, 1):
        log.warning("CoInitializeEx(MTA) returned 0x%08x", hr & 0xFFFFFFFF)
    sys.coinit_flags = 0
    import comtypes  # noqa: F401
    _COM_READY = True


def load_uia_module():
    """The comtypes wrapper for UIAutomationCore.dll (bundled in the packaged app, generated on demand otherwise)."""
    try:
        from comtypes.gen import UIAutomationClient as UIA  # noqa: N812
        return UIA
    except ImportError:
        import comtypes.client
        return comtypes.client.GetModule("UIAutomationCore.dll")


def create_automation():
    """IUIAutomation (2 when available, with 1 s cross-process timeouts so a hung app can't stall us)."""
    import comtypes.client
    UIA = load_uia_module()
    try:
        uia = comtypes.client.CreateObject(UIA.CUIAutomation8, interface=UIA.IUIAutomation2)
        try:
            uia.ConnectionTimeout = TIMEOUT_MS
            uia.TransactionTimeout = TIMEOUT_MS
        except Exception as exc:  # older systems
            log.info("couldn't set UIA timeouts: %s", exc)
        return UIA, uia, 2
    except Exception as exc:
        log.info("CUIAutomation8 unavailable (%s); using CUIAutomation", exc)
        return UIA, comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation), 1


class UiaHandle:
    """A focused element plus its patterns (looked up lazily, once)."""

    def __init__(self, element, UIA):
        self.el = element
        self.UIA = UIA
        self._tp = None
        self._tp2 = False

    def pattern(self, pid, iface):
        p = self.el.GetCurrentPattern(pid)
        if not p:
            return None
        return p.QueryInterface(iface)

    @property
    def text(self):
        if self._tp is None:
            self._tp = self.pattern(UIA_TextPatternId, self.UIA.IUIAutomationTextPattern)
        return self._tp

    @property
    def text2(self):
        if self._tp2 is False:
            try:
                self._tp2 = self.pattern(UIA_TextPattern2Id, self.UIA.IUIAutomationTextPattern2)
            except Exception:
                self._tp2 = None
        return self._tp2


def _collapse_to_start(rng):
    r = rng.Clone()
    r.MoveEndpointByRange(End, r, Start)
    return r


def _nth_find(seg_range, seg_text, start, end):
    """Fallback: the k-th FindText match of the span's text, where k counts earlier matches in seg_text."""
    want = seg_text[start:end]
    k, pos = 0, seg_text.find(want)
    while 0 <= pos < start:
        k += 1
        pos = seg_text.find(want, pos + len(want))
    search = seg_range.Clone()
    found = None
    for n in range(k + 1):
        found = search.FindText(want, False, False)
        if not found:
            return None
        if n < k:
            search.MoveEndpointByRange(Start, found, End)
    return found if found.GetText(-1) == want else None


class UiaTextSource:
    """TextSource over UI Automation. Create it on the live thread, after init_com_mta()."""

    def __init__(self, exe_name=None, root_window=None):
        if not _COM_READY:
            init_com_mta()
        self.UIA, self.uia, self.version = create_automation()
        self.cache = self.uia.CreateCacheRequest()
        for prop in CACHED_PROPS:
            self.cache.AddProperty(prop)
        if exe_name is None or root_window is None:
            from . import win32util
            exe_name = exe_name or win32util.exe_name
            root_window = root_window or win32util.root_window
        self._exe_name = exe_name
        self._root_window = root_window
        cond_edit = self.uia.CreatePropertyCondition(UIA_ControlTypePropertyId, UIA_EditControlTypeId)
        cond_doc = self.uia.CreatePropertyCondition(UIA_ControlTypePropertyId, UIA_DocumentControlTypeId)
        self.text_condition = self.uia.CreateOrCondition(cond_edit, cond_doc)

    # ---- focus ---------------------------------------------------------
    def _info(self, el) -> FocusInfo:
        def prop(pid, default=None):
            try:
                v = el.GetCachedPropertyValue(pid)
            except Exception:
                return default
            return default if v is None else v

        ct = prop(UIA_ControlTypePropertyId, 0)
        control = EDIT if ct == UIA_EditControlTypeId else DOCUMENT if ct == UIA_DocumentControlTypeId else OTHER
        pid = int(prop(UIA_ProcessIdPropertyId, 0) or 0)
        native = int(prop(UIA_NativeWindowHandlePropertyId, 0) or 0)
        rid = prop(UIA_RuntimeIdPropertyId, ()) or ()
        rect = None
        b = prop(UIA_BoundingRectanglePropertyId)
        if b is not None and len(b) == 4:
            rect = geometry.from_xywh(*b) if b[2] > 0 and b[3] > 0 else None
        cls = str(prop(UIA_ClassNamePropertyId, "") or "")
        read_only = bool(prop(UIA_ValueIsReadOnlyPropertyId, False))
        value_ok = bool(prop(UIA_IsValuePatternAvailablePropertyId, False))
        rich = "rich" in cls.lower()
        hwnd = self._root_window(native) if native else 0
        return FocusInfo(
            handle=UiaHandle(el, self.UIA), key=(tuple(rid), hwnd), hwnd=hwnd, pid=pid,
            exe=self._exe_name(pid) if pid else "", control_type=control,
            is_password=bool(prop(UIA_IsPasswordPropertyId, False)), read_only=read_only,
            has_text=bool(prop(UIA_IsTextPatternAvailablePropertyId, False)),
            # A plain text box (a multiline Win32 EDIT is reported as a Document): replacing its whole value is safe.
            value_writable=(control == EDIT or cls == "Edit") and value_ok and not read_only and not rich, rect=rect)

    def focused(self):
        try:
            el = self.uia.GetFocusedElementBuildCache(self.cache)
        except Exception as exc:
            log.debug("GetFocusedElement failed: %s", exc)
            return None
        if not el:
            return None
        return self._info(el)

    def element_from_hwnd(self, hwnd):
        """The text element of a window: the window itself if it is one, else its first Edit/Document."""
        el = self.uia.ElementFromHandleBuildCache(hwnd, self.cache)
        if not el:
            return None
        info = self._info(el)
        if info.control_type != OTHER and info.has_text:
            return info
        found = el.FindFirstBuildCache(TreeScope_Descendants, self.text_condition, self.cache)
        return self._info(found) if found else info

    # ---- text ------------------------------------------------------------
    def read(self, h: UiaHandle, max_chars: int) -> Snapshot:
        tp = h.text
        if tp is None:
            return Snapshot("", "too_long")
        doc = tp.DocumentRange
        text = doc.GetText(max_chars + 1) or ""
        if len(text) <= max_chars:
            return Snapshot(text, "full", [(doc, text, 0)])
        # Too long to send whole: the paragraphs on screen.
        arr = tp.GetVisibleRanges()
        n = arr.Length if arr else 0
        if n <= 0:
            return Snapshot("", "too_long")
        a = _collapse_to_start(arr.GetElement(0))
        a.ExpandToEnclosingUnit(TextUnit_Paragraph)
        b = arr.GetElement(n - 1).Clone()
        b.MoveEndpointByRange(Start, b, End)
        b.ExpandToEnclosingUnit(TextUnit_Paragraph)
        r = a.Clone()
        r.MoveEndpointByRange(End, b, End)
        vtext = r.GetText(max_chars + 1) or ""
        if not vtext or len(vtext) > max_chars:
            return Snapshot("", "too_long")
        return Snapshot(vtext, "visible", [(r, vtext, 0)])

    @staticmethod
    def _segment(snapshot: Snapshot, start: int, end: int):
        for rng, text, off in snapshot.segments or ():
            if off <= start and end <= off + len(text):
                return rng, text, off
        return None

    def range_for(self, snapshot: Snapshot, span):
        """A text range exactly covering span (code points into snapshot.text), verified by its text."""
        seg = self._segment(snapshot, *span)
        if seg is None:
            return None
        rng, text, off = seg
        s, e = span[0] - off, span[1] - off
        want = text[s:e]
        r = _collapse_to_start(rng)
        r.MoveEndpointByUnit(End, TextUnit_Character, utf16_offset(text, e))
        r.MoveEndpointByUnit(Start, TextUnit_Character, utf16_offset(text, s))
        if r.GetText(-1) == want:
            return r
        return _nth_find(rng, text, s, e)

    def rects(self, h: UiaHandle, snapshot: Snapshot, spans) -> list:
        out = []
        for span in spans:
            try:
                r = self.range_for(snapshot, span)
                rects = geometry.from_uia_doubles(r.GetBoundingRectangles()) if r is not None else []
                if not rects and r is not None and span[1] - span[0] <= 40:
                    rects = self._rects_by_character(snapshot, span)
                out.append(rects)
            except Exception as exc:
                log.debug("rects failed for %s: %s", span, exc)
                out.append([])
        return out

    def _rects_by_character(self, snapshot: Snapshot, span) -> list:
        """Some providers return nothing for a multi-character range (seen with right-to-left text);
        measure each character and join them per line."""
        boxes = []
        for i in range(span[0], span[1]):
            r = self.range_for(snapshot, (i, i + 1))
            if r is not None:
                boxes.extend(geometry.from_uia_doubles(r.GetBoundingRectangles()))
        lines = []
        for b in sorted(boxes, key=lambda b: (b[1], b[0])):
            for k, line in enumerate(lines):
                if b[1] < line[3] and line[1] < b[3]:  # same line
                    lines[k] = geometry.union([line, b])
                    break
            else:
                lines.append(b)
        return lines

    def bounds(self, h: UiaHandle):
        r = h.el.CurrentBoundingRectangle
        rect = (r.left, r.top, r.right, r.bottom)
        return None if geometry.is_empty(rect) else rect

    def select(self, h: UiaHandle, snapshot: Snapshot, span):
        r = self.range_for(snapshot, span)
        if r is None:
            return None
        r.Select()
        sel = h.text.GetSelection()
        if not sel or sel.Length < 1:
            return None
        return sel.GetElement(0).GetText(-1)

    def set_value(self, h: UiaHandle, text: str) -> bool:
        vp = h.pattern(UIA_ValuePatternId, self.UIA.IUIAutomationValuePattern)
        if vp is None:
            return False
        vp.SetValue(text)
        return True

    def caret(self, h: UiaHandle, snapshot: Snapshot):
        """Code-point offset of the caret in snapshot.text, or None."""
        caret = None
        tp2 = h.text2
        if tp2 is not None:
            try:
                res = tp2.GetCaretRange()
                caret = res[-1] if isinstance(res, tuple) else res
            except Exception:
                caret = None
        if not caret:
            sel = h.text.GetSelection()
            if sel and sel.Length > 0:
                caret = sel.GetElement(0)
        if not caret:
            return None
        for rng, text, off in snapshot.segments or ():
            before = rng.Clone()
            if before.CompareEndpoints(Start, caret, Start) > 0:
                continue
            before.MoveEndpointByRange(End, caret, Start)
            got = before.GetText(-1) or ""
            if len(got) <= len(text):
                return off + len(got)
        return None


def selftest(out=print) -> int:
    """Polish.exe --uia-selftest: create the UI Automation client like the live thread does."""
    try:
        init_com_mta()
        UIA, uia, version = create_automation()
        root = uia.GetRootElement()
        name = root.CurrentName if root else "?"
        for iface in ("IUIAutomationTextPattern", "IUIAutomationTextPattern2", "IUIAutomationTextRange",
                      "IUIAutomationValuePattern", "IUIAutomationElement", "IUIAutomationCacheRequest"):
            getattr(UIA, iface)  # the generated wrapper has everything the live thread uses
        uia.CreateCacheRequest().AddProperty(UIA_ControlTypePropertyId)
        out(f"OK UIA client IUIAutomation{'' if version == 1 else version} root={name!r} module={UIA.__name__}")
        return 0
    except Exception as exc:
        out(f"FAIL {type(exc).__name__}: {exc}")
        return 1
