import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

from macroflow.core import storage


class NativeTextScriptTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / '丧尸围城.TXT'

    def write(self, source, *, encoding='utf-8'):
        self.path.write_text(source, encoding=encoding)

    def test_load_bom_comments_and_ordered_actions_in_both_modes(self):
        self.write(
            '# 示例\n\n  建房(密码="demo42", 难度=2)\n'
            '寻路(-12.5, +34, 1e2, 地图=109000)  # 坐标\n'
            '自瞄(秒数=15, 目标="身体", 武器技能=False)\n',
            encoding='utf-8-sig',
        )
        expected = [
            {'type': 'ssjj_create_and_join_room', 'delay_ms': 0, 'channel': 'challenge',
             'mode': 'zombie_siege', 'difficulty': 2, 'room_password': 'demo42'},
            {'algorithm': 'dijkstra', 'type': 'ssjj_mojin_navigate', 'delay_ms': 0, 'map_id': 109000, 'target': [-12.5, 34, 100.0]},
            {'type': 'ssjj_aim', 'delay_ms': 0, 'fire_mode': 'hold', 'target_point': 'center',
             'seconds': 15, 'use_weapon_skill': False, 'hold_until_settle': True,
             'hold_ms': 120, 'interval_ms': 160},
        ]
        for strict in (False, True):
            with self.subTest(strict=strict):
                script = storage.load_script(self.path, strict=strict)
                self.assertEqual(script.name, self.path.stem)
                self.assertEqual(script.actions, expected)

    def test_route_only_uses_the_default_map_and_loads_latest_coordinates(self):
        for coordinates in ((1, 2, 3), (4, 5, 6)):
            self.write(f'寻路{coordinates}')
            self.assertEqual(storage.load_script(self.path).actions, [
                {'algorithm': 'dijkstra', 'type': 'ssjj_mojin_navigate', 'delay_ms': 0, 'map_id': 47, 'target': list(coordinates)},
            ])

    def test_builders_keep_existing_room_and_aim_defaults(self):
        self.write('建房()\n自瞄()\n')
        room, aim = storage.load_script(self.path).actions
        self.assertEqual((room['difficulty'], room['room_password']), (1, ''))
        self.assertEqual((aim['seconds'], aim['target_point'], aim['use_weapon_skill']), (0, 'feet', True))

    def test_head_body_and_feet_commands_use_the_action_target_values(self):
        for label, point in (('中心', 'center'), ('脚底', 'feet'), ('头部', 'head'),
                             ('身体', 'center'), ('脚部', 'feet')):
            with self.subTest(target=label):
                self.write(f'自瞄(目标="{label}")')
                self.assertEqual(storage.load_script(self.path).actions[0]['target_point'], point)

    def test_invalid_commands_report_file_and_line_without_source(self):
        secret = 'hidden-password'
        for command in (
            f'未知("{secret}")', f'建房("{secret}"', f'建房("{secret}")',
            f'建房({secret}=1)', '建房(未知=1)', '寻路(1, 2)', '寻路(1, 2, 3, 地图=99999999)',
            '寻路(1, 2, True)', '寻路(1, 2, 1e999)', '自瞄(秒数=True)', '自瞄(秒数=31)',
            '自瞄(武器技能="False")', '自瞄(目标="手臂")', '建房(难度=1, 难度=2)',
            '建房("demo42", 密码="trial")', '建房(**{})', '寻路(*(1, 2, 3))',
            '寻路([1], 2, 3)', '建房() ; 自瞄()', '建房() ;', '寻路(1,\n2, 3)',
        ):
            with self.subTest(command=command):
                self.write(f'# 注释\n寻路(1, 2, 3)\n{command}\n')
                with self.assertRaisesRegex(ValueError, rf'{self.path.name}.*第\s*3\s*行') as error:
                    storage.load_script(self.path)
                self.assertNotIn(secret, str(error.exception))
                self.assertNotIn(command, str(error.exception))

    def test_no_argument_or_unknown_command_is_executed(self):
        for command in ('print("hidden")', '建房(密码=print("hidden"))', '建房(密码=f"{print(1)}")'):
            self.write(command)
            with patch('builtins.print') as called:
                with self.assertRaises(ValueError):
                    storage.load_script(self.path)
                called.assert_not_called()

    def test_syntax_warnings_never_echo_invalid_literal(self):
        self.write(r'建房("abc\q")')
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            with self.assertRaisesRegex(ValueError, r'第\s*1\s*行') as error:
                storage.load_script(self.path)
        self.assertEqual(caught, [])
        self.assertNotIn(r'abc\q', str(error.exception))

    def test_invalid_utf8_reports_line_without_decoding_details(self):
        self.path.write_bytes('寻路(1, 2, 3)\r\n'.encode('utf-8') + b'\xff')
        with self.assertRaisesRegex(ValueError, rf'{self.path.name}.*第\s*2\s*行.*UTF-8'):
            storage.load_script(self.path, strict=True)

    def test_script_storage_cannot_replace_text_source_with_json(self):
        self.write('寻路(1, 2, 3)')
        source = self.path.read_bytes()
        with self.assertRaises(ValueError):
            storage.save_script(storage.MacroScript(), self.path)
        self.assertEqual(self.path.read_bytes(), source)
