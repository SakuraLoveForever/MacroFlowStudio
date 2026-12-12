"""Exercise plugin construction-time event delivery without any native widgets."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtWidgets import QBoxLayout
from macroflow.ui.qt.pages import plugins


class _ForwardFilter(QObject):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.errors = []

    def eventFilter(self, watched, event):
        try:
            return plugins.PluginsPage.eventFilter(self.page, watched, event)
        except Exception as error:
            self.errors.append(error)
            return False


class _Watched(QObject):
    def __init__(self, forward):
        super().__init__()
        self.forward = forward
        self.installed = []
        for name in ('setSizePolicy', 'setMinimumWidth', 'setFixedHeight'):
            setattr(self, name, Mock())

    def installEventFilter(self, page):
        self.installed.append(page)
        super().installEventFilter(self.forward)

    def deliver(self, event_type):
        QCoreApplication.sendEvent(self, QEvent(event_type))
        if self.forward.errors:
            raise self.forward.errors.pop(0)


class PluginConstructionEventTests(unittest.TestCase):
    def setUp(self):
        self.app = QCoreApplication.instance()
        if self.app is None:
            self.app = QCoreApplication([])
            self.addCleanup(self.app.shutdown)

    def build(self, event_type):
        page = SimpleNamespace(context=Mock())
        callbacks = ('_open_plugins_dir', '_reload_external', '_close_plugin_settings',
                     '_choose_plugin', '_selection_changed', '_filter_plugins',
                     '_category_changed', '_populate_categories')
        for name in callbacks:
            setattr(page, name, Mock())
        ready = ('header', 'search_edit', 'category_combo', 'filter_row', 'listing',
                 'detail_column', 'panels', 'plugin_list', 'detail_layout',
                 'action_panel', 'action_stack', 'choose_button', 'content')

        def require_complete():
            for name in ready:
                getattr(page, name)

        page._reflow_console = Mock(side_effect=require_complete)
        page._resize_actions = Mock(side_effect=require_complete)
        forward = _ForwardFilter(page)
        viewport = _Watched(forward)
        action_stack = _Watched(forward)
        scroll = Mock()
        scroll.viewport.return_value = viewport
        action_stack.addWidget = Mock(side_effect=lambda *_: action_stack.deliver(event_type))
        names = ('QWidget', 'QVBoxLayout', 'QHBoxLayout', 'QBoxLayout', 'QFrame',
                 'PageHeader', 'QLineEdit', 'QComboBox', '_PluginTree', '_PluginCategoryDelegate', 'QStackedWidget',
                 'muted', '_CompactPluginLabel', 'NoticeReporter', 'primary_button',
                 'ghost_button', 'scroll_page')
        factories = {name: Mock(side_effect=lambda *a, **k: Mock()) for name in names}
        factories['QBoxLayout'].LeftToRight = QBoxLayout.LeftToRight
        tree = Mock()
        tree.fontMetrics.return_value.horizontalAdvance.return_value = 24
        factories['_PluginTree'].side_effect = lambda *_: tree
        factories['scroll_page'].side_effect = lambda *_: scroll
        stacks = iter((Mock(), action_stack, Mock()))
        factories['QStackedWidget'].side_effect = lambda *_: next(stacks)

        def layout_factory(*_):
            layout = Mock()
            def add_widget(widget, *_):
                if widget is scroll:
                    # Qt layout insertion can synchronously deliver events before
                    # the rest of _build_console has created its controls.
                    viewport.deliver(event_type)
            layout.addWidget.side_effect = add_widget
            return layout
        factories['QVBoxLayout'].side_effect = layout_factory
        base = Mock()
        base.eventFilter.return_value = False
        with patch.multiple(plugins, **factories), patch.object(plugins, 'super', return_value=base, create=True):
            plugins.PluginsPage._build_console(page)
            self.assertEqual(viewport.installed, [page])
            self.assertEqual(action_stack.installed, [page])
            page._reflow_console.reset_mock()
            page._resize_actions.reset_mock()
            viewport.deliver(QEvent.Resize)
            page._reflow_console.assert_called_once_with()
            page._resize_actions.assert_not_called()
            action_stack.deliver(QEvent.Resize)
            page._resize_actions.assert_called_once_with()
            page._reflow_console.assert_called_once_with()
            viewport.deliver(QEvent.Polish)
            action_stack.deliver(QEvent.Show)
            page._reflow_console.assert_called_once_with()
            page._resize_actions.assert_called_once_with()
            self.assertFalse(base.eventFilter.return_value)
        return page

    def test_polish_during_layout_insertion_does_not_reach_partial_page(self):
        self.build(QEvent.Polish)

    def test_resize_during_layout_insertion_does_not_reflow_partial_page(self):
        self.build(QEvent.Resize)

    def test_show_during_action_construction_does_not_reach_partial_page(self):
        self.build(QEvent.Show)
