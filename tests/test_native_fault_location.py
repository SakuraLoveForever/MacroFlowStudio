"""Native backend faults retain location without paths, source or arguments."""
from types import SimpleNamespace
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from plugins.ssjj_memory_plugin.ssjj_state import GameUnavailable
from macroflow.execution import background_policy, memory_plugin
from macroflow.execution import zeustool_native_runner as runner
from macroflow.execution.player.control import PlaybackStopped


class NativeFaultLocationTests(TestCase):
    def test_open_map_read_fault_logs_only_locations_and_preserves_notes_and_exception(self):
        error = RuntimeError('ACCOUNT_SECRET')
        error.add_note('existing diagnostic note')
        scope = {'error': error}
        exec(compile('def read_map_id():\n    raise error  # SOURCE_SECRET\n',
                     'C:/PRIVATE/TOKEN/ssjj_state.py', 'exec'), scope)
        reader = Mock()
        reader.map_id.side_effect = scope['read_map_id']
        reader.__enter__ = Mock(return_value=reader)
        reader.__exit__ = Mock(return_value=False)
        plugin = SimpleNamespace(SSJJReader=Mock(return_value=reader), GameUnavailable=GameUnavailable)
        player = Mock(stop_event=Event(), on_restart_workflow_request=Mock(return_value=True), _workflow_context=True)

        def runtime(driver, *, map_ids):
            return SimpleNamespace(run=lambda *args, **kwargs: driver.open(SimpleNamespace(map_ids=map_ids)))

        with (patch.object(runner, 'load_native_program', return_value=({'map_ids': (100001,)}, Mock())),
              patch.object(runner, 'NativeAutorouteRuntime', side_effect=runtime),
              patch.object(background_policy, 'player_no_focus', return_value=True),
              patch.object(memory_plugin, 'import_plugin', return_value=plugin),
              self.assertRaises(PlaybackStopped) as caught):
            runner.run_native_autoroute('unused.py', player)
        self.assertIs(caught.exception.__cause__, error)
        self.assertEqual(player.on_restart_workflow_request.call_args.args[0]['trigger_reason'], str(error))
        logs = [call.args[0] for call in player._log_event.call_args_list]
        self.assertIn('existing diagnostic note', logs)
        locations = next(line for line in logs if line.startswith('原生跑图故障调用链：'))
        self.assertIn('ssjj_state.py:2(read_map_id)', locations)
        self.assertRegex(locations, r'zeustool_native_runner.py:\d+\(open\)')
        for private in ('PRIVATE', 'TOKEN', 'ACCOUNT_SECRET', 'SOURCE_SECRET', 'C:/', 'E:\\'):
            self.assertNotIn(private, locations)

    def test_successful_runtime_has_no_fault_location_log(self):
        player, runtime = Mock(stop_event=Event()), Mock()
        runtime.run.return_value = {'settled': True, 'victory': True}
        with (patch.object(runner, 'load_native_program', return_value=({'map_ids': (100001,)}, Mock())),
              patch.object(runner, 'NativeAutorouteRuntime', return_value=runtime)):
            self.assertEqual(runner.run_native_autoroute('unused.py', player), runtime.run.return_value)
        player._log_event.assert_not_called()
