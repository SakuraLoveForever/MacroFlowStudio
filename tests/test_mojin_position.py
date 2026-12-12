import os
from pathlib import Path
import subprocess
import sys
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, call, patch

from macroflow.execution import mojin_position
from macroflow.execution.python_script import ScriptContext, _request
from macroflow.execution.ssjj_navigation import navigation_aim_point, navigation_enemy_near
from macroflow.services.actions import ACTION_GROUPS, action_defaults, action_summary, validate_action


class MojinPositionTests(unittest.TestCase):
    def test_captures_xyz_in_foreground_and_releases_reader(self):
        reader = MagicMock()
        reader.__enter__.return_value = reader
        reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=109000, position=(1.125, 2.25, 3.5), dead=False, on_ground=True,
        )
        with patch.object(mojin_position, "import_plugin", return_value=SimpleNamespace(SSJJReader=lambda: reader)):
            result = mojin_position.capture_mojin_position(require_foreground=True)

        self.assertEqual(result, {"map_id": 109000, "target": [1.12, 2.25, 3.5]})
        self.assertEqual(reader.require_foreground.call_args_list, [call(activate=False)] * 2)
        reader.__exit__.assert_called_once()

    def test_rejects_dead_airborne_and_other_map(self):
        reader = MagicMock()
        reader.__enter__.return_value = reader
        with patch.object(mojin_position, "import_plugin", return_value=SimpleNamespace(SSJJReader=lambda: reader)):
            for dead, grounded, map_id in ((True, True, 109000), (False, False, 109000),
                                           (False, True, 1), (False, True, 47)):
                with self.subTest(dead=dead, grounded=grounded, map_id=map_id):
                    reader.snapshot_stable.return_value = SimpleNamespace(
                        map_id=map_id, position=(1, 2, 3), dead=dead, on_ground=grounded,
                    )
                    with self.assertRaises(ValueError):
                        mojin_position.capture_mojin_position()

    def test_capture_for_navigation_accepts_map_47(self):
        reader = MagicMock()
        reader.__enter__.return_value = reader
        reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=47, position=(6127, 4352, 968), dead=False, on_ground=True)
        with patch.object(mojin_position, "import_plugin", return_value=SimpleNamespace(SSJJReader=lambda: reader)):
            self.assertEqual(mojin_position.capture_navigation_position(),
                             {"map_id": 47, "target": [6127, 4352, 968]})

    def test_script_context_reads_position_through_host(self):
        connection = MagicMock()
        position = {"map_id": 109000, "target": [1, 2, 3]}
        connection.recv.return_value = (True, position)
        self.assertEqual(ScriptContext(connection, None).read_mojin_position(), position)
        connection.send.assert_called_once_with(("mojin_position", {}))

    def test_short_python_methods_send_the_same_actions_as_the_editor(self):
        connection = MagicMock()
        connection.recv.return_value = (True, None)
        ctx = ScriptContext(connection, None)
        ctx.navigate_mojin(1, 2, 3)
        ctx.navigate_mojin(1, 2, 3, attack_at_goal=False)
        ctx.navigate_mojin(1, 2, 3, engage_distance=125.5, target_point="head",
                           corridor_tolerance=48)
        ctx.navigate(4, 5, 6, engage_distance=180, target_point="body", corridor_tolerance=95.5)
        ctx.start_mojin_aim()
        ctx.stop_mojin_aim()
        self.assertEqual(connection.send.call_args_list, [
            call(("action", {"action": {'algorithm': 'dijkstra', "type": "ssjj_mojin_navigate", "map_id": 109000,
                                        "target": [1, 2, 3]}})),
            call(("action", {"action": {'algorithm': 'dijkstra', "type": "ssjj_mojin_navigate", "map_id": 109000,
                                        "target": [1, 2, 3], "attack_at_goal": False}})),
            call(("action", {"action": {'algorithm': 'dijkstra', "type": "ssjj_mojin_navigate", "map_id": 109000,
                                        "target": [1, 2, 3], "engage_distance": 125.5, "target_point": "head",
                                        "corridor_tolerance": 48}})),
            call(("action", {"action": {'algorithm': 'dijkstra', "type": "ssjj_mojin_navigate", "map_id": 47,
                                        "target": [4, 5, 6], "engage_distance": 180, "target_point": "body",
                                        "corridor_tolerance": 95.5}})),
            call(("action", {"action": {"type": "ssjj_mojin_aim_start"}})),
            call(("action", {"action": {"type": "ssjj_mojin_aim_stop"}})),
        ])

    def test_navigation_action_validates_optional_nearby_combat_settings(self):
        action = {'algorithm': 'dijkstra', "type": "ssjj_mojin_navigate", "map_id": 47, "target": [1, 2, 3]}
        for point in ("head", "body", "feet"):
            self.assertEqual(validate_action(dict(action, engage_distance=250.5, aim_distance=150.5,
                                                  target_point=point)), [])
        for distance in (True, 0, -1, float("inf"), float("nan"), "300"):
            with self.subTest(distance=distance):
                self.assertIn("接战距离", validate_action(dict(action, engage_distance=distance))[0])
                self.assertEqual(validate_action(dict(action, aim_distance=distance)), [])
                self.assertIn("横向纠偏范围", validate_action(dict(action, corridor_tolerance=distance))[0])
        self.assertEqual(validate_action(dict(action, corridor_tolerance=95.5)), [])
        self.assertIn("途中瞄准", validate_action(dict(action, target_point="arm"))[0])

    def test_navigation_targets_use_the_same_range_regardless_of_aim_point(self):
        enemy = SimpleNamespace(feet=(90, 0, 10), center=(90, 0, 50), boss=False)
        origin = (0, 0, 10)
        self.assertFalse(navigation_enemy_near(origin, enemy, 90))
        self.assertTrue(navigation_enemy_near(origin, enemy, 91))
        self.assertEqual(navigation_aim_point(enemy, "feet"), (90, 0, 10))
        self.assertEqual(navigation_aim_point(enemy, "body"), (90, 0, 50))
        self.assertEqual(navigation_aim_point(enemy, "head"), (90, 0, 82))
        enemy.boss = True
        self.assertFalse(navigation_enemy_near(origin, enemy, 91))

    def test_other_python_input_runtimes_release_mojin_aim_first(self):
        for method, target, data in (
            ('run_mojin_battle', 'tools.ssjj_mojin_attack.run_mojin_plugin', {}),
            ('navigate_rift_exit', 'macroflow.execution.ssjj_rift_navigation.run_rift_navigation',
             {'timeout_seconds': 30}),
        ):
            with self.subTest(method=method):
                order = Mock()
                player = SimpleNamespace(_stop_mojin_aim=order.stop)
                with patch(target, side_effect=order.run):
                    _request(method, data, player, None, set(), 0, {})
                self.assertEqual([item[0] for item in order.mock_calls], ['stop', 'run'])

    def test_action_catalogue_accepts_only_verified_map_and_finite_coordinates(self):
        self.assertIn('ssjj_mojin_navigate', ACTION_GROUPS["录制与跑图"])
        action = action_defaults('ssjj_mojin_navigate')
        self.assertTrue(validate_action(action))
        action.update(map_id=109000, target=[1.25, 2, 3])
        self.assertEqual(validate_action(action), [])
        self.assertEqual(action_summary(action)[1], "路线1 · 109000 · Dijkstra · 1.25, 2.00, 3.00")
        self.assertEqual(validate_action({**action, 'map_id': 47}), [])
        self.assertTrue(validate_action({**action, 'map_id': 48}))
        self.assertEqual(validate_action(action_defaults('ssjj_mojin_aim_start')), [])
        self.assertEqual(validate_action(action_defaults('ssjj_mojin_aim_stop')), [])
        for invalid in ([1, 2], [1, 2, float("nan")], [1, 2, True], [1, 2, 10**400]):
            with self.subTest(invalid=invalid):
                self.assertTrue(validate_action({**action, "target": invalid}))

    def test_navigation_summary_shows_the_saved_route_even_without_a_target(self):
        action = {**action_defaults('ssjj_mojin_navigate'), 'map_id': 47, 'algorithm': 'astar'}
        for slot, label in ((1, '路线1'), (2, '路线2')):
            with self.subTest(slot=slot):
                self.assertEqual(action_summary({**action, 'route_slot': slot})[1], f'{label} · 未设置坐标')
                self.assertEqual(action_summary({**action, 'route_slot': slot, 'target': [1, 2, 3]})[1],
                                 f'{label} · 47 · A* · 1.00, 2.00, 3.00')

    def test_editor_requires_a_graph_node_instead_of_freeform_coordinates(self):
        code = textwrap.dedent('''
            from PySide6.QtWidgets import QApplication, QDialogButtonBox
            from macroflow.services.actions import action_defaults
            from macroflow.ui.qt.action_editor import ActionDialog
            from tests.helpers.qt_events import wait_for_qt

            app = QApplication([])
            dialog = ActionDialog(None, {**action_defaults('ssjj_mojin_navigate'), 'map_id': 47})
            editor = dialog.mojin_position
            buttons = dialog.findChild(QDialogButtonBox)
            save = next(button for button in buttons.buttons()
                        if buttons.buttonRole(button) == QDialogButtonBox.AcceptRole)
            assert not save.isEnabled()
            assert all(edit.isReadOnly() for edit in editor.axes)
            for edit, text in zip(editor.axes, ('1', '2', '3')):
                edit.setText(text)
            assert not save.isEnabled() and editor.value()['target'] == []
            wait_for_qt(lambda: editor._source_graph is not None)
            editor.map_view.terminalClicked.emit(55)
            assert save.isEnabled()
            assert dialog._collect()['node_target'] == 55
            assert dialog._collect()['target'] == [8073.49, 5857.09, 388.91]
            dialog.reject()
        ''')
        proc = subprocess.run(
            [sys.executable, '-X', 'utf8', '-B', '-c', code],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding='utf-8',
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'}, timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_editor_map_click_keeps_target_empty_until_a_floor_is_selected(self):
        code = textwrap.dedent('''
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from unittest.mock import patch
            from types import SimpleNamespace
            from PySide6.QtCore import QRect
            from PySide6.QtGui import QResizeEvent
            from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLabel
            from macroflow.execution import ssjj_navigation_slots as presets
            from macroflow.services.actions import action_defaults
            from macroflow.ui.qt.action_editor import ActionDialog
            from macroflow.ui.qt import mojin_position_editor
            from macroflow.ui.qt.theme import apply_theme
            from tests.helpers.qt_events import wait_for_qt

            app = QApplication([])
            apply_theme(app)
            _slot_dir = TemporaryDirectory()
            presets._SLOT_DIR = Path(_slot_dir.name)
            action = action_defaults('ssjj_mojin_navigate')
            # Offscreen defaults to 800px wide; verify the approved layout at a desktop-sized screen.
            screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 1920, 1080))
            with patch.object(ActionDialog, "screen", return_value=screen):
                dialog = ActionDialog(None, action)
            editor = dialog.mojin_position
            buttons = dialog.findChild(QDialogButtonBox)
            save = next(button for button in buttons.buttons()
                        if buttons.buttonRole(button) == QDialogButtonBox.AcceptRole)
            assert editor.value()['target'] == []
            assert len(editor.map_view._route_items) == 1  # Only the loading placeholder or map.
            wait_for_qt(lambda: not editor._map_loading)
            assert (dialog.width(), dialog.height()) == (852, 498), dialog.size()
            assert editor.map_view.fill_frame
            bounds = editor.map_view._fit_bounds
            assert bounds.left() > 0 and bounds.width() < editor.map_view.sceneRect().width()
            dialog.layout().activate()
            editor.layout().activate()
            editor._controls.activate()
            for container in editor._map_selector_columns:
                container.layout().activate()
            fields = (editor.map_field, editor.engage_distance, editor.corridor_tolerance,
                      editor.target_point, dialog.delay_spin)
            assert fields[0].width() == 164 and fields[3].width() == 178 and fields[4].width() == 364
            assert 280 <= editor.engage_distance.width() < 364
            assert 110 <= editor.corridor_tolerance.width() < 178
            assert editor.engage_distance.y() < editor.corridor_tolerance.y()
            assert editor.corridor_tolerance.y() == editor.target_point.y()
            assert not hasattr(editor, 'aim_distance')
            assert editor.corridor_tolerance.text() == '65'
            assert editor.corridor_tolerance.accessibleName() == '横向纠偏范围'
            distance_fields = (editor.engage_distance, editor.corridor_tolerance)
            distance_labels = [next(label for label in editor.findChildren(QLabel) if label.buddy() is field)
                               for field in distance_fields]
            assert [label.text() for label in distance_labels] == ['接战距离', '横向纠偏范围']
            assert distance_labels[0].y() < distance_labels[1].y()
            for field in distance_fields:
                assert field.findChild(QLabel) is None
                assert field.textMargins().right() == 0
            assert editor.algorithm_field.width() == 364
            assert editor.algorithm_field.height() == 29
            assert editor.map_category_field.width() == 72
            assert editor.map_group_field.width() == 112
            assert editor.map_subgroup_field.parentWidget().isHidden()
            category_pos = editor.map_category_field.mapTo(editor, editor.map_category_field.rect().topLeft())
            group_pos = editor.map_group_field.mapTo(editor, editor.map_group_field.rect().topLeft())
            map_pos = editor.map_field.mapTo(editor, editor.map_field.rect().topLeft())
            assert category_pos.y() == group_pos.y() == map_pos.y()
            assert group_pos.x() - category_pos.x() == 80
            assert map_pos.x() - group_pos.x() == 120
            assert editor.algorithm_field.y() > map_pos.y()
            assert editor.algorithm_field.currentText() == 'Dijkstra' and editor.algorithm_field.isEnabled()
            assert [editor.algorithm_field.itemText(i) for i in range(2)] == ['Dijkstra', 'A*']
            assert [field.height() for field in fields] == [29] * 5
            assert [field.mapTo(editor, field.rect().topLeft()).x() for field in fields] == [200, 0, 0, 186, 0]

            view = editor.map_view

            def fit_at(width, height):
                old_size, old_viewport = view.size(), view.viewport().size()
                view.resize(width + 2 * view.frameWidth(), height + 2 * view.frameWidth())
                QApplication.sendEvent(view, QResizeEvent(view.size(), old_size))
                viewport = view.viewport()
                assert viewport.width() == width and viewport.height() == height
                QApplication.sendEvent(viewport, QResizeEvent(viewport.size(), old_viewport))
                return view.viewportTransform().mapRect(bounds)

            shown = fit_at(446, 310)
            assert .98 <= max(shown.width() / 446, shown.height() / 310) <= 1, shown
            assert abs(shown.center().x() - 223) <= 1 and abs(shown.center().y() - 155) <= 1, shown
            narrow = fit_at(310, 310)
            assert 0 <= narrow.left() < narrow.right() <= 310, narrow
            assert 0 <= narrow.top() < narrow.bottom() <= 310, narrow
            assert abs(narrow.center().x() - 155) <= 1 and abs(narrow.center().y() - 155) <= 1, narrow
            view.zoom = 1.25
            view._fit()
            assert abs(view.transform().m11() * bounds.width() - narrow.width() * 1.25) < 1e-6
            assert not save.isEnabled()
            assert editor.map_field.currentData() == 47
            editor.route_slots.button(2).click()
            editor.edit_button.click()
            assert editor.edit_button.isChecked()
            x, y = editor.map_view.chart.project((4700, 4000, 0))
            candidates = ((4700.0, 4000.0, 439.42), (4700.0, 4000.0, 967.74))
            class DeferredThread:
                def __init__(self, *, target, **kwargs):
                    self.target = target
                def start(self):
                    pending.append(self.target)
            pending = []
            with (patch.object(mojin_position_editor, 'Thread', DeferredThread),
                  patch.object(mojin_position_editor, 'resolve_navigation_surface', return_value=candidates) as query,
                  patch.object(mojin_position_editor.QInputDialog, 'getItem',
                               side_effect=(('', False), ('2. Z 967.74', True))) as select):
                editor.map_view.pointClicked.emit(x, y)
                editor.map_view.pointClicked.emit(x, y)
                assert len(pending) == 1
                assert editor.value()['target'] == []
                pending.pop()()
                app.processEvents()
                assert editor.value()['target'] == []
                assert not save.isEnabled()
                editor.map_view.pointClicked.emit(x, y)
                pending.pop()()
                app.processEvents()
                assert query.call_count == 2 and select.call_count == 2
                assert editor.value()['target'] == [] and editor.value()['network_nodes'] == [list(candidates[1])]
            assert editor.map_view._network_layer is not None
            dialog.reject()
            dialog = ActionDialog(None, {**action, 'map_id': 109000, 'target': [10, 20, 30],
                                         'waypoints': [[40, 50, 60]]})
            editor = dialog.mojin_position
            assert editor.value()['target'] == [] and not editor.valid()
            editor.map_field.setCurrentIndex(editor.map_field.findData(47))
            assert editor.value()['target'] == []
            assert len(editor.map_view._route_items) == 1
            assert not editor.valid()
            wait_for_qt(lambda: editor._source_graph is not None)
            editor._pick_terminal(0)
            editor.engage_distance.setText('0')
            assert not editor.valid()
            editor.engage_distance.setText('165.5')
            assert editor.valid()
            editor.corridor_tolerance.setText('nan')
            assert not editor.valid()
            editor.corridor_tolerance.setText('92.5')
            editor.target_point.setCurrentIndex(editor.target_point.findData('head'))
            editor.algorithm_field.setCurrentIndex(editor.algorithm_field.findData('astar'))
            dialog.delay_spin.setValue(45)
            result = dialog._collect()
            assert result['target'] == [2946.5, 3993.09, 968.04] and result['map_id'] == 47
            assert 'waypoints' not in result
            assert result['engage_distance'] == 165.5 and result['target_point'] == 'head'
            assert 'aim_distance' not in result
            assert result['delay_ms'] == 45
            reopened = ActionDialog(None, result)
            assert result['corridor_tolerance'] == 92.5
            assert reopened.mojin_position.value()['corridor_tolerance'] == 92.5
            assert reopened.mojin_position.value()['engage_distance'] == 165.5
            assert 'aim_distance' not in reopened.mojin_position.value()
            assert reopened.mojin_position.value()['target_point'] == 'head'
            assert reopened.mojin_position.value()['algorithm'] == 'astar'
            reopened.reject()
            dialog.reject()
        ''')
        proc = subprocess.run(
            [sys.executable, '-X', 'utf8', '-B', '-c', code],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding='utf-8',
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'}, timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_route_one_edit_buttons_are_disabled_before_edit_mode_and_a_node_can_be_selected(self):
        code = textwrap.dedent('''
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication, QDialogButtonBox, QPushButton
            from macroflow.services.actions import action_defaults
            from macroflow.ui.qt.action_editor import ActionDialog
            from macroflow.ui.qt import mojin_position_editor
            from tests.helpers.qt_events import wait_for_qt

            app = QApplication([])
            action = {**action_defaults('ssjj_mojin_navigate'), 'map_id': 47}
            dialog = ActionDialog(None, action)
            editor = dialog.mojin_position
            footer = dialog.findChild(QDialogButtonBox)
            save = next(button for button in footer.buttons()
                        if footer.buttonRole(button) == QDialogButtonBox.AcceptRole)
            map_buttons = {button.text(): button for button in editor.findChildren(QPushButton)}
            dialog.layout().activate()
            editor.layout().activate()
            undo = map_buttons['撤销']
            edit_buttons = [map_buttons[name] for name in ('删除选中点', '清空', '撤销')]
            assert all(not button.isEnabled() for button in edit_buttons)
            assert undo.size() == map_buttons['清空'].size()
            assert undo.geometry().right() == editor.map_view.geometry().right()
            assert map_buttons['清空'].geometry().right() < undo.geometry().left()
            assert map_buttons['删除选中点'].geometry().bottom() < editor.map_view.geometry().top()
            wait_for_qt(lambda: not editor._map_loading and not editor._source_graph_loading)
            assert editor.edit_button.isEnabled() and not editor.edit_button.isChecked()
            with patch.object(mojin_position_editor, 'resolve_navigation_surface') as resolve:
                editor.map_view.pointClicked.emit(*editor.map_view.chart.project((4700, 4000, 439.42)))
                resolve.assert_not_called()
            assert not editor.edit_button.isChecked()
            editor.map_view.terminalClicked.emit(55)
            saved = dialog._collect()
            assert 'waypoints' not in saved and saved['network_nodes'] == []
            assert saved['target'] == [8073.49, 5857.09, 388.91] and saved['node_target'] == 55
            assert saved['route_slot'] == 1
            reopened = ActionDialog(None, saved)
            wait_for_qt(reopened.mojin_position.valid)
            assert reopened._collect() == saved
            reopened.reject()

            for button in edit_buttons:
                assert not button.isEnabled()
                button.click()
            assert dialog._collect() == saved and save.isEnabled()
            dialog.reject()
        ''')
        proc = subprocess.run(
            [sys.executable, '-X', 'utf8', '-B', '-c', code],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding='utf-8',
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'}, timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
