"""Settings height allocation without creating Qt widgets or an application."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from macroflow.ui.qt.pages.settings import SettingsPage
from macroflow.ui.qt.widgets import AdaptiveCards


class SettingsHeightTests(unittest.TestCase):
    def test_hotkey_refresh_does_not_reapply_a_fixed_height(self):
        table = Mock()
        page = SimpleNamespace(context=SimpleNamespace(hotkey_bindings=[]), hotkey_table=table)
        for count in (0, 2, 20):
            page.context.hotkey_bindings = [{'key': 'J', 'script': 'task.json'}] * count
            SettingsPage._refresh_hotkey_summary(page)
            self.assertEqual(table.setRowCount.call_args.args, (count,))
        table.setFixedHeight.assert_not_called()

    def test_hotkey_table_has_a_minimum_but_can_expand(self):
        page = SimpleNamespace(_configure_hotkeys=Mock())
        with patch('macroflow.ui.qt.pages.settings.Card') as card_type, \
                patch('macroflow.ui.qt.pages.settings._setting_row'), \
                patch('macroflow.ui.qt.pages.settings.QTableWidget') as table_type, \
                patch('macroflow.ui.qt.pages.settings.primary_button'):
            SettingsPage._build_hotkey_card(page)
        table_type.return_value.setMinimumHeight.assert_called_once_with(126)
        card_type.return_value.add.assert_called_once_with(table_type.return_value, 1)

    def test_settings_categories_keep_directories_without_the_notes_card(self):
        builders = {name: Mock() for name in ('recording', 'execution', 'window',
                                             'resolution', 'hotkey', 'directories', 'notes',
                                             'coordinates', 'new_defaults', 'private_desktop')}
        page = SimpleNamespace(categories=Mock(), _add_category=Mock())
        for name, builder in builders.items():
            setattr(page, f'_build_{name}_card', builder)
        SettingsPage._populate_categories(page)
        card = {name: builder.return_value for name, builder in builders.items()}
        self.assertEqual(page._add_category.call_args_list, [
            call('录制与显示', card['recording']),
            call('执行行为', card['execution']),
            call('目标窗口', card['window'], card['resolution']),
            call('快捷键', card['hotkey'], expand=True),
            call('目录与说明', card['directories']),
            call('坐标记录', card['coordinates']),
            call('新建默认值', card['new_defaults']),
            call('私有桌面', card['private_desktop']),
        ])
        builders.pop('notes').assert_not_called()
        for builder in builders.values():
            builder.assert_called_once_with()
        page.categories.navigation.setCurrentRow.assert_called_once_with(0)

    def test_hotkey_chooser_accepts_python_and_action_scripts(self):
        paths = [SimpleNamespace(kind='script', path='entry.py'),
                 SimpleNamespace(kind='script', path='recording.json'),
                 SimpleNamespace(kind='workflow', path='workflow.json')]
        page = SimpleNamespace(context=SimpleNamespace(library=paths))
        self.assertEqual(SettingsPage._scripts(page), paths[:2])

    def test_coordinate_card_connects_the_actions_and_updates_from_saved_data(self):
        recorder = Mock(active=False, path=None, last_position=None)
        page = SimpleNamespace(context=Mock(coordinate_recorder=recorder), notice=Mock())
        page._refresh_coordinate_recording = lambda: SettingsPage._refresh_coordinate_recording(page)
        page._open_coordinate_directory = lambda: SettingsPage._open_coordinate_directory(page)
        with (patch('macroflow.ui.qt.pages.settings.Card'),
              patch('macroflow.ui.qt.pages.settings._setting_row'),
              patch('macroflow.ui.qt.pages.settings.QHBoxLayout'),
              patch('macroflow.ui.qt.pages.settings.QLabel', side_effect=lambda *_args: Mock()),
              patch('macroflow.ui.qt.pages.settings.primary_button') as toggle,
              patch('macroflow.ui.qt.pages.settings.standard_button') as open_directory):
            SettingsPage._build_coordinates_card(page)
        toggle.assert_called_once_with('开始记录', page.context.toggle_coordinate_recording)
        open_directory.assert_called_once_with('打开输出文件夹', page._open_coordinate_directory)
        page.coordinate_toggle.setText.assert_called_with('开始记录')
        page.coordinate_status.setText.assert_called_with('未开始')
        page.coordinate_file.setText.assert_called_with('开始记录后，首次保存会创建 TXT')
        recorder.active = True
        recorder.count = 2
        recorder.path = SimpleNamespace(name='47_20261114_193012.txt')
        recorder.last_position = (6091, 5549, 970)
        page._refresh_coordinate_recording()
        page.coordinate_toggle.setText.assert_called_with('停止记录')
        page.coordinate_status.setText.assert_called_with('记录中 · 已保存 2 点')
        page.coordinate_file.setText.assert_called_with('47_20261114_193012.txt')
        page.coordinate_last.setText.assert_called_with('6091, 5549, 970')
        page._open_coordinate_directory()
        recorder.open_directory.assert_called_once_with()

    def test_expanding_card_receives_column_surplus_in_wide_and_narrow_layouts(self):
        cards = []
        for height in (100, 80, 100):
            card = Mock()
            card.minimumSizeHint.return_value.width.return_value = 100
            card.hasHeightForWidth.return_value = False
            card.sizeHint.return_value.height.return_value = height
            card.minimumHeight.return_value = 0
            cards.append(card)
        columns = [Mock(), Mock()]
        for column in columns:
            column.layout.return_value.count.return_value = 0
        canvas = SimpleNamespace(cards=cards, expanding_cards=[cards[2]],
                                 minimum_column_width=400, columns=columns,
                                 column_count=0, _placements=[])
        for width, count in ((1000, 2), (700, 1), (1000, 2)):
            for column in columns:
                column.layout.return_value.reset_mock()
            AdaptiveCards._reflow(canvas, width)
            self.assertEqual(canvas.column_count, count)
            for index, column in enumerate(columns[:count]):
                expanding = canvas._placements[2] == index
                column.layout.return_value.addStretch.assert_called_once_with(0 if expanding else 1)
                for call in column.layout.return_value.addWidget.call_args_list:
                    card = call.args[0]
                    stretch = call.args[1] if len(call.args) > 1 else 0
                    self.assertEqual(stretch, 1 if card is cards[2] else 0)
        canvas.expanding_cards = []
        canvas.column_count = 0
        for column in columns:
            column.layout.return_value.reset_mock()
        AdaptiveCards._reflow(canvas, 1000)
        for column in columns:
            column.layout.return_value.addStretch.assert_called_once_with(1)
            self.assertTrue(all(call.args[1] == 0
                                for call in column.layout.return_value.addWidget.call_args_list))


if __name__ == '__main__':
    unittest.main()
