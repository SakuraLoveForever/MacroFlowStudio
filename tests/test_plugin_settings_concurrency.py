"""Resident plugins must not race when persisting the shared application state."""
import threading
import unittest
from unittest.mock import patch

from macroflow.core import storage


class PluginSettingsConcurrencyTests(unittest.TestCase):
    def test_application_state_writes_are_serialized_and_snapshot_latest_settings(self):
        shared, writes = {'workbench': 1}, []
        entered, release, second_entered = (threading.Event() for _ in range(3))
        def write(_path, value):
            captured = dict(value)
            if threading.current_thread().name == 'first-settings':
                entered.set()
                release.wait(2)
            else:
                second_entered.set()
            writes.append(captured)
        with patch.object(storage, '_write_json', side_effect=write):
            first = threading.Thread(target=storage.save_app_settings, args=(shared,), name='first-settings')
            second = threading.Thread(target=storage.save_app_settings, args=(shared,), name='second-settings')
            first.start()
            self.assertTrue(entered.wait(1))
            shared['collection'] = 2
            second.start()
            try:
                self.assertFalse(second_entered.wait(.1), 'two plugins wrote the settings file concurrently')
            finally:
                release.set()
                first.join(2)
                second.join(2)
        self.assertEqual(writes[-1], {'workbench': 1, 'collection': 2})


if __name__ == '__main__':
    unittest.main()
