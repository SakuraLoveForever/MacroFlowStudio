"""Offscreen contracts for the resident Rift panel."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest
from types import SimpleNamespace
from unittest.mock import Mock


class RiftPanelTests(unittest.TestCase):
    def test_standalone_rift_uses_the_private_backend(self):
        from threading import Lock
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        from macroflow.ui.qt.context import AppContext

        context = SimpleNamespace(_adventure_start_lock=Lock(), adventure_plugin=None,
                                  playback=SimpleNamespace(running=False, _adventure_plugin=None),
                                  _pending_workflow_restart=0, recovery=SimpleNamespace(phase='idle'),
                                  close_lobby_rewards=Mock(), log=Mock())
        start = Mock()
        with (patch('macroflow.execution.ssjj_private_rift_plugin.PrivateRiftRoomPlugin') as private,
              patch('macroflow.execution.ssjj_rift_plugin.RiftRoomPlugin') as legacy):
            AppContext._start_standalone_room_job(context, start, rift=True)

        legacy.assert_not_called()
        private.assert_called_once()
        self.assertIs(context.adventure_plugin, private.return_value)
        start.assert_called_once_with(private.return_value)

    def test_chapter_test_uses_only_that_chapters_wait_without_saving_preferences(self):
        from macroflow.ui.qt.ssjj_rift_dialog import RiftNavigationWindow

        preferences = {'chapters': {'12600': {'enabled': False, 'difficulty_ids': []}}}
        context = SimpleNamespace(settings={'ssjj_rift': preferences}, save_settings=Mock(),
                                  start_standalone_rift=Mock())
        panel = SimpleNamespace(
            context=context, _error='', refresh=Mock(),
            chapter_pages={12600: SimpleNamespace(stay_minutes=Mock(value=Mock(return_value=23)))},
        )

        RiftNavigationWindow.start_test(panel, 12600)

        context.start_standalone_rift.assert_called_once_with(
            None, chapter_minutes={12600: 23}, test_chapter=12600)
        self.assertIs(context.settings['ssjj_rift'], preferences)
        context.save_settings.assert_not_called()
        panel.refresh.assert_called_once_with()

    def test_chapter_test_progress_keeps_navigation_and_pause_status(self):
        from macroflow.ui.qt.ssjj_rift_dialog import rift_status

        progress = '测试中 · 2 / 6 · 龙岭迷窟5'
        plugin = SimpleNamespace(snapshot=Mock(return_value={'test_progress': progress, 'status': '就绪'}))
        self.assertEqual(rift_status(plugin), progress)
        plugin.snapshot.return_value['navigation_status'] = '正在返厅'
        self.assertEqual(rift_status(plugin), f'{progress} · 正在返厅')
        plugin.snapshot.return_value['paused'] = True
        self.assertEqual(rift_status(plugin), '已暂停 · F8 继续')

    def test_panel_saves_base_stages_and_close_leaves_automation_running(self):
        code = textwrap.dedent('''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication, QLabel, QPushButton
            from macroflow.ui.qt.pages.plugins import PluginsPage
            from macroflow.ui.qt.ssjj_rift_dialog import RiftNavigationWindow
            from macroflow.ui.qt.theme import install_combo_wheel_guard

            app = QApplication([])
            install_combo_wheel_guard(app)
            entries = [(i, '05:28:13', '信息', f'记录 {i}') for i in range(1, 51)]
            plugin = SimpleNamespace(running=False, snapshot=Mock(return_value={'status': '就绪'}), stop=Mock(),
                                     log_entries=lambda: tuple(entries))
            context = SimpleNamespace(settings={}, save_settings=Mock(), rift_plugin=plugin,
                                      start_standalone_rift=Mock(), ssjj_rift_window=None)
            panel = RiftNavigationWindow(context)
            context.ssjj_rift_window = panel
            assert panel.windowTitle() == '次元裂隙'
            assert panel.width() == 732 and 534 <= panel.height() <= 554
            assert not panel.findChild(QLabel, 'DialogTitle').isHidden()
            assert [panel.tabs.tabText(i) for i in range(panel.tabs.count())] == ['星际漫游', '龙岭迷窟', '运行状态', '运行日志']
            panel.tabs.setCurrentWidget(panel.log_page)
            assert panel.log_table.item(0, 0).text() == '05:28:13'
            assert panel.log_table.item(0, 1).text() == '信息'
            assert panel.log_table.item(49, 2).text() == '记录 50'
            panel.log_table.resize(542, 335)
            panel.log_table.doItemsLayout()
            bar = panel.log_table.verticalScrollBar()
            assert bar.maximum() > 8
            bar.setValue(8)
            del entries[:3]
            entries.append((51, '05:28:14', '重试', '正在重新读取本局状态'))
            panel.refresh()
            assert bar.value() == 5
            assert panel.log_table.item(47, 2).text() == '正在重新读取本局状态'
            bar.setValue(bar.maximum())
            entries.append((52, '05:28:15', '成功', '本局胜利'))
            panel.refresh()
            assert bar.value() == bar.maximum()
            panel.tabs.setCurrentIndex(0)
            star, dragon = panel.chapter_pages.values()
            assert [star.stage_table.item(row, 0).text() for row in range(6)] == [
                '能源核心', '通讯室', '货仓', '中控室', '机库', '舰长室']
            assert [dragon.stage_table.item(row, 0).text() for row in range(6)] == [
                f'龙岭迷窟{row}' for row in range(1, 7)]
            for chapter in (star, dragon):
                table = chapter.stage_table
                assert [table.horizontalHeaderItem(i).text() for i in range(table.columnCount())] == [
                    '关卡', '剩余挑战次数', '地图与路线']
            assert star.stage_table.item(0, 1).text() == dragon.stage_table.item(0, 1).text() == '待同步'
            plugin.snapshot.return_value = {'status': '就绪', 'remaining_by_map': {126001: 8, 121106: 0}}
            context.save_settings.reset_mock()
            panel.refresh()
            assert star.stage_table.item(0, 1).text() == '8 / 10'
            assert dragon.stage_table.item(0, 1).text() == '0 / 5'
            context.save_settings.assert_not_called()
            plugin.snapshot.return_value = {'status': '就绪'}
            panel.refresh()
            assert star.stage_table.item(0, 1).text() == dragon.stage_table.item(0, 1).text() == '待同步'
            assert star.chapter_enabled.isChecked() and dragon.chapter_enabled.isChecked()
            assert len(star.difficulty_ids()) == 6 and len(dragon.difficulty_ids()) == 6
            assert star.stay_minutes.value() == dragon.stay_minutes.value() == 15
            panel.start_button.click()
            context.start_standalone_rift.assert_called_once_with(
                star.difficulty_ids() + dragon.difficulty_ids(), chapter_minutes={12600: 15, 12110: 15})
            context.start_standalone_rift.reset_mock()
            spin = star.stay_minutes
            unit, = [label for label in star.findChildren(QLabel) if label.text() == '单局等待（分钟）']
            assert spin.prefix() == spin.suffix() == '' and spin.width() == 62
            assert unit.parentWidget() is spin.parentWidget()
            unit.parentWidget().layout().activate()
            assert unit.x() + unit.width() <= spin.x()
            spin.ensurePolished()
            editor = spin.lineEdit()
            for text in ('+15', ' 15', '15 ', '15.5', '15a', '15 分钟', '61'):
                spin.selectAll()
                editor.insert(text)
                assert editor.text() == '15', (text, editor.text())
            spin.selectAll()
            editor.insert('20')
            assert spin.value() == 20 and dragon.stay_minutes.value() == 15 and editor.text() == '20'
            assert panel.stop_button.objectName() == 'Danger'
            assert not panel.stop_button.isEnabled() and panel.stop_button.isHidden()
            dragon.chapter_enabled.setChecked(False)
            assert not dragon.stage_table.item(0, 0).flags() & Qt.ItemIsUserCheckable
            assert dragon.stage_table.cellWidget(0, 2).findChild(QPushButton).isEnabled()
            assert not dragon.clear_button.isEnabled()
            assert dragon.stay_minutes.isEnabled() and len(dragon.difficulty_ids()) == 6
            star.clear_button.click()
            assert not panel.start_button.isEnabled()
            assert star.test_button.isEnabled() and dragon.test_button.isEnabled()
            context.save_settings.reset_mock()
            star.test_button.click()
            dragon.test_button.click()
            assert [call.kwargs for call in context.start_standalone_rift.call_args_list] == [
                {'chapter_minutes': {12600: 20}, 'test_chapter': 12600},
                {'chapter_minutes': {12110: 15}, 'test_chapter': 12110},
            ]
            context.save_settings.assert_not_called()
            context.start_standalone_rift.reset_mock()
            assert context.settings['ssjj_rift']['chapters']['12600']['difficulty_ids'] == []
            star.stage_table.item(1, 0).setCheckState(Qt.Checked)
            dragon.stay_minutes.setValue(45)
            assert star.stay_minutes.value() == 20
            options = context.settings['ssjj_rift']
            assert 'stay_minutes' not in options
            assert options['chapters']['12600'] == {'enabled': True, 'difficulty_ids': [1260021], 'stay_minutes': 20}
            assert options['chapters']['12110'] == {
                'enabled': False, 'difficulty_ids': dragon.difficulty_ids(), 'stay_minutes': 45}
            panel.start_button.click()
            context.start_standalone_rift.assert_called_once_with([1260021], chapter_minutes={12600: 20, 12110: 45})
            original_panel_size = panel.size()
            plugin.running = True
            plugin.snapshot.return_value = {'status': '正在寻找房间'}
            panel.refresh()
            assert panel.tabs.currentWidget() is panel.live_page
            assert panel.size() == original_panel_size
            assert panel.stop_button.isEnabled() and not panel.start_button.isEnabled()
            assert not panel.stop_button.isHidden() and panel.start_button.isHidden()
            assert not star.test_button.isEnabled() and not dragon.test_button.isEnabled()
            assert not star.chapter_enabled.isEnabled() and not dragon.stay_minutes.isEnabled()
            assert panel.status_label.text() == '正在寻找房间'
            hub = SimpleNamespace(context=context, _open_resident_plugin=Mock())
            card = PluginsPage._build_resident_card(hub)
            PluginsPage._refresh_resident_plugins(hub)
            labels = [label.text() for label in card.findChildren(QLabel)]
            assert '次元裂隙' in labels
            assert any('正在寻找房间' in text for text in labels)
            panel.dispose_panel()
            assert context.ssjj_rift_window is None
            assert not panel._timer.isActive()
            plugin.stop.assert_not_called()
            reopened = RiftNavigationWindow(context)
            reopened_star, reopened_dragon = reopened.chapter_pages.values()
            assert reopened_star.difficulty_ids() == [1260021] and reopened_star.stay_minutes.value() == 20
            assert reopened_dragon.stay_minutes.value() == 45
            assert not reopened_dragon.chapter_enabled.isChecked()
            assert reopened_dragon.difficulty_ids() == dragon.difficulty_ids()
            assert reopened.tabs.currentWidget() is reopened.live_page
            reopened.tabs.setCurrentWidget(reopened.log_page)
            assert reopened.log_table.item(48, 2).text() == '本局胜利'
            reopened.dispose_panel()
        ''')
        self._offscreen(code)

    def test_map_buttons_fit_themed_stage_cells_at_supported_font_scales(self):
        code = textwrap.dedent('''
            from types import SimpleNamespace
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication, QPushButton, QStyle, QStyleOptionButton, QStyleOptionTabWidgetFrame
            from macroflow.ui.qt.ssjj_rift_dialog import RiftNavigationWindow, _LOG_LEVEL_COLORS
            from macroflow.ui.qt.theme import FONT_SCALES, apply_font_scale, apply_theme
            from macroflow.ui.qt.widgets import Card

            app = QApplication([])
            apply_theme(app)
            panel = RiftNavigationWindow(SimpleNamespace(settings={}, rift_plugin=None))
            panel.ensurePolished()
            live = panel.live_page
            cards = {card.title_label.text(): card for card in live.findChildren(Card)}
            assert list(cards) == ['本局地图', '运行信息']
            assert cards['本局地图'].isAncestorOf(live.map_view)
            assert cards['运行信息'].isAncestorOf(live.health_label)
            assert panel.log_page.findChild(Card).title_label.text() == '运行记录'
            assert set(_LOG_LEVEL_COLORS) == {'信息', '重试', '成功', '停止', '错误'}
            assert len({background for _, background in _LOG_LEVEL_COLORS.values()}) == 5
            for scale in FONT_SCALES:
                apply_font_scale(app, scale)
                panel.layout().activate()
                option = QStyleOptionTabWidgetFrame()
                panel.tabs.initStyleOption(option)
                page_rect = panel.tabs.style().subElementRect(QStyle.SE_TabWidgetTabContents, option, panel.tabs)
                for page in (live, panel.log_page, *panel.chapter_pages.values()):
                    assert (page.minimumSizeHint().width() <= page_rect.width()
                            and page.minimumSizeHint().height() <= page_rect.height()), (
                        scale, page.minimumSizeHint(), page_rect)
                assert live.map_view.size().toTuple() == (320, 320)
                minimum = panel.layout().minimumSize()
                assert panel.width() >= minimum.width() and panel.height() >= minimum.height(), (scale, minimum)
                assert panel.height() <= 554, (scale, panel.size())
                for chapter, page in panel.chapter_pages.items():
                    table = page.stage_table
                    table.resize(500, table.height())
                    table.updateGeometries()
                    table.doItemsLayout()
                    for row in range(table.rowCount()):
                        cell = table.cellWidget(row, 2)
                        cell.ensurePolished()
                        cell.layout().activate()
                        button = cell.findChild(QPushButton)
                        assert cell.rect().contains(button.geometry()), (
                            scale, chapter, row, cell.rect(), button.geometry())
                        assert button.size().toTuple() == (80, 20), (scale, chapter, row, button.size())
                        option = QStyleOptionButton()
                        button.initStyleOption(option)
                        contents = button.style().subElementRect(QStyle.SE_PushButtonContents, option, button)
                        label = button.fontMetrics().size(Qt.TextSingleLine, button.text())
                        assert label.width() <= contents.width() and label.height() <= contents.height(), (
                            scale, chapter, row, contents, label)
                    table_height = table.horizontalHeader().height() + table.verticalHeader().length()
                    assert table_height + 2 * table.frameWidth() <= table.height(), (scale, chapter, table_height)
            panel.dispose_panel()
        ''')
        self._offscreen(code)

    def test_map_routes_keep_planned_traveled_and_discontinuous_paths_separate(self):
        code = textwrap.dedent('''
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from time import monotonic
            from types import SimpleNamespace
            from unittest.mock import Mock, patch
            from PySide6.QtCore import QPoint, QPointF, Qt
            from PySide6.QtGui import QImage, QWheelEvent
            from PySide6.QtWidgets import QApplication, QPushButton
            from macroflow.ui.qt.ssjj_rift_dialog import RiftNavigationWindow
            from macroflow.ui.qt.ssjj_rift_map_view import RiftMapDialog

            app = QApplication([])
            plugin = SimpleNamespace(running=False, snapshot=Mock(return_value={}),
                                     log_entries=lambda: ())
            context = SimpleNamespace(settings={}, save_settings=Mock(), rift_plugin=plugin)
            a, b, c, d = (100, 100, 1), (150, 150, 1), (300, 300, 2), (350, 350, 2)
            with TemporaryDirectory(dir=Path('.tmp')) as directory:
                path = Path(directory) / 'test-minimap.png'
                image = QImage(550, 550, QImage.Format_RGB32)
                image.fill(0xff151a22)
                assert image.save(str(path))
                map_data = SimpleNamespace(image_path=path, size=(550, 550), project=lambda p: p[:2],
                                           reference_kind='archive', reference_segments=((a, b),),
                                           reference_crossing=(), reference_start=a, reference_target=b,
                                           reference_drop_height=None)
                with patch('macroflow.ui.qt.ssjj_rift_map_view.load_rift_map', return_value=map_data):
                    panel = RiftNavigationWindow(context)
                    stage = next(iter(panel.chapter_pages.values()))
                    clicked = Mock()
                    stage.mapRequested.disconnect()
                    stage.mapRequested.connect(clicked)
                    stage.stage_table.cellWidget(0, 2).findChild(QPushButton).click()
                    clicked.assert_called_once_with(126001, '能源核心')
                    preview = RiftMapDialog(panel)
                    preview.set_reference(126002, '通讯室')
                    assert preview.kind_label.text() == '旧图参考路线'
                    assert preview.map_view._reference_item.path().elementCount() == 2
                    assert preview.map_view._plan_item.path().isEmpty()
                    preview.map_view.zoom(1.25)
                    assert preview.map_view.zoom_percent == 125
                    preview.map_view.reset_zoom()
                    assert preview.map_view.zoom_percent == 100
                    nav = dict(map_id=126002, battle_id=('battle', 1), active=True,
                               position=d, yaw=45, sampled_at=monotonic(),
                               trail=((a, b), (c, d)), plan=(b, c, d),
                               crossing=(b, c), exit=d, waypoint=2, replans=0,
                               blocked=b, reason='角色卡住', phase='跟随撤离路线')
                    plugin.running = True
                    plugin.snapshot.return_value = {'navigation_map': nav}
                    panel.refresh()
                    page = panel.live_page
                    assert panel.tabs.currentWidget() is page and '通讯室' in page.title_label.text()
                    assert page.health_label.text() == '读数正常'
                    assert page.map_view._plan_item.path().elementCount() == 3
                    path_item = page.map_view._trail_item
                    assert path_item.path().elementCount() == 4
                    assert path_item.path().elementAt(2).isMoveTo()
                    assert path_item.pen().color() != page.map_view._plan_item.pen().color()
                    assert not page.map_view._reference_item.isVisible()
                    page.reference_toggle.setChecked(True)
                    assert page.map_view._reference_item.isVisible()
                    view = page.map_view
                    transform = view.transform()
                    assert view.size().toTuple() == (320, 320)
                    assert 300 < view.sceneRect().width() * transform.m11() <= 320
                    view.resize(280, 290)
                    assert view.size().toTuple() == (320, 320)
                    wheel = QWheelEvent(QPointF(10, 10), QPointF(10, 10), QPoint(), QPoint(0, 120),
                                        Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
                    view.wheelEvent(wheel)
                    assert view.transform() == transform and view.zoom_percent == 100
                    nav.update(position=b, yaw=0, blocked=None, crossing=())
                    nav['sampled_at'] = monotonic() - 10
                    panel.refresh()
                    assert view.transform() == transform
                    assert (view._player_item.x(), view._player_item.y()) == map_data.project(b)
                    assert '中断' in page.health_label.text() and path_item.path().elementCount() == 4
                    nav['active'] = False
                    panel.refresh()
                    assert page.health_label.text() == '本局已定格'
                    assert path_item.path().elementCount() == 4
                    panel.tabs.setCurrentWidget(panel.log_page)
                    plugin.snapshot.return_value = {'navigation_map': dict(
                        nav, battle_id=('battle', 2), map_id=121103, active=True,
                        sampled_at=monotonic(), trail=(), plan=(), position=None)}
                    panel.refresh()
                    assert panel.tabs.currentWidget() is panel.log_page
                    panel.tabs.setCurrentWidget(page)
                    assert '龙岭迷窟6' in page.title_label.text()
                    assert path_item.path().isEmpty()
                    assert view.transform() == transform
                    plugin.running = False
                    workflow = SimpleNamespace(running=True, snapshot=Mock(return_value={
                        'navigation_map': dict(nav, battle_id=('workflow', 1), active=True, map_id=126002)}),
                        log_entries=lambda: (), stop=Mock())
                    context._rift_owners = lambda: (plugin, workflow)
                    panel.refresh()
                    assert page.snapshot['battle_id'] == ('workflow', 1)
                    assert not panel.start_button.isEnabled() and not panel.stop_button.isEnabled()
                    assert all(not chapter.test_button.isEnabled() for chapter in panel.chapter_pages.values())
                    panel.stop_button.click()
                    workflow.stop.assert_not_called()
                    workflow.running = False
                    context._rift_owners = lambda: ()
                    context.rift_plugin = None
                    panel.refresh()
                    assert '通讯室' in page.title_label.text() and page.health_label.text() == '本局已定格'
                    panel.dispose_panel()
        ''')
        self._offscreen(code)

    def _offscreen(self, code):
        root = Path(__file__).resolve().parents[1]
        (root / '.tmp').mkdir(exist_ok=True)
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONUTF8='1',
                   PYTHONPATH=os.pathsep.join((str(root / '.deps'), str(root / 'src'))))
        result = subprocess.run([sys.executable, '-c', code], cwd=root, env=env,
                                capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
