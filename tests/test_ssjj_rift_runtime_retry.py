import unittest
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import psutil

from macroflow.execution import ssjj_rift_navigation as navigation
from macroflow.execution.player.control import PlaybackStopped


PID = 4321
MAP = 126002
TIMEOUT = 20
_WIN = {'map_id': MAP, 'won': True}


class GameUnavailable(RuntimeError):
    pass


class GameNotForeground(GameUnavailable):
    pass


class SnapshotChanged(RuntimeError):
    pass


class RiftRuntimeRetryTests(unittest.TestCase):
    def setUp(self):
        self.combat = Mock(fight=Mock(return_value=False))
        self.enterContext(patch.object(navigation, '_RiftCombat', return_value=self.combat))
        self.clock = 0.0
        self.readers = [self.make_reader(100), self.make_reader(200)]
        self.contexts = [Mock(), Mock()]
        self.process = Mock(pid=PID)
        self.process.name.return_value = 'SSJJ_BattleClient_Unity.exe'
        self.process.create_time.return_value = 123.0
        self.process.is_running.return_value = True
        self.player = Mock()
        self.player.paused = False
        self.player.wait_while_paused.return_value = 0.0
        self.player.stop_event.is_set.return_value = False
        self.player.stop_event.wait.side_effect = self.wait
        self.factory = Mock(side_effect=self.open_reader)
        self.memory = SimpleNamespace(SSJJReader=self.factory, GameUnavailable=GameUnavailable,
                                      GameNotForeground=GameNotForeground, SnapshotChanged=SnapshotChanged)
        self.window = Mock()
        self.window.is_foreground.return_value = True
        self.navigate = Mock()
        self.on_ready = Mock()
        self.read_generation = Mock(return_value=0)

    @staticmethod
    def sample_from(x, map_id):
        frames = count(1)

        def sample(**_options):
            return SimpleNamespace(map_id=map_id, position=(x, 0.0, 0.0), yaw=0.0, pitch=0.0,
                                   dead=False, on_ground=True, client_time=next(frames))

        return sample

    def make_reader(self, x):
        reader = MagicMock(pid=PID)
        reader.__enter__.return_value = reader
        reader.__exit__.return_value = False
        reader.snapshot.side_effect = reader.snapshot_stable.side_effect = self.sample_from(x, MAP)
        return reader

    def open_reader(self):
        if self.factory.call_count == 2:
            self.contexts[0].close.assert_called_once_with()
            self.readers[0].__exit__.assert_called_once()
        return self.readers[self.factory.call_count - 1]

    def wait(self, seconds):
        self.clock += seconds
        return False

    def run_bound(self, *, background_factory=None, room_departure=False, **navigation_options):
        background_options = {} if background_factory is None else {
            'expected_process': self.process, 'context_factory': background_factory,
        }
        with (patch.object(navigation, 'plugin', self.memory),
              patch.object(navigation, 'time', SimpleNamespace(monotonic=lambda: self.clock)),
              patch.object(psutil, 'Process', return_value=self.process) as process_factory,
              patch('macroflow.execution.ssjj_rift_window.BattleWindowGuard', return_value=self.window) as window_factory,
              patch.object(navigation.shutil, 'which', return_value='node'),
              patch.object(Path, 'is_file', return_value=True),
              patch.object(navigation, 'RouteContext', side_effect=self.contexts) as context_factory,
              patch.object(navigation, 'navigate', self.navigate)):
            self.process_factory = process_factory
            self.context_factory = context_factory
            self.window_factory = window_factory
            return navigation.run_rift_navigation(
                self.player, timeout_seconds=TIMEOUT, expected_map_id=MAP, expected_pid=PID,
                load_timeout_seconds=1, on_ready=self.on_ready,
                room_departure=self.read_generation if room_departure else None,
                **background_options, **navigation_options)

    def test_test_navigation_starts_as_soon_as_star_circle_opens_above_five_minutes(self):
        reader = self.readers[0]
        reader.read_rift_outcome.return_value = None
        reader.read_rift_exits.side_effect = [(MAP, ()), (MAP, ((1500.0, 0.0, 0.0),))]
        self.contexts[0].wait.side_effect = lambda *, ms: self.wait(ms / 1000)
        self.navigate.return_value = _WIN

        with patch.object(navigation, 'read_battle_state', return_value=(420, 2)) as state:
            self.assertEqual(self.run_bound(room_departure=True, prefer_open_circle=True), _WIN)

        state.assert_called_once_with(reader, MAP)
        self.assertEqual(reader.read_rift_exits.call_count, 2)
        self.assertGreater(self.clock, 0)
        self.assertLess(self.clock, .25, 'An opened exit must not wait for the old 250ms poll')
        self.combat.fight.assert_called_once_with(TIMEOUT)
        self.navigate.assert_called_once()

    def test_test_navigation_retains_star_empty_circle_fallback(self):
        reader = self.readers[0]
        reader.map_id.return_value = MAP
        reader.read_rift_outcome.return_value = None
        reader.read_rift_exits.return_value = (MAP, ())
        self.contexts[0].wait.side_effect = lambda *, ms: self.wait(ms / 1000)

        with patch.object(navigation, 'read_battle_state', side_effect=[(300, 2), (299.9, 2)]):
            result = self.run_bound(room_departure=True, prefer_open_circle=True)

        self.assertIn('倒计时不超过 5 分钟且撤离点未开放', result['departure'].reason)
        self.assertEqual(reader.read_rift_exits.call_count, 3)
        self.navigate.assert_not_called()

    def test_room_departure_stays_authorized_after_reader_reopens(self):
        self.navigate.side_effect = [GameUnavailable('无效的游戏内存范围'), _WIN]
        with patch.object(navigation, '_wait_for_room_departure', return_value=None) as wait:
            self.assertEqual(self.run_bound(room_departure=True), _WIN)
        wait.assert_called_once_with(self.contexts[0], self.readers[0], MAP, TIMEOUT,
                                     read_generation=self.read_generation, authorized=False,
                                     prefer_open_circle=False, combat=self.combat.fight)
        self.assertEqual(self.navigate.call_count, 2)

    def test_room_departure_uses_the_existing_round_deadline(self):
        def wait(_context, _reader, _map, deadline, **_options):
            self.clock = deadline

        with (patch.object(navigation, '_wait_for_room_departure', side_effect=wait),
              self.assertRaisesRegex(RuntimeError, '截止时间')):
            self.run_bound(room_departure=True)
        self.navigate.assert_not_called()

    def test_room_departure_wait_preserves_early_win(self):
        with patch.object(navigation, '_wait_for_room_departure', side_effect=navigation._Victory):
            self.assertEqual(self.run_bound(room_departure=True), _WIN)
        self.navigate.assert_not_called()

    def test_background_retry_requires_fresh_telemetry_without_a_foreground_window(self):
        background_factory = Mock(side_effect=self.contexts)
        self.navigate.side_effect = [GameUnavailable('无效的游戏内存范围'), _WIN]

        self.assertEqual(self.run_bound(background_factory=background_factory), _WIN)

        self.process_factory.assert_not_called()
        self.window_factory.assert_not_called()
        self.context_factory.assert_not_called()
        self.on_ready.assert_called_once_with()
        self.assertEqual([call.args for call in background_factory.call_args_list],
                         [(self.player, reader, MAP) for reader in self.readers])
        self.assertGreaterEqual(self.readers[1].snapshot.call_count, 2)
        self.assertLess(self.navigate.call_args.kwargs['timeout_seconds'], TIMEOUT)
        for context in self.contexts:
            context.close.assert_called_once_with()

    def test_background_factory_requires_the_original_room_process(self):
        background_factory = Mock()
        with self.assertRaisesRegex(ValueError, '已确认的战斗进程'):
            navigation.run_rift_navigation(self.player, timeout_seconds=TIMEOUT, expected_map_id=MAP,
                                           expected_pid=PID, context_factory=background_factory)
        background_factory.assert_not_called()

    def test_background_context_rebind_cannot_move_after_original_deadline(self):
        def slow_rebind(*_args):
            if background_factory.call_count == 2:
                self.clock += TIMEOUT
                return self.contexts[1]
            return self.contexts[0]

        background_factory = Mock(side_effect=slow_rebind)
        self.navigate.side_effect = [GameUnavailable('无效的游戏内存范围'), _WIN]

        with self.assertRaisesRegex(RuntimeError, '本局导航重试超时'):
            self.run_bound(background_factory=background_factory)

        self.navigate.assert_called_once()
        self.contexts[1].close.assert_called_once_with()

    def assert_successful_rebind(self):
        self.assertEqual(self.run_bound(), _WIN)
        self.assertEqual(self.factory.call_count, 2)
        self.process_factory.assert_called_once_with(PID)
        self.on_ready.assert_called_once_with()
        self.assertEqual([call.args[1] for call in self.navigate.call_args_list], self.readers)
        self.assertEqual([call.kwargs['map_id'] for call in self.navigate.call_args_list], [MAP, MAP])
        contexts = self.context_factory.call_args_list
        self.assertIs(contexts[0].kwargs['battle_window'], contexts[1].kwargs['battle_window'])
        remaining = self.navigate.call_args_list[1].kwargs['timeout_seconds']
        self.assertGreater(remaining, 0)
        self.assertLess(remaining, TIMEOUT)
        for reader, context in zip(self.readers, self.contexts):
            reader.__exit__.assert_called_once()
            context.close.assert_called_once_with()

    def test_direct_memory_range_failure_reopens_same_bound_battle(self):
        self.navigate.side_effect = [GameUnavailable('无效的游戏内存范围'), _WIN]
        self.assert_successful_rebind()

    def test_cold_rebind_can_collect_fresh_frames_without_reopening_again(self):
        self.readers.append(self.make_reader(300))

        def open_slowly():
            if self.factory.call_count == 2:
                self.clock += 2.2
            return self.open_reader()

        self.factory.side_effect = open_slowly
        self.navigate.side_effect = [GameUnavailable('无效的游戏内存范围'), _WIN]
        self.assertEqual(self.run_bound(), _WIN)
        self.assertEqual(self.factory.call_count, 2)
        self.assertEqual([call.args[1] for call in self.navigate.call_args_list], self.readers[:2])
        self.assertGreaterEqual(self.readers[1].snapshot.call_count, 2)

    def test_cold_rebind_cannot_extend_the_round_deadline(self):
        def open_slowly():
            if self.factory.call_count == 2:
                self.clock += 2.1
            return self.open_reader()

        self.factory.side_effect = open_slowly
        self.navigate.side_effect = [GameUnavailable('无效的游戏内存范围'), _WIN]
        with patch(__name__ + '.TIMEOUT', 2.35):
            with self.assertRaisesRegex(RuntimeError, '本局导航重试超时'):
                self.run_bound()
        self.assertEqual(self.factory.call_count, 2)
        self.navigate.assert_called_once()
        self.readers[1].__exit__.assert_called_once()
        self.assertAlmostEqual(self.clock, 2.35)

    def test_rebind_reports_focus_or_frozen_frames_when_the_map_is_readable(self):
        for focused, message in [(False, '前台|焦点'), (True, '快照|遥测|帧')]:
            with self.subTest(focused=focused):
                self.clock = 0.0
                reader = self.make_reader(200)
                if focused:
                    reader.snapshot.return_value = reader.snapshot.side_effect()
                    reader.snapshot.side_effect = None
                self.window.is_foreground.return_value = focused
                self.factory.side_effect = None
                self.factory.return_value = reader

                with (patch.object(navigation, 'plugin', self.memory),
                      patch.object(navigation, 'time', SimpleNamespace(monotonic=lambda: self.clock)),
                      self.assertRaisesRegex(RuntimeError, message)):
                    with navigation._bound_battle_reader(self.player, PID, MAP, .5, process=self.process,
                                                         battle_window=self.window, require_fresh=True):
                        self.fail('the rebind was authorized without both required guards')

    def test_unfocused_telemetry_retry_waits_for_the_bound_window_to_return(self):
        attempts = []

        def is_foreground():
            attempts.append(self.clock)
            return len(attempts) == 2

        self.window.is_foreground.side_effect = is_foreground
        self.navigate.side_effect = [GameUnavailable('无效的游戏内存范围'), _WIN]

        self.assert_successful_rebind()
        self.assertEqual(len(attempts), 2)
        self.assertAlmostEqual(attempts[1] - attempts[0], .5)

    def test_wrapped_snapshot_range_failure_reopens_same_bound_battle(self):
        error = RuntimeError('读取游戏状态失败（已重试 4 次）：无效的游戏内存范围')
        error.__cause__ = GameUnavailable('无效的游戏内存范围')
        self.navigate.side_effect = [error, _WIN]
        self.assert_successful_rebind()

    def test_focus_loss_and_frozen_telemetry_are_recoverable(self):
        self.readers.append(self.make_reader(300))
        self.contexts.append(Mock())
        self.navigate.side_effect = [GameUnavailable('游戏不在前台'),
                                     navigation.RouteTelemetryTimeout('角色状态快照未更新'), _WIN]
        self.assertEqual(self.run_bound(), _WIN)
        self.assertEqual(self.factory.call_count, 3)
        self.on_ready.assert_called_once_with()

    def test_frozen_replacement_reader_cannot_restart_movement(self):
        sample = self.sample_from(200, MAP)()
        self.readers[1].snapshot.side_effect = None
        self.readers[1].snapshot.return_value = sample
        self.navigate.side_effect = GameUnavailable('无效的游戏内存范围')
        with patch(__name__ + '.TIMEOUT', .5):
            with self.assertRaisesRegex(RuntimeError, '本局导航重试超时'):
                self.run_bound()
        self.navigate.assert_called_once()
        self.readers[1].__exit__.assert_called_once()
        self.assertAlmostEqual(self.clock, .5)

    def test_stop_during_retry_wait_prevents_reopening(self):
        self.navigate.side_effect = GameUnavailable('无效的游戏内存范围')

        def stop(_seconds):
            self.player.stop_event.is_set.return_value = True
            return True

        self.player.stop_event.wait.side_effect = stop
        with self.assertRaises(PlaybackStopped):
            self.run_bound()
        self.factory.assert_called_once_with()
        self.contexts[0].close.assert_called_once_with()
        self.readers[0].__exit__.assert_called_once()
        self.navigate.assert_called_once()

    def test_retry_rejects_a_different_map_before_using_new_reader(self):
        self.readers[1].snapshot.side_effect = self.readers[1].snapshot_stable.side_effect = (
            self.sample_from(200, 126003))
        self.navigate.side_effect = [GameUnavailable('无效的游戏内存范围'), _WIN]
        with self.assertRaisesRegex(RuntimeError, '地图.*不符|地图已变化'):
            self.run_bound()
        self.assertEqual(self.factory.call_count, 2)
        self.readers[1].__exit__.assert_called_once()
        self.context_factory.assert_called_once()
        self.navigate.assert_called_once()

    def test_retry_does_not_reopen_after_pinned_process_exits(self):
        def exit_during_navigation(*_args, **_kwargs):
            self.process.is_running.return_value = False
            raise GameUnavailable('无效的游戏内存范围')

        self.navigate.side_effect = exit_during_navigation
        with self.assertRaisesRegex(RuntimeError, '进程.*(变化|退出|不存在)'):
            self.run_bound()
        self.process_factory.assert_called_once_with(PID)
        self.factory.assert_called_once_with()
        self.contexts[0].close.assert_called_once_with()
        self.readers[0].__exit__.assert_called_once()

    def test_terminal_failure_logs_the_last_pose_even_after_the_reader_is_gone(self):
        def lose_reader(_context, reader, *_args, **kwargs):
            if diagnostic := kwargs.get('diagnostic'):
                diagnostic.phase = '跨层移动'
                diagnostic.sample = reader.snapshot_stable()
                diagnostic.target = (-2150, -1358, 871.5)
            self.process.is_running.return_value = False
            raise GameUnavailable('无效的游戏内存范围')

        self.navigate.side_effect = lose_reader
        with self.assertRaisesRegex(RuntimeError, '进程.*(变化|退出|不存在)'):
            self.run_bound()

        snapshots = [call.args[0] for call in self.player._log_event.call_args_list
                     if call.args[0].startswith('跑图失败快照')]
        self.assertEqual(len(snapshots), 1)
        for fragment in ('126002', '4321', '跨层移动', '(100, 0.0, 0.0)', '已落地',
                         '(-2150, -1358, 871.5)', '1 次'):
            self.assertIn(fragment, snapshots[0])

    def test_unrelated_game_unavailability_is_fatal_without_rebind(self):
        self.navigate.side_effect = GameUnavailable('地图已变化，停止跑图')
        with self.assertRaisesRegex(GameUnavailable, '地图已变化'):
            self.run_bound()
        self.factory.assert_called_once_with()
        self.contexts[0].close.assert_called_once_with()
        self.readers[0].__exit__.assert_called_once()


if __name__ == '__main__':
    unittest.main()
