import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.cli import _play_command, _positive_seconds, _print_playback_event
from macroflow import cli_interval
from macroflow.core import storage
from macroflow.services.interval_plugins import SETTINGS_KEY
from macroflow.services.playback import PlaybackService


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, duration):
        self.now += duration


class CliIntervalTests(unittest.TestCase):
    def setUp(self):
        base = Path('.tmp/interval-cli-tests')
        base.mkdir(parents=True, exist_ok=True)
        directory = self.enterContext(TemporaryDirectory(dir=base))
        self.root = Path(directory).resolve()
        self.settings = self.root / 'app_settings.json'
        self.modules = self.root / 'template_regions.json'
        self.lock_available = True
        self.locked = False
        self.after_unlock = None
        self.enterContext(patch.multiple(storage, BASE_DIR=self.root, SETTINGS_PATH=self.settings,
                                         TEMPLATE_REGIONS_PATH=self.modules))
        self.f12 = self.enterContext(patch('macroflow.execution.adventure_desktop.desktop_key_down',
                                           return_value=False))
        self.write(self.modules, {'lobby': {'module_kind': 'recognition', 'name': '大厅',
                                            'recognize': 'text', 'expected_text': '大厅'}})

    @contextmanager
    def execution_lock(self, path):
        self.assertEqual(path, self.root)
        self.assertFalse(self.locked)
        self.locked = self.lock_available
        try:
            yield self.locked
        finally:
            if self.after_unlock is not None:
                self.after_unlock()
            self.locked = False

    def write(self, path, value):
        path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        return path

    def job(self, **changes):
        return {'id': 'check', 'name': '定时检查', 'enabled': True, 'interval_ms': 1000,
                'condition': {'module_key': 'lobby'}, 'actions': [{'type': 'delay', 'ms': 1}],
                'recheck_ms': 1000, 'trigger_on': 'success', **changes}

    def invoke(self, *argv, play_command=_play_command):
        parser = argparse.ArgumentParser()
        cli_interval.add_interval_commands(parser.add_subparsers(required=True),
                                           self.execution_lock, _positive_seconds,
                                           play_command, _print_playback_event)
        args = parser.parse_args(['interval', *map(str, argv)])
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = args.handler(args)
        return code, output.getvalue(), errors.getvalue()

    def test_put_lists_and_removes_only_the_requested_job(self):
        preserved = {'id': 'old', 'name': '旧配置', 'interval_ms': 12}
        self.write(self.settings, {SETTINGS_KEY: [preserved], 'unrelated': [1, 2]})
        config = self.job()
        del config['id']
        put = self.write(self.root / 'job.json', config)
        code, output, _ = self.invoke('put', put)
        self.assertEqual(code, 0)
        created = json.loads(output)
        key = created['id']
        self.assertTrue(key)
        self.assertEqual(created['condition']['type'], 'ocr_match')
        self.assertTrue(created['actions'][0]['action_id'])
        self.assertEqual(json.loads(self.invoke('list')[1]), [preserved, created])
        config = {'id': key, 'name': '草稿', 'enabled': False}
        self.invoke('put', self.write(put, config))
        replaced = json.loads(self.invoke('list')[1])[1]
        self.assertEqual(replaced['name'], '草稿')
        self.assertFalse(replaced['enabled'])
        self.assertEqual(replaced['actions'], [])
        self.assertEqual(self.invoke('delete', key)[0], 0)
        self.assertEqual(json.loads(self.settings.read_text(encoding='utf-8')),
                         {SETTINGS_KEY: [preserved], 'unrelated': [1, 2]})

    def test_invalid_configs_and_busy_lock_preserve_settings(self):
        self.write(self.settings, {SETTINGS_KEY: [self.job()]})
        before = self.settings.read_bytes()
        path = self.root / 'invalid.json'
        for change in ({'condition': {'module_key': 'absent'}},
                       {'actions': [{'type': 'invalid'}]}, {'interval_ms': True},
                       {'name': ' '}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.invoke('put', self.write(path, self.job(**change)))
            self.assertEqual(self.settings.read_bytes(), before)
        self.lock_available = False
        self.assertEqual(self.invoke('put', self.write(path, self.job()))[0], 1)
        self.assertEqual(self.invoke('delete', 'check')[0], 1)
        self.assertEqual(self.invoke('run')[0], 1)
        self.assertEqual(self.settings.read_bytes(), before)

    def test_run_rejects_disabled_or_missing_jobs_and_unresolved_binding(self):
        self.write(self.settings, {SETTINGS_KEY: [self.job(enabled=False)]})
        self.assertEqual(self.invoke('run')[0], 1)
        self.assertEqual(self.invoke('run', 'check')[0], 1)
        self.assertEqual(self.invoke('run', 'missing')[0], 1)
        self.write(self.settings, {SETTINGS_KEY: [self.job()], 'bound_window': {'title': '缺失'}})
        with patch('macroflow.input.wininput.resolve_window_signature', return_value=None) as resolve:
            self.assertEqual(self.invoke('run')[0], 1)
        resolve.assert_called_once_with({'title': '缺失'})

    def test_stop_and_deadline_are_rechecked_after_recognition(self):
        self.write(self.settings, {SETTINGS_KEY: [self.job()]})
        before = self.settings.read_bytes()
        for cause, expected in (('f12', 130), ('timeout', 124)):
            clock = Clock()
            play = Mock()

            def recognize(*_args):
                self.assertTrue(self.locked)
                if cause == 'f12':
                    self.f12.return_value = True
                else:
                    clock.now = 2.0
                return True

            self.f12.return_value = False
            with (self.subTest(cause=cause), patch.object(cli_interval, 'time', clock),
                  patch('macroflow.services.interval_plugins.module_condition_matches', side_effect=recognize) as matcher):
                self.assertEqual(self.invoke('run', '--timeout', 2, play_command=play)[0], expected)
            matcher.assert_called_once()
            play.assert_not_called()
            self.assertEqual(self.settings.read_bytes(), before)

    def test_ctrl_c_during_idle_poll_keeps_job_enabled(self):
        self.write(self.settings, {SETTINGS_KEY: [self.job()]})
        before = self.settings.read_bytes()
        clock = Clock()
        with (patch.object(cli_interval, 'time', clock),
              patch.object(clock, 'sleep', side_effect=KeyboardInterrupt),
              patch('macroflow.services.interval_plugins.module_condition_matches') as matcher):
            self.assertEqual(self.invoke('run', 'check')[0], 130)
        matcher.assert_not_called()
        self.assertEqual(self.settings.read_bytes(), before)

    def test_bound_window_missing_after_recognition_prevents_playback(self):
        binding = {'title': '指定窗口'}
        self.write(self.settings, {SETTINGS_KEY: [self.job()], 'bound_window': binding})
        play = Mock()
        with (patch.object(cli_interval, 'time', Clock()),
              patch('macroflow.services.interval_plugins.module_condition_matches', return_value=True),
              patch('macroflow.input.wininput.resolve_window_signature',
                    side_effect=[SimpleNamespace(hwnd=42), None])):
            self.assertEqual(self.invoke('run', '--timeout', 2, play_command=play)[0], 1)
        play.assert_not_called()

    def test_run_rejects_duplicate_ids_before_execution(self):
        self.write(self.settings, {SETTINGS_KEY: [self.job(), self.job(name='重复 ID')]})
        play = Mock()
        with self.assertRaisesRegex(ValueError, 'ID 重复'):
            self.invoke('run', '--timeout', 2, play_command=play)
        play.assert_not_called()

    def test_f12_drains_active_delay_before_releasing_lock(self):
        self.write(self.settings, {SETTINGS_KEY: [self.job(actions=[{'type': 'delay', 'ms': 30000}])]})
        real_playback = PlaybackService()
        self.after_unlock = lambda: self.assertFalse(real_playback.running)

        def create_playback(*, on_event):
            real_playback.on_event = on_event
            return real_playback

        def stopped(_key):
            return real_playback.running

        self.f12.side_effect = stopped
        with (patch('macroflow.services.playback.PlaybackService', side_effect=create_playback),
              patch('macroflow.services.interval_plugins.module_condition_matches', return_value=True)):
            code, output, _ = self.invoke('run', 'check', '--timeout', 5)
        self.assertEqual(code, 130)
        self.assertIn('插件 · 定时检查', output)
        self.assertTrue(real_playback.player.stop_event.is_set())
