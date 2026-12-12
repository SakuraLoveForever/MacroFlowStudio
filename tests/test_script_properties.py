"""Static script properties preserve authored source and never run it."""
import unittest

from macroflow.services.script_properties import (
    ScriptProperty,
    read_script_properties,
    update_script_properties,
)


class ScriptPropertiesTests(unittest.TestCase):
    def test_reads_declared_properties_without_executing_source(self):
        source = """raise RuntimeError('must never run')
ROOM_PASSWORD = '132'
ROOM_DIFFICULTY = 1011
BACKPACK: int = 3
CREATE_ROOM = True
SCRIPT_PROPERTIES = {
    'ROOM_PASSWORD': {'label': '房间密码'},
    'ROOM_DIFFICULTY': {'label': '难度', 'choices': {'普通': 1011, '困难': 1012}},
    'BACKPACK': {'label': '背包'},
    'CREATE_ROOM': {'label': '自动建房并进入地图'},
}
"""
        self.assertEqual(read_script_properties(source), [
            ScriptProperty('ROOM_PASSWORD', '房间密码', '132'),
            ScriptProperty('ROOM_DIFFICULTY', '难度', 1011, {'普通': 1011, '困难': 1012}),
            ScriptProperty('BACKPACK', '背包', 3),
            ScriptProperty('CREATE_ROOM', '自动建房并进入地图', True),
        ])

    def test_no_declaration(self):
        source = 'raise RuntimeError("do not run")\nVALUE = 1\n'
        self.assertEqual(read_script_properties(source), [])
        self.assertEqual(update_script_properties(source, {}), source)
        with self.assertRaisesRegex(ValueError, 'VALUE'):
            update_script_properties(source, {'VALUE': 2})

    def test_updates_only_requested_values_with_chinese_offsets_and_crlf(self):
        source = (
            '中文 = "保持"; ROOM_PASSWORD = "132"  # 密码说明\r\n'
            'BACKPACK: int = 3  # 背包说明\r\n'
            'UNRELATED = 27\r\n'
            "SCRIPT_PROPERTIES = {'ROOM_PASSWORD': {'label': '密码'}, "
            "'BACKPACK': {'label': '背包'}}\r\n"
            'def main(ctx):\r\n    return ROOM_PASSWORD, BACKPACK\r\n'
        )
        expected = source.replace('"132"', "'新密码'").replace('int = 3', 'int = 5')
        self.assertEqual(update_script_properties(source, {'ROOM_PASSWORD': '新密码', 'BACKPACK': 5}), expected)

    def test_replaces_multiline_literal_and_multiple_spans(self):
        source = (
            'TEXT = """第一行\r\n第二行"""  # 保留\r\n'
            'COUNT = -3\r\n'
            "SCRIPT_PROPERTIES = {'TEXT': {'label': '文字'}, 'COUNT': {'label': '数值'}}\r\n"
        )
        rewritten = update_script_properties(source, {'TEXT': '新\n文字', 'COUNT': -7})
        self.assertEqual(rewritten, source.replace('"""第一行\r\n第二行"""', repr('新\n文字')).replace('= -3', '= -7'))
        self.assertEqual([item.value for item in read_script_properties(rewritten)], ['新\n文字', -7])

    def test_exact_types_and_choice_values(self):
        source = (
            'COUNT = 1\nFLAG = True\nRATIO = 1.5\n'
            "SCRIPT_PROPERTIES = {'COUNT': {'label': '数量', 'choices': {'一': 1, '二': 2}}, "
            "'FLAG': {'label': '开关'}, 'RATIO': {'label': '比例'}}\n"
        )
        for values, name in [({'COUNT': True}, 'COUNT'), ({'FLAG': 1}, 'FLAG'),
                             ({'RATIO': 2}, 'RATIO'), ({'COUNT': 3}, 'COUNT'),
                             ({'RATIO': float('inf')}, 'RATIO'),
                             ({'MISSING': 1}, 'MISSING')]:
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, name):
                update_script_properties(source, values)
        rewritten = update_script_properties(source, {'COUNT': 2, 'FLAG': False, 'RATIO': 2.5})
        self.assertEqual([item.value for item in read_script_properties(rewritten)], [2, False, 2.5])

    def test_rejects_missing_ambiguous_or_nonliteral_constant(self):
        declaration = "SCRIPT_PROPERTIES = {'VALUE': {'label': '值'}}\n"
        for assignment in ['', 'VALUE = int("1")\n', 'VALUE = []\n',
                           'VALUE = 1\nVALUE = 2\n', 'VALUE = 1\nVALUE += 1\n',
                           'VALUE = OTHER = 1\n']:
            with self.subTest(assignment=assignment), self.assertRaisesRegex(ValueError, 'VALUE'):
                read_script_properties(assignment + declaration)

    def test_rejects_invalid_declaration_and_choices(self):
        for declaration in [
            'make_properties()',
            '[]',
            "{'VALUE': {'label': 1}}",
            "{'VALUE': {'label': '值', 'choices': []}}",
            "{'VALUE': {'label': '值', 'choices': {'真': True}}}",
            "{'VALUE': {'label': '值', 'choices': {'二': 2}}}",
        ]:
            with self.subTest(declaration=declaration), self.assertRaises(ValueError):
                read_script_properties('VALUE = 1\nSCRIPT_PROPERTIES = ' + declaration)

    def test_unchanged_values_preserve_literal_spelling(self):
        source = 'VALUE = 0x10  # 原始格式\nSCRIPT_PROPERTIES = {"VALUE": {"label": "值"}}\n'
        self.assertEqual(update_script_properties(source, {'VALUE': 16}), source)

    def test_navigation_dictionary_static_round_trip(self):
        source = (
            "raise RuntimeError('must never run')\r\n"
            '中文 = "保留"; ROUTE = {}  # 导航配置\r\n'
            "SCRIPT_PROPERTIES = {'ROUTE': {'label': '自动寻路', 'editor': 'navigation'}}\r\n"
        )
        property_, = read_script_properties(source)
        self.assertEqual(property_, ScriptProperty('ROUTE', '自动寻路', {}, editor='navigation'))
        action = {'type': 'ssjj_mojin_navigate', 'map_id': 100001,
                  'target': {'x': 25.5, 'y': 30.0}, 'route': [[1, 2], [3, 4]],
                  'enabled': True, 'required_origin': None}
        rewritten = update_script_properties(source, {'ROUTE': action})
        self.assertEqual(rewritten, source.replace('ROUTE = {}', f'ROUTE = {action!r}'))
        self.assertEqual(read_script_properties(rewritten)[0].value, action)

    def test_navigation_requires_literal_dictionary_and_explicit_editor(self):
        declaration = "SCRIPT_PROPERTIES = {'ROUTE': {'label': '自动寻路', 'editor': 'navigation'}}\n"
        for value in ['[]', '1', 'dict()']:
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'ROUTE'):
                read_script_properties('ROUTE = ' + value + '\n' + declaration)
        with self.assertRaisesRegex(ValueError, 'ROUTE'):
            read_script_properties("ROUTE = {}\nSCRIPT_PROPERTIES = {'ROUTE': {'label': '字典'}}")
        source = 'ROUTE = {}\n' + declaration
        for value in [[], {'target': object()}, {'target': float('inf')}]:
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'ROUTE'):
                update_script_properties(source, {'ROUTE': value})


if __name__ == '__main__':
    unittest.main()
