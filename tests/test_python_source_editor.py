import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QPointF, QRect, QRectF, QSize

from macroflow.services.document_drafts import restore_script, update_drafts
from macroflow.services.session import ScriptSession
from macroflow.services.source_buffer import PythonSourceBuffer
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages.scripts import ScriptsPage
from macroflow.ui.qt.python_source_editor import PythonSourceEditor, _LineNumbers, python_token_spans


class ActionGutterTests(unittest.TestCase):
    def test_adjacent_action_buttons_fit_to_the_left_of_line_numbers(self):
        first = Mock()
        second = Mock()
        last = Mock()
        first.blockNumber.return_value = 5
        second.blockNumber.return_value = 6
        first.next.return_value = second
        second.next.return_value = last
        last.isValid.return_value = False

        gutter = Mock(buttons=[])
        gutter.width.return_value = 55
        gutter.height.return_value = 100
        gutter.code.firstVisibleBlock.return_value = first
        gutter.code.action_ranges = [SimpleNamespace(line=6), SimpleNamespace(line=7)]
        gutter.code.fontMetrics.return_value.height.return_value = 22
        gutter.code.blockBoundingGeometry.side_effect = [QRectF(0, 4, 100, 22), QRectF(0, 26, 100, 22)] * 2
        gutter.code.contentOffset.return_value = QPointF(0, 0)
        event = Mock()
        event.rect.return_value = QRect(0, 0, 55, 100)
        first_button, second_button = Mock(), Mock()
        with (
            patch('macroflow.ui.qt.python_source_editor.QToolButton', side_effect=[first_button, second_button]),
            patch('macroflow.ui.qt.python_source_editor.QPainter') as painter,
        ):
            _LineNumbers.refresh_buttons(gutter)
            _LineNumbers.paintEvent(gutter, event)

        first_button.setGeometry.assert_called_once_with(4, 5, 24, 20)
        second_button.setGeometry.assert_called_once_with(4, 27, 24, 20)
        first_button.setIcon.assert_called_once_with(gutter.action_icon)
        first_button.setIconSize.assert_called_once_with(QSize(16, 16))
        line_start_positions = [call.args[0] for call in painter.return_value.drawText.call_args_list]
        self.assertEqual(line_start_positions, [32, 32])


class PythonEditorModeTests(unittest.TestCase):
    def setUp(self):
        source = 'def main(ctx): pass\n'
        self.buffer = PythonSourceBuffer(source, 'utf-8', '\n', '', source)
        code = Mock(read_only=True, text='')
        code.isReadOnly.side_effect = lambda: code.read_only
        code.setReadOnly.side_effect = lambda value: setattr(code, 'read_only', value)
        code.toPlainText.side_effect = lambda: code.text
        code.setPlainText.side_effect = lambda value: setattr(code, 'text', value)
        self.editor = SimpleNamespace(
            _buffer=None, _session=None, _location='', code=code,
            location=Mock(), state=Mock(), _timer=Mock(), edit_button=Mock(),
            save_button=Mock(), find_button=Mock(), external_button=Mock(),
            _check_syntax=Mock(), _show_position=Mock(),
        )
        self.editor._refresh_controls = lambda: PythonSourceEditor._refresh_controls(self.editor)
        self.enterContext(patch('macroflow.ui.qt.python_source_editor.QSignalBlocker'))
        PythonSourceEditor.bind(self.editor, self.buffer, 'entry.py')

    def test_enter_and_exit_editing_preserve_unsaved_source(self):
        editor = self.editor
        self.assertTrue(editor.code.isReadOnly())
        editor.edit_button.setText.assert_called_with('编辑源码')
        editor.edit_button.setAccessibleName.assert_called_with('编辑源码')
        editor.code.setPlainText.reset_mock()

        PythonSourceEditor._toggle_editing(editor)
        self.assertFalse(editor.code.isReadOnly())
        editor.code.setFocus.assert_called_once_with()
        editor.edit_button.setText.assert_called_with('结束编辑')
        editor.edit_button.setAccessibleName.assert_called_with('结束编辑')

        self.buffer.text += '# unsaved edit\n'
        editor.code.text = self.buffer.text
        PythonSourceEditor._toggle_editing(editor)
        self.assertTrue(editor.code.isReadOnly())
        self.assertEqual(editor.code.toPlainText(), self.buffer.text)
        self.assertTrue(self.buffer.dirty)
        editor.save_button.setEnabled.assert_called_with(True)
        editor.code.setPlainText.assert_not_called()

    def test_same_document_refresh_keeps_mode_and_new_document_locks_source(self):
        editor = self.editor
        PythonSourceEditor._toggle_editing(editor)
        PythonSourceEditor.bind(editor, self.buffer, 'entry.py')
        self.assertFalse(editor.code.isReadOnly())

        self.buffer.text += '# parameter edit\n'
        PythonSourceEditor.bind(editor, self.buffer, 'entry.py')
        self.assertFalse(editor.code.isReadOnly())
        self.assertEqual(editor.code.toPlainText(), self.buffer.text)

        self.buffer.saved_text = self.buffer.text
        PythonSourceEditor.bind(editor, self.buffer, 'saved-as.py')
        self.assertFalse(editor.code.isReadOnly())

        other = PythonSourceBuffer('def main(ctx): return 2\n', 'utf-8', '\n', '')
        PythonSourceEditor.bind(editor, other, 'other.py')
        self.assertTrue(editor.code.isReadOnly())
        editor.edit_button.setEnabled.assert_called_with(True)
        PythonSourceEditor.bind(editor, None, '')
        self.assertTrue(editor.code.isReadOnly())
        editor.edit_button.setEnabled.assert_called_with(False)


class PythonEditorDocumentTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / 'entry.py'
        self.original = b'def main(ctx):\r\n    pass\r\n'
        self.path.write_bytes(self.original)
        self.session = ScriptSession.load(self.path)
        self.buffer = self.session.source_buffer

    def test_save_validates_without_executing_and_preserves_codec_and_newlines(self):
        original = '# coding: cp1252\r\n# é\r\ndef main(ctx): pass\r\n'.encode('cp1252')
        self.path.write_bytes(original)
        session = ScriptSession.load(self.path)
        buffer = session.source_buffer
        self.assertEqual(buffer.encoding, 'cp1252')
        buffer.text += 'raise RuntimeError("do not run while saving")\n'
        self.assertTrue(session.dirty)
        session.save()
        self.assertEqual(self.path.read_bytes(), original + b'raise RuntimeError("do not run while saving")\r\n')
        self.assertFalse(session.dirty)
        self.assertIs(session.source_buffer, buffer)

    def test_invalid_edit_keeps_disk_and_dirty_buffer(self):
        for data, error in (('def main(ctx)\n    pass\n', SyntaxError), ('x = 1\n', ValueError),
                            ('def main(ctx): return\nbreak\n', SyntaxError),
                            ('MACROFLOW = {"files": 42}\ndef main(ctx): pass\n', ValueError)):
            with self.subTest(data=data):
                self.buffer.text = data
                with self.assertRaises(error):
                    self.session.save()
                self.assertTrue(self.session.dirty)
                self.assertEqual(self.path.read_bytes(), self.original)

    def test_recovered_draft_protects_external_changes_and_can_save_as(self):
        self.buffer.text += '# Studio edit\n'
        settings = {}
        self.assertTrue(update_drafts(settings, self.session, None, recovery_pending=False))
        self.path.write_bytes(b'def main(ctx): return 2\r\n')
        restored = restore_script(settings, None, lambda _session: None)
        self.assertTrue(restored.dirty)
        self.assertEqual(restored.source_buffer.text, self.buffer.text)
        with self.assertRaisesRegex(ValueError, '磁盘上变化'):
            restored.save()
        target = self.path.with_name('copy.py')
        restored.save(target)
        self.assertEqual(target.read_bytes(), self.original + b'# Studio edit\r\n')
        self.assertEqual(self.path.read_bytes(), b'def main(ctx): return 2\r\n')
        self.assertFalse(restored.dirty)

    def test_recovered_draft_already_on_disk_saves_without_rewriting(self):
        self.buffer.text += '# Studio edit\n'
        settings = {}
        update_drafts(settings, self.session, None, recovery_pending=False)
        current = self.buffer.encoded()
        self.path.write_bytes(current)
        restored = restore_script(settings, None, lambda _session: None)
        self.assertTrue(restored.dirty)

        with patch('macroflow.script_source.atomic_write') as write:
            self.assertEqual(restored.save(), self.path)

        write.assert_not_called()
        self.assertEqual(self.path.read_bytes(), current)
        self.assertFalse(restored.dirty)
        self.assertEqual(restored.source_buffer.digest, sha256(current).hexdigest())
        self.assertTrue(update_drafts(settings, restored, None, recovery_pending=False))
        self.assertNotIn('editor_draft', settings)

    def test_missing_or_divergent_source_keeps_the_pending_edit(self):
        sources = ('def main(ctx): pass\n',
                   'from macroflow.script_code import sequence, wait\n'
                   'def build_script():\n    return sequence(wait(1), settings={})\n')
        for source in sources:
            for disk in (None, (source + '# external\n').encode()):
                with self.subTest(source=source, disk=disk):
                    self.path.write_text(source, encoding='utf-8')
                    session = ScriptSession.load(self.path)
                    session.source_buffer.text += '# Studio edit\n'
                    if disk is None:
                        self.path.unlink()
                    else:
                        self.path.write_bytes(disk)

                    with self.assertRaisesRegex(ValueError, '磁盘上变化'):
                        session.save()

                    self.assertTrue(session.dirty)
                    self.assertIn('# Studio edit\n', session.source_buffer.text)
                    self.assertEqual(self.path.read_bytes() if self.path.exists() else None, disk)

    def test_returning_to_saved_text_clears_the_pending_draft(self):
        settings = {}
        original = self.buffer.text
        self.buffer.text += '# changed\n'
        self.assertTrue(update_drafts(settings, self.session, None, recovery_pending=False))
        self.buffer.text = original
        self.assertTrue(update_drafts(settings, self.session, None, recovery_pending=False))
        self.assertNotIn('editor_draft', settings)

    def test_save_as_copies_dependencies_referenced_by_the_edit(self):
        (self.path.parent / 'local_util.py').write_text('answer = 2\n', encoding='utf-8')
        self.buffer.text = 'import local_util\ndef main(ctx): return local_util.answer\n'
        target = self.path.parent / 'copy' / 'entry.py'
        self.session.save(target)
        self.assertTrue(target.with_name('local_util.py').is_file())
        self.assertIn('import local_util', target.read_text(encoding='utf-8'))
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_page_saves_dirty_source_before_using_the_source_run_entry(self):
        self.buffer.text += '# edit\n'
        context = SimpleNamespace(playback=SimpleNamespace(running=False), recording=SimpleNamespace(running=False),
                                  script_globals_enabled=True, run_referenced_script=Mock(return_value=True))
        page = SimpleNamespace(context=context, repeat_spin=Mock(value=Mock(return_value=2)),
                               _session=lambda: self.session, _source_document=ScriptsPage._source_document,
                               save_if_dirty=Mock(return_value=False))
        self.assertFalse(ScriptsPage.run_all(page))
        context.run_referenced_script.assert_not_called()
        page.save_if_dirty.return_value = True
        self.assertTrue(ScriptsPage.run_all(page))
        context.run_referenced_script.assert_called_once_with(self.path, 2, include_global_modules=True)

    def test_start_script_honors_dirty_source_before_f9_execution(self):
        self.buffer.text = 'def main(ctx)\n    pass\n'
        ctx = SimpleNamespace(script_session=self.session, scriptChanged=Mock(), statusChanged=Mock(),
                              script_globals_enabled=False, _play_script=Mock(return_value=True),
                              save_script=self.session.save)
        self.assertFalse(AppContext.start_script(ctx))
        ctx._play_script.assert_not_called()
        self.buffer.text = 'def main(ctx): return 42\n'
        self.assertTrue(AppContext.start_script(ctx))
        self.assertIn('42', self.path.read_text(encoding='utf-8'))
        ctx._play_script.assert_called_once()

    def test_tokenizer_handles_multiline_and_utf16_offsets(self):
        spans = python_token_spans('"""abc\n世界"""\n"😀"; return 1 # hi\n')
        self.assertEqual(spans[0], [(0, 6, 'string')])
        self.assertEqual(spans[1], [(0, 5, 'string')])
        self.assertIn((6, 6, 'keyword'), spans[2])
        self.assertIn((13, 1, 'number'), spans[2])
        self.assertIn((15, 4, 'comment'), spans[2])
