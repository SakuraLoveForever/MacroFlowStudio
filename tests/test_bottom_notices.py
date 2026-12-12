"""Main page feedback stays in the fixed dock and remains readable."""
import ast
from pathlib import Path
from functools import partial
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PySide6.QtCore import QRect, QRectF
from PySide6.QtWidgets import QLabel

from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.widgets.dock_notice import DockNoticeLabel, NoticeReporter, NoticeState


def _notice_reporter_contexts(tree):
    """Follow each page constructor and its one explicit _build_console call."""
    receivers = []
    for owner in tree.body:
        if not isinstance(owner, ast.ClassDef):
            continue
        methods = {method.name: method for method in owner.body if isinstance(method, ast.FunctionDef)}
        constructor = methods.get('__init__')
        if constructor is None:
            continue

        def scan(method, local_context, bound_context):
            for statement in method.body:
                if isinstance(statement, ast.Assign):
                    value = statement.value
                    same_context = ((isinstance(value, ast.Name) and value.id == 'context' and local_context)
                                    or (isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name)
                                        and value.value.id == 'self' and value.attr == 'context' and bound_context))
                    for target in statement.targets:
                        if isinstance(target, ast.Name) and target.id == 'context':
                            local_context = same_context
                        elif (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                              and target.value.id == 'self' and target.attr == 'context'):
                            bound_context = same_context
                for call in ast.walk(statement):
                    if not isinstance(call, ast.Call):
                        continue
                    if (method is constructor and isinstance(call.func, ast.Attribute)
                            and isinstance(call.func.value, ast.Name) and call.func.value.id == 'self'
                            and call.func.attr == '_build_console'):
                        scan(methods['_build_console'], False, bound_context)
                    if not isinstance(call.func, ast.Name) or call.func.id != 'NoticeReporter':
                        continue
                    argument = call.args[0] if len(call.args) == 1 and not call.keywords else None
                    direct = isinstance(argument, ast.Name) and argument.id == 'context' and local_context
                    stored = (isinstance(argument, ast.Attribute) and isinstance(argument.value, ast.Name)
                              and argument.value.id == 'self' and argument.attr == 'context' and bound_context)
                    receivers.append((owner.name, call.lineno, direct or stored))

        scan(constructor, any(argument.arg == 'context' for argument in constructor.args.args), False)
    return receivers


class DockNoticeStateTests(TestCase):
    def setUp(self):
        self.now = 0
        self.state = NoticeState(clock=lambda: self.now)
        self.state.set_status('就绪')

    def test_short_notice_is_still_and_restores_the_latest_running_status(self):
        self.state.show_notice('保存成功', 'success', 2000)
        self.state.reflow(0)
        self.state.set_status('运行中 · 第 2 步')
        self.now = 1
        self.state.advance()
        self.assertEqual(self.state.text, '已完成 · 保存成功')
        self.assertEqual(self.state.offset, 0)
        self.now = 2
        self.state.advance()
        self.assertEqual(self.state.text, '运行中 · 第 2 步')
        self.assertFalse(self.state.active)

    def test_overflow_starts_at_the_beginning_and_keeps_the_tail_readable(self):
        self.state.show_notice('长消息', 'warning', 1000)
        self.state.reflow(200)
        self.now = .5
        self.state.advance()
        self.assertEqual(self.state.offset, 0)
        self.now = 6
        self.state.advance()
        self.assertEqual(self.state.offset, 200)
        self.assertTrue(self.state.active)
        self.now = 7
        self.state.advance()
        self.assertFalse(self.state.active)

    def test_new_message_replaces_the_previous_deadline(self):
        self.state.show_notice('先前消息', 'info', 1000)
        self.state.reflow(0)
        self.now = .9
        self.state.show_notice('后来的消息', 'error', 3000)
        self.state.reflow(0)
        self.now = 1.1
        self.state.advance()
        self.assertEqual(self.state.text, '错误 · 后来的消息')
        self.now = 3.9
        self.state.advance()
        self.assertEqual(self.state.text, '就绪')

    def test_resize_restarts_reading_and_extends_time_for_a_wider_overflow(self):
        self.state.show_notice('消息', 'info', 1000)
        self.state.reflow(40)
        self.now = 1.5
        self.state.advance()
        self.assertGreater(self.state.offset, 0)
        self.state.reflow(200)
        self.assertEqual(self.state.offset, 0)
        self.now = 7.5
        self.state.advance()
        self.assertTrue(self.state.active)
        self.assertEqual(self.state.offset, 200)

    def test_multiline_text_is_one_line_in_the_dock_and_preserved_in_tooltip(self):
        self.state.show_notice('第一行\n第二行', 'danger', 2000)
        self.assertEqual(self.state.text, '错误 · 第一行 第二行')
        self.assertEqual(self.state.full_text, '错误 · 第一行\n第二行')


class MainPageNoticeTests(TestCase):
    def test_reporter_delivers_one_complete_notice_to_the_shared_sink(self):
        context = SimpleNamespace(report_notice=Mock())
        reporter = NoticeReporter(context)
        reporter.show_message('插件已安装 · 完整结果', 'success', 9000)
        context.report_notice.assert_called_once_with('插件已安装 · 完整结果', 'success', 9000)

    def test_context_records_the_complete_notice_and_emits_it_once(self):
        context = SimpleNamespace(log=Mock(), dockNoticeRequested=SimpleNamespace(emit=Mock()))
        AppContext.report_notice(context, '插件安装结果\n完整明细', 'success', 9000)
        context.log.assert_called_once_with('[已完成] 插件安装结果\n完整明细')
        context.dockNoticeRequested.emit.assert_called_once_with('插件安装结果\n完整明细', 'success', 9000)

    def test_main_pages_have_no_banner_widgets_in_their_layouts(self):
        root = Path(__file__).parents[1] / 'src/macroflow/ui/qt/pages'
        for name in ('scripts', 'workflows', 'modules', 'plugins', 'settings', 'logs'):
            with self.subTest(page=name):
                source = (root / f'{name}.py').read_text(encoding='utf-8')
                tree = ast.parse(source)
                self.assertFalse(any(isinstance(node, ast.Call)
                                     and isinstance(node.func, ast.Name)
                                     and node.func.id == 'NoticeBanner'
                                     for node in ast.walk(tree)))
                receivers = _notice_reporter_contexts(tree)
                self.assertTrue(receivers, '主页面缺少 NoticeReporter')
                for owner, line, same_context in receivers:
                    self.assertTrue(same_context, f'{owner}:{line} 未接入构造参数 context')

    def test_constructor_receiver_forms_reject_none_and_other_contexts(self):
        for binding in ('context', 'None', 'other.context'):
            for receiver in ('context', 'self.context', 'None', 'other.context'):
                with self.subTest(binding=binding, receiver=receiver):
                    tree = ast.parse('class Page:\n'
                                     '    def __init__(self, context):\n'
                                     f'        self.context = {binding}\n'
                                     f'        self.notice = NoticeReporter({receiver})\n')
                    actual = _notice_reporter_contexts(tree)
                    expected = receiver == 'context' or (receiver == 'self.context' and binding == 'context')
                    self.assertEqual(len(actual), 1)
                    self.assertIs(actual[0][2], expected)

    def test_build_console_receivers_require_the_bound_constructor_context(self):
        for binding in ('context', 'None', 'other.context'):
            for receiver in ('context', 'self.context', 'None', 'other.context'):
                with self.subTest(binding=binding, receiver=receiver):
                    tree = ast.parse('class Page:\n'
                                     '    def __init__(self, context):\n'
                                     f'        self.context = {binding}\n'
                                     '        self._build_console()\n'
                                     '    def _build_console(self):\n'
                                     '        context = self.context\n'
                                     f'        self.notice = NoticeReporter({receiver})\n')
                    actual = _notice_reporter_contexts(tree)
                    expected = binding == 'context' and receiver in ('context', 'self.context')
                    self.assertEqual(len(actual), 1)
                    self.assertIs(actual[0][2], expected)

    def test_actual_page_reporter_mutations_are_rejected(self):
        root = Path(__file__).parents[1] / 'src/macroflow/ui/qt/pages'
        for name in ('scripts', 'workflows', 'modules', 'plugins', 'settings', 'logs'):
            for replacement in ('None', 'other.context'):
                with self.subTest(page=name, replacement=replacement):
                    tree = ast.parse((root / f'{name}.py').read_text(encoding='utf-8'))
                    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                             and isinstance(node.func, ast.Name) and node.func.id == 'NoticeReporter']
                    self.assertTrue(calls)
                    for call in calls:
                        call.args = [ast.parse(replacement, mode='eval').body]
                    receivers = _notice_reporter_contexts(tree)
                    self.assertTrue(receivers)
                    self.assertTrue(all(not same_context for owner, line, same_context in receivers))

    def test_dock_keeps_full_notice_tooltip_during_runtime_status_refresh(self):
        state = NoticeState()
        state.show_notice('第一行\n完整的第二行', 'success', 1000)
        label = Mock(_state=state, _shown_text='', _shown_full_text='', _shown_tone='')
        label._refresh = partial(DockNoticeLabel._refresh, label)
        with patch.object(QLabel, 'setText'):
            label._refresh()
            DockNoticeLabel.setText(label, '运行中 · 新步骤')
            label._refresh()
        label.setToolTip.assert_called_once_with('已完成 · 第一行\n完整的第二行')
        label.setAccessibleName.assert_called_once_with('已完成 · 第一行\n完整的第二行')
        self.assertEqual(state.status, '运行中 · 新步骤')

    def test_scrolling_paints_inside_the_label_clip_and_keeps_full_text(self):
        state = NoticeState(clock=lambda: 0)
        state.show_notice('消息', 'info', 1000)
        state.reflow(120)
        state.offset = 40
        label = Mock(_state=state)
        label.contentsRect.return_value = QRect(0, 0, 80, 20)
        label.fontMetrics.return_value.horizontalAdvance.return_value = 200
        with patch('macroflow.ui.qt.widgets.dock_notice.QPainter') as painter:
            DockNoticeLabel.paintEvent(label, Mock())
        painter.return_value.setClipRect.assert_called_once_with(QRect(0, 0, 80, 20))
        args = painter.return_value.drawText.call_args.args
        self.assertEqual(args[0], QRectF(-40, 0, 200, 20))
        self.assertEqual(args[2], '提示 · 消息')
