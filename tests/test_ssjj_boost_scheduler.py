"""Tests for cooldown-driven background buff scheduling and readonly CD reading."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import zeustool_native_runner as runner
from macroflow.execution.ssjj_boost_scheduler import (
    CooldownBoostScheduler, SkillCooldown, WeaponCooldownSnapshot, WeaponSlotCooldown, parse_boost_steps,
)


class BoostSchedulerTests(TestCase):
    def test_parse_boost_steps_tracks_slot_tags_and_returns_primary(self):
        steps = parse_boost_steps('2v3e')
        self.assertEqual([(s.key, s.weapon_slot) for s in steps], [
            ('2', 2), ('v', 2), ('3', 3), ('e', 3), ('1', 1),
        ])
        self.assertEqual(parse_boost_steps(''), ())

    def test_scheduler_waits_for_real_cooldown_and_triggers_when_zero(self):
        snap = [WeaponCooldownSnapshot(
            map_id=100001, client_time=100, current_slot=1,
            skills=(SkillCooldown(skill_type=106, kind=11, skill_id=1, cd_ms=12000, current_cd_ms=4500),),
        )]
        sched = CooldownBoostScheduler('3e', 100, 20, read_cooldowns=lambda: snap[0])
        # Past fallback=20s? First check before fallback should be blocked while CD > 0 even after 25s!
        self.assertEqual(sched.ready_steps(25.0, fallback_ready_at=20.0), ())
        # As soon as background CD drops to 0 (even at t=12s < fallback=20s), triggers immediately!
        snap[0] = WeaponCooldownSnapshot(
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
        snaps = [WeaponCooldownSnapshot(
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
            snaps[0] = WeaponCooldownSnapshot(
                map_id=100001, client_time=2,
                skills=(SkillCooldown(skill_type=106, kind=11, skill_id=1, cd_ms=8000, current_cd_ms=3000),),
            )
            driver.tick_boost(5.0)
            self.assertEqual(driver.boost_cycles, 1)
            # CD finishes early at t=8.1s (before fallback 20s) -> triggers 2nd cycle immediately!
            snaps[0] = WeaponCooldownSnapshot(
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
