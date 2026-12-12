import os
import subprocess
import sys
import textwrap
import unittest


_SETUP = """
from unittest.mock import Mock, patch
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from macroflow.ui.qt import battle_map_dialog as ui

app = QApplication([])
state = {
    'map_id': 47, 'battle_id': 'round', 'route_token': 'route', 'active': True,
    'stale': False, 'position': (1500, 1000, 100), 'yaw': 25, 'route_status': '',
    'trail': (((1000, 1000, 100), (1500, 1000, 100)),),
    'plan': ((1500, 1000, 100), (2000, 1000, 100)), 'exit': (2000, 1000, 100),
    'replay': ((0., (1000, 1000, 100), 10, False),
               (1., (1500, 1000, 100), 25, False),
               (2., (2500, 1000, 100), 45, True)),
}
image = QImage(800, 800, QImage.Format_RGB32)
image.fill(Qt.black)
request = Mock(return_value=True)
with patch.object(ui, '_map_image', return_value=image):
    dialog = ui.BattleMapDialog(snapshot=lambda: state.copy(), request_target=request)
"""


class BattleMapDialogTests(unittest.TestCase):
    def run_qt(self, code):
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-c', _SETUP + textwrap.dedent(code)],
            env=dict(os.environ, QT_QPA_PLATFORM='offscreen'),
            capture_output=True, text=True, encoding='utf-8', timeout=25,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_selection_only_controls_and_read_only_replay(self):
        self.run_qt("""
            assert dialog.windowFlags() & Qt.WindowDoesNotAcceptFocus
            assert dialog.testAttribute(Qt.WA_ShowWithoutActivating)
            assert dialog.testAttribute(Qt.WA_DeleteOnClose)
            assert not dialog.floor_combo.isEditable() and dialog.floor_combo.lineEdit() is None
            assert not dialog.teammate_combo.isEditable() and dialog.teammate_combo.lineEdit() is None
            assert dialog.map_view.map_data.unproject(dialog.map_view.map_data.project(state['position'])) is not None
            dialog.arm_button.setChecked(True)

            dialog.mode_tabs.setCurrentIndex(1)
            assert not dialog.arm_button.isChecked() and not dialog.arm_button.isEnabled()
            assert dialog.replay_slider.maximum() == 2000
            dialog.replay_slider.setValue(1000)
            assert dialog.map_view._player_item.pos().toTuple() == dialog.map_view.map_data.project((1500, 1000, 100))
            dialog.replay_slider.setValue(2000)
            assert dialog.map_view._player_item.pos().toTuple() == dialog.map_view.map_data.project((2500, 1000, 100))
            # The disconnected final point does not draw a line from the previous sample.
            assert dialog.map_view._trail_item.path().elementCount() == 2

            state.update(map_id=999999, battle_id='next', route_token=None, replay=(), trail=())
            dialog.refresh()
            assert dialog.map_view.calibrated and dialog.replay_slider.maximum() == 2000
            dialog.mode_tabs.setCurrentIndex(0)
            assert dialog.map_view.map_data is not None and not dialog.map_view.calibrated
            assert dialog.map_view._player_item.isVisible()
            assert not dialog.arm_button.isEnabled()
            request.assert_not_called()
        """)

    def test_teammate_positions_are_opt_in_projected_and_live_only(self):
        self.run_qt("""
            marks = dialog.map_view._teammate_markers
            first, moved = (1550, 1050, 100), (1650, 1100, 100)
            state['teammates'] = (('队友甲', first), ('队友乙', None))
            dialog.refresh()
            assert not dialog.show_teammates.isChecked()
            assert not marks
            assert dialog.teammate_combo.isEnabled() and dialog.teammate_combo.count() == 3
            assert dialog.teammate_combo.currentData() is None
            assert not dialog.follow_button.isEnabled() and not dialog.first_person_button.isEnabled()
            dialog.teammate_combo.setCurrentIndex(dialog.teammate_combo.findData('队友甲'))
            dialog.show_teammates.setChecked(True)
            assert marks['队友甲'].pos().toTuple() == dialog.map_view.map_data.project(first)
            assert '队友乙' not in marks
            state['teammates'] = (('队友乙', None), ('队友甲', moved))
            dialog.refresh()
            assert dialog.teammate_combo.currentData() == '队友甲'
            assert marks['队友甲'].pos().toTuple() == dialog.map_view.map_data.project(moved)
            dialog.mode_tabs.setCurrentIndex(1)
            assert not marks and 'teammates' not in dialog._replay_snapshot
            assert not dialog.show_teammates.isEnabled()
            dialog.mode_tabs.setCurrentIndex(0)
            assert marks and dialog.teammate_combo.currentData() == '队友甲'
            state['stale'] = True
            dialog.refresh()
            assert not marks and not dialog.teammate_combo.isEnabled()
            state.update(stale=False, battle_id='new', map_id=999999)
            dialog.refresh()
            assert dialog.teammate_combo.currentData() is None
            assert not dialog.map_view.calibrated and '队友甲' in marks
            dialog.show_teammates.setChecked(False)
            assert not marks
            request.assert_not_called()
        """)

    def test_clicks_use_inverse_projection_and_require_an_explicit_overlapping_floor(self):
        self.run_qt("""
            dialog.arm_button.setChecked(True)
            x, y = dialog.map_view.map_data.project((1500, 1500, 100))
            low, high = (1500, 1500, 100), (1500, 1500, 500)
            with patch.object(ui, 'resolve_navigation_surface', return_value=(low, high)) as resolve:
                dialog._click_map(x, y)
                from time import monotonic, sleep
                until = monotonic() + 2
                while dialog.floor_combo.count() == 1 and monotonic() < until:
                    app.processEvents()
                    sleep(.01)
                assert resolve.call_args[0][0] == 47
                assert all(abs(value - 1500) < .001 for value in resolve.call_args[0][1])
            request.assert_not_called()
            assert dialog.floor_combo.count() == 3
            assert dialog.floor_combo.currentData() is None
            dialog.floor_combo.setCurrentIndex(2)
            request.assert_called_once_with('round', 'route', high)
        """)

    def test_obsolete_lookup_cannot_submit_after_disarm_new_route_or_close(self):
        self.run_qt("""
            x, y = dialog.map_view.map_data.project((1500, 1500, 100))
            pending = []

            class DeferredThread:
                def __init__(self, *, target, **options):
                    pending.append(target)

                def start(self):
                    pass

            with (patch.object(ui, 'Thread', DeferredThread),
                  patch.object(ui, 'resolve_navigation_surface', return_value=((1500, 1500, 100),))):
                dialog.arm_button.setChecked(True)
                dialog._click_map(x, y)
                dialog.arm_button.setChecked(False)
                pending.pop()()
                app.processEvents()
                request.assert_not_called()

                dialog.arm_button.setChecked(True)
                dialog._click_map(x, y)
                state['route_token'] = 'new-route'
                pending.pop()()
                app.processEvents()
                request.assert_not_called()

                dialog.refresh()
                dialog.arm_button.setChecked(True)
                dialog._click_map(x, y)
                dialog.reject()
                pending.pop()()
                app.processEvents()
                request.assert_not_called()
        """)

    def test_latest_click_and_replay_playback(self):
        self.run_qt("""
            x, y = dialog.map_view.map_data.project((1500, 1500, 100))
            x2, y2 = dialog.map_view.map_data.project((1700, 1700, 100))
            first, last = (1500, 1500, 100), (1700, 1700, 100)
            pending = []

            class DeferredThread:
                def __init__(self, *, target, **options):
                    pending.append(target)

                def start(self):
                    pass

            with (patch.object(ui, 'Thread', DeferredThread),
                  patch.object(ui, 'resolve_navigation_surface', side_effect=[(first,), (last,)])):
                dialog.arm_button.setChecked(True)
                dialog._click_map(x, y)
                dialog._click_map(x2, y2)
                assert len(pending) == 1
                pending.pop()()
                app.processEvents()
                request.assert_not_called()
                pending.pop()()
                app.processEvents()
                request.assert_called_once_with('round', 'route', last)

            dialog.mode_tabs.setCurrentIndex(1)
            with patch.object(ui, 'monotonic', side_effect=[0., 1., 3.]):
                dialog._toggle_play()
                dialog.refresh()
                assert dialog.replay_slider.value() == 1000
                assert dialog.play_button.text() == '暂停'
                dialog.refresh()
                assert dialog.replay_slider.value() == 2000
                assert dialog.play_button.text() == '播放'
        """)

    def test_unchanged_refresh_keeps_scene_and_map_transform(self):
        self.run_qt("""
            view = dialog.map_view
            assert dialog.findChild(ui.QFrame, 'BattleMapPanel').width() == 236
            assert tuple(label.text() for label in dialog.coordinate_values) == ('1500.0', '1000.0', '100.0')
            state['teammates'] = (('队友甲', (1550, 1050, 100)),)
            dialog.show_teammates.setChecked(True)
            view.zoom(1.25)
            transform = view.transform()
            background = view._background.pixmap().cacheKey()
            with (patch.object(view, 'set_navigation', wraps=view.set_navigation) as navigation,
                  patch.object(view, '_draw_teammates', wraps=view._draw_teammates) as teammates):
                dialog.refresh()
                dialog.refresh()
                navigation.assert_not_called()
                teammates.assert_not_called()
                assert view.transform() == transform
                assert view._background.pixmap().cacheKey() == background

                state['position'] = (1600, 1000, 100)
                dialog.refresh()
                assert navigation.call_count == 1
                teammates.assert_not_called()
                assert view._player_item.pos().toTuple() == view.map_data.project(state['position'])

                state['teammates'] = (('队友甲', (1700, 1100, 100)),)
                dialog.refresh()
                assert navigation.call_count == 1 and teammates.call_count == 1

                state['battle_id'] = 'next-round'
                dialog.refresh()
                assert navigation.call_count >= 2
                assert view.zoom_percent == 100
        """)
