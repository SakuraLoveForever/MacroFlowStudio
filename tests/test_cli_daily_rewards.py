"""Verify ordered daily reward receipt replay without a lobby runtime."""

import builtins
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import resolve_name
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from macroflow import cli
from macroflow.core import storage


EPOCH = 1_763_078_400
ACTIVITY = 51


def receipt(step, values):
    return {'step': step, 'values': values}


def sign_records():
    return [
        receipt('server_time', [EPOCH * 1000, 0]),
        receipt('sign_status', [1, {'signInInfo': 0, 'reSignInInfo': 0}]),
        receipt('claim_receipt', [1, ['PRIVATE-PAYLOAD'], []]),
    ]


def artifact_records():
    row = {
        'id': ACTIVITY,
        'name': '神器碎片免费领',
        'pay': None,
        'logicTimeRange': {'type': 'continuous', 'startTime': EPOCH - 1, 'endTime': EPOCH + 1},
        'logicConditions': [{'type': 'constant', 'dataType': 7, 'subDataType': ACTIVITY,
                             'operator': '<', 'compareValue': 1, 'timeRange': {'type': 'today'}}],
        'actions': [{'type': 'sendPack'}],
    }
    return [
        receipt('server_time', [EPOCH * 1000, 0]),
        receipt('candidate_ids', [ACTIVITY]),
        receipt('activity_list', [[ACTIVITY], [row]]),
        receipt('eligibility', [[1], [ACTIVITY]]),
        receipt('claim_receipt', [ACTIVITY, 1, 0, {'private': 'PRIVATE-PAYLOAD'}]),
    ]


class DailyRewardCliTests(unittest.TestCase):
    def setUp(self):
        work = Path('.tmp/daily-reward-replay/tests')
        work.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=work))).resolve()
        self.path = self.root / 'receipts.json'

    def replay(self, reward, records, *options):
        self.path.write_text(json.dumps(records, ensure_ascii=False), encoding='utf-8')
        original_import = builtins.__import__

        def import_without_runtime(name, globals=None, locals=None, fromlist=(), level=0):
            target = resolve_name('.' * level + name, globals['__package__']) if level else name
            if target.startswith(('macroflow.ui', 'macroflow.services.playback', 'macroflow.execution.player',
                                  'macroflow.execution.lobby_rewards', 'macroflow.execution.adventure_bridge')):
                self.fail(f'local replay imported {target}')
            return original_import(name, globals, locals, fromlist, level)

        output, trace = io.StringIO(), io.StringIO()
        with (redirect_stdout(output), redirect_stderr(trace), patch.object(storage, 'BASE_DIR', self.root),
              patch.object(builtins, '__import__', import_without_runtime),
              patch('socket.create_connection', side_effect=AssertionError('network connection requested')),
              patch('multiprocessing.get_context', side_effect=AssertionError('child process requested'))):
            status = cli.main(['workflow', 'replay-daily-reward', reward, str(self.path), *options])
        self.assertNotIn('PRIVATE-PAYLOAD', trace.getvalue())
        return status, output.getvalue(), [json.loads(line) for line in trace.getvalue().splitlines()]

    def assert_failure(self, reward, records, step, expected_source):
        status, output, trace = self.replay(reward, records)
        self.assertEqual((status, output), (1, ''))
        error = trace[-1]
        self.assertEqual(error['step'], step)
        self.assertFalse(error['ok'])
        self.assertTrue(error['error_type'])
        self.assertTrue(error['function'])
        source = Path(error['file']).read_text(encoding='utf-8').splitlines()[error['line'] - 1]
        self.assertIn(expected_source, source)
        return error

    def test_sign_in_success_and_saved_trace(self):
        status, output, trace = self.replay('sign-in', sign_records(), '--save-logs')
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output), {'claimed': 1, 'clean': True, 'note': '今日签到成功'})
        self.assertEqual([row['step'] for row in trace], [
            'input', 'server_time', 'sign_status', 'claim_receipt', 'verify',
        ])
        self.assertTrue(all(row['ok'] and row['elapsed_ms'] >= 0 for row in trace))
        saved = self.root / 'logs' / 'daily-reward' / (trace[0]['run_id'] + '.jsonl')
        self.assertEqual([json.loads(line) for line in saved.read_text(encoding='utf-8').splitlines()], trace)

    def test_signed_in_already_skips_the_claim(self):
        records = sign_records()[:2]
        records[1]['values'][1]['reSignInInfo'] = (1 << 31) - 1
        status, output, trace = self.replay('sign-in', records)
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output), {'claimed': 0, 'clean': True, 'note': '今日已签到'})
        self.assertEqual(trace[-1]['step'], 'sign_status')

    def test_sign_in_denial_and_malformed_claim_point_to_distinct_steps(self):
        records = sign_records()
        records[-1]['values'][0] = -2
        self.assert_failure('sign-in', records, 'verify', '服务器拒绝签到')
        records[-1]['values'] = [1, None, []]
        self.assert_failure('sign-in', records, 'claim_receipt', '每日签到奖励明细格式无效')

    def test_artifact_success_ineligible_and_empty(self):
        records = artifact_records()
        status, output, trace = self.replay('artifact-essence', records)
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output), {'claimed': 1, 'clean': True, 'note': '今日神器精华领取成功'})
        self.assertEqual([row['step'] for row in trace], [
            'input', 'server_time', 'candidate_ids', 'activity_list', 'eligibility', 'claim_receipt', 'verify',
        ])
        records[3]['values'][0] = [-2]
        status, output, trace = self.replay('artifact-essence', records[:-1])
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output)['claimed'], 0)
        self.assertEqual(trace[-1]['step'], 'eligibility')
        records[1]['values'] = []
        status, output, trace = self.replay('artifact-essence', records[:2])
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output)['note'], '当前没有可领取的神器精华活动')
        self.assertEqual(trace[-1]['step'], 'candidate_ids')

    def test_artifact_mismatched_identity_is_not_accepted(self):
        for index, step, other in (
            (2, 'activity_list', [[ACTIVITY + 1], []]),
            (3, 'eligibility', [[1], [ACTIVITY + 1]]),
            (4, 'claim_receipt', [ACTIVITY + 1, 1, 0, {}]),
        ):
            with self.subTest(step=step):
                records = artifact_records()
                records[index]['values'] = other
                self.assert_failure('artifact-essence', records, step, '不匹配')

    def test_artifact_considers_only_rows_from_the_requested_batch(self):
        records = artifact_records()
        earlier = list(range(1000, 1128))
        records[1]['values'] = earlier + [ACTIVITY]
        records.insert(2, receipt('activity_list', [earlier, records[2]['values'][1]]))
        status, output, trace = self.replay('artifact-essence', records)
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output)['claimed'], 1)
        self.assertEqual([row['step'] for row in trace].count('activity_list'), 2)

    def test_replay_rejects_malformed_missing_and_extra_records(self):
        self.assert_failure('sign-in', {}, 'input', 'JSON 数组')
        records = sign_records()
        self.assert_failure('sign-in', records[:-1], 'claim_receipt', '缺少')
        self.assert_failure('sign-in', records + records[-1:], 'input', '未使用')
        self.assert_failure('sign-in', records[:1] + records[2:], 'sign_status', '不符')
        records[0]['values'] = {'invalid': 'PRIVATE-PAYLOAD'}
        self.assert_failure('sign-in', records, 'server_time', '服务器时间回执格式无效')

    def test_mail_uses_same_replay_result_and_offset_trace(self):
        records = [{
            'step': 'list_before', 'offset': 0,
            'values': [[{'mailPackId': 101, 'receivePackFlag': 1}], 1, 0],
        }]
        status, output, trace = self.replay('mail-attachments', records)
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output), {'claimed': 0, 'clean': True, 'note': '没有可领取的邮件附件'})
        self.assertEqual((trace[-1]['step'], trace[-1]['offset']), ('list_before', 0))


if __name__ == '__main__':
    unittest.main()
