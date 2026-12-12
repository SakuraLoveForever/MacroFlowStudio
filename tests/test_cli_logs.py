"""Exercise terminal log inspection and redacted playback output."""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from datetime import datetime
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from macroflow.core import storage
from macroflow.services.log_store import SessionLogStore


class CliLogTests(unittest.TestCase):
    def setUp(self):
        from macroflow.cli_logs import add_log_commands

        work = Path('.tmp/cli-logs-tests')
        work.mkdir(parents=True, exist_ok=True)
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory(dir=work))).resolve()
        self.enterContext(patch.object(storage, 'BASE_DIR', self.directory))
        self.root = self.directory / 'logs'
        self.parser = argparse.ArgumentParser()
        add_log_commands(self.parser.add_subparsers(required=True))

    def run_logs(self, *args):
        parsed = self.parser.parse_args(['logs', *args])
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(parsed.handler(parsed), 0)
        return output.getvalue()

    def session(self, date):
        return SessionLogStore(self.root, now=date)

    def test_list_groups_exact_session_names_in_newest_first_order(self):
        old = self.session(datetime(2026, 10, 26, 9, 8, 7, 123000))
        old.event('old event')
        old.global_event('workflow', 'old global')
        new = self.session(datetime(2026, 10, 27, 1, 2, 3, 444000))
        new.trace('new trace')
        (new.directory / 'MacroFlow_recovery_02-02-03-444_1.log').write_text('ignored', encoding='utf-8')
        (new.directory / 'MacroFlow_25-00-00-001_4.log').write_text('ignored', encoding='utf-8')
        self.assertEqual(json.loads(self.run_logs('list')), [
            {'id': f'2026-10-27_{new.trace_path.stem.removeprefix("MacroFlow_trace_")}', 'streams': ['trace']},
            {'id': f'2026-10-26_{old.event_path.stem.removeprefix("MacroFlow_")}', 'streams': ['event', 'global']},
        ])

    def test_tail_reads_requested_session_or_latest_with_stream(self):
        old = self.session(datetime(2026, 10, 26))
        old.event('old first')
        old.event('old second')
        newer = self.session(datetime(2026, 10, 27))
        newer.event('new event')
        latest = self.session(datetime(2026, 10, 28))
        latest.trace('new trace')
        self.assertIn('new event', self.run_logs('tail', '--lines', '1'))
        self.assertIn('new trace', self.run_logs('tail', '--stream', 'trace', '--lines', '1'))
        selected = f'2026-10-26_{old.event_path.stem.removeprefix("MacroFlow_")}'
        lines = self.run_logs('tail', '--session', selected, '--lines', '1')
        self.assertIn('old second', lines)
        self.assertNotIn('old first', lines)
        with self.assertRaisesRegex(ValueError, '日志'):
            self.run_logs('tail', '--session', selected, '--stream', 'global')

    def test_missing_root_and_invalid_session_do_not_read_other_paths(self):
        self.assertEqual(json.loads(self.run_logs('list')), [])
        self.assertFalse(self.root.exists())
        with self.assertRaisesRegex(ValueError, '会话'):
            self.run_logs('tail', '--session', '../outside.log')

    def test_ignores_linked_folders_and_files(self):
        outside = self.directory / 'outside'
        outside.mkdir()
        name = 'MacroFlow_09-08-07-123_500.log'
        (outside / name).write_text('outside', encoding='utf-8')
        self.root.mkdir()
        day = self.root / '2026-10-26'
        day.mkdir()
        try:
            (self.root / '2026-10-27').symlink_to(outside, target_is_directory=True)
            (day / name).symlink_to(outside / name)
        except OSError as error:
            self.skipTest(f'Windows symlink permission unavailable: {error}')
        self.assertEqual(json.loads(self.run_logs('list')), [])
        with self.assertRaisesRegex(ValueError, '日志'):
            self.run_logs('tail', '--session', '2026-10-26_09-08-07-123_500')

    def test_saved_playback_uses_three_streams_and_flushes(self):
        from macroflow.cli_logs import CliSessionLog

        with CliSessionLog(enabled=True) as log:
            log.handle({'kind': 'started', 'text': 'Example'})
            log.handle({'kind': 'log', 'text': 'matched', 'key': 'script:some-id'})
            log.handle({'kind': 'action_trace', 'index': 2, 'total': 4, 'waited_ms': 4.5, 'elapsed_ms': 3,
                        'action': {'type': 'text', 'text': 'secret-argument'}})
            log.handle({'kind': 'trace', 'text': 'secret-argument'})
            log.event('repeated')
            log.event('repeated')
        sessions = json.loads(self.run_logs('list'))
        self.assertEqual(sessions[0]['streams'], ['event', 'trace', 'global'])
        self.assertIn('[开始] Example', self.run_logs('tail'))
        self.assertIn('重复 1 次', self.run_logs('tail'))
        self.assertIn('[script]', self.run_logs('tail', '--stream', 'global'))
        trace = self.run_logs('tail', '--stream', 'trace')
        self.assertIn('行 3/4 · text · 等待 4.5ms · 执行 3ms', trace)
        self.assertNotIn('secret-argument', trace)

    def test_disabled_playback_creates_no_log_directory(self):
        from macroflow.cli_logs import CliSessionLog

        with CliSessionLog(enabled=False) as log:
            log.event('event')
            log.handle({'kind': 'finished', 'ok': True})
        self.assertFalse(self.root.exists())

    def test_two_playbacks_in_one_process_get_distinct_ids(self):
        from macroflow.cli_logs import CliSessionLog

        with (patch('macroflow.cli_logs._last_stamp', None),
              patch('macroflow.cli_logs.datetime') as clock):
            clock.now.return_value = datetime(2026, 10, 26, 10, 10, 10, 199000)
            with CliSessionLog(enabled=True) as first, CliSessionLog(enabled=True) as second:
                first.event('first')
                second.event('second')
        sessions = json.loads(self.run_logs('list'))
        self.assertEqual(len(sessions), 2)
        self.assertIn('_10-10-10-200_', sessions[0]['id'])
        self.assertIn('second', self.run_logs('tail', '--session', sessions[0]['id']))
        self.assertIn('first', self.run_logs('tail', '--session', sessions[1]['id']))

    def test_writer_does_not_append_through_a_stream_symlink(self):
        from macroflow.cli_logs import CliSessionLog

        outside = self.directory / 'unrelated.log'
        outside.write_text('outside', encoding='utf-8')
        with CliSessionLog(enabled=True) as log:
            target = log._store.event_path
            target.parent.mkdir(parents=True)
            try:
                target.symlink_to(outside)
            except OSError as error:
                self.skipTest(f'Windows symlink permission unavailable: {error}')
            log.event('separate')
        self.assertEqual(outside.read_text(encoding='utf-8'), 'outside')
