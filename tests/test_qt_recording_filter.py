"""Rebinding a shortcut while recording must reach the live recorder."""
from __future__ import annotations

import threading
import unittest
from types import SimpleNamespace

from macroflow.services.recording import RecordingService
from macroflow.ui.qt.context import AppContext


class FakeRecorder:
    def __init__(self) -> None:
        self.running = True
        self.filters: list[set[int]] = []

    def set_filter_vks(self, vks) -> None:
        self.filters.append(set(vks or ()))


class RecordingFilterTests(unittest.TestCase):
    def test_service_forwards_filters_only_while_recording(self):
        recorder = FakeRecorder()
        service = RecordingService.__new__(RecordingService)
        service.recorder = recorder
        service._lock = threading.RLock()
        service._emit = lambda *args, **kwargs: None
        service.set_filter_vks({65})
        self.assertEqual(recorder.filters, [{65}])
        recorder.running = False
        service.set_filter_vks({66})
        self.assertEqual(recorder.filters, [{65}])

    def test_rebinding_a_shortcut_refreshes_the_recorder(self):
        recorder = FakeRecorder()
        fake = SimpleNamespace(
            hotkey_bindings=[{"key": "K", "vk": 75, "script": "a.json", "enabled": True}],
            hotkey_map={},
            settings={},
            save_settings=lambda: None,
            hotkeysChanged=SimpleNamespace(emit=lambda: None),
            _hotkey_active=None,
            recording=SimpleNamespace(set_filter_vks=recorder.set_filter_vks),
            _sync_focus_hotkeys=lambda: None,
        )
        AppContext.set_hotkey_bindings(fake, [{"key": "K", "vk": 75, "script": "a.json"}])
        self.assertEqual(recorder.filters, [{75}])


if __name__ == "__main__":
    unittest.main()
