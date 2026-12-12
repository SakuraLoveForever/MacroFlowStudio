from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from macroflow import cli
from macroflow.core.storage import load_script
from macroflow.execution.player import MacroPlayer
from macroflow.execution.player.control import PlaybackStopped
from macroflow.execution.python_script import ScriptContext, run_python_script


class ZeusToolScreenTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.source = root / '坐标预设.json'
        self.output = root / '生成脚本.json'
        self.data = {
            '大厅': {
                'x': 217, 'y': 313, 'level': 'SECRET_METADATA',
                'grouppos': [{'x': 240, 'y': 330, 'd': 800}, {'x': 211, 'y': 307, 'd': 200}],
                'extern': [],
            },
            '队伍': {'x': -10, 'y': 0, 'exitteam': [{'x': -4, 'y': 11, 'd': 500}]},
        }

    def _write(self, encoding='utf-8'):
        self.source.write_text(json.dumps(self.data, ensure_ascii=False), encoding=encoding)

    def _call(self, *options):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(['script', 'import-zeustool-screen', str(self.source), *options])
        return code, out.getvalue(), err.getvalue()

    def _runtime_script(self, calls=1):
        script = self.source.with_name('logic.py')
        script.write_text(
            f'def main(ctx):\n    for _ in range({calls}):\n'
            f'        assert ctx.run_zeustool_screen({self.source.name!r}, preset="大厅", sequence="grouppos", '
            'client_frame=(210, 300, 31, 31), wait_ms=321) == 2\n',
            encoding='utf-8',
        )
        return script

    def test_runtime_reloads_relative_preset_and_dispatches_calibrated_client_clicks(self):
        self._write('gb18030')
        script = self._runtime_script(calls=2)
        calls = []

        def execute(action, hwnd, **_):
            self.assertEqual(hwnd, 123)
            if action['type'] == 'click':
                self.assertEqual((action['coordinate_space'], action['pos_mode'], action['button']),
                                 ('client', 'fixed', 'left'))
                calls.append((action['x'], action['y']))
            else:
                calls.append(action)
            if len(calls) == 3:
                self.data['大厅']['grouppos'][0]['x'] = 235
                self._write()

        player = MacroPlayer(on_log=Mock())
        player._execute_action = execute
        run_python_script(script, player, 123, set(), 0)
        delay = {'type': 'delay', 'ms': 321}
        self.assertEqual(calls, [(30, 30), delay, (1, 7), (25, 30), delay, (1, 7)])
        self.assertFalse(self.output.exists())

    def test_runtime_rejects_invalid_sequence_before_any_dispatch(self):
        self.data['大厅']['grouppos'][1]['x'] = 241
        self._write()
        connection = Mock()
        ctx = ScriptContext(connection, self.source.parent)
        for sequence, wait_ms, error in [('grouppos', 321, '第 2 个点'), ('extern', 321, '空序列'),
                                         ('grouppos', -1, 'wait_ms')]:
            with self.subTest(sequence=sequence, wait_ms=wait_ms), self.assertRaisesRegex(ValueError, error):
                ctx.run_zeustool_screen(self.source, preset='大厅', sequence=sequence,
                                        client_frame=(210, 300, 31, 31), wait_ms=wait_ms)
        connection.send.assert_not_called()

    def test_runtime_propagates_playback_stop_during_delay(self):
        self._write()
        script = self._runtime_script()
        player = MacroPlayer(on_log=Mock())
        player._execute_action = Mock(side_effect=[None, PlaybackStopped()])
        with self.assertRaises(PlaybackStopped):
            run_python_script(script, player, 123, set(), 0)
        self.assertEqual([call.args[0]['type'] for call in player._execute_action.call_args_list], ['click', 'delay'])

    def test_catalog_preserves_order_and_redacts_other_metadata_in_both_encodings(self):
        for encoding in ('utf-8-sig', 'gb18030'):
            with self.subTest(encoding=encoding):
                self._write(encoding)
                before = self.source.read_bytes()
                code, out, err = self._call()
                self.assertEqual((code, err), (0, ''))
                self.assertNotIn('SECRET_METADATA', out)
                self.assertEqual(json.loads(out), {'preset_count': 2, 'presets': [
                    {'name': '大厅', 'primary': {'x': 217, 'y': 313},
                     'sequences': {'grouppos': 2, 'extern': 0}},
                    {'name': '队伍', 'primary': {'x': -10, 'y': 0}, 'sequences': {'exitteam': 1}},
                ]})
                self.assertEqual(self.source.read_bytes(), before)
                self.assertEqual(list(self.source.parent.iterdir()), [self.source])

    def test_selected_sequence_projects_to_client_and_retains_raw_source_d(self):
        self._write()
        select = ('--preset', '大厅', '--sequence', 'grouppos')
        code, out, err = self._call(*select, '--client-frame', '210', '300', '31', '31')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(json.loads(out), {
            'preset': '大厅', 'primary': {'x': 217, 'y': 313}, 'sequences': {'grouppos': 2, 'extern': 0},
            'sequence': 'grouppos', 'points': [{'x': 240, 'y': 330, 'source_d': 800},
                                                 {'x': 211, 'y': 307, 'source_d': 200}],
            'client_points': [{'x': 30, 'y': 30}, {'x': 1, 'y': 7}],
        })
        self.assertFalse(self.output.exists())

    def test_export_loads_and_validates_as_native_click_script_with_explicit_wait(self):
        self._write('gb18030')
        before = self.source.read_bytes()
        code, out, err = self._call('--preset', '大厅', '--sequence', 'grouppos', '--client-frame',
                                    '210', '300', '31', '31', '--wait-ms', '321', '--output', str(self.output))
        self.assertEqual((code, err), (0, ''))
        self.assertNotIn('SECRET_METADATA', out + self.output.read_text(encoding='utf-8'))
        script = load_script(self.output, strict=True)
        self.assertEqual([(a['type'], a['coordinate_space'], a['pos_mode'], a['x'], a['y'], a['delay_ms'])
                          for a in script.actions], [('click', 'client', 'fixed', 30, 30, 0),
                                                     ('click', 'client', 'fixed', 1, 7, 321)])
        with redirect_stdout(io.StringIO()) as validation:
            self.assertEqual(cli.main(['script', 'validate', str(self.output)]), 0)
        self.assertEqual(json.loads(validation.getvalue())['action_count'], 2)
        self.assertEqual(self.source.read_bytes(), before)

    def test_rejects_ambiguous_options_and_bad_frame_before_touching_output(self):
        self._write()
        self.output.write_bytes(b'keep this')
        select = ('--preset', '大厅', '--sequence', 'grouppos')
        frame = ('--client-frame', '210', '300', '31', '31')
        output = ('--wait-ms', '0', '--output', str(self.output))
        for options in (
            ('--preset', '大'), ('--sequence', 'grouppos'), ('--preset', '大厅', '--sequence', 'exitteam'),
            (*frame,), (*select, *frame, '--wait-ms', '0'), (*select, *output),
            (*select, *frame, '--output', str(self.output)),
            ('--preset', '大厅', '--sequence', 'extern', *frame, *output),
            (*select, '--client-frame', '210', '300', '30', '31', *output),
            (*select, '--client-frame', '241', '300', '31', '31', *output),
            (*select, '--client-frame', '210', '300', '31', '0', *output),
            (*select, '--client-frame', '-2147483649', '300', '31', '31', *output),
            (*select, *frame, '--wait-ms', '-1', '--output', str(self.output)),
            (*select, *frame, '--wait-ms', '2147483648', '--output', str(self.output)),
            (*select, *frame, '--wait-ms', '0', '--output', str(self.output.with_suffix('.py'))),
        ):
            with self.subTest(options=options):
                code, out, err = self._call(*options)
                self.assertEqual((code, out), (2, ''))
                self.assertTrue(err)
                self.assertEqual(self.output.read_bytes(), b'keep this')
        self.assertEqual(set(self.source.parent.iterdir()), {self.source, self.output})

    def test_output_refuses_source_path_and_hardlink_aliases(self):
        self._write()
        self.output.hardlink_to(self.source)
        before = self.source.read_bytes()
        for destination in (self.source, self.output):
            code, out, err = self._call('--preset', '大厅', '--sequence', 'grouppos', '--client-frame',
                                        '210', '300', '31', '31', '--wait-ms', '0', '--output', str(destination))
            self.assertEqual((code, out), (2, ''))
            self.assertIn('源文件', err)
            self.assertEqual(self.source.read_bytes(), before)
            self.assertTrue(destination.samefile(self.source))

    def test_rejects_invalid_source_shape_duplicate_keys_special_numbers_and_size(self):
        for content in (
            b'[]', b'{"a":{}}', b'{"a":{"x":1,"y":2,"x":3}}', b'{"a":{"x":1,"y":NaN}}',
            b'{"a":{"x":true,"y":2}}', b'{"a":{"x":2147483648,"y":2}}',
            b'{"a":{"x":1,"y":2,"extern":{}}}',
            b'{"a":{"x":1,"y":2,"extern":[{"x":1,"y":2,"d":-1}]}}',
            b'{"a":{"x":1,"y":2,"extern":[{"x":1,"y":2,"d":1,"unknown":"SECRET"}]}}',
            b'{"":{"x":1,"y":2}}', b'{"\\n":{"x":1,"y":2}}', b' ' * (1024 * 1024 + 1),
        ):
            with self.subTest(content=content[:70]):
                self.source.write_bytes(content)
                code, out, err = self._call()
                self.assertEqual((code, out), (2, ''))
                self.assertNotIn('SECRET', err)
                self.assertFalse(self.output.exists())
