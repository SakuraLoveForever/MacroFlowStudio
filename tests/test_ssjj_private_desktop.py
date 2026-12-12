import ctypes
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_private_desktop as membership


class WindowApi:
    def __init__(self):
        self.windows = {1: [11], 2: [21]}
        self.owners = {11: 70, 21: 71}
        self.classes = {11: 'UnityWndClass'}
        self.styles = {}
        self.input_handle, self.host_desktop = 2, 2
        self.enum_fail = set()
        self.enum_windows_ok = True
        self.closed = []

    def GetUserObjectInformationW(self, desktop, index, value, size, needed):
        if index == 2:
            value.value = 'MacroFlowAdventure-fixture' if desktop == 1 else 'Default'
        elif index == 6:
            value._obj.value = desktop == self.input_handle
        else:
            return False
        return True

    def OpenInputDesktop(self, flags, inherit, access):
        return self.input_handle

    def CloseDesktop(self, desktop):
        self.closed.append(desktop)
        return True

    def GetThreadDesktop(self, thread):
        return self.host_desktop

    def GetWindowThreadProcessId(self, hwnd, owner):
        owner._obj.value = self.owners.get(hwnd, 0)
        return 1 if owner._obj.value else 0

    def GetClassNameW(self, hwnd, name, size):
        name.value = self.classes.get(hwnd, '')
        return len(name.value)

    def GetWindowLongW(self, hwnd, index):
        return self.styles.get(hwnd, 0)

    def EnumDesktopWindows(self, desktop, visit, data):
        if desktop in self.enum_fail:
            ctypes.set_last_error(0)
            return False
        return all(visit(hwnd, data) for hwnd in self.windows[desktop])

    def EnumWindows(self, visit, data):
        if not self.enum_windows_ok:
            return False
        return all(visit(hwnd, data) for hwnd in self.windows[self.host_desktop])


class OwnedDesktopMembershipTests(unittest.TestCase):
    def setUp(self):
        self.api = WindowApi()
        self.process = SimpleNamespace(pid=70, is_running=Mock(return_value=True))
        self.desktop = SimpleNamespace(handle=1, name='MacroFlowAdventure-fixture')
        patcher = patch.object(membership, '_desktop_api', return_value=self.api)
        patcher.start()
        self.addCleanup(patcher.stop)

    def check(self):
        return membership.owns_private_unity_windows(self.process, self.desktop)

    def test_exact_private_unity_and_complete_input_scan(self):
        self.assertTrue(self.check())
        self.assertEqual(self.api.closed, [2])

    def test_owned_input_window_or_missing_unity_class_blocks(self):
        self.api.owners[21] = 70
        self.assertFalse(self.check())
        self.api.owners[21] = 71
        self.api.classes[11] = 'HelperWindow'
        self.assertFalse(self.check())

    def test_active_private_desktop_or_process_exit_blocks(self):
        self.api.input_handle = 1
        self.assertFalse(self.check())
        self.assertEqual(self.api.closed, [])
        self.api.input_handle = 2
        self.process.is_running.side_effect = [True, False]
        self.assertFalse(self.check())

    def test_topmost_unity_root_blocks_and_topmost_helper_is_distinguished(self):
        self.api.windows[1].append(12)
        self.api.owners[12] = 70
        self.api.classes[12] = 'HelperWindow'
        self.api.styles[12] = 0x8
        report = membership.inspect_private_unity_windows(self.process, self.desktop)
        self.assertTrue(report.verified)
        self.assertEqual((report.unity_topmost, report.helper_topmost), (0, 1))

        self.api.styles[11] = 0x8
        report = membership.inspect_private_unity_windows(self.process, self.desktop)
        self.assertFalse(report.verified)
        self.assertEqual((report.unity_topmost, report.helper_topmost), (1, 1))

    def test_false_zero_enumeration_needs_a_separate_complete_active_scan(self):
        self.api.enum_fail.add(2)
        self.assertTrue(self.check())
        self.api.host_desktop = 1
        self.assertFalse(self.check())
        self.api.host_desktop = 2
        self.api.enum_windows_ok = False
        self.assertFalse(self.check())
        self.api.enum_fail = {1}
        self.assertFalse(self.check())


if __name__ == '__main__':
    unittest.main()
