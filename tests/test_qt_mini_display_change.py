import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QAbstractAnimation, QPoint, QRect

from macroflow.ui.qt import execution_mini as module


class MiniDisplayChangeTests(unittest.TestCase):
    def window(self, area, *, collapsed=False):
        anchor = QRect(
            area['left'] + area['width'] - module.WIDTH,
            area['top'] + area['height'] - module.HEIGHT,
            module.WIDTH, module.HEIGHT,
        )
        window = SimpleNamespace(
            context=SimpleNamespace(settings={'execution_mini_edge_hide': collapsed,
                                              'execution_mini_position': [anchor.x(), anchor.y()]},
                                    save_settings=Mock()),
            isVisible=Mock(return_value=True), winId=lambda: 1, _recording=False, _map_expanded=False,
            _anchor=anchor, _tab=None, _collapsed=collapsed, _work_area=lambda at=None: area.copy(),
            _transition=Mock(**{'state.return_value': QAbstractAnimation.Stopped}),
            _collapse_timer=Mock(), _clock_timer=Mock(), _clock=Mock(**{'isValid.return_value': False}),
            badge=Mock(), container=Mock(), clock_label=Mock(), _rect=anchor,
            step_label=Mock(), action_label=Mock(), underMouse=Mock(return_value=False),
            _refresh_minimap=Mock(),
        )
        for name in ('_expanded_height', '_corner_rect', '_edge_tab', '_badge_rect',
                     '_finish_transition', '_reflow_for_display', '_check_display_geometry',
                     '_set_collapsed'):
            setattr(window, name, MethodType(getattr(module.ExecutionMiniWindow, name), window))
        window.setGeometry = Mock(side_effect=lambda *args: setattr(window, '_rect', QRect(*args)))
        window.geometry = lambda: window._rect
        window._place = window.setGeometry
        return window

    def test_clock_recovers_when_display_geometry_updates_after_the_screen_signal(self):
        for collapsed in (False, True):
            with self.subTest(collapsed=collapsed):
                area = {'left': 1920, 'top': -100, 'width': 1920, 'height': 1080}
                window = self.window(area, collapsed=collapsed)
                saved = list(window.context.settings['execution_mini_position'])
                with (patch.object(module, 'set_rounded_window'),
                      patch.object(module.QCursor, 'pos', return_value=QPoint())):
                    # Qt can still expose the previous work area at the one-shot reflow.
                    window._reflow_for_display()
                    self.assertEqual(window._anchor.topLeft(), QPoint(*saved))
                    area.update(width=1024, height=640)
                    module.ExecutionMiniWindow._tick_clock(window)
                    self.assertEqual(window._anchor, QRect(2656, 464, 288, 76))
                    self.assertTrue(QRect(1920, -100, 1024, 640).contains(window.geometry()))
                    self.assertEqual(window._collapsed, collapsed)
                    window._place.reset_mock()
                    module.ExecutionMiniWindow._tick_clock(window)
                    window._place.assert_not_called()
                self.assertEqual(window.context.settings['execution_mini_position'], saved)
                window.context.save_settings.assert_not_called()

    def test_clock_repairs_late_window_move_without_interrupting_animation(self):
        area = {'left': 0, 'top': 0, 'width': 1024, 'height': 640}
        window = self.window(area)
        window._rect = window._anchor.translated(800, 400)
        window.isVisible.return_value = False
        module.ExecutionMiniWindow._tick_clock(window)
        window._clock_timer.stop.assert_called_once()
        window._place.assert_not_called()
        window.isVisible.return_value = True
        window._transition.state.return_value = QAbstractAnimation.Running
        module.ExecutionMiniWindow._tick_clock(window)
        window._place.assert_not_called()
        window._transition.state.return_value = QAbstractAnimation.Stopped
        module.ExecutionMiniWindow._tick_clock(window)
        self.assertEqual(window.geometry(), window._anchor)

    def test_display_changes_recover_expanded_and_collapsed_hud_without_showing_hidden_hud(self):
        script = textwrap.dedent('''
            from types import SimpleNamespace
            from unittest.mock import patch
            from PySide6.QtCore import QAbstractAnimation, QRect
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt import execution_mini as module

            app = QApplication([])
            context = SimpleNamespace(
                settings={'execution_mini_position': [1480, 840]},
                save_settings=lambda: None,
                playback=SimpleNamespace(paused=False), toggle_pause=lambda: None,
            )
            with patch.object(module, 'make_window_no_activate'), patch.object(module, 'set_rounded_window'):
                window = module.ExecutionMiniWindow(context)
                area = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
                window._work_area = lambda at=None: area.copy()
                window.show_for('执行中')
                window._clock_timer.stop()
                screen = app.primaryScreen()

                # Resolution shrinks while the HUD is still logically visible.
                area.update(width=1024, height=640)
                screen.availableGeometryChanged.emit(QRect(0, 0, 1024, 640))
                app.processEvents()
                assert window.geometry() == QRect(736, 564, 288, 76), window.geometry()
                assert window._anchor == window.geometry()

                # A scaling change has the same effect on logical desktop space.
                area.update(width=800, height=600)
                screen.logicalDotsPerInchChanged.emit(144.0)
                app.processEvents()
                assert window.geometry() == QRect(512, 524, 288, 76), window.geometry()

                # Finish a collapse on the old desktop, then change its work area.
                context.settings['execution_mini_edge_hide'] = True
                window._tab = window._edge_tab(window.x(), window.y())
                window.collapse()
                window._transition.stop()
                window._finish_transition()
                area.update(width=640, height=480)
                screen.geometryChanged.emit(QRect(0, 0, 640, 480))
                app.processEvents()
                assert window._collapsed
                assert QRect(0, 0, 640, 480).contains(window.geometry()), window.geometry()
                assert QRect(0, 0, 640, 480).contains(window._anchor), window._anchor
                window.expand()
                window._transition.stop()
                window._place(window._anchor)
                assert QRect(0, 0, 640, 480).contains(window.geometry())

                # Removing a monitor during an animation must invalidate its target.
                window._animate_to(QRect(2000, 1000, 288, 76))
                app.screenRemoved.emit(screen)
                app.processEvents()
                assert window._transition.state() == QAbstractAnimation.Stopped
                assert QRect(0, 0, 640, 480).contains(window.geometry())

                # A manually hidden HUD must stay hidden after display changes.
                window.hide()
                screen.geometryChanged.emit(QRect(0, 0, 640, 480))
                app.processEvents()
                assert not window.isVisible()
                assert context.settings['execution_mini_position'] == [1480, 840]
                window.shutdown()
        ''')
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-c', script],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
            timeout=30,
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                 'PYTHONPATH': os.pathsep.join(['.deps', 'src'])},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
