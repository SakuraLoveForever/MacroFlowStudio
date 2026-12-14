"""One detection budget, using fake time and no visible game windows."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.execution import background_game_actions as actions
from macroflow.services import plugin_settings
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import _run_plugin_step, run_workflow
from macroflow.ui.qt.pages import plugins
from tests.test_qt_background_start import make_page


class SinglePluginWaitTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0.0
        self.messages = []
        self.cancelled = False
        self.paused_seconds = 0.0
        self.controller = Mock(status='等待后台画面')
        self.controller._capture.return_value = None
        self.controller.find_surface.return_value = None
        self.controller._match.return_value = None
        self.processes = Mock(return_value=[
            SimpleNamespace(pid=7, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)])
        for patcher in (
            patch.object(actions.time, 'monotonic', side_effect=lambda: self.clock),
            patch('psutil.process_iter', self.processes),
            patch.object(actions, 'AdventureRecovery', return_value=Mock(platform_supported=True, desktop=None)),
            patch.object(actions, 'AdventureEntry', return_value=self.controller),
            patch.object(actions, 'NewsPopupCloser', return_value=Mock(step=Mock(return_value=False))),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def wait(self, seconds):
        self.clock += seconds
        return not self.cancelled

    def run_action(self, kind, seconds=3, **options):
        return actions.run_background_game_action(
            kind, stopped=lambda: self.cancelled, wait=self.wait,
            progress=self.messages.append, wait_timeout_seconds=seconds,
            paused_seconds=lambda: self.paused_seconds, **options)

    def test_blocking_waits_for_late_lobby_then_completes(self):
        self.processes.side_effect = lambda *_: [] if self.clock < 6 else [
            SimpleNamespace(pid=7, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)]
        self.controller._capture.return_value = 'activity'
        self.controller._match.side_effect = lambda name, _frame: (
            {'center_x': 1, 'center_y': 2}
            if name == '精彩活动叉叉' and not self.controller._click.called else None)
        self.assertIs(self.run_action('lobby_popup_cleanup', seconds=60, block_until_success=True), True)
        self.assertGreater(self.clock, 3)
        self.controller._click.assert_called_once()
        self.assertFalse(any('已跳过' in message for message in self.messages))

    def test_blocking_waits_for_late_frames_in_each_visual_plugin(self):
        for kind in ('lobby_popup_cleanup', 'lobby_chat_collapse'):
            with self.subTest(kind=kind):
                self.clock = 0
                self.controller._click.reset_mock()
                self.controller._capture.side_effect = lambda *_: None if self.clock < 6 else 'ready'
                self.controller._match.side_effect = lambda name, _frame: (
                    {'center_x': 1, 'center_y': 2}
                    if name == '主线关卡' or (
                        name == '精彩活动叉叉' and not self.controller._click.called) else None)
                with patch.object(actions, '_chat_panel_expanded', return_value=False):
                    self.assertIs(self.run_action(kind, seconds=60, block_until_success=True), True)
                self.assertGreater(self.clock, 3)

    def test_blocking_waits_for_confirmation_without_repeating_click(self):
        self.controller._capture.return_value = 'activity'
        self.controller._match.side_effect = lambda name, _frame: (
            {'center_x': 1, 'center_y': 2}
            if name == '精彩活动叉叉' and self.clock < 6 else None)
        self.assertIs(self.run_action('lobby_popup_cleanup', seconds=60, block_until_success=True), True)
        self.assertEqual(self.clock, 6)
        self.controller._click.assert_called_once()

    def test_standalone_popup_cleanup_times_out_before_a_target_later_than_one_minute(self):
        self.controller._capture.return_value = 'game'
        self.controller._match.side_effect = lambda name, _frame: (
            {'center_x': 1, 'center_y': 2}
            if name == '精彩活动叉叉' and self.clock >= 91 and not self.controller._click.called
            else None)
        with self.assertRaisesRegex(actions.GameRuntimeFailure, '60 秒'):
            self.run_action('lobby_popup_cleanup', seconds=60, block_until_success=True)
        self.assertEqual(self.clock, 60)
        self.controller._click.assert_not_called()

    def test_blocking_scuffle_waits_for_late_reply_without_resending(self):
        reply = SimpleNamespace(error='', code=None, running=False)
        bridge = Mock(error='', master_socket=object())
        original_wait = self.wait

        def reply_after_budget(seconds):
            result = original_wait(seconds)
            if self.clock >= 6:
                reply.code = 1
            return result

        with patch.object(actions, 'ScuffleReply', return_value=reply), \
                patch.object(actions, 'AdventureBridge', return_value=bridge), \
                patch.object(self, 'wait', side_effect=reply_after_budget):
            self.assertIs(self.run_action('king_scuffle_afk', seconds=60, block_until_success=True), True)
        self.assertEqual(self.clock, 6)
        bridge.send.assert_called_once()
        bridge.close.assert_called_once()

    def test_blocking_can_stop_after_the_original_timeout(self):
        self.processes.return_value = []
        original_wait = self.wait

        def stop_later(seconds):
            result = original_wait(seconds)
            if self.clock >= 6:
                self.cancelled = True
            return result

        with patch.object(self, 'wait', side_effect=stop_later):
            self.assertIsNone(self.run_action('lobby_popup_cleanup', seconds=60, block_until_success=True))
        self.assertEqual(self.clock, 6)
        self.assertFalse(any('已跳过' in message for message in self.messages))

    def test_blocking_still_reports_real_send_errors(self):
        self.controller._capture.return_value = 'activity'
        self.controller._match.return_value = {'center_x': 1, 'center_y': 2}
        self.controller._click.return_value = False
        with self.assertRaisesRegex(RuntimeError, '结果未确认'):
            self.run_action('lobby_popup_cleanup', seconds=60, block_until_success=True)

    def test_no_lobby_waits_for_the_whole_budget_then_skips(self):
        self.processes.return_value = []
        self.assertIs(self.run_action('lobby_popup_cleanup'), False)
        self.assertEqual(self.clock, 3)
        self.assertIn('未检测到，已跳过', self.messages[-1])

    def test_no_frame_or_target_skips_each_finite_plugin_at_its_budget(self):
        for kind in ('lobby_popup_cleanup', 'lobby_chat_collapse'):
            for frame in (None, 'blank'):
                with self.subTest(kind=kind, frame=frame):
                    self.clock = 0.0
                    self.controller._capture.return_value = frame
                    with patch.object(actions, '_chat_panel_expanded', return_value=None):
                        self.assertIs(self.run_action(kind), False)
                    self.assertEqual(self.clock, 3)
                    self.assertIn('未检测到，已跳过', self.messages[-1])
        self.controller._click.assert_not_called()

    def test_popup_completion_exits_before_the_budget(self):
        self.controller._capture.side_effect = ['activity', 'clear']
        self.controller._match.side_effect = lambda name, frame: (
            {'center_x': 1, 'center_y': 2}
            if (name, frame) == ('精彩活动叉叉', 'activity') else None)
        self.assertIs(self.run_action('lobby_popup_cleanup', seconds=60), True)
        self.assertLess(self.clock, 60)
        self.controller._click.assert_called_once()

    def test_sent_chat_without_confirmation_is_an_error_and_is_not_resent(self):
        self.controller._capture.side_effect = lambda *_: (
            'expanded' if self.controller._capture.call_count == 1 else None)
        self.controller._match.return_value = {'center_x': 1, 'center_y': 2}
        with patch.object(actions, '_chat_panel_expanded', return_value=True):
            with self.assertRaisesRegex(RuntimeError, '结果未确认'):
                self.run_action('lobby_chat_collapse')
        self.controller._click.assert_called_once()

    def test_slow_capture_cannot_send_after_the_deadline(self):
        def capture(*_args):
            self.clock += 4
            return 'activity'

        self.controller._capture.side_effect = capture
        self.controller._match.return_value = {'center_x': 1, 'center_y': 2}
        self.assertIs(self.run_action('lobby_popup_cleanup'), False)
        self.controller._click.assert_not_called()

    def test_discovery_and_confirmation_share_one_budget(self):
        self.processes.side_effect = lambda *_: [] if self.clock < 1 else [
            SimpleNamespace(pid=7, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)]
        self.controller._capture.return_value = 'activity'
        self.controller._match.side_effect = lambda name, frame: (
            {'center_x': 1, 'center_y': 2} if name == '精彩活动叉叉' else None)
        with self.assertRaisesRegex(RuntimeError, '结果未确认'):
            self.run_action('lobby_popup_cleanup')
        self.assertEqual(self.clock, 3)

    def test_no_confirmed_account_connection_skips_without_sending(self):
        bridge = Mock(error='', master_socket=None, master_probe_status='等待账号连接')
        with patch.object(actions, 'AdventureBridge', return_value=bridge):
            self.assertIs(self.run_action('king_scuffle_afk'), False)
        self.assertEqual(self.clock, 3)
        bridge.send.assert_not_called()
        bridge.close.assert_called_once()

    def test_stop_during_detection_never_reports_skip_or_completion(self):
        def stop_wait(seconds):
            if seconds:
                self.cancelled = True
            self.clock += seconds
            return not self.cancelled

        with patch.object(self, 'wait', side_effect=stop_wait):
            self.assertIsNone(self.run_action('lobby_popup_cleanup'))
        self.assertTrue(self.cancelled)
        self.assertFalse(any('已跳过' in message for message in self.messages))

    def test_pause_does_not_shorten_the_detection_budget(self):
        original_wait = self.wait
        paused = False

        def pause_once(seconds):
            nonlocal paused
            if not paused:
                self.clock += 100
                self.paused_seconds += 100
                paused = True
            return original_wait(seconds)

        with patch.object(self, 'wait', side_effect=pause_once):
            self.assertIs(self.run_action('lobby_popup_cleanup'), False)
        self.assertEqual(self.clock, 103)

    def test_slow_matching_cannot_send_after_the_deadline(self):
        def match(_name, _frame):
            self.clock += 4
            return {'center_x': 1, 'center_y': 2}

        self.controller._capture.return_value = 'target'
        self.controller._match.side_effect = match
        for kind in ('lobby_popup_cleanup', 'lobby_chat_collapse'):
            with self.subTest(kind=kind):
                self.clock = 0
                with patch.object(actions, '_chat_panel_expanded', return_value=True):
                    self.assertIs(self.run_action(kind), False)
        self.controller._click.assert_not_called()

    def test_slow_surface_discovery_cannot_send_after_the_deadline(self):
        def find_surface(_recovery):
            self.clock += 4
            return SimpleNamespace(hwnd=5, client_size=(1024, 650))

        self.controller.find_surface.side_effect = find_surface
        self.assertIs(self.run_action('lobby_adventure_open'), False)
        self.controller.click_surface.assert_not_called()
        self.controller._capture.assert_not_called()

    def test_callback_overhead_consumes_the_detection_budget(self):
        self.processes.return_value = []
        original_wait = self.wait

        def slow_wait(seconds):
            self.clock += 1
            return original_wait(seconds)

        with patch.object(self, 'wait', side_effect=slow_wait):
            self.assertIs(self.run_action('lobby_popup_cleanup'), False)
        self.assertLessEqual(self.clock, 5)

    def test_expired_native_scan_preserves_unconfirmed_close_result(self):
        def scan(*_args, **_kwargs):
            if self.clock == 0:
                return True
            self.clock = 4
            return False

        with patch.object(actions, 'NewsPopupCloser', return_value=Mock(step=scan)):
            with self.assertRaisesRegex(RuntimeError, '结果未确认'):
                self.run_action('lobby_popup_cleanup')
        self.controller._capture.assert_not_called()


class SinglePluginIntegrationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = patch.object(plugin_settings, 'PLUGIN_SETTINGS_PATH', Path(folder.name) / 'plugins.json')
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_blocking_global_restart_cancels_wait_after_the_original_budget(self):
        plugin_settings.save_plugin_settings('lobby_popup_cleanup', {
            'wait_timeout_seconds': 3, 'block_until_success': True})
        clock = [0.0]
        playback = PlaybackService()
        playback.player.guard_settle_ms = 0
        playback._restart_impl = Mock(return_value=True)
        guards = Mock()
        guards.poll.side_effect = lambda **kwargs: (
            {'actions': [{'type': 'restart_workflow', 'restart_workflow_target_row': 1}]}
            if clock[0] >= 6 else None)
        playback.set_guard_poll(guards.poll)

        def wait(_playback, seconds):
            clock[0] += seconds

        with patch('macroflow.services.workflow._wait_active', side_effect=wait), \
                patch.object(actions.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch('psutil.process_iter', return_value=[]), \
                patch('macroflow.services.workflow._log') as log:
            _run_plugin_step(playback, {'plugin': 'lobby_popup_cleanup'}, guards, 0)
        self.assertEqual(clock[0], 6)
        playback._restart_impl.assert_called_once()
        self.assertFalse(any('已跳过' in str(call) for call in log.call_args_list))

    def test_saved_settings_expose_timeout_and_blocking_mode(self):
        saved = plugin_settings.save_plugin_settings('lobby_popup_cleanup', {
            'before_ms': 20000, 'wait_until_success': False, 'wait_timeout_seconds': 60})
        self.assertEqual(saved, {'wait_timeout_seconds': 120, 'block_until_success': True,
                                 'entry_wait_enabled': False, 'entry_wait_seconds': 3})
        self.assertEqual(plugin_settings.get_plugin_settings('game_server'), {'server_id': 1})
        self.assertEqual(plugin_settings.get_plugin_settings('adventure_rooms'), {})

    def test_unconfirmed_detection_routes_failure_instead_of_advancing_as_success(self):
        from macroflow.execution import background_game_actions

        clock = [0.0]
        playback = PlaybackService()
        workflow = Workflow(steps=[
            {'kind': 'plugin', 'plugin': 'lobby_popup_cleanup', 'before_ms': 20000},
            {'kind': 'module'},
        ])
        plugin_settings.save_plugin_settings('lobby_popup_cleanup', {'wait_timeout_seconds': 3})

        def wait(_playback, seconds):
            clock[0] += seconds

        with patch('macroflow.services.workflow._wait_active', side_effect=wait), \
                patch.object(background_game_actions.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch('psutil.process_iter', return_value=[]), \
                patch('macroflow.services.workflow._run_module_step', return_value=True) as next_step, \
                patch('macroflow.services.workflow._wait_before_replay', side_effect=lambda *_args: playback.player.stop_event.set()):
            result = run_workflow(playback, workflow, include_global_modules=False)
        self.assertFalse(result['ok'])
        self.assertEqual(clock[0], 120)
        next_step.assert_not_called()

    def test_zero_duration_checkpoint_honours_global_restart_before_detection(self):
        playback = PlaybackService()
        playback.player.guard_settle_ms = 0
        playback._restart_impl = Mock(return_value=True)
        guards = Mock()
        guards.poll.return_value = {
            'actions': [{'type': 'restart_workflow', 'restart_workflow_target_row': 1}]}
        playback.set_guard_poll(guards.poll)

        def detect(_kind, **options):
            options['wait'](0)

        with patch('macroflow.services.workflow.run_background_game_action', side_effect=detect):
            _run_plugin_step(playback, {'plugin': 'lobby_popup_cleanup'}, guards, 0)
        playback._restart_impl.assert_called_once()
        guards.poll.assert_called_once_with()

    def test_real_global_restart_during_detection_reaches_requested_row(self):
        playback = PlaybackService()
        playback.player.guard_settle_ms = 0
        guard_service = Mock()
        guard_service.poll.return_value = {
            'actions': [{'type': 'restart_workflow', 'restart_workflow_target_row': 2}]}
        workflow = Workflow(steps=[
            {'kind': 'plugin', 'plugin': 'lobby_popup_cleanup'},
            {'kind': 'module'},
        ])
        with patch('macroflow.services.workflow.GuardService', return_value=guard_service), \
                patch.object(actions, 'game_processes') as processes, \
                patch('macroflow.services.workflow._run_module_step', return_value=True) as next_step:
            result = run_workflow(playback, workflow)
        self.assertTrue(result['ok'])
        next_step.assert_called_once()
        processes.assert_not_called()

    def test_immediate_run_pause_does_not_shorten_detection_budget(self):
        clock = [0.0]
        paused = False

        def pause_once():
            nonlocal paused
            if not paused:
                clock[0] += 100
                player._total_pause_seconds += 100
                paused = True

        page = make_page()
        player = page.context.playback.player
        player.wait_while_paused = pause_once
        with patch.object(page.context.playback, 'start_background_job', return_value=True) as start, \
                patch.object(actions.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(actions.time, 'sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                patch('psutil.process_iter', return_value=[]):
            plugins.PluginsPage.run_background_game(page, 'lobby_popup_cleanup')
            with self.assertRaisesRegex(actions.GameRuntimeFailure, '120 秒'):
                start.call_args.args[0]()
        self.assertTrue(page._background_status['lobby_popup_cleanup'].startswith('失败：'))
        self.assertEqual(clock[0], 220)

    def test_immediate_run_displays_skipped_instead_of_completed(self):
        page = make_page()
        with patch.object(page.context.playback, 'start_background_job', return_value=True) as start, \
                patch.object(plugins, 'run_background_game_action', return_value=False):
            plugins.PluginsPage.run_background_game(page, 'lobby_popup_cleanup')
            start.call_args.args[0]()
        self.assertEqual(page._background_status['lobby_popup_cleanup'], '未检测到，已跳过')


class WorkflowPopupCleanupDeadlineTests(unittest.TestCase):
    def setUp(self):
        # Exercise the real replay/reset path against an empty OS process inventory.
        self.enterContext(patch('macroflow.execution.player.apps.close_targets', return_value=[]))
        self.enterContext(patch('macroflow.services.workflow.close_targets', return_value=[]))
        self.clock = 0.0
        self.stop_at = 190.0  # Bound the test when running against the old indefinite wait.
        self.pause_for = 0.0
        self.events = []
        self.rows = []
        self.playback = PlaybackService(on_event=self.events.append)
        self.controller = Mock(status='等待后台画面')
        self.controller._capture.return_value = 'game'
        self.controller._match.return_value = None
        self.config = {'block_until_success': True, 'wait_timeout_seconds': 120}
        self.plan = Workflow(steps=[
            {'kind': 'module', 'label': 'first', 'repeats': 0, 'original_repeats': 1},
            {'kind': 'plugin', 'plugin': 'lobby_popup_cleanup', 'repeats': 1},
            {'kind': 'module', 'label': 'next', 'repeats': 1},
        ])

        self.enterContext(patch.object(actions.time, 'monotonic', side_effect=lambda: self.clock))
        lobby = SimpleNamespace(pid=7, name=lambda: 'AirLobbyPreloader.exe')
        self.enterContext(patch.object(actions, 'game_processes', return_value=[lobby]))
        self.enterContext(patch.object(actions, 'AdventureRecovery', return_value=Mock(platform_supported=True)))
        self.entry_factory = self.enterContext(patch.object(actions, 'AdventureEntry', return_value=self.controller))
        self.enterContext(patch.object(actions, 'NewsPopupCloser', return_value=Mock(step=Mock(return_value=False))))
        self.enterContext(patch('macroflow.services.workflow.get_plugin_settings', return_value=self.config))
        self.enterContext(patch('macroflow.services.workflow._wait_active', side_effect=self.wait))
        self.enterContext(patch('macroflow.services.workflow._run_module_step', side_effect=self.run_row))

    def wait(self, playback, seconds):
        if seconds <= 0:
            return
        if self.pause_for:
            self.clock += self.pause_for
            playback.player._total_pause_seconds += self.pause_for
            self.pause_for = 0.0
        self.clock += seconds
        if self.clock - playback.player._total_pause_seconds >= self.stop_at:
            playback.player.stop_event.set()

    def run_row(self, playback, step, *_args):
        self.rows.append((step['label'], self.clock, step['repeats']))
        if step['label'] == 'first':
            playback.player.stop_event.set()
        return True

    def execute(self):
        return run_workflow(self.playback, self.plan, start_index=1, include_global_modules=False)

    def test_unseen_activity_replays_consumed_first_row_after_two_minutes(self):
        self.execute()
        self.assertEqual(self.rows, [('first', 120.0, 1)])
        self.controller._click.assert_not_called()
        self.assertEqual(self.entry_factory.call_args.kwargs.get('capture_timeout'), 2)
        logs = [event['text'] for event in self.events if event['kind'] == 'log']
        self.assertTrue(any('后台弹窗清理' in line and '120 秒' in line and '从第 1 行开始' in line
                            for line in logs))

    def test_long_finite_setting_is_capped_at_two_minutes(self):
        self.config.update(block_until_success=False, wait_timeout_seconds=300)
        self.execute()
        self.assertEqual(self.rows, [('first', 120.0, 1)])

    def test_short_internal_workflow_budget_reports_failure_instead_of_skipping(self):
        self.config.update(block_until_success=False, wait_timeout_seconds=20)
        self.assertFalse(self.execute()['ok'])
        self.assertEqual(self.rows, [('first', 20.0, 1)])
        self.controller._click.assert_not_called()

    def test_pause_does_not_count_toward_two_minutes(self):
        self.pause_for = 90.0
        self.execute()
        self.assertEqual(self.rows, [('first', 210.0, 1)])

    def test_stop_at_deadline_prevents_replay(self):
        self.stop_at = 60.0
        self.assertFalse(self.execute()['ok'])
        self.assertEqual(self.clock, 60.0)
        self.assertEqual(self.rows, [])
        logs = [event['text'] for event in self.events if event['kind'] == 'log']
        self.assertFalse(any('重新执行工作流' in line for line in logs))

    def test_activity_confirmed_before_deadline_advances_without_replay(self):
        self.controller._match.side_effect = lambda name, _frame: (
            {'center_x': 1, 'center_y': 2}
            if name == '精彩活动叉叉' and 55 <= self.clock < 58 else None)
        self.assertTrue(self.execute()['ok'])
        self.assertEqual(self.rows, [('next', 58.5, 1)])
        self.controller._click.assert_called_once()


if __name__ == '__main__':
    unittest.main()
