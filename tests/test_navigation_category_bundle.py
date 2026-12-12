"""Check the resource manifest without importing PyInstaller or running a build."""
import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class NavigationCategoryBundleTests(unittest.TestCase):
    def test_category_catalog_has_the_runtime_package_destination(self):
        spec = ROOT / 'MacroFlowStudio.spec'
        tree = ast.parse(spec.read_text(encoding='utf-8'), filename=str(spec))
        declaration = next(node for node in tree.body
                           if isinstance(node, ast.Assign)
                           and any(isinstance(target, ast.Name) and target.id == 'extra_catalogs'
                                   for target in node.targets))
        catalogs = eval(compile(ast.Expression(declaration.value), str(spec), 'eval'),
                        {'Path': Path, 'SPECPATH': str(ROOT)})
        source = ROOT / 'src/macroflow/execution/ssjj_quick_room_catalog.json'
        self.assertTrue(source.is_file())
        self.assertIn(('macroflow/execution/ssjj_quick_room_catalog.json', str(source), 'DATA'), catalogs)

    def test_editor_and_runner_analyses_collect_the_same_catalogs(self):
        tree = ast.parse((ROOT / 'MacroFlowStudio.spec').read_text(encoding='utf-8'))
        consumers = {
            node.target.value.id for node in tree.body
            if isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add)
            and isinstance(node.target, ast.Attribute) and node.target.attr == 'datas'
            and isinstance(node.target.value, ast.Name)
            and isinstance(node.value, ast.Name) and node.value.id == 'extra_catalogs'
        }
        self.assertTrue({'a', 'runner_analysis'}.issubset(consumers))
