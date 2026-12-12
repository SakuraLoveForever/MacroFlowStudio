"""Interval metadata stays lightweight; first matching still uses real owners."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from tests.test_cli_local_imports import HEAVY_FAMILIES, ROOT, install_probe_guards


RAW_CONFIGS = [{'id': 'fixture', 'name': '定时条件', 'interval_ms': 1500,
                'condition': None, 'actions': []},
               {'unknown': {'keep': [1, '原样', None]}}]


def heavy_modules():
    return sorted(name for name in sys.modules if any(
        name == family or name.startswith(family + '.') for family in HEAVY_FAMILIES))


def interval_probe(mode, fixture):
    """A fresh child imports real dependencies before replacing only IO seams."""
    calls = []
    reads = []
    fixture = Path(fixture).resolve()

    def reject(*_args, **_kwargs):
        raise AssertionError('interval metadata probe forbids runtime construction')

    def patch_storage(module):
        module.SETTINGS_PATH = fixture

    def patch_owner(module):
        module.IntervalPluginService.__init__ = reject

    def patch_machine(module):
        module.IntervalConditionPlugin.__init__ = reject

    def patch_image(module):
        def find(path, threshold, region, **kwargs):
            calls.append(('image', str(path), threshold, region, kwargs['scale']))
            return object()
        module.find_template = find

    def patch_ocr(module):
        def recognize(region):
            calls.append(('ocr', region))
            return 'ready', []
        module.recognize_region_with_boxes = recognize

    def stores(event, args):
        if event != 'open' or isinstance(args[0], int):
            return
        path = Path(os.fsdecode(args[0])).resolve()
        if path.name.casefold() in {'app_settings.json', 'runner_settings.json',
                                    'plugin_settings.json', 'module_settings.json',
                                    'template_regions.json'}:
            raise AssertionError('real settings store accessed: ' + path.name)
        if path == fixture:
            reads.append(path)

    install_probe_guards({'macroflow.core.storage': patch_storage,
                          'macroflow.services.interval_plugins': patch_owner,
                          'macroflow.execution.interval_plugin': patch_machine,
                          'macroflow.core.image_match': patch_image,
                          'macroflow.core.ocr': patch_ocr})
    sys.addaudithook(stores)
    if mode in ('empty', 'raw', 'invalid'):
        # No owner preimport, service construction, filtered command registry,
        # or substituted list handler: execute the complete ordinary command.
        from macroflow import cli
        assert 'macroflow.services.interval_plugins' not in sys.modules
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as error:
            status = cli.main(['interval', 'list'])
        expected = {'empty': (0, '[]\n', ''),
                    'raw': (0, json.dumps(RAW_CONFIGS, ensure_ascii=False) + '\n', ''),
                    'invalid': (2, '', '定时插件设置必须是 JSON 数组。\n')}[mode]
        assert (status, output.getvalue(), error.getvalue()) == expected
        assert reads == [fixture], reads
        assert not heavy_modules(), heavy_modules()
    else:
        from decimal import InvalidOperation
        from typing import get_type_hints
        from macroflow.services import interval_plugins as owner
        from macroflow.core.module_schema import new_recognition_module

        assert owner.interval_ms('2.5', 'min') == 150000
        assert owner.interval_display(3600000) == ('1', 'h')
        assert owner.period_ms('1', '30') == 5400000
        assert owner.period_display(5400000) == ('1', '30')
        assert owner.InvalidOperation is InvalidOperation
        assert get_type_hints(owner.IntervalPluginService.plugin)['return'] == owner.IntervalConditionPlugin | None
        modules = {'image': new_recognition_module(name='A'),
                   'text': new_recognition_module(name='B', recognize='text')}
        assert owner.condition_candidates(modules) == [('image', 'A'), ('text', 'B')]
        assert owner.recognition_condition({'module_key': 'text'}, modules)['type'] == 'ocr_match'
        for value in ('NaN', 'Infinity', 'bad', '0', '31536001'):
            try:
                owner.interval_ms(value, 's')
            except ValueError as exc:
                assert str(exc) == '间隔须为 1 秒至 365 天'
            else:
                raise AssertionError('invalid interval accepted: ' + value)
        for value, message in ((None, '条件模块不存在。'),
                               ({'recognize': 'process'}, '定时条件只支持图片或文字识别模块。'),
                               ({'template': ''}, '条件模块缺少模板图片。')):
            try:
                owner.module_condition_matches(value)
            except ValueError as exc:
                assert str(exc) == message
            else:
                raise AssertionError('invalid condition accepted')
        assert not heavy_modules(), heavy_modules()
        source = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        target = {'left': 0, 'top': 0, 'width': 3840, 'height': 2160}
        if mode == 'image':
            condition = {'template': 'images/fixture.png', 'region': [100, 50, 200, 100],
                         'threshold': .9}
            for _ in range(2):
                assert owner.module_condition_matches(condition, source, target) is True
            expected_call = ('image', str(ROOT / 'images/fixture.png'), .9,
                             (200, 100, 400, 200), 2.0)
            assert calls == [expected_call, expected_call], calls
            assert 'macroflow.core.image_match' in sys.modules
        else:
            for _ in range(2):
                assert owner.module_condition_matches({'recognize': 'text', 'expected_text': 'ready'}) is True
                assert owner.module_condition_matches({'recognize': 'text', 'expected_text': 'other'}) is False
            assert calls == [('ocr', None)] * 4, calls
            assert 'macroflow.core.ocr' in sys.modules
        assert heavy_modules()
        assert not reads, reads
    print('interval probe passed: ' + mode)


class IntervalMetadataImportTests(unittest.TestCase):
    def run_probe(self, mode):
        folder = ROOT / '.tmp' / 'interval-metadata-tests'
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as directory:
            fixture = Path(directory) / 'owned-settings.json'
            value = {'empty': {}, 'raw': {'interval_condition_plugins': RAW_CONFIGS},
                     'invalid': {'interval_condition_plugins': {'not': 'an array'}}}.get(mode, {})
            fixture.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
            env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'utf-8',
                   'MACROFLOW_DISABLE_FEISHU': '1',
                   'PYTHONPATH': os.pathsep.join(str(ROOT / path) for path in
                                               ('.tmp/dev-deps', '.deps', 'src', '.'))}
            child = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()),
                                    '--probe', mode, str(fixture)], cwd=ROOT, env=env,
                                   capture_output=True, encoding='utf-8', timeout=30)
            self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
            self.assertEqual(child.stdout, 'interval probe passed: ' + mode + '\n')

    def test_full_interval_list_preserves_outputs_without_matching_dependencies(self):
        for mode in ('empty', 'raw', 'invalid'):
            with self.subTest(mode=mode):
                self.run_probe(mode)

    def test_metadata_then_first_and_warm_matches_use_real_dependency_owners(self):
        for mode in ('image', 'ocr'):
            with self.subTest(mode=mode):
                self.run_probe(mode)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--probe']:
        interval_probe(*sys.argv[2:])
    else:
        unittest.main()
