"""Task landing uses native workflow documents without executing on selection."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


class TaskWorkbenchTests(unittest.TestCase):
    def test_room_configuration_insert_and_step_edit_preserve_inline_action(self):
        code = textwrap.dedent('''
            from types import SimpleNamespace
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import QApplication, QDialog
            from macroflow.services.actions import action_defaults
            from macroflow.services.session import WorkflowSession
            from macroflow.ui.qt.app import MainWindow
            from macroflow.ui.qt.workflow_editor import WorkflowStepDialog

            app = QApplication([])
            session = WorkflowSession.new('Room configuration')
            context = SimpleNamespace(workflow_session=session, settings={}, module_objects={},
                                      save_settings=Mock(), start_workflow=Mock())
            owner = SimpleNamespace(context=context, _can_change_task=lambda: True,
                                    workflows_page=Mock(), select_page=Mock())
            action = action_defaults('ssjj_create_and_join_room')
            action.update(action_id='room-action-fixture', room_password='fixture')
            with patch('macroflow.ui.qt.action_editor.ActionDialog') as configure:
                configure.return_value.exec.return_value = QDialog.Accepted
                configure.return_value.value.return_value = action
                MainWindow._configure_room_action(owner)
            context.save_settings.assert_called_once_with()
            MainWindow._add_room_action(owner)
            assert len(session.steps) == 1
            inserted = session.steps[0]
            editor = WorkflowStepDialog(inserted, scripts=['existing.py'], module_objects={})
            editor.repeats_spin.setValue(3)
            editor.before_spin.setValue(2)
            editor.interval_spin.setValue(250)
            editor.timeout_spin.setValue(7.5)
            assert not editor.validation_errors()
            edited = editor.step()
            assert edited.get('action') == action, edited
            assert edited['kind'] == 'script'
            assert not edited['script']
            assert edited['repeats'] == 3
            assert edited['before_ms'] == 2000
            assert edited['repeat_interval_ms'] == 250
            assert edited['timeout_seconds'] == 7.5
            assert edited['step_id'] == inserted['step_id']
            session.update_step(0, edited)
            assert session.steps[0]['action'] == action
            context.start_workflow.assert_not_called()
            owner.select_page.assert_called_once_with('workflows')
            assert not editor.isVisible()
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', MACROFLOW_DISABLE_FEISHU='1', PYTHONIOENCODING='utf-8')
        result = subprocess.run([sys.executable, '-c', code], env=env,
                                capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_native_preset_and_script_configuration(self):
        code = textwrap.dedent('''
            from pathlib import Path
            from types import SimpleNamespace
            from unittest.mock import Mock, patch
            from PySide6.QtCore import QObject, Signal
            from PySide6.QtWidgets import QApplication, QWidget
            from macroflow.services.session import WorkflowSession
            from macroflow.ui.qt.task_workbench import TaskWorkbench

            class Context(QObject):
                libraryChanged = Signal()
                bindingChanged = Signal()
                workflowChanged = Signal()
                def __init__(self):
                    super().__init__()
                    self.settings = {}
                    self.bound_window = None
                    self.bound_title = ''
                    self.workflow_session = None
                    self.library = [SimpleNamespace(kind='script', name='First', path=Path('first.py'), category=''),
                                    SimpleNamespace(kind='script', name='Cycle', path=Path('cycle.py'), category='')]
                    self.save_settings = Mock()
                    self.refresh_library = Mock()
                    self.start_workflow = Mock(return_value=True)
                def new_workflow(self, name):
                    self.workflow_session = WorkflowSession.new(name)
                    self.workflowChanged.emit()
                    return self.workflow_session

            app = QApplication([])
            context = Context()
            owner = QWidget()
            owner._can_change_task = lambda: True
            owner.workflows_page = SimpleNamespace(confirm_discard=Mock(return_value=True),
                                                    _bind_session=Mock(), _run_all=context.start_workflow)
            owner.banner = SimpleNamespace(show_message=Mock())
            owner.select_page = Mock()
            owner.open_script_path = Mock()
            owner._on_workbench_topmost = Mock()
            owner._pick_target_window = Mock()
            owner._update_controls = Mock()
            owner._show_task = Mock()
            page = TaskWorkbench(context, owner)
            assert page.preset_combo.count() == 1
            assert page.first_combo.count() == 3
            assert page.cycle_combo.count() == 3
            assert page.first_combo.itemText(1) == 'First'
            context.start_workflow.assert_not_called()
            page.first_combo.setCurrentIndex(1)
            page.cycle_combo.setCurrentIndex(2)
            page.repeats_spin.setValue(3)
            page.timeout_spin.setValue(25)
            assert page.prepare_workflow()
            session = context.workflow_session
            assert len(session.steps) == 2
            assert [row['repeats'] for row in session.steps] == [1, 3]
            assert [row['script'] for row in session.steps] == ['first.py', 'cycle.py']
            assert all(row['timeout_seconds'] == 25 for row in session.steps)
            context.start_workflow.assert_not_called()
            owner.workflows_page.confirm_discard.return_value = False
            assert not page.prepare_workflow()
            assert context.workflow_session is session
            owner.workflows_page.confirm_discard.return_value = True
            assert page.run_task()
            context.start_workflow.assert_called_once_with()
            context.start_workflow.reset_mock()
            preset_path = Path('saved-workflow.json')
            context.library.append(SimpleNamespace(kind='workflow', name='Saved', path=preset_path))
            page.refresh_choices()
            owner.workflows_page.open_path = Mock(return_value=False)
            page.preset_combo.setCurrentIndex(1)
            page._load_preset(1)
            assert page.preset_combo.currentIndex() == 0
            assert context.workflow_session is session
            def open_preset(path):
                context.workflow_session = WorkflowSession.new('Saved')
                context.workflow_session.path = Path(path)
                context.workflowChanged.emit()
                return True
            owner.workflows_page.open_path.side_effect = open_preset
            page.preset_combo.setCurrentIndex(1)
            page._load_preset(1)
            assert page._preset_session is context.workflow_session
            assert page.preset_combo.currentData() == str(preset_path)
            context.start_workflow.assert_not_called()
            owner.workflows_page._save = Mock()
            with patch('macroflow.ui.qt.task_workbench.QInputDialog.getText') as prompt:
                page.save_preset()
                prompt.assert_not_called()
            owner.workflows_page._save.assert_called_once_with()
            context.workflow_session = WorkflowSession.new('Other')
            context.workflowChanged.emit()
            assert page._preset_session is None
            assert page.preset_combo.currentIndex() == 0
            for width, height in ((820, 480), (600, 312)):
                owner.show()
                page.resize(width, height)
                page.show()
                app.processEvents()
                assert page.multitask_button.isVisible()
                assert page.manage_button.isVisible()
                assert page.first_combo.width() > 120
            page.close()
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', MACROFLOW_DISABLE_FEISHU='1')
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, '-c', code], cwd=root, env=env,
                                capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_shell_routes_persistent_controls_and_cancellable_delay(self):
        code = textwrap.dedent('''
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from types import SimpleNamespace
            from unittest.mock import Mock, patch
            from PySide6.QtCore import QPoint, QRect, Qt
            from PySide6.QtWidgets import QApplication, QWidget, QDialog
            from macroflow.core import storage
            from macroflow.execution.ssjj_coordinate_recording import CoordinateRecorder
            from macroflow.services.session import ScriptSession, WorkflowSession
            from macroflow.ui.qt.app import MainWindow, MANAGEMENT_ITEMS
            from macroflow.ui.qt.context import AppContext
            from macroflow.ui.qt.hotkeys import VK_F12
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            with TemporaryDirectory() as folder:
                root = Path(folder)
                script = root / 'sample.py'
                script.write_text('def run(ctx): pass', encoding='utf-8')
                session = WorkflowSession.new('Native task')
                session.add_step({'kind': 'script', 'script': str(script), 'repeats': 1})
                session.mark_saved()
                context = Mock(settings={}, library=[], module_objects={}, script_session=None,
                               workflow_session=session, hotkey_bindings=[], bound_window=None,
                               bound_title='', disconnect_enabled=False, warehouse_service=None,
                               autoroute_catalog=(), library_refresh_running=False,
                               library_refresh_cancelling=False, script_save_running=False,
                               script_save_committing=False,
                               homeland_service=None, reward_service=None, python_workflow_building=False,
                               coordinate_recorder=CoordinateRecorder(root / 'coordinates'),
                               log_lines=[], trace_lines=[], global_lines={'workflow': [], 'script': []})
                for service in ('forever_land_service', 'adventure_sweep_service', 'rift_dispatch_service',
                                'collection_vouchers_service', 'normal_arena_service', 'workshop_service',
                                'rift_plugin', 'adventure_plugin'):
                    setattr(context, service, None)
                context.interval_plugins.configs.return_value = []
                context.playback.running = context.recording.running = context.playback.paused = False
                context.start_hotkeys.return_value = True
                context.start_workflow.return_value = True
                with (patch.object(storage, 'SETTINGS_PATH', root / 'settings.json'),
                      patch.object(storage, 'TEMPLATE_REGIONS_PATH', root / 'regions.json'),
                      patch.object(MainWindow, '_build_tray')):
                    window = MainWindow(context)
                    assert window.current_key() == 'home'
                    assert window.stack.currentWidget() is window.task_workbench
                    assert len(window.management_hub.tile_buttons) == 13
                    assert window.management_hub.delay_seconds.suffix() == ''
                    context.start_workflow.assert_not_called()
                    context.run_external_plugin.assert_not_called()
                    with (patch.object(window, '_manage_template_regions') as recognition,
                          patch.object(window.scripts_page, 'import_bundle') as import_bundle):
                        for key, _title in MANAGEMENT_ITEMS:
                            window.open_management_tool(key)
                        recognition.assert_not_called()
                        import_bundle.assert_not_called()
                        window._open_recognition_regions()
                        recognition.assert_called_once()
                    assert window.plugins_page.select_plugin('adventure')
                    context.start_workflow.assert_not_called()
                    for width, height in ((820, 480), (600, 312)):
                        window.resize(width, height)
                        window.show()
                        app.processEvents()
                        for key in ('home', 'workflows', 'plugins', 'logs', 'settings'):
                            window.select_page(key)
                            app.processEvents()
                            assert window.size().toTuple() == (width, height), (key, window.size())
                            if key == 'home':
                                assert not window.task_workbench.horizontalScrollBar().maximum(), width
                            for control in (window.dock_logs_button, window.task_run_button,
                                            window.task_pause_button, window.dock_stop_button):
                                assert control.isVisible(), (key, control.text())
                                rect = QRect(control.mapTo(window, QPoint()), control.size())
                                assert window.rect().contains(rect), (width, key, control.text(), rect)
                    window.select_page('workflows')
                    window.delay_seconds.setValue(60)
                    window._schedule_task()
                    assert window._delay_timer.isActive()
                    assert window.dock_stop_button.isEnabled()
                    context.start_workflow.assert_not_called()
                    window._run_delayed_task()
                    assert context.start_workflow.call_count == 1
                    context.start_workflow.reset_mock()
                    window._schedule_task()
                    session.workflow.name = 'Changed'
                    window._run_delayed_task()
                    context.start_workflow.assert_not_called()
                    assert '任务已变化' in window.delay_status.text()
                    window._schedule_task()
                    context.playback.running = True
                    window._run_delayed_task()
                    context.start_workflow.assert_not_called()
                    assert '执行器正忙' in window.delay_status.text()
                    context.playback.running = False
                    window._schedule_task()
                    context._hotkey_pressed = set()
                    context._python_workflow_cancel = None
                    context._pending_workflow_restart = 0
                    context.recovery.phase = 'idle'
                    context.playback.workflow_id = None
                    context.playback.workflow_run = None
                    context.stop = AppContext.stop.__get__(context)
                    context.emergency_stop = AppContext.emergency_stop.__get__(context)
                    context.playbackEvent.emit.side_effect = window._on_playback_event
                    with patch('macroflow.ui.qt.module_recognition.cancel_recognition_test'):
                        AppContext._on_hotkey_pressed(context, VK_F12)
                    assert not window._delay_timer.isActive()
                    assert window._scheduled_session is None
                    assert context.settings.get('start_time') is None
                    for name, rows, options in (
                        ('Simple reference', [{'kind': 'script', 'script': str(script), 'repeats': 1}], {}),
                        ('Inline action', [{'kind': 'script', 'action': {'type': 'delay', 'ms': 1},
                                            'repeats': 1}], {}),
                        ('Native options', [{'kind': 'script', 'script': str(script), 'repeats': 4,
                                             'before_ms': 500, 'repeat_interval_ms': 250},
                                            {'kind': 'script', 'script': str(script), 'repeats': 2}], {}),
                        ('Document options', [{'kind': 'script', 'script': str(script), 'repeats': 1}],
                                             {'foreground_minimize_processes': ['example.exe']}),
                    ):
                        preset = WorkflowSession.new(name)
                        for row in rows:
                            preset.add_step(row)
                        for key, value in options.items():
                            setattr(preset.workflow, key, value)
                        preset_path = preset.save(root / (name + '.json'))
                        context.library = [SimpleNamespace(kind='workflow', name=name, path=preset_path)]
                        def load_preset(path):
                            context.workflow_session = WorkflowSession.load(path)
                            return context.workflow_session
                        context.open_workflow.side_effect = load_preset
                        workbench = window.task_workbench
                        workbench.refresh_choices()
                        workbench.preset_combo.setCurrentIndex(1)
                        context.start_workflow.reset_mock()
                        workbench._load_preset(1)
                        loaded = context.workflow_session
                        snapshot = loaded.snapshot()
                        assert workbench._preset_session is loaded
                        assert not workbench.first_combo.isEnabled(), name
                        assert not workbench.cycle_combo.isEnabled(), name
                        assert not workbench.timeout_spin.isEnabled(), name
                        context.start_workflow.assert_not_called()
                        assert workbench.run_task()
                        assert context.start_workflow.call_count == 1
                        assert context.workflow_session is loaded
                        assert loaded.snapshot() == snapshot, name
                    window.hide()
                    window._delay_timer.stop()
                    window.settings_page._desktop_timer.stop()
                    window.deleteLater()
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', MACROFLOW_DISABLE_FEISHU='1', PYTHONIOENCODING='utf-8')
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, '-c', code], cwd=root, env=env,
                                capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('Traceback (most recent call last)', result.stderr)
