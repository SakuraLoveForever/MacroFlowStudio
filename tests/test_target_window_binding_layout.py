"""Window binding status and actions without creating application widgets."""
from functools import partial
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from PySide6.QtCore import QEvent, Qt
from macroflow.ui.qt.pages import settings


class TargetWindowBindingLayoutTests(TestCase):
    def test_binding_status_expands_while_actions_keep_their_own_width(self):
        page = SimpleNamespace(context=SimpleNamespace(bound_window=None), _pick_window=Mock(),
                               _bind=Mock(), _check=Mock(), _locate_coordinate=Mock(),
                               _read_coordinates=Mock())
        with (patch.object(settings, 'Card') as card,
              patch.object(settings, 'QLabel'),
              patch.object(settings, 'QHBoxLayout') as horizontal,
              patch.object(settings, 'FlowLayout'),
              patch.object(settings, 'QWidget'),
              patch.object(settings, 'QPlainTextEdit'),
              patch.object(settings, '_WindowBindingLabel', create=True) as label,
              patch.object(settings, 'standard_button') as choose,
              patch.object(settings, 'ghost_button') as clear,
              patch('macroflow.ui.qt.inspection.WindowFinder')):
            result = settings.SettingsPage._build_window_card(page)
        card.assert_called_once_with('默认目标窗口', '脚本和工作流默认操作的窗口。', margins=4)
        self.assertIs(result, card.return_value)
        label.assert_called_once_with('未绑定窗口')
        self.assertEqual(horizontal.return_value.addWidget.call_args_list, [
            call(label.return_value, 1), call(choose.return_value), call(clear.return_value),
        ])
        clear.return_value.setEnabled.assert_called_once_with(False)
        choose.return_value.clicked.connect.assert_any_call(page._pick_window)

    def test_selecting_and_clearing_binding_updates_the_status_and_action(self):
        context = SimpleNamespace(bound_window=None, bound_title='完整的窗口标题')
        context.bind_window = Mock(side_effect=lambda info: setattr(context, 'bound_window', info))
        page = SimpleNamespace(context=context, bind_label=Mock(), clear_binding_button=Mock())
        page._refresh_window_label = partial(settings.SettingsPage._refresh_window_label, page)
        selected = {'title': context.bound_title}
        for info, title, enabled in ((selected, context.bound_title, True), (None, '未绑定窗口', False)):
            settings.SettingsPage._bind(page, info)
            page.bind_label.setText.assert_called_with(title)
            page.clear_binding_button.setEnabled.assert_called_with(enabled)
        self.assertEqual(context.bind_window.call_args_list, [call(selected), call(None)])

    def test_single_line_status_reelides_full_title_after_resize_and_font_change(self):
        label_type = getattr(settings, '_WindowBindingLabel', None)
        self.assertIsNotNone(label_type)
        full_title = '游戏窗口的完整标题' * 12
        target = Mock()
        target.contentsRect.return_value.width.return_value = 96
        target.fontMetrics.return_value.elidedText.return_value = '游戏窗口…'
        target._elide = partial(label_type._elide, target)
        with patch.object(settings.QLabel, 'setText') as rendered:
            label_type.setText(target, full_title)
            target.setAccessibleName.assert_called_once_with(full_title)
            target.fontMetrics.return_value.elidedText.assert_called_with(full_title, Qt.ElideRight, 96)
            rendered.assert_called_once_with(target, '游戏窗口…')
            target.setToolTip.assert_called_once_with(full_title)
            target.contentsRect.return_value.width.return_value = 240
            target.fontMetrics.return_value.elidedText.return_value = full_title
            with patch.object(settings.QLabel, 'resizeEvent'):
                label_type.resizeEvent(target, Mock())
            rendered.assert_called_with(target, full_title)
            target.setToolTip.assert_called_with('')
            target.contentsRect.return_value.width.return_value = 110
            with patch.object(settings.QLabel, 'changeEvent'):
                label_type.changeEvent(target, QEvent(QEvent.FontChange))
            target.fontMetrics.return_value.elidedText.assert_called_with(full_title, Qt.ElideRight, 110)

    def test_explicit_title_line_breaks_stay_on_the_same_display_line(self):
        target = Mock(_full_text='游戏大厅\r\n当前账号\n冒险')
        target.contentsRect.return_value.width.return_value = 300
        target.fontMetrics.return_value.elidedText.return_value = '游戏大厅 当前账号 冒险'
        with patch.object(settings.QLabel, 'setText') as rendered:
            settings._WindowBindingLabel._elide(target)
        target.fontMetrics.return_value.elidedText.assert_called_once_with(
            '游戏大厅 当前账号 冒险', Qt.ElideRight, 300)
        rendered.assert_called_once_with(target, '游戏大厅 当前账号 冒险')
        target.setToolTip.assert_called_once_with('游戏大厅\r\n当前账号\n冒险')
