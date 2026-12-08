"""LiveController: the live-checking state machine, with no Qt and no direct OS calls.

The live thread calls tick() every 200 ms. Everything outside (UI Automation, Win32, the network check,
the clock, the overlay) is injected, so the whole flow runs on Linux in tests with fakes.

Load rules ("don't overload the computer"):
- No UI Automation calls while the user is idle (no input for 1 s) with nothing pending, or the session is locked.
- While typing: a text snapshot every 300 ms (slower if reads are slow), GetFocusedElement at most every
  500 ms and only after input or a foreground change.
- A check goes out 1 s after the last change, one request at a time, only for changed paragraphs not
  already in the cache, at most 6 paragraphs / 3,000 characters, 10 a minute and 800 a day.
"""
import difflib
import logging
import os
import time
from concurrent.futures import Future
from dataclasses import dataclass

from wa_core import live as core
from wa_core.errors import ApiAuth, NoApiKey, NoCredits, SignedOut, WAError

from . import geometry
from .ports import DOCUMENT, EDIT, Display, DisplayItem, FocusInfo, Snapshot

log = logging.getLogger(__name__)

TICK = 0.2
IDLE_AFTER = 1.0
SNAPSHOT_EVERY = 0.3
SNAPSHOT_MAX = 2.0
FOCUS_EVERY = 0.5
SLOW_READ = 0.15
VERY_SLOW_READ = 0.5
VERY_SLOW_LIMIT = 3
GEOMETRY_SETTLE = 0.3
TEXT_SETTLE = 0.3
PROBE_EVERY = 0.15
ERROR_RETRY = 20.0


@dataclass
class LiveStatus:
    kind: str = "on"   # on, ok, checking, unsupported, excluded, password, too_long, slow, paused, error, rate
    exe: str = ""
    red: int = 0
    blue: int = 0
    detail: str = ""

    def text(self) -> str:
        app = f" ({self.exe})" if self.exe else ""
        k = self.kind
        if k == "ok":
            parts = []
            if self.red:
                parts.append(f"{self.red} spelling/grammar")
            if self.blue:
                parts.append(f"{self.blue} style")
            return (", ".join(parts) or "no issues") + app
        if k == "checking":
            return "checking…" + app
        if k == "unsupported":
            return f"Live checking isn't available in this app - select text and press {self.detail or 'Ctrl+Alt+G'}"
        if k == "excluded":
            return f"off in {self.exe}"
        if k == "password":
            return "password fields are never checked"
        if k == "too_long":
            return f"the text is over 6,000 characters - select text and press {self.detail or 'Ctrl+Alt+G'}"
        if k == "slow":
            return "paused in this text box (it responds slowly)"
        if k == "paused":
            return f"paused: {self.detail}"
        if k == "rate":
            return f"waiting: {self.detail}"
        if k == "error":
            return self.detail or "couldn't check, retrying"
        return "on"

    def tooltip(self) -> str:
        if self.kind == "unsupported":
            return "Polish - " + self.text()
        return "Polish - Live: " + self.text()


class LiveEvents:
    """What the controller tells the UI. The live thread turns these into Qt signals."""

    def show(self, display: Display) -> None: ...
    def hide(self) -> None: ...
    def status(self, status: LiveStatus) -> None: ...
    def toast(self, message: str) -> None: ...
    def open_card(self, item: DisplayItem, display: Display) -> None: ...


class InlineExecutor:
    """Runs the check on the calling thread (tests)."""

    def submit(self, fn, *args):
        fut = Future()
        try:
            fut.set_result(fn(*args))
        except BaseException as exc:  # noqa: BLE001 - delivered through the future
            fut.set_exception(exc)
        return fut


class LiveController:
    def __init__(self, source, system, checker, cfg, events: LiveEvents | None = None, *,
                 clock=time.monotonic, wall=time.time, executor=None, own_pid=None,
                 paste=None, copy=None, fix_hotkey_label="Ctrl+Alt+G"):
        self.source = source
        self.system = system
        self.checker = checker          # checker(blocks, cfg) -> issues; runs on the executor
        self.cfg = cfg
        self.events = events or LiveEvents()
        self.clock = clock
        self.wall = wall
        self.executor = executor or InlineExecutor()
        self.own_pid = os.getpid() if own_pid is None else own_pid
        self.paste = paste              # paste(text, hwnd) -> bool: clipboard-preserving Ctrl+V
        self.copy = copy                # copy(text)
        self.fix_hotkey_label = fix_hotkey_label

        lim = core.limits()
        self.lim = lim
        self.cache = core.LruCache(lim["cache_blocks"])
        self.minute = core.RateWindow(lim["requests_per_minute"], 60.0)
        self.day = core.RateWindow(lim["requests_per_day"], 86400.0)
        self.ignored: set = set()
        self.disabled: set = set()      # element keys switched off for being too slow
        self.slow_counts: dict = {}
        self.paused_reason = ""         # set by NoCredits / SignedOut / a bad key
        self.last_app = ""              # the last foreground app that isn't Polish
        self.fg_hwnd = None
        self.fg_changed = False
        self.last_focus_query = -1e9
        self._status = None
        self._reset_target()

    # ------------------------------------------------------------------ state
    def _reset_target(self, info: FocusInfo | None = None):
        self.target = info
        self.snap: Snapshot | None = None
        self.blocks: list = []
        self.dirty: set = set()
        self.carried: list = []
        self.current: list = []          # composed issues (absolute offsets) for self.snap
        self.display: Display | None = None
        self.shown = False
        self.needs_redraw = False
        self.last_read = -1e9
        self.last_change = -1e9
        self.read_interval = SNAPSHOT_EVERY
        self.win_rect = None
        self.geom_changed_at = -1e9
        self.last_probe = -1e9
        self.probe_prev = None
        self.scrolling = False
        self.generation = getattr(self, "generation", 0) + 1

    def update_config(self, cfg):
        style_changed = (cfg.live_style, cfg.explanation_language) != (self.cfg.live_style, self.cfg.explanation_language)
        self.cfg = cfg
        if style_changed and self.snap is not None:
            self.needs_redraw = True

    def resume(self):
        """After signing in or buying credits."""
        self.paused_reason = ""
        self.retry_at = 0.0

    retry_at = 0.0
    pending: Future | None = None
    pending_meta = None

    # ------------------------------------------------------------------ output helpers
    def _hide(self):
        if self.shown:
            self.shown = False
            self.events.hide()

    def _set_status(self, kind, **kw):
        st = LiveStatus(kind=kind, **kw)
        if st != self._status:
            self._status = st
            self.events.status(st)

    @property
    def status(self) -> LiveStatus | None:
        return self._status

    def _ok_status(self):
        items = self.display.items if (self.display and self.shown) else []
        red = sum(1 for i in items if i.red)
        self._set_status("ok", exe=self._exe(), red=red, blue=len(items) - red)

    def _exe(self) -> str:
        return (self.target.exe if self.target else "") or self.last_app

    # ------------------------------------------------------------------ the tick
    def tick(self, now: float | None = None):
        now = self.clock() if now is None else now
        self._finish_pending(now)
        if self.cfg.live_paused_until and self.wall() < float(self.cfg.live_paused_until):
            self._hide()
            until = time.strftime("%H:%M", time.localtime(float(self.cfg.live_paused_until)))
            self._set_status("paused", detail=f"until {until}")
            return
        if self.paused_reason:
            self._hide()
            self._set_status("paused", detail=self.paused_reason)
            return

        if self.system.is_locked():
            self._hide()
            return
        hwnd, pid, exe = self.system.foreground()
        if hwnd != self.fg_hwnd:
            self.fg_hwnd = hwnd
            self.fg_changed = True
            if pid != self.own_pid:
                if exe:
                    self.last_app = exe
                self._hide()
                self.needs_redraw = self.snap is not None
        if not hwnd or pid == self.own_pid:
            return  # Polish's own card or menu is in front: keep the state, read nothing
        if self.cfg.live_excluded(exe):
            if self.target is not None:
                self._hide()
                self._reset_target()
            self._set_status("excluded", exe=exe)
            return

        input_age = self.system.input_age()
        idle = input_age > IDLE_AFTER
        input_at = now - input_age

        if not idle and (self.fg_changed or input_at > self.last_focus_query) \
                and now - self.last_focus_query >= FOCUS_EVERY:
            self._query_focus(now, hwnd, exe)
        t = self.target
        if t is None or t.key in self.disabled:
            return
        if t.hwnd and t.hwnd != hwnd:
            self._hide()  # its window isn't in front (the focus query catches up after the next input)
            return

        self._watch_geometry(now)
        if not idle and now - self.last_read >= self.read_interval:
            self._read(now)
            if self.target is None:
                return
        if self.needs_redraw and not idle and now - self.last_change >= TEXT_SETTLE \
                and now - self.geom_changed_at >= GEOMETRY_SETTLE:
            self._render()
        if self.pending is None and self.snap is not None and now - self.last_change >= self.lim["debounce_ms"] / 1000:
            self._maybe_check(now)
        if (self.shown or self.scrolling) and (not idle or self.scrolling) and now - self.last_probe >= PROBE_EVERY:
            self._probe(now)

    # ------------------------------------------------------------------ focus
    def _query_focus(self, now, fg_hwnd, fg_exe):
        self.last_focus_query = now
        self.fg_changed = False
        info = self.source.focused()
        if info is not None and info.pid == self.own_pid:
            return
        if info is not None and not info.hwnd:
            info.hwnd = fg_hwnd
        reason = self._skip(info, fg_exe)
        if reason:
            if self.target is not None:
                self._hide()
                self._reset_target()
            if reason == "none":
                self._set_status("on")
            elif reason == "password":
                self._set_status("password")
            elif reason == "excluded":
                self._set_status("excluded", exe=info.exe or fg_exe)
            elif reason == "unsupported":
                self._set_status("unsupported", detail=self.fix_hotkey_label)
            return
        if self.target is not None and info.key == self.target.key:
            self.target.handle = info.handle  # the same element; keep the fresher handle
            return
        # A different text box: start over (the cache stays; it's keyed by paragraph text).
        self._hide()
        self._reset_target(info)
        if info.key in self.disabled:
            self._set_status("slow")
            return
        self._read(now, baseline=True)

    def _skip(self, info: FocusInfo | None, fg_exe: str) -> str:
        if info is None:
            return "none"
        if self.cfg.live_excluded(info.exe) or self.cfg.live_excluded(fg_exe):
            return "excluded"
        if info.is_password:
            return "password"
        if info.control_type not in (EDIT, DOCUMENT) or not info.has_text:
            return "unsupported"
        if info.read_only:
            return "none"
        return ""

    # ------------------------------------------------------------------ reading
    def _read(self, now, baseline=False):
        t = self.target
        t0 = self.clock()
        try:
            snap = self.source.read(t.handle, self.lim["max_field_chars"])
        except Exception as exc:  # the element went away, the app hung...
            log.info("live: read failed: %s", exc)
            self._hide()
            self._reset_target()
            return
        took = self.clock() - t0
        self.last_read = now
        if took > SLOW_READ:
            self.read_interval = min(self.read_interval * 2, SNAPSHOT_MAX)
        else:
            self.read_interval = SNAPSHOT_EVERY
        if took > VERY_SLOW_READ:
            n = self.slow_counts[t.key] = self.slow_counts.get(t.key, 0) + 1
            if n >= VERY_SLOW_LIMIT:
                log.info("live: %s responds slowly; not checking this text box", t.exe)
                self.disabled.add(t.key)
                self._hide()
                self._set_status("slow")
                return
        if snap is None or snap.mode == "too_long":
            self._hide()
            self.snap = None
            self.read_interval = SNAPSHOT_MAX
            self._set_status("too_long", detail=self.fix_hotkey_label)
            return
        if self.snap is None:
            self._set_snapshot(snap, baseline=True)
            self.needs_redraw = True
            if self._status is None or self._status.kind in ("too_long", "on", "unsupported", "password", "excluded"):
                self._ok_status()
            return
        if snap.text != self.snap.text:
            self._hide()
            # Issues positioned in the previous text, shifted into the new one (dropped where the edit touched).
            self.carried = core.carry_over(self.snap.text, self.carried, snap.text)
            self._set_snapshot(snap, baseline=baseline)
            self.last_change = now
            self.needs_redraw = True
        else:
            self.snap = snap  # same text; keep the newest mapping data

    def _set_snapshot(self, snap: Snapshot, baseline: bool):
        old_blocks = self.blocks
        self.snap = snap
        self.blocks = core.split_blocks(snap.text)
        texts = {b.text for b in self.blocks}
        if not baseline:
            self.dirty |= self._changed_blocks(old_blocks, self.blocks, snap.mode == "visible")
        self.dirty &= texts

    @staticmethod
    def _changed_blocks(old, new, visible: bool) -> set:
        """Paragraph texts that are new because of an edit (not ones that merely scrolled into view)."""
        a = [b.text for b in old]
        b = [x.text for x in new]
        out = set()
        ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
        edge_ops = [op for op in ops if op[0] != "equal"]
        for tag, i1, i2, j1, j2 in ops:
            if tag not in ("replace", "insert"):
                continue
            if visible and tag == "insert" and (j1 == 0 or j2 == len(b)) and len(edge_ops) > 1:
                continue  # paragraphs scrolled in at the top or bottom while others scrolled out
            out.update(b[j1:j2])
        return out

    # ------------------------------------------------------------------ composing and drawing
    def _key(self, text, cfg=None):
        return core.cache_key(cfg or self.cfg, text)

    def _compose(self) -> list:
        """Issues for the current text: cached results per paragraph, else ones carried over from before the edit."""
        text = self.snap.text
        out = []
        for b in self.blocks:
            cached = self.cache.get(self._key(b.text))
            if cached is not None:
                for i in cached:
                    out.append({**i, "start": i["start"] + b.start, "end": i["end"] + b.start, "_bstart": b.start})
            else:
                for i in self.carried:
                    if b.start <= i["start"] and i["end"] <= b.end and text[i["start"]:i["end"]]:
                        out.append({**i, "_bstart": b.start})
        keep = []
        for i in out:
            if f"{i['type']}|{i['original']}|{i['replacement']}" in self.ignored:
                continue
            keep.append(i)
            if len(keep) >= self.lim["max_issues_shown"]:
                break
        return keep

    def _render(self):
        self.needs_redraw = False
        t = self.target
        if t is None or self.snap is None:
            return
        self.current = self._compose()
        self.carried = [dict(i) for i in self.current]
        issues = self.current
        if not issues:
            self._hide()
            self.display = None
            self._ok_status()
            return
        try:
            bounds = self.source.bounds(t.handle) or t.rect
            win = self.system.window_rect(t.hwnd) if t.hwnd else None
            clip = geometry.intersect(bounds, win) if win else bounds
            if clip is None:
                self._hide()
                return
            all_rects = self.source.rects(t.handle, self.snap, [(i["start"], i["end"]) for i in issues])
        except Exception as exc:
            log.info("live: couldn't get text positions: %s", exc)
            self._hide()
            return
        text = self.snap.text
        items = []
        for i, rects in zip(issues, all_rects):
            rects = geometry.clip_rects(rects, clip)
            if not rects:
                continue
            bstart = i.get("_bstart", 0)
            items.append(DisplayItem(
                id=f"{self.generation}:{i['start']}:{i['end']}", start=i["start"], end=i["end"], type=i["type"],
                original=i["original"], replacement=i["replacement"], explanation=i.get("explanation", ""),
                before=text[max(bstart, i["start"] - 20):i["start"]], rects=rects))
        self.display = Display(clip=clip, items=items, hwnd=t.hwnd, generation=self.generation)
        if items:
            self.shown = True
            self.events.show(self.display)
        else:
            self._hide()
        self.probe_prev = None
        self.scrolling = False
        self._ok_status()

    def _watch_geometry(self, now):
        """A moved, resized or minimised window: hide now, redraw once it has been still for 300 ms."""
        t = self.target
        if not t.hwnd:
            return
        iconic = bool(self.system.is_iconic(t.hwnd))
        state = (iconic, None if iconic else self.system.window_rect(t.hwnd))
        if state != self.win_rect:
            known = self.win_rect is not None
            self.win_rect = state
            if known:
                self._hide()
                self.geom_changed_at = now
                self.needs_redraw = self.snap is not None and not iconic

    def _probe(self, now):
        """Scrolling moves the text under a still overlay: compare the first and last underline with where the
        text is now. On a mismatch hide, and redraw once two probes in a row agree."""
        self.last_probe = now
        if not self.display or not self.display.items:
            self.scrolling = False
            return
        first, last = self.display.items[0], self.display.items[-1]
        try:
            got = self.source.rects(self.target.handle, self.snap, [(first.start, first.end), (last.start, last.end)])
        except Exception:
            return
        got = [geometry.clip_rects(r, self.display.clip) for r in got]
        if not self.scrolling:
            if got != [first.rects, last.rects]:
                self._hide()
                self.scrolling = True
                self.probe_prev = got
            return
        if got == self.probe_prev:
            self._render()
        else:
            self.probe_prev = got

    # ------------------------------------------------------------------ checking
    def _maybe_check(self, now):
        if now < self.retry_at:
            return
        cfg = self.cfg
        dirty = [b for b in self.blocks if b.text in self.dirty]
        plan = core.plan_request(dirty, lambda text: self.cache.has(self._key(text, cfg)), self.lim)
        if not plan:
            return
        if not self.minute.would_allow(now):
            self._set_status("rate", detail=f"at most {self.minute.limit} checks a minute")
            return
        if not self.day.would_allow(now):
            self._set_status("rate", detail=f"daily limit of {self.day.limit} checks reached")
            return
        self.minute.allow(now)
        self.day.allow(now)
        self.pending_meta = (plan, self.snap.text, self.target.key, cfg)
        self._set_status("checking", exe=self._exe())
        self.pending = self.executor.submit(self.checker, plan, cfg)

    def _finish_pending(self, now):
        fut = self.pending
        if fut is None or not fut.done():
            return
        self.pending = None
        plan, sent_text, key, cfg = self.pending_meta
        self.pending_meta = None
        try:
            issues = fut.result()
        except NoCredits:
            self._pause("out of credits")
            return
        except SignedOut:
            self._pause("sign in to Polish")
            return
        except (ApiAuth, NoApiKey):
            self._pause("check your API key in Settings")
            return
        except WAError as err:
            log.info("live check failed: %s", err)
            self.retry_at = now + ERROR_RETRY
            self._set_status("error", detail=f"couldn't check ({err}). Retrying soon.")
            return
        except Exception as exc:  # never let the loop die
            log.exception("live check crashed")
            self.retry_at = now + ERROR_RETRY
            self._set_status("error", detail=f"couldn't check ({exc}).")
            return
        located = core.locate_results(plan, issues, self.lim["max_issues_per_block"])
        for b in plan:
            self.cache.set(self._key(b["text"], cfg), located.get(b["id"], []))
            self.dirty.discard(b["text"])
        # A result for text that has changed since is kept in the cache but not drawn.
        if self.target is not None and key == self.target.key and self.snap is not None and sent_text == self.snap.text:
            if self.target.hwnd and self.target.hwnd != self.fg_hwnd:
                self.needs_redraw = True  # drawn when its window is in front again
            else:
                self._render()
        elif self._status and self._status.kind == "checking":
            self._ok_status()

    def _pause(self, reason):
        self.paused_reason = reason
        self._hide()
        self._set_status("paused", detail=reason)

    # ------------------------------------------------------------------ user actions
    def dismiss(self, item: DisplayItem):
        self.ignored.add(item.ignore_key)
        if self.display is None:
            return
        self.display.items = [i for i in self.display.items if i.ignore_key != item.ignore_key]
        self.current = [i for i in self.current if f"{i['type']}|{i['original']}|{i['replacement']}" != item.ignore_key]
        self.carried = [dict(i) for i in self.current]
        if self.display.items and self.shown:
            self.events.show(self.display)
        else:
            self._hide()
        self._ok_status()

    def _relocate(self, text: str, item: DisplayItem):
        """Find the issue again in freshly read text: the best match nearest to where it was."""
        issue = {"before": item.before, "original": item.original, "replacement": item.replacement}
        best = None
        for b in core.split_blocks(text, 10 ** 9):
            r = core.locate_issue(b.text, issue)
            if r:
                span = (b.start + r[0], b.start + r[1])
                if best is None or abs(span[0] - item.start) < abs(best[0] - item.start):
                    best = span
        return best

    def apply(self, item: DisplayItem) -> str:
        """Put the replacement in. Returns how: "pasted", "set_value", "copied" or "gone"."""
        t = self.target
        self._hide()
        if t is None:
            return "gone"
        try:
            snap = self.source.read(t.handle, self.lim["max_field_chars"])
        except Exception as exc:
            log.info("live: re-read before apply failed: %s", exc)
            snap = None
        span = self._relocate(snap.text, item) if snap is not None and snap.mode != "too_long" else None
        if span is not None:
            want = snap.text[span[0]:span[1]]
            try:
                selected = self.source.select(t.handle, snap, span)
            except Exception as exc:
                log.info("live: select failed: %s", exc)
                selected = None
            if selected is not None and _same_text(selected, want) and self.paste is not None:
                if self.paste(item.replacement, t.hwnd):
                    self.needs_redraw = True
                    return "pasted"
            if t.value_writable and snap.mode == "full":
                spliced = snap.text[:span[0]] + item.replacement + snap.text[span[1]:]
                try:
                    if self.source.set_value(t.handle, spliced):
                        self.needs_redraw = True
                        return "set_value"
                except Exception as exc:
                    log.info("live: SetValue failed: %s", exc)
        if self.copy is not None:
            self.copy(item.replacement)
        self.events.toast("Copied - press Ctrl+V")
        return "copied"

    def next_issue(self):
        """The suggestion after the caret (wrapping to the first) opens as a card that takes the keyboard."""
        if not self.display or not self.display.items or not self.shown:
            self.events.toast("No live suggestions right now.")
            return None
        caret = None
        try:
            caret = self.source.caret(self.target.handle, self.snap)
        except Exception:
            pass
        items = self.display.items
        pick = next((i for i in items if caret is not None and i.start >= caret), items[0])
        self.events.open_card(pick, self.display)
        return pick


def _same_text(a: str, b: str) -> bool:
    norm = lambda s: s.replace("\r\n", "\n").replace("\r", "\n")  # noqa: E731
    return norm(a) == norm(b)
