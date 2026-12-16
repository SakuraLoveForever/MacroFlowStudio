"""Finite game actions use fake processes, windows and protocol replies only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution import background_game_actions as actions
from macroflow.core import storage
from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.core.modules import image_module_for_key
from macroflow.execution.adventure_entry import AdventureEntry
from macroflow.execution.adventure_login_cache import AdventureLoginCache


class BackgroundGameActionsTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0
        self.stop = False
        self.progress = Mock()
        self.patches = [patch.object(actions, 'AdventureRecovery'),
                        patch.object(actions, 'NewsPopupCloser'),
                        patch('psutil.process_iter', return_value=[
                            Mock(pid=7, **{'name.return_value': 'AirLobbyPreloader.exe'})]),
                        patch.object(actions.time, 'monotonic', side_effect=lambda: self.clock)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        actions.AdventureRecovery.return_value.platform_supported = True
        actions.AdventureRecovery.return_value.desktop = None
        actions.NewsPopupCloser.return_value.step.return_value = False

    def wait(self, seconds):
        self.clock += seconds
        return not self.stop

    def run_action(self, name, **options):
        options.setdefault('wait_timeout_seconds', 20)
        return actions.run_background_game_action(name, stopped=lambda: self.stop,
                                                   wait=self.wait, progress=self.progress,
                                                   **options)

    def bridge(self, reply=None):
        def factory(receiver):
            bridge = Mock(error='', master_socket=1, rpg_socket=None)
            if reply is not None:
                bridge.send.side_effect = lambda *a: receiver.receive({
                    'functionName': 'callbackStartKingScuffleAfk', 'parameters': reply})
            self.created_bridge = bridge
            return bridge
        return patch.object(actions, 'AdventureBridge', side_effect=factory)

    def popup_repository(self, *, news_enabled=False, activity_enabled=True):
        import cv2
        import numpy as np

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(storage, 'BASE_DIR', root))
        self.enterContext(patch.object(storage, 'TEMPLATE_REGIONS_PATH', root / 'modules.json'))
        objects = {}
        frames = {}
        random = np.random.default_rng(3)
        clear = np.zeros((650, 1024, 3), dtype=np.uint8)
        for name, enabled in (('资讯叉叉', news_enabled), ('精彩活动叉叉', activity_enabled)):
            template = random.integers(0, 256, size=(20, 20, 3), dtype=np.uint8)
            path = root / f'{name}.png'
            path.write_bytes(cv2.imencode('.png', template)[1].tobytes())
            key = f'images\\部分\\{name}.png'
            objects[f'recognition:{name}'] = new_recognition_module(
                name=name, enabled=enabled, template=path.name,
                region=[0, 0, 1024, 650], threshold=.99)
            objects[key] = new_action_module(
                name=name, enabled=False, recognition_key=f'recognition:{name}')
            image = clear.copy()
            image[100:120, 800:820] = template
            frames[name] = (image, (0, 0), 11, (0, 0, 1024, 650))
        frames['clear'] = (clear, (0, 0), 11, (0, 0, 1024, 650))
        storage.save_module_objects(objects)
        return objects, frames

    def test_cleanup_disabled_optional_news_uses_real_module_resolution_and_confirmation(self):
        _, frames = self.popup_repository()
        before = storage.TEMPLATE_REGIONS_PATH.read_bytes()
        with patch.object(AdventureEntry, '_capture', side_effect=[frames['精彩活动叉叉'], frames['clear']]) as capture, \
                patch.object(AdventureEntry, '_click', return_value=True) as click:
            self.assertIs(self.run_action('lobby_popup_cleanup', workflow_context=True), True)
        self.assertEqual(capture.call_count, 2)
        self.assertEqual([call.args[0] for call in click.call_args_list], ['精彩活动叉叉'])
        self.progress.assert_any_call('已确认精彩活动关闭，后台清理完成')
        self.assertEqual(storage.TEMPLATE_REGIONS_PATH.read_bytes(), before)
        self.assertIsNone(AdventureEntry()._match('资讯叉叉', None))
        with self.assertRaisesRegex(ValueError, '模块已禁用：资讯叉叉'):
            image_module_for_key(r'images\部分\资讯叉叉.png')

    def test_cleanup_uses_enabled_recognitions_when_both_action_wrappers_are_disabled(self):
        _, frames = self.popup_repository(news_enabled=True)
        with patch.object(AdventureEntry, '_capture', side_effect=[
                frames['资讯叉叉'], frames['精彩活动叉叉'], frames['clear']]), \
                patch.object(AdventureEntry, '_click', return_value=True) as click:
            self.assertIs(self.run_action('lobby_popup_cleanup', workflow_context=True), True)
        self.assertEqual([call.args[0] for call in click.call_args_list], ['资讯叉叉', '精彩活动叉叉'])

    def test_disabled_optional_news_does_not_complete_without_observing_activity(self):
        _, frames = self.popup_repository()
        with patch.object(AdventureEntry, '_capture', return_value=frames['clear']), \
                patch.object(AdventureEntry, '_click') as click:
            self.assertIs(self.run_action('lobby_popup_cleanup', wait_timeout_seconds=3), False)
        click.assert_not_called()
        self.assertFalse(any('清理完成' in call.args[0] for call in self.progress.call_args_list))

    def test_disabled_optional_news_keeps_activity_retry_limit_and_confirmation(self):
        _, frames = self.popup_repository()
        with patch.object(AdventureEntry, '_capture', return_value=frames['精彩活动叉叉']), \
                patch.object(AdventureEntry, '_click', return_value=True) as click:
            with self.assertRaisesRegex(actions.GameRuntimeFailure, '已尝试 3 次仍未关闭'):
                self.run_action('lobby_popup_cleanup', workflow_context=True)
        self.assertEqual([call.args[0] for call in click.call_args_list], ['精彩活动叉叉'] * 3)
        self.assertFalse(any('清理完成' in call.args[0] for call in self.progress.call_args_list))

    def test_disabled_optional_news_does_not_hide_required_activity_errors(self):
        _, frames = self.popup_repository(activity_enabled=False)
        with patch.object(AdventureEntry, '_capture', return_value=frames['精彩活动叉叉']), \
                patch.object(AdventureEntry, '_click') as click:
            with self.assertRaisesRegex(ValueError, '模块已禁用：精彩活动叉叉'):
                self.run_action('lobby_popup_cleanup', workflow_context=True)
        click.assert_not_called()
        self.assertFalse(any('清理完成' in call.args[0] for call in self.progress.call_args_list))

    def test_optional_news_missing_ambiguous_or_non_image_recognition_stays_an_error(self):
        objects, frames = self.popup_repository(news_enabled=True)
        missing = {key: obj for key, obj in objects.items() if key != 'recognition:资讯叉叉'}
        ambiguous = {**objects, 'duplicate': dict(objects['recognition:资讯叉叉'])}
        non_image = {**objects, 'recognition:资讯叉叉': {**objects['recognition:资讯叉叉'], 'recognize': 'text'}}
        for broken, message in ((missing, '不存在'), (ambiguous, '不唯一'), (non_image, '图像')):
            with self.subTest(message=message):
                storage.save_module_objects(broken)
                with patch.object(AdventureEntry, '_capture', return_value=frames['精彩活动叉叉']), \
                        patch.object(AdventureEntry, '_click') as click:
                    with self.assertRaisesRegex(ValueError, message):
                        self.run_action('lobby_popup_cleanup', workflow_context=True)
                click.assert_not_called()

    def test_shared_adventure_entry_skips_disabled_optional_news(self):
        _, frames = self.popup_repository()
        objects = storage.load_module_objects()
        objects[r'images\部分\主线关卡.png'] = new_recognition_module(
            name='主线关卡', template='资讯叉叉.png', region=[0, 0, 1024, 650], threshold=.99)
        storage.save_module_objects(objects)
        entry = AdventureEntry(template_reference_width=1024)
        with patch.object(entry, '_capture', return_value=frames['精彩活动叉叉']), \
                patch.object(entry, '_click', return_value=True) as click:
            self.assertFalse(entry.step(SimpleNamespace(), threading.Event(), 0))
        self.assertEqual(click.call_args.args[0], '精彩活动叉叉')

    def test_afk_waits_for_positive_confirmation_and_sends_only_once(self):
        with self.bridge([1, 123]):
            self.run_action('king_scuffle_afk')
        self.created_bridge.send.assert_called_once()
        self.assertEqual(self.created_bridge.send.call_args.args[:3],
                         ('master', 'kingScuffleStartAfk', []))
        self.created_bridge.close.assert_called_once_with()

    def test_afk_rejection_skips_without_resend(self):
        with self.bridge([2, 123]):
            self.assertIs(self.run_action('king_scuffle_afk'), False)
        self.created_bridge.send.assert_called_once()
        self.created_bridge.close.assert_called_once_with()
        self.assertIn('服务器拒绝开启乱斗托管', self.progress.call_args.args[0])

    def test_afk_timeout_still_fails_without_resend(self):
        with self.bridge(None):
            with self.assertRaisesRegex(actions.GameRuntimeFailure, '结果未确认'):
                self.run_action('king_scuffle_afk')
        self.created_bridge.send.assert_called_once()
        self.created_bridge.close.assert_called_once_with()

    def test_cancelled_action_does_not_attach_or_send(self):
        self.stop = True
        with self.bridge() as factory:
            self.run_action('king_scuffle_afk')
        factory.assert_not_called()


    def test_missing_game_waits_then_skips_without_attaching(self):
        with patch('psutil.process_iter', return_value=[]):
            self.assertIs(self.run_action('lobby_adventure_open'), False)
        actions.AdventureRecovery.assert_not_called()
        self.assertEqual(self.clock, 20)
        self.assertIn('未检测到，已跳过', self.progress.call_args.args[0])


    def test_unavailable_lobby_surface_is_retried_until_the_budget_expires(self):
        with patch.object(actions, 'AdventureEntry') as entry:
            entry.return_value.find_surface.return_value = None
            self.assertIs(self.run_action('lobby_adventure_open'), False)
        self.assertGreater(entry.return_value.find_surface.call_count, 1)
        self.assertEqual(self.clock, 20)
        entry.return_value._capture.assert_not_called()
        entry.return_value._click.assert_not_called()

    def test_chat_clicks_once_and_waits_for_two_collapsed_frames(self):
        with patch.object(actions, 'AdventureEntry') as entry, \
                patch.object(actions, '_chat_panel_expanded', side_effect=[True, False, False]):
            controller = entry.return_value
            controller._capture.return_value = 'expanded'
            controller._match.return_value = {'center_x': 1, 'center_y': 2}
            controller._click.return_value = True
            self.run_action('lobby_chat_collapse')
        self.assertEqual(controller._capture.call_count, 3)
        controller._click.assert_called_once()

    def test_chat_still_expanded_after_click_never_reports_success_or_retries_toggle(self):
        with patch.object(actions, 'AdventureEntry') as entry, \
                patch.object(actions, '_chat_panel_expanded', return_value=True):
            controller = entry.return_value
            controller._capture.return_value = 'expanded'
            controller._match.return_value = {'center_x': 1, 'center_y': 2}
            controller._click.return_value = True
            with self.assertRaisesRegex(RuntimeError, '结果未确认'):
                self.run_action('lobby_chat_collapse')
        controller._click.assert_called_once()
        self.assertFalse(any('操作完成' in call.args[0] for call in self.progress.call_args_list))

    def test_blocking_chat_reports_periodic_checks_until_stopped(self):
        def wait_until_stopped(seconds):
            self.clock += seconds
            self.stop = self.clock >= 24
            return not self.stop

        with patch.object(self, 'wait', side_effect=wait_until_stopped), \
                patch.object(actions, 'AdventureEntry') as entry, \
                patch.object(actions, '_chat_panel_expanded', return_value=True) as expanded:
            controller = entry.return_value
            controller._capture.return_value = 'expanded'
            controller._match.return_value = {'center_x': 1, 'center_y': 2}
            controller._click.return_value = True
            self.assertIsNone(self.run_action('lobby_chat_collapse', block_until_success=True, wait_timeout_seconds=60))

        self.assertGreater(expanded.call_count, 10)
        controller._click.assert_called_once()
        reports = [call.args[0] for call in self.progress.call_args_list if '已持续复查' in call.args[0]]
        self.assertEqual(len(reports), 2)
        self.assertTrue(all('聊天面板仍展开' in message for message in reports))
        self.assertNotEqual(*reports)

    def test_chat_post_click_confirmation_resets_on_unknown_missing_or_expanded_frame(self):
        with patch.object(actions, 'AdventureEntry') as entry, \
                patch.object(actions, '_chat_panel_expanded', side_effect=[
                    True, False, True, False, None, False, False, False]):
            controller = entry.return_value
            controller._capture.side_effect = ['frame'] * 6 + [None, 'frame', 'frame']
            controller._match.return_value = {'center_x': 1, 'center_y': 2}
            controller._click.return_value = True
            self.assertIs(self.run_action('lobby_chat_collapse'), True)
        self.assertEqual(controller._capture.call_count, 9)
        controller._click.assert_called_once()


    def test_detection_skips_at_the_configured_timeout(self):
        with patch.object(actions, 'AdventureEntry') as entry:
            entry.return_value.find_surface.return_value = None
            self.assertIs(self.run_action('lobby_adventure_open', wait_timeout_seconds=1), False)
        self.assertEqual(self.clock, 1)
        entry.return_value._click.assert_not_called()

    def test_already_running_afk_is_confirmed_without_start_request(self):
        def factory(receiver):
            bridge = Mock(error='', master_socket=1, rpg_socket=None)
            bridge.connect.side_effect = lambda pid: receiver.receive({
                'functionName': 'callbackSyncUserKingScuffle',
                'parameters': [{'timeStartAfk': 12345}]})
            self.created_bridge = bridge
            return bridge
        with patch.object(actions, 'AdventureBridge', side_effect=factory):
            self.run_action('king_scuffle_afk')
        self.created_bridge.send.assert_not_called()
        self.created_bridge.close.assert_called_once_with()

    def test_sync_only_reports_running_for_a_positive_start_timestamp(self):
        for callback in ('callbackSyncUserKingScuffle', 'callbackGetClientRpgUserInfo'):
            for timestamp, expected in ((0, False), ('0', False), (-1, False),
                                        ('-1', False), (None, False), ('', False),
                                        ('invalid', False), (False, False), (True, False),
                                        (12345, True), ('12345', True)):
                with self.subTest(callback=callback, timestamp=timestamp):
                    receiver = actions.ScuffleReply()
                    receiver.running = True
                    bean = {'timeStartAfk': timestamp}
                    if callback == 'callbackGetClientRpgUserInfo':
                        bean = {'kingScuffleBean': bean}
                    receiver.receive({'functionName': callback, 'parameters': [bean]})
                    self.assertIs(receiver.running, expected)

    def test_account_probe_confirms_running_brawl_without_starting_again(self):
        def factory(receiver):
            bridge = Mock(error='', master_socket=None, rpg_socket=None)
            def probe(token):
                bridge.master_socket = 1
                receiver.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                  'parameters': [{'kingScuffleBean': {'timeStartAfk': 12345}}]})
                return True
            bridge.probe_master.side_effect = probe
            self.created_bridge = bridge
            return bridge
        with patch.object(actions, 'AdventureBridge', side_effect=factory):
            self.run_action('king_scuffle_afk')
        self.created_bridge.probe_master.assert_called_once()
        self.created_bridge.send.assert_not_called()
        self.created_bridge.close.assert_called_once_with()

    def test_account_probe_then_starts_brawl_on_account_connection_only(self):
        def factory(receiver):
            bridge = Mock(error='', master_socket=None, rpg_socket=2)
            def probe(token):
                bridge.master_socket = 1
                receiver.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                  'parameters': [{'kingScuffleBean': {'timeStartAfk': 0}}]})
                return True
            bridge.probe_master.side_effect = probe
            bridge.send.side_effect = lambda *args: receiver.receive({
                'functionName': 'callbackStartKingScuffleAfk', 'parameters': [1, 0]})
            self.created_bridge = bridge
            return bridge
        with patch.object(actions, 'AdventureBridge', side_effect=factory):
            self.run_action('king_scuffle_afk')
        self.created_bridge.probe_master.assert_called_once()
        self.created_bridge.send.assert_called_once()
        self.assertEqual(self.created_bridge.send.call_args.args[:3],
                         ('master', 'kingScuffleStartAfk', []))
        self.created_bridge.close.assert_called_once_with()

    def test_bridge_connection_loss_during_request_is_not_success(self):
        def factory(receiver):
            bridge = Mock(error='', master_socket=1, rpg_socket=None)
            bridge.send.side_effect = lambda *a: receiver.invalidate('连接中断', preserve_account=True)
            self.created_bridge = bridge
            return bridge
        with patch.object(actions, 'AdventureBridge', side_effect=factory):
            with self.assertRaisesRegex(actions.GameRuntimeFailure, '连接中断'):
                self.run_action('king_scuffle_afk')
        self.created_bridge.send.assert_called_once()
        self.created_bridge.close.assert_called_once_with()

    def test_pause_time_does_not_consume_the_confirmation_budget(self):
        waits = 0
        paused_seconds = 0
        receiver = None
        def factory(sink):
            nonlocal receiver
            receiver = sink
            self.created_bridge = Mock(error='', master_socket=1, rpg_socket=None)
            return self.created_bridge
        def paused_wait(seconds):
            nonlocal waits, paused_seconds
            if seconds:
                waits += 1
                self.clock += seconds + 100
                paused_seconds += 100
                if waits == 2:
                    receiver.receive({'functionName': 'callbackStartKingScuffleAfk', 'parameters': [1, 0]})
            return True
        with patch.object(actions, 'AdventureBridge', side_effect=factory):
            actions.run_background_game_action('king_scuffle_afk', stopped=lambda: False,
                                               wait=paused_wait, progress=self.progress,
                                               paused_seconds=lambda: paused_seconds)
        self.created_bridge.send.assert_called_once()

    def test_ambiguous_or_wrong_platform_lobby_never_attaches(self):
        with patch('psutil.process_iter', return_value=[
                Mock(pid=7, **{'name.return_value': 'AirLobbyPreloader.exe'}),
                Mock(pid=8, **{'name.return_value': 'AirLobbyPreloader.exe'})]), self.bridge() as factory:
            with self.assertRaises(RuntimeError):
                self.run_action('king_scuffle_afk')
        factory.assert_not_called()
        actions.AdventureRecovery.return_value.platform_supported = False
        with self.bridge() as factory:
            with self.assertRaises(RuntimeError):
                self.run_action('king_scuffle_afk')
        factory.assert_not_called()

    def test_no_confirmed_channel_does_not_send_afk(self):
        def factory(receiver):
            self.created_bridge = Mock(error='', master_socket=None, rpg_socket=None)
            return self.created_bridge
        with patch.object(actions, 'AdventureBridge', side_effect=factory):
            self.assertIs(self.run_action('king_scuffle_afk'), False)
        self.created_bridge.send.assert_not_called()


    def test_cleanup_waits_through_empty_frames_for_mandatory_activity_close(self):
        with patch.object(actions, 'AdventureEntry') as entry:
            controller = entry.return_value
            controller._capture.side_effect = ['gap', 'gap', 'gap', 'activity', 'clear']
            controller._match.side_effect = lambda name, frame: (
                {'center_x': 1, 'center_y': 2}
                if (name, frame) == ('精彩活动叉叉', 'activity') else None)
            self.assertIs(self.run_action('lobby_popup_cleanup'), True)
        entry.assert_called_once_with(template_reference_width=1024, capture_timeout=2)
        controller._click.assert_called_once_with('精彩活动叉叉',
            {'center_x': 1, 'center_y': 2}, 'activity', unittest.mock.ANY)
        self.assertEqual(controller._capture.call_count, 5)

    def test_native_news_closes_before_requesting_unavailable_air_frame(self):
        actions.NewsPopupCloser.return_value.step.side_effect = [True, False]
        with patch.object(actions, 'AdventureEntry') as entry:
            controller = entry.return_value
            controller._capture.side_effect = InterruptedError('capture reached')
            with self.assertRaisesRegex(InterruptedError, 'capture reached'):
                self.run_action('lobby_popup_cleanup')
        self.assertEqual(actions.NewsPopupCloser.return_value.step.call_count, 2)
        self.assertEqual(controller._capture.call_count, 1)
        self.progress.assert_any_call('已发送独立资讯窗口后台关闭消息，等待窗口消失')

    def test_cleanup_does_not_require_an_adventure_page_template(self):
        with patch.object(actions, 'AdventureEntry') as entry:
            controller = entry.return_value
            controller._capture.side_effect = ['activity', 'clear']
            controller._match.side_effect = lambda name, frame: (
                {'center_x': 1, 'center_y': 2}
                if (name, frame) == ('精彩活动叉叉', 'activity') else None)
            self.run_action('lobby_popup_cleanup')
        self.progress.assert_any_call('已确认精彩活动关闭，后台清理完成')
        self.assertEqual(controller._capture.call_count, 2)


    def test_cleanup_skips_if_activity_never_appears_even_after_closing_news(self):
        for with_news in (False, True):
            with self.subTest(with_news=with_news), patch.object(actions, 'AdventureEntry') as entry:
                controller = entry.return_value
                controller._capture.side_effect = lambda *_: (
                    'news' if with_news and controller._capture.call_count == 1 else 'clear')
                controller._match.side_effect = lambda name, frame: (
                    {'center_x': 1, 'center_y': 2}
                    if (name, frame) == ('资讯叉叉', 'news') else None)
                if with_news:
                    with self.assertRaisesRegex(actions.GameRuntimeFailure, '结果未确认'):
                        self.run_action('lobby_popup_cleanup', wait_timeout_seconds=3)
                else:
                    self.assertIs(self.run_action('lobby_popup_cleanup', wait_timeout_seconds=3), False)
                self.assertEqual(controller._click.call_count, int(with_news))
                if not with_news:
                    self.assertIn('未检测到，已跳过', self.progress.call_args.args[0])

    def test_failed_activity_click_cannot_be_reported_as_completion(self):
        with patch.object(actions, 'AdventureEntry') as entry:
            controller = entry.return_value
            controller._capture.side_effect = lambda *_: (
                'activity' if controller._capture.call_count == 1 else 'clear')
            controller._match.side_effect = lambda name, frame: (
                {'center_x': 1, 'center_y': 2}
                if (name, frame) == ('精彩活动叉叉', 'activity') else None)
            controller._click.return_value = False
            with self.assertRaisesRegex(RuntimeError, '精彩活动'):
                self.run_action('lobby_popup_cleanup', wait_timeout_seconds=5)
        controller._click.assert_called_once()


    def test_unresponsive_popup_preserves_each_targets_send_limit(self):
        for target in ('资讯叉叉', '精彩活动叉叉'):
            with self.subTest(target=target), patch.object(actions, 'AdventureEntry') as entry:
                entry.return_value._match.side_effect = lambda name, frame: (
                    {'center_x': 1, 'center_y': 2} if name == target else None)
                error = '仍未关闭' if target == '精彩活动叉叉' else '结果未确认'
                with self.assertRaisesRegex(RuntimeError, error):
                    self.run_action('lobby_popup_cleanup')
                self.assertEqual(entry.return_value._click.call_count,
                                 3 if target == '精彩活动叉叉' else 1)

    def test_cleanup_prioritizes_news_when_both_close_buttons_match(self):
        with patch.object(actions, 'AdventureEntry') as entry:
            controller = entry.return_value
            controller._capture.side_effect = ['both', 'activity', 'clear']
            controller._match.side_effect = lambda name, frame: (
                {'center_x': 1, 'center_y': 2} if frame == 'both'
                or (name, frame) == ('精彩活动叉叉', 'activity') else None)
            self.run_action('lobby_popup_cleanup')
        self.assertEqual([call.args[0] for call in controller._click.call_args_list],
                         ['资讯叉叉', '精彩活动叉叉'])
        self.assertEqual(controller._capture.call_count, 3)

    def test_activity_close_requires_a_readable_followup_frame(self):
        with patch.object(actions, 'AdventureEntry') as entry:
            controller = entry.return_value
            controller._capture.side_effect = lambda *_: (
                'activity' if controller._capture.call_count == 1 else None)
            controller._match.side_effect = lambda name, frame: (
                {'center_x': 1, 'center_y': 2}
                if (name, frame) == ('精彩活动叉叉', 'activity') else None)
            with self.assertRaisesRegex(RuntimeError, '精彩活动'):
                self.run_action('lobby_popup_cleanup', wait_timeout_seconds=3)
        controller._click.assert_called_once()

    def test_cleanup_can_be_stopped_while_waiting_for_activity(self):
        def stop_wait(seconds):
            if seconds:
                self.stop = True
            return self.wait(seconds)

        with patch.object(actions, 'AdventureEntry') as entry:
            controller = entry.return_value
            controller._match.return_value = None
            actions.run_background_game_action(
                'lobby_popup_cleanup', stopped=lambda: self.stop,
                wait=stop_wait, progress=self.progress)
        self.assertTrue(self.stop)
        controller._capture.assert_called_once()
        controller._click.assert_not_called()
        self.assertFalse(any('清理完成' in call.args[0] for call in self.progress.call_args_list))

    def test_cleanup_finishes_immediately_after_confirming_activity_closed(self):
        clicked = []
        with patch.object(actions, 'AdventureEntry') as entry:
            controller = entry.return_value
            controller._capture.side_effect = ['news', 'activity', 'lobby']
            controller._match.side_effect = lambda name, frame: (
                {'center_x': 1, 'center_y': 2} if
                (name, frame) in (('资讯叉叉', 'news'), ('精彩活动叉叉', 'activity'),
                                 ('板块_冒险模式', 'lobby')) else None)
            controller._click.side_effect = lambda name, *a: clicked.append(name) or True
            self.run_action('lobby_popup_cleanup')
        self.assertEqual(clicked, ['资讯叉叉', '精彩活动叉叉'])
        self.assertEqual(controller._capture.call_count, 3)

    def test_cleanup_drains_native_news_then_delayed_activity(self):
        actions.NewsPopupCloser.return_value.step.side_effect = [True, False, False, False, False]
        with patch.object(actions, 'AdventureEntry') as entry:
            controller = entry.return_value
            controller._capture.side_effect = ['gap', 'activity', 'clear']
            controller._match.side_effect = lambda name, frame: (
                {'center_x': 1, 'center_y': 2}
                if (name, frame) == ('精彩活动叉叉', 'activity') else None)
            self.run_action('lobby_popup_cleanup')
        controller._click.assert_called_once_with('精彩活动叉叉',
            {'center_x': 1, 'center_y': 2}, 'activity', unittest.mock.ANY)
        self.assertEqual(controller._capture.call_count, 3)

    def test_cleanup_drains_sequential_image_popups(self):
        with patch.object(actions, 'AdventureEntry') as entry:
            controller = entry.return_value
            controller._capture.side_effect = ['news', 'gap', 'activity', 'clear']
            controller._match.side_effect = lambda name, frame: (
                {'center_x': 1, 'center_y': 2}
                if (name, frame) in (('资讯叉叉', 'news'), ('精彩活动叉叉', 'activity')) else None)
            self.run_action('lobby_popup_cleanup')
        self.assertEqual([call.args[0] for call in controller._click.call_args_list],
                         ['资讯叉叉', '精彩活动叉叉'])
        self.assertEqual(controller._capture.call_count, 4)

    def test_cleanup_keeps_waiting_for_frames_after_closing_news(self):
        actions.NewsPopupCloser.return_value.step.side_effect = [True, False, False, False, False]
        with patch.object(actions, 'AdventureEntry') as entry:
            controller = entry.return_value
            controller._capture.side_effect = [None, 'activity', 'clear']
            controller._match.side_effect = lambda name, frame: (
                {'center_x': 1, 'center_y': 2}
                if (name, frame) == ('精彩活动叉叉', 'activity') else None)
            self.run_action('lobby_popup_cleanup')
        controller._click.assert_called_once()


    def test_cleanup_uses_remaining_budget_after_the_native_news_closes(self):
        actions.NewsPopupCloser.return_value.step.side_effect = [True, False, False]
        with patch.object(actions, 'AdventureEntry') as entry:
            entry.return_value._capture.return_value = None
            self.assertIs(self.run_action('lobby_popup_cleanup', wait_timeout_seconds=2), False)
        self.assertEqual(self.clock, 2)

    def test_mouse_release_wait_does_not_enter_pause_or_global_guard_handling(self):
        waits = []
        def wait(seconds):
            waits.append(seconds)
            return self.wait(seconds)
        with patch.object(actions, 'AdventureEntry') as entry, \
                patch.object(actions.time, 'sleep') as sleep:
            controller = entry.return_value
            controller._capture.side_effect = ['activity', 'lobby']
            controller._match.side_effect = lambda name, frame: (
                {'center_x': 1, 'center_y': 2} if
                (name, frame) == ('精彩活动叉叉', 'activity') else None)
            controller._click.side_effect = lambda name, hit, frame, token: (token.wait(.05) or True)
            actions.run_background_game_action('lobby_popup_cleanup', stopped=lambda: False,
                                               wait=wait, progress=self.progress)
        self.assertNotIn(.05, waits)
        sleep.assert_called_once_with(.05)

    def test_strict_capture_waits_without_activating_window(self):
        from macroflow.execution.adventure_entry import AdventureEntry
        recovery = SimpleNamespace(lobby=SimpleNamespace(pid=7), desktop=None)
        surface = SimpleNamespace(hwnd=3, class_name='ApolloRuntimeContentWindow',
                                  window_rect=(0, 0, 1920, 1080), client_size=(1920, 1080))
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value=[3]), \
                patch('macroflow.input.wininput.get_window_info', return_value=surface), \
                patch('macroflow.input.wininput.user32.IsWindowVisible', return_value=True), \
                patch('macroflow.execution.adventure_entry.background_frame', return_value=None), \
                patch('macroflow.input.wininput.activate_window') as activate:
            entry = AdventureEntry()
            self.assertIsNone(entry._capture(recovery, threading.Event()))
            self.assertIn('ApolloRuntimeContentWindow', entry.status)
        activate.assert_not_called()


    def test_unavailable_capture_skips_with_reason_and_without_clicking(self):
        with patch.object(actions, 'AdventureEntry') as entry:
            controller = entry.return_value
            controller._capture.return_value = None
            controller.status = '等待后台大厅内容画面'
            self.assertIs(self.run_action('lobby_popup_cleanup'), False)
        controller._click.assert_not_called()
        self.assertIn('等待后台大厅内容画面', self.progress.call_args.args[0])
        self.assertIn('未检测到，已跳过', self.progress.call_args.args[0])
        self.assertEqual(self.progress.call_count, 4)  # Includes the finite detection-budget start record.

    def test_chat_collapse_clicks_only_when_chat_entry_is_visible(self):
        with patch.object(actions, 'AdventureEntry') as entry, \
                patch.object(actions, '_chat_panel_expanded', side_effect=[True, False, False]):
            controller = entry.return_value
            controller._capture.side_effect = ['expanded', 'post-click', 'post-click']
            controller._match.return_value = {'center_x': 1, 'center_y': 2}
            controller._click.return_value = True
            actions.run_background_game_action('lobby_chat_collapse', stopped=lambda: False,
                                               wait=self.wait, progress=self.progress)
        entry.assert_called_once_with(template_reference_width=1024, capture_timeout=2)
        controller._click.assert_called_once_with('聊天', {'center_x': 1, 'center_y': 2},
                                                   'expanded', unittest.mock.ANY)
        self.progress.assert_any_call('已发送聊天入口后台收起消息')
        self.progress.assert_any_call('连续两次确认右侧聊天面板已收起，后台操作完成')

    def test_chat_collapse_does_not_click_when_already_collapsed(self):
        with patch.object(actions, 'AdventureEntry') as entry, \
                patch.object(actions, '_chat_panel_expanded', return_value=False):
            controller = entry.return_value
            controller._match.return_value = None
            actions.run_background_game_action('lobby_chat_collapse', stopped=lambda: False,
                                               wait=self.wait, progress=self.progress)
        controller._click.assert_not_called()
        self.progress.assert_any_call('连续两次确认右侧聊天面板已收起，后台操作完成')

    def test_chat_collapse_waits_through_a_post_click_expanded_frame(self):
        with patch.object(actions, 'AdventureEntry') as entry, \
                patch.object(actions, '_chat_panel_expanded', side_effect=[True, True, False, False]):
            controller = entry.return_value
            controller._capture.side_effect = ['expanded', 'post-click', 'collapsed', 'collapsed']
            controller._match.return_value = {'center_x': 1, 'center_y': 2}
            controller._click.return_value = True
            actions.run_background_game_action('lobby_chat_collapse', stopped=lambda: False,
                                               wait=self.wait, progress=self.progress)
        controller._click.assert_called_once()

    def test_adventure_open_posts_one_client_relative_click_and_confirms_home(self):
        from macroflow.input import wininput
        for width, height in ((1024, 650), (2048, 1300)):
            with self.subTest(size=(width, height)), patch.object(actions, 'AdventureEntry') as entry, \
                    patch('win32gui.ClientToScreen') as client_origin, \
                    patch.object(actions.time, 'sleep'):
                surface = SimpleNamespace(hwnd=5, window_rect=(-400, 60, width, height),
                                          client_size=(width, height))
                entry.return_value.find_surface.return_value = surface
                entry.return_value.click_surface.return_value = True
                entry.return_value._match.side_effect = [None, {'home': 1}, {'home': 1}]
                self.assertIs(self.run_action('lobby_adventure_open', block_until_success=True), True)
                self.assertEqual(entry.return_value.click_surface.call_args.args[1],
                                 (round(780 * width / 1024), round(330 * height / 650)))
                entry.return_value.click_surface.assert_called_once()
                client_origin.assert_not_called()
                self.assertEqual(entry.return_value._capture.call_count, 3)
                self.assertEqual(entry.return_value._match.call_count, 3)
        self.progress.assert_any_call('已发送一次冒险模式入口后台点击，等待冒险首页确认')
        self.progress.assert_any_call('连续两帧确认冒险首页，后台点击结果已确认')

    def test_adventure_open_retries_changed_geometry_before_sending(self):
        with patch.object(actions, 'AdventureEntry') as entry, \
                patch('win32gui.ClientToScreen', return_value=(100, 50)):
            entry.return_value.find_surface.return_value = SimpleNamespace(
                hwnd=5, window_rect=(100, 50, 1024, 650), client_size=(1024, 650))
            entry.return_value.click_surface.side_effect = [False, True]
            entry.return_value._match.side_effect = [None, None, {'home': 1}, {'home': 1}]
            self.assertIs(self.run_action('lobby_adventure_open'), True)
        self.assertEqual(entry.return_value.click_surface.call_count, 2)
        self.assertEqual(entry.return_value._capture.call_count, 4)

    def test_adventure_open_waiting_for_surface_can_stop(self):
        def stop_later(seconds):
            self.clock += seconds
            self.stop = self.clock >= 6
            return not self.stop
        with patch.object(actions, 'AdventureEntry') as entry, patch.object(self, 'wait', side_effect=stop_later):
            entry.return_value.find_surface.return_value = None
            self.assertIsNone(self.run_action('lobby_adventure_open', block_until_success=True))
        self.assertEqual(self.clock, 6)
        entry.return_value._click.assert_not_called()
        entry.return_value._capture.assert_not_called()

    def test_adventure_open_does_not_retry_a_native_send_exception(self):
        with patch.object(actions, 'AdventureEntry') as entry, \
                patch('win32gui.ClientToScreen', return_value=(100, 50)):
            entry.return_value.find_surface.return_value = SimpleNamespace(
                hwnd=5, window_rect=(100, 50, 1024, 650), client_size=(1024, 650))
            entry.return_value.click_surface.side_effect = OSError('后台消息发送失败')
            entry.return_value._match.return_value = None
            with self.assertRaisesRegex(actions.GameRuntimeFailure, '后台消息发送失败'):
                self.run_action('lobby_adventure_open', block_until_success=True)
        entry.return_value.click_surface.assert_called_once()

    def test_adventure_move_timeout_requeries_the_surface_before_retrying(self):
        from macroflow.execution.adventure_entry import BackgroundClickTimeout

        first = SimpleNamespace(hwnd=5, client_size=(1024, 650))
        second = SimpleNamespace(hwnd=6, client_size=(2048, 1300))
        with patch.object(actions, 'AdventureEntry') as factory:
            entry = factory.return_value
            entry.find_surface.side_effect = [first, second]
            entry.click_surface.side_effect = [BackgroundClickTimeout('move'), True]
            entry._match.side_effect = [None, None, {'home': 1}, {'home': 1}]
            self.assertTrue(self.run_action('lobby_adventure_open', block_until_success=True))
        self.assertEqual(entry.find_surface.call_count, 2)
        self.assertEqual(entry.click_surface.call_args_list[1].args[:2], (second, (1560, 660)))
        self.assertGreater(self.clock, 0)
        self.assertEqual(entry._capture.call_count, 4)

    def test_adventure_move_timeouts_are_bounded_even_in_blocking_mode(self):
        from macroflow.execution.adventure_entry import BackgroundClickTimeout

        with patch.object(actions, 'AdventureEntry') as factory:
            entry = factory.return_value
            entry.find_surface.return_value = SimpleNamespace(hwnd=5, client_size=(1024, 650))
            entry.click_surface.side_effect = BackgroundClickTimeout('move')
            entry._match.return_value = None
            with self.assertRaisesRegex(actions.GameRuntimeFailure, '60 秒'):
                self.run_action('lobby_adventure_open', block_until_success=True, wait_timeout_seconds=60)
        self.assertEqual(self.clock, 60)
        self.assertEqual(entry.click_surface.call_count, 40)  # Move-only failure never delivered a press.

    def test_uncertain_adventure_click_confirms_two_home_frames_without_resending(self):
        from macroflow.execution.adventure_entry import BackgroundClickTimeout

        with patch.object(actions, 'AdventureEntry') as factory:
            entry = factory.return_value
            entry.find_surface.return_value = SimpleNamespace(hwnd=5, client_size=(1024, 650))
            entry.click_surface.side_effect = BackgroundClickTimeout('down')
            entry._capture.side_effect = ['unknown', 'home1', 'missing', 'home2', 'home3']
            entry._match.side_effect = [None, {'center_x': 1}, None, {'center_x': 1}, {'center_x': 1}]
            self.assertTrue(self.run_action('lobby_adventure_open', block_until_success=True))
        entry.click_surface.assert_called_once()
        self.assertEqual(entry._capture.call_count, 5)
        factory.assert_called_once_with(template_reference_width=1024, capture_timeout=2)

    def test_uncertain_adventure_click_has_a_bounded_confirmation_and_keeps_stop(self):
        from macroflow.execution.adventure_entry import BackgroundClickTimeout

        for stop in (False, True):
            with self.subTest(stop=stop), patch.object(actions, 'AdventureEntry') as factory:
                self.clock, self.stop = 0, False
                entry = factory.return_value
                entry.find_surface.return_value = SimpleNamespace(hwnd=5, client_size=(1024, 650))
                entry.click_surface.side_effect = BackgroundClickTimeout('up')
                def capture(*_args):
                    self.stop = stop and entry.click_surface.called
                    return None
                entry._capture.side_effect = capture
                if stop:
                    self.assertIsNone(self.run_action('lobby_adventure_open', block_until_success=True))
                else:
                    with self.assertRaisesRegex(actions.GameRuntimeFailure, '结果未确认'):
                        self.run_action('lobby_adventure_open', block_until_success=True)
                    self.assertEqual(self.clock, 20)  # Entire explicit test budget, not the removed 12s shortcut.
                entry.click_surface.assert_called_once()

    def test_uncertain_adventure_confirmation_uses_the_bound_desktop_and_obeys_deadline(self):
        from macroflow.execution.adventure_entry import BackgroundClickTimeout

        recovery = actions.AdventureRecovery.return_value
        recovery.desktop = SimpleNamespace(name='owned-desktop')
        with patch.object(actions, 'AdventureEntry') as factory:
            entry = factory.return_value
            entry.find_surface.return_value = SimpleNamespace(hwnd=5, client_size=(1024, 650))
            entry.click_surface.side_effect = BackgroundClickTimeout('down')
            entry._capture.return_value = None
            with self.assertRaisesRegex(actions.GameRuntimeFailure, '结果未确认'):
                self.run_action('lobby_adventure_open', wait_timeout_seconds=2)
        self.assertEqual(entry.capture_desktop, 'owned-desktop')
        self.assertEqual(self.clock, 2)
        entry.click_surface.assert_called_once()

    def test_lobby_loss_during_uncertain_capture_takes_precedence_over_home_confirmation(self):
        from macroflow.execution.adventure_entry import BackgroundClickTimeout

        recovery = actions.AdventureRecovery.return_value
        with patch.object(actions, 'AdventureEntry') as factory:
            entry = factory.return_value
            entry.find_surface.return_value = SimpleNamespace(hwnd=5, client_size=(1024, 650))
            entry.click_surface.side_effect = BackgroundClickTimeout('down')
            def capture(*_args):
                if entry.click_surface.called:
                    recovery.lobby.is_running.return_value = False
                return 'home'
            entry._capture.side_effect = capture
            entry._match.return_value = None
            with self.assertRaisesRegex(actions.GameConnectionLost, '大厅进程已关闭'):
                self.run_action('lobby_adventure_open', block_until_success=True)
        entry._match.assert_called_once()
        entry.click_surface.assert_called_once()

    def test_uncertain_adventure_confirmation_excludes_paused_time(self):
        from macroflow.execution.adventure_entry import BackgroundClickTimeout

        paused = 0
        def wait(seconds):
            nonlocal paused
            self.clock += seconds
            if seconds and not paused:
                self.clock += 100
                paused += 100
            return True
        with patch.object(actions, 'AdventureEntry') as factory, patch.object(self, 'wait', side_effect=wait):
            entry = factory.return_value
            entry.find_surface.return_value = SimpleNamespace(hwnd=5, client_size=(1024, 650))
            entry.click_surface.side_effect = BackgroundClickTimeout('down')
            entry._capture.return_value = 'home'
            entry._match.side_effect = [None, {'center_x': 1}, {'center_x': 1}]
            self.assertTrue(self.run_action('lobby_adventure_open', block_until_success=True,
                                            paused_seconds=lambda: paused))
        self.assertGreater(self.clock, 100)
        entry.click_surface.assert_called_once()

    def test_chat_layout_requires_a_bound_game_wrapper(self):
        frame = ('image', (100, 50), 5, (100, 50, 1024, 650))
        recovery = SimpleNamespace(lobby=SimpleNamespace(pid=7), client=SimpleNamespace(pid=8),
                                   desktop=None)
        with patch('macroflow.input.wininput.get_window_info', side_effect=[
                SimpleNamespace(class_name='ApolloRuntimeContentWindow',
                                window_rect=frame[3], client_size=(1024, 650)),
                SimpleNamespace(class_name='SSJJ_MainWnd', window_rect=(0, 0, 1385, 690))]), \
                patch('macroflow.input.wininput.user32.GetAncestor', return_value=9), \
                patch('macroflow.execution.adventure_recovery._windows_for', return_value={}), \
                patch('win32gui.EnumChildWindows') as children:
            self.assertIsNone(actions._chat_panel_expanded(frame, recovery))
        children.assert_not_called()

    def test_chat_layout_waits_for_a_frame_whose_window_has_not_moved(self):
        frame = ('image', (100, 50), 5, (100, 50, 1024, 650))
        recovery = SimpleNamespace(lobby=SimpleNamespace(pid=7), client=SimpleNamespace(pid=8),
                                   desktop=None)
        with patch('macroflow.input.wininput.get_window_info', side_effect=[
                SimpleNamespace(class_name='ApolloRuntimeContentWindow',
                                window_rect=(101, 50, 1024, 650), client_size=(1024, 650)),
                SimpleNamespace(class_name='SSJJ_MainWnd', window_rect=(0, 0, 1385, 690))]), \
                patch('macroflow.input.wininput.user32.GetAncestor', return_value=9), \
                patch('macroflow.execution.adventure_recovery._windows_for', return_value={9: 8}):
            self.assertIsNone(actions._chat_panel_expanded(frame, recovery))

    def test_chat_without_a_helper_finishes_after_two_frames_without_clicking(self):
        frame = ('image', (100, 50), 5, (100, 50, 1024, 650))
        recovery = actions.AdventureRecovery.return_value
        recovery.lobby.pid = 7
        recovery.client.pid = 8
        recovery.directory = Path('E:/SSJJ-4399')
        windows = {
            5: SimpleNamespace(class_name='ApolloRuntimeContentWindow', window_rect=frame[3],
                               process_path='E:/SSJJ-4399/lobby/AirLobbyPreloader.exe'),
            9: SimpleNamespace(class_name='SSJJ_MainWnd'),
        }
        with patch.object(actions, 'AdventureEntry') as entry, \
                patch('macroflow.input.wininput.get_window_info', side_effect=windows.get), \
                patch('macroflow.input.wininput.user32.GetAncestor', return_value=9), \
                patch('macroflow.execution.adventure_recovery._windows_for', return_value={5: 7, 9: 8}), \
                patch('win32gui.EnumChildWindows', side_effect=lambda _, visit, data: visit(5, data)):
            controller = entry.return_value
            controller._capture.return_value = frame
            self.assertIs(self.run_action('lobby_chat_collapse'), True)

        self.assertEqual(controller._capture.call_count, 2)
        controller._match.assert_not_called()
        controller._click.assert_not_called()
        self.progress.assert_any_call('连续两次确认右侧聊天面板已收起，后台操作完成')

    def test_chat_wait_retries_transient_layout_without_clicking_stale_frame(self):
        with patch.object(actions, 'AdventureEntry') as entry, \
                patch.object(actions, '_chat_panel_expanded', side_effect=[None, False, False]):
            self.run_action('lobby_chat_collapse')
        self.assertEqual(entry.return_value._capture.call_count, 3)
        entry.return_value._click.assert_not_called()


class StartupScalingWarningTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0.0
        self.stop = False
        self.install = Path(self.enterContext(TemporaryDirectory())).resolve()
        (self.install / 'platform.ini').write_text('[platform]\nname = 4399\n', encoding='utf-8')
        self.launcher = self.process(21, self.install / 'WDlauncher.exe')
        self.client = self.process(22, self.install / 'MicroClient64' / 'MicroClient.exe')
        self.lobby = self.process(23, self.install / 'Lobby' / 'AirLobbyPreloader.exe')
        self.recovery = Mock(directory=self.install, root=self.launcher, client=self.client,
                             lobby=self.lobby, desktop=SimpleNamespace(name='MacroFlowAdventure-test'), platform_supported=True)
        self.config = self.enterContext(patch.object(AdventureLoginCache, 'configured_directory',
                                                    return_value=self.install))
        self.enterContext(patch.object(actions, 'AdventureRecovery', return_value=self.recovery))
        self.enterContext(patch.object(actions, 'NewsPopupCloser')).return_value.step.return_value = False
        self.controller = self.enterContext(patch.object(actions, 'AdventureEntry')).return_value
        self.controller._capture.side_effect = self.capture
        self.controller._match.side_effect = lambda name, frame: (
            {'center_x': 1, 'center_y': 2} if (name, frame) == ('精彩活动叉叉', 'activity') else None)
        self.controller._click.return_value = True
        self.enterContext(patch.object(actions.time, 'monotonic', side_effect=lambda: self.clock))
        self.enterContext(patch('psutil.process_iter', side_effect=self.processes))
        self.enterContext(patch('macroflow.execution.adventure_recovery._windows_for',
                                side_effect=self.windows))
        wininput = 'macroflow.input.wininput'
        self.enterContext(patch(f'{wininput}.get_window_info', side_effect=lambda hwnd: SimpleNamespace(
            title='Warning', class_name='#32770', process_path=self.owner.exe())))
        self.enterContext(patch(f'{wininput}.user32.IsWindowVisible', side_effect=self.visible))
        self.enterContext(patch(f'{wininput}.user32.IsWindow', return_value=True))
        self.enterContext(patch(f'{wininput}.user32.GetAncestor', return_value=90))
        self.enterContext(patch('win32gui.FindWindowEx', side_effect=lambda hwnd, after, *_: 91 if not after else 0))
        self.enterContext(patch('win32process.GetWindowThreadProcessId', side_effect=lambda _: (5, self.owner.pid)))
        self.read = self.enterContext(patch(f'{wininput}.user32.SendMessageTimeoutW', side_effect=self.read_text))
        self.post = self.enterContext(patch(f'{wininput}.user32.PostMessageW', side_effect=self.close_warning))
        self.body = ('经检测您的操作系统显示比例被放大到150%，请修改操作系统显示比例为100%或者125%后，\r\n'
                     '注销或重启电脑，如仍有问题联系4399咨询解决。')
        self.owner = self.launcher
        self.owner_desktop = None
        self.available_at = 0.0
        self.hide_at = float('inf')
        self.requires_close = True
        self.extra_processes = []

    @staticmethod
    def process(pid, path):
        return Mock(pid=pid, **{'name.return_value': path.name, 'exe.return_value': str(path),
                               'is_running.return_value': True, 'children.return_value': []})

    def visible(self, _):
        return self.available_at <= self.clock < self.hide_at

    def windows(self, pids, desktop):
        if self.visible(90) and self.owner.pid in pids and desktop is self.owner_desktop:
            return {90: self.owner.pid}
        return {}

    def read_text(self, hwnd, message, capacity, buffer, flags, timeout, count):
        self.assertEqual((hwnd, message), (91, 0x000D))
        buffer.value = self.body
        count._obj.value = len(self.body)
        return 1

    def close_warning(self, *_):
        self.hide_at = self.clock + .75
        return True

    def processes(self):
        visible_processes = [self.launcher, self.client, *self.extra_processes]
        if not self.requires_close or self.clock >= self.hide_at:
            visible_processes.append(self.lobby)
        return visible_processes

    def capture(self, *_):
        if self.visible(90):
            return None
        return 'clear' if self.controller._click.called else 'activity'

    def wait(self, seconds):
        self.clock += seconds
        return not self.stop

    def cleanup(self, **options):
        return actions.run_background_game_action('lobby_popup_cleanup', stopped=lambda: self.stop,
                                                   wait=self.wait, progress=Mock(), **options)

    def test_closes_the_launcher_warning_before_air_can_start_then_cleans_lobby(self):
        self.assertIs(self.cleanup(wait_timeout_seconds=4, workflow_context=True), True)
        self.recovery.bind.assert_called_once_with(23)
        self.post.assert_called_once_with(90, 0x0010, 0, 0)
        self.assertEqual(self.controller._click.call_args.args[0], '精彩活动叉叉')

    def test_closes_a_warning_that_appears_later_on_the_bound_lobby_desktop(self):
        self.requires_close = False  # AIR can start without the warning being dismissed.
        self.owner = self.lobby
        self.owner_desktop = self.recovery.desktop
        self.available_at = 1.0

        self.assertIs(self.cleanup(wait_timeout_seconds=5), True)
        self.config.assert_not_called()
        self.post.assert_called_once_with(90, 0x0010, 0, 0)

    def test_closes_delayed_warning_from_inner_launcher_in_bound_session(self):
        self.requires_close = False
        self.owner = self.process(24, self.install / 'WDlauncher.exe')
        self.launcher.children.return_value = [self.client, self.owner, self.lobby]
        self.owner_desktop = self.recovery.desktop
        self.available_at = 1.0

        self.assertIs(self.cleanup(wait_timeout_seconds=5), True)
        self.post.assert_called_once_with(90, 0x0010, 0, 0)

    def test_leaves_a_warning_from_an_unbound_same_install_process_untouched(self):
        self.requires_close = False
        self.owner = self.process(24, self.install / 'WDlauncher.exe')
        self.owner_desktop = self.recovery.desktop
        self.extra_processes = [self.owner]
        self.controller._capture.side_effect = ['activity', 'clear']

        self.assertIs(self.cleanup(wait_timeout_seconds=5), True)
        self.read.assert_not_called()
        self.post.assert_not_called()

    def test_leaves_same_name_from_another_installation_untouched_before_air(self):
        self.owner = self.process(31, self.install.with_name('other-install') / 'WDlauncher.exe')
        self.extra_processes = [self.owner]

        self.assertIs(self.cleanup(wait_timeout_seconds=2), False)
        self.read.assert_not_called()
        self.post.assert_not_called()
        self.recovery.bind.assert_not_called()

    def test_unavailable_install_metadata_keeps_waiting_without_posting(self):
        self.config.side_effect = RuntimeError('no HandyTools configuration')

        self.assertIs(self.cleanup(wait_timeout_seconds=2), False)
        self.assertEqual(self.clock, 2)
        self.read.assert_not_called()
        self.post.assert_not_called()

    def test_no_warning_keeps_normal_cleanup(self):
        self.requires_close = False
        self.available_at = float('inf')

        self.assertIs(self.cleanup(wait_timeout_seconds=2), True)
        self.read.assert_not_called()
        self.post.assert_not_called()
        self.controller._click.assert_called_once()

    def test_unrelated_warning_text_is_left_open(self):
        self.body = '登录失败，请联系4399咨询解决。'

        self.assertIs(self.cleanup(wait_timeout_seconds=2), False)
        self.read.assert_called()
        self.post.assert_not_called()

    def test_f12_during_text_read_prevents_the_close(self):
        def cancel(*args):
            self.stop = True
            return self.read_text(*args)

        self.read.side_effect = cancel

        self.assertIsNone(self.cleanup(wait_timeout_seconds=4, workflow_context=True))
        self.read.assert_called_once()
        self.post.assert_not_called()
        self.recovery.bind.assert_not_called()

    def test_pause_during_text_read_defers_the_close_until_resume(self):
        paused = False
        self.enterContext(patch.object(actions, 'game_launch_interrupted', side_effect=lambda: paused))
        wait = self.wait

        def pause(*args):
            nonlocal paused
            if self.read.call_count == 1:
                paused = True
            return self.read_text(*args)

        def resume(seconds):
            nonlocal paused
            if paused:
                self.post.assert_not_called()
                paused = False
            return wait(seconds)

        self.read.side_effect = pause
        self.wait = resume

        self.assertIs(self.cleanup(wait_timeout_seconds=4, workflow_context=True), True)
        self.assertEqual(self.read.call_count, 2)
        self.post.assert_called_once_with(90, 0x0010, 0, 0)


if __name__ == '__main__':
    unittest.main()
