"""Standalone script plugins share the open workflow's global modules."""
from pathlib import Path
from threading import Event
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.core.external_plugins import ExternalPlugin
from macroflow.core.module_schema import new_action_module
from macroflow.services.guards import GuardService
from macroflow.services.playback import PlaybackService
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages.plugins import PluginsPage


class ExternalPluginGuardsTests(unittest.TestCase):
    def setUp(self):
        self.focus_protection = self.enterContext(patch(
            'macroflow.execution.background_policy.set_game_focus_protection'))
        self.playback = PlaybackService()
        self.addCleanup(self.playback.shutdown)
        self.guards = GuardService(clock=lambda: 10)
        self.workflow = SimpleNamespace(steps=[
            {'kind': 'global_module', 'config': {'module_key': 'enabled'}},
            {'kind': 'global_module', 'enabled': False, 'config': {'module_key': 'disabled'}},
            {'kind': 'script', 'config': {'path': 'other.py'}},
        ])
        self.context = SimpleNamespace(
            playback=self.playback, guard_service=self.guards, script_globals_enabled=True,
            workflow_session=SimpleNamespace(workflow=self.workflow),
            settings={}, bound_hwnd=None, _append_log=Mock(),
        )
        self.context._apply_background_policy = MethodType(AppContext._apply_background_policy, self.context)
        self.context.run_external_plugin = MethodType(AppContext.run_external_plugin, self.context)
        self.page = SimpleNamespace(context=self.context, _external_label={}, _external_status={},
                                    _reload_external=Mock())
        self.plugin = ExternalPlugin(Path('mojin.py'), '摸金战场', '')

    def run_plugin(self):
        PluginsPage._run_external(self.page, self.plugin)

    def test_open_workflow_guards_are_polled_inside_plugin_then_removed(self):
        handled = self.enterContext(patch.object(self.playback.player, 'handle_guard_hit'))
        module = new_action_module(category='special', start_delay_ms=0,
                                   on_success_actions=[{'type': 'notice', 'text': 'guard'}])
        self.enterContext(patch('macroflow.services.guards.load_module_objects',
                                return_value={'enabled': module, 'disabled': module}))
        observed = []

        def play(actions, **options):
            observed.append((actions, [guard.key for guard in self.guards.guards],
                             self.playback.player._poll_guards()))
            raise RuntimeError('plugin failure')

        callback = self.playback.player.on_guard_poll
        with patch.object(self.playback.player, 'play', side_effect=play):
            self.run_plugin()
            self.assertFalse(self.playback.succeeded())

        self.assertEqual(observed, [([{'type': 'python_script', 'path': 'mojin.py'}], ['enabled'], True)])
        self.assertEqual(handled.call_args.args[0]['actions'], [{'type': 'notice', 'text': 'guard'}])
        self.assertEqual(self.playback.last_error, 'plugin failure')
        self.assertIs(self.playback.player._background_no_focus, True)
        self.focus_protection.assert_called_once_with(False)
        self.assertEqual(self.guards.guards, [])
        self.assertIs(self.playback.player.on_guard_poll, callback)

    def test_without_workflow_or_with_globals_disabled_plugin_still_runs(self):
        with patch.object(self.guards, 'register_workflow') as register:
            for workflow_session, enabled in ((None, True), (self.context.workflow_session, False)):
                with self.subTest(workflow_session=workflow_session, enabled=enabled):
                    self.context.workflow_session = workflow_session
                    self.context.script_globals_enabled = enabled
                    with patch.object(self.playback.player, 'play') as play:
                        self.run_plugin()
                        self.assertTrue(self.playback.succeeded())
                        play.assert_called_once()
            register.assert_not_called()

    def test_busy_player_leaves_active_guard_registration_and_callback_alone(self):
        wait_for_release = Event()
        self.addCleanup(wait_for_release.set)
        poll = Mock(return_value=None)
        self.playback.set_guard_poll(poll)
        guard = self.guards.register_module('busy', {}, source='workflow')

        with patch.object(self.playback.player, 'play', side_effect=lambda *_a, **_kw: wait_for_release.wait(5)):
            self.assertTrue(self.playback.play_actions([{'type': 'delay', 'ms': 1}]))
            with patch.object(self.guards, 'register_workflow') as register:
                self.run_plugin()
                register.assert_not_called()
            self.assertEqual(self.page._external_status['mojin.py'], '未启动：已有任务在执行')
            self.assertEqual(self.guards.guards, [guard])
            self.assertIs(self.playback._guard_poll_impl, poll)
            wait_for_release.set()
            self.assertTrue(self.playback.succeeded())
