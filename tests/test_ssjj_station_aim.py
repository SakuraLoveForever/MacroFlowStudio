"""Station monster fire stays held across aim corrections and fresh samples."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_challenge_stations as stations


class StationAimHoldTests(TestCase):
    def test_monster_tracking_keeps_fire_held_across_moving_targets(self):
        held = Mock(held=False)
        events = []

        def hold(**_):
            held.held = True
            events.append('hold')

        def release():
            if held.held:
                events.append('release')
            held.held = False

        held.hold_fire.side_effect = hold
        held.release.side_effect = release
        session = SimpleNamespace(map_room=(47, 1, 2, 3, 4), input_guard=Mock())
        channel = Mock()
        frame = SimpleNamespace(camera=(0, 0, 0), angles=(0, 0), gains=(-1, -1), fresh_until=1)
        with (patch.object(stations, '_AimInputs', return_value=held),
              patch.object(stations, '_private_input', return_value=channel),
              patch.object(stations, 'monotonic', return_value=0)):
            aim = stations.StationAim(session)
            aim.tick(frame, (100, 100, 0), track_target=True)
            self.assertEqual(events, [])
            frame.angles = (45, 0)
            aim.tick(frame, (100, 100, 0), track_target=True)
            frame.angles = (0, 0)
            aim.tick(frame, (100, 0, 0), track_target=True)
            aim.tick(frame, (100, 100, 0), track_target=True)
            frame.angles = (45, 0)
            aim.tick(frame, (100, 150, 0), track_target=True)
            self.assertEqual(events, ['hold', 'hold', 'hold', 'hold'])
            self.assertEqual(channel.turn.call_count, 3)
            aim.release()
        self.assertEqual(events[-1], 'release')

    def test_fixed_target_still_releases_while_correcting_aim(self):
        held = Mock(held=False)
        held.hold_fire.side_effect = lambda **_: setattr(held, 'held', True)
        held.release.side_effect = lambda: setattr(held, 'held', False)
        session = SimpleNamespace(map_room=(47, 1, 2, 3, 4), input_guard=Mock())
        frame = SimpleNamespace(camera=(0, 0, 0), angles=(0, 0), gains=(-1, -1), fresh_until=1)
        with (patch.object(stations, '_AimInputs', return_value=held),
              patch.object(stations, '_private_input', return_value=Mock()),
              patch.object(stations, 'monotonic', return_value=0)):
            aim = stations.StationAim(session)
            aim.tick(frame, (100, 0, 0))
            self.assertTrue(held.held)
            frame.angles = (20, 0)
            aim.tick(frame, (100, 0, 0))
            self.assertFalse(held.held)

    def runner(self, frames, *, mobs=1):
        self.now = 0.0
        self.actor = SimpleNamespace(position=(100, 0, 10), on_ground=True)
        session = SimpleNamespace(map_room='room', reader=SimpleNamespace(), playback_player=None, deadline=0,
                                  player=Mock(return_value=self.actor), aim_frame=Mock(side_effect=frames))
        session.pve = SimpleNamespace(read_enemy_counts=Mock(
            return_value=SimpleNamespace(map_id=62, mobs=mobs, bosses=0)))
        course = SimpleNamespace(session=session, room='room', plan={'map_id': 62}, _check=Mock(),
                                 _wait=Mock(side_effect=lambda ms: setattr(self, 'now', self.now + ms / 1000)))
        progress = SimpleNamespace(sample=Mock(return_value=SimpleNamespace(wave=3, wave_sequence=0)))
        with patch.object(stations, 'ChallengeProgress', return_value=progress):
            return stations.StationRunner(course)

    def frame(self, tick, enemies):
        return (tick, (100, 0, 20), (0, 0), (-.1, -.1), enemies, self.actor)

    @contextmanager
    def controls(self):
        aim = Mock()
        aim.__enter__ = Mock(return_value=aim)
        aim.__exit__ = Mock(return_value=False)
        with (patch.object(stations, 'StationAim', return_value=aim),
              patch.object(stations, 'monotonic', side_effect=lambda: self.now)):
            yield aim

    def test_clear_duplicate_target_keeps_hold_without_renewing_then_empty_releases(self):
        mob = SimpleNamespace(identity=1, boss=False, feet=(120, 0, 10), center=(120, 0, 30))
        executor = self.runner([])
        executor.session.aim_frame.side_effect = [self.frame(1, [mob]), self.frame(1, [mob]), self.frame(1, [])]
        with self.controls() as aim, self.assertRaisesRegex(TimeoutError, '清怪'):
            executor.clear({'wave': 3, 'timeout_seconds': .05}, self.actor.position)
        aim.tick.assert_called_once()
        self.assertTrue(aim.tick.call_args.kwargs['track_target'])
        aim.release.assert_called_once()

    def test_boss_duplicate_target_keeps_hold_without_renewing_then_empty_releases(self):
        boss = SimpleNamespace(identity=1, boss=True, feet=(120, 0, 10), center=(120, 0, 30))
        executor = self.runner([])
        executor.session.aim_frame.side_effect = [self.frame(1, [boss]), self.frame(2, [boss]),
                                                self.frame(2, [boss]), self.frame(2, [])]
        with self.controls() as aim, self.assertRaisesRegex(TimeoutError, 'Boss'):
            executor.boss({'timeout_seconds': .06}, self.actor.position)
        aim.tick.assert_called_once()
        self.assertTrue(aim.tick.call_args.kwargs['track_target'])
        aim.release.assert_called_once()

    def test_duplicate_empty_tick_keeps_the_established_clear_interval(self):
        mob = SimpleNamespace(identity=1, boss=False, feet=(120, 0, 10), center=(120, 0, 30))
        executor = self.runner([])
        dead = SimpleNamespace(identity=1, boss=False, dead=True, feet=None, center=None)
        executor.session.aim_frame.side_effect = [self.frame(1, [mob]), self.frame(2, [dead]),
                                                self.frame(2, []), self.frame(3, [])]
        executor.session.pve.read_enemy_counts.side_effect = [
            SimpleNamespace(map_id=62, mobs=count, bosses=0) for count in (1, 0, 0, 0)]
        with self.controls() as aim:
            executor.clear({'wave': 3, 'no_mobs_seconds': .03, 'timeout_seconds': .08}, self.actor.position)
        aim.tick.assert_called_once()
