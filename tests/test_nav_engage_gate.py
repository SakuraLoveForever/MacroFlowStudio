"""Door checkpoints share navigation's range and yield to newly spawned targets."""
from itertools import count
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, MagicMock, patch

from macroflow.execution import zeustool_native_runner as runner
from macroflow.execution import ssjj_challenge_progress as progress
from macroflow.execution.ssjj_red_door import RedDoorRecognizer, RedDoorConfig, SceneDoorSnapshot
from tests import test_native_gate_wait_combat as gate_tests


class NavigationEncounterGateTests(TestCase):
    def test_actor_radius_filters_far_dead_and_includes_boss_for_all_aim_points(self):
        driver = gate_tests.NativeGateWaitingTests().driver(0)
        enemies = [NS(boss=False, feet=(20, 0, 0)), NS(boss=True, feet=(40, 0, 0)),
                   NS(boss=False, feet=(5, 0, 0), dead=True), NS(boss=False, feet=(500, 0, 0))]
        driver.session.aim_frame.side_effect = None
        driver.session.aim_frame.return_value = (1, (999, 0, 0), (0, 0), (1, 1), enemies, (0, 0, 0))
        for point in ('head', 'body', 'feet'):
            result = driver._read_gate_enemies(100, point)
            self.assertEqual((result.mobs, result.bosses), (1, 1))
            driver.session.aim_frame.assert_called_with(point, include_actor_position=True)
        self.assertEqual(driver._read_gate_enemies(0, 'feet').mobs, 0)
        driver.session.pve.read_enemy_counts.assert_not_called()

    def test_door_attack_yields_on_spawn_and_resumes_after_nearby_boss_clears(self):
        driver = gate_tests.NativeGateWaitingTests().driver(0)
        current = [progress.ChallengeMessage(200, 301, 47, 1)]
        stages = []
        def frame(enemies):
            driver.session.aim_frame.side_effect = None
            driver.session.aim_frame.return_value = (1, (0, 0, 0), (0, 0), (1, 1), enemies, (0, 0, 0))
        def aim(session, **options):
            if 'fixed_target' in options:
                stages.append('door')
                if len(stages) == 1:
                    frame([NS(boss=True, feet=(20, 0, 0))])
                    self.assertTrue(options['checkpoint']())
                else:
                    current[0] = progress.ChallengeMessage(200, 302, 48, 1)
                    self.assertTrue(options['checkpoint']())
            else:
                stages.append('boss')
                self.assertEqual(options['target_point'], 'head')
                self.assertEqual(options['engage_distance'], 100)
                self.assertFalse(options['checkpoint'](), 'active door must not preempt a live nearby boss')
                frame([NS(boss=False, feet=(500, 0, 0))])
                self.assertTrue(options['checkpoint'](), 'far enemies must not block the door')
        with (patch.object(progress, 'read_challenge_message', side_effect=lambda r: (100001, current[0])),
              patch.object(runner, 'monotonic', side_effect=count(0, 1)),
              patch('tools.ssjj_challenge_battle._aim', side_effect=aim)):
            driver.gate(runner.NativePoint((0, 0, 0), 6), runner.NativePoint((0, 1000, 0)),
                        driver.runtime, engage_distance=100, target_point='head')
        self.assertEqual(stages, ['door', 'boss', 'door'])

    def test_unavailable_scene_probe_is_not_a_disappeared_damaged_door(self):
        p = NS(begin_door=lambda **kw: 0, sample=lambda room: NS(
            door_state='active', sequence=1, message_identity=None, wave=None))
        probe = Mock(side_effect=RuntimeError('unavailable'))
        recognizer = RedDoorRecognizer(p, read_doors=probe)
        recognizer._last_door_entity_id = 42
        recognizer._saw_damage = True
        recognizer._armed_barrier = 0
        cfg = RedDoorConfig(id='d', position=(0, 0, 0))
        self.assertEqual(recognizer.observe((1,), config=cfg).state, 'active')
        probe.side_effect = None
        probe.return_value = (47, ())
        self.assertEqual(recognizer.observe((1,), config=cfg).state, 'broken')

    def test_new_door_entity_does_not_inherit_previous_damage(self):
        p = NS(begin_door=lambda **kw: 0, sample=lambda room: NS(
            door_state='active', sequence=1, message_identity=None, wave=None))
        probe = Mock(return_value=(47, (SceneDoorSnapshot(2, 'door', (0, 0, 0), 100, 100),)))
        recognizer = RedDoorRecognizer(p, read_doors=probe)
        recognizer._armed_barrier = 0
        recognizer._last_door_entity_id, recognizer._saw_damage = 1, True
        cfg = RedDoorConfig(id='d', position=(0, 0, 0))
        self.assertEqual(recognizer.observe((1,), config=cfg).state, 'active')
        self.assertEqual(recognizer._last_door_entity_id, 1)
        recognizer.arm()
        self.assertEqual(recognizer.observe((1,), config=cfg).state, 'active')
        self.assertEqual(recognizer._last_door_entity_id, 2)
        probe.return_value = (47, ())
        self.assertEqual(recognizer.observe((1,), config=cfg).state, 'active')

    def test_bound_door_wins_over_nearer_dead_or_hidden_entities_in_any_order(self):
        p = NS(begin_door=lambda **kw: 0, sample=lambda room: NS(
            door_state='active', sequence=1, message_identity=None, wave=None))
        bound = SceneDoorSnapshot(42, 'bound', (30, 0, 0), 50, 100)
        cfg = RedDoorConfig(id='d', position=(0, 0, 0))
        for hidden in (False, True):
            unrelated = SceneDoorSnapshot(99, 'other', (0, 0, 0), 0 if not hidden else 100, 100, hidden)
            for reverse in (False, True):
                with self.subTest(hidden=hidden, reverse=reverse):
                    probe = Mock(return_value=(47, (bound,)))
                    recognizer = RedDoorRecognizer(p, read_doors=probe)
                    self.assertEqual(recognizer.observe((1,), config=cfg).state, 'attacking')
                    probe.return_value = (47, (unrelated, bound) if reverse else (bound, unrelated))
                    obs = recognizer.observe((1,), config=cfg)
                    self.assertEqual((obs.state, obs.hp_ratio), ('attacking', .5))
                    self.assertEqual(recognizer._last_door_entity_id, 42)
                    self.assertNotEqual(recognizer.decide_action(cfg, obs), 'pass')
                    probe.return_value = (47, (unrelated,))
                    obs = recognizer.observe((1,), config=cfg)
                    self.assertEqual(obs.state, 'active')
                    self.assertNotEqual(recognizer.decide_action(cfg, obs), 'pass')
                    self.assertEqual(recognizer._last_door_entity_id, 42)
                    probe.return_value = None
                    self.assertEqual(recognizer.observe((1,), config=cfg).state, 'active')
                    probe.return_value = (47, (SceneDoorSnapshot(42, 'bound', (30, 0, 0), 0, 100), unrelated))
                    self.assertEqual(recognizer.observe((1,), config=cfg).state, 'broken')

    def test_rearming_discards_old_entity_and_damage_before_binding_next_door(self):
        p = NS(begin_door=lambda **kw: 0, sample=lambda room: NS(
            door_state='active', sequence=1, message_identity=None, wave=None))
        probe = Mock(return_value=(47, (SceneDoorSnapshot(42, 'first', (30, 0, 0), 50, 100),)))
        recognizer = RedDoorRecognizer(p, read_doors=probe)
        cfg = RedDoorConfig(id='d', position=(0, 0, 0))
        self.assertEqual(recognizer.observe((1,), config=cfg).state, 'attacking')
        recognizer.arm()
        self.assertIsNone(recognizer._last_door_entity_id)
        self.assertFalse(recognizer._saw_damage)
        probe.return_value = (47, (SceneDoorSnapshot(99, 'second', (0, 0, 0), 100, 100),))
        self.assertEqual(recognizer.observe((1,), config=cfg).state, 'active')
        self.assertEqual(recognizer._last_door_entity_id, 99)
        probe.return_value = (47, ())
        self.assertEqual(recognizer.observe((1,), config=cfg).state, 'active')

    def test_initial_probe_ignores_closer_dead_remnants_and_binds_live_door(self):
        p = NS(begin_door=lambda **kw: 0, sample=lambda room: NS(
            door_state='active', sequence=1, message_identity=None, wave=None))
        live = SceneDoorSnapshot(42, 'live', (30, 0, 0), 100, 100)
        cfg = RedDoorConfig(id='d', position=(0, 0, 0))
        for remnant in (SceneDoorSnapshot(99, 'old', (0, 0, 0), 0, 100),
                        SceneDoorSnapshot(99, 'old', (0, 0, 0), 100, 100, True)):
            for doors in ((live, remnant), (remnant, live), (remnant,)):
                probe = Mock(return_value=(47, doors))
                recognizer = RedDoorRecognizer(p, read_doors=probe)
                obs = recognizer.observe((1,), config=cfg)
                self.assertEqual(obs.state, 'active')
                self.assertNotEqual(recognizer.decide_action(cfg, obs), 'pass')
                self.assertEqual(recognizer._last_door_entity_id, 42 if live in doors else None)

    def test_one_shot_scene_break_survives_clear_mobs_then_missing_entity_and_new_wave(self):
        for hidden in (False, True):
            with self.subTest(hidden=hidden):
                obs = NS(door_state='active', sequence=1, message_identity=None, wave=1)
                p = NS(begin_door=lambda **kw: 0, sample=Mock(side_effect=lambda room: obs))
                probe = Mock(return_value=(47, (SceneDoorSnapshot(42, 'door', (0, 0, 0), 100, 100),)))
                recognizer = RedDoorRecognizer(p, read_doors=probe)
                cfg = RedDoorConfig(id='d', position=(0, 0, 0))
                self.assertEqual(recognizer.observe((1,), config=cfg).state, 'active')
                probe.return_value = (47, (SceneDoorSnapshot(42, 'door', (0, 0, 0), 0 if not hidden else 100, 100, hidden),))
                broken_with_mob = recognizer.observe((1,), config=cfg, mobs=1)
                self.assertEqual(broken_with_mob.state, 'broken')
                self.assertEqual(recognizer.decide_action(cfg, broken_with_mob), 'clear_mobs')
                obs.wave = 2
                for result in ((47, ()), None,
                               (47, (SceneDoorSnapshot(42, 'residual', (0, 0, 0), 50, 100),))):
                    probe.return_value = result
                    cleared = recognizer.observe((1,), config=cfg)
                    self.assertEqual((cleared.state, recognizer.decide_action(cfg, cleared)), ('broken', 'pass'))
                    bosses = recognizer.observe((1,), config=cfg, bosses=1)
                    self.assertEqual((bosses.state, recognizer.decide_action(cfg, bosses)), ('broken', 'clear_mobs'))
                recognizer.arm()
                probe.return_value = (47, (SceneDoorSnapshot(99, 'next', (0, 0, 0), 100, 100),))
                next_door = recognizer.observe((1,), config=cfg)
                self.assertEqual((next_door.state, recognizer.decide_action(cfg, next_door)), ('active', 'attack_door'))

    def test_paired_message_break_wins_over_residual_half_hp_and_checks_room_after_latch(self):
        room = (47, 1)
        p = progress.ChallengeProgress(Mock(), 47, room)
        current = [progress.ChallengeMessage(200, 1, progress.DOOR_ACTIVE, 1)]
        probe = Mock(return_value=(47, (SceneDoorSnapshot(42, 'door', (0, 0, 0), 50, 100),)))
        recognizer = RedDoorRecognizer(p, read_doors=probe)
        cfg = RedDoorConfig(id='d', position=(0, 0, 0))
        with patch.object(progress, 'read_challenge_message', side_effect=lambda r: (47, current[0])):
            recognizer.arm()
            current[0] = progress.ChallengeMessage(200, 2, progress.DOOR_BREAK, 1)
            broken = recognizer.observe(room, config=cfg, mobs=1)
            self.assertEqual((broken.state, recognizer.decide_action(cfg, broken)), ('broken', 'clear_mobs'))
            current[0] = progress.ChallengeMessage(200, 3, progress.ENEMY_WAVE, 2)
            cleared = recognizer.observe(room, config=cfg)
            self.assertEqual((cleared.state, recognizer.decide_action(cfg, cleared)), ('broken', 'pass'))
            current[0] = progress.ChallengeMessage(200, 4, progress.DOOR_ACTIVE, 2)
            self.assertEqual(recognizer.observe(room, config=cfg).state, 'broken')
            with self.assertRaisesRegex(RuntimeError, '对局已变化'):
                recognizer.observe((47, 2), config=cfg)

    def test_damaged_door_disappearance_is_latched_and_skip_does_not_confirm_new_arm(self):
        p = NS(begin_door=lambda **kw: 0, sample=lambda room: NS(
            door_state='active', sequence=1, message_identity=None, wave=None))
        probe = Mock(return_value=(47, (SceneDoorSnapshot(42, 'door', (0, 0, 0), 50, 100),)))
        recognizer = RedDoorRecognizer(p, read_doors=probe)
        cfg = RedDoorConfig(id='d', position=(0, 0, 0))
        recognizer.observe((1,), config=cfg)
        probe.return_value = (47, ())
        self.assertEqual(recognizer.observe((1,), config=cfg, mobs=1).state, 'broken')
        probe.side_effect = RuntimeError('unreadable')
        cleared = recognizer.observe((1,), config=cfg)
        self.assertEqual(recognizer.decide_action(cfg, cleared), 'pass')
        recognizer.arm()
        skip = RedDoorConfig(id='s', position=(0, 0, 0), mode='skip')
        self.assertEqual(recognizer.observe((1,), config=skip).state, 'skipped')
        self.assertFalse(recognizer._confirmed_broken)
        recognizer.arm()
        probe.side_effect = None
        probe.return_value = (47, ())
        self.assertEqual(recognizer.observe((1,), config=cfg).state, 'active')

    def test_walk_gate_spawn_clear_break_then_only_walk_following_span(self):
        from macroflow.execution.ssjj_navigation_planner import GraphPath
        driver = gate_tests.NativeGateWaitingTests().driver(0)
        current = [progress.ChallengeMessage(200, 301, 47, 1)]
        enemies = [NS(boss=False, feet=(20, 0, 0))]
        driver.session.aim_frame.side_effect = lambda *a, **kw: (1, (0, 0, 0), (0, 0), (1, 1), list(enemies), (0, 0, 0))
        events = []
        path = GraphPath([(-100, 0, 0), (0, 0, 0), (100, 0, 0)])
        path.gate_segments = ((1, 2),)
        def walk(points, *args, **kwargs):
            events.append(('walk', tuple(points)))
        def aim(session, **options):
            if 'fixed_target' in options:
                events.append(('door',))
                if events.count(('door',)) == 1:
                    enemies.append(NS(boss=True, feet=(30, 0, 0)))
                else:
                    current[0] = progress.ChallengeMessage(200, 302, 48, 1)
            else:
                events.append(('clear',))
                self.assertEqual(options['target_point'], 'body')
                self.assertFalse(options['checkpoint']())
                enemies.clear()
            self.assertTrue(options['checkpoint']())
        driver._walk_navigation_span = Mock(side_effect=walk)
        with (patch.object(progress, 'read_challenge_message', side_effect=lambda r: (100001, current[0])),
              patch.object(runner, 'monotonic', side_effect=count(0, 1)),
              patch('tools.ssjj_challenge_battle._aim', side_effect=aim)):
            driver._walk_navigation_points(path, {}, 100, 100, 'body', 'dijkstra')
        self.assertEqual(events, [('walk', ((-100, 0, 0), (0, 0, 0))), ('clear',),
            ('door',), ('clear',), ('door',), ('walk', ((0, 0, 0), (100, 0, 0)))])

    def test_terminal_door_with_explicit_target_requires_gate_but_bare_station_only_stops(self):
        from macroflow.execution.ssjj_navigation_planner import GraphPath
        path = GraphPath([(-100, 0, 0), (0, 0, 0)])
        path.door_at_end = True
        driver = gate_tests.NativeGateWaitingTests().driver(0)
        driver._walk_navigation_span, driver._arm_gate, driver.gate = Mock(), Mock(), Mock()
        driver._walk_navigation_points(path, {}, 100, 100, 'head', 'dijkstra')
        driver.gate.assert_not_called()
        path.door_configs = {(0, 0, 0): RedDoorConfig(id='d', position=(0, 0, 0), aim_target=(0, 100, 35))}
        driver._walk_navigation_points(path, {}, 100, 100, 'head', 'dijkstra')
        self.assertIsNone(driver.gate.call_args.args[1])
        self.assertEqual(driver.gate.call_args.kwargs['target_point'], 'head')

    def test_borrowed_session_restores_attributes_without_opening_or_closing_battle(self):
        session = NS(map_id=47, reader=Mock(), map_room=(47, 1), transient_errors=(),
                     deadline=8, combat_room=None)
        battle = MagicMock()
        battle._active_session.return_value = session
        def navigate(driver, action):
            self.assertIs(driver.battle, battle)
            self.assertEqual(driver.runtime.enemy_distance, 100)
            self.assertEqual(session.combat_room, (47, 1))
            session.native_combat = object()
            session.deadline = 99
            return {'arrived': True}
        with patch.object(runner.NativeBattleDriver, 'navigate', navigate):
            self.assertEqual(runner.navigate_bound_gates(Mock(), battle, {'engage_distance': 100}), {'arrived': True})
        self.assertEqual(session.deadline, 8)
        self.assertIsNone(session.combat_room)
        self.assertFalse(hasattr(session, 'native_combat'))
        battle.__enter__.assert_not_called()
        battle.__exit__.assert_not_called()

    def test_borrowed_navigation_real_dispatch_attaches_free_door_and_reaches_far_side(self):
        from macroflow.execution.ssjj_navigation_planner import GraphPath
        current_pose = [(0, 0, 0)]
        current_message = [progress.ChallengeMessage(200, 301, 47, 1)]
        session = NS(map_id=47, reader=Mock(), map_room=(47, 1), transient_errors=(),
            deadline=None, combat_room=None, active=Mock(), playback_player=None,
            player=lambda: NS(position=current_pose[0], on_ground=True),
            pve=NS(SnapshotChanged=type('SnapshotChanged', (RuntimeError,), {})),
            aim_frame=lambda *a, **kw: (1, (0, 0, 0), (0, 0), (1, 1), [], current_pose[0]))
        battle = MagicMock()
        battle._active_session.return_value = session
        battle._plan_bound_leg.side_effect = lambda start, goal, *a, **kw: GraphPath([start, goal])
        events = []
        def span(driver, points, *args, **kw):
            events.append(('walk', tuple(points)))
            current_pose[0] = points[-1]
            if kw.get('on_progress') is not None:
                kw['on_progress'](session.player(), len(points)-1)
        def aim(bound, **kw):
            events.append(('door', kw['fixed_target']))
            current_message[0] = progress.ChallengeMessage(200, 302, 48, 1)
            self.assertTrue(kw['checkpoint']())
        action = dict(type='ssjj_mojin_navigate', map_id=47, target=[200, 0, 0], attack_at_goal=False, engage_distance=100,
                      red_doors=[dict(id='door', position=[100, 0, 0], aim_target=[100, 0, 35])])
        with (patch.object(runner.NativeBattleDriver, '_walk_navigation_span', span),
              patch('tools.ssjj_challenge_battle._session_checkpoint', return_value=False),
              patch.object(progress, 'read_challenge_message', side_effect=lambda r: (47, current_message[0])),
              patch('tools.ssjj_challenge_battle._aim', side_effect=aim)):
            result = runner.navigate_bound_gates(Mock(), battle, action)
        self.assertTrue(result['arrived'])
        self.assertEqual([row[0] for row in events], ['walk', 'door', 'walk'])
        self.assertEqual(current_pose[0], (200, 0, 0))
        self.assertIsNone(session.deadline)
        battle.__exit__.assert_not_called()
