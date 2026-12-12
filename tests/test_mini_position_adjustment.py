import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


class MiniPositionAdjustmentTests(unittest.TestCase):
    def test_recording_card_offers_two_corners_and_saves_selection_immediately(self):
        script = textwrap.dedent('''
            from types import MethodType, SimpleNamespace
            from PySide6.QtWidgets import QApplication, QComboBox, QLabel
            from macroflow.ui.qt.pages.settings import SettingsPage

            app = QApplication([])
            saved = []
            settings = {'execution_mini_position': [20, 40]}
            context = SimpleNamespace(settings=settings, save_settings=lambda: saved.append(dict(settings)))
            page = SimpleNamespace(context=context, _test_sound=lambda: None, _test_feishu=lambda: None,
                                   _adjust_mini_position=lambda: None)
            page._set = MethodType(SettingsPage._set, page)
            page._check = MethodType(SettingsPage._check, page)
            card = SettingsPage._build_recording_card(page)

            labels = [label.text() for label in card.findChildren(QLabel)]
            assert '执行小窗位置' in labels, labels
            corners = [combo for combo in card.findChildren(QComboBox) if combo.itemText(0) == '左下角']
            assert len(corners) == 1, corners
            combo = corners[0]
            assert [combo.itemText(i) for i in range(combo.count())] == ['左下角', '右下角']
            assert combo.currentText() == '右下角'
            assert not saved
            combo.setCurrentIndex(0)
            assert [snapshot['execution_mini_corner'] for snapshot in saved] == ['bottom_left']

            reloaded_card = SettingsPage._build_recording_card(page)
            combo = next(combo for combo in reloaded_card.findChildren(QComboBox)
                         if combo.itemText(0) == '左下角')
            assert combo.currentText() == '左下角'
        ''')
        proc = subprocess.run(
            [sys.executable, '-X', 'utf8', '-c', script],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding='utf-8', timeout=30,
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                 'PYTHONPATH': os.pathsep.join(['.deps', 'src'])},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
