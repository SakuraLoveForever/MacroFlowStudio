"""Theme contracts: every object name is styled, fits, and stays readable."""
import os
import re
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtCore import Qt

from macroflow.ui.qt import theme
from macroflow.ui.qt.theme import CONTROL_HEIGHT, PALETTE, STYLESHEET

def _linear(value: int) -> float:
    channel = value / 255
    return channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4


def luminance(color: str) -> float:
    red, green, blue = (int(color[index:index + 2], 16) for index in (1, 3, 5))
    return 0.2126 * _linear(red) + 0.7152 * _linear(green) + 0.0722 * _linear(blue)


def contrast(foreground: str, background: str) -> float:
    high, low = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def qt_sources() -> list[Path]:
    return sorted(Path(theme.__file__).parent.rglob("*.py"))


class ThemeCoverageTests(unittest.TestCase):
    def test_every_object_name_has_a_stylesheet_rule(self):
        names: set[str] = set()
        styled = STYLESHEET
        theme_file = Path(theme.__file__).resolve()
        for path in qt_sources():
            text = path.read_text(encoding="utf-8")
            names.update(re.findall(r'setObjectName\("([^"]+)"\)', text))
            if path.resolve() != theme_file:  # theme.py styles through STYLESHEET only
                styled += text
        self.assertTrue({"StudioTopShelf", "StudioNavigation", "StudioPhase"}.issubset(names))
        missing = sorted(name for name in names if f"#{name}" not in styled)
        self.assertEqual([], missing)

    def test_primary_button_label_meets_wcag_aa(self):
        for background in (PALETTE.accent_button, PALETTE.accent_strong, PALETTE.accent_deep):
            with self.subTest(background=background):
                self.assertGreaterEqual(contrast(PALETTE.on_accent, background), 4.5)

    def test_body_text_meets_wcag_aa(self):
        for background in (PALETTE.bg, PALETTE.surface, PALETTE.sidebar):
            with self.subTest(background=background):
                self.assertGreaterEqual(contrast(PALETTE.text, background), 4.5)

    def test_selection_and_disabled_text_stay_readable(self):
        self.assertGreaterEqual(contrast(PALETTE.text, PALETTE.selection), 4.5)
        self.assertGreaterEqual(contrast(PALETTE.muted, PALETTE.surface_alt), 4.5)
        self.assertGreaterEqual(contrast(PALETTE.text, PALETTE.success_fill), 4.5)
        self.assertGreaterEqual(contrast(PALETTE.text, PALETTE.danger_fill), 4.5)

    def test_dark_palette_matches_workbench_blueprint(self):
        colors = (PALETTE.bg, PALETTE.sidebar, PALETTE.surface, PALETTE.surface_alt)
        self.assertEqual(colors, ("#090C11", "#10151E", "#141B26", "#182130"))
        self.assertEqual(PALETTE.accent, "#38BDF8")
        for background in colors:
            with self.subTest(background=background):
                self.assertLess(luminance(background), .05)
        self.assertIn('QToolButton#BindingTitle:focus', STYLESHEET)

    def test_accent_focus_and_semantic_text_stay_readable(self):
        for foreground, background in (
            (PALETTE.accent, PALETTE.accent_soft),
            (PALETTE.success, PALETTE.success_soft),
            (PALETTE.danger, PALETTE.danger_soft),
            (PALETTE.warning, PALETTE.warning_soft),
        ):
            with self.subTest(foreground=foreground, background=background):
                self.assertGreaterEqual(contrast(foreground, background), 4.5)
        self.assertGreaterEqual(contrast(PALETTE.focus, PALETTE.surface), 3)

    def test_single_line_controls_share_height_without_nested_input_padding(self):
        for selector in ('QPushButton {', 'QTimeEdit, QComboBox {'):
            rule = STYLESHEET.split(selector, 1)[1].split('}', 1)[0]
            self.assertIn('min-height: 18px;', rule)
            self.assertIn('padding: 2px ', rule)
        inner_rule = STYLESHEET.split('QAbstractSpinBox > QLineEdit, QComboBox > QLineEdit {', 1)[1].split('}', 1)[0]
        self.assertIn('min-height: 0;', inner_rule)
        self.assertIn('padding: 0;', inner_rule)

    def test_secondary_dialog_controls_share_compact_spacing_and_can_grow(self):
        rule = STYLESHEET.split('QDialog QPushButton, QDialog QLineEdit, QDialog QComboBox,', 1)[1]
        rule = rule.split('}', 1)[0]
        self.assertIn('min-height: 18px;', rule)
        self.assertNotIn('max-height', rule)
        self.assertEqual(CONTROL_HEIGHT, 24)


class ApplyThemeTests(unittest.TestCase):
    """Theme installation keeps fonts, control guards and a native icon."""

    def test_theme_installation_keeps_input_guard_and_native_icon(self):
        app = MagicMock()
        app.allWidgets.return_value = ()
        with patch.object(theme, "app_icon", return_value="icon"), \
                patch.object(theme, "app_font", return_value="font"), \
                patch.object(theme, "QPalette", MagicMock()), \
                patch.object(theme, "install_combo_wheel_guard") as wheel_guard:
            theme.apply_theme(app)

        wheel_guard.assert_called_once_with(app)
        app.styleHints.return_value.setColorScheme.assert_called_once_with(Qt.ColorScheme.Dark)
        app.setAttribute.assert_called_once_with(Qt.AA_DontUseNativeDialogs, False)
        app.setWindowIcon.assert_called_once_with("icon")
        app.setStyleSheet.assert_called_once_with(theme.STYLESHEET)
        app.setStyle.assert_called_once_with("Fusion")

    def test_font_scale_visits_each_concrete_widget_once(self):
        app = MagicMock()
        first, second = object(), object()
        app.allWidgets.return_value = [first, second]
        with (patch.object(theme, "app_font", return_value="font") as font,
              patch.object(theme, "apply_role_font") as apply_widget):
            theme.apply_font_scale(app, 110)
        app.setProperty.assert_called_once_with(theme.FONT_SCALE_KEY, 110)
        font.assert_called_once_with(10)
        app.setFont.assert_called_once_with("font")
        self.assertEqual(apply_widget.call_args_list, [unittest.mock.call(first), unittest.mock.call(second)])

    def test_reapplying_theme_keeps_native_file_dialogs_enabled(self):
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-c', textwrap.dedent('''
                from PySide6.QtCore import Qt
                from PySide6.QtWidgets import QApplication, QFileDialog
                from macroflow.ui.qt.widgets.common import migrated_button
                from macroflow.ui.qt.theme import tabler_icon
                from macroflow.ui.qt.theme import STYLESHEET, apply_theme

                app = QApplication([])
                apply_theme(app)
                style = app.style()
                button = migrated_button("继续", icon=tabler_icon("player-play"))
                button.ensurePolished()
                for scale in (90, 110):
                    app.setAttribute(Qt.AA_DontUseNativeDialogs, True)
                    apply_theme(app, scale)
                    assert not app.testAttribute(Qt.AA_DontUseNativeDialogs)
                    assert app.styleSheet() == STYLESHEET
                    assert app.style() is style
                    assert button.font().pointSizeF() == scale / 10
                for accept_mode, file_mode in (
                    (QFileDialog.AcceptOpen, QFileDialog.ExistingFile),
                    (QFileDialog.AcceptSave, QFileDialog.AnyFile),
                    (QFileDialog.AcceptOpen, QFileDialog.Directory),
                ):
                    dialog = QFileDialog()
                    dialog.setAcceptMode(accept_mode)
                    dialog.setFileMode(file_mode)
                    assert not dialog.testOption(QFileDialog.DontUseNativeDialog)
                    assert not dialog.isVisible()
            ''')],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
            timeout=30, encoding='utf-8',
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen', 'PYTHONUTF8': '1'},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
