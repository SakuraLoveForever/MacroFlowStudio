"""Keep the native failure that explains a failed game desktop binding."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pywintypes

from macroflow.execution.adventure_desktop import BackgroundDesktop


class DesktopProbeErrorTests(unittest.TestCase):
    def test_native_error_identifies_process_thread_and_failed_api(self):
        process = Mock(pid=777)
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(88,)))
        for api in ('GetThreadDesktop', 'GetUserObjectInformation'):
            with self.subTest(api=api):
                native_error = pywintypes.error(5, api, 'Access is denied')
                handle = Mock()
                with patch('win32service.GetThreadDesktop', return_value=handle) as thread_desktop, \
                        patch('win32service.GetUserObjectInformation') as information, \
                        patch('win32service.OpenDesktop') as open_desktop:
                    (thread_desktop if api == 'GetThreadDesktop' else information).side_effect = native_error
                    with self.assertRaises(RuntimeError) as failure:
                        BackgroundDesktop.open_for_process(process)
                message = str(failure.exception)
                for detail in ('PID 777', 'TID 88', api, 'Win32 5'):
                    self.assertIn(detail, message)
                self.assertIs(failure.exception.__cause__, native_error)
                self.assertNotIn('Access is denied', message)
                open_desktop.assert_not_called()
                process.terminate.assert_not_called()
                process.kill.assert_not_called()
                if api == 'GetUserObjectInformation':
                    handle.Detach.assert_called_once()
                handle.CloseDesktop.assert_not_called()


if __name__ == '__main__':
    unittest.main()
