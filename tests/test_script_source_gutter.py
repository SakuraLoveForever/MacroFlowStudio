"""Editable action source keeps native playback and legacy metadata intact."""
import ast
import tempfile
import unittest
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from unittest.mock import Mock
from types import MethodType, SimpleNamespace

from hypothesis import example, given, settings, strategies as st

from macroflow.core import storage
from macroflow.core.models import MacroScript
from macroflow.services.session import ScriptSession
from macroflow.ui.qt import script_editor_window as source_window
from macroflow.ui.qt.python_source_editor import PythonSourceEditor


def source_editor_owner(session, *, active_session=None):
    """Bind real shared-window and undo-block methods to pure boundary objects."""
    cursor = Mock(spec_set=('position', 'beginEditBlock', 'select', 'insertText',
                            'endEditBlock', 'setPosition'))
    cursor.position.return_value = len(session.source_buffer.text)
    editor = SimpleNamespace(_buffer=session.source_buffer,
                             code=SimpleNamespace(textCursor=Mock(return_value=cursor), setTextCursor=Mock()),
                             _check_syntax=Mock(), _refresh_controls=Mock())
    editor.refresh_source = Mock(wraps=MethodType(PythonSourceEditor.refresh_source, editor))
    owner = SimpleNamespace(session=session, python_editor=editor, banner=Mock(),
                            context=SimpleNamespace(module_objects={}, script_session=active_session,
                                                    scriptChanged=Mock()))
    owner._edit_source_action = MethodType(source_window.ScriptEditorWindow._edit_source_action, owner)
    return owner, cursor


class ScriptSourceGutterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'script.py'

    def test_native_plan_exposes_multiline_action_span_and_saves_only_its_call(self):
        original = ('from macroflow.script_code import sequence, wait, click\n\n'
                    'def build_script():\n    return sequence(\n'
                    '        # 保留这个注释 😀\n        click(\n            20, 30,\n'
                    '            button="left",\n        ), # 保留行尾\n'
                    '        wait(80),\n        settings={},\n    )\n')
        self.path.write_text(original, encoding='utf-8')
        session = ScriptSession.load(self.path)
        spans = session.source_actions()
        self.assertEqual([(span.line, span.end_line) for span in spans], [(6, 9), (10, 10)])
        value = dict(spans[0].action, x=42)
        session.replace_source_action(spans[0], value)
        self.assertIn('# 保留这个注释 😀\n', session.source_buffer.text)
        self.assertIn(' # 保留行尾\n        wait(80),\n        settings={},\n    )\n', session.source_buffer.text)
        session.save()
        self.assertEqual(storage.load_script(self.path).actions[0]['x'], 42)
        self.assertFalse(session.dirty)

    def test_legacy_sidecar_password_binding_ids_and_comments_survive_modal_edit(self):
        from macroflow.script_sidecar import save_legacy_plan
        from macroflow.script_metadata import script_metadata_path
        plan = MacroScript(name='legacy', actions=[
            {'type': 'ssjj_create_and_join_room', 'channel': 'challenge', 'mode': 'zombie_siege',
             'difficulty': 1, 'room_password': 'abc12', 'action_id': 'room'},
            {'type': 'delay', 'ms': 75, 'action_id': 'pause'},
        ], settings={'category': 'challenge'})
        save_legacy_plan(plan, self.path)
        original = self.path.read_text(encoding='utf-8').replace('def build_script():', '# 😀 note\ndef build_script():')
        self.path.write_text(original, encoding='utf-8')
        session = ScriptSession.load(self.path)
        spans = session.source_actions()
        session.replace_source_action(spans[1], dict(spans[1].action, ms=120))
        self.assertNotIn('abc12', session.source_buffer.text)
        self.assertIn('# 😀 note\n', session.source_buffer.text)
        session.save()
        loaded = storage.load_script(self.path)
        self.assertEqual(loaded.actions[0]['room_password'], 'abc12')
        self.assertEqual([row['action_id'] for row in loaded.actions], ['room', 'pause'])
        self.assertEqual(loaded.actions[1]['ms'], 120)
        self.assertTrue(script_metadata_path(self.path).is_file())

    def test_native_source_manual_edit_is_validated_before_disk_write(self):
        self.path.write_text('from macroflow.script_code import sequence, wait\ndef build_script():\n    return sequence(wait(1), settings={})\n', encoding='utf-8')
        session = ScriptSession.load(self.path)
        original = self.path.read_bytes()
        session.source_buffer.text = 'def build_script(:\n'
        with self.assertRaises(SyntaxError):
            session.save()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertTrue(session.dirty)

    def test_legacy_metadata_external_edit_rejects_save(self):
        from macroflow.script_sidecar import save_legacy_plan
        from macroflow.script_metadata import script_metadata_path
        save_legacy_plan(MacroScript(name='legacy', actions=[{'type': 'delay', 'ms': 1}]), self.path)
        session = ScriptSession.load(self.path)
        session.source_buffer.text += '# local\n'
        self.path.write_bytes(session.source_buffer.encoded())
        meta = script_metadata_path(self.path)
        meta.write_bytes(meta.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, '磁盘上变化'):
            session.save()

    def test_new_and_json_documents_have_python_source_without_writing_on_open(self):
        session = ScriptSession.new('new')
        session.script.actions = [{'type': 'delay', 'ms': 1}]
        self.assertIn('def build_script():', session.source_buffer.text)
        self.assertEqual(len(session.source_actions()), 1)
        self.assertFalse(list(self.root.iterdir()))
        json_path = self.root / 'old.json'
        storage.save_script(session.script, json_path)
        legacy = ScriptSession.load(json_path)
        self.assertIn('def build_script():', legacy.source_buffer.text)
        self.assertTrue(json_path.is_file())

    def test_source_draft_keeps_native_plan_edits_and_metadata(self):
        self.path.write_text('from macroflow.script_code import sequence, wait\ndef build_script():\n    return sequence(wait(1), settings={})\n', encoding='utf-8')
        session = ScriptSession.load(self.path)
        session.source_buffer.text = session.source_buffer.text.replace('wait(1)', 'wait(2)')
        restored = ScriptSession.from_draft(session.to_draft())
        self.assertIn('wait(2)', restored.source_buffer.text)
        self.assertTrue(restored.dirty)

    def test_recovered_action_draft_already_on_disk_saves_without_rewriting(self):
        original = ('from macroflow.script_code import sequence, wait\n'
                    'def build_script():\n    return sequence(wait(1), settings={})\n')
        self.path.write_text(original, encoding='utf-8')
        session = ScriptSession.load(self.path)
        session.source_buffer.text = session.source_buffer.text.replace('wait(1)', 'wait(2)')
        draft = session.to_draft()
        current = session.source_buffer.encoded()
        self.path.write_bytes(current)
        restored = ScriptSession.from_draft(draft)
        self.assertTrue(restored.dirty)

        with patch('macroflow.script_source.atomic_write') as write:
            self.assertEqual(restored.save(), self.path)

        write.assert_not_called()
        self.assertEqual(self.path.read_bytes(), current)
        self.assertEqual(restored.actions[0]['ms'], 2)
        self.assertFalse(restored.dirty)
        self.assertEqual(restored.source_buffer.digest, sha256(current).hexdigest())

    def test_handwritten_literal_ctx_action_is_editable_without_executing_source(self):
        original = 'def main(ctx):\n    ctx.action("delay", ms=10)\n    ctx.action("delay", ms=dynamic())\n'
        self.path.write_text(original, encoding='utf-8')
        session = ScriptSession.load(self.path)
        spans = session.source_actions()
        self.assertEqual(len(spans), 1)
        session.replace_source_action(spans[0], dict(spans[0].action, ms=30))
        session.save()
        tree = ast.parse(self.path.read_text(encoding='utf-8'))
        self.assertEqual(ast.literal_eval(tree.body[0].body[0].value.args[0])['ms'], 30)
        self.assertIn('ms=dynamic()', self.path.read_text(encoding='utf-8'))

    def test_reordered_legacy_rows_keep_their_metadata_identity_when_visually_edited(self):
        from macroflow.script_sidecar import save_legacy_plan
        save_legacy_plan(MacroScript(name='legacy', actions=[
            {'type': 'delay', 'ms': 11, 'action_id': 'first'},
            {'type': 'delay', 'ms': 22, 'action_id': 'second'},
        ]), self.path)
        session = ScriptSession.load(self.path)
        buffer = session.source_buffer
        buffer.text = buffer.text.replace('wait(11)', 'wait(99)').replace('wait(22)', 'wait(11)').replace('wait(99)', 'wait(22)')
        first = session.source_actions()[0]
        self.assertEqual(first.action['action_id'], 'second')
        session.replace_source_action(first, dict(first.action, ms=23))
        session.save()
        self.assertEqual([(row['ms'], row['action_id']) for row in storage.load_script(self.path).actions],
                         [(23, 'second'), (11, 'first')])

    def test_legacy_hidden_only_edit_is_dirty_and_survives_save(self):
        from macroflow.script_sidecar import save_legacy_plan
        save_legacy_plan(MacroScript(name='legacy', actions=[{
            'type': 'ssjj_create_and_join_room', 'channel': 'challenge', 'mode': 'zombie_siege',
            'difficulty': 1, 'room_password': 'abc12', 'action_id': 'room'},
        ]), self.path)
        session = ScriptSession.load(self.path)
        before = session.source_buffer.text
        span = session.source_actions()[0]
        session.replace_source_action(span, dict(span.action, room_password='def34'))
        self.assertEqual(session.source_buffer.text, before)
        self.assertTrue(session.dirty)
        session.save()
        self.assertEqual(storage.load_script(self.path).actions[0]['room_password'], 'def34')

    def test_running_edited_json_uses_buffer_actions_and_keeps_legacy_file(self):
        from macroflow.ui.qt.context import AppContext
        path = self.root / 'old.json'
        storage.save_script(MacroScript(name='old', actions=[{'type': 'delay', 'ms': 11}]), path)
        original = path.read_bytes()
        session = ScriptSession.load(path)
        session.source_buffer.text = session.source_buffer.text.replace('wait(11', 'wait(22')
        context = SimpleNamespace(script_session=session, save_script=Mock(), scriptChanged=Mock(),
                                  statusChanged=Mock(), _play_script=Mock(return_value=True), script_globals_enabled=True)
        self.assertTrue(AppContext.start_script(context))
        self.assertEqual(context._play_script.call_args.args[0].actions[0]['ms'], 22)
        context.save_script.assert_not_called()
        self.assertEqual(path.read_bytes(), original)

    def test_running_edited_text_uses_buffer_actions_instead_of_original_file(self):
        from macroflow.ui.qt.context import AppContext
        path = self.root / 'old.txt'
        path.write_text('自瞄()\n', encoding='utf-8')
        session = ScriptSession.load(path)
        span = session.source_actions()[0]
        session.replace_source_action(span, dict(span.action, seconds=5))
        context = SimpleNamespace(script_session=session, save_script=Mock(), scriptChanged=Mock(),
                                  statusChanged=Mock(), _play_script=Mock(return_value=True),
                                  run_referenced_script=Mock(), script_globals_enabled=True)
        self.assertTrue(AppContext.start_script(context))
        self.assertEqual(context._play_script.call_args.args[0].actions[0]['seconds'], 5)
        context.run_referenced_script.assert_not_called()

    def test_save_as_rebases_only_reference_literal_and_adopts_saved_buffer(self):
        child = self.root / 'child.py'
        child.write_text('def main(ctx): pass\n', encoding='utf-8')
        self.path.write_text('from macroflow.script_code import sequence, run_script\n'
                             '# keep\ndef build_script():\n'
                             '    return sequence(run_script("./child.py"), settings={})\n', encoding='utf-8')
        session = ScriptSession.load(self.path)
        identifier = session.actions[0]['action_id']
        session.source_buffer.text += '# local\n'
        target = self.root / 'copy' / 'script.py'
        session.save(target)
        self.assertFalse(session.dirty)
        self.assertEqual(session.source_buffer.text, target.read_text(encoding='utf-8'))
        self.assertIn('# keep\n', session.source_buffer.text)
        self.assertEqual(storage.load_script(target).actions[0]['script'], str(child.resolve()))
        self.assertEqual(storage.load_script(target).actions[0]['action_id'], identifier)

    def test_recorded_model_edits_are_reflected_in_python_view(self):
        session = ScriptSession.new('new')
        session.script.actions = [{'type': 'delay', 'ms': 11}]
        session.source_buffer.text = session.source_buffer.text.replace('wait(11', 'wait(22')
        session.synchronize_source()
        session.add_action({'type': 'delay', 'ms': 33})
        self.assertIn('wait(22', session.source_buffer.text)
        self.assertIn('wait(33', session.source_buffer.text)

    def test_shared_window_gutter_handler_applies_the_existing_parameter_dialog_to_its_source_call(self):
        self.path.write_text('from macroflow.script_code import sequence, wait\n'
                             'def build_script():\n    return sequence(wait(11), wait(22), settings={})\n', encoding='utf-8')
        session = ScriptSession.load(self.path)
        first, second = session.source_actions()
        owner, _cursor = source_editor_owner(session)
        dialog = Mock()
        dialog.exec.return_value = source_window.QDialog.Accepted
        dialog.value.return_value = dict(second.action, ms=33)
        with patch.object(source_window, 'ActionDialog', return_value=dialog) as factory:
            owner._edit_source_action(second)
        self.assertEqual([span.action['ms'] for span in session.source_actions()], [11, 33])
        self.assertEqual(factory.call_args.args[1]['ms'], 22)
        self.assertIs(factory.call_args.args[0], owner)
        owner.python_editor.refresh_source.assert_called_once_with()
        owner.context.scriptChanged.emit.assert_called_once_with()
        dialog.deleteLater.assert_called_once_with()
        with patch.object(source_window, 'ActionDialog', return_value=dialog) as factory:
            owner._edit_source_action(first)
        factory.assert_not_called()
        self.assertIn('代码已变化', owner.banner.show_message.call_args.args[0])

    def test_canceling_a_source_parameter_dialog_keeps_the_document_clean(self):
        self.path.write_text('from macroflow.script_code import sequence, wait\n'
                             'def build_script():\n    return sequence(wait(11), settings={})\n', encoding='utf-8')
        session = ScriptSession.load(self.path)
        span = session.source_actions()[0]
        owner, cursor = source_editor_owner(session)
        dialog = Mock()
        dialog.exec.return_value = source_window.QDialog.Rejected
        with patch.object(source_window, 'ActionDialog', return_value=dialog):
            owner._edit_source_action(span)
        self.assertFalse(session.dirty)
        dialog.value.assert_not_called()
        owner.python_editor.refresh_source.assert_not_called()
        owner.context.scriptChanged.emit.assert_not_called()
        cursor.beginEditBlock.assert_not_called()
        dialog.deleteLater.assert_called_once_with()

    def test_page_gutter_forwards_the_exact_span_to_the_existing_shared_window(self):
        from macroflow.ui.qt.pages.scripts import ScriptsPage
        span = object()
        owner = SimpleNamespace(_edit_source_action=Mock())
        ScriptsPage._edit_source_action(SimpleNamespace(_source_window=owner), span)
        owner._edit_source_action.assert_called_once_with(span)

    def test_page_gutter_without_a_shared_window_does_not_open_a_dialog(self):
        from macroflow.ui.qt.pages import scripts
        with (patch.object(source_window, 'ActionDialog') as shared_dialog,
              patch.object(scripts, 'ActionDialog') as old_dialog):
            scripts.ScriptsPage._edit_source_action(SimpleNamespace(_source_window=None), object())
        shared_dialog.assert_not_called()
        old_dialog.assert_not_called()

    @settings(max_examples=90, deadline=None)
    @example(values=[11, 22], selected=1, stage='accept', through_page=True, prior_history=False, dirty=False)
    @example(values=[11], selected=0, stage='cancel', through_page=False, prior_history=False, dirty=False)
    @example(values=[11], selected=0, stage='stale_before', through_page=False, prior_history=True, dirty=True)
    @example(values=[11], selected=0, stage='stale_during', through_page=False, prior_history=False, dirty=False)
    @given(values=st.lists(st.integers(1, 5000), min_size=1, max_size=8), selected=st.integers(0, 7),
           stage=st.sampled_from(('accept', 'cancel', 'stale_before', 'stale_during')),
           through_page=st.booleans(), prior_history=st.booleans(), dirty=st.booleans())
    def test_shared_source_modal_preserves_owner_buffer_history_and_unselected_calls(
            self, values, selected, stage, through_page, prior_history, dirty):
        from macroflow.ui.qt.pages import scripts
        selected %= len(values)
        original = ('from macroflow.script_code import sequence, wait\n# 保留😀\n'
                    'def build_script():\n    return sequence(\n'
                    + ''.join(f'        wait({value}), # row {index}\n' for index, value in enumerate(values))
                    + '        settings={},\n    )\n')
        self.path.write_text(original, encoding='utf-8')
        session, active = ScriptSession.load(self.path), ScriptSession.load(self.path)
        if dirty:
            session.source_buffer.text += '# existing unsaved text\n'
        if prior_history:
            session.checkpoint()
        buffer, history = session.source_buffer, session.history
        span = session.source_actions()[selected]
        owner, cursor = source_editor_owner(session, active_session=active)
        # The page's document is deliberately distinct from the shared source owner.
        page = SimpleNamespace(_source_window=owner, _session=lambda: active, context=owner.context,
                               python_editor=SimpleNamespace(refresh_source=Mock()), banner=Mock())
        if stage == 'stale_before':
            buffer.text += '# changed before opening\n'
        before, active_before = buffer.text, active.source_buffer.text
        history_before = deepcopy(history.__dict__)
        saved_state = buffer.saved_text, buffer.digest, deepcopy(buffer.saved_metadata)
        dialog = Mock(spec_set=('exec', 'value', 'deleteLater'))
        dialog.value.return_value = dict(span.action, ms=values[selected] + 6000)

        def execute():
            if stage == 'stale_during':
                buffer.text += '# changed during dialog\n'
            return source_window.QDialog.Rejected if stage == 'cancel' else source_window.QDialog.Accepted

        dialog.exec.side_effect = execute
        with (patch.object(source_window, 'ActionDialog', return_value=dialog) as factory,
              patch.object(scripts, 'ActionDialog', return_value=dialog) as old_factory):
            if through_page:
                scripts.ScriptsPage._edit_source_action(page, span)
            else:
                owner._edit_source_action(span)
        old_factory.assert_not_called()
        self.assertIs(owner.session, session)
        self.assertIs(session.source_buffer, buffer)
        self.assertIs(session.history, history)
        self.assertEqual(history.__dict__, history_before)
        self.assertEqual((buffer.saved_text, buffer.digest, buffer.saved_metadata), saved_state)
        self.assertEqual(active.source_buffer.text, active_before)
        self.assertEqual(self.path.read_text(encoding='utf-8'), original)
        if stage == 'stale_before':
            factory.assert_not_called()
            dialog.exec.assert_not_called()
            dialog.value.assert_not_called()
            dialog.deleteLater.assert_not_called()
        else:
            factory.assert_called_once()
            self.assertIs(factory.call_args.args[0], owner)
            self.assertEqual(factory.call_args.args[1], span.action)
            self.assertEqual([a['ms'] for a in factory.call_args.kwargs['actions']], values)
            dialog.exec.assert_called_once_with()
            dialog.deleteLater.assert_called_once_with()
            if stage != 'cancel':
                dialog.value.assert_called_once_with()
        accepted = stage == 'accept'
        expected = values.copy()
        if accepted:
            expected[selected] += 6000
            self.assertTrue(buffer.text.startswith(before[:span.start]))
            self.assertTrue(buffer.text.endswith(before[span.end:]))
            owner.python_editor.refresh_source.assert_called_once_with()
            owner.context.scriptChanged.emit.assert_called_once_with()
            self.assertEqual([c[0] for c in cursor.mock_calls],
                             ['position', 'beginEditBlock', 'select', 'insertText', 'endEditBlock', 'setPosition'])
            cursor.insertText.assert_called_once_with(buffer.text)
            cursor.setPosition.assert_called_once_with(min(cursor.position.return_value, len(buffer.text)))
            owner.python_editor.code.setTextCursor.assert_called_once_with(cursor)
            owner.python_editor._check_syntax.assert_called_once_with()
            owner.python_editor._refresh_controls.assert_called_once_with()
        else:
            self.assertEqual(buffer.text, before + ('# changed during dialog\n' if stage == 'stale_during' else ''))
            owner.python_editor.refresh_source.assert_not_called()
            owner.context.scriptChanged.emit.assert_not_called()
            self.assertEqual(cursor.mock_calls, [])
            owner.python_editor._check_syntax.assert_not_called()
            owner.python_editor._refresh_controls.assert_not_called()
        self.assertEqual([s.action['ms'] for s in session.source_actions()], expected)
        if stage.startswith('stale_'):
            self.assertIn('代码已变化', owner.banner.show_message.call_args.args[0])
        elif stage == 'cancel':
            dialog.value.assert_not_called()
            owner.banner.show_message.assert_not_called()
            self.assertEqual(session.dirty, dirty or prior_history)

    def test_legacy_metadata_is_rolled_back_when_source_write_fails(self):
        from macroflow.script_sidecar import save_legacy_plan
        from macroflow.script_metadata import script_metadata_path
        from macroflow.script_source import atomic_write
        save_legacy_plan(MacroScript(name='legacy', actions=[{'type': 'delay', 'ms': 1}]), self.path)
        session = ScriptSession.load(self.path)
        span = session.source_actions()[0]
        session.replace_source_action(span, dict(span.action, ms=2))
        original, metadata = self.path.read_bytes(), script_metadata_path(self.path).read_bytes()

        def save(target, raw):
            if target == self.path:
                raise OSError('fixture write failure')
            atomic_write(target, raw)

        with patch('macroflow.script_source.atomic_write', side_effect=save):
            with self.assertRaises(OSError):
                session.save()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(script_metadata_path(self.path).read_bytes(), metadata)

    def test_script_setting_changes_preserve_unsaved_action_code_and_comments(self):
        self.path.write_text('from macroflow.script_code import sequence, wait\n'
                             'def build_script():\n    return sequence(\n'
                             '        wait(11), # authored note\n        settings={},\n    )\n', encoding='utf-8')
        session = ScriptSession.load(self.path)
        session.source_buffer.text = session.source_buffer.text.replace('wait(11)', 'wait(22)')
        session.script.settings['repeat'] = 3
        self.assertIn('wait(22)', session.source_buffer.text)
        self.assertIn('# authored note', session.source_buffer.text)
        self.assertEqual(session.synchronize_source().settings['repeat'], 3)

    def test_action_insertion_and_reordering_preserve_existing_source_comments(self):
        self.path.write_text('from macroflow.script_code import sequence, wait\n'
                             'def build_script():\n    return sequence(\n'
                             '        wait(11), # first note\n        wait(22), # second note\n'
                             '        settings={},\n    )\n', encoding='utf-8')
        session = ScriptSession.load(self.path)
        session.source_buffer
        session.add_action({'type': 'delay', 'ms': 33}, index=1)
        self.assertIn('# first note', session.source_buffer.text)
        self.assertIn('# second note', session.source_buffer.text)
        self.assertEqual([row.action['ms'] for row in session.source_actions()], [11, 33, 22])
        session.move_action(2, -2)
        self.assertEqual([row.action['ms'] for row in session.source_actions()], [22, 11, 33])
        self.assertIn('wait(22), # second note', session.source_buffer.text)

    def test_clean_native_save_as_keeps_source_comments_and_a_clean_buffer(self):
        self.path.write_text('from macroflow.script_code import sequence, wait\n'
                             '# authored note\ndef build_script():\n'
                             '    return sequence(wait(11), settings={})\n', encoding='utf-8')
        session = ScriptSession.load(self.path)
        before = session.source_buffer.text
        target = self.root / 'copy.py'
        session.save(target)
        self.assertIn('# authored note', target.read_text(encoding='utf-8'))
        self.assertEqual(session.source_buffer.text, target.read_text(encoding='utf-8'))
        self.assertFalse(session.dirty)

    def test_page_run_and_selected_segment_do_not_save_native_code_implicitly(self):
        from macroflow.ui.qt.pages.scripts import ScriptsPage
        self.path.write_text('from macroflow.script_code import sequence, wait\n'
                             'def build_script():\n    return sequence(wait(11), settings={})\n', encoding='utf-8')
        session = ScriptSession.load(self.path)
        session.source_buffer.text = session.source_buffer.text.replace('wait(11)', 'wait(22)')
        page = SimpleNamespace(context=SimpleNamespace(playback=SimpleNamespace(running=False),
                               recording=SimpleNamespace(running=False), start_script=Mock(return_value=True)),
                               repeat_spin=Mock(value=Mock(return_value=1)), _session=lambda: session,
                               _source_document=lambda value: False, save_if_dirty=Mock(),
                               _current_source_row=lambda: 0, _selected_source_rows=lambda: [0],
                               segment_spin=Mock(value=Mock(return_value=2)))
        self.assertTrue(ScriptsPage.run_all(page))
        ScriptsPage.run_from_selected(page)
        ScriptsPage.run_segment(page)
        page.save_if_dirty.assert_not_called()
        self.assertEqual(page.context.start_script.call_args_list, [
            unittest.mock.call(repeats=1), unittest.mock.call(start_index=0, repeats=1),
            unittest.mock.call(segment=(0, 0), segment_repeats=2)])

    def test_legacy_insert_duplicate_and_remove_keep_existing_metadata_and_comments(self):
        from macroflow.script_sidecar import save_legacy_plan
        save_legacy_plan(MacroScript(name='legacy', actions=[
            {'type': 'delay', 'ms': 11, 'action_id': 'original'},
            {'type': 'delay', 'ms': 22, 'action_id': 'second'},
        ]), self.path)
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('wait(11),', 'wait(11), # keep me'), encoding='utf-8')
        session = ScriptSession.load(self.path)
        session.source_buffer
        session.add_action({'type': 'delay', 'ms': 11}, index=1)
        spans = session.source_actions()
        self.assertEqual([span.action['ms'] for span in spans], [11, 11, 22])
        self.assertEqual(spans[0].action['action_id'], 'original')
        self.assertNotEqual(spans[0].action['action_id'], spans[1].action['action_id'])
        self.assertIn('# keep me', session.source_buffer.text)
        session.remove_indices([1])
        self.assertEqual([span.action['action_id'] for span in session.source_actions()], ['original', 'second'])
        self.assertIn('# keep me', session.source_buffer.text)

    def test_settings_only_save_reconciles_clean_buffer_before_serialization(self):
        from macroflow.ui.qt.context import AppContext
        from macroflow.services.library_refresh import LibraryRefresh
        original = ('from macroflow.script_code import sequence, wait\n'
                    '# authored settings note\ndef build_script():\n'
                    '    return sequence(wait(11), settings={})\n')
        for through_context in (False, True):
            with self.subTest(through_context=through_context):
                self.path.write_text(original, encoding='utf-8')
                session = ScriptSession.load(self.path)
                self.assertFalse(session.source_buffer.dirty)
                session.checkpoint()
                session.script.settings['activation_window_enabled'] = True
                if through_context:
                    context = SimpleNamespace(script_session=session, recording=SimpleNamespace(running=False),
                                              settings={}, save_settings=Mock(), refresh_library=Mock(), library=[],
                                              _library_refresh=LibraryRefresh(Mock()), libraryRefreshChanged=Mock())
                    with patch.object(storage, 'archive_overwritten_script', return_value=self.path):
                        AppContext.save_script(context)
                else:
                    session.save()
                self.assertIn('# authored settings note', self.path.read_text(encoding='utf-8'))
                self.assertEqual(session.source_buffer.text, self.path.read_text(encoding='utf-8'))
                self.assertTrue(storage.load_script(self.path).settings['activation_window_enabled'])
                self.assertFalse(session.dirty)

    def test_real_settings_handlers_retain_dirty_source_and_write_live_settings(self):
        from macroflow.ui.qt.pages.scripts import ScriptsPage
        original = ('from macroflow.script_code import sequence, wait\n'
                    '# authored handler note\ndef build_script():\n'
                    '    return sequence(wait(11), settings={})\n')
        for name, setting in (('_apply_mojin_respawn', 'mojin_restart_on_respawn'),
                              ('_apply_activation_toggle', 'activation_window_enabled')):
            with self.subTest(handler=name):
                self.path.write_text(original, encoding='utf-8')
                session = ScriptSession.load(self.path)
                session.source_buffer.text = session.source_buffer.text.replace('wait(11)', 'wait(22)')
                page = SimpleNamespace(_loading=False, _session=lambda: session, _activation_signature=None,
                                       document_state=Mock(),
                                       _remember_activation_draft=Mock(), _refresh_activation_label=Mock())
                getattr(ScriptsPage, name)(page, True)
                self.assertTrue(session.script.settings[setting])
                self.assertIn('未保存', page.document_state.setText.call_args.args[0])
                session.save()
                self.assertTrue(storage.load_script(self.path).settings[setting])
                self.assertIn('wait(22)', session.source_buffer.text)
                self.assertIn('# authored handler note', session.source_buffer.text)
                self.assertFalse(session.dirty)

    def test_renaming_a_plan_keeps_its_name_when_syncing_code_and_adopts_save_as_name(self):
        self.path.write_text('from macroflow.script_code import sequence, wait\n'
                             'def build_script():\n    return sequence(wait(11), settings={})\n', encoding='utf-8')
        session = ScriptSession.load(self.path)
        session.source_buffer.text = session.source_buffer.text.replace('wait(11)', 'wait(22)')
        session.checkpoint()
        session.script.name = 'renamed'
        session.source_buffer
        session.synchronize_source()
        self.assertEqual(session.script.name, 'renamed')
        target = self.root / 'copy.py'
        session.save(target)
        self.assertEqual(session.script.name, 'copy')


if __name__ == '__main__':
    unittest.main()
