"""Aim against the rendered camera, using the independently checked SSJJ client contract.

Oracle: ComputeUserCommandSystem.ComputeRotate consumes collector axes once;
CameraFunction adds punch/shake to view angles; AngleUtility.AnglesToVector
defines the rendered z-up ray. Exact archived C# fragments were also compiled
offline and checked against the fixed vectors below. Tests need no game install.
"""
from contextlib import ExitStack
import math
from struct import pack
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_aim
from macroflow.execution.ssjj_rift_input import _ProcessRoute
from tools import ssjj_challenge_battle as challenge, ssjj_mojin_attack as mojin
from macroflow.execution import ssjj_navigation as navigation
from tests.test_ssjj_route_precision import InertialMovement, state as navigation_state
from tests.helpers.aim_memory import Fixture as EnemyMemory
from ssjj_memory_plugin import ssjj_pve as pve_reader


class SnapshotChanged(RuntimeError):
    pass


class LateNavigation(InertialMovement):
    """World motion from the client yaw ray; telemetry publishes at measured late intervals."""
    single_frame_turns = continuous_turns = True

    def __init__(self, interval, speed):
        super().__init__(frame_seconds=interval, coast_seconds=.08)
        self.limit = speed
        self.position[1] = 40
        self.published = navigation_state(self.position)
        self._route_sensitivity = self._route_pitch_sensitivity = -.06
        self.turn_cancelled = False
        self.samples = []

    def move(self, *, dx=0, **kwargs):
        super().move(dx=0, **kwargs)
        self.yaw -= dx * .06

    def cancel_turn(self):
        self.move()

    def wait(self, ms=0):
        dt = ms / 1000
        if self.forward or self.backward:
            self.direction = math.radians(self.yaw + (180 if self.backward else 0))
            speed = min(250 if self.crouching else self.limit, self.speed + 10000 * dt)
            distance = (self.speed + speed) / 2 * dt
        else:
            speed = self.speed * math.exp(-dt / self.coast_seconds)
            distance = (self.speed - speed) * self.coast_seconds
        self.speed = speed
        self.position[0] += distance * math.cos(self.direction)
        self.position[1] += distance * math.sin(self.direction)
        self.now += dt
        if self.now > 30:
            raise AssertionError('Navigation replay exceeded its finite 30-second budget')
        tick = int(self.now / self.frame_seconds)
        if tick != self.tick:
            self.tick = tick
            self.published = navigation_state(self.position, self.yaw, self.tick)
            self.samples.append(tuple(self.position))


class ClientMath:
    """Client input-to-render contract, independent of production aiming formulas."""
    def __init__(self, *, yaw=0., pitch=0., punch=(0., 75.), shake=(0., 0.), reversal=0, fov=90):
        self.view = [yaw, pitch]
        self.punch, self.shake = list(punch), shake
        self.reversal, self.fov = reversal, fov
        self.position, self.actor = (700., 1400., 500.), (700., 1400., 435.)
        self.tick, self.pending, self.commands = 0, None, []

    @property
    def rendered(self):
        return tuple(view + punch + shake for view, punch, shake in zip(self.view, self.punch, self.shake))

    def collector(self, keys, dx, dy, lease_ms):
        self.commands.append((dx, dy, lease_ms))
        self.pending = dx, dy
        return len(self.commands)

    def advance(self):
        self.tick += 1
        if self.pending is not None:
            x, y = self.pending
            self.pending = None
            gain = (.01 + .1 * 50 / 100) * self.fov / 90
            yaw = self.view[0] - x * gain
            while yaw > 180:
                yaw -= 360
            while yaw < -180:
                yaw += 360
            self.view[:] = [yaw, max(-90., min(90., self.view[1] + y * gain * (-1 if self.reversal else 1)))]

    @staticmethod
    def forward(angles):
        yaw, pitch = map(math.radians, angles)
        return math.cos(pitch) * math.cos(yaw), math.cos(pitch) * math.sin(yaw), math.sin(pitch)

    def enemy(self, yaw=0., pitch=0., identity=4):
        ray = self.forward((yaw, pitch))
        point = tuple(p + 3000 * direction for p, direction in zip(self.position, ray))
        return SimpleNamespace(identity=identity, boss=False, feet=point, center=(*point[:2], point[2] + 60))

    def ray_error(self, point):
        target = tuple(p - eye for p, eye in zip(point, self.position))
        length = math.sqrt(sum(value * value for value in target))
        dot = sum(a * b / length for a, b in zip(self.forward(self.rendered), target))
        return math.degrees(math.acos(max(-1., min(1., dot))))


class DelayedCollector(ClientMath):
    """Real route receipt protocol; consumption precedes the published camera response."""
    def __init__(self, *, consume_after=3):
        super().__init__(punch=(0, 0))
        self.consume_after = consume_after
        self.queued, self.applied, self.revocations = None, [], []
        self.route = object.__new__(_ProcessRoute)
        route = self.route
        route._send = self.collector
        route._armed, route._turn_command = False, None
        route._walk_key = route._walk_command = route._forward_command = None
        route.turn_cancelled = False
        route.process = SimpleNamespace(is_running=lambda: True)
        route._exports = SimpleNamespace(revoke_route_input=self.revoke)
        route.combat, route.release_combat = Mock(return_value=True), Mock()

    def collector(self, keys, dx, dy, lease_ms):
        command = super().collector(keys, dx, dy, lease_ms)
        self.pending = None
        self.queued = (command, self.tick, dx, dy)
        self.route._armed = True
        return command

    def revoke(self):
        requested = self.queued
        consumed = requested is not None and self.tick - requested[1] >= self.consume_after
        self.revocations.append((self.tick, consumed))
        if requested is not None and not consumed:
            self.queued = None
        return {'disarmed': True, 'last': {'id': self.route._turn_command,
                'turnRequested': True, 'turnApplied': consumed, 'reason': 'disarmed'}}

    def advance(self):
        self.tick += 1
        if self.queued is not None and self.tick - self.queued[1] >= 8:
            command, sent, dx, dy = self.queued
            self.queued = None
            self.applied.append(command)
            self.pending = dx, dy
            # Run the independently checked client math exactly once.
            super().advance()
            self.tick -= 1


class MemoryFrame:
    """Only process memory/transport are fake; all three production frame readers run."""
    def __init__(self, kind, client, *, raw=0):
        self.kind, self.client, self.raw = kind, client, raw
        self.map_id = mojin.MAP_ID if kind == 'mojin' else challenge.MAP_ID
        self.enemies = [client.enemy()]
        self.reader = Mock(_aim_mouse_config_slot=200, _mojin_mouse_config_slot=200)
        r = self.reader
        r.map_id.side_effect = lambda: self.map_id
        r.static.side_effect = lambda cls: 100 if cls is r.contexts else 300
        r.fields.return_value = {'_sharedInstance': 0, 'MyPlayerEntity': 0}
        r.field.side_effect = lambda obj, name: (obj, name)
        pointers = {100: 1, 200: 2, 300: 3, (1, '<battleRoom>k__BackingField'): 4, (42, 'Data'): 5}
        r.ptr.side_effect = pointers.__getitem__
        r.read.side_effect = self.read
        r.snapshot.side_effect = self.actor_state
        self.pve = SimpleNamespace(
            SnapshotChanged=SnapshotChanged,
            component_map=lambda reader, entity: ({'GameStateComponent': 40, 'GameOverComponent': 41,
                                                    'RoomDataComponent': 42} if entity == 99 else {'FovComponent': 30}),
            context_entities=lambda *args: ([99], Mock()),
            read_enemies=lambda *args, **kwargs: (self.map_id, self.enemies),
            read_enemy_feet=lambda *args, **kwargs: (self.map_id, self.enemies))
        self.session = SimpleNamespace(reader=r, pve=self.pve, camera=20, control=10,
                                       config_slot=200, player_slot=300, map_id=self.map_id,
                                       map_room=(self.map_id, 1, 4, 40, 5),
                                       _player_snapshot=Mock(side_effect=self.actor_state), input_guard=Mock())

    def actor_state(self, **kwargs):
        return SimpleNamespace(map_id=self.map_id, position=self.client.actor, yaw=self.client.view[0],
                               pitch=self.client.view[1], dead=False, on_ground=True, client_time=self.client.tick)

    def read(self, field, size):
        obj, name = field
        if name == 'IsGameOver':
            return b'\0'
        if name == 'CursorState':
            return pack('<i', 0)
        if name == 'position':
            return pack('<3f', *self.client.position)
        if name in ('Yaw', 'Pitch'):
            angles = self.client.rendered if obj == 20 else self.client.view
            return pack('<f', angles[name == 'Pitch'])
        return pack('<i', {'MouseSensitivity': 50, 'RawInput': self.raw,
                           'MouseReversal': self.client.reversal, 'Fov': self.client.fov}[name])

    def frame(self):
        components = lambda _r, _p, _s, context, _name: (10 if context == 'userCommand' else 20, Mock())
        with ExitStack() as stack:
            if self.kind == 'generic':
                stack.enter_context(patch.object(ssjj_aim, '_component', side_effect=components))
                result = ssjj_aim.read_aim_frame(self.reader, self.pve)
            elif self.kind == 'mojin':
                stack.enter_context(patch.object(mojin, '_component', side_effect=components))
                stack.enter_context(patch.object(mojin, '_battle_status', return_value=(True, False)))
                stack.enter_context(patch.object(mojin, 'read_hazards', return_value=()))
                result = mojin.read_frame(self.reader, self.pve)
            else:
                return challenge._BattleSession._aim_frame_once(self.session, 'feet', include_actor_position=True)
        return result.tick, result.camera, result.angles, result.gains, result.enemies, self.client.actor


class AimSkyRegressionTests(unittest.TestCase):
    def test_confirmed_fresh_live_identity_replaces_its_cached_death_witness(self):
        memory = EnemyMemory(1)
        shared = memory.ptr(memory.static(memory.contexts))
        entities, _ = pve_reader.context_entities(memory, shared, 'player')
        basic = pve_reader.component_map(memory, entities[0])['BasicInfoComponent']
        current = memory.ptr(memory.field(basic, 'Current'))
        scope = (100001, shared, 4, 40, 5)
        memory.value(current, '_hp', '<f', 0., nullable=True)
        _, dead = pve_reader.read_enemies(memory, include_feet=True, include_dead=True, death_scope=scope)
        self.assertTrue(dead[0].dead)
        memory.value(current, '_hp', '<f', 100., nullable=True)
        _, alive = pve_reader.read_enemies(memory, include_feet=True, include_dead=True, death_scope=scope)
        self.assertEqual([(enemy.identity, enemy.dead) for enemy in alive], [(1, False)])
        self.assertEqual(memory._pve_death_witnesses[1], {})

    def test_native_route_exit_remembers_out_of_range_boss_before_both_transport_handoffs(self):
        from tests.test_all_map_swift import AllMapSwiftAimTests, combat_frame
        for private in (False, True):
            with self.subTest(private=private):
                fixture = AllMapSwiftAimTests()
                fixture.setUp()
                try:
                    if private:
                        fixture.session.native_single_owner = True
                        channel = fixture.session.process_input = Mock(turn_cancelled=False)
                        channel.combat.side_effect = lambda **kwargs: (
                            fixture.record('fire')('left', kwargs['fire']) or True)
                        channel.release_combat.side_effect = lambda: fixture.record('fire')('left', False)
                    minor = SimpleNamespace(identity=3, boss=False, feet=(100,0,0), center=(100,0,0))
                    boss = SimpleNamespace(identity=9, boss=True, feet=(9000,0,0), center=(9000,0,0))
                    fixture.samples([combat_frame(1, minor), combat_frame(2, boss)])
                    with patch.object(challenge, 'Thread'):
                        first = challenge._aim(fixture.session, engage_distance=300, aim_distance=8000)
                    # Far Boss does not freeze the authored route or relax its aim range.
                    self.assertEqual(fixture.session.aim_frame.call_count, 2)
                    self.assertFalse(first['navigation_handoff'])
                    self.assertFalse(any(tick == 2 and kind == 'turn' for tick,_,kind,*_ in fixture.events))
                    lock = fixture.session.reader._ssjj_target_lock[1]
                    self.assertTrue(lock.has_known_bosses)
                    fixture.events.clear()
                    fixture.samples([combat_frame(3, minor), combat_frame(4, minor), combat_frame(5)])
                    with patch.object(challenge, 'Thread'):
                        challenge._aim(fixture.session, engage_distance=300, aim_distance=8000)
                    self.assertFalse(any(event[2:] == ('fire','left',True) for event in fixture.events))
                    self.assertFalse(any(event[2] == 'turn' for event in fixture.events))
                    self.assertTrue(lock.has_known_bosses)
                    # Only a fresh explicit death permits the original minor to resume.
                    dead_boss = SimpleNamespace(identity=9, boss=True, feet=None, center=None, dead=True)
                    fixture.events.clear()
                    fixture.samples([combat_frame(6, dead_boss, minor), combat_frame(7)])
                    with patch.object(challenge, 'Thread'):
                        challenge._aim(fixture.session, engage_distance=300, aim_distance=8000)
                    self.assertFalse(lock.has_known_bosses)
                    self.assertTrue(any(event[2:] == ('fire','left',True) for event in fixture.events))
                finally:
                    fixture.doCleanups()

    def test_real_nearby_probe_remembers_far_boss_before_both_transport_reentries(self):
        from tests.test_all_map_swift import AllMapSwiftAimTests, combat_frame
        for private in (False, True):
            with self.subTest(private=private):
                fixture = AllMapSwiftAimTests()
                fixture.setUp()
                try:
                    if private:
                        fixture.session.native_single_owner = True
                        channel = fixture.session.process_input = Mock(turn_cancelled=False)
                        channel.combat.side_effect = lambda **kwargs: fixture.record('fire')('left', kwargs['fire']) or True
                        channel.release_combat.side_effect = lambda: fixture.record('fire')('left', False)
                    boss = SimpleNamespace(identity=9, boss=True, feet=(9000,0,0), center=(9000,0,0))
                    minor = SimpleNamespace(identity=3, boss=False, feet=(100,0,0), center=(100,0,0))
                    fixture.samples([combat_frame(1, boss)])
                    self.assertIsNone(challenge._BattleSession.nearby_frame(fixture.session, (0,0,0)))
                    self.assertEqual(fixture.session.aim_frame.call_count, 1)
                    saved = vars(fixture.session.reader).get('_ssjj_target_lock')
                    self.assertIsNotNone(saved, 'A successful probe must retain observed Boss metadata')
                    lock = saved[1]
                    self.assertTrue(lock.has_known_bosses)
                    fixture.samples([combat_frame(2, minor), combat_frame(3, minor), combat_frame(4)])
                    with patch.object(challenge, 'Thread'):
                        challenge._aim(fixture.session, engage_distance=300, aim_distance=8000)
                    self.assertFalse(any(event[2:] == ('fire','left',True) or event[2] == 'turn'
                                         for event in fixture.events))
                    self.assertTrue(lock.has_known_bosses)
                finally:
                    fixture.doCleanups()

    def test_native_other_fresh_frame_handoffs_also_remember_boss_before_exit(self):
        from tests.test_all_map_swift import AllMapSwiftAimTests, combat_frame
        for transition in ('navigation_turn', 'station_displaced', 'map_target'):
            with self.subTest(transition=transition):
                fixture = AllMapSwiftAimTests()
                fixture.setUp()
                try:
                    fixture.session.native_single_owner = True
                    fixture.session.process_input = Mock(turn_cancelled=False)
                    boss = SimpleNamespace(identity=9, boss=True, feet=(9000,0,0), center=(9000,0,0))
                    if transition == 'navigation_turn':
                        fixture.samples([combat_frame(1, boss), combat_frame(2)])
                        with patch.object(challenge, 'Thread'):
                            challenge._aim(fixture.session, engage_distance=300, aim_distance=8000,
                                           navigation_turn=SimpleNamespace(tick=0))
                        fixture.session.process_input.cancel_turn.assert_called_once_with()
                    else:
                        actor = SimpleNamespace(position=(100,0,0) if transition == 'station_displaced' else (0,0,0))
                        frame = (*combat_frame(1, boss)[:5], actor)
                        fixture.samples([frame])
                        map_route = Mock() if transition == 'map_target' else None
                        if map_route is not None:
                            map_route.pending.return_value = True
                        expected = challenge._MapTargetChanged if transition == 'map_target' else challenge._StationDisplaced
                        with (patch.object(challenge, 'Thread'), self.assertRaises(expected)):
                            challenge._aim(fixture.session, aim_distance=8000, station=(0,0,0), map_route=map_route)
                    self.assertTrue(fixture.session.reader._ssjj_target_lock[1].has_known_bosses)
                    self.assertFalse(any(event[2] == 'turn' or event[2:] == ('fire','left',True)
                                         for event in fixture.events))
                finally:
                    fixture.doCleanups()

    def test_native_route_and_station_actor_death_preserve_boss_through_same_scope_rebind(self):
        from macroflow.execution.motion_geometry import TargetLock
        for station in (False, True):
            with self.subTest(station=station):
                client = ClientMath(punch=(0, 0))
                memory = MemoryFrame('challenge', client)
                scope = memory.session.map_room
                boss, closer = client.enemy(0, 0, 9), client.enemy(90, 0, 10)
                boss.boss = closer.boss = True
                closer.feet = closer.center = tuple(a+(b-a)*.1 for a,b in zip(client.actor, closer.feet))
                memory.enemies = [boss, closer]
                lock = TargetLock()
                lock.select([boss], client.actor)
                memory.reader._ssjj_target_lock = scope, lock
                memory.session.active = Mock()  # the real frame reader confirms this is still an active round
                dead = memory.actor_state()
                dead.dead = True
                memory.session._player_snapshot.side_effect = lambda **kwargs: dead
                route = Mock(turn_cancelled=False)
                route.combat.return_value = True
                def session():
                    result = Mock(pve=memory.pve, reader=memory.reader, playback_player=None, deadline=.08,
                                  native_single_owner=True, map_room=scope, process_input=route)
                    def frame(point, **kwargs):
                        client.advance()
                        return challenge._BattleSession._aim_frame_once(memory.session, point, **kwargs)
                    result.aim_frame.side_effect = frame
                    return result
                options = {'station': client.actor} if station else {'engage_distance': 5000}
                now = [0.]
                with (patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
                      patch.object(challenge, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0]+seconds))):
                    with self.assertRaises(challenge._ChallengeActorDead):
                        challenge._aim(session(), aim_distance=8000, **options)
                    self.assertEqual(lock.identity, 9)
                    memory.session.active.assert_called_once_with()
                    route.release.assert_called()
                    memory.session._player_snapshot.side_effect = memory.actor_state
                    # Reconstructed session, same reader/player owner and canonical battle scope.
                    if station:
                        challenge._aim(session(), aim_distance=8000, **options)
                    else:
                        with self.assertRaisesRegex(challenge.ChallengeStopped, '未确认附近怪物已清除'):
                            challenge._aim(session(), aim_distance=8000, **options)
                self.assertIs(memory.reader._ssjj_target_lock[1], lock)
                self.assertEqual(lock.identity, 9)
                route.turn.assert_not_called()  # nearer Boss10 must not steal the recovered lock

    def test_exhausted_native_memory_retry_keeps_same_scope_boss_for_new_session(self):
        from macroflow.execution.motion_geometry import TargetLock
        client = ClientMath(punch=(0, 0))
        memory = MemoryFrame('challenge', client)
        scope = memory.session.map_room
        boss, closer = client.enemy(0, 0, 9), client.enemy(90, 0, 10)
        boss.boss = closer.boss = True
        closer.feet = closer.center = tuple(a+(b-a)*.1 for a,b in zip(client.actor, closer.feet))
        lock = TargetLock()
        lock.select([boss], client.actor)
        memory.reader._ssjj_target_lock = scope, lock
        memory.enemies = [boss, closer]
        now = [0.]
        route = Mock(turn_cancelled=False)
        route.combat.return_value = True
        failing = Mock(pve=memory.pve, reader=memory.reader, playback_player=None, deadline=1.,
                       native_single_owner=True, map_room=scope, process_input=route)
        read = Mock(side_effect=OSError('memory unavailable'))
        failing.input_guard.side_effect = lambda: challenge._retry_memory_read(
            'real retry boundary', read, (OSError,), attempts=3, pause=.01)
        with (patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(challenge, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0]+seconds))):
            with self.assertRaises(challenge._MemoryReadFailed):
                challenge._aim(failing, aim_distance=8000)
            self.assertEqual(read.call_count, 3)
            self.assertEqual(lock.identity, 9)
            failing.aim_frame.assert_not_called()
            route.turn.assert_not_called()
            recovering = Mock(pve=memory.pve, reader=memory.reader, playback_player=None, deadline=.1,
                              native_single_owner=True, map_room=scope, process_input=route)
            def frame(point, **kwargs):
                client.advance()
                return challenge._BattleSession._aim_frame_once(memory.session, point, **kwargs)
            recovering.aim_frame.side_effect = frame
            challenge._aim(recovering, aim_distance=8000)
        self.assertIs(memory.reader._ssjj_target_lock[1], lock)
        self.assertEqual(lock.identity, 9)
        route.turn.assert_not_called()

    def test_same_scope_native_checkpoint_transitions_preserve_boss_identity(self):
        from macroflow.execution.motion_geometry import TargetLock
        for transition in (challenge._CursorUnlocked, challenge._StationDisplaced, challenge._MapTargetChanged):
            with self.subTest(transition=transition.__name__):
                scope = (100001, 1, 4, 40, 5)
                lock = TargetLock()
                lock.select([SimpleNamespace(identity=9, boss=True, feet=(100,0,0))], (0,0,0))
                owner = SimpleNamespace(_ssjj_target_lock=(scope, lock))
                session = Mock(pve=pve_reader, reader=owner, playback_player=None, deadline=1.,
                               native_single_owner=True, map_room=scope, process_input=Mock())
                with patch.object(challenge, 'monotonic', return_value=0):
                    with self.assertRaises(transition):
                        challenge._aim(session, aim_distance=8000, checkpoint=Mock(side_effect=transition('same round')))
                self.assertEqual(lock.identity, 9)
                session.process_input.turn.assert_not_called()

    def test_real_f12_without_playback_owner_clears_native_boss_lock(self):
        from macroflow.execution.motion_geometry import TargetLock
        scope = (100001, 1, 4, 40, 5)
        lock = TargetLock()
        lock.select([SimpleNamespace(identity=9, boss=True, feet=(100,0,0))], (0,0,0))
        owner = SimpleNamespace(_ssjj_target_lock=(scope, lock))
        session = Mock(pve=pve_reader, reader=owner, playback_player=None, deadline=1.,
                       native_single_owner=True, map_room=scope, process_input=Mock())
        session.input_guard.side_effect = lambda: challenge._BattleSession.check_input_window(session)
        with (patch.object(challenge, 'monotonic', return_value=0),
              patch.object(challenge, 'desktop_key_down', return_value=True)):
            with self.assertRaisesRegex(challenge.ChallengeStopped, '指定停止'):
                challenge._aim(session, aim_distance=8000)
        self.assertIsNone(lock.identity)
        session.process_input.turn.assert_not_called()
        session.aim_frame.assert_not_called()

    def test_playback_stop_signal_clears_lock_even_after_hotkey_is_released(self):
        from threading import Event
        from macroflow.execution.motion_geometry import TargetLock
        from macroflow.execution.player.control import PlaybackStopped
        scope = (100001, 1, 4, 40, 5)
        lock = TargetLock()
        lock.select([SimpleNamespace(identity=9, boss=True, feet=(100,0,0))], (0,0,0))
        player = SimpleNamespace(_ssjj_target_lock=(scope, lock), paused=False, stop_event=Event(), _trace=Mock())
        session = Mock(pve=pve_reader, reader=SimpleNamespace(), playback_player=player, deadline=1.,
                       native_single_owner=True, map_room=scope, process_input=Mock())
        with (patch.object(challenge, 'monotonic', return_value=0),
              patch.object(mojin, 'desktop_key_down', return_value=True),
              patch.object(challenge, 'desktop_key_down', return_value=False)):
            with self.assertRaises(PlaybackStopped):
                challenge._aim(session, aim_distance=8000)
        self.assertFalse(player.stop_event.is_set())
        self.assertIsNone(lock.identity)
        session.process_input.turn.assert_not_called()
        session.aim_frame.assert_not_called()

    def test_real_user_stop_still_clears_native_boss_lock_without_input(self):
        from threading import Event
        from macroflow.execution.motion_geometry import TargetLock
        from macroflow.execution.player.control import PlaybackStopped
        scope = (100001, 1, 4, 40, 5)
        lock = TargetLock()
        lock.select([SimpleNamespace(identity=9, boss=True, feet=(100,0,0))], (0,0,0))
        player = SimpleNamespace(_ssjj_target_lock=(scope, lock), paused=False, stop_event=Event(), _trace=Mock())
        player.stop_event.set()
        session = Mock(pve=pve_reader, reader=SimpleNamespace(), playback_player=player, deadline=1.,
                       native_single_owner=True, map_room=scope, process_input=Mock())
        with patch.object(challenge, 'monotonic', return_value=0):
            with self.assertRaises(PlaybackStopped):
                challenge._aim(session, aim_distance=8000)
        self.assertIsNone(lock.identity)
        session.process_input.turn.assert_not_called()
        session.aim_frame.assert_not_called()

    def test_challenge_settlement_clears_the_session_lock_without_new_input(self):
        from macroflow.execution.motion_geometry import TargetLock
        owner = SimpleNamespace()
        scope = (100001, 1, 4, 40, 5)
        lock = TargetLock()
        lock.select([SimpleNamespace(identity=9, boss=True, feet=(100, 0, 0))], (0, 0, 0))
        owner._ssjj_target_lock = scope, lock
        session = Mock(pve=pve_reader, reader=owner, playback_player=None, deadline=1.,
                       native_single_owner=True, map_room=scope, process_input=Mock())
        session.input_guard.side_effect = challenge.ChallengeBattleSettled('settled')
        with patch.object(challenge, 'monotonic', return_value=0):
            with self.assertRaises(challenge.ChallengeBattleSettled):
                challenge._aim(session, aim_distance=8000)
        self.assertIsNone(lock.identity)
        session.process_input.turn.assert_not_called()

    def test_thirty_enemy_real_frame_recovers_fire_after_slow_and_torn_samples(self):
        enemy_memory = EnemyMemory(30)
        client = ClientMath(punch=(0, 0))
        client.position, client.actor = (0, 100, 527.79), (0, 100, 519.79)
        memory = MemoryFrame('challenge', client)
        memory.map_id = memory.session.map_id = 100001
        memory.session.map_room = (100001, 1, 4, 40, 5)
        now, shots, costs = [0.], [], []
        memory.pve.SnapshotChanged = pve_reader.SnapshotChanged
        def sample(*args, **kwargs):
            before = enemy_memory.kernel.calls
            result = pve_reader.read_enemies(enemy_memory, **kwargs)
            calls = enemy_memory.kernel.calls - before
            cost = calls * (.00007 if client.tick == 1 else .194 / 5408)
            now[0] += cost
            costs.append((client.tick, cost))
            if client.tick == 3:
                raise pve_reader.SnapshotChanged('recorded entity membership conflict')
            return result
        memory.pve.read_enemies = sample
        session = Mock(pve=memory.pve, reader=memory.reader, playback_player=None, deadline=.85,
                       native_single_owner=True, map_room=memory.session.map_room, process_input=Mock())
        session.process_input.combat.side_effect = lambda **kwargs: (
            shots.append(client.tick) if kwargs.get('fire') else None) or True
        def frame(*args, **kwargs):
            client.advance()
            return memory.frame()
        session.aim_frame.side_effect = frame
        with (patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(challenge, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds))):
            challenge._aim(session, aim_distance=8000)
        self.assertGreater(costs[0][1], challenge.AIM_LEASE)
        self.assertTrue(all(cost < challenge.AIM_LEASE for _, cost in costs[1:]))
        self.assertNotIn(1, shots)
        self.assertNotIn(3, shots)
        self.assertIn(2, shots)
        self.assertTrue(any(tick > 3 for tick in shots))
        self.assertEqual(memory.reader._ssjj_target_lock[1].identity, 30)
        session.process_input.turn.assert_not_called()

    def test_real_pve_boss_without_ready_bounds_pauses_minor_output(self):
        memory = EnemyMemory(3)
        shared = memory.ptr(memory.static(memory.contexts))
        entities, _ = pve_reader.context_entities(memory, shared, 'player')
        components = pve_reader.component_map(memory, entities[-1])
        memory.value(components['ThirdPersonUnityObjectsComponent'], 'Animator', '<Q', 0)
        _, enemies = pve_reader.read_enemies(
            memory, include_centers=True, include_feet=True, include_dead=True, death_scope=(100001, shared, 4, 40, 5))
        boss = next((enemy for enemy in enemies if enemy.identity == 3), None)
        self.assertIsNotNone(boss, 'A verified living boss is not absent just because its points are unavailable')
        self.assertIsNone(boss.feet)
        self.assertFalse(boss.dead)
        now = [0.]
        session = Mock(pve=pve_reader, reader=memory, playback_player=None, deadline=.06,
                       native_single_owner=True, map_room=(100001, shared, 4, 40, 5), process_input=Mock())
        session.aim_frame.side_effect = lambda *args, **kwargs: (
            session.aim_frame.call_count, (0, 0, 600), (0, 0), (-.06, -.06), enemies, (0, 0, 530))
        with (patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(challenge, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds))):
            challenge._aim(session, aim_distance=8000)
        self.assertTrue(memory._ssjj_target_lock[1].has_known_bosses)
        self.assertFalse(any(call.kwargs.get('fire') is True for call in session.process_input.combat.call_args_list))
        session.process_input.turn.assert_not_called()

    def test_challenge_session_lock_survives_handoff_and_missing_frames_and_boss_preempts(self):
        client = ClientMath(punch=(0, 0))
        memory = MemoryFrame('challenge', client)
        route = object.__new__(_ProcessRoute)
        route._send = client.collector
        route.combat, route.release_combat, route.cancel_turn = Mock(return_value=True), Mock(), Mock()
        route.turn_cancelled = False
        now = [0.]
        session = Mock(pve=memory.pve, reader=memory.reader, playback_player=None,
                       native_single_owner=True, map_room=(memory.map_id, 1, 4, 40, 5))
        session.process_input = route
        minor = client.enemy(5, 0, 1)
        closer_minor = client.enemy(0, 0, 2)
        boss_a, boss_b = client.enemy(25, 0, 3), client.enemy(-25, 0, 4)
        boss_a.boss = boss_b.boss = True
        def run(enemies):
            memory.enemies = enemies
            session.deadline = now[0] + .22
            def frame(*args, **kwargs):
                client.advance()
                return memory.frame()
            session.aim_frame.side_effect = frame
            with (patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
                  patch.object(challenge, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds))):
                challenge._aim(session, aim_distance=8000)
            stored = vars(memory.reader).get('_ssjj_target_lock')
            self.assertIsNotNone(stored, 'The lock must outlive one _aim invocation')
            return stored[1].identity
        self.assertEqual(run([minor]), 1)
        closer_minor.feet = closer_minor.center = tuple(a + (b-a)*.2 for a,b in zip(client.actor, closer_minor.feet))
        self.assertEqual(run([minor, closer_minor]), 1)
        self.assertEqual(run([closer_minor]), 1)  # one absent frame is not death
        self.assertEqual(run([minor, closer_minor, boss_a]), 3)
        boss_b.feet = boss_b.center = tuple(a + (b-a)*.1 for a,b in zip(client.actor, boss_b.feet))
        self.assertEqual(run([minor, closer_minor, boss_a, boss_b]), 3)
        boss_a.dead = True
        self.assertEqual(run([minor, closer_minor, boss_a, boss_b]), 4)
        boss_b.dead = True
        self.assertEqual(run([minor, closer_minor, boss_a, boss_b]), 2)
        prior_scope_lock = memory.reader._ssjj_target_lock[1]
        session.map_room = (*session.map_room[:-1], 6)
        self.assertEqual(run([minor]), 1)
        self.assertIsNone(prior_scope_lock.identity)
        self.assertFalse(prior_scope_lock.has_known_bosses)

    def test_challenge_uses_actor_nearest_not_camera_nearest_without_distance_filter(self):
        client = ClientMath(punch=(0, 0))
        client.actor, client.position = (0, 0, 0), (100, 0, 0)
        memory = MemoryFrame('challenge', client)
        memory.enemies = [SimpleNamespace(identity=1, boss=False, feet=(110, 10, 0), center=(110, 10, 0)),
                          SimpleNamespace(identity=2, boss=False, feet=(10, 10, 0), center=(10, 10, 0))]
        route = object.__new__(_ProcessRoute)
        route._send = client.collector
        route.combat, route.release_combat, route.cancel_turn = Mock(return_value=True), Mock(), Mock()
        route.turn_cancelled = False
        now = [0.]
        session = Mock(pve=memory.pve, reader=memory.reader, playback_player=None, deadline=.1,
                       native_single_owner=True, map_room=(memory.map_id, 1, 4, 40, 5), process_input=route)
        def frame(*args, **kwargs):
            client.advance()
            result = memory.frame()
            return result if kwargs.get('include_actor_position') else result[:5]
        session.aim_frame.side_effect = frame
        with (patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(challenge, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds))):
            challenge._aim(session)
        self.assertEqual(vars(memory.reader)['_ssjj_target_lock'][1].identity, 2)

    def test_joined_multi_waypoint_native_combat_kills_locked_targets_then_resumes_suffix(self):
        movement = LateNavigation(.035, 720)
        movement.position[1] = 0.
        movement.published = navigation_state(movement.position)
        movement.release = lambda: movement.move()
        client = DelayedCollector(consume_after=3)
        client.position = client.actor = (0., 0., 0.)
        scope = (126002, 1, 4, 40, 5)
        session = SimpleNamespace(playback_player=None, reader=movement, deadline=30.,
                                  native_single_owner=True, map_room=scope, process_input=client.route,
                                  input_guard=Mock(), pve=SimpleNamespace(SnapshotChanged=SnapshotChanged),
                                  player=movement.snapshot_stable)
        enemies, shots, passages, counts = {}, [], [], {1: 0, 2: 0, 3: 0}
        original_wait = movement.wait
        def wait(ms=0):
            original_wait(ms)
            client.view[0] = movement.yaw
            client.advance()
            movement.yaw = client.view[0]
            client.position = client.actor = tuple(movement.snapshot_stable().position)
        movement.wait = wait
        def targets():
            if not enemies:
                return []
            result = [enemies[1]]
            if counts[1] >= 1:
                result.append(enemies[2])  # a closer minor cannot steal the lock
            if counts[1] >= 4:
                result.append(enemies[3])  # boss immediately preempts the minor
            for enemy in result:
                enemy.dead = (enemy.identity == 3 and counts[3] >= 2 or
                              enemy.identity == 1 and counts[1] >= 6 or
                              enemy.identity == 2 and counts[2] >= 2)
            return result
        def frame(*args, **kwargs):
            sample = movement.snapshot_stable()
            position = tuple(sample.position)
            return sample.client_time, position, (movement.yaw, 0.), (-.06, -.06), targets(), position
        def nearby(position, radius, point):
            if not enemies and position[0] >= 1200:
                for identity, delta, boss in ((1, (160, 50, 0), False), (2, (60, 0, 0), False),
                                               (3, (100, 180, 0), True)):
                    feet = tuple(a+b for a,b in zip(position, delta))
                    enemies[identity] = SimpleNamespace(identity=identity, feet=feet, center=feet, boss=boss, dead=False)
            current = targets()
            if any(not enemy.dead for enemy in current):
                return challenge.CombatObservation(frame(), movement.now)
            return None
        def fire(**kwargs):
            if kwargs.get('fire'):
                identity = movement._ssjj_target_lock[1].identity
                self.assertIsNotNone(identity)
                target = enemies[identity]
                self.assertFalse(target.dead)
                if not shots:
                    self.assertLess(client.ray_error(target.feet), .75)
                # A live in-range successor renews the held button while the view turns.
                if counts[1] >= 4 and counts[3] < 2:
                    self.assertEqual(identity, 3)
                shots.append((identity, counts[1] >= 1, tuple(movement.position)))
                counts[identity] += 1
            return True
        client.route.combat.side_effect = fire
        session.aim_frame, session.nearby_frame = frame, nearby
        route = navigation.Route(126002, [(0, 0, 0), (1000, 0, 0), (2000, 0, 0), (3000, 0, 0)])
        with (patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now),
              patch.object(challenge, 'monotonic', side_effect=lambda: movement.now),
              patch.object(challenge, 'sleep', side_effect=lambda seconds: movement.wait(ms=seconds*1000))):
            result = challenge.follow_combat_route(
                movement, route, session=session, start_index=1, engage_distance=500, aim_distance=8000,
                continuous_walk=True, follow_corners_in_motion=True, advance_past_corners=True,
                planar_arrival=True, planar_arrival_algorithm='dijkstra', pace_steep_descents=False,
                align_initial_pitch=False,
                on_progress=lambda sample,index: passages.append((index, sample.position)) or (sample,index))
        order = [identity for i,(identity,_,_) in enumerate(shots) if i == 0 or identity != shots[i-1][0]]
        self.assertEqual(order, [1, 3, 2, 1])  # boss death reselects the nearest surviving minor
        self.assertTrue(any(identity == 1 and closer for identity,closer,_ in shots))
        self.assertTrue(all(enemy.dead for enemy in enemies.values()))
        self.assertLess(math.dist(result.position, route.points[-1]), 50)
        self.assertTrue(any(index == 2 and position[0] < 1200 for index,position in passages))
        self.assertTrue(any(index == 3 and position[0] > 2000 for index,position in passages))
        self.assertGreater(movement.position[0], max(position[0] for _,_,position in shots) + 1000)

    def test_boss_preemption_releases_aligned_minor_fire_before_the_boss_turn(self):
        client = DelayedCollector(consume_after=0)
        memory = MemoryFrame('challenge', client)
        minor, boss = client.enemy(0, 0, 1), client.enemy(-35, 0, 2)
        boss.boss = True
        now, shots = [0.], []
        session = Mock(pve=memory.pve, playback_player=None, reader=memory.reader, deadline=.5,
                       native_single_owner=True, map_room=(memory.map_id, 1, 4, 40, 5), process_input=client.route)
        def combat(**kwargs):
            if kwargs.get('fire'):
                shots.append((client.tick, client.ray_error(boss.feet)))
            return True
        client.route.combat.side_effect = combat
        def frame(*args, **kwargs):
            client.advance()
            memory.enemies = [minor] if client.tick < 3 else [minor, boss]
            return memory.frame()
        session.aim_frame.side_effect = frame
        with (patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(challenge, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds))):
            challenge._aim(session, aim_distance=8000)
        self.assertTrue(any(tick < 3 for tick, _ in shots))
        self.assertTrue(any(tick > 3 for tick, _ in shots))
        self.assertTrue(all(error < .75 for tick, error in shots if tick >= 3), shots)
        self.assertEqual(len(client.commands), 1)
        self.assertEqual(memory.reader._ssjj_target_lock[1].identity, 2)

    def test_boss_preemption_waits_for_consumed_minor_turn_and_never_replays_it(self):
        for consume_after in (0, 3):
            with self.subTest(consume_after=consume_after):
                client = DelayedCollector(consume_after=consume_after)
                memory = MemoryFrame('challenge', client)
                minor, boss = client.enemy(35, 0, 1), client.enemy(-35, 0, 2)
                boss.boss = True
                now, shots = [0.], []
                session = Mock(pve=memory.pve, playback_player=None, reader=memory.reader, deadline=.7,
                               native_single_owner=True, map_room=(memory.map_id, 1, 4, 40, 5), process_input=client.route)
                def combat(**kwargs):
                    if kwargs.get('fire'):
                        shots.append((client.tick, client.ray_error(boss.feet)))
                    return True
                client.route.combat.side_effect = combat
                def frame(*args, **kwargs):
                    client.advance()
                    memory.enemies = [minor] if client.tick < 3 else [minor, boss]
                    return memory.frame()
                session.aim_frame.side_effect = frame
                with (patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
                      patch.object(challenge, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds))):
                    challenge._aim(session, aim_distance=8000)
                self.assertEqual(memory.reader._ssjj_target_lock[1].identity, 2)
                self.assertLess(client.ray_error(boss.feet), .75)
                self.assertEqual(len(client.commands), 2)
                self.assertEqual(client.applied, [1, 2] if consume_after == 0 else [2])
                self.assertTrue(any(tick >= 3 for tick, _ in shots))
                self.assertTrue(all(error < .75 for tick, error in shots if tick >= 3), shots)

    def test_consumed_and_unconsumed_native_turns_wait_for_delayed_camera_feedback(self):
        for consume_after in (0, 3):
            with self.subTest(consume_after=consume_after):
                client = DelayedCollector(consume_after=consume_after)
                memory = MemoryFrame('challenge', client)
                memory.enemies = [client.enemy(35, -20)]
                target = memory.enemies[0]
                now = [0.]
                session = Mock(pve=memory.pve, playback_player=None, reader=memory.reader,
                               deadline=1., native_single_owner=True, map_room=(memory.map_id, 1, 4, 40, 5))
                session.process_input = client.route
                def frame(*args, **kwargs):
                    client.advance()
                    if client.tick > 30:
                        memory.enemies = []
                    return memory.frame()
                session.aim_frame.side_effect = frame
                with (patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
                      patch.object(challenge, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds))):
                    challenge._aim(session, engage_distance=5000, aim_distance=8000)
                self.assertLess(client.ray_error(target.feet), .75)
                self.assertEqual(len(client.commands), 1)
                self.assertEqual(client.applied, [1])

    def test_thirty_enemy_frame_stays_inside_fire_lease_at_recorded_memory_call_cost(self):
        memory = EnemyMemory(30)
        before = memory.kernel.calls
        map_id, enemies = pve_reader.read_enemies(memory, include_centers=True, include_feet=True)
        calls = memory.kernel.calls - before
        self.assertEqual((map_id, len(enemies)), (100001, 30))
        # Actual recorded 30-bot frame: 194ms median / 5408 baseline RPM calls.
        # A per-call cost replay preserves the 180ms safety lease unchanged.
        self.assertLess(calls * (.194 / 5408), challenge.AIM_LEASE)
        self.assertEqual(sum(enemy.boss for enemy in enemies), 1)

    def test_enemy_sampler_keeps_explicit_death_evidence_out_of_default_live_counts(self):
        memory = EnemyMemory(3)
        from ssjj_memory_plugin.ssjj_state import SnapshotChanged as ActualSnapshotChanged
        shared = memory.ptr(memory.static(memory.contexts))
        entities, _ = pve_reader.context_entities(memory, shared, 'player')
        current = memory.ptr(memory.field(pve_reader.component_map(memory, entities[0])['BasicInfoComponent'], 'Current'))
        memory.value(current, '_isDead', '<?', True, nullable=True)
        try:
            _, all_enemies = pve_reader.read_enemies(memory, include_feet=True, include_dead=True)
        except TypeError as error:
            self.fail(f'The aim sampler discarded death evidence: {error}')
        self.assertEqual([(enemy.identity, enemy.dead) for enemy in all_enemies], [(1, True), (2, False), (3, False)])
        counts = pve_reader.read_enemy_counts(memory)
        self.assertEqual((counts.mobs, counts.bosses), (1, 1))

    def test_confirmed_death_survives_removal_during_failed_sample_but_not_a_new_battle(self):
        memory = EnemyMemory(3)
        shared = memory.ptr(memory.static(memory.contexts))
        entities, _ = pve_reader.context_entities(memory, shared, 'player')
        basic = pve_reader.component_map(memory, entities[0])['BasicInfoComponent']
        current = memory.ptr(memory.field(basic, 'Current'))
        memory.value(current, '_isDead', '<?', True, nullable=True)
        context = memory.ptr(memory.field(shared, '<player>k__BackingField'))
        collection = memory.ptr(memory.field(context, '_entities'))
        slots = memory.ptr(memory.field(collection, '_slots'))
        original, removed = memory.read, []

        def remove_after_read(address, size):
            data = original(address, size)
            if not removed and address <= current + 60 < address + size:
                removed.append(True)
                memory.value(collection, '_version', '<I', 2)
                memory.value(entities[0], '_isEnabled', '<?', False)
                memory.put(slots + 32, '<i', -1)
                memory.put(slots + 40, '<Q', 0)
            return data

        memory.read = remove_after_read
        scope = (100001, shared, 4, 40, 5)
        try:
            with self.assertRaises(pve_reader.SnapshotChanged):
                pve_reader.read_enemies(memory, include_feet=True, include_dead=True, death_scope=scope)
            _, current_frame = pve_reader.read_enemies(memory, include_feet=True, include_dead=True, death_scope=scope)
        except TypeError as error:
            self.fail(f'A completed death observation was discarded: {error}')
        self.assertIn((1, True), [(enemy.identity, enemy.dead) for enemy in current_frame])
        _, new_round = pve_reader.read_enemies(
            memory, include_feet=True, include_dead=True, death_scope=(*scope[:-1], 6))
        self.assertNotIn(1, [enemy.identity for enemy in new_round])

    def test_late_feedback_multi_waypoint_walk_does_not_oscillate_across_the_line(self):
        route = navigation.Route(126002, [(0, 0, 0), (1000, 0, 0), (2000, 0, 0), (3000, 0, 0)])
        for interval, speed in ((.18, 1200), (.25, 720), (.25, 1200)):
            with self.subTest(interval=interval, speed=speed):
                movement = LateNavigation(interval, speed)
                with patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now):
                    try:
                        result = navigation.follow_navigation_route(
                            movement, route, reader=movement, full_turns=True, continuous_walk=True,
                            follow_corners_in_motion=True, advance_past_corners=True,
                            planar_arrival=True, planar_arrival_algorithm='dijkstra', pace_steep_descents=False,
                            align_initial_pitch=False)
                    except navigation.RouteBlocked as error:
                        self.fail(f'Late feedback lost an unobstructed straight route: {error}')
                offsets = [point[1] for point in movement.samples if 300 < point[0] < 2500 and abs(point[1]) > 5]
                crossings = sum(a * b < 0 for a, b in zip(offsets, offsets[1:]))
                self.assertLessEqual(crossings, 1)
                self.assertLess(math.dist(result.position, route.points[-1]), 50)
                self.assertFalse(any(300 < point[0] < 2500 for point in movement.release_positions))

    def test_oracle_matches_actual_client_csharp_fixed_vectors(self):
        # Compiled ComputeRotate/CameraFunction/AnglesToVector output, not aim_error output.
        client = ClientMath(yaw=179, punch=(8, 3))
        client.collector([], -100, 10, 150)
        client.advance()
        self.assertEqual(client.view[0], -175)
        self.assertAlmostEqual(client.view[1], .6)
        for actual, expected in zip(client.forward(client.rendered),
                                    (-.9724473681378859, -.22450716484680849, .06279051786812216)):
            self.assertAlmostEqual(actual, expected, places=7)
        for reversal, expected in ((0, .0600000024), (1, -.0600000024)):
            client = ClientMath(punch=(0, 0), reversal=reversal)
            client.collector([], 0, 1, 150)
            client.advance()
            self.assertAlmostEqual(client.view[1], expected, places=7)

    def test_production_readers_use_rendered_camera_pose_not_pre_recoil_input(self):
        for kind in ('generic', 'challenge', 'mojin'):
            with self.subTest(kind=kind):
                client = ClientMath(yaw=5, pitch=-3, punch=(8, 75), shake=(-2, 4))
                frame = MemoryFrame(kind, client).frame()
                self.assertEqual(frame[1], client.position)
                self.assertEqual(frame[2], (11, 76))
                self.assertNotEqual(frame[1], client.actor)

    def test_collector_count_gain_has_same_contract_for_both_raw_modes_and_reversal(self):
        for kind in ('generic', 'challenge', 'mojin'):
            for raw in (0, 1):
                for reversal in (0, 1):
                    for fov in (90, 45):
                        with self.subTest(kind=kind, raw=raw, reversal=reversal, fov=fov):
                            frame = MemoryFrame(kind, ClientMath(reversal=reversal, fov=fov), raw=raw).frame()
                            expected = .06 * fov / 90
                            self.assertAlmostEqual(frame[3][0], -expected)
                            self.assertAlmostEqual(frame[3][1], expected if reversal else -expected)

    def test_camera_pose_is_sampled_after_enemy_read_instead_of_using_stale_input(self):
        for kind in ('generic', 'challenge', 'mojin'):
            with self.subTest(kind=kind):
                client = ClientMath()
                memory = MemoryFrame(kind, client)

                def changed(*args, **kwargs):
                    client.punch[1] += 7
                    return memory.map_id, memory.enemies

                memory.pve.read_enemies = memory.pve.read_enemy_feet = changed
                frame = memory.frame()
                self.assertEqual(frame[2], client.rendered)

    def replay(self, kind, *, desired=(0, 0), input_angles=(0, 0), punch=(0, 75), reversal=0, raw=0):
        client = ClientMath(yaw=input_angles[0], pitch=input_angles[1], punch=punch, reversal=reversal)
        memory = MemoryFrame(kind, client, raw=raw)
        memory.enemies = [client.enemy(*desired)]
        target = memory.enemies[0]
        route = object.__new__(_ProcessRoute)
        route._send = client.collector
        route.combat, route.release_combat, route.cancel_turn = Mock(return_value=True), Mock(), Mock()
        route.turn_cancelled = False
        now = [0.]
        session = Mock(pve=memory.pve, reader=memory.reader, playback_player=None, deadline=.5, native_single_owner=True,
                       map_room=(memory.map_id, 1, 4, 40, 5))
        session.process_input = route

        def frame(*args, **kwargs):
            client.advance()
            if client.tick >= 15:
                memory.enemies = []
            return memory.frame()

        session.aim_frame.side_effect = frame
        with (patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(challenge, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds))):
            result = challenge._aim(session, engage_distance=5000, aim_distance=8000)
        return client, target, result

    def test_actual_native_aim_loop_converges_to_rendered_target_instead_of_the_sky(self):
        cases = [((0, 0), (0, 0), (0, 75)), ((35, -20), (0, 0), (0, 60)),
                 ((-35, 25), (0, 0), (0, -50)), ((-179, 0), (179, 0), (8, 3)),
                 ((1, 0), (359, 0), (0, 0)), ((0, -85), (0, 90), (0, 0)),
                 ((0, 85), (0, -90), (0, 0))]
        for kind in ('generic', 'challenge', 'mojin'):
            for desired, input_angles, punch in cases:
                for reversal in (0, 1):
                    for raw in (0, 1):
                        with self.subTest(kind=kind, desired=desired, input=input_angles,
                                          punch=punch, reversal=reversal, raw=raw):
                            client, target, result = self.replay(
                                kind, desired=desired, input_angles=input_angles, punch=punch,
                                reversal=reversal, raw=raw)
                            self.assertLess(client.ray_error(target.feet), .75)
                            self.assertGreaterEqual(result['turns_observed'], 1)
                            self.assertTrue(all(lease == 150 for _, _, lease in client.commands))
