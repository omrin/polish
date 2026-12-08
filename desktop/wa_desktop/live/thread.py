"""The live thread: joins the COM multithreaded apartment, owns every UI Automation object, runs the
controller's 200 ms tick loop and talks to the GUI only through Qt signals."""
import logging
import queue
import time
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QThread, Signal

from wa_core import live as core

from .controller import TICK, LiveController, LiveEvents

log = logging.getLogger(__name__)


class _SignalEvents(LiveEvents):
    def __init__(self, thread):
        self.t = thread

    def show(self, display):
        self.t.show_display.emit(display)

    def hide(self):
        self.t.hide_overlay.emit()

    def status(self, status):
        self.t.status_changed.emit(status)

    def toast(self, message):
        self.t.toast.emit(message)

    def open_card(self, item, display):
        self.t.open_card.emit(item, display)


class LiveThread(QThread):
    show_display = Signal(object)        # Display
    hide_overlay = Signal()
    status_changed = Signal(object)      # LiveStatus
    toast = Signal(str)
    open_card = Signal(object, object)   # DisplayItem, Display (keyboard shortcut)
    last_app_changed = Signal(str)

    def __init__(self, cfg, account_client=None, paste=None, copy=None, fix_hotkey_label="Ctrl+Alt+G",
                 source_factory=None, system_factory=None, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.account = account_client
        self.paste = paste
        self.copy = copy
        self.fix_hotkey_label = fix_hotkey_label
        self.source_factory = source_factory
        self.system_factory = system_factory
        self.commands: queue.Queue = queue.Queue()
        self._stop = False
        self.controller = None

    # ---- called from the GUI thread ---------------------------------------
    def post(self, command: str, *args):
        self.commands.put((command, args))

    def stop(self, wait_ms: int = 3000):
        self._stop = True
        self.commands.put(("stop", ()))
        self.wait(wait_ms)

    # ---- the thread ---------------------------------------------------------
    def _check(self, plan, cfg):
        return core.check_blocks(plan, cfg, self.account)

    def run(self):
        try:
            if self.source_factory is None:
                from .uia import UiaTextSource, init_com_mta
                init_com_mta()
                source = UiaTextSource()
            else:
                source = self.source_factory()
            if self.system_factory is None:
                from .win32util import Win32System
                system = Win32System()
            else:
                system = self.system_factory()
        except Exception as exc:
            log.exception("live checking couldn't start")
            from .controller import LiveStatus
            self.status_changed.emit(LiveStatus("error", detail=f"couldn't start ({exc})"))
            return
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="polish-live-check")
        ctl = self.controller = LiveController(
            source, system, self._check, self.cfg, _SignalEvents(self), executor=executor,
            paste=self.paste, copy=self.copy, fix_hotkey_label=self.fix_hotkey_label)
        last_app = ""
        try:
            while not self._stop:
                started = time.monotonic()
                try:
                    ctl.tick()
                except Exception:
                    log.exception("live tick failed")
                if ctl.last_app != last_app:
                    last_app = ctl.last_app
                    self.last_app_changed.emit(last_app)
                deadline = started + TICK
                while not self._stop:
                    try:
                        cmd, args = self.commands.get(timeout=max(0.0, deadline - time.monotonic()))
                    except queue.Empty:
                        break
                    self._handle(ctl, cmd, args)
        finally:
            ctl.events.hide()
            executor.shutdown(wait=False, cancel_futures=True)

    def _handle(self, ctl, cmd, args):
        try:
            if cmd == "stop":
                self._stop = True
            elif cmd == "config":
                self.cfg = args[0]
                ctl.update_config(args[0])
            elif cmd == "apply":
                how = ctl.apply(args[0])
                log.info("live: applied a suggestion (%s)", how)
            elif cmd == "dismiss":
                ctl.dismiss(args[0])
            elif cmd == "next":
                ctl.next_issue()
            elif cmd == "resume":
                ctl.resume()
        except Exception:
            log.exception("live command %s failed", cmd)
