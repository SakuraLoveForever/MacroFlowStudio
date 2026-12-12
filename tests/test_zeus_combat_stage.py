from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from macroflow.core.storage import load_script, save_script
from macroflow.services.actions import action_summary, validate_action
from macroflow.services.library import discover_library


ROOT = Path(__file__).resolve().parents[1]
STAGES = ROOT / 'tests/fixtures/zeustool_stages'
GUARD = 'scripts/python/_zeustool_require_pve_battle.py'
TITAN = STAGES / '挑战/泰坦实验室（ZeusTool清怪段）.py'


class ZeusCombatStageTests(unittest.TestCase):
    def test_titan_stage_expands_to_native_aim_row_with_clear_delay(self):
        plan = load_script(TITAN, strict=True)
        self.assertEqual([row['type'] for row in plan.actions], ['python_script', 'ssjj_aim'])
        guard, aim = plan.actions
        self.assertEqual(guard['path'], GUARD)
        self.assertEqual(aim['fire_mode'], 'hold')
        self.assertTrue(aim['use_weapon_skill'])
        self.assertFalse(aim['hold_until_settle'])
        self.assertEqual(aim['clear_ms'], 2000)
        self.assertIn('无目标 2 秒结束', action_summary(aim)[1])
        self.assertEqual(validate_action(guard), [])
        self.assertEqual(validate_action(aim), [])

    def test_guard_stops_before_any_input_when_outside_a_battle(self):
        guard = runpy.run_path(str(ROOT / GUARD))['main']
        ctx = Mock()
        ctx.in_battle.return_value = False
        with self.assertRaisesRegex(RuntimeError, 'PvE 对局'):
            guard(ctx)
        ctx.action.assert_not_called()
        ctx.in_battle.return_value = True
        self.assertIsNone(guard(ctx))
        ctx.action.assert_not_called()

    def test_archived_stages_are_outside_the_active_script_library(self):
        archived = list(STAGES.rglob('*.py'))
        self.assertEqual(len(archived), 7)
        library = {item.path.resolve() for item in discover_library(studio_scripts=True)}
        for source in archived:
            self.assertNotIn(source.resolve(), library)
            self.assertFalse((ROOT / 'scripts' / source.relative_to(STAGES)).exists())

    def test_edited_action_plan_can_save_and_reopen_with_clear_delay(self):
        with TemporaryDirectory() as temporary:
            saved = Path(temporary) / 'edited.py'
            script = load_script(TITAN, strict=True)
            script.actions[1]['fire_mode'] = 'tap'
            script.actions[1]['interval_ms'] = 250
            save_script(script, saved)
            guard, aim = load_script(saved, strict=True).actions
            self.assertEqual(guard['path'], GUARD)
            self.assertEqual((aim['type'], aim['fire_mode'], aim['interval_ms'], aim['clear_ms']),
                             ('ssjj_aim', 'tap', 250, 2000))

    def test_shared_scripts_expose_every_key_hold_and_mouse_step(self):
        cases = (
            ('ZeusTool通用战斗开局', '2 V 3 V 4 V 5 V 6 V 1 W 1 1', 50),
            ('ZeusTool普通怪加成（单轮）', '2 E 3 E 4 E 5 E 6 E 1 E C', 0),
        )
        for name, key_order, gap in cases:
            with self.subTest(script=name):
                source = STAGES / '关卡' / f'{name}.py'
                actions = load_script(source, strict=True).actions
                self.assertEqual((actions[0]['type'], actions[0]['path']), ('python_script', GUARD))
                keys = key_order.split()
                self.assertEqual([row['type'] for row in actions[1:-3]], ['key_press'] * len(keys))
                self.assertEqual([(row['name'], row['vk'], row['hold_ms'], row.get('after_delay_ms', 0))
                                  for row in actions[1:-3]], [(key, ord(key), 200, gap) for key in keys])
                self.assertEqual([row['type'] for row in actions[-3:]], ['mouse_button', 'delay', 'mouse_button'])
                self.assertEqual((actions[-3]['button'], actions[-3]['down']), ('left', True))
                self.assertEqual(actions[-2]['ms'], 200)
                self.assertEqual((actions[-1]['button'], actions[-1]['down']), ('left', False))
                for action in actions:
                    self.assertEqual(validate_action(action), [])

    def test_jueming_stage_exposes_source_wait_and_fixed_fire_in_studio(self):
        source = STAGES / '挑战/绝命突袭（ZeusTool定点攻击段）.py'
        slash = load_script(source, strict=True)
        self.assertEqual([row['type'] for row in slash.actions], ['python_script', 'delay', 'ssjj_aim'])
        _, delay, shot = slash.actions
        self.assertEqual(delay['ms'], 20000)
        self.assertEqual((shot['map_id'], shot['fixed_target'], shot['seconds']),
                         (83, [18330.91, 20580.75, 4056.45], 3))
        self.assertEqual(validate_action(shot), [])
        type_label, detail, _ = action_summary(shot)
        self.assertEqual(type_label, '定点攻击')
        self.assertIn('最多 3 秒', detail)
        with TemporaryDirectory() as temporary:
            saved = Path(temporary) / 'edited.py'
            save_script(slash, saved)
            copied = load_script(saved, strict=True).actions[-1]
            self.assertEqual((copied['fixed_target'], copied['map_id']), (shot['fixed_target'], 83))

    def test_normal_cycle_stage_exposes_combo_in_studio_and_roundtrips(self):
        source = STAGES / '关卡/ZeusTool循环加成清怪.py'
        plan = load_script(source, strict=True)
        self.assertEqual([row['type'] for row in plan.actions], ['python_script', 'ssjj_aim'])
        combo = plan.actions[1]
        self.assertEqual(combo['combo_cooldown_ms'], 20000)
        self.assertEqual(combo['clear_ms'], 2000)
        self.assertFalse(combo['hold_until_settle'])
        self.assertEqual([step[0] for step in combo['normal_combo']],
                         '2 E 3 E 4 E 5 E 6 E 1 E C left'.split())
        self.assertEqual({step[1] for step in combo['normal_combo']}, {200})
        self.assertEqual(validate_action(combo), [])
        self.assertIn('普通怪加成 14 步 / 冷却 20 秒', action_summary(combo)[1])
        with TemporaryDirectory() as temporary:
            saved = Path(temporary) / 'edited.py'
            save_script(plan, saved)
            reopened = load_script(saved, strict=True).actions[1]
            self.assertEqual(reopened['normal_combo'], combo['normal_combo'])

    def test_titan_second_leg_has_native_route_then_same_position_aim(self):
        source = STAGES / '挑战/泰坦实验室（ZeusTool第2段走打）.py'
        plan = load_script(source, strict=True)
        self.assertEqual([row['type'] for row in plan.actions],
                         ['python_script', 'ssjj_mojin_navigate', 'ssjj_aim'])
        _, navigation, aim = plan.actions
        self.assertEqual(navigation['map_id'], 62)
        self.assertEqual(navigation['waypoints'], [[6489.25, 997.04, 518.16]])
        self.assertEqual(navigation['target'], [6024.11, 2435.05, 523.88])
        self.assertFalse(navigation['attack_at_goal'])
        self.assertEqual((aim['map_id'], aim['required_origin']), (62, navigation['target']))
        self.assertEqual(aim['clear_ms'], 2000)
        self.assertTrue(aim['use_weapon_skill'])
        self.assertIn('到站才打', action_summary(aim)[1])
        for row in plan.actions:
            self.assertEqual(validate_action(row), [])
        with TemporaryDirectory() as directory:
            saved = Path(directory) / 'roundtrip.py'
            save_script(plan, saved)
            self.assertEqual(load_script(saved, strict=True).actions[-1]['required_origin'], navigation['target'])

    def test_archived_maya8_fixed_attack_remains_editable(self):
        source = STAGES / '主线/玛雅8（ZeusTool定点攻击段）.py'
        plan = load_script(source, strict=True)
        self.assertEqual([row['type'] for row in plan.actions],
                         ['python_script', 'delay', 'ssjj_aim', 'delay'])
        _, before, fire, after = plan.actions
        self.assertEqual((before['ms'], fire['seconds'], after['ms']), (15000, 2, 2000))
        self.assertEqual(fire['map_id'], 100022)
        self.assertEqual(fire['required_origin'], [23478.88, 20473.91, 10362.50])
        self.assertEqual(fire['fixed_target'], [24761.52, 20458.77, 10362.80])
        self.assertEqual(action_summary(fire)[0], '定点攻击')
        for row in plan.actions:
            self.assertEqual(validate_action(row), [])
