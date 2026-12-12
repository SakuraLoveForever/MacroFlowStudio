"""Validate mail workflow replay without a transport or desktop runtime."""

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


def mail_page(step, offset, total, *rows):
    return {'step': step, 'offset': offset, 'values': [list(rows), total, offset]}


def mail(mail_id, *, pack=101, received=0):
    return {'id': mail_id, 'mailPackId': pack, 'receivePackFlag': received}


def successful_receipts():
    return [
        mail_page('list_before', 0, 3, mail(10, pack=0), mail(11)),
        mail_page('list_before', 2, 3, mail(12)),
        {'step': 'claim_receipt', 'values': [1, ['fixture-reward-payload']]},
        mail_page('list_after', 0, 3, mail(10, pack=0), mail(11, received=1)),
        mail_page('list_after', 2, 3, mail(12, received=1)),
    ]


class MailAttachmentsCliTests(unittest.TestCase):
    def setUp(self):
        work = Path('.tmp/cli-mail-attachments/tests')
        work.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=work))).resolve()
        self.path = self.root / 'fixture.json'

    def replay(self, records, *options):
        self.path.write_text(json.dumps(records, ensure_ascii=False), encoding='utf-8')
        return self.run_replay(*options)

    def run_replay(self, *options):
        output, trace = io.StringIO(), io.StringIO()
        original_import = builtins.__import__

        def import_without_runtime(name, globals=None, locals=None, fromlist=(), level=0):
            target = resolve_name('.' * level + name, globals['__package__']) if level else name
            if target.startswith(('macroflow.ui', 'macroflow.services.playback', 'macroflow.execution.player',
                                  'macroflow.execution.lobby_rewards', 'macroflow.execution.adventure_bridge')):
                self.fail(f'local replay imported {target}')
            return original_import(name, globals, locals, fromlist, level)

        with (redirect_stdout(output), redirect_stderr(trace), patch.object(storage, 'BASE_DIR', self.root),
              patch.object(builtins, '__import__', import_without_runtime),
              patch('socket.create_connection', side_effect=AssertionError('network connection requested')),
              patch('multiprocessing.get_context', side_effect=AssertionError('child process requested'))):
            status = cli.main(['workflow', 'replay-mail-attachments', str(self.path), *options])
        self.assertNotIn('fixture-reward-payload', trace.getvalue())
        return status, output.getvalue(), [json.loads(line) for line in trace.getvalue().splitlines()]

    def test_replays_multi_page_receipts_and_reports_each_step(self):
        status, output, trace = self.replay(successful_receipts(), '--save-logs')
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output), {'claimed': 2, 'clean': True, 'note': '已领取 2 封邮件的附件'})
        business = [entry for entry in trace if entry['step'] != 'input']
        self.assertEqual([(entry['step'], entry.get('offset')) for entry in business], [
            ('list_before', 0), ('list_before', 2), ('claim_receipt', None),
            ('list_after', 0), ('list_after', 2), ('verify', None),
        ])
        run_id = trace[0]['run_id']
        self.assertTrue(all(entry['ok'] and entry['run_id'] == run_id and entry['elapsed_ms'] >= 0
                            for entry in trace))
        saved = self.root / 'logs' / 'mail-attachments' / (run_id + '.jsonl')
        self.assertEqual([json.loads(line) for line in saved.read_text(encoding='utf-8').splitlines()], trace)

    def assert_replay_error(self, records, step, *, offset=None, function=None, source_has=None):
        status, output, trace = self.replay(records)
        self.assertEqual(status, 1)
        self.assertEqual(output, '')
        error = trace[-1]
        self.assertEqual(error['step'], step)
        self.assertEqual(error.get('offset'), offset)
        self.assertFalse(error['ok'])
        self.assertTrue(error['error_type'])
        if function is not None:
            self.assertEqual(error['function'], function)
        source = Path(error['file']).read_text(encoding='utf-8').splitlines()[error['line'] - 1]
        if source_has is not None:
            self.assertIn(source_has, source)
        return error

    def test_no_pending_attachments_needs_only_the_initial_list(self):
        status, output, trace = self.replay([mail_page('list_before', 0, 1, mail(1, received=1))])
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output), {'claimed': 0, 'clean': True, 'note': '没有可领取的邮件附件'})
        self.assertEqual([entry['step'] for entry in trace if entry['step'] != 'input'], ['list_before'])

    def test_malformed_follow_up_page_points_to_parser_and_offset(self):
        records = successful_receipts()
        records[-1]['values'][0][0]['receivePackFlag'] = 'PRIVATE-FIELD'
        error = self.assert_replay_error(records, 'list_after', offset=2,
                                         function='parse_mail_page', source_has='邮件领取标记无效')
        self.assertNotIn('PRIVATE-FIELD', error['error'])

    def test_invalid_mail_entry_and_claim_receipt_point_to_their_parsers(self):
        records = successful_receipts()
        records[0]['values'][0][0] = 'PRIVATE-FIELD'
        error = self.assert_replay_error(records, 'list_before', offset=0,
                                         function='parse_mail_page', source_has='邮件条目回执格式无效')
        self.assertNotIn('PRIVATE-FIELD', error['error'])
        records = successful_receipts()
        records[2]['values'] = [None, []]
        self.assert_replay_error(records, 'claim_receipt',
                                 function='parse_claim_receipt', source_has='邮件领取回执格式无效')

    def test_unconfirmed_claim_points_to_verification(self):
        records = successful_receipts()
        records[-1]['values'][0][0]['receivePackFlag'] = 0
        self.assert_replay_error(records, 'verify', source_has='领取后仍有本次待领附件')

    def test_missing_wrong_and_extra_records(self):
        records = successful_receipts()
        self.assert_replay_error(records[:2], 'claim_receipt')
        self.assert_replay_error(records[:1] + records[2:], 'list_before', offset=2)
        self.assert_replay_error(records + [records[-1]], 'input')

    def test_bad_input_is_reported_as_a_structured_step(self):
        self.assert_replay_error({'records': []}, 'input')
        self.path.write_text('[ invalid JSON', encoding='utf-8')
        status, output, trace = self.run_replay()
        self.assertEqual((status, output), (1, ''))
        self.assertEqual(trace[-1]['step'], 'input')
        self.assertEqual(trace[-1]['error_type'], 'JSONDecodeError')


if __name__ == '__main__':
    unittest.main()
