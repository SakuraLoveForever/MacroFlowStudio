"""守卫处理段里的固定特殊动作：不能静默假装执行过。"""
from __future__ import annotations

import unittest
from unittest.mock import Mock

from macroflow.execution.player import MacroPlayer, PlaybackStopped


class RestartInsideGuardHandlerTests(unittest.TestCase):
    def test_restart_workflow_inside_a_guard_handler_executes_without_a_skip_log(self):
        restart = Mock(return_value=True)
        player = MacroPlayer(on_restart_workflow_request=restart)
        player.guard_settle_ms = 0
        logs = []
        player._log_event = lambda text: logs.append(text)
        action = {"type": "restart_workflow", "restart_workflow_target_row": 1}
        hit = {
            "kind": "success",
            "log_subject": "测试模块",
            "actions": [action],
        }
        with self.assertRaises(PlaybackStopped):
            player.handle_guard_hit(hit)
        restart.assert_called_once()
        request = restart.call_args.args[0]
        self.assertEqual(request['type'], action['type'])
        self.assertEqual(request['restart_workflow_target_row'], 1)
        self.assertEqual(request['trigger_module'], '测试模块')
        self.assertIn('全局识别命中', request['trigger_reason'])
        self.assertFalse(any('已跳过' in line for line in logs), logs)

    def test_other_guard_actions_stay_quiet(self):
        player = MacroPlayer()
        logs = []
        player._log_event = lambda text: logs.append(text)
        player._execute_action = lambda *args, **kwargs: None
        hit = {"kind": "success", "log_subject": "测试模块", "actions": [{"type": "delay", "ms": 1}]}
        player.handle_guard_hit(hit)
        self.assertFalse(any('重新执行工作流' in line for line in logs), logs)


if __name__ == '__main__':
    unittest.main()
