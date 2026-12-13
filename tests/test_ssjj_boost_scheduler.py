"""Tests for cooldown-driven background buff scheduling and readonly CD reading."""
from types import SimpleNamespace
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import zeustool_native_runner as runner
from macroflow.execution.ssjj_boost_scheduler import (
    CooldownBoostScheduler, SkillCooldown, WeaponCooldownSnapshot, WeaponSlotCooldown, WeaponSkillCooldown,
    parse_boost_steps, slot_skill_ready, slot_skill_remaining_ms,
)


def skill_snapshot(**values):
    """Fixture explicitly binds its former global skill to slot 3 E."""
    skills = values.get('skills', ())
    values['weapon_slots'] = {3: WeaponSlotCooldown(slot=3, weapon_id=300)}
    values['weapon_skills'] = tuple(WeaponSkillCooldown(3, 300, 'e', skill) for skill in skills)
    return WeaponCooldownSnapshot(**values)


class BoostSchedulerTests(TestCase):
    def independent_snapshot(self):
        return WeaponCooldownSnapshot(map_id=1, client_time=1, current_slot=1,
            weapon_slots={slot: WeaponSlotCooldown(slot, slot * 100) for slot in (1, 2, 3)},
            weapon_skills=(
                WeaponSkillCooldown(1, 100, 'e', SkillCooldown(106, 11, 10, 8000, 4500)),
                WeaponSkillCooldown(2, 200, 'e', SkillCooldown(106, 11, 20, 6000, 2000)),
                WeaponSkillCooldown(3, 300, 'e', SkillCooldown(106, 11, 30, 3000, 0)),
                WeaponSkillCooldown(3, 300, 'v', SkillCooldown(106, 11, 31, 3000, 700))))

    def test_each_slot_and_key_retains_its_own_remaining_cooldown(self):
        snap = self.independent_snapshot()
        self.assertEqual([slot_skill_remaining_ms(snap, slot) for slot in (1, 2, 3)], [4500, 2000, 0])
        self.assertEqual([slot_skill_ready(snap, slot) for slot in (1, 2, 3)], [False, False, True])
        self.assertEqual(slot_skill_remaining_ms(snap, 3, key='v'), 700)
        self.assertIsNone(slot_skill_ready(snap, 3, key='f'))
        self.assertIsNone(slot_skill_ready(snap, 3, skill_type=999))

    def test_global_skill_charge_and_type_equal_to_slot_do_not_identify_e(self):
        snap = WeaponCooldownSnapshot(map_id=1, client_time=1,
            skills=(SkillCooldown(106, 11, 10, 8000, 0), SkillCooldown(1, 6, 11, 8000, 0)),
            weapon_slots={1: WeaponSlotCooldown(1, 100, power=100, max_power=100)})
        for slot in (1, 2, 3):
            self.assertIsNone(slot_skill_ready(snap, slot))
            self.assertIsNone(slot_skill_remaining_ms(snap, slot))
        sched = CooldownBoostScheduler('1e3e', read_cooldowns=lambda: snap)
        self.assertEqual(sched.ready_steps(0, fallback_ready_at=100), ())
        # Unknown telemetry may use the explicitly timed fallback, not real-CD readiness.
        self.assertEqual(''.join(s.key for s in sched.ready_steps(100, fallback_ready_at=100)), '1e3e1')

    def test_missing_conflicting_or_replaced_weapon_bindings_are_unknown(self):
        snap = self.independent_snapshot()
        for invalid in (
                replace(snap, weapon_slots=None),
                replace(snap, weapon_slots={3: WeaponSlotCooldown(3, 999)}),
                replace(snap, weapon_slots={3: WeaponSlotCooldown(3, 0)},
                        weapon_skills=(WeaponSkillCooldown(3, 0, 'e', SkillCooldown(106, 11, 30, 3000, 0)),)),
                replace(snap, weapon_slots={3: WeaponSlotCooldown(2, 300)}),
                replace(snap, weapon_skills=()),
                replace(snap, weapon_skills=(*snap.weapon_skills, snap.weapon_skills[2]))):
            with self.subTest(invalid=invalid):
                self.assertIsNone(slot_skill_ready(invalid, 3))

    def test_numeric_only_repeated_slot_and_leading_unbound_keys_keep_configuration(self):
        snap = self.independent_snapshot()
        for keys, before, due in [('23', '', '231'), ('3e3e', '3e3e1', '3e3e1'),
                                  ('e3e', '3e1', 'e3e1')]:
            with self.subTest(keys=keys):
                sched = CooldownBoostScheduler(keys, read_cooldowns=lambda: snap)
                self.assertEqual(''.join(s.key for s in sched.ready_steps(0, fallback_ready_at=10)), before)
                self.assertEqual(''.join(s.key for s in sched.ready_steps(10, fallback_ready_at=10)), due)

    def test_mixed_keys_on_same_slot_do_not_release_each_other(self):
        snap = self.independent_snapshot()
        sched = CooldownBoostScheduler('1e2e3v3e', read_cooldowns=lambda: snap)
        self.assertEqual(''.join(s.key for s in sched.ready_steps(100, fallback_ready_at=0)), '3e1')
        snap = replace(snap, weapon_skills=tuple(replace(binding,
            cooldown=replace(binding.cooldown, current_cd_ms=0)) if binding.key == 'v' else binding
            for binding in snap.weapon_skills))
        self.assertEqual(''.join(s.key for s in sched.ready_steps(101, fallback_ready_at=0)), '3v3e1')

    def test_other_slot_or_key_cooldown_cannot_bypass_retrigger_guard(self):
        snap = [self.independent_snapshot()]
        sched = CooldownBoostScheduler('3e', read_cooldowns=lambda: snap[0])
        self.assertTrue(sched.ready_steps(0, fallback_ready_at=100))
        sched.on_cycle_complete(.1)
        # Slots 1/2 and slot 3 V are cooling, but slot 3 E has not shown a cooldown.
        self.assertEqual(sched.ready_steps(.3, fallback_ready_at=0), ())
        snap[0] = replace(snap[0], weapon_skills=tuple(replace(binding,
            cooldown=replace(binding.cooldown, current_cd_ms=100)) if binding.slot == 3 and binding.key == 'e'
            else binding for binding in snap[0].weapon_skills))
        self.assertEqual(sched.ready_steps(.5, fallback_ready_at=0), ())
        snap[0] = self.independent_snapshot()
        self.assertTrue(sched.ready_steps(.7, fallback_ready_at=100))

    def test_failed_or_missing_poll_cannot_reuse_old_ready_binding(self):
        snap = self.independent_snapshot()
        read = Mock(side_effect=[snap, None, RuntimeError('read failed')])
        sched = CooldownBoostScheduler('3e', read_cooldowns=read)
        self.assertTrue(sched.ready_steps(0, fallback_ready_at=100))
        self.assertEqual(sched.ready_steps(1, fallback_ready_at=100), ())
        self.assertEqual(sched.ready_steps(2, fallback_ready_at=100), ())

    def test_fixed_interval_does_not_poll_or_require_skill_bindings(self):
        read = Mock(side_effect=AssertionError('fixed mode must not poll'))
        sched = CooldownBoostScheduler('3e', cooldown_driven=False, read_cooldowns=read)
        self.assertEqual(sched.ready_steps(19, fallback_ready_at=20), ())
        self.assertEqual(''.join(s.key for s in sched.ready_steps(20, fallback_ready_at=20)), '3e1')
        self.assertEqual(sched.on_cycle_complete(20), 40)
        read.assert_not_called()

    def test_parse_boost_steps_tracks_slot_tags_and_returns_primary(self):
        steps = parse_boost_steps('2v3e')
        self.assertEqual([(s.key, s.weapon_slot) for s in steps], [
            ('2', 2), ('v', 2), ('3', 3), ('e', 3), ('1', 1),
        ])
        self.assertEqual(parse_boost_steps(''), ())

    def test_scheduler_waits_for_real_cooldown_and_triggers_when_zero(self):
        snap = [skill_snapshot(
            map_id=100001, client_time=100, current_slot=1,
            skills=(SkillCooldown(skill_type=106, kind=11, skill_id=1, cd_ms=12000, current_cd_ms=4500),),
        )]
        sched = CooldownBoostScheduler('3e', 100, 20, read_cooldowns=lambda: snap[0])
        # Past fallback=20s? First check before fallback should be blocked while CD > 0 even after 25s!
        self.assertEqual(sched.ready_steps(25.0, fallback_ready_at=20.0), ())
        # As soon as background CD drops to 0 (even at t=12s < fallback=20s), triggers immediately!
        snap[0] = skill_snapshot(
            map_id=100001, client_time=200, current_slot=1,
            skills=(SkillCooldown(skill_type=106, kind=11, skill_id=1, cd_ms=12000, current_cd_ms=0),),
        )
        steps = sched.ready_steps(25.2, fallback_ready_at=50.0)
        self.assertEqual([s.key for s in steps], ['3', 'e', '1'])

    def test_scheduler_filters_selective_weapon_slots_by_charge_readiness(self):
        snap = WeaponCooldownSnapshot(
            map_id=100001, client_time=100, current_slot=1,
            weapon_slots={
                2: WeaponSlotCooldown(slot=2, weapon_id=200, power=40, max_power=100),
                3: WeaponSlotCooldown(slot=3, weapon_id=300, power=100, max_power=100),
            },
            weapon_skills=tuple(WeaponSkillCooldown(slot, slot * 100, 'e', SkillCooldown(106, 11, slot, 1000, 0))
                                for slot in (2, 3)),
        )
        sched = CooldownBoostScheduler('2e3e', 100, 20, read_cooldowns=lambda: snap)
        steps = sched.ready_steps(5.0, fallback_ready_at=20.0)
        # Only slot 3 is ready; skips unnecessary switch to slot 2, returns to slot 1!
        self.assertEqual([s.key for s in steps], ['3', 'e', '1'])

    def test_native_driver_uses_cooldown_telemetry_for_boost_retrigger(self):
        driver = runner.NativeBattleDriver(Mock(), {})
        driver.session = SimpleNamespace(map_id=100001, reader=Mock())
        driver.runtime = SimpleNamespace(
            combat_revision=1, normal_actions=[], boss_actions=[],
            normal_cooldown=20, boss_cooldown=20, enemy_distance=18000,
            clear_wait=0, auto_attack=True, auto_fire=True, show_target=False,
        )
        driver.channel = Mock()
        downs = []
        driver.channel.queue_key.side_effect = lambda key: downs.append(key) or len(downs)
        driver.channel.queued_key_status.return_value = 'applied'
        snaps = [skill_snapshot(
            map_id=100001, client_time=1,
            skills=(SkillCooldown(skill_type=106, kind=11, skill_id=1, cd_ms=8000, current_cd_ms=0),),
        )]
        with patch.object(driver, '_read_weapon_cooldowns', side_effect=lambda: snaps[0]):
            driver.configure_boost('3e', 50, 20)
            for ms in range(0, 500, 25):
                driver.tick_boost(ms / 1000)
                if driver.boost_cycles:
                    break
            self.assertEqual(driver.boost_cycles, 1)
            self.assertEqual(downs, [51, 69, 49])
            # Observed skill now enters CD -> does not retrigger while on CD
            snaps[0] = skill_snapshot(
                map_id=100001, client_time=2,
                skills=(SkillCooldown(skill_type=106, kind=11, skill_id=1, cd_ms=8000, current_cd_ms=3000),),
            )
            driver.tick_boost(5.0)
            self.assertEqual(driver.boost_cycles, 1)
            # CD finishes early at t=8.1s (before fallback 20s) -> triggers 2nd cycle immediately!
            snaps[0] = skill_snapshot(
                map_id=100001, client_time=3,
                skills=(SkillCooldown(skill_type=106, kind=11, skill_id=1, cd_ms=8000, current_cd_ms=0),),
            )
            driver.tick_boost(8.1)
            for ms in range(8125, 8600, 25):
                driver.tick_boost(ms / 1000)
                if driver.boost_cycles >= 2:
                    break
            self.assertEqual(driver.boost_cycles, 2)

    def test_memory_plugin_cooldown_reader_gracefully_parses_skill_and_slot_structs(self):
        try:
            from plugins.ssjj_memory_plugin.ssjj_cooldowns import _skill_from_data
        except ImportError:
            self.skipTest('local ssjj_memory_plugin not present')
        reader = Mock()
        values = {'_type': 106, '_kind': 11, '_skillName': 95, '_cdTime': 12000, '_currentCdTime': 3200,
                  '_mp': 100, '_needMp': 50, '_energy': 0, '_isSilent': False}
        reader.nullable.side_effect = lambda obj, name, fmt, required=False: values[name]
        parsed = _skill_from_data(reader, 0x1000)
        self.assertEqual(parsed.skill_type, 106)
        self.assertEqual(parsed.current_cd_ms, 3200)
        self.assertFalse(parsed.ready)
        values['_currentCdTime'] = 0
        self.assertTrue(_skill_from_data(reader, 0x1000).ready)
