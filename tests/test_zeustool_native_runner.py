"""Deterministic native autoroute contracts; never opens a game or sends input."""
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from contextlib import nullcontext
import shutil
import subprocess
from tempfile import TemporaryDirectory

from macroflow.execution import python_script


class NativeEntrypointTests(TestCase):
    def test_source_globals_cross_context_and_parent_without_losing_zero_or_empty_dict(self):
        from macroflow.execution import zeustool_native_runner as runner
        for source_globals in ({}, {'GameConfig': {'Max_GoldBox': 0, 'OpenBox_Weapon': 49}}):
            connection = Mock()
            connection.recv.return_value = (True, {'settled': False})
            context = python_script.ScriptContext(connection, Path('scripts').resolve())
            context.run_native_autoroute('configured.py', source_globals=source_globals)
            method, payload = connection.send.call_args.args[0]
            self.assertEqual(payload['source_globals'], source_globals)
            player = Mock()
            with patch.object(runner, 'run_native_autoroute', return_value={'settled': False}) as run:
                python_script._request(method, payload, player, None, set(), 0, {})
            run.assert_called_once_with(payload['path'], player, source_globals=source_globals)

    def test_runner_passes_optional_config_to_generated_program_and_keeps_default_entry(self):
        from macroflow.execution import zeustool_native_runner as runner
        player = Mock(stop_event=Event())
        driver = Mock()
        driver.observe.return_value = SimpleNamespace(settled=False)
        config = {'GameConfig': {'Max_GoldBox': 0, 'OpenBox_Weapon': 49}}
        received = []
        def program(runtime, *, source_globals=None):
            received.append(source_globals)
        with patch.object(runner, 'load_native_program', return_value=({'map_ids': [100001]}, program)), \
             patch.object(runner, 'NativeBattleDriver', return_value=driver):
            runner.run_native_autoroute('configured.py', player, source_globals=config)
            runner.run_native_autoroute('industrial.py', player)
        self.assertEqual(received, [config, None])

    def test_context_resolves_native_path_before_parent_rpc(self):
        connection = Mock()
        connection.recv.return_value = (True, {'settled': True})
        context = python_script.ScriptContext(connection, Path('scripts/自动跑图/原生/工业/工业1').resolve())
        self.assertTrue(hasattr(context, 'run_native_autoroute'), 'native autoroute RPC is missing')
        result = context.run_native_autoroute('工业1.py')
        self.assertEqual(result, {'settled': True})
        connection.send.assert_called_once_with(('run_native_autoroute', {
            'path': str((context._directory / '工业1.py').resolve()),
        }))


class NativeControllerTests(TestCase):
    def runner(self):
        from macroflow.execution import zeustool_native_runner as runner
        return runner

    def test_industrial_route_keeps_all_points_and_gate_barriers(self):
        runner = self.runner()
        driver = Mock()
        driver.observe.return_value = SimpleNamespace(settled=False)
        runtime = runner.NativeAutorouteRuntime(driver, map_ids=[100001])
        runtime.invoke('mi_clearPath')
        for index in range(11):
            runtime.invoke('mi_addPoint', index * 100, 0, 0, 6 if index in (2, 8) else 5 if index == 10 else 0)
        runtime.invoke('mi_startPath')
        for _ in range(11):
            runtime.controller_tick()
        self.assertEqual([call.args[0].flag for call in driver.visit.call_args_list],
                         [0, 0, 6, 0, 0, 0, 0, 0, 6, 0, 5])
        self.assertEqual(driver.gate.call_count, 2)
        self.assertEqual(runtime.invoke('mi_getPathIdx'), 11)
        self.assertTrue(runtime.invoke('mi_isRunning'), 'route endpoint is not round completion')

    def test_source_sleep_keeps_controller_responsive(self):
        runner = self.runner()
        driver = Mock()
        driver.observe.return_value = SimpleNamespace(settled=False)
        runtime = runner.NativeAutorouteRuntime(driver, map_ids=[100001])
        with patch.object(runtime, '_wait', side_effect=lambda seconds: runtime.controller_tick()):
            runtime.invoke('sleep', 1000)
        self.assertGreaterEqual(driver.combat_tick.call_count, 1)

    def test_dynamic_path_reset_is_visible_without_running_old_tail(self):
        runner = self.runner()
        driver = Mock()
        driver.observe.return_value = SimpleNamespace(settled=False)
        runtime = runner.NativeAutorouteRuntime(driver, map_ids=[100001])
        runtime.invoke('mi_addPoint', 100, 0, 0, 0)
        runtime.invoke('mi_addPoint', 200, 0, 0, 0)
        runtime.invoke('mi_startPath')
        runtime.controller_tick()
        runtime.invoke('mi_clearPath')
        runtime.invoke('mi_addPoint', 300, 0, 0, 5)
        runtime.invoke('mi_startPath')
        runtime.controller_tick()
        self.assertEqual([call.args[0].position for call in driver.visit.call_args_list], [(100, 0, 0), (300, 0, 0)])
        self.assertEqual(runtime.invoke('mi_getPathIdx'), 1)

    def test_settlement_must_come_from_same_round_driver(self):
        runner = self.runner()
        driver = Mock()
        driver.observe.return_value = SimpleNamespace(settled=True, victory=True)
        runtime = runner.NativeAutorouteRuntime(driver, map_ids=[100001])
        runtime.controller_tick()
        self.assertFalse(runtime.invoke('mi_isRunning'))
        self.assertTrue(runtime.result['settled'])

    def test_unsupported_telemetry_reports_named_operation(self):
        runner = self.runner()
        runtime = runner.NativeAutorouteRuntime(Mock(), map_ids=[100001])
        with self.assertRaisesRegex(RuntimeError, 'mi_nonexistent'):
            runtime.invoke('mi_nonexistent')

    def test_source_wait_does_not_expire_while_player_is_paused(self):
        runner = self.runner()
        runtime = runner.NativeAutorouteRuntime(Mock(), map_ids=[100001])
        clock = [0., 0.]
        waits = []
        def wait(seconds):
            waits.append(seconds)
            if len(waits) == 1:
                clock[:] = [2., 2.]
            else:
                clock[0] += .2
        with patch.object(runner, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(runtime, '_paused_seconds', side_effect=lambda: clock[1]), \
             patch.object(runtime, '_wait', side_effect=wait):
            runtime.invoke('sleep', 1000)
        self.assertGreaterEqual(len(waits), 6)

    def test_manual_input_waits_for_navigation_turn_handoff(self):
        runner = self.runner()
        driver = Mock()
        driver.in_flight = True
        runtime = runner.NativeAutorouteRuntime(driver, map_ids=[100001])
        receipt = {'ready': __import__('threading').Event()}
        runtime.commands.put(('key_down', (ord('v'),), receipt))
        runtime._drain()
        self.assertFalse(receipt['ready'].is_set())
        driver.key.assert_not_called()
        driver.in_flight = False
        runtime._drain()
        self.assertTrue(receipt['ready'].is_set())
        driver.key.assert_called_once_with(86, True)

    def test_explicit_path_stop_changes_lua_running_state_and_can_restart(self):
        runtime = self.runner().NativeAutorouteRuntime(Mock(), map_ids=[100001])
        runtime.invoke('path_add', 100, 0, 0)
        runtime.invoke('path_start')
        self.assertTrue(runtime.invoke('is_running'))
        runtime.invoke('path_stop')
        self.assertFalse(runtime.invoke('is_running'))
        runtime.invoke('path_start')
        self.assertTrue(runtime.invoke('is_running'))


class SharedNativeInputTests(TestCase):
    def test_native_collector_startup_keys_and_renewals_consume_each_press_once(self):
        node = shutil.which('node')
        self.assertIsNotNone(node)
        root = Path(__file__).resolve().parents[1]
        fixture = (root / 'tests/fixtures/ssjj_workspace_input.cjs').read_text('utf-8')
        probe = """
for (const [name, code] of [['Three',51],['Four',52],['Five',53],['Six',54],['V',118],['C',99]]) {
    agent.setUserKey(name, true); frame();
    assert.equal(enqueued.at(-1), code);
    const before = enqueued.length;
    agent.setUserKey(name, true); frame();
    assert.equal(enqueued.length, before, name + ' lease renewal repeated a one-shot key');
    agent.setUserKey(name, false);
    agent.setUserKey(name, true); frame();
    assert.equal(enqueued.length, before + 1, name + ' next press was lost');
    agent.setUserKey(name, false);
}
"""
        fixture = fixture.replace("agent.setUserKey('P', true);", probe + "agent.setUserKey('P', true);")
        temporary_root = root / '.tmp/script-editor-window-20261126'
        temporary_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=temporary_root) as folder:
            path = Path(folder) / 'native-key-fixture.cjs'
            path.write_text(fixture, encoding='utf-8')
            result = subprocess.run([node, str(path), 'src/macroflow/execution/ssjj_rift_input.js'],
                                    cwd=root, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_queued_mouse_waits_for_confirmed_angle_before_first_press(self):
        from macroflow.execution.mojin_combat import MojinCombat
        combat = MojinCombat(log=Mock(), normal_actions=(('mouse:left', 200),))
        send = Mock()
        target = SimpleNamespace(identity=3, boss=False)
        combat.tick_actions(target, 0, send, timed_release=False, allow_mouse=False)
        send.assert_not_called()
        combat.tick_actions(target, .1, send, timed_release=False, allow_mouse=True)
        send.assert_called_once_with('mouse:left', True)

    def test_boss_and_normal_first_frame_turn_full_error_before_fire(self):
        from tests.test_all_map_swift import AllMapSwiftAimTests, combat_frame, enemy
        from macroflow.execution.mojin_combat import MojinCombat
        from tools.ssjj_challenge_battle import _aim
        from math import degrees, atan2
        for boss in (False, True):
            fixture = AllMapSwiftAimTests()
            fixture.setUp()
            try:
                target = enemy(feet=(0, 10000, 1000), boss=boss)
                fixture.session.native_single_owner = True
                fixture.session.native_combat = MojinCombat(log=Mock(), travel_distance=18000)
                fixture.session.native_send_action = Mock()
                fixture.current_tick = 10
                fixture.samples([combat_frame(20, target, angles=(90, degrees(atan2(1000, 10000)))),
                                 combat_frame(30)])
                _aim(fixture.session, engage_distance=18000, aim_distance=18000,
                     initial_frame=combat_frame(10, target))
                self.assertEqual(fixture.events[0], (10, 0., 'turn', -750, -48))
                self.assertEqual((fixture.events[1][0], fixture.events[1][2]), (20, 'fire'))
            finally:
                fixture.doCleanups()

    def test_queue_keeps_mouse_step_distinct_from_keyboard(self):
        from macroflow.execution.mojin_combat import MojinCombat
        combat = MojinCombat(log=Mock(), normal_actions=(('2', 200), ('mouse:left', 200)), boss_actions=())
        send = Mock()
        target = SimpleNamespace(identity=3, boss=False)
        combat.tick_actions(target, 0, send, timed_release=False)
        combat.tick_actions(target, .21, send, timed_release=False)
        self.assertEqual(send.call_args_list[-1].args, ('mouse:left', True))
        self.assertFalse(combat.actions_ready(SimpleNamespace(identity=4, boss=True), .21))

    def test_native_channel_supports_original_startup_keys(self):
        from macroflow.execution.ssjj_rift_input import _ProcessRoute
        channel = object.__new__(_ProcessRoute)
        channel.process = SimpleNamespace(is_running=lambda: True)
        channel.player = SimpleNamespace(paused=False)
        channel.checkpoint = Mock()
        channel._exports = SimpleNamespace(set_user_key=Mock(return_value={'accepted': True}))
        for vk, name in [(51, 'Three'), (52, 'Four'), (53, 'Five'), (54, 'Six'), (86, 'V'), (67, 'C')]:
            channel.key(vk, True)
            self.assertEqual(channel._exports.set_user_key.call_args.args, (name, True))

class NativeDriverContractTests(TestCase):
    def driver(self):
        from macroflow.execution.zeustool_native_runner import NativeBattleDriver
        driver = NativeBattleDriver(Mock(), {'source': 'industrial fixture'})
        driver._progress_errors = (type('GameUnavailable', (RuntimeError,), {}),)
        driver._check = Mock(return_value=False)
        driver._combat = Mock()
        driver.runtime = SimpleNamespace(finished=__import__('threading').Event(), _drain=Mock())
        driver.session = SimpleNamespace(map_id=100001, map_room=(100001, 1, 2, 3, 4),
                                        player=Mock(return_value=SimpleNamespace(position=(0, 0, 0), on_ground=True)),
                                        reader=Mock(), active=Mock(),
                                        pve=SimpleNamespace(SnapshotChanged=type('SnapshotChanged', (RuntimeError,), {}), read_enemy_counts=Mock(
                                            return_value=SimpleNamespace(map_id=100001, mobs=0, bosses=0))))
        driver.session.aim_frame = Mock(return_value=(1, (0, 0, 0), (0, 0), (1, 1), [], (0, 0, 0)))
        return driver

    def test_recorded_post_gate_segment_uses_authored_coordinates_without_mesh_planning(self):
        from macroflow.execution.zeustool_native_runner import NativePoint
        from tools import ssjj_challenge_battle as battle_tools
        driver = self.driver()
        start = SimpleNamespace(position=(3321.65, 7230.83, 519.79))
        target = NativePoint((3280.20, 8605.75, 519.79))
        driver.session.player = Mock(side_effect=[start, SimpleNamespace(position=target.position)])
        runtime = SimpleNamespace(generation=1, index=9, combat_enabled=True, enemy_distance=18000, _drain=Mock())
        with patch.object(battle_tools, '_route_input', return_value=nullcontext(Mock())), \
             patch.object(battle_tools, 'follow_combat_route') as follow:
            driver.visit(target, None, runtime)
        route = follow.call_args.args[1]
        self.assertEqual(route.points, [start.position, target.position])
        self.assertEqual(follow.call_args.kwargs['engage_distance'], 18000)

    def test_gate_requires_new_active_then_broken_and_never_uses_fixed_duration(self):
        from macroflow.execution.zeustool_native_runner import NativePoint
        from tools import ssjj_challenge_battle as battle_tools
        driver = self.driver()
        driver.barrier = 0
        states = [SimpleNamespace(sequence=1, door_state='active', wave=None),
                  SimpleNamespace(sequence=2, door_state='broken', wave=None)]
        driver.progress = SimpleNamespace(begin_door=lambda **options: 0,
                                         sample=lambda room: states.pop(0) if len(states) > 1 else states[0])
        point, following = NativePoint((0, 0, 0), 6), NativePoint((0, 1000, 0))
        runtime = SimpleNamespace(enemy_distance=18000, index=2, _drain=Mock())
        def aim(session, **options):
            self.assertEqual(options['fixed_target'], (0, 1000, 35))
            self.assertNotIn('seconds', options)
            self.assertTrue(options['checkpoint']())
        with patch.object(battle_tools, '_aim', side_effect=aim) as run:
            driver.gate(point, following, runtime)
        run.assert_called_once()

    def test_gate_accepts_current_active_at_verified_station_then_requires_fresh_break(self):
        from macroflow.execution import zeustool_native_runner as runner
        NativePoint = runner.NativePoint
        from macroflow.execution import ssjj_challenge_progress as progress
        from tools import ssjj_challenge_battle as battle_tools
        driver = self.driver()
        driver.barrier = 0
        driver.progress = progress.ChallengeProgress(Mock(), 100001, driver.session.map_room)
        current = [progress.ChallengeMessage(200, 300, 47, None)]
        def aim(session, **options):
            self.assertFalse(options['checkpoint'](), 'current active must not complete the gate')
            current[0] = progress.ChallengeMessage(200, 301, 48, None)
            self.assertTrue(options['checkpoint']())
        with patch.object(progress, 'read_challenge_message', side_effect=lambda reader: (100001, current[0])), \
             patch.object(runner, 'monotonic', side_effect=range(0, 1000, 20)), \
             patch.object(battle_tools, '_aim', side_effect=aim) as shoot:
            driver.gate(NativePoint((0, 0, 0), 6), NativePoint((0, 1000, 0)), SimpleNamespace(enemy_distance=18000, index=2, _drain=Mock()))
        shoot.assert_called_once()

    def test_stale_broken_gate_does_not_authorize_shooting_or_forward_progress(self):
        from macroflow.execution import zeustool_native_runner as runner
        from tools import ssjj_challenge_battle as battle_tools
        driver = self.driver()
        driver.barrier = 0
        from macroflow.execution import ssjj_challenge_progress as progress
        driver.progress = progress.ChallengeProgress(Mock(), 100001, driver.session.map_room)
        runtime = SimpleNamespace(enemy_distance=18000, index=2)
        with patch.object(runner, 'monotonic', side_effect=[0, 70, 140]), \
             patch.object(progress, 'read_challenge_message', return_value=(100001, progress.ChallengeMessage(200, 300, 48, None))), \
             patch.object(battle_tools, '_aim') as aim:
            with self.assertRaisesRegex(TimeoutError, '尚未确认'):
                driver.gate(runner.NativePoint((0, 0, 0), 6), runner.NativePoint((0, 1000, 0)), runtime)
        aim.assert_not_called()

    def test_round_end_during_checkpoint_is_a_result_not_worker_failure(self):
        from macroflow.execution.zeustool_native_runner import NativeAutorouteRuntime
        from tools.ssjj_challenge_battle import ChallengeBattleSettled
        driver = Mock()
        driver.open.return_value = None
        driver.checkpoint.side_effect = ChallengeBattleSettled('same room')
        driver.observe.return_value = SimpleNamespace(settled=True, victory=None)
        runtime = NativeAutorouteRuntime(driver, map_ids=[100001])
        result = runtime.run(lambda host: host.invoke('is_running'))
        self.assertTrue(result['settled'])

    def test_terminal_reader_preserves_actual_win_loss_and_unknown(self):
        from tools.ssjj_challenge_battle import ChallengeBattleSettled
        for outcome in (True, False, None):
            driver = self.driver()
            reader = SimpleNamespace(read_rift_outcome=Mock(return_value=outcome))
            driver.session = SimpleNamespace(active=Mock(side_effect=ChallengeBattleSettled('same round')), reader=reader)
            observation = driver.observe()
            self.assertTrue(observation.settled)
            self.assertIs(observation.victory, outcome)
            self.assertEqual(driver.session.active.call_count, 2)

    def test_terminal_reader_rejects_room_change_during_outcome_read(self):
        from tools.ssjj_challenge_battle import ChallengeBattleSettled
        driver = self.driver()
        driver.session = SimpleNamespace(
            active=Mock(side_effect=[ChallengeBattleSettled('same round'), RuntimeError('room changed')]),
            reader=SimpleNamespace(read_rift_outcome=Mock(return_value=True)))
        with self.assertRaisesRegex(RuntimeError, 'room changed'):
            driver.observe()
