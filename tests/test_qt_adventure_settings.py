"""Hidden widget contract checks; no application window is shown or operated."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QCloseEvent, QResizeEvent
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QSpinBox
from shiboken6 import isValid

from macroflow.execution.adventure_plugin import current_adventure_config, save_selection
from macroflow.ui.qt.adventure_settings import AdventureDesktopFields, AdventureRoomRules
from macroflow.ui.qt.adventure_dialog import AdventureRoomWindow, open_adventure_window
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.theme import apply_font_scale
from macroflow.ui.qt.widgets import Card
from tests.test_qt_adventure_admission import context as make_adventure_context


class AdventureDesktopModeLogicTests(unittest.TestCase):
    def test_mode_switch_updates_visibility_without_resetting_minimize_setting(self):
        desktop = SimpleNamespace(mode_combo=Mock(), hide_after_battle=Mock(), private_hint=Mock())
        desktop.hide_after_battle.isChecked.return_value = True
        for private in (False, True, False):
            desktop.mode_combo.currentData.return_value = private
            AdventureDesktopFields._sync_mode(desktop)
            desktop.hide_after_battle.setVisible.assert_called_with(not private)
            desktop.private_hint.setVisible.assert_called_with(private)
            self.assertEqual(AdventureDesktopFields.config(desktop),
                             {'private_desktop': private, 'hide_after_battle': True})
        desktop.hide_after_battle.setChecked.assert_not_called()


class AdventureDesktopSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / 'adventure.json'
        self.enterContext(patch('macroflow.execution.adventure_plugin.selection_path', return_value=self.path))

    def test_stale_window_preserves_externally_updated_room_time(self):
        for action in ('close', 'edit another setting', 'start', 'edit room time'):
            with self.subTest(action=action):
                context = SimpleNamespace(adventure_plugin=None, _append_log=Mock(),
                                          start_standalone_adventure=Mock())
                save_selection([1], [1], stay_minutes=1, stall_seconds=60)
                window = AdventureRoomWindow(context)
                self.addCleanup(window._timer.stop)
                self.assertFalse(window.isVisible())
                self.assertEqual(window.room_rules.stay_minutes_spin.value(), 1)
                save_selection([1, 2], [2], stay_minutes=8, stall_seconds=60)

                if action == 'close':
                    saved = self.path.read_bytes()
                    window.closeEvent(QCloseEvent())
                    self.assertEqual(self.path.read_bytes(), saved)
                elif action == 'edit another setting':
                    window.room_rules.peer_level_spin.setValue(70)
                    self.assertEqual(current_adventure_config(strict=True)['min_peer_level'], 70)
                elif action == 'start':
                    with patch('macroflow.ui.qt.adventure_dialog.get_plugin_settings',
                               return_value={'server_id': 1}):
                        window.start()
                    call = context.start_standalone_adventure.call_args
                    self.assertEqual(call.args[0], [2])
                    self.assertEqual(call.kwargs['stay_minutes'], 8)
                else:
                    window.room_rules.stay_minutes_spin.setValue(9)

                current = current_adventure_config(strict=True)
                self.assertEqual(current['stay_minutes'], 9 if action == 'edit room time' else 8)
                self.assertEqual(current['stall_seconds'], 60)
                self.assertEqual(current['chapters'], [2])

    def test_reopened_window_loads_current_values_and_can_restore_original_room_time(self):
        active = Mock()
        active.snapshot.return_value = {'running': True, 'status': '等待战斗'}
        context = SimpleNamespace(adventure_plugin=None, playback=SimpleNamespace(_adventure_plugin=active))
        self.enterContext(patch.multiple(AdventureRoomWindow, show=Mock(), raise_=Mock(), activateWindow=Mock()))
        save_selection([1], [1], stay_minutes=1, stall_seconds=40)
        original = open_adventure_window(context)
        self.addCleanup(original._timer.stop)
        self.assertEqual(original.room_rules.stay_minutes_spin.value(), 1)
        save_selection([1], [1], stay_minutes=8, stall_seconds=60)
        original.closeEvent(QCloseEvent())
        active.stop.assert_not_called()

        reopened = open_adventure_window(context)
        self.addCleanup(reopened._timer.stop)
        self.assertEqual(reopened.room_rules.stay_minutes_spin.value(), 8)
        self.assertEqual(reopened.stall_seconds.value(), 60)
        reopened.room_rules.stay_minutes_spin.setValue(1)
        current = current_adventure_config(strict=True)
        self.assertEqual((current['stay_minutes'], current['stall_seconds']), (1, 60))

    def test_reject_disposes_once_and_reopening_reads_saved_values(self):
        active = Mock()
        active.snapshot.return_value = {'running': True, 'status': '等待战斗'}
        context = SimpleNamespace(adventure_plugin=None, playback=SimpleNamespace(_adventure_plugin=active))
        self.enterContext(patch.multiple(AdventureRoomWindow, show=Mock(), raise_=Mock(), activateWindow=Mock()))
        save_selection([1], [1], stay_minutes=1, stall_seconds=40)
        original = open_adventure_window(context)
        original._persist = Mock(wraps=original._persist)
        original.dispose_panel = Mock(wraps=original.dispose_panel)
        save_selection([1], [1], stay_minutes=8, stall_seconds=60)
        original.reject()
        original.reject()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

        self.assertIsNone(context.adventure_window)
        self.assertFalse(isValid(original))
        original._persist.assert_called_once_with()
        original.dispose_panel.assert_called_once_with()
        active.stop.assert_not_called()
        reopened = open_adventure_window(context)
        self.addCleanup(reopened._timer.stop)
        self.assertEqual(reopened.room_rules.stay_minutes_spin.value(), 8)
        self.assertEqual(reopened.stall_seconds.value(), 60)

    def test_room_filters_belong_to_advanced_and_footer_stays_outside_pages(self):
        window = AdventureRoomWindow(SimpleNamespace(adventure_plugin=None))
        self.addCleanup(window._timer.stop)
        chapters = window.tabs.widget(0).widget()
        advanced = window.tabs.widget(1).widget()
        self.assertFalse(window.isVisible())
        self.assertEqual(window.height(), min(443, window.screen().availableGeometry().height() - 80))
        self.assertFalse(window.findChild(QLabel, 'DialogTitle').isHidden())
        self.assertEqual([card.title_label.text() for card in advanced.findChildren(Card)],
                         ['进房条件', '客户端恢复', '后台显示'])
        self.assertEqual(window.fields.chapter_list.topLevelItemCount(), 11)
        self.assertFalse(chapters.findChildren(QSpinBox))
        self.assertTrue({10080, 10000}.issubset({spin.maximum() for spin in advanced.findChildren(QSpinBox)}))
        self.assertFalse(window.tabs.isAncestorOf(window.stop_button))

    def test_status_page_shows_metrics_and_preserves_recovery_details(self):
        plugin = Mock()
        plugin.snapshot.return_value = {
            'running': True, 'connected': True, 'room_count': 101, 'restart_count': 2,
            'page_label': '冒险大厅', 'status': '等待进房确认', 'remaining_seconds': 181,
            'private_desktop': True, 'game_desktop': True, 'paused': True,
            'settlement': '额外战报', 'recovery_error': '恢复提示', 'login_cache_status': '缓存提示',
        }
        window = AdventureRoomWindow(SimpleNamespace(adventure_plugin=plugin))
        self.addCleanup(window._timer.stop)
        page = window.tabs.widget(2).widget()
        labels = {label.text() for label in page.findChildren(QLabel)}
        self.assertTrue({'已连接', '101 间', '2 次', '冒险大厅', '等待进房确认'} <= labels, labels)
        detail = '\n'.join(labels)
        for message in ('03:01', '暂停', 'F7', '额外战报', '恢复提示', '缓存提示'):
            self.assertIn(message, detail)

    def test_native_default_and_mode_roundtrip(self):
        fields = AdventureDesktopFields()
        self.assertIsInstance(fields.mode_combo, QComboBox)
        self.assertEqual([fields.mode_combo.itemText(i) for i in range(fields.mode_combo.count())],
                         ['原生桌面', '私有桌面'])
        self.assertEqual(fields.config(), {'private_desktop': False, 'hide_after_battle': False})
        self.assertTrue(fields.private_hint.isHidden())
        fields.hide_after_battle.setChecked(True)
        fields.mode_combo.setCurrentIndex(1)
        self.assertTrue(fields.hide_after_battle.isHidden())
        self.assertFalse(fields.private_hint.isHidden())
        saved = fields.config()
        restored = AdventureDesktopFields(saved)
        self.assertEqual(restored.config(), saved)
        self.assertTrue(restored.hide_after_battle.isHidden())
        restored.mode_combo.setCurrentIndex(0)
        self.assertFalse(restored.hide_after_battle.isHidden())
        self.assertEqual(restored.config(), {'private_desktop': False, 'hide_after_battle': True})

    def test_advanced_filters_keep_disabled_thresholds_and_units(self):
        rules = AdventureRoomRules({'stay_minutes': 7, 'min_peer_level': 72, 'min_peer_vip': 13,
                                    'peer_level_enabled': False, 'peer_vip_enabled': False})
        self.assertFalse(rules.peer_level_spin.isEnabled())
        self.assertFalse(rules.peer_vip_spin.isEnabled())
        self.assertEqual(rules.stay_minutes_spin.text(), '7')
        self.assertEqual(rules.peer_level_spin.text(), '72')
        self.assertEqual(next(label.text() for label in rules.findChildren(QLabel)
                              if label.buddy() is rules.stay_minutes_spin), '房间最长停留')
        for row, unit in enumerate(('分钟', '级')):
            self.assertEqual(rules.layout().itemAtPosition(row, 2).widget().text(), unit)
        self.assertEqual(rules.config(), {'stay_minutes': 7, 'min_peer_level': 72, 'min_peer_vip': 13,
                                         'peer_level_enabled': False, 'peer_vip_enabled': False})

    def test_advanced_fields_fit_maximum_values_at_supported_font_scales(self):
        rules = AdventureRoomRules({})
        self.addCleanup(apply_font_scale, self.app, 100)
        for scale in (90, 100, 110):
            apply_font_scale(self.app, scale)
            rules.ensurePolished()
            rules.layout().setGeometry(rules.rect())
            for spin in rules.findChildren(QSpinBox):
                with self.subTest(scale=scale, maximum=spin.maximum()):
                    self.app.sendEvent(spin, QResizeEvent(spin.size(), spin.size()))
                    spin.setValue(spin.maximum())
                    editor = spin.lineEdit()
                    self.assertTrue(editor.text().isdecimal())
                    self.assertGreaterEqual(editor.contentsRect().width(),
                                            editor.fontMetrics().horizontalAdvance(editor.text()) + 4)

    def test_standalone_explicit_pause_survives_idle_playback_sync_and_tick(self):
        context = make_adventure_context()
        context.start_standalone_adventure = MethodType(AppContext.start_standalone_adventure, context)
        save_selection([1], [1])
        with patch('macroflow.execution.adventure_plugin.threading.Thread'):
            window = AdventureRoomWindow(context)
            window.start()
        plugin = context.adventure_plugin
        self.assertIsNotNone(plugin)
        plugin.session = plugin.restart_requested
        plugin.restart_requested = None
        plugin._observe_page = Mock()
        # Same explicit state change used by F8 when only adventure is running.
        plugin.set_paused(True)
        plugin._sync_pause()
        plugin.tick(100)
        self.assertTrue(plugin.paused)
        plugin._observe_page.assert_not_called()
        plugin.set_paused(False)
        plugin._sync_pause()
        self.assertFalse(plugin.paused)
        window._timer.stop()

    def test_standalone_uses_independent_cold_start_region(self):
        context = SimpleNamespace(adventure_plugin=None, start_standalone_adventure=Mock())
        save_selection([1], [1], server_id=1)
        with patch('macroflow.ui.qt.adventure_dialog.get_plugin_settings',
                   return_value={'server_id': 12}) as settings:
            window = AdventureRoomWindow(context)
            self.addCleanup(window._timer.stop)
            window.start()
        settings.assert_called_once_with('game_server')
        self.assertEqual(context.start_standalone_adventure.call_args.kwargs['server_id'], 12)
        self.assertTrue(context.start_standalone_adventure.call_args.kwargs['prefer_current_server'])
        self.assertEqual(current_adventure_config(strict=True)['server_id'], 1)

    def test_closing_standalone_window_saves_settings_and_stops_its_plugin(self):
        plugin = Mock()
        plugin.snapshot.return_value = {'running': False, 'status': 'ready'}
        context = SimpleNamespace(adventure_plugin=plugin, _append_log=Mock())
        window = AdventureRoomWindow(context)
        window.desktop_fields.hide_after_battle.setChecked(True)
        window.closeEvent(QCloseEvent())
        plugin.stop.assert_called_once()
        saved = current_adventure_config(strict=True)
        self.assertTrue(saved['hide_after_battle'])
        self.assertFalse(saved['private_desktop'])
