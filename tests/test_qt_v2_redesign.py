"""Tests for Ink Obsidian Dark v2 UI/UX redesign, Management Hub, 3s red-door default, and pure-numeric inputs."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


class UiV2RedesignTests(unittest.TestCase):
    def _run_qt(self, body: str) -> None:
        setup = '''
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from types import SimpleNamespace
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import (
                QAbstractSpinBox, QApplication, QDoubleSpinBox, QFrame, QLabel, QLineEdit, QSpinBox, QWidget,
            )
            from macroflow.core import storage
            from macroflow.services.autoroute_defaults import get_defaults
            from macroflow.ui.qt.theme import apply_theme
        '''
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            [sys.executable, '-X', 'utf8', '-B', '-c', textwrap.dedent(setup) + textwrap.dedent(body)],
            cwd=root,
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen', 'MACROFLOW_DISABLE_FEISHU': '1', 'PYTHONIOENCODING': 'utf-8'},
            capture_output=True, text=True, encoding='utf-8', timeout=45,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_management_hub_groups_search_and_category_filtering(self):
        self._run_qt('''
            from macroflow.ui.qt.management_hub import ManagementHubPage

            app = QApplication([])
            apply_theme(app)
            hub = ManagementHubPage()
            assert len(hub.tile_buttons) == 13
            assert len(hub.group_cards) == 4
            assert hub.delay_seconds.suffix() == ''
            assert hub.delay_seconds.specialValueText() == ''

            selected = []
            hub.toolSelected.connect(selected.append)
            hub.tile_buttons['recording'].click()
            assert selected == ['recording']

            hub.filter_buttons['calibration'].click()
            assert not hub.group_cards['assets'].isHidden() is False
            assert not hub.group_cards['calibration'].isHidden()
            assert hub.group_cards['records'].isHidden()
            assert hub.group_cards['scheduling'].isHidden()

            hub.filter_buttons['all'].click()
            hub.search_field.setText('延迟')
            assert not hub.group_cards['scheduling'].isHidden()
            assert not hub.delay_card.isHidden()
            assert hub.group_cards['assets'].isHidden()
        ''')

    def test_red_door_popover_defaults_to_3s_and_all_numeric_boxes_have_no_embedded_text(self):
        self._run_qt('''
            from macroflow.services.actions import action_defaults
            from macroflow.services.session import WorkflowSession
            from macroflow.ui.qt.action_editor import ActionDialog
            from macroflow.ui.qt.management_hub import ManagementHubPage
            from macroflow.ui.qt.mojin_position_editor import MojinPositionEditor
            from macroflow.ui.qt.pages.logs import LogsPage
            from macroflow.ui.qt.pages.plugins import PluginsPage
            from macroflow.ui.qt.pages.settings import SettingsPage
            from macroflow.ui.qt.pages.workflows import WorkflowsPage
            from macroflow.ui.qt.task_workbench import TaskWorkbench
            from macroflow.execution.ssjj_coordinate_recording import CoordinateRecorder

            app = QApplication([])
            apply_theme(app)
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                defaults = get_defaults({})
                assert defaults['script']['RED_DOOR_NO_MOB_DELAY_SECONDS'] == 3
                assert defaults['navigation']['red_door_no_mob_delay_seconds'] == 3.0

                editor = MojinPositionEditor({**action_defaults('ssjj_mojin_navigate'), 'map_id': 47})
                assert editor.red_door_delay_field.text() == '3'
                editor._add_free_red_door((100.0, 200.0, 10.0))
                assert len(editor._red_doors) == 1
                assert editor._red_doors[0]['no_mob_attack_delay_seconds'] == 3.0
                pop = editor._door_popover
                assert isinstance(pop, QFrame)
                spin = pop.findChild(QDoubleSpinBox)
                assert spin is not None
                assert spin.value() == 3.0
                assert spin.suffix() == ''
                assert spin.specialValueText() == ''
                assert [l.text() for l in pop.findChildren(QLabel) if l.text() in ('s', '秒')]
                assert editor.engage_distance.findChild(QLabel) is None
                assert editor.corridor_tolerance.findChild(QLabel) is None
                assert editor.red_door_delay_field.findChild(QLabel) is None
                editor.finish()

                ctx = Mock(
                    settings={}, library=[], autoroute_catalog=(), module_objects={},
                    script_session=None, workflow_session=WorkflowSession.new('v2_test'), hotkey_bindings=[],
                    bound_window=None, bound_title='', disconnect_enabled=False,
                    warehouse_service=None, homeland_service=None, reward_service=None,
                    forever_land_service=None, adventure_sweep_service=None,
                    rift_dispatch_service=None, collection_vouchers_service=None,
                    normal_arena_service=None, workshop_service=None,
                    rift_plugin=None, adventure_plugin=None,
                    python_workflow_building=False, library_refresh_running=False,
                    library_refresh_cancelling=False, script_save_running=False, script_save_committing=False,
                    coordinate_recorder=CoordinateRecorder(root / 'coords'),
                    log_lines=[], trace_lines=[], global_lines={'workflow': [], 'script': []},
                )
                ctx.interval_plugins.configs.return_value = []
                ctx.playback.running = ctx.recording.running = ctx.playback.paused = False

                class _Owner(QWidget):
                    workflows_page = SimpleNamespace(can_run=True, open_path=lambda *_a: False)
                    def _pick_target_window(self): return None
                    def _on_workbench_topmost(self, *_a): return None
                    def select_page(self, *_a): return None
                    def open_server_shortcut(self, *_a): return None
                    def _can_change_task(self): return True
                owner = _Owner()
                owner.resize(1080, 660)
                with (patch.object(storage, 'SETTINGS_PATH', root / 'settings.json'),
                      patch.object(storage, 'TEMPLATE_REGIONS_PATH', root / 'regions.json')):
                    workbench = TaskWorkbench(ctx, owner)
                    hub = ManagementHubPage()
                    settings_page = SettingsPage(ctx)
                    workflows_page = WorkflowsPage(ctx, embedded=True)
                    logs_page = LogsPage(ctx)
                    plugins_page = PluginsPage(ctx)
                    action_dialog = ActionDialog(None, {'type': 'delay', 'ms': 500})

                    for page in (workbench, hub, settings_page, workflows_page, logs_page, plugins_page, action_dialog):
                        page.ensurePolished()
                        for sb in page.findChildren(QAbstractSpinBox):
                            if hasattr(sb, 'suffix'):
                                assert sb.suffix() == '', (page, sb, sb.suffix())
                            if hasattr(sb, 'prefix'):
                                assert sb.prefix() == '', (page, sb, sb.prefix())
                            if hasattr(sb, 'specialValueText'):
                                assert sb.specialValueText() == '', (page, sb, sb.specialValueText())
                    assert workbench.red_door_delay_spin.value() == 3
                    assert workbench.timeout_spin.text() == '0'
                    assert len(plugins_page.quick_service_cards) == 6
                    settings_page._desktop_timer.stop()
                    action_dialog.reject()
        ''')

    def test_workflows_page_fills_available_vertical_space_without_void(self):
        self._run_qt('''
            from PySide6.QtCore import QPoint, Qt
            from macroflow.services.session import WorkflowSession
            from macroflow.ui.qt.pages.workflows import WorkflowsPage

            app = QApplication([])
            for scale in (100, 125):
                apply_theme(app, scale)
                session = WorkflowSession.new('space_test')
                for idx in range(6):
                    session.add_step({'kind': 'script', 'script': f'步骤_{idx}.py'})
                for idx in range(12):
                    session.add_step({'kind': 'global_module', 'config': {'module_key': f'g_{idx}'}})
                ctx = Mock(
                    settings={}, library=[], autoroute_catalog=(), module_objects={},
                    workflow_session=session, python_workflow_building=False,
                    playback=Mock(running=False, paused=False), recording=Mock(running=False),
                )
                page = WorkflowsPage(ctx, embedded=True)
                page.setAttribute(Qt.WA_DontShowOnScreen, True)
                page.show()
                try:
                    for width, height in ((920, 580), (1080, 660)):
                        page.section_pivot.setCurrentIndex(0)
                        page.resize(width, height)
                        page.ensurePolished()
                        app.processEvents()
                        page.queue_scroll.widget().layout().activate()
                        app.processEvents()

                        viewport = page.queue_scroll.viewport()
                        assert page.queue_scroll.verticalScrollBar().maximum() == 0, (scale, width, height)
                        view_bottom = page.view.mapTo(viewport, QPoint(0, page.view.height())).y()
                        add_top = page.queue_add_card.mapTo(viewport, QPoint(0, 0)).y()
                        gap = add_top - view_bottom
                        assert 0 <= gap <= 24, (scale, width, height, view_bottom, add_top, gap)
                        last_rect = page.view.visualRect(page.steps_proxy.index(5, 0))
                        assert last_rect.isValid() and last_rect.bottom() < page.view.viewport().height(), (
                            scale, width, height, last_rect, page.view.viewport().height()
                        )
                        assert page.view.verticalScrollBar().maximum() == 0, (scale, width, height)

                        page.section_pivot.setCurrentIndex(1)
                        app.processEvents()
                        page.queue_scroll.widget().layout().activate()
                        app.processEvents()
                        row_h = page.global_view.verticalHeader().defaultSectionSize()
                        assert page.global_view.viewport().height() >= 6 * row_h, (
                            scale, width, height, page.global_view.viewport().height(), row_h
                        )
                        g_bottom = page.global_view.mapTo(viewport, QPoint(0, page.global_view.height())).y()
                        g_add_top = page.queue_add_card.mapTo(viewport, QPoint(0, 0)).y()
                        assert 0 <= (g_add_top - g_bottom) <= 24, (scale, width, height, g_bottom, g_add_top)
                finally:
                    page.hide()
                    page.setParent(None)
                    page.deleteLater()
                    app.processEvents()
        ''')

    def test_workflows_page_exposes_frequent_step_actions_outside_more_menu(self):
        self._run_qt('''
            from PySide6.QtCore import QPoint, Qt
            from macroflow.services.session import WorkflowSession
            from macroflow.ui.qt.pages import workflows as wf_mod
            from macroflow.ui.qt.pages.workflows import WorkflowsPage

            app = QApplication([])
            apply_theme(app, 100)
            session = WorkflowSession.new('toolbar_promote')
            for name in ('A.py', 'B.py', 'C.py'):
                session.add_step({'kind': 'script', 'script': name})
            ctx = Mock(
                settings={}, library=[], autoroute_catalog=(), module_objects={},
                workflow_session=session, python_workflow_building=False,
                playback=Mock(running=False, paused=False), recording=Mock(running=False),
            )
            page = WorkflowsPage(ctx, embedded=True)
            page.setAttribute(Qt.WA_DontShowOnScreen, True)
            page.resize(1080, 660)
            page.show()
            try:
                app.processEvents()
                # Bottom add-task row controls share identical vertical position and height
                row_widgets = (page.queue_choice, page.queue_config_button, page.queue_add_button)
                row_ys = [w.mapTo(page.queue_add_card, QPoint(0, 0)).y() for w in row_widgets]
                row_hs = [w.height() for w in row_widgets]
                assert max(row_ys) - min(row_ys) <= 1, row_ys
                assert max(row_hs) - min(row_hs) <= 1, row_hs
                promoted = (
                    page.step_move_up_button,
                    page.step_move_down_button,
                    page.step_duplicate_button,
                    page.step_toggle_button,
                    page.step_delete_button,
                    page.step_undo_button,
                    page.step_redo_button,
                    page.step_run_from_button,
                    page.step_more_button,
                )
                assert all(btn.isVisibleTo(page) for btn in promoted)
                assert page.step_controls.height() <= 36, page.step_controls.height()

                more_texts = [
                    a.text() for a in page.step_more_button.menu().actions()
                    if not a.isSeparator() and a.isVisible()
                ]
                assert more_texts == ['循环选中区间', '统一设置', '恢复计次', '进程名库'], more_texts

                # Without selection: selection-required buttons are disabled
                assert not page.step_move_up_button.isEnabled()
                assert not page.step_delete_button.isEnabled()
                assert not page.step_run_from_button.isEnabled()

                # Select row 1 (B.py), click 上移 -> becomes row 0
                page.view.selectRow(1)
                app.processEvents()
                assert page.step_move_up_button.isEnabled()
                page.step_move_up_button.click()
                assert [s['script'] for s in session.steps] == ['B.py', 'A.py', 'C.py']

                # Undo via direct toolbar button -> back to [A, B, C]
                assert page.step_undo_button.isEnabled()
                page.step_undo_button.click()
                assert [s['script'] for s in session.steps] == ['A.py', 'B.py', 'C.py']

                # Duplicate selected row 0 -> [A, A, B, C]
                page.view.selectRow(0)
                page.step_duplicate_button.click()
                assert len(session.steps) == 4
                assert [s['script'] for s in session.steps[:2]] == ['A.py', 'A.py']

                # Delete duplicated row 1
                page.view.selectRow(1)
                with patch.object(wf_mod, 'confirm_delete', return_value=True):
                    page.step_delete_button.click()
                assert [s['script'] for s in session.steps] == ['A.py', 'B.py', 'C.py']
            finally:
                page.hide()
                page.setParent(None)
                page.deleteLater()
                app.processEvents()
        ''')


if __name__ == '__main__':
    unittest.main()
