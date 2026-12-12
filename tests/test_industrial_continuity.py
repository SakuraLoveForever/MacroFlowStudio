"""Industrial continuity, primary-weapon preparation and room identity contracts."""
from types import SimpleNamespace
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import autoroute_actions as actions, zeustool_native_runner as native
from macroflow.execution.ssjj_room_catalog import adventure_difficulty_selection
from macroflow.execution import ssjj_challenge_actions as room_actions
from macroflow.execution.ssjj_room_create import RoomCreationBridge
from macroflow.execution.adventure_bridge import SendContextChanged
from tools import ssjj_challenge_battle as battle


class IndustrialContinuityTests(TestCase):
    def test_prepare_has_no_implicit_weapon_switching_combat_queue(self):
        runtime = Mock()
        runtime.position.return_value = (1, 0, 0)
        runtime.boost_ready.return_value = True
        actions.prepare_adventure(runtime, backpack=3, boost_keys='3e',
                                  boost_key_interval_ms=200, boost_loop_interval_seconds=20)
        runtime.key_seq_add.assert_not_called()
        runtime.key_seq_mouse.assert_not_called()
        runtime.configure_boost.assert_called_once_with('3e', 200, 20)
        from unittest.mock import call
        self.assertLess(runtime.mock_calls.index(call.boost_ready()), runtime.mock_calls.index(call.set_auto_fire(True)))

    def test_navigation_span_uses_the_existing_continuous_walker(self):
        driver = native.NativeBattleDriver(Mock(), {})
        driver.session = SimpleNamespace(map_id=100001)
        driver._check = Mock(return_value=False)
        context = Mock()
        from contextlib import nullcontext
        with (patch.object(battle, '_route_input', return_value=nullcontext(context)),
              patch.object(battle, 'follow_combat_route') as walk):
            driver._walk_navigation_span([(0, 0, 0), (100, 0, 0), (200, 0, 0)],
                                         {}, None, 8000, 'feet', 'dijkstra')
        for key in ('continuous_walk', 'follow_corners_in_motion', 'advance_past_corners'):
            self.assertIs(walk.call_args.kwargs.get(key), True)

    def test_plain_waypoint_legs_are_one_walk_not_separate_stop_scopes(self):
        driver = native.NativeBattleDriver(Mock(), {})
        current = [(0, 0, 0)]
        driver.session = SimpleNamespace(map_id=100001,
            player=lambda: SimpleNamespace(position=current[0], on_ground=True))
        driver.runtime = SimpleNamespace(generation=1, result={})
        driver._check = Mock(return_value=False)
        driver._combat = Mock()
        driver.battle = Mock()
        driver.battle._plan_bound_leg.side_effect = lambda start, goal, *args, **kwargs: [start, goal]
        walked = []
        def walk(points, *args, **kwargs):
            walked.append(tuple(points))
            for point in points:
                current[0] = point
                if callback := kwargs.get('on_progress'):
                    callback(SimpleNamespace(position=point, on_ground=True), 0)
        driver._walk_navigation_points = walk
        action = {'map_id': 100001, 'target': [300, 0, 0], 'attack_at_goal': False, 'route_slot': 2}
        with patch('tools.ssjj_mojin_actions._navigation_points', return_value=((300, 0, 0), ((100, 0, 0), (200, 0, 0)))):
            result = driver.navigate(action)
        self.assertTrue(result['arrived'])
        self.assertEqual(walked, [((0, 0, 0), (100, 0, 0), (200, 0, 0), (300, 0, 0))])

    def test_expert6_is_the_extracted_real_difficulty_multiplier_pair(self):
        self.assertEqual(adventure_difficulty_selection('1', '专家6'), (1016, 101602))

    def test_real_prepare_only_attacks_after_boost_final_one_was_consumed(self):
        from tests import test_native_cursor_unlock as fixtures
        fixture = fixtures.NativeCursorUnlockTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.driver.open, fixture.driver.close = Mock(), Mock()
        fixture.driver.select_backpack = Mock(side_effect=lambda slot: setattr(fixture, 'cursor', 0))
        fixture.driver.key = Mock()
        fixture.channel.combat.return_value = True
        keys, applied, shots = [], [], []
        def queue(key):
            keys.append(key)
            return len(keys)
        def status(command):
            applied.append(keys[command - 1])
            return 'applied'
        def attack(*args, **kwargs):
            self.assertTrue(applied)
            self.assertEqual(applied[-1], 49, 'normal attack must wait for final primary-weapon consumption')
            shots.append(True)
        fixture.channel.queue_key.side_effect = queue
        fixture.channel.queued_key_status.side_effect = status
        fixture.aim.side_effect = attack
        def program(runtime):
            actions.prepare_adventure(runtime, backpack=3, boost_keys='3e',
                                      boost_key_interval_ms=200, boost_loop_interval_seconds=20)
            runtime.sleep(30)
            runtime.shutdown()
        fixture.runtime.run(program)
        self.assertEqual(keys, [51, 69, 49])
        self.assertEqual(applied, [51, 69, 49])
        self.assertEqual(fixture.runtime.normal_actions, [])
        self.assertTrue(shots)

    def walking_fixture(self):
        from tests.test_ssjj_route_precision import Movement
        from macroflow.execution import ssjj_navigation as navigation
        class Input(Movement):
            single_frame_turns = continuous_turns = True
            def __init__(self):
                super().__init__()
                self._route_sensitivity = self._route_pitch_sensitivity = .2
                self.turn_cancelled = False
                self.releases = []
            def snapshot_stable(self):
                value = super().snapshot_stable()
                value.map_id = 100001
                return value
            def move(self, **kwargs):
                if self.forward and not kwargs.get('forward', False):
                    self.releases.append(tuple(self.position))
                return super().move(**kwargs)
            def release(self):
                self.move()
            def cancel_turn(self):
                self.release()
        inputs = Input()
        driver = native.NativeBattleDriver(Mock(), {})
        driver.session = SimpleNamespace(map_id=100001, reader=inputs, process_input=inputs,
            player=inputs.snapshot_stable, nearby_frame=Mock(return_value=None), input_guard=Mock(),
            playback_player=None, deadline=float('inf'))
        driver._check = Mock(return_value=False)
        points = [(0, 0, 0), (300, 0, 0), (600, 300, 0), (900, 300, 0)]
        return driver, inputs, points

    def test_real_multi_point_walker_holds_w_across_ordinary_nodes_and_turns(self):
        from macroflow.execution import ssjj_navigation as navigation
        driver, inputs, points = self.walking_fixture()
        with patch.object(navigation.time, 'monotonic', side_effect=lambda: inputs.now):
            driver._walk_navigation_span(points, {}, None, 8000, 'feet', 'dijkstra', required_points=tuple(points))
        self.assertTrue(inputs.releases)
        self.assertTrue(all(abs(point[0] - 900) <= navigation._TARGET_SLOW_WALK_DISTANCE
                            and abs(point[1] - 300) < 40 for point in inputs.releases),
                        inputs.releases)

    def test_enemy_encounter_releases_w_and_resumes_the_same_unfinished_route(self):
        from macroflow.execution import ssjj_navigation as navigation
        driver, inputs, points = self.walking_fixture()
        encountered = []
        def nearby(position, *args):
            if position[0] >= 250 and not encountered:
                encountered.append(position)
                return SimpleNamespace(frame=(), sampled_at=0, tick=inputs.tick)
        driver.session.nearby_frame.side_effect = nearby
        with (patch.object(navigation.time, 'monotonic', side_effect=lambda: inputs.now),
              patch.object(battle, '_aim', return_value={'navigation_handoff': False}) as aim):
            driver._walk_navigation_span(points, {}, 18000, 18000, 'feet', 'dijkstra', required_points=tuple(points))
        aim.assert_called_once()
        self.assertEqual(len([point for point in inputs.releases if point[0] < 780]), 1)
        self.assertLess(abs(inputs.position[0] - 900), 35)
        self.assertFalse(inputs.forward)

    def test_explicit_stop_in_the_real_walker_releases_forward_input(self):
        from macroflow.execution import ssjj_navigation as navigation
        from macroflow.execution.player.control import PlaybackStopped
        driver, inputs, points = self.walking_fixture()
        def checkpoint():
            if inputs.now >= .3:
                raise PlaybackStopped()
        inputs.checkpoint = checkpoint
        with (patch.object(navigation.time, 'monotonic', side_effect=lambda: inputs.now),
              self.assertRaises(PlaybackStopped)):
            driver._walk_navigation_span(points, {}, None, 8000, 'feet', 'dijkstra')
        self.assertFalse(inputs.forward)
        self.assertFalse(driver.in_flight)

    def test_started_room_does_not_echo_expert6_when_observed_team_is_expert5(self):
        bridge = object.__new__(RoomCreationBridge)
        bridge._current_adventure_team = Mock(return_value=SimpleNamespace(
            difficulty_id=1016, multiple_id=101601, camp=1))
        pending = SimpleNamespace(operation='createRpgRoom', requested=(1016, True, 101602, 1),
                                  accepted=False, started_room_id=None, result=None, error=None)
        bridge._observe_adventure_request(pending, 'callBackStartRpgGame',
            {'functionName': 'callBackStartRpgGame', 'parameters': ['1234', 'battle', 3000, 't', 'token']})
        self.assertIsNone(pending.result)
        self.assertIsInstance(pending.error, SendContextChanged)

    def test_expected_room_survives_the_one_room_creation_attempt_and_rebind(self):
        player = Mock(stop_event=Event(), on_restart_workflow_request=None, _workflow_context=False)
        player.stop_event.wait = Mock(return_value=False)
        player._created_challenge_battle = SimpleNamespace(
            map_id=100001, adventure_difficulty=(1016, 101602), process=object(), room_id='fixture')
        room = dict(channel='adventure', mode='1', difficulty=1016, multiple_id=101602, camp=1)
        first, second = Mock(), Mock()
        first.run.side_effect = RuntimeError('need recovery')
        second.run.return_value = {'victory': True}
        with (patch.object(native, 'load_native_program', return_value=({'map_ids': (100001,)}, Mock())),
              patch('macroflow.execution.ssjj_input_hooks.battle_pids', return_value=()),
              patch.object(room_actions, 'run_challenge_action') as create,
              patch('macroflow.execution.adventure_battle_exit.initialized_battle_launch', return_value=True),
              patch.object(native, 'NativeBattleDriver') as driver,
              patch.object(native, 'NativeAutorouteRuntime', side_effect=[first, second])):
            self.assertEqual(native.run_native_autoroute('unused', player, room=room), {'victory': True})
        create.assert_called_once()
        self.assertEqual([call.kwargs.get('room') for call in driver.call_args_list], [room, room])

    def test_owned_room_reuse_requires_actual_expert6_and_initialized_same_room(self):
        room = dict(channel='adventure', mode='1', difficulty=1016, multiple_id=101602)
        process = object()
        player = SimpleNamespace(_created_challenge_battle=None)
        with patch.object(room_actions, 'challenge_process', return_value=process) as verify:
            with self.assertRaisesRegex(RuntimeError, '缺少已确认'):
                room_actions.native_adventure_process(player, room)
            for map_id, pair in ((100002, (1016, 101602)), (100001, (1016, 101601))):
                player._created_challenge_battle = SimpleNamespace(map_id=map_id, adventure_difficulty=pair)
                with self.assertRaisesRegex(RuntimeError, '未复用'):
                    room_actions.native_adventure_process(player, room)
            verify.assert_not_called()
            player._created_challenge_battle = SimpleNamespace(map_id=100001, adventure_difficulty=(1016, 101602))
            self.assertIs(room_actions.native_adventure_process(player, room), process)
        verify.assert_called_once_with(player)

    def test_expert6_request_uses_multiple_team_and_actual_team_start_receipt(self):
        from tests import test_ssjj_room_create as fixtures
        from macroflow.execution.adventure_protocol import FrameStream, arguments
        fixture = fixtures.RoomCreationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        bridge = fixture.bridge
        bridge.normal_socket, bridge.rpg_socket, bridge.rpg_authenticated = None, 'rpg', True
        fixture.observe('master', 'callbackGetClientRpgUserInfo', [{'rpgBean': {'uid': 501}}])
        fixture.observe('rpg', 'callbackEnterRpgServerSuccess', [False])
        sent = []
        def post(target, packet, stopped, *, operation, before_post):
            with bridge.lock:
                self.assertTrue(before_post())
            message, = FrameStream().feed(packet)
            sent.append((operation, arguments(message)))
            if operation == 'createMultipleRpgTeam':
                fixture.observe('rpg', 'callbackCreateRpgTeam', [1, {'teamId': 777,
                    'rpgGameDifficultyId': 1016, 'multipleId': 101602, 'teamStatus': 0,
                    'owner': {'uid': 501, 'gCid': 3001, 'camp': 1}}])
            else:
                fixture.observe('rpg', 'callBackStartRpgGame', ['1234', 'battle', 3000, 't', 'token'])
        bridge._send_packet.side_effect = post
        receipt = bridge.create_adventure_room(1016, 'fixture', fixture.stop, multiple_id=101602, camp=1)
        self.assertEqual(sent[0], ('createMultipleRpgTeam', [1016, 101602]))
        self.assertEqual(sent[1][0], 'createRpgRoom')
        self.assertEqual((receipt.difficulty_id, receipt.multiple_id, receipt.camp), (1016, 101602, 1))

    def test_real_node_plan_and_arrival_preserve_gate_and_terminal_across_one_route(self):
        self.authored_route(terminal=True)

    def test_navigation_without_terminal_selection_remains_valid(self):
        self.authored_route(terminal=False)

    def test_duplicate_node_coordinates_are_not_mistaken_for_confirmed_arrival(self):
        self.authored_route(terminal=False, duplicate=True)

    def test_final_node_on_another_floor_is_not_confirmed_or_finished(self):
        self.authored_route(terminal=False, wrong_height=True)

    def authored_route(self, *, terminal, duplicate=False, wrong_height=False):
        from macroflow.execution.ssjj_node_route import NodeRoute
        from macroflow.execution.ssjj_navigation_planner import _HANDPICKED_ROUTE
        nodes = [[0, 0, 0], [200, 0, 0], [400, 0, 0], [600, 0, 0], [800, 0, 0]]
        if duplicate:
            nodes[3] = list(nodes[1])
        flags = [0, 0, 6, 0, 5 if terminal else 0]
        roles = ['walk', 'walk', 'gate', 'walk', 'finish' if terminal else 'walk']
        action = dict(type='ssjj_mojin_navigate', map_id=100001, target=[], node_target=None,
                      network_nodes=nodes, route_slot=2, network_edges=[dict(a=i, b=i + 1, dir=1,
                          cost=200, act=flags[i] | flags[i + 1], source_point_flags=flags[i:i + 2],
                          source_point_roles=roles[i:i + 2]) for i in range(4)])
        current = [tuple(nodes[0])]
        driver = native.NativeBattleDriver(Mock(), {})
        driver.session = SimpleNamespace(map_id=100001,
            player=lambda: SimpleNamespace(position=current[0], on_ground=True))
        driver.runtime = SimpleNamespace(generation=1, result={})
        driver._check, driver._combat, driver._arm_gate = Mock(return_value=False), Mock(), Mock()
        driver.battle = Mock()
        planned, confirmed, spans, planning_states = [], [], [], []
        def plan(start, goal, *args, **kwargs):
            self.assertEqual(current[0], tuple(nodes[0]), 'planning must not invent actual arrival')
            planned.append(goal)
            planner = _HANDPICKED_ROUTE.get()
            result = planner(100001, start, goal, Mock(side_effect=AssertionError('unproved mesh query')))
            planning_states.append((planner.__self__.sequence_entry, planner.__self__.confirmed_entry))
            return result
        driver.battle._plan_bound_leg.side_effect = plan
        original = NodeRoute.confirm_arrival
        def confirm(route, goal, position):
            original(route, goal, position)
            confirmed.append(goal)
        def span(points, *args, on_progress=None, **kwargs):
            spans.append(tuple(points))
            for i, point in enumerate(points):
                current[0] = (point[0], point[1], 60) if wrong_height and point == tuple(nodes[-1]) else point
                on_progress(SimpleNamespace(position=current[0], on_ground=True), i)
        driver._walk_navigation_span = span
        def gate(point, following, runtime):
            self.assertEqual(current[0], point.position)
            self.assertEqual(point.position, tuple(nodes[2]))
            self.assertEqual(following.position, tuple(nodes[3]))
        driver.gate = Mock(side_effect=gate)
        driver.observe = Mock(return_value=SimpleNamespace(victory=True))
        with (patch.object(NodeRoute, 'confirm_arrival', confirm),
              patch.object(battle, '_aim', side_effect=battle.ChallengeBattleSettled('same-room settled')) as aim):
            if duplicate or wrong_height:
                with self.assertRaisesRegex(ValueError, '不同的节点坐标' if duplicate else '同层节点'):
                    driver.navigate(action)
                aim.assert_not_called()
                self.assertEqual(len(confirmed), 0 if duplicate else 4)
                return
            result = driver.navigate(action)
        self.assertTrue(result['arrived'])
        self.assertEqual(planned, list(map(tuple, nodes)))
        self.assertEqual(confirmed, list(map(tuple, nodes)))
        self.assertEqual(planning_states, [(0, None)] * len(nodes))
        self.assertEqual(len(spans), 2, 'only the authored gate splits the continuous walk')
        driver.gate.assert_called_once()
        self.assertEqual(aim.call_count, 1 if terminal else 0)
        self.assertEqual(driver.runtime.result.get('settled', False), terminal)
