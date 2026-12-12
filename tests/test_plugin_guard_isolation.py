"""Inline plugins evaluate their own guards without consuming host guard state."""
import copy
import unittest
from unittest.mock import Mock

from macroflow.execution.player import PlaybackStopped
from macroflow.services.guards import GuardService
from macroflow.services.playback import PlaybackService


class PluginGuardIsolationTests(unittest.TestCase):
    def test_inline_poll_preserves_parent_and_workflow_guards(self):
        now = [10.0]
        guards = GuardService(clock=lambda: now[0])
        obj = {'recognize': 'none', 'on_success_actions': [{'type': 'notice'}]}
        parent = guards.register_module('parent', obj,
            metadata={'scope_action_ids': ('parent',)})
        workflow = guards.register_module('workflow', obj)
        saved = copy.deepcopy([vars(parent), vars(workflow)])
        playback = PlaybackService()
        playback.set_guard_poll(guards.poll)
        playback.player._plugin_owned_scopes = {frozenset({'plugin'})}
        self.assertIsNone(playback._poll_guards())
        self.assertEqual([vars(parent), vars(workflow)], saved)
        playback.player._plugin_owned_scopes = None
        now[0] += .25
        self.assertEqual(playback._poll_guards()['guard_key'], 'parent')

    def test_inline_poll_accepts_plugin_and_referenced_script_scopes(self):
        for scope in ('plugin', 'reference'):
            with self.subTest(scope=scope):
                guards = GuardService(clock=lambda: 10.0)
                guards.register_module('parent', {
                    'recognize': 'none', 'on_success_actions': [{'type': 'notice'}],
                }, metadata={'scope_action_ids': ('parent',)})
                guards.register_module('own', {
                    'recognize': 'none', 'on_success_actions': [{'type': 'notice'}],
                }, metadata={'scope_action_ids': (scope,)})
                playback = PlaybackService()
                playback.set_guard_poll(guards.poll)
                playback.player._plugin_owned_scopes = {
                    frozenset({'plugin'}), frozenset({'reference'}),
                }
                self.assertEqual(playback._poll_guards()['guard_key'], 'own')

    def test_scheduled_plugin_failure_is_logged(self):
        events = []
        playback = PlaybackService(on_event=events.append)
        playback.set_scheduled_sweep(Mock(side_effect=RuntimeError('plugin action failed')))
        playback._scheduled_sweep()
        self.assertTrue(any(event['kind'] == 'log' and 'plugin action failed' in event['text']
                            for event in events))

    def test_stop_during_inline_plugin_reaches_host(self):
        playback = PlaybackService()
        playback.set_scheduled_sweep(Mock(side_effect=PlaybackStopped()))
        with self.assertRaises(PlaybackStopped):
            playback._scheduled_sweep()
