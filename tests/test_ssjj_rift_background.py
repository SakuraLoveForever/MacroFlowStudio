from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_rift_background as background


class RiftBackgroundTests(TestCase):
    def setUp(self):
        self.air = Mock()
        self.air.current.return_value = True
        self.air.process.is_running.return_value = True
        self.installation = SimpleNamespace(air=self.air, launcher_path=Path('WDlauncher.exe'),
                                            unity_path=Path('ssjj_battleclient_unity.exe'))
        self.capture, self.desktop, self.battle, self.worker = Mock(), Mock(), Mock(), Mock()
        self.capture.prepare.return_value = self.capture.arm.return_value = True
        self.capture.reset.return_value = self.capture.close.return_value = True
        self.capture.status.return_value = {'state': 'armed', 'captured': True, 'blocked': 1}
        self.desktop.visible = False
        self.capture.launch_environment.return_value = {'SSJJ_PLATFORM': '4399'}
        self.battle.guarded_process = None
        self.battle.physically_exited = False
        self.battle.status.return_value = {'state': 'awaiting_child', 'launcher_pid': 23}
        self.worker.is_alive.return_value = False
        self.membership = self.enterContext(patch.object(background, 'owns_private_unity_windows', return_value=False))
        self.enterContext(patch.object(background, 'installation', return_value=self.installation))
        self.endpoint_check = self.enterContext(patch.object(background, 'exact_endpoints'))
        self.enterContext(patch.object(background, 'AirLaunchCapture', return_value=self.capture))
        self.desktop_type = self.enterContext(patch.object(background, 'BackgroundDesktop', return_value=self.desktop))
        self.enterContext(patch.object(background, 'is_private_desktop', return_value=True))
        self.battle_type = self.enterContext(patch.object(background, 'PrivateBattle', return_value=self.battle))
        self.thread = self.enterContext(patch.object(background, 'Thread', return_value=self.worker))
        self.owner = background.RiftBackground(self.air.process)
        self.assertTrue(self.owner.prepare())

    def test_missing_endpoint_is_checked_before_allocating_desktop(self):
        owner = background.RiftBackground(self.air.process)
        self.desktop_type.reset_mock()
        self.capture.prepare.reset_mock()
        self.endpoint_check.side_effect = RuntimeError('endpoint observation pending')

        with self.assertRaisesRegex(RuntimeError, 'endpoint observation pending'):
            owner.prepare()

        self.desktop_type.assert_not_called()
        self.capture.prepare.assert_not_called()

    def _start(self):
        self.assertTrue(self.owner.arm('7', 11))
        self.capture.take.return_value = 'opaque fixture body'
        command = SimpleNamespace(argv=('wd.exe', 'opaque URL'), boot_token='opaque token',
                                  unity_path=self.installation.unity_path)
        with patch.object(background, 'owned_launch_command', return_value=command) as validate:
            self.assertFalse(self.owner.start('8', 11))
            self.assertFalse(self.owner.start('7', 12))
            self.assertFalse(self.owner.start('7', 11.0))
            self.capture.take.assert_not_called()
            self.assertTrue(self.owner.start('7', 11))
            self.assertFalse(self.owner.start('7', 11))
        validate.assert_called_once_with('opaque fixture body', installation=self.installation,
                                         room_id='7', character_id=11)
        self.battle.start.assert_called_once()
        self.assertEqual(self.battle.start.call_args.args, (command.argv, command.boot_token))
        self.assertEqual(self.battle.start.call_args.kwargs['env']['SSJJ_PLATFORM'], '4399')
        self.worker.start.assert_called_once()

    def test_exact_attempt_launches_once_and_only_verified_private_process_is_exposed(self):
        self._start()
        process = self.battle.guarded_process = Mock(pid=28)
        self.assertIsNone(self.owner.guarded_process)
        self.membership.return_value = True
        self.assertIs(self.owner.guarded_process, process)
        self.membership.assert_called_with(process, self.desktop)
        self.owner.cancel_pending()
        self.assertIs(self.owner.guarded_process, process)
        self.assertEqual(self.owner.status()['state'], 'guarded')
        self.assertIs(self.owner.desktop, self.desktop)
        self.assertNotIn('opaque', repr(self.owner.status()))

    def test_reset_and_close_require_both_terminal_receipt_and_physical_exit(self):
        self._start()
        self.assertFalse(self.owner.reset(terminal=True))
        self.assertFalse(self.owner.close())
        self.battle.physically_exited = True
        self.worker.is_alive.return_value = True
        self.assertFalse(self.owner.reset(terminal=True))
        self.worker.is_alive.return_value = False
        self.assertFalse(self.owner.reset(terminal=False))
        self.assertFalse(self.owner.close())
        self.capture.reset.assert_not_called()
        self.assertTrue(self.owner.reset(terminal=True))
        self.battle.close.assert_called_once()
        self.capture.reset.assert_called_once_with(terminal=True)
        self.assertTrue(self.owner.close())
        self.desktop.close.assert_called_once()

    def test_returning_child_cannot_be_reclassified_as_a_startup_attempt(self):
        self._start()
        self.battle.status.return_value = {'state': 'returning', 'launcher_pid': 23, 'unity_pid': 28}
        self.battle.guarded_process = Mock(pid=28)
        self.membership.return_value = True  # Exit can occur after the guarded-process check.
        self.assertEqual(self.owner.status()['state'], 'returning')
        self.assertFalse(self.owner.reset(terminal=True))
        self.battle.physically_exited = True
        self.assertEqual(self.owner.status()['state'], 'exited')

    def test_protected_child_without_a_verified_window_does_not_report_launching(self):
        self._start()
        self.battle.status.return_value = {'state': 'guarded', 'launcher_pid': 23, 'unity_pid': 28}
        self.battle.guarded_process = Mock(pid=28)
        self.assertIsNone(self.owner.guarded_process)
        self.assertEqual(self.owner.status()['state'], 'awaiting_private_window')

    def test_uncertain_arm_retains_ownership_until_exact_unsent_proof(self):
        self.capture.arm.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.owner.arm('7', 11)
        self.assertFalse(self.owner.close())
        self.assertFalse(self.owner.arm('8', 11))
        self.assertTrue(self.owner.reset(terminal=True))
        self.assertTrue(self.owner.close())

    def test_air_exit_does_not_close_while_private_chain_is_alive(self):
        self._start()
        self.air.process.is_running.return_value = False
        self.assertFalse(self.owner.close())
        self.capture.close.assert_not_called()
        self.battle.physically_exited = True
        self.assertTrue(self.owner.close())
        self.capture.reset.assert_not_called()
        self.capture.close.assert_called_once()

    def test_close_never_switches_a_desktop_reported_as_visible(self):
        self.desktop.visible = True
        self.assertFalse(self.owner.close())
        self.desktop.close.assert_not_called()
        self.capture.close.assert_not_called()

    def test_identity_match_without_approved_options_can_only_offer_cleanup_evidence(self):
        self.assertTrue(self.owner.arm('7', 11))
        self.capture.take.return_value = 'opaque invalid body'
        with (patch.object(background, 'owned_launch_command', side_effect=ValueError('secret')),
              patch.object(background, 'suppressed_for_room', return_value=True)):
            self.assertFalse(self.owner.start('7', 11))
        self.assertTrue(self.owner.suppressed_without_child)
        self.assertFalse(self.owner.close())
        self.assertNotIn('secret', repr(self.owner.status()))
        self.battle_type.assert_not_called()

    def test_can_prove_exact_suppression_for_stop_without_launching_a_child(self):
        self.assertTrue(self.owner.arm('7', 11))
        self.capture.take.return_value = 'opaque blocked body'
        with patch.object(background, 'suppressed_for_room', return_value=True) as matches:
            self.assertFalse(self.owner.confirm_suppressed_without_child('8', 11))
            self.capture.take.assert_not_called()
            self.assertTrue(self.owner.confirm_suppressed_without_child('7', 11))
        matches.assert_called_once_with('opaque blocked body', room_id='7', character_id=11)
        self.assertTrue(self.owner.suppressed_without_child)
        self.battle_type.assert_not_called()

    def test_stop_after_capture_blocks_creating_the_private_launcher(self):
        self.assertTrue(self.owner.arm('7', 11))
        self.capture.take.return_value = 'opaque blocked body'
        command = SimpleNamespace(argv=('wd.exe', 'opaque URL'), boot_token='opaque token',
                                  unity_path=self.installation.unity_path)
        allowed = Mock(side_effect=[True, False])
        with patch.object(background, 'owned_launch_command', return_value=command):
            self.assertFalse(self.owner.start('7', 11, before_start=allowed))
        self.assertTrue(self.owner.suppressed_without_child)
        self.battle_type.assert_not_called()
