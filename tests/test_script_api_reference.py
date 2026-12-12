"""脚本函数说明必须覆盖 ctx 的全部公开方法，避免文档和代码走散。"""
import inspect
import unittest

from macroflow.execution.python_script import ScriptContext
from macroflow.ui.qt.script_api_reference import documented_names, entries


def public_methods() -> set[str]:
    return {name for name, member in inspect.getmembers(ScriptContext, inspect.isfunction)
            if not name.startswith("_")}


class ScriptApiReferenceTests(unittest.TestCase):
    def test_every_public_ctx_method_is_documented(self):
        self.assertEqual(public_methods() - documented_names(), set())

    def test_documented_names_all_exist_on_ctx(self):
        self.assertEqual(documented_names() - public_methods(), set())

    def test_entries_are_grouped_and_carry_a_summary(self):
        rows = entries()
        self.assertTrue(rows)
        for title, items in rows:
            self.assertTrue(title.strip())
            self.assertTrue(items)
            for name, signature, summary, usage in items:
                self.assertTrue(signature.startswith(f"{name}("), signature)
                self.assertTrue(summary.strip() and summary != "（待补充）", name)

    def test_signatures_come_from_the_live_class(self):
        for _title, items in entries():
            for name, signature, _summary, _usage in items:
                method = getattr(ScriptContext, name)
                self.assertIn("self", inspect.signature(method).parameters)
                self.assertNotIn("self", signature)


if __name__ == "__main__":
    unittest.main()