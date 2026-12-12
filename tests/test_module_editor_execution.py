"""Headless contracts for the module editor and its real playback entry."""
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core import module_schema as schema, storage
from macroflow.ui.qt.module_editor import ModuleEditorDialog
from macroflow.ui.qt.image_preview import open_template_image
from macroflow.ui.qt.module_execution import _ModuleActionTest
from macroflow.ui.qt.pages.modules import ModulesPage


def modules():
    return {'r': schema.new_recognition_module(name='识别名称', recognize='process', process_name='game.exe'),
            'a': schema.new_action_module(name='已保存名称', recognition_key='r', start_delay_ms=0,
                                         on_success_actions=[{'type': 'key_press', 'vk': 65}])}


class ModuleSnapshotTests(unittest.TestCase):
    def test_nested_snapshot_restores_outer_module_set(self):
        outer, inner = modules(), modules()
        inner['a']['name'] = 'inner'
        with storage.module_snapshot(outer):
            with storage.module_snapshot(inner):
                self.assertEqual(storage.load_module_objects()['a']['name'], 'inner')
            self.assertEqual(storage.load_module_objects()['a']['name'], '已保存名称')

    def test_snapshot_is_deep_and_restores_after_failure(self):
        original = modules()
        with patch.object(storage, '_read_module_repository', return_value=({}, None)):
            baseline = storage.load_module_objects()
            with self.assertRaisesRegex(RuntimeError, 'stop'):
                with storage.module_snapshot(original):
                    original['a']['name'] = 'mutated'
                    loaded = storage.load_module_objects(key='a')
                    self.assertEqual(loaded['a']['name'], '已保存名称')
                    loaded['r']['name'] = 'local'
                    self.assertEqual(storage.load_module_objects()['r']['name'], '识别名称')
                    raise RuntimeError('stop')
            self.assertEqual(storage.load_module_objects(), baseline)

    def test_snapshot_does_not_leak_to_other_thread(self):
        result = []
        with patch.object(storage, '_read_module_repository', return_value=({}, None)):
            baseline = storage.load_module_objects()
            with storage.module_snapshot(modules()):
                worker = threading.Thread(target=lambda: result.append(storage.load_module_objects()))
                worker.start(); worker.join()
                self.assertIn('a', storage.load_module_objects())
            self.assertEqual(result, [baseline])


class ModulePlaybackEntryTests(unittest.TestCase):
    def setUp(self):
        from macroflow.services import module_test
        self.module_test = module_test

    def test_unsaved_draft_uses_worker_scope_once_without_saving(self):
        repository = modules()
        draft = {**repository['a'], 'name': '草稿', 'on_success_actions': [{'type': 'key_press', 'vk': 66}]}
        playback = Mock()
        playback.running = False
        playback.play_actions.return_value = True
        with patch.object(storage, 'save_module_objects') as save:
            self.assertTrue(self.module_test.start_module_test(playback, draft, repository, key='a', label='test'))
            save.assert_not_called()
        args, kwargs = playback.play_actions.call_args
        self.assertEqual(kwargs['repeats'], 1)
        self.assertEqual(args[0][0]['type'], 'image_match')
        with kwargs['guard_scope']():
            self.assertEqual(storage.load_module_objects(key='a')['a'], draft)
        self.assertEqual(repository['a']['name'], '已保存名称')

    def test_busy_playback_does_not_start(self):
        playback = Mock(running=True)
        self.assertFalse(self.module_test.start_module_test(playback, modules()['a'], modules(), key='a'))
        playback.play_actions.assert_not_called()

    def test_disabled_selected_module_is_diagnostic_only(self):
        repository = modules()
        repository['a']['enabled'] = False
        playback = Mock(running=False)
        self.assertTrue(self.module_test.start_module_test(playback, repository['a'], repository, key='a'))
        self.assertFalse(repository['a']['enabled'])

    def test_player_runs_success_and_failure_branches(self):
        from macroflow.services.playback import PlaybackService
        for recognized, expected in ((True, 65), (False, 66)):
            with self.subTest(recognized=recognized):
                repository = modules()
                repository['a']['on_timeout_actions'] = [{'type': 'key_press', 'vk': 66}]
                service = PlaybackService()
                service.player._probe_bound_recognition = Mock(return_value={'matched': recognized, 'match': None})
                service.player._wait = Mock()
                with patch.object(service, '_enter_focus'), patch.object(service, '_leave_focus'), \
                        patch.object(service, '_save_diagnostic', return_value={}), \
                        patch('macroflow.execution.player.core.send_key') as send_key, \
                        patch('macroflow.services.playback.private_execution_scope', return_value=nullcontext()):
                    self.assertTrue(self.module_test.start_module_test(service, repository['a'], repository, key='a'))
                    self.assertTrue(service.wait(5))
                self.assertTrue(service.last_ok, service.last_error)
                self.assertEqual(send_key.call_args_list[0].args, (expected, True))
                self.assertEqual(send_key.call_args_list[1].args, (expected, False))

    def test_nested_module_reference_uses_the_same_draft_snapshot(self):
        from macroflow.core.modules import module_action_for_key
        from macroflow.services.playback import PlaybackService
        repository = modules()
        repository['b'] = schema.new_action_module(name='嵌套', recognition_key='r', start_delay_ms=0,
                                                   on_success_actions=[{'type': 'key_press', 'vk': 66}])
        repository['a']['on_success_actions'] = [module_action_for_key('b', 'switch', modules=repository)]
        service = PlaybackService()
        service.player._probe_bound_recognition = Mock(return_value={'matched': True, 'match': None})
        service.player._wait = Mock()
        with patch.object(service, '_enter_focus'), patch.object(service, '_leave_focus'), \
                patch.object(service, '_save_diagnostic', return_value={}), \
                patch('macroflow.execution.player.core.send_key') as send_key, \
                patch('macroflow.services.playback.private_execution_scope', return_value=nullcontext()):
            self.assertTrue(self.module_test.start_module_test(service, repository['a'], repository, key='a'))
            self.assertTrue(service.wait(5))
        self.assertTrue(service.last_ok, service.last_error)
        self.assertEqual(service.player._probe_bound_recognition.call_count, 2)
        self.assertEqual(send_key.call_args_list[0].args, (66, True))


class EditorHeadlessContracts(unittest.TestCase):
    def test_visibility_refresh_does_not_overwrite_an_existing_name(self):
        caller = SimpleNamespace(module_kind='action', modules=modules(), _special=False, name_edit=Mock(),
            category_combo=Mock(), sample_test=Mock(), recognition_body=Mock(), action_body=Mock(),
            special_body=Mock(), recognition_combo=Mock(), preview_template_button=Mock(),
            match_interval_host=Mock(), interval_spin=Mock(), _set_row_visible=Mock(), action_form=Mock(),
            expected_number_spin=Mock(), hold_spin=Mock(), hold_check=Mock(), success_editor=Mock(),
            timeout_editor=Mock(), save_button=Mock(), _resize_to_contents=Mock(),
            setWindowTitle=Mock(), test_hint=Mock(), desktop_test=Mock(), edit_recognition_button=Mock(),
            _test_busy=False, _test_status='未测试')
        caller.recognition_combo.currentData.return_value = 'r'
        caller.category_combo.currentData.return_value = 'switch'
        ModuleEditorDialog._sync_visibility(caller)
        caller.name_edit.setText.assert_not_called()
        caller.preview_template_button.setEnabled.assert_called_once_with(False)

    def test_active_recognition_choice_syncs_name(self):
        caller = SimpleNamespace(modules=modules(), recognition_combo=Mock(), name_edit=Mock(),
                                 _sync_visibility=Mock(), module_kind='action', _selected_recognition_key='')
        caller.recognition_combo.currentData.return_value = 'r'
        ModuleEditorDialog._recognition_selected(caller)
        caller.name_edit.setText.assert_called_once_with('识别名称')
        caller._sync_visibility.assert_called_once()

    def test_branch_selection_never_resizes_window(self):
        editor = Mock()
        editor.isHidden.return_value = False
        editor.complex.isHidden.return_value = True
        editor.summary.return_value = '单击'
        caller = SimpleNamespace(action_body=Mock(), selected_action_label=Mock(), _resize_to_contents=Mock(),
                                 success_editor=editor, pages=Mock())
        caller.action_body.isHidden.return_value = False
        ModuleEditorDialog._branch_changed(caller, editor)
        caller._resize_to_contents.assert_not_called()

    def test_preview_has_modal_editor_parent(self):
        owner = Mock()
        owner._template_image_window = None
        with patch('macroflow.ui.qt.image_preview.TemplateImageDialog') as dialog:
            open_template_image(owner, Path('image.png'))
        self.assertIs(dialog.call_args.args[0], owner)

    def test_switching_branch_restores_the_same_scroll_position(self):
        caller = SimpleNamespace(scroll=Mock(), branch_pages=Mock(), branch_modes=Mock(),
                                 success_editor=Mock(), timeout_editor=Mock(), _branch_changed=Mock())
        caller.scroll.verticalScrollBar.return_value.value.return_value = 73
        with patch('macroflow.ui.qt.module_editor.QTimer.singleShot', side_effect=lambda _ms, _owner, task: task()):
            ModuleEditorDialog._show_branch(caller, 1)
        self.assertEqual(caller.scroll.verticalScrollBar.return_value.setValue.call_args_list,
                         [unittest.mock.call(73), unittest.mock.call(73)])
        caller.branch_pages.setCurrentIndex.assert_called_once_with(1)

    def test_editor_action_test_passes_full_draft(self):
        draft = modules()['a']
        caller = SimpleNamespace(_draft=lambda: draft, modules=modules(), context=Mock(), key='a',
                                 _show_test_result=Mock(), _cancel_test=Mock(), _set_test_busy=Mock(), banner=Mock())
        with patch('macroflow.ui.qt.module_editor.start_module_action_test', return_value=True) as start:
            ModuleEditorDialog._test(caller)
        self.assertEqual(start.call_args.args[2], draft)

    def test_context_menu_only_contains_test_and_copy(self):
        view = Mock()
        view.indexAt.return_value.isValid.return_value = True
        caller = SimpleNamespace(_view_for=lambda value: view, _current_key=lambda value: 'a',
                                 context=SimpleNamespace(module_objects=modules()), _test=Mock(), _duplicate=Mock())
        with patch('macroflow.ui.qt.pages.modules.QMenu') as menu:
            ModulesPage._context_menu(caller, None)
        self.assertEqual([c.args[0] for c in menu.return_value.addAction.call_args_list], ['识别测试', '复制'])
        menu.return_value.addMenu.assert_not_called()

    def test_saved_module_test_uses_full_action(self):
        caller = SimpleNamespace(_current_key=lambda: 'a', context=SimpleNamespace(module_objects=modules()),
                                 _show_test_result=Mock(), banner=Mock())
        with patch('macroflow.ui.qt.pages.modules.start_module_action_test', return_value=True) as start:
            ModulesPage._test(caller)
        self.assertEqual(start.call_args.args[2], modules()['a'])


class ModuleTestLifecycleTests(unittest.TestCase):
    def controller(self):
        app = SimpleNamespace(installEventFilter=Mock(), removeEventFilter=Mock())
        context = SimpleNamespace(playback=Mock(running=False), recording=Mock(running=False),
                                  playbackEvent=Mock(), bound_hwnd=None)
        owner = Mock()
        owner.window.return_value = owner
        controller = SimpleNamespace(app=app, context=None, owner=None, windows=None, label='',
                                     on_result=None, on_cancel=None)
        for name in ('_event', '_restore', 'cancel'):
            setattr(controller, name, MethodType(getattr(_ModuleActionTest, name), controller))
        return controller, context, owner

    def test_real_worker_finished_contract_for_stop_success_and_failure(self):
        from macroflow.services.module_test import start_module_test
        from macroflow.services.playback import PlaybackService
        for outcome in ('stop', 'success', 'failure'):
            with self.subTest(outcome=outcome):
                controller, context, owner = self.controller()
                events = []
                service = context.playback = PlaybackService(on_event=events.append)
                def recognize(*_args):
                    if outcome == 'stop':
                        service.stop()
                    elif outcome == 'failure':
                        raise RuntimeError('识别执行异常')
                    return {'matched': True, 'match': None}
                service.player._probe_bound_recognition = recognize
                service.player._wait = Mock()
                with patch.object(service, '_enter_focus'), patch.object(service, '_leave_focus'), \
                        patch.object(service, '_save_diagnostic', return_value={}), \
                        patch('macroflow.execution.player.core.send_key'), \
                        patch('macroflow.services.playback.private_execution_scope', return_value=nullcontext()):
                    self.assertTrue(start_module_test(service, modules()['a'], modules(), key='a', label='lifecycle'))
                    self.assertTrue(service.wait(5))
                event = next(event for event in events if event['kind'] == 'finished')
                self.assertNotIn('workflow_id', event)
                self.assertIs(event['stopped'], outcome == 'stop')
                result, cancelled = Mock(), Mock()
                controller.label, controller.context, controller.owner = 'lifecycle', context, owner
                controller.on_result, controller.on_cancel = result, cancelled
                with patch('macroflow.ui.qt.module_execution.isValid', return_value=True):
                    controller._event(event)
                self.assertIsNone(controller.context)
                context.playbackEvent.disconnect.assert_called_once()
                if outcome == 'stop':
                    cancelled.assert_called_once(); result.assert_not_called()
                else:
                    cancelled.assert_not_called(); result.assert_called_once()
                    if outcome == 'success':
                        self.assertEqual(result.call_args.args, ((True, '模块已执行完成'), None))
                    else:
                        self.assertIsInstance(result.call_args.args[1], RuntimeError)

    def test_completion_restores_windows_before_result_and_ignores_old_events(self):
        controller, context, owner = self.controller()
        result = Mock()
        with patch('macroflow.ui.qt.module_execution.hidden_app_windows') as windows, \
                patch('macroflow.ui.qt.module_execution.start_module_test', return_value=True), \
                patch('macroflow.ui.qt.module_execution.isValid', return_value=True):
            self.assertTrue(_ModuleActionTest.start(controller, owner, context, modules()['a'], modules(),
                                                   key='a', on_result=result, on_cancel=Mock()))
            controller._event({'kind': 'finished', 'label': 'old', 'ok': True})
            result.assert_not_called()
            controller._event({'kind': 'finished', 'label': controller.label, 'ok': True})
            windows.return_value.__exit__.assert_called_once()
            self.assertIsNone(controller.context)
            result.assert_called_once_with((True, '模块已执行完成'), None)
            context.playbackEvent.disconnect.assert_called_once()

    def test_stopped_and_failed_tests_cleanup_and_allow_another_start(self):
        for payload in ({'stopped': True}, {'ok': False, 'detail': '输入失败'}):
            with self.subTest(payload=payload):
                controller, context, owner = self.controller()
                result, cancelled = Mock(), Mock()
                with patch('macroflow.ui.qt.module_execution.hidden_app_windows') as windows, \
                        patch('macroflow.ui.qt.module_execution.start_module_test', return_value=True), \
                        patch('macroflow.ui.qt.module_execution.isValid', return_value=True):
                    self.assertTrue(_ModuleActionTest.start(controller, owner, context, modules()['a'], modules(),
                                       key='a', on_result=result, on_cancel=cancelled))
                    controller.cancel()
                    context.playback.stop.assert_called_once()
                    self.assertIs(controller.context, context)
                    controller._event({'kind': 'finished', 'label': controller.label, **payload})
                    self.assertIsNone(controller.context)
                    windows.return_value.__exit__.assert_called_once()
                    if payload.get('stopped'):
                        cancelled.assert_called_once(); result.assert_not_called()
                    else:
                        self.assertIsInstance(result.call_args.args[1], RuntimeError)
                    self.assertTrue(_ModuleActionTest.start(controller, owner, context, modules()['a'], modules(),
                                       key='a', on_result=result, on_cancel=cancelled))
                    controller._restore()

    def test_start_error_restores_windows_and_connections(self):
        controller, context, owner = self.controller()
        with patch('macroflow.ui.qt.module_execution.hidden_app_windows') as windows, \
                patch('macroflow.ui.qt.module_execution.start_module_test', side_effect=RuntimeError('启动失败')):
            with self.assertRaisesRegex(RuntimeError, '启动失败'):
                _ModuleActionTest.start(controller, owner, context, modules()['a'], modules(),
                                       key='a', on_result=Mock(), on_cancel=Mock())
        self.assertIsNone(controller.context)
        windows.return_value.__exit__.assert_called_once()
        context.playbackEvent.disconnect.assert_called_once()

    def test_global_stop_during_window_parking_does_not_start_a_new_worker(self):
        from macroflow.services.playback import PlaybackService
        controller, context, owner = self.controller()
        context.playback = PlaybackService()
        cancelled, result = Mock(), Mock()
        with patch('macroflow.ui.qt.module_execution.hidden_app_windows') as windows, \
                patch('macroflow.ui.qt.module_execution.start_module_test', return_value=True) as start, \
                patch('macroflow.ui.qt.module_execution.isValid', return_value=True):
            windows.return_value.__enter__.side_effect = context.playback.stop
            self.assertTrue(_ModuleActionTest.start(controller, owner, context, modules()['a'], modules(),
                               key='a', on_result=result, on_cancel=cancelled))
        start.assert_not_called()
        cancelled.assert_called_once_with()
        result.assert_not_called()
        self.assertIsNone(controller.context)
        windows.return_value.__exit__.assert_called_once()

    def test_window_parking_uses_opacity_and_never_reopens_a_closed_window(self):
        from macroflow.ui.qt import screen
        owner = Mock()
        owner.window.return_value = owner
        owner.windowOpacity.return_value = .8
        with patch.object(screen.QApplication, 'topLevelWidgets', return_value=[owner]), \
                patch.object(screen, '_window_depth', return_value=0), \
                patch.object(screen.QGuiApplication, 'processEvents'):
            parked = screen._park_windows()
        owner.setWindowOpacity.assert_called_once_with(0.)
        owner.hide.assert_not_called()
        screen._restore_windows(parked, owner)
        owner.show.assert_not_called()


class StandaloneTriggerContractTests(unittest.TestCase):
    def monitor(self):
        from macroflow.services.playback import PlaybackService
        service = PlaybackService()
        guards = service._script_guard_service = Mock()
        guards.register_trigger.return_value = ['script-trigger']
        service._script_trigger = {'template': 'trigger.png'}
        service._heartbeat = Mock()
        service.player.on_guard_poll = None
        service.player.stop_event.wait = Mock(side_effect=lambda _timeout: service.player.stop_event.set() or True)
        service.player.handle_guard_hit = Mock()
        return service, guards

    def run_monitor(self, service):
        return service._monitor_standalone_trigger(actions=[], hwnd=None, activate_target=False,
                                                   activation_hwnd=None, source_screen=None)

    def test_standalone_monitor_completes_claimed_hit_without_bound_player_poll(self):
        service, guards = self.monitor()
        completed = Mock()
        guards.poll.side_effect = [{'guard_key': 'script-trigger', '_on_handled': completed}, None]
        self.assertIsNone(service.player.on_guard_poll)
        self.run_monitor(service)
        service.player.handle_guard_hit.assert_called_once()
        completed.assert_called_once_with()
        guards.clear_keys.assert_called_once_with(['script-trigger'])

    def test_standalone_monitor_stop_after_poll_never_runs_handler(self):
        from macroflow.execution.player import PlaybackStopped
        service, guards = self.monitor()
        def poll():
            service.player.stop_event.set()
            return {'guard_key': 'script-trigger'}
        guards.poll.side_effect = poll
        try:
            self.run_monitor(service)
        except PlaybackStopped:
            pass
        service.player.handle_guard_hit.assert_not_called()
        guards.clear_keys.assert_called_once_with(['script-trigger'])

    def test_standalone_monitor_handler_error_releases_claim_and_registration(self):
        service, guards = self.monitor()
        completed = Mock()
        guards.poll.return_value = {'guard_key': 'script-trigger', '_on_handled': completed}
        service.player.handle_guard_hit.side_effect = RuntimeError('全局执行失败')
        with self.assertRaisesRegex(RuntimeError, '全局执行失败'):
            self.run_monitor(service)
        completed.assert_called_once_with()
        guards.clear_keys.assert_called_once_with(['script-trigger'])


if __name__ == '__main__':
    unittest.main()
