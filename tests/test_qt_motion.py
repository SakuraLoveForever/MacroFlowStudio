"""Tests for native 60fps Ink Obsidian Dark motion primitives."""
import os
import subprocess
import sys
import textwrap
import unittest


class QtMotionTests(unittest.TestCase):
    def _run_qt(self, body: str) -> None:
        code = textwrap.dedent("""
            from PySide6.QtCore import QAbstractAnimation, QEasingCurve, Qt
            from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QVBoxLayout, QWidget
            from macroflow.ui.qt import motion
            from macroflow.ui.qt.theme import PALETTE, apply_theme
            from macroflow.ui.qt.widgets.toggle import ToggleSwitch
            app = QApplication([])
            apply_theme(app)
        """) + textwrap.dedent(body)
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", "-c", code],
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8"),
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_sliding_nav_indicator_respects_reduced_motion_and_tracks_targets(self):
        self._run_qt("""
            rail = QWidget()
            rail.resize(188, 320)
            layout = QVBoxLayout(rail)
            b1 = QPushButton("工作台", rail)
            b2 = QPushButton("多任务", rail)
            b1.setFixedHeight(32)
            b2.setFixedHeight(32)
            layout.addWidget(b1)
            layout.addWidget(b2)
            layout.activate()
            indicator = motion.SlidingNavIndicator(rail)
            app.setProperty("ui_reduce_motion", True)
            indicator.move_to(b1, animate=False)
            assert not indicator.isHidden()
            y1 = indicator.y()
            indicator.move_to(b2, animate=True)
            assert indicator.y() > y1
            assert indicator._anim.state() != QAbstractAnimation.Running
            indicator.move_to(None)
            assert indicator.isHidden()
        """)

    def test_live_pulse_dot_phases_and_timer_lifecycle(self):
        self._run_qt("""
            dot = motion.LivePulseDot()
            assert dot._phase_color().name().upper() == PALETTE.muted.upper()
            dot.set_phase("running")
            assert dot._phase_color().name().upper() == PALETTE.success.upper()
            dot.set_phase("recording")
            assert dot._phase_color().name().upper() == PALETTE.danger.upper()
            dot.set_phase("paused")
            assert dot._phase_color().name().upper() == PALETTE.warning.upper()
            dot.set_phase("idle")
            assert dot._anim.state() != QAbstractAnimation.Running
        """)

    def test_page_enter_and_toggle_spring_curve(self):
        self._run_qt("""
            app.setProperty("ui_reduce_motion", True)
            page = QWidget()
            motion.animate_page_enter(page)
            assert page.graphicsEffect() is None
            dialog = QDialog()
            motion.animate_dialog_pop(dialog)
            toggle = ToggleSwitch("雅致律动")
            assert toggle._motion.duration() == 160
            assert toggle._motion.easingCurve().type() == QEasingCurve.OutBack
        """)
