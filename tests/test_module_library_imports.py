"""Optional pinyin dictionaries load only when batch script sorting needs them."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


def _fresh_app_import_and_batch():
    check = unittest.TestCase()
    check.assertFalse('pypinyin' in sys.modules, 'pypinyin loaded before app import')
    from macroflow.ui.qt import app
    check.assertTrue(callable(app.run))
    check.assertTrue(isinstance(app.MainWindow, type))
    check.assertFalse('pypinyin' in sys.modules, 'app import eagerly loaded pypinyin')
    from macroflow.core import storage
    from macroflow.services import module_library

    folder = ROOT / '.tmp' / 'macro-startup-imports' / 'tests'
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as temporary:
        root = Path(temporary)
        for name in ('张三', '阿明', '白云'):
            (root / f'{name}.json').write_text(json.dumps({'name': name, 'actions': []}), encoding='utf-8')
        settings = {key: '' for _, key, _ in storage.SCRIPT_CATEGORY_DIRS}
        settings['level_scripts_dir'] = str(root)
        expected = [root / f'{name}.json' for name in ('阿明', '白云', '张三')]
        check.assertEqual(module_library.configured_script_files(settings), expected)
        loaded = sys.modules['pypinyin']
        check.assertEqual(module_library.configured_script_files(settings), expected)
        check.assertIs(sys.modules['pypinyin'], loaded)


def fresh_import_suite():
    """Factory selected explicitly by a new guarded process, not suite discovery."""
    return unittest.TestSuite([unittest.FunctionTestCase(_fresh_app_import_and_batch)])


class ModuleLibraryImportTests(unittest.TestCase):
    def test_app_import_defers_pinyin_until_first_real_batch_and_reuses_it(self):
        result = subprocess.run([sys.executable, str(ROOT/'tests/run_headless.py'),
                                 'tests.test_module_library_imports.fresh_import_suite'],
                                cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Ran 1 test', result.stderr)
        self.assertNotIn('skipped=', result.stderr)

    def test_pinyin_keys_keep_chinese_polyphone_digits_english_and_empty_semantics(self):
        from macroflow.services.module_library import pinyin_sort_key
        cases = [
            ('张三', ('zhangsan', '张三')), ('阿明', ('aming', '阿明')),
            ('重庆', ('chongqing', '重庆')), ('重阳', ('chongyang', '重阳')),
            ('行走', ('xingzou', '行走')), ('银行', ('yinhang', '银行')),
            ('10', ('10', '10')), ('2', ('2', '2')),
            ('ABC', ('abc', 'abc')), ('abc', ('abc', 'abc')),
            ('  白云  ', ('baiyun', '白云')), ('', ('', '')), (None, ('none', 'none')),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(pinyin_sort_key(value), expected)
        names = [value for value, _ in cases]
        self.assertEqual(sorted(names, key=pinyin_sort_key),
                         ['', '10', '2', 'ABC', 'abc', '阿明', '  白云  ', '重庆',
                          '重阳', None, '行走', '银行', '张三'])
