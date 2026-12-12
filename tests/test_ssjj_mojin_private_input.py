"""Private Mojin input wiring, with every OS input path forbidden."""
from contextlib import ExitStack
from dataclasses import replace
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from macroflow.execution.background_policy import NoFocusError
from macroflow.execution.player.control import PlaybackStopped
from macroflow.input import wininput
from tools import ssjj_mojin_actions as actions
from tools import ssjj_mojin_attack as attack
from tools import ssjj_mojin_dodge as dodge
from tools import ssjj_mojin_growth as growth
from tests.test_ssjj_mojin_actions import SESSION, SnapshotChanged, actor, frame


class PrivateMojinInputTests(TestCase):
    def setUp(self):
        self.player = actor()
        self.player.wait_while_paused = Mock()
        for method in ('_poll_guards', '_settle_after_guard', '_between_actions'):
            setattr(self.player, method, Mock(side_effect=AssertionError(method)))
        self.route = Mock(forward=True, backward=False)
        self.workspace = Mock()
        self.workspace.verify.return_value = True
        forbidden = Mock(side_effect=AssertionError('OS desktop access'))
        self.reader = SimpleNamespace(pid=321, _mojin_input=self.route, _mojin_workspace=self.workspace,
                                      is_foreground=forbidden, require_foreground=forbidden, activate=forbidden)
        for module, names in ((attack, ('send_button', 'send_move_relative')),
                              (growth, ('send_key',)), (dodge, ('send_key',)),
                              (wininput, ('send_key', 'send_button', 'send_move_relative', '_send_input_direct'))):
            for name in names:
                self.enterContext(patch.object(module, name, side_effect=AssertionError(name)))
        for name in ('SendInput', 'mouse_event', 'keybd_event', 'SetCursorPos', 'SetForegroundWindow',
                     'SetFocus', 'BringWindowToTop', 'BlockInput', 'SwitchDesktop'):
            self.enterContext(patch.object(wininput.user32, name, side_effect=AssertionError(name)))
        self.enterContext(patch.object(attack, 'desktop_key_down', return_value=False))
        self.enterContext(patch.object(actions, 'desktop_key_down', return_value=False))
        self.enterContext(patch.object(attack, 'input_dispatcher', return_value=None))
        self.enterContext(patch.object(actions, 'input_dispatcher', return_value=None))

    def test_bind_keeps_one_backend_until_scope_closes(self):
        with (patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=self.workspace) as probe,
              patch('macroflow.execution.ssjj_rift_input.open_workspace_input', return_value=self.route) as open_input):
            with ExitStack() as resources:
                attack._bind_workspace(resources, self.player, self.reader)
                attack._require_input(self.reader)
                self.assertTrue(attack._input_ready(self.reader))
                self.route.close.assert_not_called()
            probe.assert_called_once_with(321)
            open_input.assert_called_once_with(self.player, self.reader, attack.MAP_ID,
                                               process=self.workspace.process, background_check=self.workspace.verify)
        self.route.close.assert_called_once_with()

    def test_bind_failure_never_falls_back(self):
        with (ExitStack() as resources,
              patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=self.workspace),
              patch('macroflow.execution.ssjj_rift_input.open_workspace_input', side_effect=RuntimeError('hook failed'))):
            with self.assertRaisesRegex(RuntimeError, 'hook failed'):
                attack._bind_workspace(resources, self.player, self.reader)
        self.assertIs(self.reader._mojin_workspace, self.workspace)
        self.assertIsNone(self.reader._mojin_input)

    def test_route_movement_brake_and_cleanup_do_not_touch_player_held(self):
        context = attack._PlatformRouteContext(self.player, self.reader, Mock(), Mock())
        self.assertTrue(context.forward)
        context.checkpoint()
        context.move(forward=True, slow_walk=True, dx=12, dy=-3)
        context.brake()
        context.release()
        context.close()
        self.route.move.assert_called_once_with(forward=True, slow_walk=True, dx=12, dy=-3)
        self.route.brake.assert_called_once_with()
        self.assertEqual(self.player._held_keys, set())
        self.assertEqual(self.player._held_buttons, set())
        self.route.close.assert_not_called()

    def test_checkpoint_pause_stop_and_identity_loss_release(self):
        self.player.paused = True
        release = Mock()
        self.assertTrue(attack._player_checkpoint(self.player, reader=self.reader, release=release))
        release.assert_called_once_with()
        self.route.release.assert_called_once_with()
        self.player.paused = False
        self.player.stop_event.set()
        with self.assertRaises(PlaybackStopped):
            attack._player_checkpoint(self.player, reader=self.reader)
        self.player.stop_event.clear()
        self.workspace.verify.return_value = False
        with self.assertRaisesRegex(RuntimeError, '归属'):
            attack._player_checkpoint(self.player, reader=self.reader)
        self.assertEqual(self.route.release.call_count, 3)
        self.assertIs(attack._input_route(self.reader), self.route)

    def test_turn_and_fire_refresh_short_process_lease(self):
        attack._turn_to_feet(frame(1), (1.2, -2.4), self.route)
        self.route.turn.assert_called_once_with(-10, 20)
        lease = attack._LeftButtonLease(lambda: True, Mock(side_effect=AssertionError('physical mouse')), self.route)
        try:
            lease.hold()
            lease.hold()
            self.assertEqual(self.route.combat.call_args_list,
                             [call(fire=True, skill=False, lease_ms=150)] * 2)
            lease.expiry = monotonic() - 1
            deadline = monotonic() + 1
            while lease.held and monotonic() < deadline:
                sleep(.01)
            self.assertFalse(lease.held)
        finally:
            lease.close()
        self.route.release_combat.assert_called_once_with()

    def test_fire_identity_loss_watchdog_releases_process_only(self):
        lease = attack._LeftButtonLease(lambda: attack._input_ready(self.reader), lambda: False, self.route)
        try:
            lease.hold()
            self.workspace.verify.return_value = False
            deadline = monotonic() + 1
            while lease.held and monotonic() < deadline:
                sleep(.01)
            self.assertFalse(lease.held)
            with self.assertRaises(RuntimeError):
                lease.hold()
        finally:
            lease.close()
        self.route.release_combat.assert_called_once_with()

    def test_expired_fire_renewal_requires_a_new_confirmed_aim(self):
        lease = attack._LeftButtonLease(lambda: True, lambda: False, self.route)
        try:
            lease.hold()
            lease.expiry = monotonic() - 1
            lease.hold(renew_only=True)
            self.assertFalse(lease.held)
            self.route.combat.assert_called_once_with(fire=True, skill=False, lease_ms=150)
        finally:
            lease.close()
        self.route.release_combat.assert_called_once_with()

    def test_growth_uses_same_backend_for_p_one_two_and_cleanup(self):
        for levels, wanted in (((6, 0), 49), ((9, 0), 50)):
            with self.subTest(wanted=wanted):
                self.route.key.reset_mock()
                initial = growth.GrowthState(7, False, True, 5800, levels, (9, 3), (3000, 2000))
                opened = replace(initial, panel_id=8, visible=True, user_closed=False)
                upgraded_levels = list(levels)
                upgraded_levels[wanted - 49] += 1
                upgraded = replace(opened, levels=tuple(upgraded_levels))
                result = growth.try_upgrade(Mock(side_effect=(initial, opened, upgraded, upgraded)),
                                            lambda _: True, Mock(), **attack._key_options(self.reader))
                self.assertEqual(result, (wanted - 48, upgraded_levels[wanted - 49]))
                self.assertEqual(self.route.key.call_args_list,
                                 [call(80, True), call(80, False), call(wanted, True), call(wanted, False),
                                  call(80, True), call(80, False)])

    def test_dodge_releases_process_keys_on_interruption(self):
        with self.assertRaises(InterruptedError):
            dodge.pulse((87, 65), lambda: True, Mock(side_effect=InterruptedError), key_input=self.route.key)
        self.assertEqual(self.route.key.call_args_list,
                         [call(87, True), call(65, True), call(65, False), call(87, False)])

    def test_evade_forwards_same_backend(self):
        current = frame(1)
        planner = Mock()
        planner.choose.return_value = SimpleNamespace(keys=(83,))
        with (patch.object(attack, 'still_on_escape', return_value=True),
              patch.object(attack, 'pulse') as pulse):
            attack._try_evade(lambda: current, current, planner, monotonic(), lambda: True,
                              SnapshotChanged, self.route)
        self.assertEqual(pulse.call_args.kwargs, {'key_input': self.route.key})

    def test_independent_aim_fires_then_stop_cleans_process(self):
        enemy = SimpleNamespace(identity=1, boss=False, feet=(100, 0, 0))
        self.route.combat.side_effect = lambda **_: self.player.stop_event.set()
        with patch.object(attack, 'read_frame', side_effect=[frame(1, enemies=(enemy,)), frame(2, enemies=(enemy,))]):
            actions._aim_loop(self.player, self.reader, Mock(), SESSION, None, SnapshotChanged, Event())
        self.route.combat.assert_called_once_with(fire=True, skill=False, lease_ms=150)
        self.route.release_combat.assert_called_once_with()

    def test_goal_combat_uses_private_checkpoint_and_lease(self):
        enemy = SimpleNamespace(identity=1, boss=False, feet=(100, 0, 0))
        self.route.combat.side_effect = lambda **_: self.player.stop_event.set()
        with patch.object(attack, 'read_frame', side_effect=[frame(1, enemies=(enemy,)), frame(2, enemies=(enemy,))]):
            with self.assertRaises(PlaybackStopped):
                attack.run_attack(self.reader, Mock(), SESSION, 5, SnapshotChanged, player=self.player)
        self.route.combat.assert_called_once_with(fire=True, skill=False, lease_ms=150)
        self.route.release_combat.assert_called_once_with()

    def test_tracking_sends_at_most_one_combat_renewal_per_fresh_frame(self):
        aligned = SimpleNamespace(identity=1, boss=False, feet=(100, 0, 0))
        moved = SimpleNamespace(identity=1, boss=False, feet=(0, 100, 0))
        samples = [frame(1, enemies=(aligned,)), frame(2, enemies=(aligned,)),
                   frame(3, enemies=(aligned,)), frame(4, enemies=(moved,)),
                   frame(5, enemies=(moved,), angles=(30, 0)), frame(6, playing=False)]
        observed_ticks = []
        current_tick = [None]
        clock = [0.0]

        def read(*_):
            sample = samples.pop(0)
            current_tick[0] = sample.tick
            return sample

        def advance(seconds):
            clock[0] += seconds

        self.route.combat.side_effect = lambda **_: observed_ticks.append(current_tick[0]) or True
        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(attack, 'sleep', side_effect=advance)):
            attack.run_attack(self.reader, Mock(), SESSION, 5, SnapshotChanged)
        self.assertEqual(observed_ticks, [1, 2, 3, 4, 5])

    def test_public_navigation_uses_private_route_for_both_algorithms(self):
        from macroflow.execution import ssjj_navigation
        from tests.test_ssjj_mojin_actions import ORIGIN, EDGE
        for algorithm in ('dijkstra', 'astar'):
            with self.subTest(algorithm=algorithm):
                self.route.reset_mock()
                planner = Mock(geometry='geometry')
                planner.worker.request.return_value = {'target': list(EDGE), 'points': [ORIGIN, tuple((a+b)/2 for a,b in zip(ORIGIN, EDGE)), EDGE]}
                context = Mock()
                context.__enter__ = Mock(return_value=self.reader)
                context.__exit__ = Mock(return_value=False)
                plugin = SimpleNamespace(SSJJReader=Mock(return_value=context), __name__='memory',
                                         SnapshotChanged=SnapshotChanged)

                def follow(route_context, route, **options):
                    route_context.checkpoint()
                    route_context.move(forward=True, slow_walk=True)
                    route_context.move()
                    self.assertIs(route_context._process_route, self.route)
                    return SimpleNamespace(client_time=40)

                with (patch.object(actions, 'import_plugin', return_value=plugin),
                      patch.object(actions, 'import_module', return_value=Mock()),
                      patch.object(actions, 'battle_route_identity', return_value=None),
                      patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=self.workspace),
                      patch('macroflow.execution.ssjj_rift_input.open_workspace_input', return_value=self.route),
                      patch.object(attack, 'verify_input_files'),
                      patch.object(attack.DodgePlanner, 'open', return_value=planner),
                      patch.object(attack, 'plan_graph_path', return_value=[ORIGIN, tuple((a+b)/2 for a,b in zip(ORIGIN, EDGE)), EDGE]),
                      patch.object(attack, 'read_frame', side_effect=[frame(10), frame(20), frame(30), frame(40),
                                                                    frame(50, position=EDGE)]),
                      patch.object(ssjj_navigation, 'follow_route', side_effect=follow)):
                    actions.execute_mojin_action(self.player, {
                        'type': 'ssjj_mojin_navigate', 'map_id': attack.MAP_ID, 'target': list(EDGE),
                        'attack_at_goal': False, 'algorithm': algorithm,
                    })
                self.route.move.assert_has_calls([call(forward=True, slow_walk=True), call()])
                self.route.close.assert_called_once_with()
                self.assertEqual(self.player._held_keys, set())

    def test_public_aim_worker_stop_closes_the_same_backend(self):
        shot = Event()
        self.route.combat.side_effect = lambda **_: shot.set()
        enemy = SimpleNamespace(identity=1, boss=False, feet=(100, 0, 0))
        context = Mock()
        context.__enter__ = Mock(return_value=self.reader)
        context.__exit__ = Mock(return_value=False)
        plugin = SimpleNamespace(SSJJReader=Mock(return_value=context), __name__='memory',
                                 SnapshotChanged=SnapshotChanged)
        ticks = iter(range(1, 10000))
        def read(*args, **kwargs):
            return frame(next(ticks), enemies=(enemy,))
        with (patch.object(actions, 'import_plugin', return_value=plugin),
              patch.object(actions, 'import_module', return_value=Mock()),
              patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=self.workspace),
              patch('macroflow.execution.ssjj_rift_input.open_workspace_input', return_value=self.route),
              patch.object(attack, 'verify_input_files'),
              patch.object(attack.DodgePlanner, 'open', return_value=None),
              patch.object(attack, 'read_frame', side_effect=read)):
            try:
                actions.execute_mojin_action(self.player, {'type': 'ssjj_mojin_aim_start'})
                self.assertTrue(shot.wait(1))
            finally:
                actions.execute_mojin_action(self.player, {'type': 'ssjj_mojin_aim_stop'})
        self.assertFalse(actions.mojin_aim_active(self.player))
        self.route.release_combat.assert_called_once_with()
        self.route.close.assert_called_once_with()
        self.assertEqual(self.player._held_keys, set())

    def test_no_focus_battle_uses_the_desktop_route_instead_of_os_input(self):
        player = actor()
        player._background_no_focus = True
        reader = SimpleNamespace(pid=321, _mojin_workspace=None, _mojin_input=None,
                                 is_foreground=Mock(side_effect=AssertionError('foreground')),
                                 require_foreground=Mock(side_effect=AssertionError('foreground')))
        with (ExitStack() as resources,
              patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=None),
              patch('macroflow.execution.ssjj_rift_input.open_desktop_input', return_value=self.route) as open_desktop):
            attack._bind_workspace(resources, player, reader)
            self.assertIs(attack._input_route(reader), self.route)
            self.assertTrue(attack._input_ready(reader))
            attack._require_input(reader)
        open_desktop.assert_called_once_with(player, reader, attack.MAP_ID)
        self.route.close.assert_called_once_with()
        self.route.require_foreground.assert_called_once_with()

    def test_no_focus_off_keeps_the_foreground_path(self):
        player = actor()
        reader = SimpleNamespace(pid=321, _mojin_workspace=None, _mojin_input=None,
                                 is_foreground=Mock(return_value=True), require_foreground=Mock())
        with (ExitStack() as resources,
              patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=None),
              patch('macroflow.execution.ssjj_rift_input.open_desktop_input') as open_desktop):
            attack._bind_workspace(resources, player, reader)
            self.assertIsNone(attack._input_route(reader))
            self.assertTrue(attack._input_ready(reader))
            attack._require_input(reader)
        open_desktop.assert_not_called()
        reader.require_foreground.assert_called_once_with(activate=False)

    def test_desktop_open_failure_is_terminal_without_a_route(self):
        player = actor()
        player._background_no_focus = True
        reader = SimpleNamespace(pid=321, _mojin_workspace=None, _mojin_input=None)
        with (ExitStack() as resources,
              patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=None),
              patch('macroflow.execution.ssjj_rift_input.open_desktop_input',
                    side_effect=RuntimeError('no battle'))):
            with self.assertRaisesRegex(NoFocusError, '后台绑定失败：no battle'):
                attack._bind_workspace(resources, player, reader)
        self.assertIsNone(reader._mojin_input)

    def test_desktop_route_loss_blocks_input(self):
        process = Mock()
        process.is_running.return_value = False
        reader = SimpleNamespace(pid=321, _mojin_workspace=None,
                                 _mojin_input=SimpleNamespace(process=process))
        self.assertFalse(attack._input_ready(reader))
