"""Plugin ownership regressions; no native input or windows."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.services.playback import PlaybackService
from macroflow.core.models import MacroScript
from macroflow.ui.qt.context import AppContext
from tools import ssjj_mojin_attack as attack


class PluginPlaybackLifecycleTests(unittest.TestCase):
    def test_live_host_finishes_after_plugin_without_starting_a_second_worker(self):
        events, completed = [], []
        service = PlaybackService(on_event=lambda event: events.append(event))
        hit = {'actions': [{'type': 'delay', 'ms': 0}],
               '_plugin_complete': completed.append}
        pending = [hit]
        interval = SimpleNamespace(claim_hit=lambda **kw: pending.pop() if pending else None,
                                   wake=Mock())
        context = SimpleNamespace(playback=service, interval_plugins=interval,
                                  _plugin_round=False, bound_hwnd=None)
        service.set_between_actions(lambda: AppContext._sweep_interval_plugins(context))
        service.player._track_page = lambda: None
        with patch.object(service, '_enter_focus'), patch.object(service, '_leave_focus'), \
             patch.object(service.player, '_release_all'):
            self.assertTrue(service.start_script(MacroScript(name='host', actions=[
                {'type': 'delay', 'ms': 1}, {'type': 'delay', 'ms': 1}])))
            try:
                self.assertTrue(service.wait(2), 'host waited for its own completion')
            finally:
                service.stop(wait=True)
        self.assertEqual(completed, [True])
        self.assertEqual(len([e for e in events if e['kind'] == 'started']), 1)
        self.assertEqual(len([e for e in events if e['kind'] == 'finished']), 1)
        self.assertFalse(any(e['kind'] == 'busy' for e in events))

    def test_busy_plugin_request_does_not_reset_paused_or_cancelled_host(self):
        service = PlaybackService()
        service._thread = Mock()
        service._thread.is_alive.return_value = True
        service.focus_enabled = True
        service.player.pause()
        service.player.stop_event.set()
        with patch.object(service.player, 'reset', wraps=service.player.reset) as reset:
            self.assertFalse(service.play_actions([{'type': 'delay', 'ms': 0}]))
        reset.assert_not_called()
        self.assertTrue(service.player.paused)
        self.assertTrue(service.player.stop_event.is_set())
        self.assertTrue(service.focus_enabled)

    def test_host_boundary_runs_claimed_plugin_inline(self):
        service = PlaybackService()
        service._thread = threading.current_thread()
        service.player.running = True
        service._between_actions_running = True
        completed = []
        hit = {'actions': [{'type': 'delay', 'ms': 0}],
               '_plugin_complete': completed.append}
        interval = SimpleNamespace(claim_hit=Mock(return_value=hit), wake=Mock())
        context = SimpleNamespace(playback=service, interval_plugins=interval,
                                  _plugin_round=False, bound_hwnd=None)
        with patch.object(service.player, '_release_all'):
            AppContext._sweep_interval_plugins(context)
        interval.claim_hit.assert_called_once_with(hwnd=None)
        interval.wake.assert_not_called()
        self.assertEqual(completed, [True])
        self.assertTrue(service.player.running)

    def test_mojin_holds_fire_until_claimed_interval_plugin_needs_input(self):
        service = PlaybackService()
        service._thread = threading.current_thread()
        player = service.player
        player.running = True
        player._track_page = lambda: None
        events, completed = [], []
        hit = {'actions': [{'type': 'delay', 'ms': 0}], '_plugin_complete': completed.append}
        observed_tick = 0

        def claim_hit(*, hwnd):
            if observed_tick == 120 and not completed:
                return hit
            return None

        context = SimpleNamespace(playback=service, _plugin_round=False, bound_hwnd=None,
                                  interval_plugins=SimpleNamespace(claim_hit=claim_hit))
        service.set_between_actions(lambda: AppContext._sweep_interval_plugins(context))
        player.on_action_start = lambda event: events.append('interval action')
        ticks = iter((100, 110, 120, 130, 140, 150))
        session = (109000, 7)
        target = SimpleNamespace(identity=1, feet=(100, 0, 0), boss=False)

        def read_frame(*_args):
            nonlocal observed_tick
            observed_tick = next(ticks)
            return attack.BattleFrame(session, observed_tick < 150, True, observed_tick, True,
                                      (0, 0, 0), (0, 0), (-.12, -.12), (target,))

        reader = Mock()
        with (patch.object(attack, 'read_frame', side_effect=read_frame),
              patch.object(attack, 'send_button', side_effect=lambda button, down: events.append((button, down))),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'sleep'), patch.object(player, '_release_all')):
            attack.run_attack(reader, Mock(), session, 10, RuntimeError, player=player)

        self.assertEqual(events, [('left', True), ('left', False), 'interval action',
                                  ('left', True), ('left', False)])
        self.assertEqual(completed, [True])

    def test_plugin_actions_do_not_reenter_the_scheduler(self):
        context = SimpleNamespace(_plugin_round=True, interval_plugins=Mock(), playback=Mock())
        AppContext._sweep_interval_plugins(context)
        context.interval_plugins.wake.assert_not_called()
        context.interval_plugins.claim_hit.assert_not_called()
