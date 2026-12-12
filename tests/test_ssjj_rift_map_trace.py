"""The Rift map consumes only the bound navigation job's existing reads."""

import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_rift_navigation as navigation
from macroflow.execution.ssjj_navigation import WalkStalled
from macroflow.execution.ssjj_rift_plugin import RiftRoomPlugin, _Navigation


MAP = 126002
EXIT = (1500.0, 0.0, 0.0)


def pose(x, frame, *, y=0.0, z=0.0, map_id=MAP, dead=False, on_ground=True):
    return SimpleNamespace(position=(x, y, z), yaw=10.0, pitch=0.0, client_time=frame,
                           map_id=map_id, on_ground=on_ground, dead=dead)


class RiftMapTraceTests(unittest.TestCase):
    def test_replay_keeps_latest_stationary_pose_and_marks_discontinuities(self):
        from macroflow.execution.ssjj_rift_map_trace import RiftMapTrace

        trace = RiftMapTrace(MAP)
        self.assertEqual(trace.snapshot()['replay'], ())
        with patch('macroflow.execution.ssjj_rift_map_trace.time.monotonic') as clock:
            clock.return_value = 8.0
            trace.update(sample=pose(0, 100))
            first = trace.snapshot()['replay']
            clock.return_value = 8.125
            stationary = pose(0, 200)
            stationary.yaw = 50.0
            trace.update(sample=stationary)
            for invalid in (pose(10, 200), pose(25, 150), pose(10, 250, dead=True),
                            pose(10, 250, map_id=126003), pose(float('nan'), 250)):
                trace.update(sample=invalid)
            self.assertEqual(trace.snapshot()['replay'][-1], (.125, (0, 0, 0), 50.0, False))

            clock.return_value = 8.25
            trace.update(gap=True, sample=pose(10, 300))
            clock.return_value = 8.5
            trace.update(sample=pose(1011, 400))
            clock.return_value = 11.0
            trace.update(sample=pose(1020, 500))

        self.assertEqual(first, ((0.0, (0, 0, 0), 10.0, False),))
        timeline = trace.snapshot()['replay']
        self.assertIn((.125, (0, 0, 0), 50.0, False), timeline)
        self.assertEqual([time for time, _, _, gap in timeline if gap], [.25, .5, 3.0])
        self.assertEqual(timeline[-1], (3.0, (1020, 0, 0), 10.0, True))

    def test_replay_stays_bounded_without_dropping_the_start_or_bridging_gaps(self):
        from macroflow.execution.ssjj_rift_map_trace import RiftMapTrace

        trace = RiftMapTrace(MAP)
        with patch('macroflow.execution.ssjj_rift_map_trace.time.monotonic') as clock:
            for index in range(8194):
                clock.return_value = 100.0 + index * .25
                trace.update(sample=pose(index, index * 250), gap=index == 1)

        timeline = trace.snapshot()['replay']
        self.assertLessEqual(len(timeline), 2048)
        self.assertEqual(timeline[0], (0.0, (0, 0, 0), 10.0, False))
        self.assertEqual(timeline[-1], (2048.25, (8193, 0, 0), 10.0, False))
        self.assertEqual([sample[0] for sample in timeline], sorted({sample[0] for sample in timeline}))
        self.assertEqual([i for i, sample in enumerate(timeline) if sample[3]], [1])

    def test_replay_freezes_when_inactive_and_continues_only_when_same_job_reopens(self):
        from macroflow.execution.ssjj_rift_map_trace import RiftMapTrace

        trace = RiftMapTrace(MAP)
        with patch('macroflow.execution.ssjj_rift_map_trace.time.monotonic') as clock:
            clock.return_value = 100.0
            trace.update(sample=pose(20, 100))
            trace.update(active=False, result='departed')
            partial = trace.snapshot()['replay']
            clock.return_value = 100.25
            trace.update(sample=pose(999, 500))
            self.assertEqual(trace.snapshot()['replay'], partial)

            clock.return_value = 100.5
            trace.update(active=True, result=None, gap=True, sample=pose(30, 200))
            trace.update(active=False, result='won')
            finished = trace.snapshot()['replay']
            clock.return_value = 100.75
            trace.update(sample=pose(999, 300))
            self.assertEqual(trace.snapshot()['replay'], finished)

        self.assertEqual(finished, (*partial, (.5, (30, 0, 0), 10.0, True)))

    def test_fresh_samples_advance_the_marker_and_gaps_split_the_bounded_trail(self):
        from macroflow.execution.ssjj_rift_map_trace import RiftMapTrace

        trace = RiftMapTrace(MAP)
        with patch('macroflow.execution.ssjj_rift_map_trace.time.monotonic') as clock:
            clock.return_value = 10.0
            trace.update(sample=pose(0, 1000))
            clock.return_value = 10.25
            trace.update(sample=pose(80, 1000))
            trace.update(sample=pose(90, 999))
            trace.update(sample=pose(90, 1050, dead=True))
            trace.update(sample=pose(90, 1050, map_id=126003))
            frozen = trace.snapshot()
            self.assertEqual((frozen['position'], frozen['sampled_at']), ((0, 0, 0), 10.0))

            trace.update(gap=True)
            self.assertTrue(trace.snapshot()['stale'])
            trace.update(sample=pose(100, 1100))
            resumed = trace.snapshot()
            self.assertEqual(resumed['trail'], (((0, 0, 0),), ((100, 0, 0),)))
            self.assertFalse(resumed['stale'])

            for i in range(1, 2201):
                clock.return_value = 10.25 + i * .25
                trace.update(sample=pose(100 + 10 * i, 1100 + 250 * i))
            result = trace.snapshot()
            self.assertLessEqual(sum(map(len, result['trail'])), 2048)
            self.assertEqual(result['trail'][-1][-1], result['position'])
            self.assertEqual(resumed['trail'], (((0, 0, 0),), ((100, 0, 0),)))

    def test_waiting_for_departure_reuses_the_existing_samples(self):
        reader = Mock()
        reader.snapshot_stable.side_effect = [pose(5, 100), pose(40, 200)]
        reader.read_rift_exits.return_value = MAP, (EXIT,)
        reader.read_rift_outcome.return_value = None
        update = Mock()
        with patch.object(navigation, 'read_battle_state', side_effect=[(350, 2), (299, 2)]):
            result = navigation._wait_for_room_departure(Mock(), reader, MAP, navigation.time.monotonic() + 1,
                                                         read_generation=lambda: 0, on_map_update=update)
        self.assertIsNone(result)
        self.assertEqual(reader.snapshot_stable.call_count, 2)
        self.assertEqual([c.kwargs['sample'].position for c in update.call_args_list if 'sample' in c.kwargs],
                         [(5, 0, 0), (40, 0, 0)])

    def test_validated_plan_replaces_stalled_route_and_reports_the_actual_position(self):
        reader, context = Mock(), Mock()
        reader.map_id.return_value = MAP
        reader.read_rift_exits.return_value = MAP, (EXIT,)
        reader.read_rift_outcome.return_value = None
        reader.snapshot_stable.return_value = pose(0, 100)
        update = Mock()
        planner = Mock(side_effect=[([(0, 0, 0), (750, 0, 0), EXIT], EXIT),
                                    ([(100, 0, 0), (750, 200, 0), EXIT], EXIT)])

        def follow(route, check):
            if planner.call_count == 1:
                sample = pose(100, 200)
                check(sample, 1)
                reader.snapshot_stable.return_value = sample
                raise WalkStalled('confirmed stall', sample.position, route.points[1])
            check(pose(700, 500, y=185), 1)
            reader.read_rift_outcome.return_value = True

        def wait(*, ms):
            sample = reader.snapshot_stable.return_value
            reader.snapshot_stable.return_value = pose(sample.position[0], sample.client_time + ms)

        context.wait.side_effect = wait
        result = navigation.navigate(context, reader, planner, follow, map_id=MAP, timeout_seconds=1,
                                     on_map_update=update)
        self.assertTrue(result['won'])
        events = [call.kwargs for call in update.call_args_list]
        plans = [event for event in events if event.get('plan')]
        self.assertEqual([event['plan'][1] for event in plans], [(750, 0, 0), (750, 200, 0)])
        self.assertEqual([event['exit'] for event in plans], [EXIT, EXIT])
        self.assertTrue(any(event.get('blocked') == (100, 0, 0) and event.get('reason') == 'confirmed stall'
                            for event in events))
        self.assertTrue(any(event.get('replans') == 1 for event in events))

    def test_crossing_is_published_until_landing_replans_from_the_actual_position(self):
        from macroflow.execution.ssjj_rift_map_trace import RiftMapTrace

        reader, context = Mock(), Mock()
        reader.map_id.return_value = MAP
        reader.read_rift_exits.return_value = MAP, (EXIT,)
        reader.read_rift_outcome.return_value = None
        reader.snapshot_stable.return_value = pose(0, 100, z=400)
        trace = RiftMapTrace(MAP)
        transition = navigation.DropTransition('walk', (120, 0, 400), (150, 0, 400), (170, 0, 0))

        def plan(start, _exits):
            if start[2] > 0:
                raise navigation.NoCompleteRoute('需要跨层')
            return [start, (750, 0, 0), EXIT], EXIT

        def cross(_route, planned_transition, check):
            self.assertIs(planned_transition, transition)
            self.assertEqual(trace.snapshot()['crossing'],
                             (transition.launch, transition.crossing, transition.landing))
            check(pose(150, 200, z=190, on_ground=False), 0)
            landed = pose(165, 300)
            check(landed, 0)
            reader.snapshot_stable.return_value = landed

        def wait(*, ms):
            current = reader.snapshot_stable.return_value
            reader.snapshot_stable.return_value = pose(current.position[0], current.client_time + ms)

        def follow(route, _check):
            self.assertEqual(trace.snapshot()['crossing'], ())
            self.assertEqual(route.points[0], (165, 0, 0))
            self.assertEqual(trace.snapshot()['position'], (165, 0, 0))
            reader.read_rift_outcome.return_value = True

        context.wait.side_effect = wait
        result = navigation.navigate(context, reader, plan, follow, map_id=MAP, timeout_seconds=1,
                                     find_drop=lambda start, _exits, _tried: ([start, transition.launch], EXIT, transition),
                                     cross=cross, on_map_update=trace.update)
        self.assertTrue(result['won'])

    def test_completed_trace_stays_frozen_until_the_next_confirmed_job(self):
        plugin = RiftRoomPlugin(SimpleNamespace())
        self.addCleanup(plugin.close)
        self.assertIsNone(plugin.snapshot()['navigation_map'])
        target = plugin.session.target = {'roomId': '55'}
        old = _Navigation(plugin.session, target, 17, SimpleNamespace(stop_event=threading.Event()), Mock())
        new = _Navigation(plugin.session, target, 18, SimpleNamespace(stop_event=threading.Event()), Mock())
        plugin._navigation = old
        delayed = []

        def first(_player, **callbacks):
            callbacks['on_ready']()
            callbacks['on_map_update'](sample=pose(20, 100))
            delayed.extend((callbacks['on_ready'], callbacks['on_map_update']))
            self.assertTrue(plugin.snapshot()['navigation_map']['active'])
            return {'map_id': MAP, 'won': True}

        def second(_player, **callbacks):
            self.assertEqual(plugin.snapshot()['navigation_map'], previous)
            callbacks['on_ready']()
            delayed[0]()
            delayed[1](sample=pose(999, 999))
            current = plugin.snapshot()['navigation_map']
            self.assertNotEqual(current['battle_id'], previous['battle_id'])
            self.assertEqual(current['trail'], ())
            self.assertIsNone(current['position'])
            callbacks['on_map_update'](sample=pose(50, 100))
            return {'map_id': MAP, 'won': True}

        with patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation', side_effect=first):
            plugin._run_navigation(old, MAP, 10)
        previous = plugin.snapshot()['navigation_map']
        self.assertFalse(previous['active'])
        self.assertEqual(previous['result'], 'won')
        self.assertEqual(previous['replay'], ((0.0, (20, 0, 0), 10.0, False),))
        plugin._navigation = new
        with patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation', side_effect=second):
            plugin._run_navigation(new, MAP, 10)
        current = plugin.snapshot()['navigation_map']
        self.assertEqual(current['trail'], (((50, 0, 0),),))
        self.assertEqual(current['replay'], ((0.0, (50, 0, 0), 10.0, False),))

    def test_rechecking_a_departure_proof_keeps_the_same_battle_but_separates_its_trail(self):
        plugin = RiftRoomPlugin(SimpleNamespace())
        self.addCleanup(plugin.close)
        target = plugin.session.target = {'roomId': '55'}
        process = Mock()
        last_battle = None
        for frame, x in ((100, 20), (200, 50)):
            job = _Navigation(plugin.session, target, 17, SimpleNamespace(stop_event=threading.Event()), process)
            plugin._navigation = job

            def navigate(_player, **callbacks):
                callbacks['on_ready']()
                if last_battle is not None:
                    self.assertEqual(plugin.snapshot()['navigation_map']['battle_id'], last_battle)
                callbacks['on_map_update'](sample=pose(x, frame))
                return {'map_id': MAP, 'departure': navigation.RiftDepartureProof('复核撤离条件', 10, 0)}

            with patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation', side_effect=navigate):
                plugin._run_navigation(job, MAP, 10)
            last_battle = plugin.snapshot()['navigation_map']['battle_id']
        self.assertEqual(plugin.snapshot()['navigation_map']['trail'], (((20, 0, 0),), ((50, 0, 0),)))
