"""The plugin page does not expose timer-plugin configuration."""
import ast
from pathlib import Path
import unittest


class PluginPageTests(unittest.TestCase):
    def test_legacy_plugin_page_has_no_timer_entry_or_card(self):
        path = Path(__file__).parents[1] / "src/macroflow/ui/app/plugins_page.py"
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        page = next(node for node in tree.body
                    if isinstance(node, ast.ClassDef) and node.name == "PluginsPage")
        methods = {node.name: node for node in page.body if isinstance(node, ast.FunctionDef)}
        init_source = ast.get_source_segment(source, methods["__init__"])
        cards_source = ast.get_source_segment(source, methods["rebuild_cards"])

        self.assertNotIn("新增定时插件", init_source)
        self.assertNotIn("get_interval_plugins", init_source)
        self.assertNotIn('"interval"', cards_source)
        self.assertNotIn("'interval'", cards_source)


if __name__ == "__main__":
    unittest.main()
