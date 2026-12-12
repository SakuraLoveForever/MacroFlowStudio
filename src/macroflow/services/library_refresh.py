"""One cooperatively cancellable library scan; lifecycle decisions stay on owner."""
from copy import deepcopy
from dataclasses import dataclass
import threading

from macroflow.services.library import discover_library
from macroflow.services.autoroute_catalog import autoroute_catalog


@dataclass(frozen=True)
class LibrarySnapshot:
    items: list
    catalog: tuple


@dataclass
class LibraryRefreshResult:
    snapshot: LibrarySnapshot | None
    error: str = ''
    cancelled: bool = False
    discarded: bool = False
    full_scan: bool = False
    required: bool = False


class LibraryRefresh:
    def __init__(self, finished, *, loader=discover_library, catalog_builder=autoroute_catalog, thread_factory=None):
        self.finished = finished
        self.loader = loader
        self.catalog_builder = catalog_builder
        self.thread_factory = thread_factory or threading.Thread
        self.active = None
        self.settings = None
        self._invalidated = False
        self._closed = False
        self._items = None
        self._required = False
        self._pending = None

    @property
    def running(self):
        return self.active is not None

    @property
    def closed(self):
        return self._closed

    @property
    def cancelling(self):
        return self.active is not None and self.active.is_set() and self._pending is None

    def needs_settings(self, settings):
        """Compare with the latest accepted work, not an obsolete active scan."""
        if self._pending is not None:
            return settings != self._pending[0]
        return not self.active.is_set() and settings != self.settings

    def start(self, settings, *, items=None, required=False) -> bool:
        if self._closed or self.running:
            return False
        settings_snapshot = self.settings = deepcopy(settings)
        items_snapshot = self._items = None if items is None else list(items)
        self._required = required
        stop = self.active = threading.Event()
        self._invalidated = False
        loader, catalog_builder, finished = self.loader, self.catalog_builder, self.finished

        def scan():
            snapshot, error = None, ''
            try:
                if not stop.is_set():
                    items = (loader(settings_snapshot, studio_scripts=True, cancelled=stop.is_set)
                             if items_snapshot is None else items_snapshot)
                    if not stop.is_set():
                        catalog = catalog_builder(items, cancelled=stop.is_set)
                        if not stop.is_set():
                            snapshot = LibrarySnapshot(items, catalog)
            except InterruptedError:
                stop.set()
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            try:
                finished(stop, snapshot, error)
            except RuntimeError:
                pass  # Qt receiver was destroyed during shutdown.

        try:
            worker = self.thread_factory(target=scan, name='MacroFlowLibraryRefresh', daemon=True)
            worker.start()
        except Exception:
            self.active = None
            raise
        return True

    def request(self, settings, *, items=None) -> bool:
        """Keep the newest required rebuild behind the one owned worker.

        A full scan dominates catalog-only work until its replacement finishes;
        otherwise a save could rebuild a catalog from the pre-submit library.
        """
        if self._closed:
            return False
        if not self.running:
            return self.start(settings, items=items, required=True)
        if self._items is None or (self._pending is not None and self._pending[1] is None):
            items = None
        self._pending = deepcopy(settings), None if items is None else list(items)
        self._invalidated = True
        self.active.set()
        return True

    def cancel(self) -> bool:
        pending = self._pending is not None
        self._pending = None
        if not self.running or (self.cancelling and not pending):
            return False
        self._invalidated = False
        self._required = False
        self.active.set()
        return True

    def invalidate(self):
        if self.running:
            # A failed later write still must not erase a rebuild owed to a
            # previous successful submit. Explicit cancel/close are different.
            if self._required and self._pending is None and not self.cancelling:
                self._pending = deepcopy(self.settings), self._items
            self._invalidated = True
            self.active.set()

    def finish(self, token, snapshot, error):
        if self._closed or self.active is not token:
            return None
        self.active = None
        result = LibraryRefreshResult(snapshot, '' if token.is_set() else error,
                                      cancelled=token.is_set(), discarded=self._invalidated,
                                      full_scan=self._items is None, required=self._required)
        pending, self._pending = self._pending, None
        if pending is not None:
            try:
                self.start(pending[0], items=pending[1], required=True)
            except Exception as exc:
                return LibraryRefreshResult(None, str(exc) or type(exc).__name__)
        return result

    def close(self):
        self._closed = True
        self._pending = None
        if self.active is not None:
            self.active.set()
        self.active = None
