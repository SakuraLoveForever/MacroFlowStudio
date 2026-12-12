"""Parent-owned autoroute preparation never reconnects an already active battle."""
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from hypothesis import example, given, settings, strategies as st

from macroflow.execution import autoroute_actions, python_script, zeustool_native_runner as runner


ROOM = {'channel': 'adventure', 'mode': '1', 'difficulty': 1016,
        'multiple_id': 101601, 'room_password': '132'}
METADATA = {'map_ids': [100001]}


def _confirmed_battle():
    from macroflow.execution.ssjj_challenge_actions import _CreatedChallenge
    return _CreatedChallenge('confirmed-room', SimpleNamespace(pid=42), SimpleNamespace(pid=1),
                             map_id=100001, adventure_difficulty=(1016, 101601))


def _player():
    return Mock(stop_event=Event(), _created_challenge_battle=_confirmed_battle())


class ActiveAutorouteBattleTests(TestCase):
    @settings(max_examples=80, deadline=None, derandomize=True)
    @example(mode='1', option_index=0, password='')
    @given(mode=st.sampled_from(['1', '2', '3']), option_index=st.integers(0, 10),
           password=st.sampled_from(['', '132', 'a 1']))
    def test_2c82fae7_helper_delegates_room_without_child_creation(self, mode, option_index, password):
        from macroflow.execution.ssjj_room_catalog import room_entry
        entry = room_entry('adventure', mode)
        difficulty = entry.options[option_index % len(entry.options)][0]
        connection = Mock(spec=['send', 'recv'])
        connection.recv.return_value = (True, 'finished')
        ctx = python_script.ScriptContext(connection, Path('scripts').resolve())
        self.assertEqual(autoroute_actions.create_room_and_run(
            ctx, 'route.py', channel='adventure', mode=mode, difficulty=difficulty,
            password=password), 'finished')
        connection.send.assert_called_once_with(('run_native_autoroute', {
            'path': str((ctx._directory / 'route.py').resolve()),
            'room': dict(channel='adventure', mode=mode, difficulty=difficulty,
                         multiple_id=1, room_password=password)}))

    @settings(max_examples=100, deadline=None, derandomize=True)
    @example(active=True, mismatch='none', source_present=False)
    @given(active=st.booleans(), mismatch=st.sampled_from(['none', 'map', 'difficulty', 'unconfirmed', 'init']),
           source_present=st.booleans())
    def test_2c82fae7_parent_reuses_only_confirmed_battle_before_binding(self, active, mismatch, source_present):
        from macroflow.execution import ssjj_challenge_actions as rooms, ssjj_input_hooks
        from macroflow.execution.player.control import PlaybackStopped
        events = []
        match = _confirmed_battle()
        if mismatch == 'map':
            match = replace(match, map_id=100002)
        elif mismatch == 'difficulty':
            match = replace(match, adventure_difficulty=(1012, 1))
        stopped = Event()
        player = SimpleNamespace(
            stop_event=stopped,
            _created_challenge_battle=match if active and mismatch != 'unconfirmed' else None,
            _stop_mojin_aim=lambda: None, wait_while_paused=lambda: None,
            _log_event=lambda message: events.append(('log', message)))
        program, result = object(), object()
        source = {'value': 17} if source_present else None
        driver = object()
        def create(owner, action):
            self.assertIs(owner, player)
            self.assertEqual(action, {**ROOM, 'type': rooms.CREATE_AND_JOIN_ROOM})
            events.append(('create',))
            owner._created_challenge_battle = _confirmed_battle()
        def bind(owner, metadata, *, room):
            self.assertIs(owner, player)
            self.assertIs(metadata, METADATA)
            self.assertIs(room, ROOM)
            events.append(('bind',))
            return driver
        def run(bound_program, *, source_globals):
            self.assertIs(bound_program, program)
            self.assertIs(source_globals, source)
            events.append(('run',))
            return result
        def runtime(bound_driver, *, map_ids):
            self.assertIs(bound_driver, driver)
            self.assertIs(map_ids, METADATA['map_ids'])
            return SimpleNamespace(run=run)
        # Only host probes, room RPC and native execution boundaries are faked.
        with (patch.object(stopped, 'wait', side_effect=lambda seconds: stopped.set() or True),
              patch.object(runner, 'load_native_program', return_value=(METADATA, program)),
              patch.object(ssjj_input_hooks, 'battle_pids', return_value=[42] if active else []),
              patch('macroflow.execution.adventure_battle_exit.initialized_battle_launch',
                    return_value=not active or mismatch != 'init'),
              patch.object(rooms, 'run_challenge_action', side_effect=create),
              patch.object(runner, 'NativeBattleDriver', side_effect=bind),
              patch.object(runner, 'NativeAutorouteRuntime', side_effect=runtime)):
            valid = not active or mismatch == 'none'
            if valid:
                self.assertIs(runner.run_native_autoroute('route.py', player, room=ROOM,
                                                        source_globals=source), result)
            else:
                with self.assertRaises(PlaybackStopped) as caught:
                    runner.run_native_autoroute('route.py', player, room=ROOM, source_globals=source)
                self.assertIsInstance(caught.exception.__cause__, RuntimeError)
                reason = {
                    'map': '当前对局与所选关卡或冒险难度不一致',
                    'difficulty': '当前对局与所选关卡或冒险难度不一致',
                    'unconfirmed': '检测到未确认的战斗端',
                    'init': '刚创建的房间已离开或发生变化',
                }[mismatch]
                self.assertIn(reason, str(caught.exception.__cause__))
        self.assertEqual([e[0] for e in events if e[0] != 'log'],
                         ([] if not valid else (['bind', 'run'] if active else ['create', 'bind', 'run'])))
        if active and mismatch == 'none':
            self.assertIs(player._created_challenge_battle, match)

    def setUp(self):
        self.enterContext(patch('macroflow.execution.adventure_battle_exit.initialized_battle_launch',
                                return_value=True))

    def test_helper_sends_optional_room_to_parent_instead_of_creating_in_child(self):
        connection = Mock()
        connection.recv.return_value = (True, 'finished')
        ctx = python_script.ScriptContext(connection, Path('scripts').resolve())
        result = autoroute_actions.create_room_and_run(
            ctx, '工业1.py', channel='adventure', mode='1', difficulty='专家5', password='132')
        self.assertEqual(result, 'finished')
        connection.send.assert_called_once_with(('run_native_autoroute', {
            'path': str((ctx._directory / '工业1.py').resolve()), 'room': ROOM,
        }))

    def test_parent_dispatch_forwards_room_and_source_globals_exactly(self):
        player = Mock()
        data = {'path': '工业1.py', 'room': ROOM, 'source_globals': {}}
        with patch.object(runner, 'run_native_autoroute', return_value='finished') as run:
            self.assertEqual(python_script._request('run_native_autoroute', data, player, None, set(), 0, {}),
                             'finished')
        run.assert_called_once_with('工业1.py', player, room=ROOM, source_globals={})

    def test_active_battle_skips_room_creation_and_uses_existing_native_runtime(self):
        from macroflow.execution import ssjj_challenge_actions as room_actions, ssjj_input_hooks
        player, program, driver, runtime = _player(), Mock(), Mock(), Mock()
        runtime.run.return_value = 'finished'
        with (patch.object(runner, 'load_native_program', return_value=(METADATA, program)),
              patch.object(ssjj_input_hooks, 'battle_pids', return_value=[42]),
              patch.object(room_actions, 'run_challenge_action') as create,
              patch.object(runner, 'NativeBattleDriver', return_value=driver) as new_driver,
              patch.object(runner, 'NativeAutorouteRuntime', return_value=runtime)):
            self.assertEqual(runner.run_native_autoroute('工业1.py', player, room=ROOM), 'finished')
        create.assert_not_called()
        new_driver.assert_called_once_with(player, METADATA, room=ROOM)
        runtime.run.assert_called_once_with(program, source_globals=None)

    def test_no_battle_creates_the_requested_room_before_runtime_binding(self):
        from macroflow.execution import ssjj_challenge_actions as room_actions, ssjj_input_hooks
        player, program, driver, runtime = _player(), Mock(), Mock(), Mock()
        events = []
        player._created_challenge_battle = None

        def create_room(*args):
            events.append('created-and-loaded')
            player._created_challenge_battle = _confirmed_battle()

        runtime.run.side_effect = lambda *args, **kwargs: events.append('run') or 'finished'
        with (patch.object(runner, 'load_native_program', side_effect=lambda path: events.append('validate') or (METADATA, program)),
              patch.object(ssjj_input_hooks, 'battle_pids', side_effect=lambda: events.append('probe') or []),
              patch.object(room_actions, 'run_challenge_action', side_effect=create_room) as create,
              patch.object(runner, 'NativeBattleDriver', side_effect=lambda *args, **kwargs: events.append('bind') or driver),
              patch.object(runner, 'NativeAutorouteRuntime', return_value=runtime)):
            self.assertEqual(runner.run_native_autoroute('工业1.py', player, room=ROOM), 'finished')
        self.assertEqual(events, ['validate', 'probe', 'created-and-loaded', 'bind', 'run'])
        create.assert_called_once_with(player, {**ROOM, 'type': room_actions.CREATE_AND_JOIN_ROOM})

    def test_existing_wrong_or_unloaded_map_uses_actual_native_open_validation(self):
        from macroflow.execution import background_policy, memory_plugin, ssjj_challenge_actions as room_actions, ssjj_input_hooks
        from tools import ssjj_challenge_battle
        from macroflow.execution.player.control import PlaybackStopped
        for map_id in (47, 0):
            with self.subTest(map_id=map_id):
                reader = SimpleNamespace(map_id=lambda: map_id)
                plugin = SimpleNamespace(SSJJReader=lambda: nullcontext(reader), GameUnavailable=LookupError)

                failures = []

                def reject_map(runtime, program, **kwargs):
                    try:
                        runtime.driver.open(runtime)
                    except Exception as error:
                        failures.append(error)
                    raise PlaybackStopped()

                with (patch.object(runner, 'load_native_program', return_value=(METADATA, Mock())),
                      patch.object(ssjj_input_hooks, 'battle_pids', return_value=[42]),
                      patch.object(room_actions, 'run_challenge_action') as create,
                      patch.object(memory_plugin, 'import_plugin', return_value=plugin),
                      patch.object(background_policy, 'player_no_focus', return_value=True),
                      patch.object(ssjj_challenge_battle, 'ChallengeBattle') as battle,
                      patch.object(runner.NativeAutorouteRuntime, 'run', reject_map),
                      self.assertRaises(PlaybackStopped)):
                    runner.run_native_autoroute('工业1.py', _player(), room=ROOM)
                self.assertEqual(len(failures), 1)
                self.assertIsInstance(failures[0], RuntimeError)
                self.assertRegex(str(failures[0]), f'原生跑图地图不匹配：当前 {map_id}')
                create.assert_not_called()
                battle.assert_not_called()

    def test_ambiguous_reader_or_invalid_script_never_falls_back_to_lobby(self):
        from macroflow.execution import background_policy, memory_plugin, ssjj_challenge_actions as room_actions, ssjj_input_hooks
        from macroflow.execution.player.control import PlaybackStopped
        plugin = SimpleNamespace(SSJJReader=Mock(side_effect=RuntimeError('多个战斗端')), GameUnavailable=LookupError)

        failures = []

        def reject_reader(runtime, program, **kwargs):
            try:
                runtime.driver.open(runtime)
            except Exception as error:
                failures.append(error)
            raise PlaybackStopped()

        with (patch.object(runner, 'load_native_program', return_value=(METADATA, Mock())),
              patch.object(ssjj_input_hooks, 'battle_pids', return_value=[42, 43]),
              patch.object(room_actions, 'run_challenge_action') as create,
              patch.object(memory_plugin, 'import_plugin', return_value=plugin),
              patch.object(background_policy, 'player_no_focus', return_value=True),
              patch.object(runner.NativeAutorouteRuntime, 'run', reject_reader),
              self.assertRaises(PlaybackStopped)):
            runner.run_native_autoroute('工业1.py', _player(), room=ROOM)
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], RuntimeError)
        self.assertRegex(str(failures[0]), '多个战斗端')
        create.assert_not_called()
        with (patch.object(runner, 'load_native_program', side_effect=ValueError('脚本合同无效')),
              patch.object(ssjj_input_hooks, 'battle_pids') as probe,
              patch.object(room_actions, 'run_challenge_action') as create,
              self.assertRaisesRegex(ValueError, '脚本合同无效')):
            runner.run_native_autoroute('工业1.py', _player(), room=ROOM)
        probe.assert_not_called()
        create.assert_not_called()
