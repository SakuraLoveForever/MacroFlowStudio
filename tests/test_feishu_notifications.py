import io
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow import cli
from macroflow.core.models import Workflow
from macroflow.services.playback import PlaybackService
from macroflow.ui.qt.context import AppContext


WEBHOOK = 'https://open.feishu.cn/open-apis/bot/v2/hook/local-test-token'
FAILED = {'kind': 'finished', 'ok': False, 'workflow_id': 5,
          'label': '工作流 · 测试 <at user_id="all">', 'detail': '进房失败'}


class FeishuNotificationsTests(unittest.TestCase):
    def setUp(self):
        from macroflow.services import feishu_notifications
        self.service = feishu_notifications
        root = Path('.tmp/feishu-tests')
        root.mkdir(parents=True, exist_ok=True)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=root)))
        self.path = folder / 'feishu-bot.json'
        self.enterContext(patch.object(self.service, '_config_path', return_value=self.path))
        self.https = self.enterContext(patch.object(self.service, 'HTTPSConnection'))
        self.enterContext(patch.object(self.service, 'os', SimpleNamespace(
            environ={**self.service.os.environ, 'MACROFLOW_DISABLE_FEISHU': '0'})))
        self.connection = self.https.return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = b'{"code":0}'
        self.logs = []

    def configure(self, *, webhook=WEBHOOK, secret=''):
        self.path.write_text(json.dumps({'webhook': webhook, 'secret': secret}), encoding='utf-8-sig')

    def test_missing_config_is_silent(self):
        self.service.notify_workflow_failure(FAILED, log=self.logs.append)
        self.https.assert_not_called()
        self.assertEqual(self.logs, [])

    def test_disable_environment_prevents_access_to_config_or_transport(self):
        self.configure()
        with (patch.dict(self.service.os.environ, {'MACROFLOW_DISABLE_FEISHU': '1'}),
              patch.object(self.service, '_config_path') as config_path):
            self.service.notify_workflow_failure(FAILED, log=self.logs.append)
        config_path.assert_not_called()
        self.https.assert_not_called()
        self.assertEqual(self.logs, [])

    def test_manual_test_uses_same_signed_endpoint_and_only_fixed_message(self):
        self.configure(secret='sample-signing-value')
        finished = threading.Event()

        def on_result(ok, detail):
            self.logs.append((ok, detail))
            finished.set()

        with patch.object(self.service.time, 'time', return_value=1599360473):
            self.service.send_test_message(on_result)
            self.assertTrue(finished.wait(2))
        self.connection.request.assert_called_once()
        args, kwargs = self.connection.request.call_args
        self.assertEqual(args, ('POST', '/open-apis/bot/v2/hook/local-test-token'))
        self.assertEqual(json.loads(kwargs['body']), {
            'msg_type': 'text', 'content': {'text': 'MacroFlow 飞书机器人测试消息'},
            'timestamp': '1599360473', 'sign': 'CZ6gZwR0p6eMP7MFzP5SruC02n0b0y0O+UBhyrZUUbE=',
        })
        self.assertEqual(self.logs, [(True, '飞书测试消息已发送。')])

    def test_manual_test_explains_missing_invalid_and_rejected_configuration_safely(self):
        def send_and_wait():
            finished = threading.Event()

            def on_result(ok, detail):
                self.logs.append((ok, detail))
                finished.set()

            self.service.send_test_message(on_result)
            self.assertTrue(finished.wait(2))
            ok, detail = self.logs[-1]
            self.assertFalse(ok)
            self.assertNotIn(WEBHOOK, detail)
            self.assertNotIn('sample-signing-value', detail)
            return detail

        self.assertIn('feishu-bot.json', send_and_wait())
        self.path.write_text('{', encoding='utf-8')
        self.assertIn('无法读取', send_and_wait())
        self.configure(webhook=WEBHOOK + '?unexpected=1')
        self.assertIn('Webhook', send_and_wait())
        self.https.assert_not_called()
        self.configure(secret='sample-signing-value')
        self.response.read.return_value = b'{"code":19024,"msg":"sample-signing-value"}'
        self.assertIn('19024', send_and_wait())
        self.connection.getresponse.side_effect = TimeoutError(WEBHOOK)
        self.assertIn('未收到有效', send_and_wait())
        self.assertEqual(self.connection.request.call_count, 2)

    def test_signed_message_is_bounded_and_redacted(self):
        secret = 'sample-signing-value'
        self.configure(secret=secret)
        with patch.object(self.service.time, 'time', return_value=1599360473):
            self.service.notify_workflow_failure({
                **FAILED, 'detail': f'进房失败 {WEBHOOK} {secret} https://example.invalid/?token=private ' + '长' * 5000,
            }, log=self.logs.append)
        self.assertEqual(self.https.call_args.args, ('open.feishu.cn',))
        args, kwargs = self.connection.request.call_args
        self.assertEqual(args, ('POST', '/open-apis/bot/v2/hook/local-test-token'))
        payload = json.loads(kwargs['body'])
        self.assertEqual(payload['msg_type'], 'text')
        self.assertEqual(payload['timestamp'], '1599360473')
        self.assertEqual(payload['sign'], 'CZ6gZwR0p6eMP7MFzP5SruC02n0b0y0O+UBhyrZUUbE=')
        message = payload['content']['text']
        self.assertIn('MacroFlow', message)
        self.assertIn('测试', message)
        self.assertIn('进房失败', message)
        self.assertIn('失败时间', message)
        self.assertLess(len(message), 3000)
        for private in ('<at', secret, WEBHOOK, 'token=private'):
            self.assertNotIn(private, message)
        self.assertTrue(self.logs and '已发送' in self.logs[0])

    def test_no_post_for_invalid_endpoint(self):
        for url in (WEBHOOK + '?secret=x', WEBHOOK + '/more', WEBHOOK.replace('https:', 'http:'),
                    WEBHOOK.replace('open.feishu.cn', 'open.feishu.cn.evil.invalid'),
                    WEBHOOK.replace('open.feishu.cn', 'private@open.feishu.cn')):
            with self.subTest(url=url):
                self.configure(webhook=url)
                self.service.notify_workflow_failure(FAILED, log=self.logs.append)
                self.https.assert_not_called()
                self.assertNotIn(url, self.logs[-1])

    def test_invalid_secret_config_logs_safely_without_posting(self):
        self.configure(secret='\ud800')
        self.service.notify_workflow_failure(FAILED, log=self.logs.append)
        self.https.assert_not_called()
        self.assertEqual(self.logs, ['飞书通知发送失败，机器人签名配置编码无效。'])

    def test_embedded_traceback_is_omitted(self):
        self.configure()
        self.service.notify_workflow_failure({
            **FAILED, 'detail': '进房失败\nTraceback (most recent call last):\n File "C:\\private.py"',
        }, log=self.logs.append)
        message = json.loads(self.connection.request.call_args.kwargs['body'])['content']['text']
        self.assertIn('进房失败', message)
        self.assertNotIn('private.py', message)

    def test_protocol_rejection_http_failure_and_timeout_do_not_retry(self):
        self.configure(secret='sample-signing-value')
        for status, body, error in (
            (200, b'{"code":19024,"msg":"sample-signing-value"}', None),
            (302, b'{"code":0}', None),
            (200, b'{"code":false}', None),
            (200, b'invalid JSON', None),
            (200, b'{"code":0}' + b' ' * 100000, None),
            (200, b'', TimeoutError(WEBHOOK)),
        ):
            with self.subTest(status=status, body=body[:20], error=type(error).__name__):
                self.connection.reset_mock()
                self.response.status = status
                self.response.read.return_value = body
                self.connection.getresponse.side_effect = error
                self.service.notify_workflow_failure(FAILED, log=self.logs.append)
                self.connection.request.assert_called_once()
                self.assertIn('发送失败', self.logs[-1])
                self.assertNotIn(WEBHOOK, self.logs[-1])
                self.assertNotIn('sample-signing-value', self.logs[-1])

    def test_desktop_returns_before_network_response(self):
        self.configure()
        request_in_progress = threading.Event()
        respond = threading.Event()
        logged = threading.Event()

        def wait_for_response():
            request_in_progress.set()
            respond.wait(2)
            return self.response

        self.connection.getresponse.side_effect = wait_for_response
        try:
            self.service.notify_workflow_failure(FAILED, log=lambda _text: logged.set(), background=True)
            self.assertTrue(request_in_progress.wait(1))
            self.assertFalse(logged.is_set())
        finally:
            respond.set()
        self.assertTrue(logged.wait(1))

    def test_failed_workflow_notifies_from_cli_before_exit(self):
        self.configure()
        path = self.path.with_name('workflow.json').resolve()
        path.write_text(json.dumps({'name': '命令行测试'}), encoding='utf-8')

        def delayed_response():
            threading.Event().wait(0.2)
            return self.response

        self.connection.getresponse.side_effect = delayed_response
        with (patch('macroflow.core.storage.BASE_DIR', path.parent),
              patch('macroflow.core.storage.load_app_settings', return_value={'execution_mini_enabled': False}),
              patch('macroflow.services.workflow.run_workflow', side_effect=RuntimeError('进房失败')),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False),
              patch('sys.stdout', new_callable=io.StringIO) as output):
            result = cli.main(['workflow', 'run', str(path), '--no-globals', '--timeout', '0.1',
                               '--notify-feishu'])
        self.assertEqual(result, 1)
        self.connection.request.assert_called_once()
        self.assertIn('飞书', output.getvalue())

    def test_cli_success_with_retries_is_silent_even_with_opt_in(self):
        self.configure(secret='sample-signing-value')
        path = self.path.with_name('workflow.json').resolve()
        path.write_text(json.dumps({'name': '命令行重跑', 'steps': [{'kind': 'module'}]}), encoding='utf-8')
        attempts = []

        def run_module(*_args):
            attempts.append(1)
            if len(attempts) <= 2:
                raise OSError('大厅暂不可用 sample-signing-value')
            return True

        with (patch('macroflow.core.storage.BASE_DIR', path.parent),
              patch('macroflow.core.storage.load_app_settings', return_value={'execution_mini_enabled': False}),
              patch('macroflow.services.workflow._run_module_step', side_effect=run_module),
              patch('macroflow.execution.player.MacroPlayer._execute_close_app'),
              patch('macroflow.services.workflow.close_targets', return_value=False),
              patch('macroflow.services.workflow._WORKFLOW_REPLAY_INTERVAL', 0),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False),
              patch('sys.stdout', new_callable=io.StringIO)):
            result = cli.main(['workflow', 'run', str(path), '--no-globals', '--notify-feishu'])
        self.assertEqual(result, 0)
        self.assertEqual(len(attempts), 3)
        self.https.assert_not_called()

    def test_cli_repeated_replays_and_terminal_failure_send_one_notice(self):
        self.configure(secret='sample-signing-value')
        path = self.path.with_name('workflow.json').resolve()
        path.write_text(json.dumps({'name': '命令行重跑'}), encoding='utf-8')

        def replay_then_fail(playback, *_args, **_kwargs):
            for attempt in range(3):
                playback._emit('workflow_restarted', label='命令行重跑', detail=f'重跑 {attempt + 1}')
            raise RuntimeError('最终失败 sample-signing-value')

        with (patch('macroflow.core.storage.BASE_DIR', path.parent),
              patch('macroflow.core.storage.load_app_settings', return_value={'execution_mini_enabled': False}),
              patch('macroflow.services.workflow.run_workflow', side_effect=replay_then_fail),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False),
              patch('sys.stdout', new_callable=io.StringIO) as output):
            result = cli.main(['workflow', 'run', str(path), '--no-globals', '--notify-feishu'])
        self.assertEqual(result, 1)
        self.connection.request.assert_called_once()
        message = json.loads(self.connection.request.call_args.kwargs['body'])['content']['text']
        self.assertIn('MacroFlow 工作流失败', message)
        self.assertIn('工作流 · 命令行重跑', message)
        self.assertIn('失败时间：', message)
        self.assertIn('最终失败', message)
        self.assertNotIn('sample-signing-value', message)
        self.assertIn('已发送飞书工作流失败通知', output.getvalue())

    def test_cli_default_is_silent_on_replay_and_failure(self):
        self.configure()
        path = self.path.with_name('workflow.json').resolve()
        path.write_text(json.dumps({'name': '静默测试'}), encoding='utf-8')

        def replay_then_fail(playback, *_args, **_kwargs):
            playback._emit('workflow_restarted', label='静默测试', detail='重跑')
            raise RuntimeError('最终失败')

        with (patch('macroflow.core.storage.BASE_DIR', path.parent),
              patch('macroflow.core.storage.load_app_settings', return_value={'execution_mini_enabled': False}),
              patch('macroflow.services.workflow.run_workflow', side_effect=replay_then_fail),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False),
              patch.object(self.service, 'notify_workflow_failure',
                           wraps=self.service.notify_workflow_failure) as failure,
              patch('sys.stdout', new_callable=io.StringIO) as output):
            result = cli.main(['workflow', 'run', str(path), '--no-globals'])
        self.assertEqual(result, 1)
        self.assertIn('最终失败', output.getvalue())
        failure.assert_not_called()
        self.https.assert_not_called()

    def test_non_failure_and_cancelled_workflow_events_are_ignored(self):
        self.configure()
        for event in (
            {**FAILED, 'ok': True},
            {**FAILED, 'stopped': True},
            {**FAILED, 'test_mode': True},
            {**FAILED, 'workflow_id': None},
            {**FAILED, 'kind': 'workflow_recovery', 'phase': 'recovering'},
        ):
            self.service.notify_workflow_failure(event, log=self.logs.append)
        self.https.assert_not_called()

    def test_actual_worker_marks_test_and_stop_even_on_late_failure(self):
        for test_mode, stop in ((True, False), (False, True)):
            with self.subTest(test_mode=test_mode, stop=stop):
                events = []
                playback = PlaybackService(on_event=events.append)

                def fail(*_args, **_kwargs):
                    if stop:
                        playback.stop()
                    raise RuntimeError('进房失败')

                with patch('macroflow.services.workflow.run_workflow', side_effect=fail):
                    self.assertTrue(playback.start_workflow(Workflow(name='执行'), test_mode=test_mode))
                    self.assertTrue(playback.wait(2))
                finish = next(event for event in events if event['kind'] == 'finished')
                self.assertIs(finish['test_mode'], test_mode)
                self.assertIs(finish['stopped'], stop)

    def test_terminal_failure_during_repeats_is_not_suppressed(self):
        self.configure()
        playback = PlaybackService(on_event=lambda event: self.service.notify_workflow_failure(
            event, log=self.logs.append))

        def fail(*_args, **_kwargs):
            playback._round_run, playback._round_runs = 1, 3
            raise RuntimeError('进房失败')

        with patch('macroflow.services.workflow.run_workflow', side_effect=fail):
            self.assertTrue(playback.start_workflow(Workflow(name='重复执行')))
            self.assertTrue(playback.wait(2))
        self.connection.request.assert_called_once()

    def test_desktop_recovery_handoff_is_silent_but_terminal_recovery_notifies(self):
        workflow = Workflow(name='恢复测试')
        context = SimpleNamespace(
            playback=Mock(running=False), recovery=Mock(phase='recovering'),
            _pending_workflow_restart=0, _workflow_run_options={}, _plugin_round=False, _user_stopped=False,
            _append_log=Mock(), statusChanged=Mock(), interval_plugins=Mock(), guard_service=Mock(),
            _sound=Mock(), playbackEvent=Mock(), workflow_session=SimpleNamespace(workflow=workflow),
            _restore_execution_resolution=Mock(),
        )
        with patch('macroflow.ui.qt.context.notify_workflow_failure') as notify:
            AppContext._on_playback_event(context, FAILED)
            AppContext._on_workflow_recovery_event(context, {
                'kind': 'workflow_recovery', 'workflow_id': id(workflow), 'handoff': True,
            })
            notify.assert_not_called()
            failed = {'kind': 'workflow_recovery', 'phase': 'failed',
                      'workflow_id': id(workflow), 'detail': '恢复未能启动'}
            AppContext._on_workflow_recovery_event(context, failed)
        notify.assert_called_once_with({**failed, 'label': '恢复测试'},
                                       log=context._append_log, background=True)

    def test_desktop_replay_events_remain_visible_without_sending_notifications(self):
        event = {'kind': 'workflow_restarted', 'workflow_id': 5,
                 'label': '冒险重跑', 'detail': '冒险频道连接已断开'}
        context = SimpleNamespace(_append_log=Mock(), playbackEvent=Mock())
        self.configure()
        with patch.object(self.service, '_deliver', wraps=self.service._deliver) as deliver:
            for _ in range(3):
                AppContext._on_playback_event(context, event)
            self.assertEqual(context.playbackEvent.emit.call_count, 3)
            context.playbackEvent.emit.assert_called_with(event)
            deliver.assert_not_called()
        self.https.assert_not_called()
