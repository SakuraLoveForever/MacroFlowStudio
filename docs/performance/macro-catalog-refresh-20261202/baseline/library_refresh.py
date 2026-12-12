"""One cooperatively cancellable library scan; lifecycle decisions stay on owner."""
from copy import deepcopy
from dataclasses import dataclass
import threading

from macroflow.services.library import discover_library


@dataclass
class LibraryRefreshResult:
    items: list | None
    error: str = ''
    cancelled: bool = False
    discarded: bool = False


class LibraryRefresh:
    def __init__(self, finished, *, loader=discover_library, thread_factory=None):
        self.finished = finished
        self.loader = loader
        self.thread_factory = thread_factory or threading.Thread
        self.active = None
        self.settings = None
        self._invalidated = False
        self._closed = False

    @property
    def running(self):
        return self.active is not None

    @property
    def cancelling(self):
        return self.active is not None and self.active.is_set()

    def start(self, settings) -> bool:
        if self._closed or self.running:
            return False
        snapshot = self.settings = deepcopy(settings)
        stop = self.active = threading.Event()
        self._invalidated = False
        loader, finished = self.loader, self.finished

        def scan():
            items, error = None, ''
            try:
                if not stop.is_set():
                    items = loader(snapshot, studio_scripts=True, cancelled=stop.is_set)
            except InterruptedError:
                stop.set()
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            try:
                finished(stop, items, error)
            except RuntimeError:
                pass  # Qt receiver was destroyed during shutdown.

        try:
            worker = self.thread_factory(target=scan, name='MacroFlowLibraryRefresh', daemon=True)
            worker.start()
        except Exception:
            self.active = None
            raise
        return True

    def cancel(self) -> bool:
        if not self.running or self.cancelling:
            return False
        self.active.set()
        return True

    def invalidate(self):
        if self.running:
            self._invalidated = True
            self.active.set()

    def finish(self, token, items, error):
        if self._closed or self.active is not token:
            return None
        self.active = None
        return LibraryRefreshResult(items, '' if token.is_set() else error,
                                    cancelled=token.is_set(), discarded=self._invalidated)

    def close(self):
        self._closed = True
        self.invalidate()
        self.active = None
