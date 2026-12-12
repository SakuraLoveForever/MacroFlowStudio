"""Build ScriptsPage offscreen and check its context signal handlers."""
import ast
import os
import subprocess
import sys
import textwrap
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from hypothesis import given, settings, strategies as st


def execution_controls(kind, task_kind, phase, *, total=3, row=0, detail='执行状态详情', position=''):
    """Real presentation/session state; mocks are widget and signal boundaries only."""
    from macroflow.services.session import ScriptSession, WorkflowSession
    from macroflow.ui.qt.app import MainWindow
    from macroflow.ui.qt.pages.scripts import ScriptsPage
    from macroflow.ui.qt.pages.workflows import WorkflowsPage
    from macroflow.ui.qt.widgets.studio_panels import ScriptExecution
    from macroflow.ui.qt.workflow_run_state import WorkflowRunState

    context = SimpleNamespace(playback=SimpleNamespace(running=phase == 'running', paused=phase == 'paused'),
        recording=SimpleNamespace(running=False), script_session=ScriptSession.new(),
        script_save_running=False, script_save_committing=False, library_refresh_running=False,
        library_refresh_cancelling=False, python_workflow_building=False)
    workflow = SimpleNamespace(run_paused=False, can_stop=False, can_pause=False, can_run=True,
        run_state=WorkflowRunState(phase=phase, total=total, row=row, detail=detail, position=position),
        _cleanup_blocked=False, context=context, session=WorkflowSession.new(), setEnabled=Mock())
    workflow._run_state = workflow.run_state
    workflow._can_edit = WorkflowsPage._can_edit.__get__(workflow)
    scripts = SimpleNamespace(save_action=Mock(isEnabled=lambda: True), setEnabled=Mock(),
        set_editable=Mock(), _source_document=ScriptsPage._source_document)
    window = SimpleNamespace(context=context, workflows_page=workflow, scripts_page=scripts,
        _script_execution=ScriptExecution(phase=phase, detail=detail), _execution_kind=kind,
        task_kind=task_kind, _scheduled_session=None, _tray_actions=None, pages={})
    for name in ('phase_label', 'dock_status', 'run_progress', 'run_strip', 'task_run_button',
                 'task_pause_button', 'dock_stop_button', 'task_combo', 'script_type_combo',
                 'script_chapter_combo', 'task_file_button', 'refresh_tasks_button',
                 'script_globals_check', 'script_save_button', 'recording_button', 'debug_button'):
        setattr(window, name, Mock())
    window.dock_status.text.return_value = ''
    window.dock_status.setText.side_effect = lambda value: setattr(window.dock_status.text, 'return_value', value)
    window.phase_label.property.return_value = None
    window.phase_label.setProperty.side_effect = lambda _key, value: setattr(
        window.phase_label.property, 'return_value', value)
    window.run_detail = window.dock_status
    window._can_change_task = MainWindow._can_change_task.__get__(window)
    return window


class ScriptOptionsDialogTests(unittest.TestCase):
    def test_options_are_owned_by_separate_dialogs_and_footer_buttons_keep_plain_captions(self):
        from macroflow.ui.qt.pages import scripts

        constructors = (
            'QWidget', 'QVBoxLayout', 'QHBoxLayout', 'QGridLayout', 'QScrollArea',
            'QLineEdit', 'QLabel', 'QCheckBox', 'QSpinBox', 'QDialog', 'QDialogButtonBox',
            'QMenu', 'QShortcut', 'Card', 'FlowLayout', 'ActionListEditor',
            'ActionFilterProxy', '_ScriptActionTable', 'RowRunDelegate',
            'script_type_combo', 'hbox', 'numeric_field', 'muted', 'standard_button',
        )
        footer_buttons = []
        dialogs = []

        def make_dialog(*_args):
            dialog = Mock()
            dialogs.append(dialog)
            return dialog

        def make_button(caption, *_args):
            button = Mock()
            footer_buttons.append((caption, button))
            return button

        page = Mock(context=Mock(settings={}))
        with ExitStack() as stack:
            for name in constructors:
                stack.enter_context(patch.object(scripts, name, side_effect=lambda *_args, **_kwargs: Mock()))
            stack.enter_context(patch.object(scripts, 'QDialog', side_effect=make_dialog))
            stack.enter_context(patch.object(scripts, 'ghost_button', side_effect=make_button))
            combo = Mock()
            combo.findData.return_value = -1
            stack.enter_context(patch.object(scripts, 'QComboBox', return_value=combo))
            scripts.ScriptsPage._build_action_editor(page)

        self.assertEqual(dialogs, [page.script_settings_dialog, page.action_run_dialog])
        page.script_settings_dialog.setWindowTitle.assert_called_once_with('脚本信息与运行设置')
        page.action_run_dialog.setWindowTitle.assert_called_once_with('动作运行')
        for caption, button in footer_buttons[-2:]:
            self.assertIn(caption, ('脚本设置', '动作运行'))
            button.setCheckable.assert_not_called()
            button.clicked.connect.assert_called_once()
            button.clicked.connect.call_args.args[0]()
        self.assertEqual(page._show_options_dialog.call_args_list[0].args,
                         (page.script_settings_dialog, 560))
        self.assertEqual(page._show_options_dialog.call_args_list[1].args,
                         (page.action_run_dialog, 320))

    def test_options_open_as_modeless_windows_without_executing_a_modal_loop(self):
        from macroflow.ui.qt.pages import scripts

        dialog = Mock()
        with patch.object(scripts, 'fit_dialog') as fit:
            scripts.ScriptsPage._show_options_dialog(Mock(), dialog, 640)
        fit.assert_called_once_with(dialog, width=640)
        dialog.show.assert_called_once_with()
        dialog.raise_.assert_called_once_with()
        dialog.activateWindow.assert_called_once_with()
        dialog.exec.assert_not_called()
        dialog.setModal.assert_not_called()

    def test_all_embedded_qt_scripts_compile_without_running_widgets(self):
        module = ast.parse(Path(__file__).read_text(encoding='utf-8'))
        gui_tests = next(node for node in module.body
                         if isinstance(node, ast.ClassDef) and node.name == 'ScriptsPageBuildTests')
        scripts = [(method.name, node) for method in gui_tests.body
                   if isinstance(method, ast.FunctionDef) for node in ast.walk(method)
                   if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                   and isinstance(node.func.value, ast.Name) and node.func.value.id == 'textwrap'
                   and node.func.attr == 'dedent']
        self.assertEqual(len(scripts), 5)
        for name, node in scripts:
            with self.subTest(script=name):
                self.assertIsInstance(node.args[0], ast.Constant)
                self.assertIsInstance(node.args[0].value, str)
                compile(textwrap.dedent(node.args[0].value), f'{__file__}:{name}', 'exec')

    def test_script_terminal_status_releases_the_run_strip_and_preserves_status(self):
        from macroflow.ui.qt.app import MainWindow, PHASE_LABELS

        for kind, task_kind, phase, visible in (
            ('script', 'script', 'stopped', False), ('script', 'script', 'completed', False),
            ('script', 'script', 'failed', False), ('script', 'script', 'running', False),
            ('script', 'script', 'paused', False), ('script', 'script', 'recovering', False),
            ('script', 'script', 'stopping', False), ('script', 'script', 'idle', False),
            ('workflow', 'workflow', 'stopped', True), ('workflow', 'workflow', 'completed', True),
            ('workflow', 'workflow', 'failed', True),
            ('script', 'workflow', 'stopped', False), ('script', 'workflow', 'completed', False),
        ):
            with self.subTest(kind=kind, task_kind=task_kind, phase=phase):
                window = execution_controls(kind, task_kind, phase)
                self.assertIs(window.run_detail, window.dock_status)
                MainWindow._update_controls(window)
                window.run_strip.setVisible.assert_called_once_with(visible)
                expected = PHASE_LABELS[phase]
                if phase != 'idle':
                    expected += ' · 执行状态详情'
                window.dock_status.setText.assert_called_once_with(expected)
                window.run_detail.setToolTip.assert_called_once_with(expected)

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(kind=st.sampled_from(('script', 'workflow')), task_kind=st.sampled_from(('script', 'workflow')),
           phase=st.sampled_from(('idle', 'running', 'paused', 'recovering', 'stopping',
                                  'stopped', 'completed', 'failed')),
           total=st.integers(min_value=0, max_value=100), row=st.integers(min_value=0, max_value=100),
           has_position=st.booleans())
    def test_progress_is_workflow_scoped_and_unchanged_status_is_not_republished(
            self, kind, task_kind, phase, total, row, has_position):
        from macroflow.ui.qt.app import MainWindow, PHASE_LABELS

        row = min(row, total)
        position = '第 2 步' if has_position else ''
        window = execution_controls(kind, task_kind, phase, total=total, row=row, position=position)
        state = window.workflows_page.run_state
        original = (state.phase, state.total, state.row, state.detail, state.position)
        expected = PHASE_LABELS[phase]
        if phase != 'idle':
            expected += ' · ' + (position if kind == 'workflow' and position else '执行状态详情')
        for _ in range(2):
            MainWindow._update_controls(window)
        self.assertEqual(window.run_strip.setVisible.call_args_list,
                         [call(kind == 'workflow' and total > 0)] * 2)
        progress = (100 if phase == 'completed' else round(100 * row / total) if total else 0)
        self.assertEqual(window.run_progress.setValue.call_args_list,
                         [call(progress if kind == 'workflow' else 0)] * 2)
        window.dock_status.setText.assert_called_once_with(expected)
        window.run_detail.setToolTip.assert_called_once_with(expected)
        window.phase_label.setText.assert_called_once_with(PHASE_LABELS[phase])
        self.assertEqual((state.phase, state.total, state.row, state.detail, state.position), original)


class ScriptPluginSettingsTests(unittest.TestCase):
    def setUp(self):
        from macroflow.ui.qt.models import ActionTableModel
        from macroflow.ui.qt.pages import scripts

        self.scripts = scripts
        self.folder = self.enterContext(TemporaryDirectory())
        self.root = Path(self.folder)
        self.enterContext(patch.object(scripts.storage, 'BASE_DIR', self.root))
        self.enterContext(patch.object(scripts, 'PLUGINS_DIR', self.root / 'plugins', create=True))
        self.index = Mock()
        self.index.column.return_value = 1
        self.source_index = Mock()
        self.source_index.row.return_value = 4
        self.page = SimpleNamespace(
            proxy=Mock(), editor=SimpleNamespace(model=Mock()), _edit_action_at=Mock(),
        )
        self.page.proxy.mapToSource.return_value = self.source_index
        self.page.editor.model.action_at.return_value = {'type': 'python_script', 'path': 'plugins/demo/main.py'}
        self.discovery = self.enterContext(patch.object(scripts, 'discover_plugins', create=True))
        self.open_settings = self.enterContext(patch(
            'macroflow.ui.qt.plugin_config_dialog.open_plugin_config'))
        self.run_column = ActionTableModel.RUN_COLUMN

    def plugin(self, *, settings=True, entry=None):
        from macroflow.core.external_plugins import ExternalPlugin

        path = entry or self.root / 'plugins/demo/main.py'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('def main(ctx): pass\n', encoding='utf-8')
        return ExternalPlugin(path.parent, '演示插件', '', entry=path,
                              settings={'fields': [{'key': 'enabled', 'type': 'bool'}]} if settings else None)

    def double_click(self):
        self.scripts.ScriptsPage._action_double_clicked(self.page, self.index)

    def test_filtered_plugin_row_opens_existing_settings_for_relative_absolute_and_legacy_paths(self):
        plugin = self.plugin()
        self.discovery.return_value = [plugin]
        for path in ('plugins/demo/main.py', 'plugins\\demo\\main.py',
                     str(plugin.entry), 'plugins/demo.py'):
            with self.subTest(path=path):
                self.page.editor.model.action_at.return_value['path'] = path
                self.double_click()
                self.open_settings.assert_called_with(self.page, plugin)
        self.assertEqual(self.open_settings.call_count, 4)
        self.discovery.assert_called_with(self.root / 'plugins')
        self.page.editor.model.action_at.assert_called_with(4)
        self.page._edit_action_at.assert_not_called()

    def test_plain_python_and_plugins_without_settings_keep_the_action_editor(self):
        plugin = self.plugin(settings=False)
        same_name = self.plugin(entry=self.root / 'plugins/other/main.py')
        self.discovery.return_value = [same_name, plugin]
        for action in ({'type': 'python_script', 'path': 'scripts/demo.py'},
                       {'type': 'python_script', 'path': 'plugins/demo/main.py'},
                       {'type': 'python_script', 'path': 'plugins/missing/main.py'},
                       {'type': 'python_script', 'path': ''},
                       {'type': 'delay', 'ms': 100}):
            with self.subTest(action=action):
                self.page.editor.model.action_at.return_value = action
                self.double_click()
                self.page._edit_action_at.assert_called_with(4)
        self.assertEqual(self.page._edit_action_at.call_count, 5)
        self.open_settings.assert_not_called()

    def test_run_column_does_not_open_settings_or_the_action_editor(self):
        self.index.column.return_value = self.run_column
        self.double_click()
        self.page.proxy.mapToSource.assert_not_called()
        self.discovery.assert_not_called()
        self.open_settings.assert_not_called()
        self.page._edit_action_at.assert_not_called()

    def test_plain_script_does_not_create_a_missing_plugin_folder(self):
        self.page.editor.model.action_at.return_value = {'type': 'python_script', 'path': 'scripts/demo.py'}
        self.double_click()
        self.discovery.assert_not_called()
        self.assertFalse((self.root / 'plugins').exists())
        self.page._edit_action_at.assert_called_once_with(4)

    def test_unreadable_plugin_folder_keeps_the_action_editor(self):
        self.plugin()
        self.discovery.side_effect = PermissionError('plugins unreadable')
        self.double_click()
        self.open_settings.assert_not_called()
        self.page._edit_action_at.assert_called_once_with(4)


class ScriptsPageBuildTests(unittest.TestCase):
    def test_tabbed_action_picker_keeps_plugin_and_source_row_insertion(self):
        code = textwrap.dedent('''
            import sys
            from pathlib import Path
            from unittest.mock import Mock, patch
            from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
            from PySide6.QtGui import QKeyEvent, QMouseEvent
            from PySide6.QtWidgets import QApplication, QLineEdit, QMenu, QPushButton, QTabWidget
            from macroflow.core import storage
            from macroflow.core.external_plugins import PLUGINS_DIR, ExternalPlugin
            from macroflow.services.session import ScriptSession
            from macroflow.ui.qt.action_editor import ActionDialog, ActionListEditor
            from macroflow.ui.qt.action_picker import ActionPicker
            from macroflow.ui.qt.mojin_entry import MOJIN_LABEL, MOJIN_SCRIPT_PATH
            from macroflow.ui.qt.pages.scripts import ScriptsPage
            from macroflow.ui.qt.script_picker import script_type_combo

            app = QApplication([])
            qt_errors = []
            session = ScriptSession.new("禁区1")
            session.path = storage.BASE_DIR / "scripts" / "挑战" / "禁区1.json"
            session.script.settings["category"] = "level"
            session.script.actions = [
                {"type": "delay", "ms": 1}, {"type": "comment", "text": "分隔"}, {"type": "delay", "ms": 2},
            ]
            context = Mock(settings={}, module_objects={}, library=[], script_session=session)
            page = ScriptsPage(context)
            category = page.category_combo
            toolbar = script_type_combo(include_all=True)
            labels = ["挑战", "主线", "活动", "关卡", "关卡封装", "切换", "方向"]
            assert [category.itemText(i) for i in range(category.count())] == labels
            assert [toolbar.itemText(i) for i in range(toolbar.count())] == ["全部", *labels]
            assert category.currentData() == "challenge"

            entry = storage.BASE_DIR / "plugins" / "demo" / "main.py"
            another_script = PLUGINS_DIR / "another.py"
            plugins = [
                ExternalPlugin(entry.parent, "演示插件", "", entry=entry),
                ExternalPlugin(entry, "重复入口", ""),
                ExternalPlugin(Path("plugins/memory"), "内存插件", "", kind="memory"),
                ExternalPlugin(PLUGINS_DIR / Path(MOJIN_SCRIPT_PATH).name, MOJIN_LABEL, ""),
                ExternalPlugin(another_script, MOJIN_LABEL, ""),
            ]

            choices = iter((
                ("键鼠输入", "鼠标点击", 0, "cancel"),
                ("脚本与插件", "演示插件", 0, "insert"),
                ("脚本与插件", MOJIN_LABEL, 0, "insert"),
                ("脚本与插件", MOJIN_LABEL, 1, "insert"),
                ("脚本与插件", "创建并加入房间", 0, "configure"),
                ("战斗与自瞄", "自瞄", 0, "double"),
                ("脚本与插件", "Python 逻辑", 0, "unavailable"),
                ("识别与检测", "点击识别位置", 0, "bound"),
            ))
            tab_names = ["键鼠输入", "识别与检测", "流程与等待", "脚本与插件",
                         "窗口与系统", "录制与跑图", "战斗与自瞄"]

            def choose_action(dialog):
                group, name, occurrence, operation = next(choices)
                tabs = dialog.findChild(QTabWidget)
                assert tabs is not None and tabs.tabPosition() == QTabWidget.North
                assert [tabs.tabText(i) for i in range(tabs.count())] == tab_names
                buttons = {tab: tabs.widget(i).findChildren(QPushButton) for i, tab in enumerate(tab_names)}
                captions = {tab: [button.accessibleName() for button in items]
                            for tab, items in buttons.items()}
                assert "等待小怪消失" in captions["流程与等待"]
                assert "录制动作" in captions["录制与跑图"]
                assert not {"键鼠连续路线", "坐标跑图"} & set(captions["录制与跑图"])
                assert ("点击识别位置" in captions["识别与检测"]) == (operation == "bound")
                assert captions["战斗与自瞄"] == ["自瞄"]
                assert captions["脚本与插件"].count("创建并加入房间") == 1
                plugin_captions = ["引用脚本", "Python 逻辑", "后台大厅查询", "创建并加入房间"]
                if operation == "unavailable":
                    plugin_captions += [MOJIN_LABEL]
                elif operation != "bound":
                    plugin_captions += [MOJIN_LABEL, "演示插件", MOJIN_LABEL]
                assert captions["脚本与插件"] == plugin_captions
                assert all(button.isEnabled() for items in buttons.values() for button in items)

                tabs.setCurrentIndex(tab_names.index(group))
                confirm = next(button for button in dialog.findChildren(QPushButton) if button.text() == "继续")
                assert not confirm.isEnabled()
                button = [button for button in buttons[group] if button.accessibleName() == name][occurrence]
                if operation == "double":
                    QCoreApplication.sendEvent(button, QMouseEvent(
                        QEvent.MouseButtonDblClick, QPointF(5, 5), QPointF(5, 5),
                        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier,
                    ))
                else:
                    button.click()
                    assert button.isChecked() and confirm.isEnabled()
                    assert confirm.text() == ("插入动作" if operation == "insert" else "设置动作")
                    if operation in {"cancel", "unavailable", "bound"}:
                        tabs.setCurrentIndex((tabs.currentIndex() + 1) % tabs.count())
                        assert not button.isChecked() and not confirm.isEnabled()
                        assert confirm.text() == "继续"
                        rejected = []
                        dialog.rejected.connect(lambda: rejected.append(True))
                        QCoreApplication.sendEvent(dialog, QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
                        assert rejected
                    else:
                        confirm.click()
                return dialog.result()

            def make_picker(*args):
                dialog = ActionPicker(*args)
                dialog.exec = lambda: choose_action(dialog)
                return dialog

            def configure_action(dialog):
                widgets = dialog.widgets
                if dialog.kind == "ssjj_create_and_join_room":
                    channel = widgets["channel"]
                    assert [channel.tabText(i) for i in range(channel.count())] == ["竞技", "冒险", "挑战", "活动"]
                    assert channel.tabData(channel.currentIndex()) == "challenge"
                    assert widgets["room_group"].currentText() == "丧尸围城"
                    assert widgets["mode"].currentText() == "丧尸围城"
                    assert [widgets["difficulty"].itemText(i) for i in range(3)] == ["普通", "困难", "噩梦"]
                    widgets["difficulty"].setCurrentIndex(1)
                    assert widgets["room_password"].echoMode() == QLineEdit.Normal
                    widgets["room_password"].setText("12")
                    dropdowns = [widgets[key] for key in ("room_group", "mode", "difficulty")]
                elif dialog.kind == "ssjj_aim":
                    target = widgets["target_point"]
                    assert [target.itemText(i) for i in range(3)] == ["头部", "身体", "脚部"]
                    assert target.currentText() == "脚部"
                    target.setCurrentIndex(target.findData("center"))
                    widgets["seconds"].setValue(10)
                    dropdowns = []
                else:
                    dropdowns = []
                for dropdown in dropdowns:
                    dropdown.resize(349, dropdown.height())
                    with patch("PySide6.QtWidgets.QComboBox.showPopup", return_value=None):
                        dropdown.showPopup()
                    assert dropdown.view().window().width() == dropdown.width()
                dialog._save()
                return dialog.result()

            def trigger_context(label):
                def make_menu(parent):
                    menu = QMenu(parent)
                    def run_context_menu(*_args):
                        action = next(action for action in menu.actions() if label in action.text())
                        action.trigger()
                        return action
                    menu.exec = run_context_menu
                    return menu
                with patch("macroflow.ui.qt.pages.scripts.QMenu", make_menu):
                    page._action_context_menu(QPoint(-1, -1))

            # 添加动作按钮现在只剩一个「＋」，靠无障碍名识别。
            add_button = next(button for button in page.editor.findChildren(QPushButton)
                              if button.accessibleName() == "添加动作")
            page.proxy.set_kind("delay")
            assert page.proxy.mapToSource(page.proxy.index(1, 0)).row() == 2
            page.editor.view.setCurrentIndex(page.proxy.index(1, 0))
            with (patch("macroflow.ui.qt.action_editor.discover_plugins", return_value=plugins),
                  patch("macroflow.ui.qt.action_editor.ActionPicker", make_picker),
                  patch.object(sys, "excepthook", lambda _kind, error, _traceback: qt_errors.append(error)),
                  patch("macroflow.ui.qt.action_editor.QMenu",
                        side_effect=AssertionError("添加动作应打开选项卡，而不是菜单"), create=True),
                  patch.object(ActionDialog, "exec", configure_action)):
                add_button.click()
                assert not qt_errors, qt_errors
                assert len(session.actions) == 3
                add_button.click()
                assert [action["type"] for action in session.actions] == ["delay", "comment", "delay", "python_script"]
                assert session.actions[3]["path"] == storage.display_path(entry)
                page.proxy.set_kind("")
                page.editor.view.setCurrentIndex(page.proxy.index(0, 0))
                trigger_context("上方插入动作")
                assert session.actions[0]["path"] == MOJIN_SCRIPT_PATH
                page.editor.view.setCurrentIndex(page.proxy.index(1, 0))
                trigger_context("下方插入动作")
                assert session.actions[2]["path"] == storage.display_path(another_script)
                page.editor.view.setCurrentIndex(page.proxy.index(1, 0))
                trigger_context("上方插入动作")
                assert session.actions[1]["type"] == "ssjj_create_and_join_room"
                assert session.actions[1]["room_password"] == "12" and session.actions[1]["difficulty"] == 2
                page.editor.view.setCurrentIndex(page.proxy.index(3, 0))
                trigger_context("下方插入动作")
                assert session.actions[4]["type"] == "ssjj_aim"
                assert session.actions[4]["target_point"] == "center" and session.actions[4]["seconds"] == 10
                with patch("macroflow.ui.qt.action_editor.discover_plugins", side_effect=PermissionError):
                    add_button.click()
                    bound = ActionListEditor("动作", bound_actions=True)
                    next(button for button in bound.findChildren(QPushButton)
                 if button.accessibleName() == "添加动作").click()
                    assert bound.actions() == []
                assert len(session.actions) == 8
                assert not qt_errors, qt_errors
            assert not page.isVisible()
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8')
        result = subprocess.run([sys.executable, '-c', code], env=env,
                                capture_output=True, text=True, encoding='utf-8', timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_filtered_action_edit_returns_to_the_same_source_row(self):
        code = textwrap.dedent('''
            from types import SimpleNamespace
            from unittest.mock import Mock, patch
            from PySide6.QtCore import QEvent, Qt
            from PySide6.QtGui import QKeyEvent
            from PySide6.QtWidgets import QApplication, QDialog, QStyleOptionViewItem
            from macroflow.services.session import ScriptSession
            from macroflow.ui.qt.models import ActionTableModel
            from macroflow.ui.qt.pages.scripts import ScriptsPage

            app = QApplication([])
            session = ScriptSession.new("筛选编辑")
            session.script.actions = [
                {"type": "delay", "ms": 100},
                {"type": "text", "text": "示例"},
                {"type": "delay", "ms": 300},
            ]
            context = Mock(settings={}, module_objects={}, library=[], script_session=session,
                           playback=SimpleNamespace(running=False),
                           recording=SimpleNamespace(running=False), python_workflow_building=False)
            page = ScriptsPage(context)
            view = page.editor.view
            page.kind_combo.setCurrentIndex(page.kind_combo.findData("delay"))
            assert page.proxy.rowCount() == 2
            view.selectRow(1)
            assert page._current_source_row() == 2
            view.selectRow(0)

            with patch("macroflow.ui.qt.pages.scripts.ActionDialog") as editor:
                editor.return_value.exec.return_value = QDialog.Accepted
                editor.return_value.value.return_value = {"type": "delay", "ms": 750}
                view.doubleClicked.emit(page.proxy.index(1, 2))
                assert editor.call_args.args[1]["ms"] == 300
                assert [action.get("ms") for action in session.actions] == [100, None, 750]
                assert page.proxy.mapToSource(view.currentIndex()).row() == 2
                assert [index.row() for index in view.selectionModel().selectedRows()] == [1]
                assert page.focusWidget() is view

                editor.reset_mock()
                run_index = page.proxy.index(1, ActionTableModel.RUN_COLUMN)
                view.doubleClicked.emit(run_index)
                editor.assert_not_called()
                run_delegate = view.itemDelegateForColumn(ActionTableModel.RUN_COLUMN)
                assert run_delegate.editorEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier),
                                                page.proxy, QStyleOptionViewItem(), run_index)
                context.start_script.assert_called_once_with(
                    start_index=2, single_action=True, start_action_id=session.actions[2]["action_id"],
                )

                editor.return_value.exec.return_value = QDialog.Rejected
                page.editor.edit_button.click()
                assert editor.call_args.args[1]["ms"] == 750
                assert session.actions[2]["ms"] == 750
                assert page.proxy.mapToSource(view.currentIndex()).row() == 2
                assert page.kind_combo.currentData() == "delay"

                page.action_search.setText("750")
                view.selectRow(0)
                editor.return_value.exec.return_value = QDialog.Accepted
                editor.return_value.value.return_value = {"type": "delay", "ms": 900}
                page.editor.edit_button.click()
                assert session.actions[2]["ms"] == 900
                assert page.action_search.text() == "750"
                assert page.proxy.rowCount() == 0
                assert not view.currentIndex().isValid()
            assert not page.isVisible()
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8')
        result = subprocess.run([sys.executable, '-c', code], env=env,
                                capture_output=True, text=True, encoding='utf-8', timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_action_count_tracks_filters_and_document_switches(self):
        code = textwrap.dedent('''
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication
            from macroflow.services.session import ScriptSession
            from macroflow.ui.qt.pages.scripts import ScriptsPage

            app = QApplication([])
            context = Mock(settings={}, module_objects={}, library=[], script_session=ScriptSession.new("空脚本"))
            page = ScriptsPage(context)
            assert page.action_count.text() == "0 个动作"

            session = context.script_session = ScriptSession.new("动作脚本")
            session.script.actions = [{"type": "delay", "ms": 100}, {"type": "text", "text": "示例"}]
            page._sync_from_context()
            assert page.action_count.text() == "2 个动作"
            page.action_search.setText("示例")
            assert page.action_count.text() == "显示 1 / 2 个动作"
            page.action_search.setText("没有匹配内容")
            assert page.action_count.text() == "显示 0 / 2 个动作"
            page.action_search.clear()
            assert page.action_count.text() == "2 个动作"

            page.editor.view.selectRow(0)
            page.editor.delete_button.click()
            assert len(session.actions) == 1
            assert page.action_count.text() == "1 个动作"
            assert not page.isVisible()
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8')
        result = subprocess.run([sys.executable, '-c', code], env=env,
                                capture_output=True, text=True, encoding='utf-8', timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_script_toolbar_keeps_file_and_execution_controls_grouped(self):
        code = textwrap.dedent('''
            from types import SimpleNamespace
            from unittest.mock import Mock, patch
            from PySide6.QtCore import QCoreApplication, QRect
            from PySide6.QtGui import QResizeEvent
            from PySide6.QtWidgets import QApplication, QBoxLayout, QWidget
            from macroflow.ui.qt.app import MainWindow
            from macroflow.ui.qt.controls import compact_combo
            from macroflow.ui.qt.theme import apply_font_scale, apply_theme

            app = QApplication([])
            apply_theme(app)
            shell = SimpleNamespace(
                context=Mock(log_lines=[], trace_lines=[], settings={}),
                _last_status="", scripts_page=QWidget(), workflows_page=QWidget(),
                _script_filter_changed=Mock(), _select_task=Mock(), run_current=Mock(),
                _set_script_globals=Mock(), toggle_pause=Mock(), stop_all=Mock(),
                _show_task=Mock(),
            )
            shell._confirm_stop = lambda: MainWindow._confirm_stop(shell)
            workspace = MainWindow._build_scripts_workspace(shell)
            assert workspace.layout().count() == 4
            assert workspace.layout().itemAt(1).widget() is shell.run_strip
            assert workspace.layout().itemAt(2).widget() is shell.scripts_page
            assert workspace.layout().itemAt(3).widget() is shell.workflows_page
            shell.workflows_page.hide()
            for combo in (shell.script_type_combo, shell.task_combo):
                compact_combo(combo)
            shell.task_combo.addItem("经典主线随机房间脚本 · " + "很长的脚本存放目录/" * 20)
            toolbar = workspace.layout().itemAt(0).widget()
            MainWindow._set_status(shell, "正在执行：" + "很长的脚本存放目录/" * 20)
            assert not hasattr(shell, "task_status")
            controls = (shell.script_type_combo, shell.script_chapter_combo, shell.task_combo,
                        shell.refresh_tasks_button, shell.task_file_button, shell.script_globals_check,
                        shell.task_run_button, shell.task_pause_button, shell.task_stop_button)
            # 两行固定布局：第一行选脚本，第二行放运行控制（结构断言，不依赖像素几何）。
            bar = toolbar.layout()
            assert bar.count() == 2
            picker_widget, actions_widget = bar.itemAt(0).widget(), bar.itemAt(1).widget()
            # 第一项是隐藏的「工作流」标题，后面 5 个才是可见控件。
            picker_controls = [picker_widget.layout().itemAt(index).widget() for index in range(6)][1:]
            action_controls = [actions_widget.layout().itemAt(index).widget() for index in range(4)]
            assert picker_controls == [shell.script_type_combo, shell.script_chapter_combo, shell.task_combo,
                                       shell.refresh_tasks_button, shell.task_file_button], picker_controls
            assert action_controls == [shell.script_globals_check, shell.task_run_button,
                                       shell.task_pause_button, shell.task_stop_button], action_controls
            shell.task_run_button.click()
            shell.task_pause_button.click()
            with patch('macroflow.ui.qt.app.confirmation_dialog') as confirm:
                confirm.return_value.exec.return_value = True
                shell.task_stop_button.click()
            shell.context.refresh_library.assert_not_called()
            shell.refresh_tasks_button.click()
            shell.context.refresh_library.assert_called_once_with()
            shell.run_current.assert_called_once_with()
            shell.toggle_pause.assert_called_once_with()
            shell.stop_all.assert_called_once_with()
            assert not workspace.isVisible()
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8')
        result = subprocess.run([sys.executable, '-c', code], env=env,
                                capture_output=True, text=True, encoding='utf-8', timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_page_survives_signals_while_it_is_still_being_built(self):
        code = textwrap.dedent('''
            from unittest.mock import Mock
            from pathlib import Path
            from PySide6.QtCore import QRect
            from macroflow.core import storage
            from PySide6.QtWidgets import QApplication
            from macroflow.services.session import ScriptSession
            from macroflow.ui.qt.pages.scripts import ScriptsPage

            from macroflow.ui.qt.context import AppContext

            app = QApplication([])
            target = {"page": None}
            fired = []

            def make_signal():
                def emit(*_args, **_kwargs):
                    fired.append(1)
                    page = target["page"]
                    if page is not None:
                        page._sync_from_context()
                        page._modules_changed()
                return emit

            context = Mock(settings={}, module_objects={}, library=[], script_session=None,
                           log_lines=[], scripts=[], start_workflow=Mock())
            context._script_editor_windows = []
            context.script_editor_window = lambda session, parent: AppContext.script_editor_window(context, session, parent)
            for name in ("modulesChanged", "scriptChanged"):
                signal = Mock()
                signal.connect = Mock()
                signal.emit = make_signal()
                setattr(context, name, signal)
            context.new_script = lambda name="x": ScriptSession.new(name)
            context.log = Mock()

            page = ScriptsPage(context)
            target["page"] = page
            assert page.context is context

            # 建完以后信号仍要打到正确的属性上（说明字段都在构造里建好了）。
            page._sync_from_context()
            page._modules_changed()
            assert page.action_editor_scroll.isHidden()
            assert page.source_info.isHidden()
            context.scriptChanged.emit()
            context.modulesChanged.emit()
            assert len(fired) == 2, len(fired)

            session = context.script_session = ScriptSession.new("活动")
            session.path = Path("scripts/python/活动.txt")
            page._sync_from_context()
            assert page.action_editor_scroll.isHidden()
            assert not page.source_info.isHidden()
            assert page.source_file.text() == storage.display_path(session.path)
            assert page._source_window.isHidden()

            from tempfile import TemporaryDirectory
            from PySide6.QtGui import QTextCursor

            with TemporaryDirectory() as tmp:
                file = Path(tmp) / 'entry.py'
                file.write_text('def main(ctx): pass\\n', encoding='utf-8')
                session = context.script_session = ScriptSession.load(file)
                context.save_script = session.save
                page._sync_from_context()
                assert page.action_editor_scroll.isHidden() and not page.source_info.isHidden()
                assert page.python_editor is page._source_window.python_editor
                assert page._source_window.session is session
                assert page.editor.model.rowCount() == 0
                page._source_window.ensurePolished()
                page._source_window.layout().setGeometry(page._source_window.rect())
                assert page.python_editor.height() > 500, page.python_editor.geometry()
                assert page.python_editor.width() > 1000, page.python_editor.geometry()
                code = page.python_editor.code
                assert code.toPlainText() == file.read_text(encoding='utf-8')
                code.moveCursor(QTextCursor.End)
                code.insertPlainText('# edited\\n')
                assert session.dirty and page.python_editor.save_button.isEnabled()
                page._modules_changed()  # Refresh signals must not clobber the edit.
                assert code.toPlainText().endswith('# edited\\n')
                page.python_editor.query.setText('main')
                page.python_editor._find_next()
                assert code.textCursor().selectedText() == 'main'
                page.python_editor._check_syntax()
                assert page.python_editor.syntax.text() == '语法检查通过'
                assert page.save() and not session.dirty
                assert file.read_text(encoding='utf-8').endswith('# edited\\n')
                assert not page.isVisible()
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen')
        result = subprocess.run([sys.executable, '-c', code], env=env,
                                capture_output=True, text=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
