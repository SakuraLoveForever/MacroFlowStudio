"""Check delayed imports and page assembly without application/window creation."""
import ast
import importlib
import importlib.util
import inspect
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from PySide6.QtCore import QMargins, QModelIndex, QObject, QRect
from macroflow.services.session import WorkflowSession

from macroflow.ui.qt import app


class QtStartupImportTests(unittest.TestCase):
    def test_hidden_module_tables_wait_to_measure_columns_and_measure_once_when_visible(self):
        from macroflow.ui.qt.pages.modules import ModulesPage
        from macroflow.ui.qt.models import ModuleTableModel

        page = SimpleNamespace(context=SimpleNamespace(module_objects={'sample': {}}),
                               model=ModuleTableModel({'sample': {}}), recognition_view=Mock(), action_view=Mock(),
                               _sync_bulk_controls=Mock(), _sync_selection=Mock(),
                               _column_sizes_dirty=True, isVisible=Mock(return_value=False))
        for view in (page.recognition_view, page.action_view):
            view.currentIndex.return_value = QModelIndex()
            view.model.return_value.index.return_value = QModelIndex()
        page._resize_columns = ModulesPage._resize_columns.__get__(page)
        page._invalidate_column_sizes = ModulesPage._invalidate_column_sizes.__get__(page)
        ModulesPage._reload(page)
        page.recognition_view.resizeColumnToContents.assert_not_called()
        page.action_view.resizeColumnToContents.assert_not_called()

        page.isVisible.return_value = True
        page._resize_columns()
        page._resize_columns()
        for view in (page.recognition_view, page.action_view):
            self.assertEqual([call.args[0] for call in view.resizeColumnToContents.call_args_list],
                             [1, 2, 4, 5, 6, 7, 8])

    def test_startup_constructors_with_mock_controls_and_services(self):
        # 没有 QApplication 时 QWidget() 直接 qFatal 掉整个进程（Python 层拦不住），
        # 所以这个用例只在实例层面装配：__init__ 里的 Qt 类全部换成 mock，
        # 不构造任何真实控件。真实页面装配由带 QApplication 的 tests/test_qt_workflow_*.py 覆盖。
        # ExecutionMiniWindow 同理，由 tests/test_qt_mini_window_*.py 覆盖。
        for module_name, class_name in (
            ('app', 'MainWindow'),
            ('module_editor', 'ModuleEditorDialog'),
            ('runner', 'RunnerWindow'),
            ('pages.scripts', 'ScriptsPage'), ('pages.workflows', 'WorkflowsPage'),
            ('pages.modules', 'ModulesPage'), ('pages.plugins', 'PluginsPage'),
            ('pages.logs', 'LogsPage'), ('pages.settings', 'SettingsPage'),
        ):
            with self.subTest(constructor=class_name):
                module = importlib.import_module('macroflow.ui.qt.' + module_name)
                cls = getattr(module, class_name)
                class StandIn(SimpleNamespace):
                    def __getattr__(self, name):
                        if not hasattr(cls, name):
                            raise AttributeError(name)
                        value = MagicMock()
                        setattr(self, name, value)
                        return value
                instance = StandIn()
                for name, function in inspect.getmembers(cls, inspect.isfunction):
                    if name != '__init__':
                        descriptor = inspect.getattr_static(cls, name)
                        setattr(instance, name, function if isinstance(descriptor, staticmethod) else function.__get__(instance))
                context = MagicMock(settings={}, library=[], autoroute_catalog=(), module_objects={},
                                    script_session=None, workflow_session=WorkflowSession.new(),
                                    bound_title='', log_lines=[], trace_lines=[],
                                    global_lines={'workflow': [], 'script': []}, hotkey_bindings=[])
                context.context = context
                context.playback.running = context.recording.running = False
                instance.isVisible = Mock(return_value=False)
                instance.width = Mock(return_value=820)
                if class_name == 'MainWindow':
                    instance.screen = Mock(return_value=Mock(
                        availableGeometry=Mock(return_value=QRect(0, 0, 1920, 1080))))
                if hasattr(cls, '_plugins'):
                    instance._plugins = Mock(return_value=[])
                    # Mock card layouts do not lose items when takeAt is called.
                    instance._reload_external = Mock()
                with ExitStack() as stack:
                    for name, value in list(vars(module).items()):
                        if isinstance(value, type) and issubclass(value, QObject) and name != class_name:
                            factory = stack.enter_context(patch.object(module, name))
                            # 这些 mock 控件会参与算术和比较（行高、滚动条位置），
                            # 统一给数字返回值，否则 int >= Mock 直接 TypeError。
                            for method, result in [('findData', 0), ('findText', 0), ('currentIndex', 0),
                                                   ('count', 0), ('rowCount', 0), ('text', ''),
                                                   ('currentData', ''), ('value', 0), ('columnWidth', 60),
                                                   ('width', 0), ('height', 0), ('maximum', 0), ('minimumWidth', 0),
                                                   ('minimum', 0), ('value', 0), ('isChecked', False),
                                                   ('sectionSize', 60), ('rowAt', -1), ('spacing', 6)]:
                                child = getattr(factory.return_value, method)
                                child.return_value = result
                            factory.return_value.fontMetrics.return_value.height.return_value = 20
                            factory.return_value.fontMetrics.return_value.horizontalAdvance.side_effect = lambda text: len(text) * 10
                            factory.return_value.horizontalScrollBar.return_value.maximum.return_value = 0
                            factory.return_value.minimumSizeHint.return_value.width.return_value = 100
                            factory.return_value.sizeHint.return_value.width.return_value = 100
                            factory.return_value.minimumSize.return_value.height.return_value = 100
                            factory.return_value.viewport.return_value.height.return_value = 280
                            factory.return_value.contentsMargins.return_value = QMargins()
                            factory.return_value.viewport.return_value.width.return_value = 0
                            if name == 'ActionListEditor':
                                factory.return_value.model.actions.return_value = []
                            if name == 'ModuleTableModel':
                                factory.return_value.checked_keys.return_value = set()
                            if name == 'QStackedWidget':
                                factory.return_value.currentWidget.return_value.currentIndex.return_value = QModelIndex()
                                factory.return_value.currentWidget.return_value.model.return_value.rowCount.return_value = 0
                    # 光标/格式类在 mock 控件上构造会类型不匹配，整类换掉。
                    for name in ('QTextCursor', 'QTextCharFormat'):
                        if hasattr(module, name):
                            stack.enter_context(patch.object(module, name))
                    # avatar_pixmap 之类的小部件工厂同样会真画像素，一并换掉。
                    for name in ('standard_button', 'primary_button', 'ghost_button', 'danger_button', 'icon_button',
                                 'muted', 'section_title', 'separator', 'set_record_hook', 'app_icon', '_avatar', 'avatar_pixmap',
                                 'labeled', 'numeric_field', 'FlowLayout', 'hbox', 'fit_dialog', 'script_type_combo',
                                 'ExecutionWindowPolicy', 'scroll_page', 'migrated_button'):
                        if hasattr(module, name):
                            factory = stack.enter_context(patch.object(module, name))
                            if name == 'script_type_combo':
                                factory.return_value.minimumWidth.return_value = 0
                                factory.return_value.minimumSizeHint.return_value.width.return_value = 100
                            if name == 'scroll_page':
                                factory.return_value.viewport.return_value.width.return_value = 728
                    stack.enter_context(patch.object(module, 'super', return_value=Mock(), create=True))
                    # 这里没有 QGuiApplication，任何 QPixmap 构造都会掐死进程。
                    if hasattr(module, 'avatar_pixmap'):
                        stack.enter_context(patch.object(module, 'avatar_pixmap', return_value=None))
                    if hasattr(module, 'virtual_geometry'):
                        stack.enter_context(patch.object(module, 'virtual_geometry', return_value=QRect(0, 0, 1920, 1080)))
                    stack.enter_context(patch('macroflow.ui.qt.inspection.WindowFinder'))
                    stack.enter_context(patch('macroflow.ui.qt.action_editor.set_region_hook'))
                    if class_name == 'ModuleEditorDialog':
                        instance.parentWidget = Mock(return_value=None)
                        cls.__init__(instance, None, {'name': '测试模块'})
                    else:
                        cls.__init__(instance, context)

    def test_workflows_page_section_builders_run_after_assembly(self):
        """设置与标签分区的构建不依赖真实控件几何。"""
        module = importlib.import_module('macroflow.ui.qt.pages.workflows')
        context = MagicMock(settings={}, library=[], autoroute_catalog=(), module_objects={},
                            script_session=None, workflow_session=WorkflowSession.new(),
                            log_lines=[], trace_lines=[], global_lines={'workflow': [], 'script': []},
                            hotkey_bindings=[])
        with ExitStack() as stack:
            for name, value in list(vars(module).items()):
                if isinstance(value, type) and issubclass(value, QObject):
                    stack.enter_context(patch.object(module, name))
            for name in ('standard_button', 'primary_button', 'ghost_button', 'danger_button',
                         'icon_button', 'muted', 'section_title', 'numeric_field', 'migrated_button'):
                if hasattr(module, name):
                    stack.enter_context(patch.object(module, name))
            page = module.WorkflowsPage(context)
            for name in ('_build_sections', '_update_header'):
                with self.subTest(entry=name):
                    getattr(page, name)()

    def test_all_internal_imports_including_function_bodies_resolve(self):
        root = Path(__file__).resolve().parents[1] / 'src/macroflow/ui/qt'
        failures = []
        for path in root.rglob('*.py'):
            parts = path.relative_to(root).with_suffix('').parts
            package = '.'.join(('macroflow', 'ui', 'qt', *parts[:-1]))
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if not isinstance(node, ast.ImportFrom):
                    continue
                if not node.level and not (node.module or '').startswith('macroflow.'):
                    continue
                target = importlib.util.resolve_name('.' * node.level + (node.module or ''), package) if node.level else node.module
                try:
                    module = importlib.import_module(target)
                    for alias in node.names:
                        if alias.name != '*' and not hasattr(module, alias.name):
                            importlib.import_module(target + '.' + alias.name)
                except ImportError as exc:
                    failures.append(f'{path.name}:{node.lineno}: {exc}')
        self.assertEqual(failures, [])

    def test_main_window_assembles_all_pages_and_hooks_with_mock_controls(self):
        window = SimpleNamespace(context=Mock(), pages={}, stack=Mock(),
                                 open_script_path=Mock(), open_script_reference=Mock(),
                                 _manage_template_regions=Mock(), _build_scripts_workspace=Mock(),
                                 _open_room_plugin_settings=Mock(), _build_management_tools=Mock(),
                                 _scroll=Mock())
        with ExitStack() as stack:
            pages = {name: stack.enter_context(patch.object(app, name)) for name in (
                'ScriptsPage', 'WorkflowsPage', 'ModulesPage', 'PluginsPage', 'LogsPage', 'SettingsPage',
                'TaskWorkbench')}
            hook = stack.enter_context(patch('macroflow.ui.qt.action_editor.set_region_hook'))
            app.MainWindow._build_pages(window)
        self.assertEqual(set(window.pages), {'home', 'management', 'scripts', 'workflows', 'modules',
                                            'plugins', 'logs', 'settings', 'delay'})
        self.assertEqual(window.stack.addWidget.call_count, 8)
        self.assertIs(window.pages['scripts'], window._build_scripts_workspace.return_value)
        self.assertIs(window.pages['workflows'], pages['WorkflowsPage'].return_value)
        self.assertIs(window.pages['home'], pages['TaskWorkbench'].return_value)
        self.assertIs(window.pages['management'], window.pages['scripts'])
        self.assertIs(window.pages['delay'], window._build_management_tools.return_value)
        self.assertIs(window.pages['logs'], pages['LogsPage'].return_value)
        window.stack.addWidget.assert_any_call(window.pages['logs'])
        window._scroll.assert_called_once_with(window.modules_page)
        pages['WorkflowsPage'].assert_called_once_with(window.context, embedded=True)
        pages['LogsPage'].assert_called_once_with(window.context)
        pages['TaskWorkbench'].assert_called_once_with(window.context, window)
        window.workflows_page.roomSettingsRequested.connect.assert_called_once_with(
            window._open_room_plugin_settings)
        hook.assert_called_once()
