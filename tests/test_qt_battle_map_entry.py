from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.ssjj_battle_map import battle_map
from macroflow.ui.qt.battle_map_dialog import BattleMapDialog
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages.plugins import PluginsPage


class BattleMapEntryTests(unittest.TestCase):
    def test_dead_roster_stays_selectable_and_clears_when_the_round_ends(self):
        combo = Mock()
        combo.findData.return_value = 1
        dialog = SimpleNamespace(_live=dict(active=True, dead=True, stale=True, battle_id='round',
                                            teammates=(), teammate_names=('甲', '乙')),
                                 _teammate_battle='round', _teammate_names=('甲', '乙'),
                                 _teammate_selection='乙', teammate_combo=combo,
                                 show_teammates=Mock(), _update_follow_controls=Mock())
        with patch('macroflow.ui.qt.battle_map_dialog.QSignalBlocker', return_value=nullcontext()):
            BattleMapDialog._update_teammate_choices(dialog, True)
            self.assertEqual(dialog._teammate_names, ('甲', '乙'))
            self.assertEqual(dialog._teammate_selection, '乙')
            combo.setEnabled.assert_called_with(True)
            combo.clear.assert_not_called()
            dialog._live.update(active=False, dead=False, teammate_names=())
            BattleMapDialog._update_teammate_choices(dialog, True)
            self.assertEqual(dialog._teammate_names, ())
            combo.setEnabled.assert_called_with(False)
            dialog._live.update(active=True, battle_id='next', teammate_names=())
            BattleMapDialog._update_teammate_choices(dialog, True)
            self.assertIsNone(dialog._teammate_selection)

    def stub_dialog(self):
        dialog = SimpleNamespace(mode_tabs=Mock(), _route=None, _play_started=None, _display=Mock(),
                                 arm_button=Mock(), map_view=Mock(), play_button=Mock(),
                                 replay_slider=Mock(), replay_time=Mock(), _update_teammate_choices=Mock(),
                                 _cancel_target=Mock(), _pause_replay=Mock(), _draw_replay=Mock(), _follow=None)
        dialog.mode_tabs.currentIndex.return_value = 0
        dialog.arm_button.isChecked.return_value = False
        dialog.replay_slider.maximum.return_value = 0
        dialog.refresh = lambda: BattleMapDialog.refresh(dialog)
        return dialog

    def test_cold_replay_availability_enables_existing_tab_with_live_view_blank(self):
        dialog = self.stub_dialog()
        live = {'status': '等待进入游戏对局'}
        dialog._snapshot = Mock(return_value=live)
        dialog._cached_replay_available = True

        dialog.refresh()

        dialog.mode_tabs.setTabEnabled.assert_called_once_with(1, True)
        dialog.replay_time.setText.assert_called_once_with('切换到回放查看轨迹')
        dialog._display.assert_called_once_with(live)
        dialog.arm_button.setEnabled.assert_called_once_with(False)

    def test_replay_source_is_probed_at_opening_and_selection_only(self):
        dialog = self.stub_dialog()
        snapshot = Mock(return_value={'status': '等待进入游戏对局'})
        archived = {'map_id': 47, 'battle_id': 'round',
                    'replay': ((0., (10, 20, 30), 12.5, False), (.5, (15, 25, 35), 15, False))}
        source = Mock(return_value=archived)
        BattleMapDialog._set_snapshot_sources(dialog, snapshot, source)
        source.assert_called_once_with()
        snapshot.assert_not_called()

        dialog.refresh()
        dialog.refresh()
        source.assert_called_once_with()
        self.assertEqual(snapshot.call_count, 2)
        dialog.mode_tabs.currentIndex.return_value = 1
        with patch('macroflow.ui.qt.battle_map_dialog.QSignalBlocker', return_value=nullcontext()):
            BattleMapDialog._mode_changed(dialog, 1)
        self.assertEqual(source.call_count, 2)
        self.assertEqual(dialog._replay_snapshot, archived)
        dialog.replay_slider.setRange.assert_called_once_with(0, 500)

    def test_legacy_snapshot_provider_is_not_called_at_opening_probe(self):
        dialog = self.stub_dialog()
        snapshot = Mock(return_value={})
        BattleMapDialog._set_snapshot_sources(dialog, snapshot, None)
        snapshot.assert_not_called()
        dialog.refresh()
        snapshot.assert_called_once_with()
        dialog.mode_tabs.setTabEnabled.assert_called_once_with(1, False)

    def test_open_reuses_panel_and_releases_reference_when_destroyed(self):
        page = SimpleNamespace(context=Mock())
        window = Mock()
        with patch('macroflow.ui.qt.battle_map_dialog.BattleMapDialog', return_value=window) as create:
            PluginsPage._open_resident_plugin(page, 'battle_map')
            PluginsPage._open_resident_plugin(page, 'battle_map')
            create.assert_called_once()
            self.assertEqual(create.call_args.kwargs['replay_snapshot'], battle_map.replay_snapshot)
            self.assertIs(page._battle_map_window, window)
            self.assertEqual(window.show.call_count, 2)
            window.destroyed.connect.call_args.args[0]()
            self.assertIsNone(page._battle_map_window)

    def test_monitor_paces_reads_and_releases_reader_on_exit(self):
        stop = Mock()
        stop.is_set.return_value = False
        stop.wait.side_effect = (False, True)
        context = SimpleNamespace(_battle_map_stop=stop)
        with patch('macroflow.execution.ssjj_battle_map.battle_map') as state:
            state.poll.side_effect = (False, True)
            AppContext._run_battle_map_monitor(context)
            self.assertEqual(state.poll.call_count, 2)
            self.assertEqual([call.args for call in stop.wait.call_args_list], [(1,), (.25,)])
            state.close_reader.assert_called_once_with()
