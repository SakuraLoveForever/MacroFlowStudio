"""Execute test fixtures without leaking their Qt platform into later workers."""
import os
from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock, patch

from PySide6 import QtWidgets


TESTS = Path(__file__).resolve().parent
PLATFORM = "QT_QPA_PLATFORM"


class HeadlessEnvironmentIsolationTests(unittest.TestCase):
    def test_qt_model_module_execution_preserves_platform(self):
        for original in (None, "", "windows", "offscreen"):
            with self.subTest(original=original), patch.object(os, 'environ', dict(os.environ)):
                os.environ.pop(PLATFORM, None)
                if original is not None:
                    os.environ[PLATFORM] = original
                before = dict(os.environ)
                namespace = runpy.run_path(str(TESTS / "test_qt_models.py"))
                self.assertIn("ActionModelTests", namespace)
                self.assertEqual(dict(os.environ), before)

    def check_editor_setup(self, outcome, *, existing=False):
        for original in (None, "", "windows", "offscreen"):
            with self.subTest(original=original), patch.object(os, 'environ', dict(os.environ)):
                os.environ.pop(PLATFORM, None)
                if original is not None:
                    os.environ[PLATFORM] = original
                before = dict(os.environ)
                editor = runpy.run_path(str(TESTS / "test_ssjj_aim.py"))["AimEditorTests"]
                app = object()
                arguments = [str(TESTS / 'test_ssjj_aim.py')]
                if original is None:
                    arguments += ['-platform', 'offscreen']
                failure = None if outcome is None else outcome('fixture application construction')

                def construct(actual):
                    self.assertEqual(actual, arguments)
                    self.assertEqual(dict(os.environ), before)
                    if failure is not None:
                        raise failure
                    return app

                application = Mock(side_effect=construct)
                application.instance.return_value = app if existing else None
                with patch.object(QtWidgets, "QApplication", application):
                    if outcome is None:
                        editor.setUpClass()
                        self.assertIs(editor.app, app)
                    else:
                        with self.assertRaisesRegex(outcome, "fixture application construction") as caught:
                            editor.setUpClass()
                        self.assertIs(caught.exception, failure)
                application.instance.assert_called_once_with()
                if existing:
                    application.assert_not_called()
                else:
                    application.assert_called_once_with(arguments)
                self.assertEqual(dict(os.environ), before)

    def test_editor_setup_restores_environment_after_success(self):
        self.check_editor_setup(None)

    def test_editor_setup_restores_environment_with_existing_application(self):
        self.check_editor_setup(None, existing=True)

    def test_editor_setup_restores_environment_after_error(self):
        self.check_editor_setup(RuntimeError)

    def test_editor_setup_restores_environment_after_skip(self):
        self.check_editor_setup(unittest.SkipTest)

    def test_original_headless_constructor_guard_still_skips_and_restores_environment(self):
        # Delegate to the runner guard without invoking Shiboken's singleton __new__.
        constructor_guard = QtWidgets.QApplication.__init__
        self.assertIsInstance(constructor_guard, Mock)
        for original in (None, "", "windows", "offscreen"):
            with self.subTest(original=original), patch.object(os, 'environ', dict(os.environ)):
                os.environ.pop(PLATFORM, None)
                if original is not None:
                    os.environ[PLATFORM] = original
                before = dict(os.environ)
                editor = runpy.run_path(str(TESTS / "test_ssjj_aim.py"))["AimEditorTests"]
                arguments = [str(TESTS / 'test_ssjj_aim.py')]
                if original is None:
                    arguments += ['-platform', 'offscreen']
                application = Mock(side_effect=constructor_guard)
                application.instance.return_value = None
                with patch.object(QtWidgets, "QApplication", application):
                    with self.assertRaisesRegex(unittest.SkipTest, "requires a real window"):
                        editor.setUpClass()
                application.assert_called_once_with(arguments)
                self.assertEqual(dict(os.environ), before)


if __name__ == "__main__":
    unittest.main()
