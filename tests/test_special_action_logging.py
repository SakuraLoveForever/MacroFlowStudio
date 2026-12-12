"""Special-action provenance and presentation without a visible application."""
import unittest
from unittest.mock import patch

from macroflow.core.models import Workflow
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import run_workflow


class SpecialActionLoggingTests(unittest.TestCase):
    def test_failure_code_preserves_outer_recognition_for_region_click(self):
        from unittest.mock import Mock
        player = MacroPlayer()
        context = {'recognition': {'region': [0, 0, 50, 50]}, 'match': None}
        player._bound_match_context = context
        player._click_module_point = Mock()
        player._run_failure_segment({'failure_segment_enabled': True,
                                     'failure_actions': [{'type': 'match_click', 'target': 'region'}]},
                                    None, None, 0, {'name': '外层模块'})
        self.assertEqual(player._click_module_point.call_args.args[:2], (25, 25))
        self.assertIs(player._bound_match_context, context)
        self.assertIsNone(player._special_action_context)

    def test_guard_restart_via_special_module_preserves_original_trigger(self):
        requests = []
        player = MacroPlayer(on_restart_workflow_request=lambda action: requests.append(action) or True)
        player.guard_settle_ms = 0
        special = {'module_kind': 'action', 'category': 'special', 'name': '重新执行工作流',
                   'on_success_actions': [{'type': 'restart_workflow'}]}
        with patch('macroflow.execution.player.image.load_module_objects', return_value={'special': special}), \
                self.assertRaises(PlaybackStopped):
            player.handle_guard_hit({'kind': 'timeout', 'log_subject': '全局模块 正在加载资源',
                                     'actions': [{'type': 'image_match', 'module_key': 'special',
                                                  'module_ref': True}]})
        self.assertIn('正在加载资源', requests[0]['trigger_module'])
        self.assertIn('全局检测超时', requests[0]['trigger_reason'])
        self.assertIsNone(player._bound_match_context)
        self.assertIsNone(player._special_action_context)

    def test_context_restart_event_keeps_module_and_reason(self):
        from tests.test_qt_restart_action import make_context
        ctx = make_context()
        ctx._restart_workflow_from_action({'type': 'restart_workflow',
                                           'trigger_module': '测试超时模块',
                                           'trigger_reason': '全局检测超时，执行超时处理段'})
        self.assertIn('触发模块：测试超时模块', ctx.logs[-1])
        self.assertIn('原因：全局检测超时', ctx.logs[-1])

    def test_other_special_action_logs_are_marked(self):
        from macroflow.execution.player import EndCurrentScriptRequest
        logs = []
        player = MacroPlayer()
        player._log_event = logs.append
        with self.assertRaises(EndCurrentScriptRequest):
            player._execute_action({'type': 'end_current_script'}, None)
        self.assertIn('特殊模块：', logs[0])
        self.assertIn('直接执行特殊动作', logs[0])

    def test_log_table_highlights_special_actions_without_changing_text(self):
        from tests.test_qt_logs_clear import FIXTURE, run_offscreen
        result = run_offscreen(FIXTURE + '''
from PySide6.QtCore import Qt
from macroflow.ui.qt.theme import PALETTE
text = '特殊模块：重新执行工作流；触发模块：正在加载资源'
page._on_event('普通日志')
page._on_event(text)
model = page.table.model()
before, special = (model.index(model.rowCount() - offset, 2) for offset in (2, 1))
assert special.data() == text
assert before.data(Qt.ForegroundRole) is None
assert special.data(Qt.ForegroundRole).name() == PALETTE.special.lower()
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_direct_restart_is_explained_when_no_module_triggered_it(self):
        from macroflow.core.special_actions import special_action_log
        line = special_action_log('重新执行工作流', {})
        self.assertIn('触发模块：脚本直接执行', line)
        self.assertIn('原因：直接执行特殊动作', line)

    def test_success_branch_reports_its_module_and_does_not_leak_context(self):
        requests = []
        player = MacroPlayer(on_restart_workflow_request=lambda action: requests.append(action) or True)
        with self.assertRaises(PlaybackStopped):
            player._run_bound_action_list([{'type': 'restart_workflow'}], None, None, 0,
                                         module={'name': '测试成功模块'},
                                         reason='模块识别命中，执行成功处理段')
        self.assertEqual(requests[0]['trigger_module'], '测试成功模块')
        self.assertIn('识别命中', requests[0]['trigger_reason'])
        self.assertIsNone(player._bound_match_context)

    def test_guard_restart_carries_source_and_reason_without_mutating_saved_action(self):
        for kind, reason in [('success', '全局识别命中'), ('timeout', '全局检测超时')]:
            requests = []
            player = MacroPlayer(on_restart_workflow_request=lambda action: requests.append(action) or True)
            player.guard_settle_ms = 0
            action = {'type': 'restart_workflow'}
            with self.assertRaises(PlaybackStopped):
                player.handle_guard_hit({'kind': kind, 'log_subject': '全局模块 正在加载资源',
                                         'actions': [action]})
            self.assertIn('正在加载资源', requests[0]['trigger_module'])
            self.assertIn(reason, requests[0]['trigger_reason'])
            self.assertEqual(action, {'type': 'restart_workflow'})
            self.assertIsNone(getattr(player, '_bound_match_context', None))

    def test_action_module_failure_restart_is_not_reported_as_success(self):
        requests = []
        player = MacroPlayer(on_restart_workflow_request=lambda action: requests.append(action) or True)
        obj = {'module_kind': 'action', 'name': '结算跳过', 'recognition_key': 'r',
               'on_timeout_actions': [{'type': 'restart_workflow'}]}
        player._probe_bound_recognition = lambda *_: {'matched': False}
        recognition = {'module_kind': 'recognition', 'recognize': 'image'}
        with patch('macroflow.execution.player.image.load_module_objects', return_value={'a': obj, 'r': recognition}), \
                self.assertRaises(PlaybackStopped):
            player._execute_image({'module_ref': True, 'module_key': 'a'}, None)
        self.assertEqual(requests[0]['trigger_module'], '结算跳过')
        self.assertIn('未命中', requests[0]['trigger_reason'])

    def test_workflow_restart_event_retains_request_provenance(self):
        events = []
        playback = PlaybackService(on_event=events.append)
        calls = []
        def play(service, *_args):
            calls.append(True)
            if len(calls) == 1:
                service._restart_impl({'type': 'restart_workflow', 'trigger_module': '正在加载资源',
                                       'trigger_reason': '全局识别命中，执行成功处理段'})
            return True
        with patch('macroflow.services.workflow._run_module_step', side_effect=play):
            run_workflow(playback, Workflow(steps=[{'kind': 'module', 'repeats': 1}]),
                         include_global_modules=False)
        line = next(event['text'] for event in events
                    if event.get('kind') == 'log' and '重新执行工作流' in event.get('text', ''))
        self.assertIn('特殊模块', line)
        self.assertIn('触发模块：正在加载资源', line)
        self.assertIn('原因：全局识别命中', line)
        self.assertIn('第 1 行', line)

if __name__ == '__main__':
    unittest.main()
