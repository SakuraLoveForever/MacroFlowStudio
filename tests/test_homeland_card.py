import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.services.homeland import HomelandService
from macroflow.ui.qt.pages.plugins import PluginsPage


class HomelandCardTests(unittest.TestCase):
    def page(self, *, recipes=(112, 113), slots=(1, None, None, None, None),
             running=False, chest_running=False, busy=False, chest_busy=False):
        service = Mock()
        service.snapshot.return_value = {
            'running': running, 'busy': busy, 'status': '工作台状态',
            'selected_recipe_ids': list(recipes),
            'chest': {'running': chest_running, 'busy': chest_busy,
                      'status': '宝箱状态', 'slots': [999] * 5},
        }
        page = SimpleNamespace(
            context=SimpleNamespace(homeland_service=service, settings={
                'homeland_recipe_id': recipes[0], 'homeland_recipe_id_2': recipes[1],
                'homeland_chest_slots': list(slots),
            }), banner=Mock(), homeland_label=Mock(), homeland_button=Mock(),
            _refresh_homeland=Mock())
        return page, service

    def test_start_uses_saved_two_recipes_and_materials(self):
        page, service = self.page()
        PluginsPage._toggle_homeland(page)
        service.start.assert_called_once_with()
        service.start_chest.assert_called_once_with([1, None, None, None, None])
        service.start_listening.assert_called_once_with()
        page._refresh_homeland.assert_called_once_with()

    def test_cleared_selection_does_not_revive_previous_saved_recipes(self):
        page, service = self.page(recipes=(None, None), slots=(None,) * 5)
        page.context.settings['homeland_recipe_id'] = 113
        PluginsPage._toggle_homeland(page)
        service.start.assert_not_called()
        service.start_chest.assert_not_called()
        service.start_listening.assert_not_called()
        PluginsPage._refresh_homeland(page)
        page.homeland_button.setText.assert_called_once_with('开始领取')
        page.homeland_button.setEnabled.assert_called_once_with(False)

    def test_start_workbench_without_chest(self):
        page, service = self.page(recipes=(None, 113), slots=(None,) * 5)
        PluginsPage._toggle_homeland(page)
        service.start.assert_called_once_with()
        service.start_chest.assert_not_called()
        service.start_listening.assert_called_once_with()

    def test_resume_preserves_latest_selection_when_preference_write_fails(self):
        page, _ = self.page(recipes=(113, None), slots=(None,) * 5)
        service = HomelandService(selected_recipe_ids=[113],
                                   persist_state=Mock(side_effect=OSError('disk unavailable')))
        self.addCleanup(service.close)
        page.context.homeland_service = service
        service.set_recipes([None, 112])
        with patch.object(service, 'start_listening'):
            PluginsPage._toggle_homeland(page)

        self.assertTrue(service.snapshot()['running'])
        self.assertEqual(service.snapshot()['selected_recipe_ids'], [None, 112])

    def test_unsaved_live_selection_enables_card_with_empty_disk_settings(self):
        page, _ = self.page(recipes=(None, 112), slots=(None,) * 5)
        page.context.settings['homeland_recipe_id_2'] = None
        PluginsPage._refresh_homeland(page)
        page.homeland_button.setEnabled.assert_called_once_with(True)

    def test_start_chest_without_workbench(self):
        page, service = self.page(recipes=(None, None))
        PluginsPage._toggle_homeland(page)
        service.start.assert_not_called()
        service.start_chest.assert_called_once_with([1, None, None, None, None])

    def test_stop_controls_both_loops_even_when_only_one_is_running(self):
        for component in ('running', 'chest_running'):
            with self.subTest(component=component):
                page, service = self.page(**{component: True})
                PluginsPage._toggle_homeland(page)
                service.stop.assert_called_once_with()
                service.start.assert_not_called()
                service.start_chest.assert_not_called()
                PluginsPage._refresh_homeland(page)
                page.homeland_button.setText.assert_called_once_with('停止领取')
                page.homeland_button.setEnabled.assert_called_once_with(True)

    def test_pending_stop_cannot_be_restarted(self):
        for component in ('busy', 'chest_busy'):
            with self.subTest(component=component):
                page, service = self.page(**{component: True})
                PluginsPage._toggle_homeland(page)
                service.start.assert_not_called()
                service.start_chest.assert_not_called()
                PluginsPage._refresh_homeland(page)
                page.homeland_button.setText.assert_called_once_with('停止中…')
                page.homeland_button.setEnabled.assert_called_once_with(False)

    def test_running_loop_can_stop_while_request_is_busy(self):
        page, service = self.page(running=True, busy=True)
        PluginsPage._toggle_homeland(page)
        service.stop.assert_called_once_with()

    def test_one_component_failure_does_not_block_other_and_reports_error(self):
        page, service = self.page()
        service.start.side_effect = RuntimeError('工作台请求结果不明')
        PluginsPage._toggle_homeland(page)
        service.start_chest.assert_called_once()
        page.banner.show_message.assert_called_once_with('工作台请求结果不明', 'error', 5000)
        page._refresh_homeland.assert_called_once_with()

    def test_idle_with_configuration_is_ready_to_start_and_keeps_status(self):
        page, _ = self.page()
        PluginsPage._refresh_homeland(page)
        page.homeland_label.setText.assert_called_once_with('工作台状态\n宝箱：宝箱状态')
        page.homeland_button.setText.assert_called_once_with('开始领取')
        page.homeland_button.setEnabled.assert_called_once_with(True)
