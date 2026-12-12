import unittest
import sys
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

class ProcessDetectionTests(unittest.TestCase):
    def test_close_option_is_opt_in_and_only_valid_for_process_modules(self):
        from macroflow.core.storage import _normalize_object
        self.assertFalse(_normalize_object({'recognize': 'process'})['close_process_on_success'])
        self.assertTrue(_normalize_object({'recognize': 'process', 'close_process_on_success': True})['close_process_on_success'])
        for recognize in ('image', 'text', 'none', 'number'):
            self.assertFalse(_normalize_object({'recognize': recognize, 'close_process_on_success': True})['close_process_on_success'])

    def test_save_preserves_explicit_close_option_only_in_process_mode(self):
        from tests.test_module_objects import TemplateRegionTests
        from tests.helpers.patches import package_patch
        for enabled in (False, True):
            form = TemplateRegionTests()._form(recognize='进程检测')
            form.process_name_var.get.return_value = 'Game.exe'
            form.close_process_on_success_var = Mock()
            form.close_process_on_success_var.get.return_value = enabled
            with package_patch('dialogs', 'show_floating_notice'):
                form.save()
            self.assertIs(form.result[2]['close_process_on_success'], enabled)

    def test_process_is_closed_only_after_success_and_before_additional_actions(self):
        from macroflow.execution.player import MacroPlayer
        from macroflow.core.module_schema import new_action_module, new_recognition_module
        recognition = new_recognition_module(recognize='process', process_name='Game.exe')
        for enabled, present in ((False, True), (True, False), (True, True)):
            player = MacroPlayer()
            order = []
            player._wait = lambda ms: order.append('segment') if ms == 1 else None
            actions = ([{'type': 'close_process'}] if enabled else []) + [{'type': 'delay', 'ms': 1}]
            obj = new_action_module(recognition_key='recognition', start_delay_ms=0,
                                    on_success_actions=actions)
            modules = {'module:x': obj, 'recognition': recognition}
            with patch('macroflow.execution.player.image.load_module_objects', return_value=modules), \
                 patch('macroflow.execution.player.image.is_process_running', return_value=present), \
                 patch('macroflow.execution.player.modules.terminate_named_processes', side_effect=lambda name: order.append(name) or 1):
                player._execute_image({'module_ref': True, 'module_key': 'module:x'}, None)
            self.assertEqual(order, ['Game.exe', 'segment'] if enabled and present else ['segment'] if present else [])

    def test_global_hit_carries_close_action_on_success_only(self):
        from tests.test_global_detect import GuardTestHelpers
        helper = GuardTestHelpers()
        app = helper._make_guard_app()
        for kind in ('success', 'timeout'):
            guard = helper._make_guard('', recognize='process', process_name='Game.exe',
                                       close_process_on_success=True, trigger_kind=kind, after_action='continue')
            hit = app._build_guard_hit(guard, resolve_hwnd=False)
            self.assertEqual(hit.get('close_process_name'), 'Game.exe' if kind == 'success' else None)
            if kind == 'success':
                self.assertFalse(guard.get('warned_no_action', False))
        from macroflow.execution.player import MacroPlayer
        player = MacroPlayer()
        player.guard_settle_ms = 0
        with patch('macroflow.execution.player.modules.terminate_named_processes', return_value=1) as close:
            player.handle_guard_hit({'kind': 'success', 'close_process_name': 'Game.exe'})
        close.assert_called_once_with('Game.exe')

    def test_close_matches_exact_name_and_tolerates_a_process_exiting(self):
        from macroflow.execution import process_close
        import psutil
        targets = [Mock(), Mock(), Mock()]
        for process, name in zip(targets, ('Game.exe', 'game.exe', 'OtherGame.exe')):
            process.name.return_value = name
        targets[1].terminate.side_effect = psutil.NoSuchProcess(123)
        with patch.object(process_close.psutil, 'process_iter', return_value=targets), \
             patch.object(process_close.psutil, 'wait_procs', return_value=([targets[0]], [])):
            self.assertEqual(process_close.terminate_named_processes('GAME.EXE'), 1)
        targets[0].terminate.assert_called_once()
        targets[2].terminate.assert_not_called()

    def test_permission_and_exit_timeout_are_reported_as_failures(self):
        from macroflow.execution import process_close
        import psutil
        process = Mock()
        process.name.return_value = 'Game.exe'
        with patch.object(process_close.psutil, 'process_iter', return_value=[process]), \
             patch.object(process_close.psutil, 'wait_procs', return_value=([], [process])):
            process.terminate.side_effect = psutil.AccessDenied(123)
            with self.assertRaisesRegex(RuntimeError, '没有权限'):
                process_close.terminate_named_processes('Game.exe')
            process.terminate.side_effect = None
            with self.assertRaisesRegex(RuntimeError, '超时'):
                process_close.terminate_named_processes('Game.exe')

    def test_global_module_refresh_does_not_restore_the_retired_implicit_close_option(self):
        from tests.test_global_detect import GuardTestHelpers
        from macroflow.core.storage import _normalize_object
        helper = GuardTestHelpers()
        app = helper._make_guard_app()
        guard = helper._make_guard('', module_ref=True, module_key='module:x')
        for enabled in (True, False):
            obj = _normalize_object(dict(recognize='process', process_name='Game.exe', close_process_on_success=enabled))
            with patch('macroflow.ui.app.guards.registered_module_object', return_value=obj):
                app._refresh_guard_from_module(guard)
            self.assertFalse(guard['close_process_on_success'])

    def test_enumeration_entry_failures_close_snapshot_and_raise(self):
        from unittest.mock import Mock, patch
        from macroflow.execution.player.base import running_process_names
        for first_succeeds in (False, True):
            with self.subTest(first_succeeds=first_succeeds):
                kernel = Mock()
                kernel.CreateToolhelp32Snapshot.return_value = 123
                kernel.Process32FirstW.return_value = first_succeeds
                kernel.Process32NextW.return_value = False
                kernel.GetLastError.return_value = 5
                with patch('macroflow.execution.player.base.ctypes.windll.kernel32', kernel):
                    with self.assertRaises(OSError):
                        running_process_names()
                kernel.CloseHandle.assert_called_once_with(123)


    def test_native_enumeration_failure_is_not_absence(self):
        from unittest.mock import Mock, patch
        from macroflow.execution.player.base import running_process_names
        kernel = Mock()
        kernel.CreateToolhelp32Snapshot.return_value = -1
        kernel.GetLastError.return_value = 5
        with patch('macroflow.execution.player.base.ctypes.windll.kernel32', kernel):
            with self.assertRaises(OSError):
                running_process_names()

    def test_process_module_saves_without_image_or_timed_state(self):
        from tests.test_module_objects import TemplateRegionTests
        from tests.helpers.patches import package_patch
        form = TemplateRegionTests()._form(recognize="进程检测")
        form.process_name_var = Mock()
        form.process_name_var.get.return_value = "CustomGame.exe"
        with package_patch('dialogs', 'show_floating_notice') as notice:
            form.save()
        notice.assert_not_called()
        self.assertEqual(form.result[2]["recognize"], "process")
        self.assertEqual(form.result[2]["process_name"], "CustomGame.exe")
        self.assertEqual(form.result[2]["after_action"], "continue")
        self.assertFalse(any(key.startswith('timed_') for key in form.result[2]))

    def test_player_process_detection_routes_current_process_state_without_capture(self):
        from macroflow.execution.player import MacroPlayer
        from macroflow.core.module_schema import new_action_module, new_recognition_module
        obj = new_action_module(recognition_key='recognition', start_delay_ms=0,
                                on_success_actions=[{'type': 'delay', 'ms': 1}])
        recognition = new_recognition_module(recognize='process', process_name='Game.exe')
        for present in (False, True):
            player = MacroPlayer()
            player._run_bound_action_list = Mock()
            player._module_result_route = Mock(return_value=("row", 2))
            modules = {'module:x': obj, 'recognition': recognition}
            with patch('macroflow.execution.player.image.load_module_objects', return_value=modules), \
                    patch('macroflow.execution.player.image.is_process_running', return_value=present) as probe, \
                    patch('macroflow.execution.player.image.find_template') as capture:
                self.assertEqual(player._execute_image({"module_ref": True, "module_key": "module:x"}, None), ("row", 2))
            probe.assert_called_once_with("Game.exe")
            capture.assert_not_called()
            self.assertIs(player._module_result_route.call_args.kwargs['succeeded'], present)
            self.assertEqual(player._run_bound_action_list.call_args.args[0],
                             obj['on_success_actions'] if present else [])

    def test_process_normalization_removes_image_without_enabling_timed_state(self):
        from macroflow.core.storage import _normalize_object
        obj = _normalize_object({"recognize": "process", "process_name": " Game.exe ",
                                 "template": "old.png", "region": [1, 2, 3, 4]})
        self.assertEqual(obj['process_name'], 'Game.exe')
        self.assertEqual(obj['template'], '')
        self.assertEqual(obj['region'], [])
        self.assertFalse(any(key.startswith('timed_') for key in obj))

    def test_process_switch_hides_wait_controls_and_limits_success_actions(self):
        from types import SimpleNamespace
        from tests.test_module_objects import TemplateRegionTests
        from macroflow.ui.dialogs.module_objects import TemplateRegionFormDialog
        for category in ("切换模块", "工作流全局模块", "脚本全局模块"):
            form = TemplateRegionTests()._form(recognize="进程检测")
            form.category_var.get.return_value = category
            current = ["二次识别后点击"]
            form.after_action_var = SimpleNamespace(get=lambda: current[0], set=lambda value: current.__setitem__(0, value))
            for name in (
                "row_name", "row_image", "row_region", "detect_section_heading", "row_recognize",
                "row_expected_text", "row_match_mode", "row_threshold", "row_wait_text_absent",
                "row_interval", "row_cooldown", "row_recheck_confirm", "row_blocking",
                "action_section_heading", "row_after", "row_hold", "row_button", "row_click_count",
                "row_ocr_offset", "row_click_point", "row_second_template", "row_second_timeout",
                "row_second_click_target", "row_second_click_region", "segment_section_heading",
                "row_run_code_after_action", "segment_frame", "timeout_section_heading",
                "row_run_code_on_timeout", "row_not_found_timeout", "timeout_segment_frame",
            ):
                setattr(form, name, Mock())
            form.after_action_combo = Mock()
            form._set_row = Mock()
            form._resize_for_content = Mock()
            form.run_code_on_timeout_var.get.return_value = True
            TemplateRegionFormDialog._toggle_sections(form)
            visible = {call.args[0]: call.args[1] for call in form._set_row.call_args_list}
            self.assertEqual(form.after_action_combo.configure.call_args.kwargs['values'], ("点击自定义位置", "成功后继续"))
            self.assertEqual(current[0], "成功后继续")
            self.assertFalse(visible[form.row_wait_text_absent])
            self.assertFalse(visible[form.row_blocking])
            self.assertFalse(visible[form.row_second_template])
            self.assertTrue(visible[form.row_close_process])
            self.assertEqual(visible[form.row_run_code_on_timeout], category != "切换模块")
            self.assertEqual(visible[form.row_not_found_timeout], category != "切换模块")

    def test_single_probe_process_save_clears_unsupported_detection_behavior(self):
        from tests.test_module_objects import TemplateRegionTests
        from tests.helpers.patches import package_patch
        for category in ("切换模块", "工作流全局模块"):
            form = TemplateRegionTests()._form(recognize="进程检测")
            form.category_var.get.return_value = category
            form.process_name_var.get.return_value = "Game.exe"
            form.recheck_enabled_var.get.return_value = True
            form.hold_enabled_var.get.return_value = True
            form.run_code_on_timeout_var.get.return_value = True
            form.timeout_segment = [{"type": "delay", "ms": 1}]
            with package_patch('dialogs', 'show_floating_notice') as notice:
                form.save()
            notice.assert_not_called()
            obj = form.result[2]
            self.assertFalse(obj['recheck_enabled'])
            self.assertFalse(obj['wait_text_absent'])
            self.assertFalse(obj['blocking'])
            self.assertEqual(obj['second_match_template'], '')
            self.assertEqual(obj['run_code_on_timeout'], category != "切换模块")
            self.assertEqual(obj['hold_enabled'], category != "切换模块")
            if category == "切换模块":
                self.assertEqual(obj['not_found_timeout_ms'], 0)
                self.assertEqual(obj['on_timeout_actions'], [])

    def test_normalization_clears_unusable_single_probe_process_settings(self):
        from macroflow.core.storage import _normalize_object
        for category in ("switch", "workflow_global"):
            obj = _normalize_object({"recognize": "process", "process_name": "Game.exe", "category": category,
                                     "hold_enabled": True, "recheck_enabled": True, "run_code_on_timeout": True,
                                     "on_timeout_actions": [{"type": "delay", "ms": 1}],
                                     "second_match_template": "old.png"})
            self.assertFalse(obj['recheck_enabled'])
            self.assertEqual(obj['second_match_template'], '')
            self.assertEqual(obj['run_code_on_timeout'], category == 'workflow_global')
            self.assertEqual(obj['hold_enabled'], category == 'workflow_global')
            if category == 'switch':
                self.assertEqual(obj['on_timeout_actions'], [])
                self.assertEqual(obj['not_found_timeout_ms'], 0)
