from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from macroflow.core.models import MacroScript
from macroflow.execution.player import MacroPlayer
from macroflow.execution.player import mojin_respawn
from macroflow.execution.ssjj_navigation import RouteActorDead
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import _run_script_step
from tools import ssjj_mojin_actions


SESSION = (109000, 7, 8, 9, 10)


def frame(tick, *, alive=True, grounded=True, playing=True, session=SESSION):
    return SimpleNamespace(tick=tick, alive=alive, grounded=grounded,
                           cursor_locked=alive, playing=playing, session=session)


class MojinScriptRespawnTests(unittest.TestCase):
    def setUp(self):
        self.player = MacroPlayer(on_log=Mock())
        self.reader = Mock()
        self.reader.is_foreground.return_value = True
        self.reader.map_id.return_value = 109000
        self.reader_api = SimpleNamespace(SSJJReader=Mock(return_value=self.reader),
                                          GameUnavailable=type('GameUnavailable', (RuntimeError,), {}),
                                          SnapshotChanged=type('SnapshotChanged', (RuntimeError,), {}),
                                          __name__='memory')

    def run_frames(self, frames, actions, *, repeats=1, start_index=0, enabled=True,
                   single_action=False, segment_end=None, keys=False, execute=None):
        played = []
        complete = Mock()
        execute = execute or (lambda action, *_: played.append(action['label']))
        with (patch.object(mojin_respawn, 'import_plugin', return_value=self.reader_api) as load,
              patch.object(mojin_respawn, 'import_module', return_value=Mock()),
              patch.object(mojin_respawn, 'read_frame', side_effect=frames),
              patch.object(mojin_respawn, 'POLL_SECONDS', 0),
              patch.object(mojin_respawn, 'desktop_key_down',
                           return_value=False, side_effect=keys if keys is not False else None),
              patch.object(self.player, '_execute_action', side_effect=execute),
              patch.object(self.player, '_release_all', wraps=self.player._release_all) as release):
            self.player.play(actions, repeats=repeats, start_index=start_index,
                             mojin_restart_on_respawn=enabled, single_action=single_action,
                             segment_end=segment_end, on_repeat_complete=complete)
        return played, complete, release, load

    def test_new_grounded_same_battle_frame_replays_from_first_row_in_same_repeat(self):
        actions = [{'type': 'comment', 'label': label} for label in ('first', 'second')]
        frames = [frame(1), frame(2, alive=False), frame(2), frame(3, grounded=False),
                  frame(4)] + [frame(5)] * 12
        played, complete, release, load = self.run_frames(frames, actions, start_index=1)
        self.assertEqual(played, ['first', 'second'])
        self.assertEqual(complete.call_args_list, [call(1, 1)])
        self.assertEqual(release.call_count, 2)
        load.assert_called_once_with()
        self.reader.close.assert_called_once_with()

    def test_route_death_abandons_route_and_restores_scope_before_first_row(self):
        actions = [{'type': 'ssjj_mojin_navigate', 'label': 'route'},
                   {'type': 'comment', 'label': 'comment'}]
        calls = []
        self.player.on_script_scope_enter = Mock(side_effect=('initial', 'restarted'))
        self.player.on_script_scope_exit = Mock()

        def execute(action, *_):
            calls.append(action['label'])
            if len(calls) == 1:
                raise RouteActorDead('角色死亡')

        frames = [frame(1)] * 2 + [frame(2, alive=False), frame(3)] + [frame(4)] * 12
        _, complete, _, _ = self.run_frames(frames, actions, execute=execute)
        self.assertEqual(calls, ['route', 'route', 'comment'])
        self.assertEqual(complete.call_args_list, [call(1, 1)])
        self.assertEqual(self.player.on_script_scope_enter.call_args_list,
                         [call(actions, 0, None), call(actions, 0, None)])
        self.assertEqual(self.player.on_script_scope_exit.call_args_list,
                         [call('initial'), call('restarted')])

    def test_settlement_during_death_wait_prevents_restart(self):
        actions = [{'type': 'comment', 'label': 'first'}]
        frames = [frame(1, alive=False), frame(2, playing=False)]
        with self.assertRaisesRegex(RuntimeError, '结束|变化'):
            self.run_frames(frames, actions)
        self.reader.close.assert_called_once_with()

    def test_different_match_at_same_map_prevents_restart(self):
        actions = [{'type': 'comment', 'label': 'first'}]
        frames = [frame(1, alive=False), frame(2, session=(*SESSION[:-1], SESSION[-1] + 1))]
        with self.assertRaisesRegex(RuntimeError, '结束|切换'):
            self.run_frames(frames, actions)
        self.reader.close.assert_called_once_with()

    def test_physical_stop_during_death_wait_prevents_restart(self):
        actions = [{'type': 'comment', 'label': 'first'}]
        played, complete, _, _ = self.run_frames([frame(1, alive=False)], actions, keys=[False, True])
        self.assertEqual(played, [])
        complete.assert_not_called()
        self.assertTrue(self.player.stop_event.is_set())
        self.reader.close.assert_called_once_with()

    def test_foreground_loss_during_death_wait_prevents_restart(self):
        actions = [{'type': 'comment', 'label': 'first'}]
        self.reader.is_foreground.side_effect = [True, True, False]
        with self.assertRaisesRegex(RuntimeError, '前台'):
            self.run_frames([frame(1, alive=False)], actions)
        self.reader.close.assert_called_once_with()

    def test_off_and_single_action_and_segment_do_not_attach(self):
        actions = [{'type': 'comment', 'label': 'first'}]
        for options in ({'enabled': False}, {'single_action': True}, {'segment_end': 0}):
            with self.subTest(options=options):
                played, _, _, load = self.run_frames([], actions, **options)
                self.assertEqual(played, ['first'])
                load.assert_not_called()

    def test_real_dispatch_retains_worker_across_wait_and_stops_before_input(self):
        events = []

        def execute(player, action):
            events.append(action['type'])
            player._mojin_aim_worker = object()

        def stop(player):
            events.append('stop')
            player._mojin_aim_worker = None

        with (patch.object(ssjj_mojin_actions, 'execute_mojin_action', side_effect=execute),
              patch.object(ssjj_mojin_actions, 'stop_mojin_aim', side_effect=stop),
              patch('macroflow.execution.player.core.send_key',
                    side_effect=lambda *_: events.append('key'))):
            self.player.play([{'type': 'ssjj_mojin_aim_start'}, {'type': 'delay', 'ms': 1},
                              {'type': 'key_press', 'vk': 87, 'hold_ms': 0},
                              {'type': 'ssjj_mojin_aim_start'}, {'type': 'delay', 'ms': 1}])
        self.assertEqual(events, ['ssjj_mojin_aim_start', 'stop', 'key', 'key',
                                  'ssjj_mojin_aim_start', 'stop'])

    def test_registered_checkbox_is_forwarded_to_standalone_and_named_workflow(self):
        script = MacroScript(name='Mojin', actions=[{'type': 'comment'}],
                             settings={'mojin_restart_on_respawn': True})
        service = PlaybackService()
        with (patch.object(service, '_start', side_effect=lambda _, job, *, execution_hwnd=None: bool(job())),
              patch.object(service.player, 'play') as play,
              patch.object(service, '_monitor_standalone_trigger')):
            self.assertTrue(service.start_script(script))
            self.assertIs(play.call_args.kwargs.get('mojin_restart_on_respawn'), True)
        with (patch('pathlib.Path.is_file', return_value=True),
              patch('macroflow.services.workflow.load_script', return_value=script),
              patch.object(service.player, 'play') as play):
            self.assertTrue(_run_script_step(service, {'script': 'x.json'}, None, False,
                                             0, 1, None, 0, True))
            self.assertIs(play.call_args.kwargs.get('mojin_restart_on_respawn'), True)


if __name__ == '__main__':
    unittest.main()
