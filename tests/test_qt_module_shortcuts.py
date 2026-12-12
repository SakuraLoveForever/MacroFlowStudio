"""Background tests for workflow module shortcuts (no QApplication, no windows)."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages.workflows import step_module_key


class StepModuleKeyTests(unittest.TestCase):
    def test_module_key_preferred_over_template(self) -> None:
        step = {"kind": "global_module", "config": {"module_key": "k1", "template": "a.png"}}
        self.assertEqual(step_module_key(step), "k1")

    def test_template_fallback(self) -> None:
        self.assertEqual(step_module_key({"config": {"template": "a.png"}}), "a.png")

    def test_missing_and_broken_config(self) -> None:
        self.assertEqual(step_module_key({}), "")
        self.assertEqual(step_module_key({"config": None}), "")
        self.assertEqual(step_module_key({"config": {"module_key": "  "}}), "")


if __name__ == "__main__":
    unittest.main()