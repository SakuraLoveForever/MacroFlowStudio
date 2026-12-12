"""Script launcher checks using file fixtures, QtCore models and mocked controls."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from macroflow.services.library import LibraryItem, discover_library
from macroflow.services.library_refresh import LibraryRefresh
from macroflow.services.session import ScriptSession
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages import scripts


def save_context(session):
    context = SimpleNamespace(
        script_session=session, settings={}, library=[], module_objects={},
        recording=Mock(running=False), playback=SimpleNamespace(running=False),
        _library_refresh=LibraryRefresh(Mock()), _reference_preparation=None,
        statusChanged=Mock(), noticeRequested=Mock(), scriptChanged=Mock(),
        libraryRefreshChanged=Mock(), _append_log=Mock(), log=Mock(),
        save_settings=Mock(), refresh_library=Mock(), _finish_script_move=Mock())
    for name in ('save_script', 'request_save_script', 'reject_pending_script_save'):
        setattr(context, name, getattr(AppContext, name).__get__(context))
    return context


class ScriptLauncherTests(unittest.TestCase):
    def test_library_discovers_script_entries_and_excludes_python_helpers(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            entry = root / 'daily.py'
            entry.write_text('from common import setup\ndef main(ctx): setup(ctx)\n', encoding='utf-8')
            (root / 'common.py').write_text('def setup(ctx): pass\n', encoding='utf-8')
            (root / 'recorded.json').write_text('{"actions":[]}', encoding='utf-8')
            workflows = root / 'workflows'
            workflows.mkdir()
            (workflows / 'flow.json').write_text('{"steps":[]}', encoding='utf-8')
            with patch.multiple(scripts.storage, BASE_DIR=root, SCRIPTS_DIR=root, WORKFLOWS_DIR=workflows):
                library = discover_library()
            self.assertTrue(all(isinstance(item, LibraryItem) for item in library))
            self.assertEqual([(item.kind, item.path.relative_to(root)) for item in library],
                             [('script', Path('recorded.json')), ('script', Path('daily.py')),
                              ('workflow', Path('workflows/flow.json'))])

    def test_open_path_reports_success_cancellation_failure_and_busy(self):
        context = SimpleNamespace(playback=SimpleNamespace(running=False),
                                  recording=SimpleNamespace(running=False), open_script=Mock())
        page = SimpleNamespace(context=context, banner=Mock(), _confirm_discard=Mock(return_value=True))
        path = Path('scripts/new.py')
        self.assertTrue(scripts.ScriptsPage.open_path(page, path))
        context.open_script.assert_called_once_with(path)

        page._confirm_discard.return_value = False
        self.assertFalse(scripts.ScriptsPage.open_path(page, path))
        context.open_script.assert_called_once()

        page._confirm_discard.return_value = True
        context.open_script.side_effect = SyntaxError('bad source')
        self.assertFalse(scripts.ScriptsPage.open_path(page, path))
        self.assertIn('bad source', page.banner.show_message.call_args.args[0])

        context.recording.running = True
        self.assertFalse(scripts.ScriptsPage.open_path(page, path))
        self.assertEqual(context.open_script.call_count, 2)

    def test_direct_python_run_reloads_entry_without_saving_json(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'entry.py'
            path.write_text('def main(ctx): pass\n', encoding='utf-8')
            session = ScriptSession.load(path)
            path.write_text('MACROFLOW = {"modules":["updated"]}\ndef main(ctx): pass\n', encoding='utf-8')
            context = SimpleNamespace(playback=SimpleNamespace(running=False),
                                      recording=SimpleNamespace(running=False),
                                      _play_script=Mock(return_value=True), statusChanged=Mock(),
                                      _append_log=Mock(), script_globals_enabled=False)
            context.run_referenced_script = AppContext.run_referenced_script.__get__(context)
            page = SimpleNamespace(context=context, _session=lambda: session,
                                   _source_document=scripts.ScriptsPage._source_document,
                                   repeat_spin=Mock(value=Mock(return_value=3)), save_if_dirty=Mock())
            self.assertTrue(scripts.ScriptsPage.run_all(page))
            page.save_if_dirty.assert_not_called()
            context._play_script.assert_called_once()
            self.assertEqual(context._play_script.call_args.kwargs, {'repeats': 3, 'include_global_modules': False})
            action = context._play_script.call_args.args[0].actions[0]
            self.assertEqual(action['module_bindings'], {'updated': 'updated'})
            self.assertFalse(session.dirty)
            self.assertEqual(list(path.parent.iterdir()), [path])

            path.write_text('def main(ctx)\n', encoding='utf-8')
            self.assertFalse(scripts.ScriptsPage.run_all(page))
            context._play_script.assert_called_once()
            message = context.statusChanged.emit.call_args.args[0]
            self.assertIn('无法加载脚本', message)
            self.assertIn('line 1', message)

    def test_json_run_uses_current_action_edits_without_forcing_save(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'entry.json'
            original = json.dumps({'name': 'entry', 'actions': [{'type': 'delay', 'ms': 10}]})
            path.write_text(original, encoding='utf-8')
            session = ScriptSession.load(path)
            session.update_action(0, {'type': 'delay', 'ms': 25})
            context = SimpleNamespace(script_session=session, settings={}, script_globals_enabled=False,
                                      playback=SimpleNamespace(running=False),
                                      recording=SimpleNamespace(running=False), statusChanged=Mock(),
                                      _play_script=Mock(return_value=True))
            context.start_script = AppContext.start_script.__get__(context)
            page = SimpleNamespace(context=context, _session=lambda: session,
                                   _source_document=scripts.ScriptsPage._source_document,
                                   repeat_spin=Mock(value=Mock(return_value=2)),
                                   save_if_dirty=Mock(return_value=False))
            self.assertTrue(scripts.ScriptsPage.run_all(page))
            page.save_if_dirty.assert_not_called()
            self.assertIs(context._play_script.call_args.args[0], session.script)
            self.assertEqual(context._play_script.call_args.args[0].actions[0]['ms'], 25)
            self.assertEqual(context._play_script.call_args.kwargs['repeats'], 2)
            self.assertEqual(path.read_text(encoding='utf-8'), original)
            session.update_action(0, {'type': 'unknown_action_fixture'})
            self.assertFalse(scripts.ScriptsPage.run_all(page))
            context._play_script.assert_called_once()
            context.statusChanged.emit.assert_called_once()

    def test_logic_source_run_requires_successful_save_when_dirty(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'entry.py'
            path.write_text('def main(ctx): pass\n', encoding='utf-8')
            session = ScriptSession.load(path)
            session.checkpoint()
            context = SimpleNamespace(playback=SimpleNamespace(running=False),
                                      recording=SimpleNamespace(running=False), script_globals_enabled=False,
                                      run_referenced_script=Mock(return_value=True))
            page = SimpleNamespace(context=context, _session=lambda: session,
                                   _source_document=scripts.ScriptsPage._source_document,
                                   repeat_spin=Mock(value=Mock(return_value=2)),
                                   save_if_dirty=Mock(return_value=False))
            self.assertFalse(scripts.ScriptsPage.run_all(page))
            page.save_if_dirty.assert_called_once_with()
            context.run_referenced_script.assert_not_called()
            page.save_if_dirty.return_value = True
            self.assertTrue(scripts.ScriptsPage.run_all(page))
            context.run_referenced_script.assert_called_once_with(path, 2, include_global_modules=False)

    def test_main_window_and_f9_run_latest_native_text_without_saving(self):
        from macroflow.ui.qt.app import MainWindow

        with TemporaryDirectory() as directory:
            path = Path(directory) / 'entry.txt'
            session = ScriptSession.new('entry')
            session.path = path
            session.add_action({'type': 'ssjj_mojin_navigate', 'target': [1, 2, 3]})
            session.mark_saved()
            path.write_text('寻路(4, 5, 6)\n', encoding='utf-8')
            context = SimpleNamespace(
                script_session=session, script_globals_enabled=False,
                playback=SimpleNamespace(running=False), recording=SimpleNamespace(running=False),
                _play_script=Mock(return_value=True), _append_log=Mock(), statusChanged=Mock(),
                _save_current_script_for_run=Mock(),
            )
            for name in ('start_script', 'run_referenced_script'):
                setattr(context, name, getattr(AppContext, name).__get__(context))
            page = SimpleNamespace(context=context, _session=lambda: session,
                                   _source_document=scripts.ScriptsPage._source_document,
                                   repeat_spin=Mock(value=Mock(return_value=3)),
                                   save_if_dirty=Mock(return_value=True))
            page.run_all = scripts.ScriptsPage.run_all.__get__(page)
            shell = SimpleNamespace(context=context, task_editors={'script': page}, task_kind='script',
                                    _scheduled_session=None,
                                    scripts_page=page, current_key=lambda: 'scripts', _last_status='',
                                    _can_change_task=lambda: True)

            MainWindow.run_current(shell)
            page.save_if_dirty.assert_not_called()
            action = context._play_script.call_args.args[0].actions[0]
            self.assertEqual((action['type'], action['target']), ('ssjj_mojin_navigate', [4, 5, 6]))
            self.assertEqual(context._play_script.call_args.kwargs,
                             {'repeats': 3, 'include_global_modules': False})

            path.write_text('寻路(7, 8, 9)\n', encoding='utf-8')
            AppContext._hotkey_run_script(context)
            self.assertEqual(context._play_script.call_args.args[0].actions[0]['target'], [7, 8, 9])
            self.assertFalse(session.dirty)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_main_launcher_shows_the_same_startup_validation_on_each_attempt(self):
        from macroflow.ui.qt.app import MainWindow

        page = SimpleNamespace()
        shell = SimpleNamespace(
            context=SimpleNamespace(playback=SimpleNamespace(running=False)),
            task_editors={'script': page}, task_kind='script', scripts_page=page,
            current_key=lambda: 'scripts', _can_change_task=lambda: True,
            _last_status='', banner=Mock(),
            _scheduled_session=None,
        )

        def fail_validation():
            shell._last_status = '请先打开或新建脚本'
            return False

        page.run_all = fail_validation
        for _ in range(2):
            MainWindow.run_current(shell)
            shell.banner.show_message.assert_called_once_with('请先打开或新建脚本', 'warning')
            shell.banner.reset_mock()

    def test_global_recording_and_default_save_leave_native_text_untouched(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'entry.txt'
            source = '寻路(1, 2, 3)\n'
            path.write_text(source, encoding='utf-8')
            session = ScriptSession.new('entry')
            session.path = path
            context = save_context(session)
            context._recording_mode, context.bound_hwnd = 'auto', None
            with self.subTest(operation='record'):
                with (patch.object(AppContext, '_rift_owns_input', return_value=False),
                      patch('macroflow.ui.qt.context.get_foreground_window_info', return_value=None),
                      patch('macroflow.ui.qt.context.get_monitor_rect_for_window', return_value={}),
                      patch('macroflow.ui.qt.context.get_primary_screen_rect', return_value={}),
                      patch('macroflow.ui.qt.context.force_english_input', return_value=False) as prepare_input):
                    self.assertFalse(AppContext.start_recording(context, from_ui=False))
                prepare_input.assert_not_called()
                context.recording.start.assert_not_called()
            with self.subTest(operation='save'):
                with (patch.multiple(scripts.storage, BASE_DIR=path.parent, SCRIPTS_DIR=path.parent / 'scripts'),
                      patch.object(scripts.storage, 'ensure_dirs'), self.assertRaisesRegex(ValueError, '记事本')):
                    AppContext.save_script(context)
            self.assertFalse(session.dirty)
            self.assertEqual(path.read_text(encoding='utf-8'), source)

    def test_save_as_copies_handwritten_python_and_keeps_it_in_the_source_editor(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'entry.py'
            original_source = b'def main(ctx): pass\n'
            source.write_bytes(original_source)
            target = root / 'copy.py'
            session = ScriptSession.load(source)
            displayed_actions = []
            context = save_context(session)
            source_window = Mock(session=session)
            source_window.python_editor.code.action_ranges = []
            source_window.refresh.side_effect = lambda: source_window.python_editor.bind(
                session.source_buffer, scripts.storage.display_path(session.path), session=session)
            context.script_editor_window = Mock(return_value=source_window)
            page = SimpleNamespace(
                context=context, _session=lambda: session, _category_dir=lambda _category: root,
                _source_document=scripts.ScriptsPage._source_document, banner=Mock(),
                current_file=Mock(), source_info=Mock(), source_file=Mock(), save_action=Mock(),
                source_open_button=Mock(), source_properties_button=Mock(),
                document_state=Mock(), document_header=None,
                mojin_route_button=Mock(), script_options=Mock(), course_editor=Mock(), course_label=Mock(),
                python_editor=None, _source_window=None, _connected_source_windows=set(), window=Mock(),
                _source_actions_changed=Mock(), _select_source_action=Mock(),
                action_duration=Mock(), _action_times={}, record_action_menu=Mock(),
                action_editor_scroll=Mock(), name_edit=Mock(),
                mojin_respawn_check=Mock(), _sync_setting_combos=Mock(), _sync_category=Mock(),
                editor=Mock(set_actions=lambda actions: displayed_actions.__setitem__(slice(None), actions)),
            )
            page.editor.model.actions.return_value = []
            for name in ('_show_session', '_sync_document_controls', '_sync_saved_document',
                         '_refresh_document_summary', '_set_editor_actions'):
                setattr(page, name, getattr(scripts.ScriptsPage, name).__get__(page))
            page._show_session(session)
            self.assertEqual(displayed_actions, [])

            with patch.object(scripts.storage, 'ensure_dirs'), patch.object(
                    scripts.QFileDialog, 'getSaveFileName', return_value=(str(target), '')):
                scripts.ScriptsPage.save_as(page)

            self.assertEqual(session.path, target)
            self.assertEqual(displayed_actions, [])
            self.assertEqual(session.actions[0]['path'], str(target))
            page.current_file.setText.assert_called_with(session.script.name)
            page.action_editor_scroll.setVisible.assert_called_with(False)
            page.source_info.setVisible.assert_called_with(True)
            self.assertIs(page._source_window, source_window)
            self.assertIs(page.python_editor, source_window.python_editor)
            context.script_editor_window.assert_called_with(session, page.window())
            page.python_editor.bind.assert_called_with(
                session.source_buffer, scripts.storage.display_path(target), session=session)
            self.assertEqual(target.read_bytes(), original_source)
            self.assertEqual(source.read_bytes(), original_source)
            self.assertIsNone(context._reference_preparation)
            self.assertFalse(context._library_refresh.running)

    def test_text_export_and_save_as_copy_latest_saved_file(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'entry.txt'
            source.write_text('寻路(1, 2, 3)\n', encoding='utf-8')
            session = ScriptSession.load(source)
            edited = '寻路(4, 5, 6)\n'
            source.write_text(edited, encoding='utf-8')
            target = root / 'copy.py'
            bundle = root / 'copy.zip'
            context = save_context(session)
            page = SimpleNamespace(
                context=context, _session=lambda: session, _category_dir=lambda _category: root,
                _source_document=scripts.ScriptsPage._source_document, _apply_name=Mock(),
                _sync_saved_document=Mock(), banner=Mock(),
            )
            with (patch.multiple(scripts.storage, BASE_DIR=root, SCRIPTS_DIR=root),
                  patch.object(scripts.storage, 'ensure_dirs'),
                  patch.object(scripts.QFileDialog, 'getSaveFileName', return_value=(str(bundle), ''))):
                scripts.ScriptsPage.export_bundle(page)
                with ZipFile(bundle) as archive:
                    document = json.loads(archive.read('scripts/entry.json'))
                with patch.object(scripts.QFileDialog, 'getSaveFileName', return_value=(str(target), '')):
                    scripts.ScriptsPage.save_as(page)

            with self.subTest(operation='export'):
                self.assertEqual(document['actions'][0]['target'], [4, 5, 6])
            with self.subTest(operation='save as'):
                self.assertEqual(scripts.storage.load_script(target).actions[0]['target'], [4, 5, 6])
                self.assertEqual(session.path, target)
                self.assertEqual(session.actions[0]['target'], [4, 5, 6])
            self.assertEqual(source.read_text(encoding='utf-8'), edited)
            self.assertIsNone(context._reference_preparation)
            self.assertFalse(context._library_refresh.running)

    def test_source_entry_cannot_be_replaced_by_recording(self):
        context = SimpleNamespace(recording=SimpleNamespace(running=False), start_recording=Mock())
        page = SimpleNamespace(context=context, banner=Mock(), _source_document=scripts.ScriptsPage._source_document,
                               _session=lambda: SimpleNamespace(path=Path('scripts/entry.py')))
        scripts.ScriptsPage.toggle_recording(page)
        context.start_recording.assert_not_called()
        self.assertIn('动作脚本', page.banner.show_message.call_args.args[0])

    def test_existing_action_reference_selects_row_in_editor(self):
        session = ScriptSession.new()
        session.add_action({'type': 'delay', 'ms': 1})
        action_id = session.actions[0]['action_id']
        proxy_index = Mock(isValid=Mock(return_value=True))
        page = SimpleNamespace(_session=lambda: session, _source_document=scripts.ScriptsPage._source_document,
                               editor=Mock(), kind_combo=Mock(),
                               proxy=Mock(mapFromSource=Mock(return_value=proxy_index)))
        scripts.ScriptsPage.select_action_id(page, action_id)
        page.editor.model.index.assert_called_once_with(0, 0)
        page.editor.view.setCurrentIndex.assert_called_once_with(proxy_index)
        page.editor.view.scrollTo.assert_called_once_with(proxy_index)
