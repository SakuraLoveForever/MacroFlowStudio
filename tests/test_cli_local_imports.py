"""Keep complete CLI registration independent of execution-only dependencies."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from contextlib import redirect_stdout


ROOT = Path(__file__).resolve().parents[1]
HEAVY_FAMILIES = ('cv2', 'numpy', 'mss', 'macroflow.execution.player')


def install_probe_guards(after_import=None):
    """Block desktop/network work without preloading project dependencies."""
    import importlib.machinery
    import threading

    def reject(*_args, **_kwargs):
        raise AssertionError('CLI import probe forbids runtime side effects')

    def audit(event, args):
        if (event.startswith('socket.') or event in
                {'subprocess.Popen', 'os.system', 'os.startfile', 'os.startfile/2'}):
            reject()
        if event == 'open':
            _, mode, flags = args
            if ((mode and any(char in mode for char in 'wax+')) or
                    flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)):
                reject()

    class GuardLoader:
        def __init__(self, original):
            self.original = original

        def create_module(self, spec):
            return self.original.create_module(spec)

        def exec_module(self, module):
            self.original.exec_module(module)
            if module.__name__ == 'macroflow.input.wininput':
                for name in ('SendInput', 'mouse_event', 'keybd_event', 'SetCursorPos',
                             'SetForegroundWindow', 'PostMessageW', 'SendMessageW',
                             'SetWindowsHookExW', 'SetWindowsHookExA'):
                    setattr(module.user32, name, reject)
            else:
                for name in ('capture_bgr', 'capture_image', 'capture_pil', 'import_plugin'):
                    if hasattr(module, name):
                        setattr(module, name, reject)
            if after_import and module.__name__ in after_import:
                after_import[module.__name__](module)

    class GuardFinder:
        def find_spec(self, fullname, path=None, target=None):
            if (fullname.split('.')[0] in {'PySide6', 'tkinter', '_tkinter', 'pynput'} or
                    fullname.startswith(('macroflow.ui.app', 'ssjj_memory_plugin'))):
                reject()
            if fullname in {'macroflow.input.wininput', 'macroflow.core.image_match',
                            'macroflow.execution.memory_plugin', *(after_import or {})}:
                spec = importlib.machinery.PathFinder.find_spec(fullname, path, target)
                spec.loader = GuardLoader(spec.loader)
                return spec
            return None

    sys.addaudithook(audit)
    sys.meta_path.insert(0, GuardFinder())
    threading.Thread.start = reject
    assert not any(name.startswith('macroflow') for name in sys.modules)
    assert not any(name == family or name.startswith(family + '.')
                   for name in sys.modules for family in HEAVY_FAMILIES)


def cli_import_probe():
    """Run only real read-only parser commands, with no headless prewarming."""
    install_probe_guards()
    from macroflow import cli

    outputs = []
    for args in (['action', 'list'], ['--help'], ['interval', '--help'], ['script', '--help'],
                 ['script', 'import-zeustool-screen', '--help']):
        with redirect_stdout(io.StringIO()) as output:
            try:
                status = cli.main(args)
            except SystemExit as exc:
                status = exc.code
        assert status == 0, (args, status)
        outputs.append(output.getvalue())
    print(json.dumps({'outputs': outputs, 'modules': sorted(sys.modules)}, ensure_ascii=False))


def runtime_import_probe(branch):
    """Load each real dependency for the first time, then fake only its IO seam."""
    from types import SimpleNamespace
    from threading import Event
    from concurrent.futures import CancelledError

    calls = []
    plugin_error = RuntimeError('fixture plugin boundary')

    def patch_plugin(module):
        def load():
            raise plugin_error
        module.import_plugin = load

    def patch_player(module):
        module.running_process_names = lambda: {'client.exe'}

    def patch_image(module):
        def find(*args, **kwargs):
            calls.append((args, kwargs))
            return object()
        module.find_template = find

    def patch_ocr(module):
        module.recognize_region_with_boxes = lambda *args, **kwargs: ('123', [])

    def patch_launch(module):
        module.initialized_battle_launch = lambda process, room: calls.append((process, room)) or False

    install_probe_guards({'macroflow.execution.player': patch_player,
                          'macroflow.core.image_match': patch_image,
                          'macroflow.core.ocr': patch_ocr,
                          'macroflow.execution.memory_plugin': patch_plugin,
                          'macroflow.execution.adventure_battle_exit': patch_launch})
    if branch == 'challenge':
        from macroflow.execution.ssjj_challenge_actions import challenge_process
        assert challenge_process(SimpleNamespace(_created_challenge_battle=None)) is None
        assert 'macroflow.execution.adventure_battle_exit' not in sys.modules
        process = object()
        try:
            challenge_process(SimpleNamespace(_created_challenge_battle=SimpleNamespace(
                process=process, room_id='fixture')))
        except RuntimeError as exc:
            assert str(exc) == '刚创建的房间已离开或发生变化，已停止动作。'
        else:
            raise AssertionError('unconfirmed challenge process was accepted')
        assert calls == [(process, 'fixture')]
        print('runtime branch passed: ' + branch)
        return
    from macroflow import cli
    with redirect_stdout(io.StringIO()):
        assert cli.main(['action', 'list']) == 0
    assert not any(name == family or name.startswith(family + '.')
                   for name in sys.modules for family in HEAVY_FAMILIES)
    from macroflow.services.module_probe import recognize_module_once
    cancel = Event()
    cancel.set()
    try:
        recognize_module_once({}, cancel=cancel)
    except CancelledError:
        pass
    else:
        raise AssertionError('cancelled probe did not preserve CancelledError')
    for obj in ({'recognize': 'process'}, {'recognize': 'number'}, {'recognize': 'unknown'}):
        try:
            recognize_module_once(obj)
        except ValueError:
            pass
        else:
            raise AssertionError('invalid recognition was accepted')
    assert not any(name == family or name.startswith(family + '.')
                   for name in sys.modules for family in HEAVY_FAMILIES)
    if branch == 'process':
        assert recognize_module_once({'recognize': 'process', 'process_name': ' CLIENT.EXE '}) == (
            True, '进程 client.exe 存在。')
        assert 'macroflow.execution.player' in sys.modules
    elif branch == 'image':
        assert recognize_module_once({'template': 'fixture.png', 'threshold': .9}) == (
            True, '已识别到模板图片。')
        assert len(calls) == 1 and calls[0][0][1:] == (.9, None)
        assert 'macroflow.core.image_match' in sys.modules
    elif branch == 'ocr':
        assert recognize_module_once({'recognize': 'text', 'expected_text': '123'}) == (
            True, '识别文字：123')
        assert recognize_module_once({'recognize': 'number', 'region': [0, 0, 2, 2]}) == (
            True, '读取数字：123')
        assert 'macroflow.core.ocr' in sys.modules
    elif branch == 'interval':
        from macroflow.cli_interval import _load_configs, _validate_actions
        assert 'macroflow.services.interval_plugins' not in sys.modules
        assert _load_configs({}) == []
        from macroflow.services.interval_plugins import SETTINGS_KEY
        assert _load_configs({SETTINGS_KEY: [{'id': 'fixture'}]}) == [{'id': 'fixture'}]
        assert 'macroflow.execution.ssjj_navigation_maps' not in sys.modules
        from macroflow.services.actions import action_defaults
        _validate_actions([{'type': 'delay', 'ms': 1}], {})
        _validate_actions([{**action_defaults('ssjj_mojin_navigate'), 'map_id': 47,
                            'target': [6127, 4352, 968]}], {})
        assert 'macroflow.execution.ssjj_navigation_maps' in sys.modules
    elif branch == 'aim':
        from macroflow.execution.ssjj_aim import run_aim_action
        from macroflow.services.actions import action_defaults
        assert 'macroflow.execution.player.control' not in sys.modules
        try:
            run_aim_action(SimpleNamespace(), action_defaults('ssjj_aim'))
        except RuntimeError as exc:
            assert exc is plugin_error
        else:
            raise AssertionError('aim did not reach the plugin boundary')
        assert 'macroflow.execution.player.control' in sys.modules
    else:
        raise AssertionError(branch)
    print('runtime branch passed: ' + branch)


class CliLocalImportTests(unittest.TestCase):
    def run_child(self, *args):
        env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'utf-8',
               'MACROFLOW_DISABLE_FEISHU': '1'}
        env['PYTHONPATH'] = os.pathsep.join(str(ROOT / path) for path in
                                          ('.tmp/dev-deps', '.deps', 'src', '.'))
        child = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), *args],
                               cwd=ROOT, env=env, capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
        return child.stdout

    def test_full_catalogue_and_help_do_not_import_execution_dependencies(self):
        from macroflow import cli
        from macroflow.core.action_catalog import ACTION_SPECS

        expected = json.dumps([
            {'key': spec.key, 'label': spec.label, 'group': spec.group, 'defaults': spec.factory()}
            for spec in ACTION_SPECS.values()
        ], ensure_ascii=False) + '\n'
        help_outputs = []
        for args in (['--help'], ['interval', '--help'], ['script', '--help'],
                     ['script', 'import-zeustool-screen', '--help']):
            with redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit) as exit:
                cli.main(args)
            self.assertEqual(exit.exception.code, 0)
            help_outputs.append(output.getvalue())
        result = json.loads(self.run_child('--probe'))
        self.assertEqual(result['outputs'], [expected, *help_outputs])
        self.assertEqual(len(json.loads(expected)), 47)
        self.assertIn('ssjj_account_login', {row['key'] for row in json.loads(expected)})
        cold_families = (*HEAVY_FAMILIES, 'macroflow.execution', 'macroflow.input',
                         'macroflow.ui', 'macroflow.services.actions',
                         'macroflow.services.session', 'macroflow.services.workflow',
                         'PySide6', 'tkinter')
        loaded = [name for name in result['modules'] if any(
            name == family or name.startswith(family + '.') for family in cold_families)]
        self.assertEqual(loaded, [], 'Registration loaded execution-only dependencies')

    def test_first_use_loads_dependencies_at_the_real_runtime_branches(self):
        for branch in ('process', 'image', 'ocr', 'challenge', 'interval', 'aim'):
            with self.subTest(branch=branch):
                self.assertEqual(self.run_child('--runtime-probe', branch),
                                 'runtime branch passed: ' + branch + '\n')


if __name__ == '__main__':
    if sys.argv[1:] == ['--probe']:
        cli_import_probe()
    elif sys.argv[1:2] == ['--runtime-probe']:
        runtime_import_probe(sys.argv[2])
    else:
        unittest.main()
