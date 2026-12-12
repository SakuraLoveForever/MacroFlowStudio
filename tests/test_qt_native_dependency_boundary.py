"""Source/runtime collection boundaries; no application or QWidget construction."""
import ast
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
LEGACY = re.compile(r'qfluentwidgets|qframelesswindow|darkdetect|pyside6[-_]fluent[-_]widgets|pysidesix[-_]frameless[-_]window', re.I)


class NativeDependencyBoundaryTests(unittest.TestCase):
    def test_application_has_no_fluent_import_or_embedded_source_dependency(self):
        # Restoring an import, dynamic import string, or embedded GUI snippet breaks this boundary.
        paths = [*ROOT.joinpath('src').rglob('*.py'), *ROOT.joinpath('tests').rglob('*.py')]
        failures = []
        for path in paths:
            if path.resolve() == Path(__file__).resolve():
                continue
            for number, line in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1):
                if LEGACY.search(line):
                    failures.append(f'{path.relative_to(ROOT)}:{number}: {line.strip()}')
        self.assertEqual(failures, [])

    def test_qt_requirements_do_not_install_fluent_widgets(self):
        requirements = ROOT.joinpath('requirements-qt.txt').read_text(encoding='utf-8')
        self.assertIsNone(LEGACY.search(requirements))
        self.assertEqual([line for line in requirements.splitlines() if line and not line.startswith('#')],
                         ['PySide6-Essentials==6.12.0', 'shiboken6==6.12.0'])

    def test_resource_and_collection_entries_have_no_legacy_payload(self):
        paths = [*ROOT.glob('*.spec'), *ROOT.glob('*.ps1'), *ROOT.glob('*.bat'),
                 *ROOT.glob('requirements*.txt'), *ROOT.joinpath('tools').rglob('*.py')]
        assets = list(ROOT.joinpath('src/macroflow/ui/assets').rglob('*'))
        failures = []
        for path in paths + assets:
            if not path.is_file():
                continue
            content = path.read_bytes()
            if LEGACY.search(str(path.relative_to(ROOT))) or LEGACY.search(content.decode('utf-8', errors='ignore')):
                failures.append(str(path.relative_to(ROOT)))
        self.assertEqual(failures, [])

    def test_main_and_source_window_size_contracts_remain_available(self):
        from macroflow.ui.qt.app import DEFAULT_SIZE, MIN_SIZE
        self.assertEqual(DEFAULT_SIZE.toTuple(), (820, 480))
        self.assertEqual(MIN_SIZE.toTuple(), (600, 312))
        tree = ast.parse(ROOT.joinpath('src/macroflow/ui/qt/script_editor_window.py').read_text(encoding='utf-8'))
        calls = {(node.func.attr, tuple(arg.value for arg in node.args)) for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                 and node.func.attr in ('resize', 'setMinimumSize')
                 and all(isinstance(arg, ast.Constant) for arg in node.args)}
        self.assertIn(('resize', (1100, 740)), calls)
        self.assertIn(('setMinimumSize', (720, 480)), calls)

    def test_migrated_entry_accessible_labels_remain_explicit(self):
        for name, labels in {
            'app.py': ('主导航', '搜索命令，Ctrl+K', '脚本文件', '保存脚本'),
            'widgets/search.py': ('清空搜索', '搜索'),
            'pages/settings.py': ('减少动效',),
            'python_source_editor.py': ('脚本源码',),
        }.items():
            tree = ast.parse(ROOT.joinpath('src/macroflow/ui/qt', name).read_text(encoding='utf-8'))
            actual = {node.args[0].value for node in ast.walk(tree) if isinstance(node, ast.Call)
                      and isinstance(node.func, ast.Attribute) and node.func.attr == 'setAccessibleName'
                      and node.args and isinstance(node.args[0], ast.Constant)}
            with self.subTest(source=name):
                self.assertTrue(set(labels).issubset(actual))
