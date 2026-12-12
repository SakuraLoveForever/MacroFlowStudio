"""Prove the unrelated failing methods are unchanged from HEAD without loading GUI."""
import ast
from pathlib import Path
import subprocess
import unittest

ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'AGENTS.md').is_file())


class ReworkProvenance(unittest.TestCase):
    def test_failing_owners_and_assertions_match_head(self):
        cases = (
            ('src/macroflow/ui/qt/pages/scripts.py', 'ScriptsPage', 'open_in_notepad'),
            ('src/macroflow/ui/qt/pages/modules.py', 'ModulesPage', '_reload'),
            ('tests/test_qt_document_file_actions.py', 'DocumentFileActionTests',
             'test_notepad_opens_the_original_saved_script_as_text'),
            ('tests/test_qt_document_file_actions.py', 'DocumentFileActionTests',
             'test_notepad_requires_an_open_saved_document'),
            ('tests/test_qt_startup_imports.py', 'QtStartupImportTests',
             'test_hidden_module_tables_wait_to_measure_columns_and_measure_once_when_visible'),
        )
        for filename, class_name, function_name in cases:
            with self.subTest(file=filename, function=function_name):
                head = subprocess.check_output(['git', 'show', f'HEAD:{filename}'], cwd=ROOT).decode('utf8')
                current = (ROOT / filename).read_text(encoding='utf8')
                def method(source):
                    cls = next(node for node in ast.parse(source).body if isinstance(node, ast.ClassDef) and node.name == class_name)
                    return ast.dump(next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == function_name))
                self.assertEqual(method(current), method(head))
