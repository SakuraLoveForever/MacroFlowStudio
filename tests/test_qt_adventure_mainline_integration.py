"""Sweep panel integration without showing windows or contacting the game."""
import os
import subprocess
import sys
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.services.adventure_mainline_selection import MainlineSelection
from macroflow.ui.qt.adventure_sweep_dialog import AdventureSweepWindow, _saved_mainline_selection


class MainlineSweepIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.context = SimpleNamespace(settings={'adventure_mainline_levels': [12, 2, 1, 1]})
        self.state = dict(running=False, busy=False, rows=[], member_status='',
                          status='已同步全部已解锁关卡，点击开始扫荡')
        self.trial = Mock(isChecked=Mock(return_value=False))
        self.forbidden = Mock(isChecked=Mock(return_value=False))
        self.mainline = Mock(isChecked=Mock(return_value=True))
        self.solo = Mock(isChecked=Mock(return_value=False))
        self.multi = Mock(isChecked=Mock(return_value=False))
        self.dialog = SimpleNamespace(
            context=self.context, service=Mock(snapshot=Mock(return_value=self.state)),
            checks={'trial': self.trial, 'forbidden': self.forbidden, 'mainline': self.mainline,
                    'normal_arena': Mock(isChecked=Mock(return_value=False)),
                    'solo': self.solo, 'multi': self.multi},
            _mainline_selection=MainlineSelection(selected_level_ids=[12, 2, 1, 1]),
            _footer_error='', status_label=Mock(), member_label=Mock(), progress_tables={},
            start_button=Mock(objectName=Mock(return_value='Primary')),
            mainline_fields=Mock(), tabs=Mock(currentIndex=Mock(return_value=0)),
            group_buttons=Mock(), progress_pages=Mock(),
        )
        for name in ('refresh', '_refresh_footer', '_scope_changed', '_request_refresh'):
            setattr(self.dialog, name, getattr(AdventureSweepWindow, name).__get__(self.dialog))

    def test_arena_only_uses_shared_start_and_stop(self):
        self.mainline.isChecked.return_value = False
        self.dialog.checks['normal_arena'].isChecked.return_value = True
        AdventureSweepWindow.toggle(self.dialog)
        self.dialog.service.start.assert_called_once_with(
            {'trial': False, 'forbidden': False}, normal_arena=True)
        self.state['running'] = True
        AdventureSweepWindow.toggle(self.dialog)
        self.dialog.service.stop.assert_called_once()

    def test_arena_does_not_bypass_empty_checked_mainline(self):
        self.dialog.checks['normal_arena'].isChecked.return_value = True
        self.dialog._mainline_selection = MainlineSelection()
        AdventureSweepWindow.toggle(self.dialog)
        self.dialog.service.start.assert_not_called()
        self.assertIn('请选择至少一个主线关卡', self.dialog.status_label.setText.call_args.args[0])

    def test_restores_only_known_integer_ids(self):
        raw = [12, 2, 1, 1, True, 2.0, '3', 9999, {}]
        self.assertEqual(_saved_mainline_selection({'adventure_mainline_levels': raw}).selected_level_ids(),
                         (1, 2, 12))
        self.assertEqual(_saved_mainline_selection({'adventure_mainline_levels': '1'}).selected_level_ids(), ())

    def test_mainline_only_starts_in_saved_stage_order(self):
        with patch('macroflow.ui.qt.adventure_sweep_dialog.storage.update_app_settings') as update:
            AdventureSweepWindow.toggle(self.dialog)

        update.assert_called_once_with(self.context.settings, {'adventure_mainline_levels': [1, 2, 12]})
        self.dialog.start_button.setText.assert_called_with('开始扫荡')
        self.dialog.start_button.setEnabled.assert_called_with(True)
        self.dialog.service.start.assert_called_once_with(
            {'trial': False, 'forbidden': False}, mainline_level_ids=(1, 2, 12))
        self.dialog.tabs.setCurrentIndex.assert_called_once_with(1)
        self.dialog.progress_pages.setCurrentIndex.assert_called_once_with(2)

    def test_mixed_scope_runs_the_selected_legacy_and_mainline_stages(self):
        self.trial.isChecked.return_value = True
        with patch('macroflow.ui.qt.adventure_sweep_dialog.storage.update_app_settings'):
            AdventureSweepWindow.toggle(self.dialog)

        self.dialog.service.start.assert_called_once_with(
            {'trial': True, 'forbidden': False}, mainline_level_ids=(1, 2, 12))

    def test_unchecked_mainline_selection_does_not_run_with_legacy(self):
        self.trial.isChecked.return_value = True
        self.mainline.isChecked.return_value = False
        with patch('macroflow.ui.qt.adventure_sweep_dialog.storage.update_app_settings') as update:
            AdventureSweepWindow.toggle(self.dialog)

        update.assert_not_called()
        self.dialog.service.start.assert_called_once_with({'trial': True, 'forbidden': False})

    def test_zone_only_starts_each_independent_selection(self):
        self.mainline.isChecked.return_value = False
        for modes in (('solo',), ('multi',), ('solo', 'multi')):
            with self.subTest(modes=modes):
                self.dialog.service.start.reset_mock()
                self.solo.isChecked.return_value = 'solo' in modes
                self.multi.isChecked.return_value = 'multi' in modes
                self.dialog._scope_changed()
                self.dialog.start_button.setEnabled.assert_called_with(True)
                AdventureSweepWindow.toggle(self.dialog)
                self.dialog.service.start.assert_called_once_with(
                    {'trial': False, 'forbidden': False}, endless_zone_modes=modes)

    def test_zone_selection_runs_with_legacy_and_mainline(self):
        self.trial.isChecked.return_value = True
        self.multi.isChecked.return_value = True
        with patch('macroflow.ui.qt.adventure_sweep_dialog.storage.update_app_settings') as update:
            AdventureSweepWindow.toggle(self.dialog)

        update.assert_called_once_with(self.context.settings, {'adventure_mainline_levels': [1, 2, 12]})
        self.dialog.service.start.assert_called_once_with(
            {'trial': True, 'forbidden': False}, mainline_level_ids=(1, 2, 12), endless_zone_modes=('multi',))

    def test_zone_does_not_bypass_an_empty_checked_mainline(self):
        self.multi.isChecked.return_value = True
        self.dialog._mainline_selection = MainlineSelection()
        AdventureSweepWindow.toggle(self.dialog)

        self.dialog.service.start.assert_not_called()
        self.assertIn('请选择至少一个主线关卡', self.dialog.status_label.setText.call_args.args[0])

    def test_checked_mainline_without_stages_does_not_start_any_group(self):
        self.trial.isChecked.return_value = True
        self.dialog._mainline_selection = MainlineSelection()
        AdventureSweepWindow.toggle(self.dialog)

        self.dialog.service.start.assert_not_called()
        self.dialog.refresh()
        self.assertIn('请选择至少一个主线关卡', self.dialog.status_label.setText.call_args.args[0])

    def test_save_error_is_visible_and_prevents_start(self):
        with patch('macroflow.ui.qt.adventure_sweep_dialog.storage.update_app_settings',
                   side_effect=OSError('无法写入')):
            AdventureSweepWindow.toggle(self.dialog)
        self.dialog.refresh()

        self.assertIn('无法写入', self.dialog.status_label.setText.call_args.args[0])
        self.dialog.service.start.assert_not_called()

    def test_empty_scope_disables_start_and_selection_enables_it_immediately(self):
        self.mainline.isChecked.return_value = False
        self.dialog.refresh()
        AdventureSweepWindow.toggle(self.dialog)
        self.dialog.start_button.setEnabled.assert_called_with(False)
        self.assertIn('请选择扫荡范围', self.dialog.status_label.setText.call_args.args[0])
        self.dialog.service.start.assert_not_called()

        self.forbidden.isChecked.return_value = True
        self.dialog._scope_changed(True)
        self.dialog.start_button.setText.assert_called_with('开始扫荡')
        self.dialog.start_button.setEnabled.assert_called_with(True)

    def test_running_and_busy_precede_start(self):
        self.state.update(running=True, busy=True, status='正在扫荡')
        self.dialog.refresh()
        self.dialog.start_button.setText.assert_called_with('停止扫荡')
        self.dialog.start_button.setEnabled.assert_called_with(True)
        self.dialog.status_label.setText.assert_called_with('正在扫荡')
        AdventureSweepWindow.toggle(self.dialog)
        self.dialog.service.stop.assert_called_once_with()

        self.state.update(running=False, status='等待请求收尾')
        self.dialog.refresh()
        self.dialog.start_button.setText.assert_called_with('停止中…')
        self.dialog.start_button.setEnabled.assert_called_with(False)
        self.mainline.setEnabled.assert_called_with(False)
        self.solo.setEnabled.assert_called_with(False)
        self.multi.setEnabled.assert_called_with(False)
        AdventureSweepWindow.toggle(self.dialog)
        self.dialog.service.start.assert_not_called()

    def test_runtime_displays_expert_target_and_outcome(self):
        table = self.dialog.progress_tables['mainline'] = Mock()
        self.state['rows'] = [
            dict(group='mainline', name='霓幻城寨1', difficulty=6, free=0, quick=100,
                 quick_target=100, target=100, status='已完成'),
            dict(group='mainline', name='霓幻城寨2', difficulty=6, free=0, quick=0,
                 quick_target=None, target=0, status='等待库存同步'),
        ]
        with patch('macroflow.ui.qt.adventure_sweep_dialog.update_history') as update:
            self.dialog.refresh()
        update.assert_called_once_with(table, [
            ['霓幻城寨1 · 专家', '100 / 100', '已完成'],
            ['霓幻城寨2 · 专家', '待计算', '等待库存同步'],
        ])

    def test_terminal_runtime_message_stays_visible_when_selection_changes(self):
        self.state['status'] = '上次操作结果未确认，今日进度已保留'
        self.dialog._scope_changed()
        self.assertEqual(self.dialog.status_label.setText.call_args.args[0], self.state['status'])

    def test_zone_title_and_independent_choices_share_one_row(self):
        code = '''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication, QGridLayout, QLabel
            from macroflow.services.adventure_sweep import AdventureSweepService
            from macroflow.ui.qt.adventure_sweep_dialog import AdventureSweepWindow

            app = QApplication([])
            service = AdventureSweepService(persist_state=Mock())
            context = SimpleNamespace(adventure_sweep_service=service)
            dialog = AdventureSweepWindow(context)
            title, = [label for label in dialog.findChildren(QLabel) if label.text() == '无尽战区']
            grid, = [layout for layout in dialog.findChildren(QGridLayout) if layout.indexOf(title) >= 0]
            row, column, _, _ = grid.getItemPosition(grid.indexOf(title))
            choices = grid.itemAtPosition(row, column + 1).layout()
            solo, multi = dialog.checks['solo'], dialog.checks['multi']
            assert choices.itemAt(0).widget() is solo and solo.text() == '单人挑战'
            assert choices.itemAt(1).widget() is multi and multi.text() == '多人挑战'
            assert not solo.isChecked() and not multi.isChecked()
            solo.setChecked(True)
            assert solo.isChecked() and not multi.isChecked()
            multi.setChecked(True)
            assert solo.isChecked() and multi.isChecked()
            solo.setChecked(False)
            assert not solo.isChecked() and multi.isChecked()

            service.start({}, endless_zone_modes=('multi',), listen=False)
            reopened = AdventureSweepWindow(context)
            assert not reopened.checks['solo'].isChecked()
            assert reopened.checks['multi'].isChecked()
            assert not reopened.checks['solo'].isEnabled() and not reopened.checks['multi'].isEnabled()
            assert service.listener is None
        '''
        result = subprocess.run([sys.executable, '-c', textwrap.dedent(code)], capture_output=True,
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'),
                                text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_arena_scope_and_confirmed_progress_share_the_approved_panel(self):
        code = """
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt.adventure_sweep_dialog import AdventureSweepWindow
            app = QApplication([])
            state = dict(enabled={'trial': False, 'forbidden': False, 'normal_arena': True},
                mainline_level_ids=[], endless_zone_modes=(), running=False, busy=False,
                rows=[], status='已确认', member_status='会员已生效',
                arena=dict(floor={'floor': 4}, used=3, raid_max=10, result='', status='已确认3次'))
            service = Mock(snapshot=Mock(return_value=state))
            context = SimpleNamespace(adventure_sweep_service=service, settings={})
            dialog = AdventureSweepWindow(context)
            assert dialog.width() == 540
            assert 350 <= dialog.height() <= 500  # Existing fit helper shrinks to content or screen.
            assert dialog.checks['normal_arena'].isChecked()
            assert dialog.progress_pages.count() == 4
            table = dialog.progress_tables['normal_arena']
            assert table.item(0, 0).text() == '第 4 层'
            assert table.item(0, 1).text() == '3 / 10'
            assert table.item(0, 2).text() == '已确认3次'
            dialog.toggle()
            service.start.assert_called_once_with({'trial': False, 'forbidden': False}, normal_arena=True)
            dialog._timer.stop()
        """
        result = subprocess.run([sys.executable, '-c', textwrap.dedent(code)], capture_output=True,
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'),
                                text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
