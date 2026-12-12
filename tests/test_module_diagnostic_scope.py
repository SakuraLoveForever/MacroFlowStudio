"""Diagnostic scopes retain live strict bindings without changing normal jobs."""
import copy
import json
from pathlib import Path
from threading import Thread as PythonThread, get_ident
from types import MethodType, SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from hypothesis import example, given, settings, strategies as st

from macroflow.core import modules, storage
from macroflow.core.models import MacroScript
from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.execution import workspace_instance
from macroflow.execution.player import MacroPlayer, image
from macroflow.execution.player.control import PlaybackStopped
from macroflow.services.playback import PlaybackService
from macroflow.ui.app import scripts as legacy
from macroflow.ui.qt.pages import modules as qt


class ModuleDiagnosticScopeTests(unittest.TestCase):
    def setUp(self):
        import psutil
        import socket
        import subprocess
        from macroflow.execution.player import core
        self.external_attempts = []
        def forbid(name):
            def reject(*args, **kwargs):
                self.external_attempts.append(name)
                raise AssertionError('unexpected external IO: ' + name)
            return reject
        for owner, name in [(psutil, 'process_iter'), (psutil, 'Process'),
                            (socket.socket, 'connect'), (socket.socket, 'connect_ex'),
                            (socket, 'create_connection'), (subprocess, 'Popen'),
                            (image, 'capture_bgr'), (image, 'show_overlay'),
                            (storage, 'save_module_objects'), (storage, 'save_script'),
                            (storage, 'save_workflow')]:
            self.enterContext(patch.object(owner, name, side_effect=forbid(name)))
        for name in ('send_key', 'send_button', 'send_move_absolute', 'send_move_relative',
                     'send_scroll', 'send_text', 'activate_window'):
            self.enterContext(patch.object(core, name, side_effect=forbid(name)))
        self.enterContext(patch.object(workspace_instance, 'current_workspace', return_value=None))
        self.objects = {
            'a': new_action_module(name='动作甲', enabled=False, category='workflow_global',
                recognition_key='r', start_delay_ms=0,
                on_success_actions=[{'type': 'delay', 'ms': 7}],
                on_timeout_actions=[{'type': 'delay', 'ms': 13}]),
            'b': new_action_module(name='动作乙', enabled=False, recognition_key='r', start_delay_ms=0,
                on_success_actions=[{'type': 'delay', 'ms': 17}]),
            'r': new_recognition_module(name='识别', template='images/fake.png', region=[0, 0, 30, 40]),
        }
        self.registry_reads = []
        def load(**kwargs):
            self.registry_reads.append(kwargs)
            return self.objects
        self.enterContext(patch.object(storage, 'load_module_objects', side_effect=load))
        self.enterContext(patch.object(modules, 'load_module_objects', side_effect=load))
        self.load = self.enterContext(patch.object(image, 'load_module_objects', side_effect=load))
        self.lookup = self.enterContext(patch.object(legacy, 'registered_module_object', side_effect=self.objects.get))
        self.match = {'x': 1, 'y': 2, 'width': 3, 'height': 4,
                      'center_x': 2, 'center_y': 4, 'score': .99}
        self.find = self.enterContext(patch.object(image, 'find_template', return_value=self.match))
        self.resolve = self.enterContext(patch.object(image, 'resolve_path', return_value=Path('C:/fake/image.png')))
        self.player = MacroPlayer()
        self.player._wait = Mock()
        self.player._template_scale = Mock(return_value=1.)
        self.player._scale_region = Mock(side_effect=tuple)
        self.player._stop_mojin_aim = Mock()
        self.player.play = Mock(side_effect=self.execute_rows)
        self.captured_jobs = []
        self.playback = SimpleNamespace(running=False, player=self.player)
        self.playback.play_actions = MethodType(PlaybackService.play_actions, self.playback)
        self.playback._start = Mock(side_effect=self.start_job)
        self.context = SimpleNamespace(module_objects=self.objects, playback=self.playback,
                                       recording=SimpleNamespace(running=False), bound_hwnd=None)
        self.page = SimpleNamespace(context=self.context, banner=SimpleNamespace(show_message=Mock()))
        self.threads = []
        def fake_thread(**options):
            worker = SimpleNamespace(is_alive=Mock(return_value=False))
            worker.start = Mock(side_effect=lambda: options['target'](
                *options.get('args', ()), **options.get('kwargs', {})))
            self.threads.append(worker)
            return worker
        self.thread_factory = self.enterContext(patch.object(legacy.threading, 'Thread', side_effect=fake_thread))

    def tearDown(self):
        self.assertEqual(self.external_attempts, [])

    def execute_rows(self, actions, *, repeats, hwnd=None, **kwargs):
        for _ in range(repeats):
            for action in actions:
                self.player._execute_image(action, hwnd)

    def start_job(self, label, job, **kwargs):
        self.captured_jobs.append(job)
        job()
        return True

    def reference(self, key='a', **values):
        return dict(type='image_match', module_ref=True, module_key=key,
                    on_found='continue', on_timeout='continue', **values)

    def app(self):
        app = SimpleNamespace(recorder=SimpleNamespace(running=False), worker=None,
            script=MacroScript(name='保留脚本', actions=[{'type': 'delay', 'ms': 99}], settings={}),
            workflow_stop=SimpleNamespace(clear=Mock()),
            focus_mode_enabled_var=SimpleNamespace(get=lambda: False),
            activate_target_enabled_var=SimpleNamespace(get=lambda: False),
            _activation_settings_from_script=Mock(return_value=(False, None)),
            _execution_activation_hwnd=Mock(return_value=None), _bound_hwnd=Mock(return_value=None))
        for name in ('_notify', '_cancel_workflow_recovery', '_save_activation_interval',
                     '_begin_detection_run', '_ensure_detection_worker', '_set_execution_progress',
                     '_sound', '_hide_main_for_execution', '_show_execution_mini', '_append_mini_step', '_log'):
            setattr(app, name, Mock())
        def run(actions, repeats, hwnd, *args, **kwargs):
            self.execute_rows(actions, repeats=repeats, hwnd=hwnd)
        app._run_script_worker = Mock(side_effect=run)
        return app

    def assert_no_scope(self):
        self.assertFalse(modules.is_module_diagnostic('a'))
        self.assertFalse(modules.is_module_diagnostic('b'))

    def run_live_diagnostic(self, key):
        """Exercise the shared player/scope API, not the removed Qt count dialog."""
        if self.playback.running or self.context.recording.running or key not in self.objects:
            return False
        with modules.module_diagnostic_scope(key):
            action = modules.module_action_for_key(key, 'switch', self.objects[key], self.objects)
        return self.playback.play_actions([action], repeats=2,
            guard_scope=lambda: modules.module_diagnostic_scope(key))

    def test_scoped_playback_disabled_runs_real_probe_branch_and_keeps_state(self):
        from macroflow.services.session import ScriptSession, WorkflowSession
        session = self.context.script_session = ScriptSession.new('保留脚本')
        session.add_action({'type': 'delay', 'ms': 99})
        buffer, history = session.source_buffer, session.history
        workflow = self.context.workflow_session = WorkflowSession.new('保留工作流')
        workflow.history.dirty = True
        document_before = (session.snapshot(), workflow.workflow.to_dict(),
                           copy.deepcopy(session.history.__dict__), copy.deepcopy(workflow.history.__dict__))
        before = copy.deepcopy(self.objects)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'registry.json'
            path.write_text(json.dumps(self.objects, ensure_ascii=False), encoding='utf-8')
            original = path.read_bytes()
            self.run_live_diagnostic('a')
            self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.find.call_count, 2)
        self.assertEqual(self.player._wait.call_args_list, [call(0), call(7)] * 2)
        self.assertEqual(self.objects, before)
        self.assertIs(self.objects['a']['enabled'], False)
        self.assertIs(self.context.script_session, session)
        self.assertIs(session.history, history)
        self.assertIs(session.source_buffer, buffer)
        self.assertIs(self.context.workflow_session, workflow)
        self.assertEqual((session.snapshot(), workflow.workflow.to_dict(),
                          session.history.__dict__, workflow.history.__dict__), document_before)
        self.assert_no_scope()
        self.assertEqual(self.playback._start.call_args.kwargs['execution_kind'], 'actions')

    def test_legacy_counted_disabled_runs_real_probe_branch_and_keeps_script(self):
        app = self.app()
        script, before = app.script, copy.deepcopy(app.script.to_dict())
        registry = copy.deepcopy(self.objects)
        legacy.ScriptsMixin._run_module_object_test_impl(app, 'a', 2)
        self.lookup.assert_called_once_with('a')
        self.thread_factory.assert_called_once()
        self.threads[0].start.assert_called_once()
        self.assertEqual(self.find.call_count, 2)
        self.assertEqual(self.player._wait.call_args_list, [call(0), call(7)] * 2)
        self.assertIs(app.script, script)
        self.assertEqual(app.script.to_dict(), before)
        self.assertEqual(self.objects, registry)
        self.assert_no_scope()

    def test_legacy_worker_error_and_stop_restore_scope(self):
        for exception in (RuntimeError('执行失败'), PlaybackStopped()):
            with self.subTest(exception=type(exception).__name__):
                app = self.app()
                def fail(*args, **kwargs):
                    self.assertTrue(modules.is_module_diagnostic('a'))
                    raise exception
                app._run_script_worker.side_effect = fail
                with self.assertRaises(type(exception)):
                    legacy.ScriptsMixin._run_module_object_test_impl(app, 'a', 2)
                self.assert_no_scope()
        self.find.assert_not_called()

    def test_ordinary_enabled_execution_remains_unchanged(self):
        self.objects['a']['enabled'] = True
        self.player._execute_image(self.reference(), None)
        self.find.assert_called_once()
        self.assertEqual(self.player._wait.call_args_list, [call(0), call(7)])
        self.assert_no_scope()

    def test_binding_is_short_and_scope_enters_the_real_play_actions_job(self):
        self.playback._start.side_effect = lambda label, job, **kwargs: self.captured_jobs.append(job) or True
        self.run_live_diagnostic('a')
        self.assert_no_scope()
        observations, errors = [], []
        actual = self.execute_rows
        def play(*args, **kwargs):
            observations.append((get_ident(), modules.is_module_diagnostic('a')))
            actual(*args, **kwargs)
        self.player.play.side_effect = play
        def worker():
            try:
                self.captured_jobs[0]()
            except BaseException as error:
                errors.append(error)
            observations.append((get_ident(), modules.is_module_diagnostic('a')))
        thread = PythonThread(target=worker, daemon=True)
        thread.start()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual([state for _, state in observations], [True, False])
        self.assertTrue(all(identity != get_ident() for identity, _ in observations))
        self.assertEqual(self.find.call_count, 2)
        self.assert_no_scope()

    def test_worker_error_stop_and_same_worker_ordinary_reuse_clear_scope(self):
        for exception in (RuntimeError('识别失败'), PlaybackStopped()):
            with self.subTest(exception=type(exception).__name__):
                self.captured_jobs.clear()
                self.playback._start.side_effect = lambda label, job, **kwargs: self.captured_jobs.append(job) or True
                self.run_live_diagnostic('a')
                self.assert_no_scope()
                self.player.play.side_effect = exception
                observed = []
                def worker():
                    try:
                        self.captured_jobs[0]()
                    except BaseException as error:
                        observed.append(type(error))
                    observed.append(modules.is_module_diagnostic('a'))
                    self.player.play.side_effect = self.execute_rows
                    try:
                        PlaybackService.play_actions(self.playback, [self.reference()], repeats=1)
                        self.captured_jobs[-1]()
                    except ValueError as error:
                        observed.append(str(error))
                    observed.append(modules.is_module_diagnostic('a'))
                thread = PythonThread(target=worker, daemon=True)
                thread.start()
                thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertEqual(observed, [type(exception), False, '动作模块已禁用：动作甲', False])
                self.assert_no_scope()

    def test_selected_scope_never_permits_other_key_or_saved_flags(self):
        with modules.module_diagnostic_scope('a'):
            with self.assertRaisesRegex(ValueError, '^模块已禁用：动作乙$'):
                modules.module_action_for_key('b', 'switch', modules=self.objects)
            with self.assertRaisesRegex(ValueError, '^动作模块已禁用：动作乙$'):
                self.player._execute_image(self.reference('b'), None)
        for flag in ('diagnostic', 'module_diagnostic', 'allow_disabled'):
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, '^动作模块已禁用：动作甲$'):
                self.player._execute_image(self.reference(**{flag: True}), None)
        self.find.assert_not_called()
        self.assert_no_scope()

    def test_disabled_recognition_cannot_be_granted_even_by_its_own_scope_key(self):
        self.objects['r']['enabled'] = False
        with modules.module_diagnostic_scope('r'):
            with self.assertRaisesRegex(ValueError, '^模块已禁用：识别$'):
                modules.recognition_module_for_key('r', self.objects)
        with modules.module_diagnostic_scope('a'):
            with self.assertRaisesRegex(ValueError, '^识别模块已禁用：识别$'):
                modules.module_action_for_key('a', 'switch', modules=self.objects)
            with self.assertRaisesRegex(ValueError, '^识别模块已禁用：识别$'):
                self.player._execute_image(self.reference(), None)
        self.find.assert_not_called()
        self.assert_no_scope()

    def test_nested_other_and_recursive_same_key_remain_strict(self):
        for nested in ('a', 'b'):
            with self.subTest(nested=nested):
                self.objects['a']['on_success_actions'] = [dict(self.reference(nested), delay_ms=0)]
                def replace_selected(*args, **kwargs):
                    self.objects['a'] = {**self.objects['a'], 'on_success_actions': [{'type': 'delay', 'ms': 17}]}
                    return self.match
                self.find.side_effect = replace_selected
                name = '动作甲' if nested == 'a' else '动作乙'
                with modules.module_diagnostic_scope('a'):
                    with self.assertRaisesRegex(RuntimeError, '^第 1 行：动作模块已禁用：' + name + '$') as error:
                        self.player._execute_image(self.reference(), None)
                self.assertIsInstance(error.exception.__cause__, ValueError)
                self.assert_no_scope()

    def test_live_definition_refresh_between_binding_and_repeats(self):
        def update(*args, **kwargs):
            self.objects['a'] = {**self.objects['a'], 'on_success_actions': [{'type': 'delay', 'ms': 17}]}
            self.objects['r'] = {**self.objects['r'], 'template': 'images/updated.png', 'region': [4, 5, 12, 14]}
            return self.match
        self.find.side_effect = update
        self.run_live_diagnostic('a')
        self.assertEqual(self.player._wait.call_args_list, [call(0), call(7), call(0), call(17)])
        self.assertEqual([c.args[0] for c in self.resolve.call_args_list], ['images/fake.png', 'images/updated.png'])
        self.assertIs(self.objects['a']['enabled'], False)
        self.assert_no_scope()

    def test_live_definition_refresh_after_frontend_before_worker(self):
        self.playback._start.side_effect = lambda label, job, **kwargs: self.captured_jobs.append(job) or True
        self.run_live_diagnostic('a')
        self.assert_no_scope()
        self.objects['a'] = {**self.objects['a'], 'on_success_actions': [{'type': 'delay', 'ms': 17}]}
        self.objects['r'] = {**self.objects['r'], 'template': 'images/updated.png', 'region': [4, 5, 12, 14]}
        self.captured_jobs[0]()
        self.assertEqual(self.player._wait.call_args_list, [call(0), call(17)] * 2)
        self.assertEqual([c.args[0] for c in self.resolve.call_args_list], ['images/updated.png'] * 2)
        self.assertEqual([c.args[2] for c in self.find.call_args_list], [(4, 5, 12, 14)] * 2)
        self.assertIs(self.objects['a']['enabled'], False)
        self.assert_no_scope()

    def test_special_module_stays_disabled_normally_and_checks_nested_actions(self):
        self.objects['a']['category'] = 'special'
        with self.assertRaisesRegex(ValueError, '^动作模块已禁用：动作甲$'):
            self.player._execute_image(self.reference(), None)
        self.objects['a']['on_success_actions'] = [dict(self.reference('b'), delay_ms=0)]
        with modules.module_diagnostic_scope('a'):
            with self.assertRaisesRegex(RuntimeError, '^第 1 行：动作模块已禁用：动作乙$') as error:
                self.player._execute_image(self.reference(), None)
        self.assertIsInstance(error.exception.__cause__, ValueError)
        self.find.assert_not_called()
        self.assert_no_scope()

    def test_missing_and_busy_never_create_scope_or_job(self):
        self.run_live_diagnostic('')
        for playback, recording in ((True, False), (False, True)):
            self.playback.running = playback
            self.context.recording.running = recording
            self.run_live_diagnostic('a')
        self.playback._start.assert_not_called()
        self.find.assert_not_called()
        self.assert_no_scope()

    def test_reset_after_diagnostic_does_not_enable_a_normal_job(self):
        self.run_live_diagnostic('a')
        self.player.reset()
        with self.assertRaisesRegex(ValueError, '^动作模块已禁用：动作甲$'):
            self.player._execute_image(self.reference(), None)
        with self.assertRaisesRegex(ValueError, '^模块已禁用：动作甲$'):
            modules.module_action_for_key('a', 'switch', modules=self.objects)
        self.assert_no_scope()

    def test_automatic_guard_does_not_execute_disabled_module_in_diagnostic_scope(self):
        from macroflow.services import guards
        with patch.object(guards.GuardService, '_module_file_stamp', return_value=None):
            service = guards.GuardService(clock=lambda: 0.)
        with modules.module_diagnostic_scope('a'):
            guard = service.register_module('a', self.objects['a'], metadata={'module_key': 'a'})
            self.assertIsNotNone(guard)
            with patch.object(service, '_recognition', side_effect=AssertionError('disabled guard must not probe')) as probe:
                self.assertIsNone(service.poll())
            probe.assert_not_called()
        self.assert_no_scope()

    @settings(max_examples=24, deadline=None)
    @example(keys=['a', 'a', 'b'], outcome='stop')
    @given(keys=st.lists(st.sampled_from(['a', 'b', '甲']), min_size=1, max_size=12),
           outcome=st.sampled_from(['success', 'error', 'stop']))
    def test_scope_token_restores_nested_previous_context(self, keys, outcome):
        from contextlib import ExitStack
        self.assert_no_scope()
        with modules.module_diagnostic_scope('outer'):
            try:
                with ExitStack() as stack:
                    for key in keys:
                        stack.enter_context(modules.module_diagnostic_scope(key))
                        self.assertTrue(modules.is_module_diagnostic(key))
                        self.assertFalse(modules.is_module_diagnostic('outer'))
                    if outcome == 'error':
                        raise RuntimeError('generated error')
                    if outcome == 'stop':
                        raise PlaybackStopped()
            except (RuntimeError, PlaybackStopped):
                pass
            self.assertTrue(modules.is_module_diagnostic('outer'))
        self.assert_no_scope()

    @settings(max_examples=16, deadline=None)
    @given(category=st.sampled_from(['switch', 'workflow_global', 'script_global', 'special']),
           milliseconds=st.integers(0, 80))
    def test_all_selected_action_categories_execute_without_changing_registry(self, category, milliseconds):
        self.objects['a'] = {**self.objects['a'], 'category': category,
                             'on_success_actions': [{'type': 'delay', 'ms': milliseconds}]}
        before = copy.deepcopy(self.objects)
        self.player._wait.reset_mock()
        self.find.reset_mock()
        with modules.module_diagnostic_scope('a'):
            reference = modules.module_action_for_key('a', 'special' if category == 'special' else 'switch', modules=self.objects)
            self.player._execute_image(reference, None)
        self.assertEqual(self.player._wait.call_args_list, [call(0), call(milliseconds)])
        self.assertEqual(self.find.call_count, 0 if category == 'special' else 1)
        self.assertEqual(self.objects, before)
        self.assert_no_scope()
