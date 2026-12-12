"""Integer percentage controls preserve normalized recognition thresholds."""
import ast
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from macroflow.ui.qt.widgets import numeric


class IntegerNumericFieldsTests(unittest.TestCase):
    def test_adventure_seconds_do_not_drift_when_reopening_saved_minutes(self):
        for seconds in (1, 31, 62, 420, 604800):
            with self.subTest(seconds=seconds):
                minutes = seconds / 60
                for _ in range(3):
                    restored = numeric.seconds_from_minutes(minutes)
                    self.assertEqual(restored, seconds)
                    minutes = restored / 60
        self.assertEqual(numeric.seconds_from_minutes(0.02), 2)

    def test_threshold_percentages_round_trip_without_becoming_one(self):
        for ratio, shown in ((0.85, 85), (0.1, 10), (1.0, 100), (0.93, 93)):
            with self.subTest(ratio=ratio), patch.object(numeric, 'QSpinBox') as create:
                field = numeric.percentage_spin(ratio)
                field.setValue.assert_called_once_with(shown)
                field.setRange.assert_called_once_with(10, 100)
                field.value.return_value = shown
                self.assertEqual(numeric.percentage_value(field), ratio)

    def test_qt_numeric_inputs_do_not_construct_decimal_spin_boxes(self):
        root = Path(__file__).resolve().parents[1] / 'src/macroflow/ui/qt'
        found = []
        for path in root.rglob('*.py'):
            tree = ast.parse(path.read_text(encoding='utf-8-sig'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                        and node.func.id == 'QDoubleSpinBox':
                    found.append(str(path.relative_to(root)))
        self.assertEqual(found, [])


if __name__ == '__main__':
    unittest.main()
