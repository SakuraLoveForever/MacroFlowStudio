from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from macroflow.execution.zeustool_native_runner import NativeAutorouteRuntime, NativeBattleDriver


class NativeBoostTapTests(TestCase):
    def test_observe_consumed_boost_without_switching_or_inventing_a_binding(self):
        from macroflow.execution.ssjj_boost_scheduler import SkillCooldown, WeaponCooldownSnapshot, WeaponSlotCooldown
        driver = NativeBattleDriver(Mock(), {'map_ids': [100001]})
        driver.session = SimpleNamespace(map_id=100001)
        driver.channel = Mock()
        driver.runtime = NativeAutorouteRuntime(driver, map_ids=[100001])
        driver.configure_boost('3e', 50, 20, cooldown_driven=False)
        driver.channel.queue_key.side_effect = [1, 2, 3]
        driver.channel.queued_key_status.return_value = 'applied'

        def snap(tick, remaining):
            return WeaponCooldownSnapshot(100001, tick, current_slot=3,
                weapon_slots={3: WeaponSlotCooldown(3, 333)},
                skills=(SkillCooldown(106, 11, 91, 12000, remaining),))

        driver._read_weapon_cooldowns = Mock(side_effect=[snap(10, 0), snap(20, 11900)])
        for now in (0, .1, .16, .2, .26, .3):
            driver.tick_boost(now)
        self.assertEqual(driver.channel.queue_key.call_args_list, [call(51), call(69), call(49)])
        self.assertEqual(driver.boost_cycles, 1)
        self.assertEqual(driver._read_weapon_cooldowns.call_count, 2)
        messages = [c.args[0] for c in driver.player._log_event.call_args_list]
        self.assertTrue(any('3槽' in m and '333' in m and 'E' in m and '候选' in m and '11900' in m for m in messages))
        self.assertIsNone(driver.boost_scheduler.last_snapshot)

    def test_report_each_equipped_slot_without_sharing_global_cooldowns(self):
        from macroflow.execution.ssjj_boost_scheduler import (
            SkillCooldown, WeaponCooldownSnapshot, WeaponSlotCooldown, WeaponSkillCooldown)
        driver = NativeBattleDriver(Mock(), {'map_ids': [100001]})
        driver.session = SimpleNamespace(map_id=100001)
        slots = {n: WeaponSlotCooldown(n, 100+n) for n in range(1, 7)}
        bindings = tuple(WeaponSkillCooldown(n, 100+n, 'e', SkillCooldown(106, 11, n, 12000, 900*n))
                         for n in slots)
        for n in slots:
            driver._read_weapon_cooldowns = Mock(side_effect=[
                WeaponCooldownSnapshot(100001, tick, current_slot=n, weapon_slots=slots, weapon_skills=bindings)
                for tick in (10, 20)])
            driver._observe_boost_key(ord('E'))
            driver._observe_boost_key(ord('1'))
            driver.player._log_event.assert_called_with(f'技能冷却：{n}槽 装备{100+n} E 剩余 {900*n} ms')

    def test_cooldown_probe_rejects_stale_conflicting_or_unrelated_samples(self):
        from dataclasses import replace
        from macroflow.execution.ssjj_boost_scheduler import SkillCooldown, WeaponCooldownSnapshot, WeaponSlotCooldown
        skill = SkillCooldown(106, 11, 91, 12000, 0)
        cooling = replace(skill, current_cd_ms=5000)
        before = WeaponCooldownSnapshot(100001, 10, current_slot=2,
            weapon_slots={2: WeaponSlotCooldown(2, 222)}, skills=(skill,))
        after = replace(before, client_time=11, skills=(cooling,))
        for label, frame in (
            ('read failed', None), ('expired', after), ('same tick', replace(after, client_time=10)),
            ('new map', replace(after, map_id=100002)), ('other slot', replace(after, current_slot=1)),
            ('other equipment', replace(after, weapon_slots={2: WeaponSlotCooldown(2, 223)})),
            ('duplicate', replace(after, skills=(cooling, cooling))),
            ('unchanged', replace(before, client_time=11)),
        ):
            with self.subTest(label=label):
                driver = NativeBattleDriver(Mock(), {'map_ids': [100001]})
                driver.session = SimpleNamespace(map_id=100001)
                driver._read_weapon_cooldowns = Mock(side_effect=[before, frame])
                driver._observe_boost_key(ord('V'))
                if label == 'expired':
                    driver.boost_pending = 1
                driver._observe_boost_key(ord('1'))
                driver.player._log_event.assert_not_called()
                self.assertIsNone(driver._boost_probe)

    def test_shared_cancel_retries_only_unconsumed_key_and_does_not_complete_cycle(self):
        driver = NativeBattleDriver(Mock(), {'map_ids': [100001]})
        driver.session = SimpleNamespace(map_id=100001)
        driver.channel = Mock()
        driver.runtime = NativeAutorouteRuntime(driver, map_ids=[100001])
        driver.configure_boost('3e', 50, 20)
        driver.channel.queue_key.side_effect = [1, 2, 3, 4]
        driver.tick_boost(0)
        driver.channel.queued_key_status.return_value = 'cancelled'
        driver.tick_boost(.1)
        self.assertEqual(driver.channel.queue_key.call_args_list, [call(51)] * 2)
        self.assertEqual(driver.boost_pending, 2)
        self.assertTrue(driver.combat.actions_blocked)
        self.assertEqual(driver.boost_cycles, 0)
        driver.channel.queued_key_status.return_value = 'applied'
        driver.tick_boost(.2)
        driver.tick_boost(.249)
        self.assertEqual(driver.channel.queue_key.call_count, 2)
        driver.tick_boost(.251)
        driver.channel.queue_key.assert_called_with(69)
        self.assertEqual(driver.boost_pending, 3)
        self.assertTrue(driver.combat.actions_blocked)
        driver.tick_boost(.3)
        driver.tick_boost(.351)
        driver.channel.queue_key.assert_called_with(49)
        self.assertEqual(driver.boost_cycles, 0)
        driver.tick_boost(.4)
        self.assertEqual(driver.boost_cycles, 1)
        self.assertFalse(driver.combat.actions_blocked)
        self.assertEqual(driver.boost._ready_at[0], 20.4)

    def test_waits_for_actual_collect_before_key_interval_and_final_completion(self):
        driver = NativeBattleDriver(Mock(), {'map_ids': [100001]})
        driver.session = SimpleNamespace(map_id=100001)
        driver.channel = Mock()
        driver.runtime = NativeAutorouteRuntime(driver, map_ids=[100001])
        driver.configure_boost('2v', 50, 20)
        now = 0
        queued = []
        driver.channel.queue_key.side_effect = lambda key: queued.append((key, now)) or len(queued)
        driver.channel.queued_key_status.return_value = 'queued'
        for now in (0, .01, .09):
            driver.tick_boost(now)
            self.assertTrue(driver.combat.actions_blocked)
        self.assertEqual(queued, [(50, 0)])
        driver.channel.queued_key_status.return_value = 'applied'
        now = .1
        driver.tick_boost(now)
        now = .149
        driver.tick_boost(now)
        self.assertEqual(len(queued), 1)
        now = .151
        driver.tick_boost(now)
        self.assertEqual(queued, [(50, 0), (86, .151)])
        driver.channel.queued_key_status.return_value = 'queued'
        driver.tick_boost(.29)
        self.assertTrue(driver.combat.actions_blocked)
        self.assertEqual(driver.boost_cycles, 0)
        driver.channel.queued_key_status.return_value = 'applied'
        driver.tick_boost(.3)
        now = .351
        driver.tick_boost(now)
        self.assertEqual(queued[-1], (49, .351))
        self.assertEqual(driver.boost_cycles, 0)
        driver.tick_boost(.4)
        self.assertFalse(driver.combat.actions_blocked)
        self.assertEqual(driver.boost_cycles, 1)
        self.assertEqual(driver.boost._ready_at[0], 20.4)

    def test_process_input_queues_a_press_without_down_up_or_waiting(self):
        from macroflow.execution.ssjj_rift_input import _ProcessRoute
        channel = _ProcessRoute(Mock(paused=False), Mock(), 100001, Mock(), Mock(), Mock())
        channel.checkpoint = Mock()
        channel._exports = Mock()
        channel._exports.queue_user_key.return_value = {'accepted': True, 'id': 1}
        with patch('macroflow.execution.ssjj_rift_input.frida_native_deadline', return_value=__import__('contextlib').nullcontext()):
            self.assertEqual(channel.queue_key(51), 1)
        channel._exports.queue_user_key.assert_called_once_with('Three', 1)
        channel._exports.set_user_key.assert_not_called()

    def test_loop_uses_integer_seconds_and_queues_each_key_once_without_timer(self):
        driver = NativeBattleDriver(Mock(), {'map_ids': [100001]})
        driver.session = SimpleNamespace(map_id=100001)
        driver.channel = Mock()
        driver.runtime = NativeAutorouteRuntime(driver, map_ids=[100001])
        driver.configure_boost('2v4v2e3e4e', 50, 20)
        events = []
        now = 0
        driver.channel.queue_key.side_effect = lambda key: events.append((key, now)) or len(events)
        driver.channel.queued_key_status.return_value = 'applied'
        with patch('macroflow.execution.mojin_combat.Timer', side_effect=AssertionError('unexpected Timer')):
            for millisecond in range(1001):
                now = millisecond / 1000
                driver.tick_boost(now)
                if driver.boost_cycles:
                    break
            self.assertEqual([key for key, _ in events], [50, 86, 52, 86, 50, 69, 51, 69, 52, 69, 49])
            for (_, before), (_, after) in zip(events, events[1:]):
                self.assertGreaterEqual(after - before, .05)
            self.assertEqual(driver.boost_cycles, 1)
            self.assertEqual(driver.boost_loop_seconds, 20)
            resume = driver.boost._ready_at[0]
            driver.tick_boost(resume - .001)
            self.assertEqual(len(events), 11)
            driver.tick_boost(resume)
            self.assertEqual(len(events), 12)
        driver.channel.key.assert_not_called()
        for invalid in (20.5, True, -1, '20'):
            with self.assertRaises(ValueError):
                driver.configure_boost('2', 50, invalid)

    def test_native_collector_consumes_one_queued_press_per_frame_and_release_clears_pending(self):
        root = Path(__file__).resolve().parents[1]
        fixture = (root / 'tests/fixtures/ssjj_workspace_input.cjs').read_text('utf-8')
        probe = """
const beforeTaps = enqueued.length;
let requestId = 0;
const queueTap = name => agent.queueUserKey(name, ++requestId);
const firstTap = queueTap('Three').id;
assert.equal(agent.queuedKeyStatus().id, firstTap);
assert.equal(agent.queuedKeyStatus().state, 'queued');
agent.setUserKey('Three', false);
frame();
assert.equal(agent.queuedKeyStatus().id, firstTap);
assert.equal(agent.queuedKeyStatus().state, 'applied');
assert.deepEqual(enqueued.slice(beforeTaps), [51]);
frame(); frame();
assert.equal(enqueued.length, beforeTaps + 1);
queueTap('E'); queueTap('E');
frame(); assert.equal(enqueued.length, beforeTaps + 2);
frame(); assert.equal(enqueued.length, beforeTaps + 3);
frame(); assert.equal(enqueued.length, beforeTaps + 3);
const cancelledTap = queueTap('C').id;
agent.releaseUserKeys();
assert.equal(agent.queuedKeyStatus().id, cancelledTap);
assert.equal(agent.queuedKeyStatus().state, 'cancelled');
frame();
assert.equal(enqueued.length, beforeTaps + 3);
queueTap('V'); time += 151; frame();
assert.equal(enqueued.length, beforeTaps + 3);
assert.equal(agent.queuedKeyStatus().state, 'expired');
"""
        fixture = fixture.replace("agent.setUserKey('P', true);", probe + "agent.setUserKey('P', true);")
        temporary = root / '.tmp/game-difficulty-routes-20261126'
        temporary.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=temporary) as folder:
            path = Path(folder) / 'boost-taps.cjs'
            path.write_text(fixture, encoding='utf-8')
            result = subprocess.run([shutil.which('node'), str(path), 'src/macroflow/execution/ssjj_rift_input.js'],
                                    cwd=root, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_native_driver_consumes_every_saved_point_without_goal_attack(self):
        driver = NativeBattleDriver(Mock(), {'map_ids': [100001]})
        points = ((0, 0, 10), (100, 0, 10), (100, 100, 10))
        current = [points[0]]
        driver.runtime = SimpleNamespace(generation=1, result={})
        driver.session = SimpleNamespace(map_id=100001,
                                         player=lambda: SimpleNamespace(position=current[0], on_ground=True))
        driver._combat = Mock()
        driver._check = Mock(return_value=False)
        driver.battle = Mock()
        visited = []

        def plan(start, goal, *args, **options):
            from macroflow.execution.ssjj_navigation_planner import _HANDPICKED_ROUTE
            points = _HANDPICKED_ROUTE.get()(100001, start, goal, lambda request: {'points': list(request['walkingLink'])})
            visited.append(goal)
            return points

        def walk(points, *args, on_progress, **kwargs):
            for index, position in enumerate(points):
                current[0] = position
                on_progress(driver.session.player(), index)

        driver.battle._plan_bound_leg.side_effect = plan
        driver._walk_navigation_points = walk
        saved = {'type': 'ssjj_mojin_navigate', 'map_id': 100001, 'route_slot': 2,
                 'target': [], 'node_target': None, 'network_nodes': list(map(list, points)),
                 'network_edges': [[0, 1], [1, 2]]}
        with patch('tools.ssjj_challenge_battle._aim') as aim:
            result = driver.navigate(saved)
        self.assertEqual(visited, list(points))
        self.assertTrue(result['arrived'])
        aim.assert_not_called()
