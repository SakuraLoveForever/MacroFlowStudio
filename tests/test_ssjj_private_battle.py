from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock, patch

from macroflow.execution import ssjj_private_battle as battle


class PrivateBattleTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=Path('.tmp'))
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.launcher_path = root / 'WDlauncher.exe'
        self.unity_path = root / 'battle' / '1_64' / 'SSJJ_BattleClient_Unity.exe'
        self.unity_path.parent.mkdir(parents=True)
        self.launcher_path.touch()
        self.unity_path.touch()
        self.desktop = SimpleNamespace(handle=1, name='MacroFlowAdventure-fixture', station='WinSta0')
        self.gate = battle.PrivateBattle(self.desktop, self.launcher_path, self.unity_path)

    def test_start_arms_exact_launcher_before_resuming_its_primary_thread(self):
        import win32con

        handle, thread, steps = Mock(), Mock(), []
        launcher = Mock(pid=21)
        launcher.exe.return_value = str(self.launcher_path)
        launcher.is_running.return_value = True
        frida = SimpleNamespace(__version__='17.26.1')
        with patch.dict('sys.modules', frida=frida), \
                patch.object(battle, 'is_private_desktop', return_value=True), \
                patch.object(battle.psutil, 'Process', return_value=launcher), \
                patch.object(battle.win32process, 'CreateProcess', return_value=(handle, thread, 21, 22)) as create, \
                patch.object(battle._CreateGate, 'prepare', side_effect=lambda *a: steps.append('arm') or True), \
                patch.object(battle.win32process, 'ResumeThread', side_effect=lambda *a: steps.append('resume') or 1) as resume:
            result = self.gate.start([str(self.launcher_path), 'fixture'], 'validated-token', env={})
        self.assertEqual(steps, ['arm', 'resume'])
        self.assertEqual(result.pid, 21)
        self.assertTrue(create.call_args.args[5] & win32con.CREATE_SUSPENDED)
        self.assertEqual(create.call_args.args[8].lpDesktop, 'WinSta0\\MacroFlowAdventure-fixture')
        resume.assert_called_once_with(thread)
        thread.Close.assert_called_once()

    def test_active_desktop_or_wrong_frida_cannot_create_a_launcher(self):
        frida = SimpleNamespace(__version__='17.24.3')
        with patch.dict('sys.modules', frida=frida), \
                patch.object(battle.win32process, 'CreateProcess') as create, \
                patch.object(battle, 'is_private_desktop', return_value=True):
            with self.assertRaises(RuntimeError):
                self.gate.start([str(self.launcher_path), 'fixture'], 'validated-token')
            frida.__version__ = '17.26.1'
            with patch.object(battle, 'is_private_desktop', return_value=False), self.assertRaises(RuntimeError):
                self.gate.start([str(self.launcher_path), 'fixture'], 'validated-token')
        create.assert_not_called()

    def test_cancel_while_loading_guard_prevents_resume_and_aborts_exact_child(self):
        self.gate._state = 'awaiting_child'
        child = Mock(process=Mock(pid=32))
        child.abort.return_value = True
        with patch.object(self.gate, '_claim_child', return_value=child), \
                patch.object(self.gate, '_install_cursor_guard', side_effect=lambda *a: self.gate.cancel_pending()), \
                patch.object(self.gate, '_cursor_ready', return_value=True), \
                patch.object(battle, 'is_private_desktop', return_value=True), self.assertRaises(RuntimeError):
            self.gate.protect_child()
        child.resume.assert_not_called()
        child.abort.assert_called_once()
        self.assertIsNone(self.gate.guarded_process)

    def test_failed_guard_aborts_without_releasing_primary_thread(self):
        self.gate._state = 'awaiting_child'
        child = Mock(process=Mock(pid=32))
        child.abort.return_value = True
        with patch.object(self.gate, '_claim_child', return_value=child), \
                patch.object(self.gate, '_install_cursor_guard', side_effect=RuntimeError('private arg')), \
                self.assertRaisesRegex(RuntimeError, 'guard'):
            self.gate.protect_child()
        child.resume.assert_not_called()
        child.abort.assert_called_once()
        self.assertNotIn('private arg', str(self.gate.status()))

    def test_guarded_child_exit_drains_the_launcher_instead_of_reentering_startup(self):
        self.gate._state = 'guarded'
        child = self.gate._child = Mock(process=Mock(pid=32))
        self.gate._guard, self.gate._script = Mock(is_detached=False), Mock(is_destroyed=False)
        child.process.is_running.return_value = True
        self.assertIs(self.gate.guarded_process, child.process)
        child.process.is_running.return_value = False
        self.assertEqual(self.gate.status()['state'], 'returning')
        self.assertIsNone(self.gate.guarded_process)

    def test_close_waits_for_exit_and_confirmed_detach_before_releasing_handles(self):
        self.gate.launcher = SimpleNamespace(handle=Mock(), pid=21)
        self.gate._launcher_thread = Mock()
        self.gate._create_gate = Mock()
        self.gate._create_gate.close.side_effect = [False, True]
        with patch.object(battle.PrivateBattle, 'physically_exited', new_callable=PropertyMock) as exited:
            exited.return_value = False
            self.assertFalse(self.gate.close())
            self.gate._create_gate.close.assert_not_called()
            exited.return_value = True
            self.assertFalse(self.gate.close())
            self.gate.launcher.handle.Close.assert_not_called()
            self.assertTrue(self.gate.close())
            self.assertTrue(self.gate.close())
        self.gate.launcher.handle.Close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
