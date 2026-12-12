"""HUD, room selection and loading visibility checks without windows or input."""
import copy
import inspect
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QAbstractAnimation, QRect

from macroflow.execution.adventure_plugin import AdventureRoomPlugin
from macroflow.execution.adventure_rooms import RoomPolicy, RoomSession
from macroflow.ui.qt import execution_mini, theme
from macroflow.ui.qt.execution_mini import ExecutionMiniWindow, HEIGHT, WIDTH
from tests.test_adventure_rooms import catalog, player, room


class ExecutionMiniContentTests(unittest.TestCase):
    def test_content_updates_never_change_the_saved_anchor_or_dimensions(self):
        anchor = QRect(-600, 700, WIDTH, HEIGHT)
        window = SimpleNamespace(
            _content=dict(title='', step='', detail='', tooltip=''),
            _refresh_content=Mock(), _anchor=QRect(anchor), _collapsed=False, _recording=False,
            _map_expanded=False,
            _expanded_height=lambda: HEIGHT, _edge_tab=Mock(return_value=None),
            _corner_rect=lambda: QRect(anchor), geometry=lambda: QRect(anchor),
            _transition=Mock(**{'state.return_value': QAbstractAnimation.Stopped}),
            _place=Mock(), winId=lambda: 1,
        )
        with patch.object(execution_mini, 'set_rounded_window'):
            for text in ('短消息', '很长的执行状态\n' * 1000):
                ExecutionMiniWindow.update_action(window, text)
                window._place.assert_not_called()
                self.assertEqual(window._anchor, anchor)
                ExecutionMiniWindow._check_display_geometry(window)
                self.assertEqual(window._anchor, anchor)
                window._place.assert_not_called()
        self.assertEqual(ExecutionMiniWindow._expanded_height(window), HEIGHT)

    def test_hud_is_capturable(self):
        self.assertNotIn('exclude_window_from_capture', inspect.getsource(ExecutionMiniWindow.show_for))

    def test_checkboxes_and_checkable_lists_share_accent_fill_and_white_tick(self):
        for selector in ('QCheckBox::indicator:checked', 'QRadioButton::indicator:checked',
                         'QListView::indicator:checked', 'QTreeView::indicator:checked',
                         'QTableView::indicator:checked'):
            with self.subTest(selector=selector):
                rule = theme.STYLESHEET.split(selector, 1)[1].split('{', 1)[1].split('}', 1)[0]
                self.assertIn(theme.PALETTE.accent_button, rule)
                self.assertIn('check.svg', rule)
        self.assertIn('stroke="#fff"', theme.asset_path('check.svg').read_text(encoding='utf-8'))


class GlobalRoomPriorityTests(unittest.TestCase):
    def test_join_request_targets_the_best_room_in_the_first_priority_chapter(self):
        data = catalog()
        data['difficulties']['26']['multiples'] = [
            {'id': 500, 'ordinal': 2, 'multipleCost': 3},
            {'id': 501, 'ordinal': 3, 'multipleCost': 5},
        ]
        rows = [room('1'), dict(room('2', 26), multipleId=500),
                dict(room('3', 26), multipleId=501, isTeamMember=True, ownerTeamName='同队'),
                dict(room('4', 26), multipleId=501, isPswRoom=True)]
        for chapters in ([1, 2], [2, 1]):
            with self.subTest(chapters=chapters):
                session = RoomSession(RoomPolicy(data))
                session.start(chapters)
                session.player, session.guild = player(), '同队'
                session.rooms = {row['roomId']: row for row in rows}
                session.rooms_ready = session.team_known = True
                diff, multiple, target, method = ((16, 2, '1', 'joinRpgRoom') if chapters[0] == 1
                                                  else (26, 501, '3', 'joinRpgRestrictionRoom'))
                self.assertEqual(session.next_request(0), ('rpg', 'createMultipleRpgTeam', [diff, multiple]))
                session.receive({'functionName': 'callbackCreateRpgTeam',
                                 'parameters': [1, {'rpgGameDifficultyId': diff, 'multipleId': multiple}]})
                self.assertEqual(session.next_request(1), ('rpg', method, [target, '']))

    def test_chapter_priority_precedes_difficulty_but_keeps_within_chapter_ranking(self):
        data = catalog()
        data['difficulties']['19']['chapter_id'] = 2
        data['difficulties']['19']['map_type'] = 1
        candidates = [room('1'), dict(room('2'), multipleId=99), room('3', 19)]
        for chapters in ([1, 2], [2, 1]):
            with self.subTest(chapters=chapters):
                actual = RoomPolicy(data).candidates(candidates, chapters, player(), '')
                self.assertEqual([candidate['roomId'] for candidate in actual],
                                 ['2', '1', '3'] if chapters[0] == 1 else ['3', '2', '1'])

    def test_chapter_priority_precedes_multipliers_and_ineligible_rooms_are_skipped(self):
        data = catalog()
        data['difficulties']['26']['multiples'] = [
            {'id': 500, 'ordinal': 2, 'multipleCost': 3},
            {'id': 501, 'ordinal': 3, 'multipleCost': 5},
        ]
        data['difficulties']['36'] = dict(copy.deepcopy(data['difficulties']['26']),
                                             id=36, chapter_id=1)
        data['multiple_unlock_nodes'].append({
            'id': 10, 'mapId': 1, 'lmtNodeList': '7', 'difficulty_multiples': {'36': 500},
        })
        rows = [dict(room('1', 26), multipleId=1), dict(room('2', 36), multipleId=500),
                dict(room('3', 26), multipleId=501, isTeamMember=True, ownerTeamName='同队')]
        policy = RoomPolicy(data)
        actual = policy.candidates(rows, [1, 2], player(), '同队')
        self.assertEqual([candidate['roomId'] for candidate in actual], ['2', '3', '1'])
        for fields in ({'isPswRoom': True}, {'bonus': 1001}, {'rpgLevel': 101},
                       {'ownerTeamName': '其他战队'}):
            with self.subTest(fields=fields):
                changed = [*rows[:2], dict(rows[2], **fields)]
                self.assertEqual([candidate['roomId'] for candidate in
                                  policy.candidates(changed, [1, 2], player(), '同队')], ['2', '1'])
        limited = dict(player(), challengeNumRecord={'11': 7})
        self.assertEqual([candidate['roomId'] for candidate in
                          policy.candidates(rows, [1, 2], limited, '同队')], ['2', '1'])


class LoadingVisibilityTests(unittest.TestCase):
    def plugin(self):
        return SimpleNamespace(private_desktop=False, hide_after_battle=True,
                               recovery=SimpleNamespace(page='battle_loading', directory='E:/game',
                                                        root=Mock(), desktop=None),
                               session=SimpleNamespace(phase='idle'), bridge=SimpleNamespace(rpg_socket=None),
                               room_only=True, entry_after_restart=False,
                               entry=SimpleNamespace(ready=False), last_minimize=-1000)

    def test_hiding_begins_during_join_and_loading_without_waiting_for_battle_loaded(self):
        for page in ('joining', 'battle_loading', 'battle'):
            plugin = self.plugin()
            plugin.recovery.page = page
            with self.subTest(page=page), patch(
                    'macroflow.execution.adventure_plugin.minimize_game_windows') as minimize:
                AdventureRoomPlugin._keep_game_minimized(plugin, 100)
                minimize.assert_called_once_with(plugin.recovery.root, plugin.recovery.directory)

    def test_loading_windows_are_checked_before_the_previous_two_second_interval(self):
        plugin = self.plugin()
        with patch('macroflow.execution.adventure_plugin.minimize_game_windows') as minimize:
            AdventureRoomPlugin._keep_game_minimized(plugin, 100)
            AdventureRoomPlugin._keep_game_minimized(plugin, 100.1)
            self.assertEqual(minimize.call_count, 1)
            AdventureRoomPlugin._keep_game_minimized(plugin, 100.3)
            self.assertEqual(minimize.call_count, 2)

    def test_loading_hides_even_when_the_restart_entry_has_not_reported_ready(self):
        plugin = self.plugin()
        plugin.entry_after_restart = True
        with patch('macroflow.execution.adventure_plugin.minimize_game_windows') as minimize:
            AdventureRoomPlugin._keep_game_minimized(plugin, 100)
        minimize.assert_called_once()

    def test_opt_out_and_unfinished_lobby_entry_do_not_hide_the_window(self):
        plugin = self.plugin()
        with patch('macroflow.execution.adventure_plugin.minimize_game_windows') as minimize:
            plugin.hide_after_battle = False
            AdventureRoomPlugin._keep_game_minimized(plugin, 100)
            plugin.hide_after_battle = True
            plugin.recovery.page = 'adventure'
            AdventureRoomPlugin._keep_game_minimized(plugin, 100)
            plugin.private_desktop = True
            plugin.entry_after_restart = True
            AdventureRoomPlugin._keep_game_minimized(plugin, 100)
        minimize.assert_not_called()


if __name__ == '__main__':
    unittest.main()
