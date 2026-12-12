from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from macroflow.core.storage import load_script
from macroflow.services.actions import action_summary
from tools.compile_zeustool_fixed_stage import compile_fixed_stage, inspect_fixed_stage


class ZeusToolFixedStageCompilerTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.source = root / 'source.txt'
        self.destination = root / 'editable.py'

    def source_lines(self, *items):
        self.source.write_text('\n'.join(items) + '\n', encoding='utf-8')

    def test_exact_literal_stage_preserves_declarative_millisecond_actions(self):
        self.source_lines('mi_goto(11,22,33)', 'sleep(500)', '-- comment',
                          'mi_attackTo(55.5,-66,77)', 'sleep(1200)', 'mi_stopAttack()', 'sleep(200)')
        with patch('tools.compile_zeustool_fixed_stage._validate_stand', return_value=([11, 22, 32.95], 'known')) as stand:
            report = compile_fixed_stage(self.source, self.destination, attack_line=4,
                                         map_id=83, category='challenge')
        stand.assert_called_once_with(83, (11., 22., 33.))
        script = load_script(self.destination, strict=True)
        self.assertEqual([s['type'] for s in script.actions], ['python_script', 'delay', 'ssjj_aim', 'delay'])
        _, delay, fire, after = script.actions
        self.assertEqual((delay['ms'], fire['fixed_duration_ms'], after['ms']), (500, 1200, 200))
        self.assertEqual(fire['required_origin'], [11, 22, 32.95])
        self.assertEqual(fire['fixed_target'], [55.5, -66., 77.])
        self.assertEqual(report['origin_line'], 1)
        self.assertIn('1200 ms', action_summary(fire)[1])

    def test_accepts_a_proven_arrival_loop_and_rejects_a_different_destination(self):
        common = ('mi_clearPath()', 'mi_addPoint(1,2,3,0)', 'mi_addPoint(7,8,9,0)',
                  'mi_startPath()', 'while mi_isRunning() do', 'local x, y, z = mi_getPos()')
        suffix = ('if dist < 8 then break end', 'sleep(100)', 'end', 'sleep(20000)',
                  'mi_attackTo(17,18,19)', 'sleep(3000)', 'mi_stopAttack()')
        self.source_lines(*common, 'local dist = math.sqrt((x - 7)^2 + (y - 8)^2)', *suffix)
        plan = inspect_fixed_stage(self.source, 12)
        self.assertEqual((plan['origin'], plan['origin_line'], plan['pre_wait_ms']),
                         ((7., 8., 9.), 3, 20000))
        self.source_lines(*common, 'local dist = math.sqrt((x - 7)^2 + (y - 15)^2)', *suffix)
        with self.assertRaisesRegex(ValueError, '到站等待'):
            inspect_fixed_stage(self.source, 12)

    def test_does_not_guess_non_literal_target_or_conditional_stop(self):
        self.source_lines('mi_goto(1,2,3)', 'mi_attackTo(x,y,z)', 'sleep(1200)', 'mi_stopAttack()')
        with self.assertRaisesRegex(ValueError, '字面量'):
            inspect_fixed_stage(self.source, 2)
        self.source_lines('mi_goto(1,2,3)', 'mi_attackTo(3,4,5)', 'while not mi_hasBoss() do',
                          'sleep(10)', 'end', 'mi_stopAttack()')
        with self.assertRaisesRegex(ValueError, '定时与停止'):
            inspect_fixed_stage(self.source, 2)

    def test_fails_closed_on_missing_floor_or_existing_destination(self):
        self.source_lines('mi_goto(1,2,3)', 'mi_attackTo(3,4,5)', 'sleep(1200)', 'mi_stopAttack()')
        with patch('tools.compile_zeustool_fixed_stage._validate_stand', side_effect=ValueError('no unique floor')):
            with self.assertRaisesRegex(ValueError, 'no unique floor'):
                compile_fixed_stage(self.source, self.destination, attack_line=2, map_id=83,
                                    category='challenge')
        self.assertFalse(self.destination.exists())
        self.destination.write_text('keep', encoding='utf-8')
        with patch('tools.compile_zeustool_fixed_stage._validate_stand', return_value=([1, 2, 3], 'x')):
            with self.assertRaises(FileExistsError):
                compile_fixed_stage(self.source, self.destination, attack_line=2, map_id=83,
                                    category='challenge')
        self.assertEqual(self.destination.read_text(encoding='utf-8'), 'keep')
