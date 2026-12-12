"""Native navigation and new autoroute checks using fake game-frame bridges."""
import inspect
import io
from pathlib import Path
import subprocess
import struct
from threading import current_thread
from time import monotonic
from contextlib import nullcontext
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.core import storage
from macroflow.core.models import MacroScript
from macroflow.execution import python_script, ssjj_rift_input, zeustool_native_runner
from macroflow.execution.player import MacroPlayer
from macroflow.execution.ssjj_challenge_progress import ChallengeProgress
from macroflow.script_code import create_room
from macroflow.services.actions import action_defaults
from tools import ssjj_create_room


ROOT = Path(__file__).resolve().parents[1]
TEMP = ROOT / '.tmp/script-editor-window-20261126'


class IndustrialReader:
    """Pure memory boundary; retain real session and progress validation."""

    def __init__(self):
        self.pointers = {'shared': 1, 'room': 2, 'data': 4}
        self.events = []
        self.after_message = lambda: None

    def map_id(self):
        return 100001

    def ptr(self, slot):
        return self.pointers[slot]

    def field(self, obj, name):
        return obj, name

    def read(self, slot, size):
        value = {'_raceType': struct.pack('<i', 1001), 'IsObserver': b'\x00',
                 'LoadingFinish': b'\x01', 'IsGameOver': b'\x00'}[slot[1]]
        assert len(value) == size
        return value

    def u32(self, slot):
        assert slot[1] == 'State'
        return 4

    def check_room(self):
        self.events.append('active')

    def _read_rift_context(self, name, sample):
        assert name == 'message'
        self.events.append('message')
        result = self.map_id(), sample([], lambda *args: None)
        self.after_message()
        return result


def industrial_driver():
    from tools.ssjj_challenge_battle import _BattleSession

    player = MacroPlayer()
    reader = IndustrialReader()
    session = object.__new__(_BattleSession)
    session.map_id, session.shared, session.room, session.game, session.data = 100001, 1, 2, 3, 4
    session.shared_slot, session.room_slot, session.data_slot = 'shared', 'room', 'data'
    session.result, session.room_data, session.race_type = 5, 6, 1001
    session.reader, session.playback_player = reader, player
    session.map_route_room = session.expected_process = None
    session.combat_room = session.map_room
    session.check_room = reader.check_room
    session.check_control = session.check_camera = lambda: None
    session.transient_errors = ()
    driver = zeustool_native_runner.NativeBattleDriver(player, {'map_ids': [100001]})
    driver.session = session
    driver.channel = session.process_input = Mock()
    driver.channel.queued_key_status.return_value = 'applied'
    driver.progress = ChallengeProgress(reader, session.map_id, session.map_room)
    driver._progress_errors = ()
    driver.runtime = zeustool_native_runner.NativeAutorouteRuntime(driver, map_ids=[100001])
    return driver


class NativeNavigationRecoveryTests(TestCase):
    def setUp(self):
        self.enterContext(patch('tools.ssjj_mojin_attack.desktop_key_down', return_value=False))

    def test_public_navigation_result_survives_settlement(self):
        from macroflow.execution.autoroute_actions import navigate

        for attack_at_goal in (False, True):
            with self.subTest(attack_at_goal=attack_at_goal):
                driver = Mock()
                state = {'settled': False}
                runtime = zeustool_native_runner.NativeAutorouteRuntime(driver, map_ids=[100001])
                driver.observe.side_effect = lambda: SimpleNamespace(settled=state['settled'], victory=True)

                def move(action):
                    result = {'arrived': True}
                    runtime.result['navigation'] = result
                    state['settled'] = action['attack_at_goal']
                    return result

                driver.navigate.side_effect = move
                result = runtime.run(lambda active: navigate(active, {'attack_at_goal': attack_at_goal}))
                self.assertTrue(result['navigation']['arrived'])
                self.assertEqual(result['settled'], attack_at_goal)
                self.assertFalse(runtime.worker.is_alive())

    def test_station_attack_recovers_displacement_and_death_until_settlement(self):
        from tools.ssjj_challenge_battle import ChallengeBattleSettled, _StationDisplaced
        from macroflow.execution.ssjj_navigation import RouteActorDead

        for error, waiter in [(_StationDisplaced(SimpleNamespace(position=(61, 20, 30))), '_wait_for_navigation_pose'),
                              (RouteActorDead('fixture'), '_wait_for_respawn')]:
            with self.subTest(error=type(error).__name__):
                driver = IndustrialModuleTests().driver()
                actor = SimpleNamespace(position=(10, 20, 30), on_ground=True)
                driver.session.player = Mock(return_value=actor)
                driver.battle = Mock()
                driver.battle._plan_bound_leg.side_effect = [[(0, 0, 0), (10, 20, 30)], [(10, 20, 30)]]
                driver.battle._wait_for_navigation_pose.return_value = (actor, False)
                driver.battle._wait_for_respawn.return_value = actor
                driver.observe = Mock(return_value=SimpleNamespace(settled=True, victory=True))
                action = {'type': 'ssjj_mojin_navigate', 'map_id': 100001, 'target': [10, 20, 30],
                          'route_slot': 1, 'custom_route': True, 'algorithm': 'astar',
                          'attack_on_route': False, 'attack_at_goal': True}
                with patch('tools.ssjj_challenge_battle._route_input', side_effect=lambda session: nullcontext(driver.channel)), \
                     patch('tools.ssjj_challenge_battle.follow_combat_route') as follow, \
                     patch('tools.ssjj_challenge_battle._aim', side_effect=[error, ChallengeBattleSettled()]) as aim:
                    result = driver.navigate(action)
                getattr(driver.battle, waiter).assert_called_once_with(driver.session)
                self.assertEqual(driver.battle._plan_bound_leg.call_count, 2)
                self.assertEqual(follow.call_count, 1, 'already-grounded goal needs no duplicate walk')
                self.assertEqual(aim.call_count, 2)
                self.assertTrue(result['arrived'])
                self.assertTrue(driver.runtime.result['settled'])

    def test_navigation_delay_runs_before_movement_while_io_keeps_ticking(self):
        from macroflow.execution.autoroute_actions import navigate

        driver = Mock()
        driver.observe.return_value = SimpleNamespace(settled=False)
        runtime = zeustool_native_runner.NativeAutorouteRuntime(driver, map_ids=[100001])
        started = monotonic()
        observations = []

        def move(action):
            observations.append((monotonic() - started, driver.combat_tick.call_count, current_thread().name))
            return {'arrived': True}

        driver.navigate.side_effect = move
        runtime.run(lambda active: navigate(active, {'delay_ms': 120}))
        elapsed, ticks, owner = observations[0]
        self.assertGreaterEqual(elapsed, .1)
        self.assertGreaterEqual(ticks, 2)
        self.assertEqual(owner, 'native-autoroute-battle-io')
        driver.navigate.assert_called_once_with({'delay_ms': 120})


class IndustrialModuleTests(TestCase):
    def setUp(self):
        self.enterContext(patch('tools.ssjj_mojin_attack.desktop_key_down', return_value=False))

    def test_boost_blocks_extra_weapon_skill_and_cancels_an_existing_pulse(self):
        from tests.test_all_map_swift import AllMapSwiftAimTests, combat_frame, enemy
        from tools import ssjj_challenge_battle as battle_tools

        for pulse_before_boost in (False, True):
            with self.subTest(pulse_before_boost=pulse_before_boost):
                fixture = AllMapSwiftAimTests()
                fixture.setUp()
                try:
                    driver = self.driver()
                    driver.session = fixture.session
                    driver.session.native_single_owner = True
                    driver.session.process_input = driver.channel
                    driver.configure_boost('2v4v2e3e4e', 50, 20)
                    emissions = []
                    driver.channel.combat.side_effect = lambda **options: emissions.append(
                        (dict(options), driver.combat.actions_blocked)) or True
                    target = enemy(feet=(100, 0, 0))
                    fixture.current_tick = 10
                    if pulse_before_boost:
                        fixture.samples([combat_frame(20, target), combat_frame(30)])
                        read = driver.session.aim_frame.side_effect

                        def begin_boost(*args, **kwargs):
                            driver.tick_boost(fixture.clock)
                            return read(*args, **kwargs)

                        driver.session.aim_frame.side_effect = begin_boost
                    else:
                        driver.tick_boost(0)
                        fixture.samples([combat_frame(20)])
                    with patch.object(battle_tools, 'Thread', side_effect=AssertionError('unexpected IO thread')), \
                         patch('macroflow.execution.mojin_combat.Timer', side_effect=AssertionError('unexpected Timer')):
                        battle_tools._aim(driver.session, engage_distance=300, aim_distance=8000,
                                          use_weapon_skill=True, initial_frame=combat_frame(10, target))
                    self.assertFalse(any(options['skill'] for options, blocked in emissions if blocked))
                    self.assertTrue(any(options['fire'] for options, blocked in emissions if blocked))
                    self.assertEqual(any(options['skill'] for options, blocked in emissions if not blocked), pulse_before_boost)
                    driver.channel.queue_key.assert_any_call(50)
                    driver.channel.key.assert_not_called()
                    self.assertTrue(driver.boost.actions_active)
                finally:
                    fixture.doCleanups()

    def driver(self):
        return industrial_driver()

    def test_boost_key_wait_and_loop_wait_use_same_io_ticks(self):
        driver = self.driver()
        driver.configure_boost('2v4v', 300, 1)
        downs = []
        driver.channel.queue_key.side_effect = lambda key: downs.append(key) or len(downs)
        with patch('macroflow.execution.mojin_combat.Timer', side_effect=AssertionError('unexpected IO thread')):
            for now in (0, .001, .299):
                driver.tick_boost(now)
            self.assertEqual(downs, [50])
            self.assertTrue(driver.combat.actions_blocked)
            for received in (.3, .602, .904, 1.206):
                driver.tick_boost(received)
                driver.tick_boost(received + .299)
                driver.tick_boost(received + .301)
            self.assertEqual(downs, [50, 86, 52, 86, 49])
            driver.channel.queued_key_status.return_value = 'queued'
            driver.tick_boost(2)
            self.assertEqual(driver.boost_cycles, 0, 'primary weapon is still pending')
            self.assertTrue(driver.combat.actions_blocked)
            driver.channel.queued_key_status.return_value = 'applied'
            driver.tick_boost(2.1)
            self.assertEqual(driver.boost_cycles, 1)
            self.assertFalse(driver.combat.actions_blocked)
            resume = driver.boost._ready_at[0]
            self.assertEqual(resume, 3.1, 'full cooldown starts at final applied receipt')
            driver.tick_boost(resume - .001)
            self.assertEqual(downs, [50, 86, 52, 86, 49])
            driver.tick_boost(resume)
            self.assertEqual(downs, [50, 86, 52, 86, 49, 50])
        driver.configure_boost('', 300, 1)
        self.assertIsNone(driver.boost)
        self.assertFalse(driver.combat.actions_blocked)
        driver.configure_boost('2', 300, 1)
        self.assertEqual(len(driver.boost._actions[0]), 3)
        driver.configure_boost('2v4', 300, 1)
        self.assertEqual(len(driver.boost._actions[0]), 7)

    def test_user_boost_example_waits_between_every_adjacent_key(self):
        driver = self.driver()
        driver.configure_boost('2v4v2e3e4e', 50, 20)
        events = []
        now = 0

        driver.channel.queue_key.side_effect = lambda key: events.append((key, now)) or len(events)
        with patch('macroflow.execution.mojin_combat.Timer', side_effect=AssertionError('unexpected IO thread')):
            for millisecond in range(3001):
                now = millisecond / 1000
                driver.tick_boost(now)
                if driver.boost_cycles:
                    break
        self.assertEqual([key for key, _ in events], [50, 86, 52, 86, 50, 69, 51, 69, 52, 69, 49])
        self.assertEqual(len(events), 11)
        for before, after in zip(events, events[1:]):
            self.assertGreaterEqual(after[1] - before[1], .05 - 1e-9)
        self.assertEqual(driver.boost_cycles, 1)
        self.assertAlmostEqual(driver.boost._ready_at[0] - now, 20)

    def test_custom_navigation_consumes_saved_node_and_motion_options(self):
        driver = self.driver()
        driver.session.player = Mock(side_effect=[
            SimpleNamespace(position=(0, 0, 0), on_ground=True),
            SimpleNamespace(position=(10, 20, 30), on_ground=True),
        ])
        driver.battle = Mock()
        driver.battle._plan_bound_leg.return_value = [(0, 0, 0), (10, 20, 30)]
        action = {'type': 'ssjj_mojin_navigate', 'map_id': 100001, 'target': [10, 20, 30],
                  'node_target': 1, 'route_slot': 2, 'network_nodes': [[0, 0, 0], [10, 20, 30]],
                  'network_edges': [[0, 1]], 'algorithm': 'astar', 'corridor_tolerance': 90,
                  'attack_on_route': False, 'attack_at_goal': False, 'engage_distance': 123,
                  'aim_distance': 321, 'target_point': 'head'}
        with patch('macroflow.execution.ssjj_node_route.NodeRoute.from_action') as node, \
             patch('tools.ssjj_challenge_battle._route_input', return_value=nullcontext(driver.channel)), \
             patch('tools.ssjj_challenge_battle.follow_combat_route') as follow, \
             patch('tools.ssjj_challenge_battle._aim') as aim:
            result = driver.navigate(action)
        node.assert_called_once_with(action, use_source=False)
        driver.battle._plan_bound_leg.assert_called_once_with((0, 0, 0), (10, 20, 30), driver._check, algorithm='astar')
        self.assertTrue(result['arrived'])
        options = follow.call_args.kwargs
        self.assertIs(options['session'], driver.session)
        self.assertIsNone(options['engage_distance'])
        self.assertEqual((options['aim_distance'], options['target_point'], options['corridor_tolerance'],
                          options['planar_arrival_algorithm']), (123, 'head', 90, 'astar'))
        aim.assert_not_called()

    def test_new_autoroute_forwards_room_config_and_uses_native_navigation(self):
        from macroflow.services.autoroute_defaults import get_defaults, render_autoroute_source

        defaults = get_defaults({})
        defaults['script']['USE_CUSTOM_NAVIGATION'] = False
        source = render_autoroute_source('1', defaults['script'], defaults['navigation'])
        path = 'new-industrial1.py'
        namespace = {'__file__': path}
        exec(compile(source, path, 'exec'), namespace)
        namespace.update(ROOM_DIFFICULTY='普通', ROOM_PASSWORD='132')
        events = []

        class Context:
            def run_native_autoroute(self, path, *, room):
                events.append(('create', room))
                events.append(('loaded', 100001))
                events.append(('run', path))
                return 'runtime-result'

        self.assertEqual(namespace['main'](Context()), 'runtime-result')
        self.assertEqual(events, [
            ('create', {'channel': 'adventure', 'mode': '1', 'difficulty': 1011, 'room_password': '132', 'multiple_id': 1, 'camp': 1}),
            ('loaded', 100001), ('run', path),
        ])
        namespace['ROOM_DIFFICULTY'], namespace['ROOM_PASSWORD'] = 1012, ''
        namespace['main'](Context())
        self.assertEqual(events[-3][1]['difficulty'], 1012)
        self.assertEqual(events[-3][1]['room_password'], '')
        self.assertEqual(namespace['AUTOROUTE']['map_ids'], [100001])
        runtime = Mock()
        with patch('macroflow.execution.autoroute_actions.run_autoroute') as run_auto:
            namespace['program'](runtime)
        run_auto.assert_called_once_with(
            runtime,
            backpack=namespace['BACKPACK'],
            boost_keys=namespace['BOOST_KEYS'],
            boost_key_interval_ms=namespace['BOOST_KEY_INTERVAL_MS'],
            boost_loop_interval_seconds=namespace['BOOST_LOOP_INTERVAL_SECONDS'],
            boost_cooldown_driven=namespace['BOOST_COOLDOWN_DRIVEN'],
            red_door_no_mob_delay_seconds=namespace['RED_DOOR_NO_MOB_DELAY_SECONDS'],
            navigation=namespace['NAVIGATION'],
            use_custom_navigation=namespace['USE_CUSTOM_NAVIGATION'],
            map_id=100001,
        )
        self.assertNotIn('.lua', source)

    def test_loader_needs_no_archive_and_still_rejects_missing_capabilities(self):
        TEMP.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=TEMP) as folder:
            path = Path(folder) / 'route.py'
            metadata = {'format': zeustool_native_runner.FORMAT, 'map_ids': [100001],
                        'source': 'missing.lua', 'source_sha256': 'unused', 'runtime_calls': []}
            for calls, error in [([], None), (['unknown_fixture'], '缺少方法'),
                                 (['target_count'], '尚未核实')]:
                metadata['runtime_calls'] = calls
                path.write_text(f'AUTOROUTE = {metadata!r}\nROOM_PASSWORD = "132"\ndef program(runtime):\n    pass\n', 'utf-8')
                if error:
                    with self.assertRaises(zeustool_native_runner.NativeCapabilityError):
                        zeustool_native_runner.load_native_program(path)
                else:
                    self.assertEqual(zeustool_native_runner.load_native_program(path)[0], metadata)

    def test_new_password_defaults_and_explicit_public_password(self):
        self.assertEqual(action_defaults('ssjj_create_and_join_room')['room_password'], '132')
        self.assertEqual(create_room()['room_password'], '132')
        self.assertEqual(create_room(password='')['room_password'], '')
        connection = Mock()
        connection.recv.return_value = (True, None)
        context = python_script.ScriptContext(connection, ROOT)
        for supplied, expected in [({}, '132'), ({'password': ''}, ''), ({'password': 'saved'}, 'saved')]:
            context.create_room(**supplied)
            self.assertEqual(connection.send.call_args.args[0][1]['action']['room_password'], expected)
        self.assertEqual(ssjj_create_room._password(False), '132')
        with patch.object(ssjj_create_room.sys, 'stdin', io.StringIO('\n')):
            self.assertEqual(ssjj_create_room._password(True), '')
        for factory in (ssjj_create_room.create_and_enter_adventure, ssjj_create_room.create_and_enter_zombie):
            self.assertEqual(inspect.signature(factory).parameters['password'].default, '132')

    def test_saved_public_and_custom_passwords_round_trip_unchanged(self):
        TEMP.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=TEMP) as folder:
            path = Path(folder) / 'saved.py'
            for password in ('', 'saved'):
                action = {'type': 'ssjj_create_and_join_room', 'channel': 'adventure', 'mode': '1',
                          'difficulty': 1011, 'room_password': password}
                storage.save_script(MacroScript(actions=[action]), path)
                self.assertEqual(storage.load_script(path, strict=True).actions[0]['room_password'], password)

    def test_python_backpack_bridge_waits_for_confirmed_id_and_cancels(self):
        route = object.__new__(ssjj_rift_input._ProcessRoute)
        route.checkpoint = Mock()
        route._exports = Mock()
        route._exports.queue_backpack.return_value = {'accepted': True}
        route._exports.backpack_status.side_effect = [
            {'state': 'waiting-for-change', 'current': 1}, {'state': 'sent', 'current': 1},
            {'state': 'confirmed', 'current': 3},
        ]
        with patch.object(ssjj_rift_input.time, 'sleep'):
            self.assertEqual(route.select_backpack(3), 3)
        self.assertEqual(route._exports.queue_backpack.call_count, 3)
        route._exports.cancel_backpack.assert_called_once_with()
        route._exports.backpack_status.side_effect = None
        route._exports.backpack_status.return_value = {'state': 'waiting-for-change', 'current': 1}
        with self.assertRaises(TimeoutError):
            route.select_backpack(3, timeout_seconds=0)
        route._exports.backpack_status.return_value = {'error': 'Requested backpack is not available'}
        with self.assertRaisesRegex(RuntimeError, 'not available'):
            route.select_backpack(3)

    def test_game_frame_backpack_waits_checks_bag_and_sends_once(self):
        fixture = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync(process.argv[1], 'utf8');
const updater = source.slice(source.indexOf('function updateBackpack()'), source.indexOf('\nfunction finish('));
let current = 1, canChange = false, exists = true, writes = [];
const pointer = { writePointer() {}, readPointer() { return context; } };
const context = { isNull() { return false; } };
const input = { isNull() { return false; }, add() { return { writeS32(id) { writes.push(id); } }; } };
const scope = { backpack: { slot: 3, state: 'waiting-for-player', end: Date.now() + 1000 },
    backpackBindings: { shared: 1, table: 2, player: 'player', actor: 'actor', current: 'current',
        canChange: 'canChange', playerBag: 'bags', findBag: 'findBag', command: 'command',
        inputGetter: 'input', input: 'inputClass', bagOffset: 20 },
    Date, instanceValue: pointer, readStatic() {}, nil: null,
    unbox(value) { return { readS32() { return value; }, readU8() { return Number(value); } }; },
    objectClass() { return { equals(value) { return value === 'inputClass'; } }; },
    Memory: { alloc() { return { writeS32() {}, writePointer() {}, add() { return this; } }; } },
    Process: { pointerSize: 8 },
    backpackCall(method) {
        if (method === 'current') return current;
        if (method === 'canChange') return canChange;
        if (method === 'input') return input;
        if (method === 'findBag') return { isNull() { return !exists; } };
        return context;
    }
};
vm.createContext(scope); vm.runInContext(updater, scope);
scope.updateBackpack(); assert.equal(scope.backpack.state, 'waiting-for-change'); assert.deepEqual(writes, []);
canChange = true; scope.updateBackpack(); assert.equal(scope.backpack.state, 'sent'); assert.deepEqual(writes, [3]);
scope.updateBackpack(); assert.deepEqual(writes, [3]);
current = 3; scope.updateBackpack(); assert.equal(scope.backpack.state, 'confirmed'); assert.equal(scope.backpack.current, 3);
current = 1; exists = false; scope.backpack = { slot: 3, state: 'waiting-for-player', end: Date.now() + 1000 };
scope.updateBackpack(); assert.match(scope.backpack.error, /not available/); assert.deepEqual(writes, [3]);
exists = true; scope.backpack = { slot: 3, state: 'waiting-for-player', end: 0 };
scope.updateBackpack(); assert.deepEqual(writes, [3]);
console.log('backpack frame fixture: PASS');
'''
        result = subprocess.run(['node', '-e', fixture, str(ROOT / 'src/macroflow/execution/ssjj_rift_input.js')],
                                capture_output=True, text=True, check=True)
        self.assertIn('backpack frame fixture: PASS', result.stdout)
