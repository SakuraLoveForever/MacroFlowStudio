"""Exercise newly authored Industrial1 requests without creating or joining a room."""
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace


class Industrial1RoomSelectionTests(unittest.TestCase):
    def test_new_autoroute_maps_user_selected_expert_ordinals(self):
        from macroflow.services.autoroute_defaults import get_defaults, render_autoroute_source

        defaults = get_defaults({})
        defaults['script']['USE_CUSTOM_NAVIGATION'] = False
        source = render_autoroute_source('1', defaults['script'], defaults['navigation'])
        path = 'new-industrial1.py'
        namespace = {'__name__': 'industrial1_dry_run', '__file__': path}
        exec(compile(source, path, 'exec'), namespace)
        for name, multiple in (('专家1', 2), ('专家5', 101601), ('专家6', 101602)):
            with self.subTest(name=name):
                # The preset is editable: test the selected value, not today's saved default.
                namespace['ROOM_DIFFICULTY'] = name
                context = Mock(spec=['run_native_autoroute'])
                context.run_native_autoroute.return_value = 'request-only'
                self.assertEqual(namespace['main'](context), 'request-only')
                context.run_native_autoroute.assert_called_once_with(path, room={
                    'channel': 'adventure', 'mode': '1', 'difficulty': 1016,
                    'multiple_id': multiple, 'room_password': namespace['ROOM_PASSWORD'],
                    'camp': namespace['ROOM_CAMP'],
                })

    def open_driver(self, map_id, room):
        from macroflow.execution import memory_plugin, ssjj_challenge_actions as rooms
        from macroflow.execution import ssjj_challenge_progress as progress
        from macroflow.execution.zeustool_native_runner import NativeBattleDriver
        from tools import ssjj_challenge_battle as challenge
        player = SimpleNamespace(_log_event=Mock())
        driver = NativeBattleDriver(player, {'map_ids': [map_id]}, room=room)
        reader = Mock()
        reader.map_id.return_value = map_id
        reader.__enter__ = Mock(return_value=reader)
        reader.__exit__ = Mock(return_value=False)
        plugin = SimpleNamespace(SSJJReader=lambda: reader, GameUnavailable=RuntimeError)
        channel = Mock()
        session = SimpleNamespace(reader=reader, map_room=(map_id, 1, 2, 3, 4), process_input=channel)
        with (patch.object(memory_plugin, 'import_plugin', return_value=plugin),
              patch.object(rooms, 'native_adventure_process', return_value=Mock()),
              patch.object(challenge, 'ChallengeBattle') as battle,
              patch.object(progress, 'ChallengeProgress')):
            battle.return_value._active_session.return_value = session
            driver.open(SimpleNamespace(map_ids=(map_id,)))
        return player._log_event

    def test_loaded_industrial1_logs_requested_expert5_but_actual_unverified(self):
        log = self.open_driver(100001, {'channel': 'adventure', 'mode': '1',
                                       'difficulty': 1016, 'multiple_id': 101601})
        log.assert_called_once_with(
            '工业1进图档位：请求 专家5（difficulty=1016, multiple=101601）；'
            '实际 未核实（现有进图数据未提供难度与倍率，建房回执不是局内证据）。')

    def test_other_map_does_not_emit_industrial1_diagnostic(self):
        self.open_driver(47, None).assert_not_called()
