"""Task queue contracts, with widget checks restricted to offscreen Qt."""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QDialog

from macroflow.core.models import Workflow
from macroflow.services.autoroute_catalog import AutorouteStage
from macroflow.services.library import LibraryItem
from macroflow.services.session import WorkflowSession
from macroflow.ui.qt.models import WorkflowTableModel
from macroflow.ui.qt.pages import workflows
from macroflow.ui.qt.workflow_editor import WorkflowStepDialog


class QueueModelTests(unittest.TestCase):
    def test_remaining_zero_and_timeout_are_not_replaced_by_defaults(self):
        session = WorkflowSession.new()
        session.add_step({'script': 'a.py', 'repeats': 0, 'timeout_seconds': 0})
        session.add_step({'script': 'b.py', 'repeats': 3, 'timeout_seconds': 0.35})
        model = WorkflowTableModel(session)
        self.assertEqual(model.index(0, 3).data(), '0 次')
        self.assertEqual(model.index(0, model.TIMEOUT_COLUMN).data(), '默认')
        self.assertEqual(model.index(1, model.TIMEOUT_COLUMN).data(), '0.35 s')


class QueueWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance()
        if cls.app is None:
            cls.app = QApplication([__file__, '-platform', 'offscreen'])
        from macroflow.ui.qt.theme import apply_theme
        apply_theme(cls.app)

    def setUp(self):
        root = Path('.tmp/task-queue-tests')
        root.mkdir(parents=True, exist_ok=True)
        self.folder = Path(self.enterContext(TemporaryDirectory(dir=root))).resolve()
        self.context = Mock(settings={}, module_objects={}, autoroute_catalog=(), library=[
            LibraryItem('script', Path('scripts/挑战/一.py'), '挑战一', 'challenge'),
            LibraryItem('script', Path('scripts/主线/二.json'), '主线二', 'mainline'),
            LibraryItem('workflow', Path('workflows/a.json'), '工作流', 'level'),
        ], workflow_session=WorkflowSession.new(), python_workflow_building=False)
        self.context.playback.running = self.context.recording.running = False
        self.context.open_workflow.side_effect = WorkflowSession.load
        self.context.start_workflow.return_value = True
        self.page = workflows.WorkflowsPage(self.context, embedded=True)
        self.addCleanup(self.page.deleteLater)

    def test_catalog_add_clear_and_undo_use_the_native_session(self):
        page = self.page
        page.queue_category.setCurrentIndex(page.queue_category.findData('mainline'))
        self.assertEqual(page.queue_choice.count(), 1)
        self.assertEqual(page.queue_choice.currentText(), '主线二')
        page.queue_repeats.setValue(3)
        page.queue_add_button.click()
        self.assertEqual(Path(page.session.steps[0]['script']), Path('scripts/主线/二.json'))
        self.assertEqual(page.session.steps[0]['repeats'], 3)
        self.assertEqual(page.steps_proxy.rowCount(), 1)
        with patch.object(workflows, 'confirm_delete', return_value=True):
            page.queue_clear_button.click()
        self.assertEqual(page.session.steps, [])
        page._undo()
        self.assertEqual(page.session.steps[0]['repeats'], 3)

    def test_mainline_chapters_filter_scripts_and_keep_valid_choice_on_refresh(self):
        page = self.page
        self.context.library = [
            LibraryItem('script', self.folder / '工业1.py', '工业1', 'mainline'),
            LibraryItem('script', self.folder / '工业2.py', '工业2', 'mainline'),
            LibraryItem('script', self.folder / '地狱1.py', '地狱1', 'mainline'),
            LibraryItem('script', self.folder / '挑战.py', '挑战', 'challenge'),
        ]
        page._refresh_queue_catalog()
        page.queue_category.setCurrentIndex(page.queue_category.findData('mainline'))
        self.assertTrue(page.queue_chapter.isVisibleTo(page))
        self.assertTrue(page.queue_chapter.isEnabled())
        self.assertTrue(page.queue_stage.isVisibleTo(page))
        self.assertFalse(page.queue_stage.isEnabled())
        self.assertEqual([page.queue_chapter.itemText(i) for i in range(page.queue_chapter.count())],
                         ['全部章节', '工业', '地狱'])
        self.assertEqual([page.queue_choice.itemText(i) for i in range(page.queue_choice.count())],
                         ['工业1', '工业2', '地狱1'])
        page.queue_chapter.setCurrentIndex(page.queue_chapter.findData('地狱'))
        self.assertEqual(page.queue_choice.count(), 1)
        self.assertEqual(page.queue_choice.currentData(), str(self.folder / '地狱1.py'))
        page._refresh_queue_catalog()
        self.assertEqual(page.queue_chapter.currentData(), '地狱')
        self.assertEqual(page.queue_choice.currentText(), '地狱1')
        page.queue_kind.setCurrentIndex(page.queue_kind.findData('plugin'))
        self.assertTrue(page.queue_chapter.isVisibleTo(page))
        self.assertFalse(page.queue_chapter.isEnabled())
        page.queue_kind.setCurrentIndex(page.queue_kind.findData('script'))
        self.assertTrue(page.queue_chapter.isEnabled())
        self.assertEqual(page.queue_chapter.currentData(), '地狱')
        page.queue_choice.setCurrentIndex(page.queue_choice.findData(str(self.folder / '地狱1.py')))
        page.queue_add_button.click()
        self.assertEqual(page.session.steps[0]['script'], str(self.folder / '地狱1.py'))
        page.queue_category.setCurrentIndex(page.queue_category.findData('challenge'))
        self.assertTrue(page.queue_chapter.isVisibleTo(page))
        self.assertFalse(page.queue_chapter.isEnabled())
        self.assertEqual(page.queue_choice.currentText(), '挑战')
        page.queue_category.setCurrentIndex(page.queue_category.findData('mainline'))
        page.queue_chapter.setCurrentIndex(page.queue_chapter.findData('工业'))
        self.assertEqual([page.queue_choice.itemText(i) for i in range(page.queue_choice.count())],
                         ['工业1', '工业2'])
        page.queue_choice.setCurrentIndex(1)
        page._refresh_queue_catalog()
        self.assertEqual(page.queue_chapter.currentData(), '工业')
        self.assertEqual(page.queue_choice.currentText(), '工业2')
        self.context.library = self.context.library[2:]
        page._refresh_queue_catalog()
        self.assertEqual(page.queue_chapter.currentData(), '')
        self.assertEqual(page.queue_choice.currentText(), '地狱1')

    def test_selector_slots_stay_visible_and_empty_choices_are_disabled(self):
        page = self.page
        fields = (page.queue_category, page.queue_category_label,
                  page.queue_chapter, page.queue_chapter_label,
                  page.queue_stage, page.queue_stage_label,
                  page.queue_choice, page.queue_choice_label)
        for kind in ('script', 'module', 'plugin'):
            page.queue_kind.setCurrentIndex(page.queue_kind.findData(kind))
            self.assertTrue(all(field.isVisibleTo(page) for field in fields), kind)
            self.assertEqual(page.queue_category.isEnabled(), kind == 'script')
            self.assertFalse(page.queue_chapter.isEnabled())
            self.assertFalse(page.queue_stage.isEnabled())
            self.assertEqual(page.queue_choice.isEnabled(), kind != 'module')
        page.queue_kind.setCurrentIndex(page.queue_kind.findData('script'))
        self.context.library = []
        page._refresh_queue_catalog()
        page.queue_category.setCurrentIndex(page.queue_category.findData('mainline'))
        self.assertEqual(page.queue_chapter.count(), 0)
        self.assertFalse(page.queue_chapter.isEnabled())
        self.assertFalse(page.queue_stage.isEnabled())
        self.assertFalse(page.queue_choice.isEnabled())
        self.assertFalse(page.queue_add_button.isEnabled())
        self.assertFalse(page.queue_config_button.isEnabled())

    def _autoroute_catalog(self):
        first = self.folder / '工业1原生.json'
        second = self.folder / '工业1改良.json'
        for path in (first, second):
            path.write_text(json.dumps({'name': path.stem, 'actions': [
                {'type': 'delay', 'ms': 1},
            ]}), encoding='utf8')
        choices = tuple(LibraryItem('script', path, path.stem, 'mainline')
                        for path in (first, second))
        return (
            AutorouteStage('工业', '工业1', (self.folder / '工业1.lua',), choices),
            AutorouteStage('工业', '工业2', (self.folder / '工业2.lua',), ()),
        )

    def test_autoroute_stage_choices_use_native_files_and_retain_valid_selection(self):
        page = self.page
        stages = self._autoroute_catalog()
        self.context.autoroute_catalog = stages
        page._refresh_queue_catalog()
        page.queue_category.setCurrentIndex(page.queue_category.findData('autoroute'))
        self.assertTrue(page.queue_stage.isVisibleTo(page))
        self.assertEqual(page.queue_stage.count(), 2)
        page.queue_stage.setCurrentIndex(page.queue_stage.findData('工业/工业1'))
        self.assertEqual([page.queue_choice.itemData(i) for i in range(page.queue_choice.count())],
                         [str(item.path) for item in stages[0].native_choices]
                         + [str(path) for path in stages[0].originals])
        self.assertIn('ZeusTool 原件', page.queue_choice.itemText(2))
        page.queue_choice.setCurrentIndex(1)
        page._refresh_queue_catalog()
        self.assertEqual(page.queue_choice.currentData(), str(stages[0].native_choices[1].path))
        self.assertIs(self.context.autoroute_catalog, stages)
        page.queue_repeats.setValue(2)
        page.queue_add_button.click()
        self.assertEqual(page.session.steps[0]['script'], str(stages[0].native_choices[1].path))
        self.assertEqual(page.session.steps[0]['repeats'], 2)
        page.session.save(self.folder / 'autoroutes.json')
        self.assertTrue(page._run_all())
        self.context.start_workflow.assert_called_once()
        self.assertFalse(any(Path(step.get('script', '')).suffix == '.lua'
                             for step in page.session.steps))

    def test_autoroute_original_can_be_viewed_without_joining_the_run_queue(self):
        page = self.page
        self.context.autoroute_catalog = self._autoroute_catalog()
        page._refresh_queue_catalog()
        page.queue_category.setCurrentIndex(page.queue_category.findData('autoroute'))
        self.assertEqual(page.queue_choice_label.text(), '版本')
        self.assertIs(page.queue_choice_label.buddy(), page.queue_choice)
        page.queue_stage.setCurrentIndex(page.queue_stage.findData('工业/工业2'))
        self.assertEqual(page.queue_choice.count(), 1)
        original = self.folder / '工业2.lua'
        self.assertEqual(page.queue_choice.currentData(), str(original))
        self.assertFalse(page.queue_add_button.isEnabled())
        self.assertTrue(page.queue_config_button.isEnabled())
        self.assertEqual(page.queue_config_button.text(), '查看原件')
        self.assertIsNone(page._queue_step())
        page._queue_add()
        self.assertEqual(page.session.steps, [])
        with patch.object(workflows, 'open_file_in_notepad') as opened:
            page._queue_configure()
        opened.assert_called_once_with(original, page.banner, reopen_hint='已在记事本打开自动跑图原件。')
        self.assertEqual(page.session.steps, [])
        page.queue_kind.setCurrentIndex(page.queue_kind.findData('plugin'))
        self.assertTrue(page.queue_stage.isVisibleTo(page))
        self.assertFalse(page.queue_stage.isEnabled())
        self.assertTrue(page.queue_category.isVisibleTo(page))
        self.assertFalse(page.queue_category.isEnabled())
        self.assertGreater(page.queue_choice.count(), 0)
        page.queue_kind.setCurrentIndex(page.queue_kind.findData('script'))
        page.queue_category.setCurrentIndex(page.queue_category.findData('mainline'))
        self.assertTrue(page.queue_stage.isVisibleTo(page))
        self.assertFalse(page.queue_stage.isEnabled())
        self.assertEqual(page.queue_choice.currentText(), '主线二')

    def test_autoroute_original_versions_cover_each_chapter_and_keep_selection(self):
        page = self.page
        stages = tuple(
            AutorouteStage(chapter, name,
                           (self.folder / f'{name}.lua', self.folder / f'{name}_改良.lua'), ())
            for chapter, name in (('地狱', '地狱1'), ('深海', '深海3'), ('裂隙', '龙岭迷窟1'))
        )
        self.context.autoroute_catalog = stages
        page._refresh_queue_catalog()
        page.queue_category.setCurrentIndex(page.queue_category.findData('autoroute'))
        for stage in stages:
            with self.subTest(chapter=stage.chapter):
                page.queue_chapter.setCurrentIndex(page.queue_chapter.findData(stage.chapter))
                self.assertEqual(page.queue_stage.count(), 1)
                self.assertEqual([page.queue_choice.itemData(i) for i in range(page.queue_choice.count())],
                                 [str(path) for path in stage.originals])
                page.queue_choice.setCurrentIndex(1)
                page._refresh_queue_catalog()
                self.assertEqual(page.queue_chapter.currentData(), stage.chapter)
                self.assertEqual(page.queue_choice.currentData(), str(stage.originals[1]))
                with patch.object(workflows, 'open_file_in_notepad') as opened:
                    page._queue_configure()
                self.assertEqual(opened.call_args.args[0], stage.originals[1])
                page._queue_add()
                self.assertEqual(page.session.steps, [])
        self.context.playback.running = True
        page._sync_run_controls()
        self.assertFalse(page.queue_config_button.isEnabled())
        with patch.object(workflows, 'open_file_in_notepad') as opened:
            page._queue_configure()
        opened.assert_not_called()

    def test_autoroute_chapter_filters_stages_and_resets_missing_downstream_values(self):
        page = self.page
        industrial = self._autoroute_catalog()
        hell_path = self.folder / '地狱1.json'
        hell_path.write_text(json.dumps({'actions': [{'type': 'delay', 'ms': 1}]}), encoding='utf8')
        hell = AutorouteStage('地狱', '地狱1', (self.folder / '地狱1.lua',),
                             (LibraryItem('script', hell_path, '地狱1', 'mainline'),))
        self.context.autoroute_catalog = (*industrial, hell)
        page._refresh_queue_catalog()
        page.queue_category.setCurrentIndex(page.queue_category.findData('autoroute'))
        self.assertEqual(page.queue_stage.count(), 3)
        page.queue_chapter.setCurrentIndex(page.queue_chapter.findData('工业'))
        self.assertEqual(page.queue_stage.count(), 2)
        page.queue_stage.setCurrentIndex(page.queue_stage.findData('工业/工业1'))
        page.queue_choice.setCurrentIndex(1)
        page._refresh_queue_catalog()
        self.assertEqual(page.queue_chapter.currentData(), '工业')
        self.assertEqual(page.queue_stage.currentData(), '工业/工业1')
        self.assertEqual(page.queue_choice.currentData(), str(industrial[0].native_choices[1].path))
        page.queue_stage.setCurrentIndex(page.queue_stage.findData('工业/工业2'))
        page.queue_kind.setCurrentIndex(page.queue_kind.findData('plugin'))
        self.assertFalse(page.queue_chapter.isEnabled())
        self.assertFalse(page.queue_stage.isEnabled())
        page.queue_kind.setCurrentIndex(page.queue_kind.findData('module'))
        page.queue_kind.setCurrentIndex(page.queue_kind.findData('script'))
        self.assertEqual(page.queue_chapter.currentData(), '工业')
        self.assertEqual(page.queue_stage.currentData(), '工业/工业2')
        page.queue_stage.setCurrentIndex(page.queue_stage.findData('工业/工业1'))
        page.queue_chapter.setCurrentIndex(page.queue_chapter.findData('地狱'))
        self.assertEqual(page.queue_stage.count(), 1)
        self.assertEqual(page.queue_stage.currentData(), '地狱/地狱1')
        self.assertEqual(page.queue_choice.currentData(), str(hell_path))
        self.context.playback.running = True
        page._sync_run_controls()
        self.assertFalse(page.queue_chapter.isEnabled())
        self.context.playback.running = False
        self.context.autoroute_catalog = industrial
        page._refresh_queue_catalog()
        self.assertEqual(page.queue_chapter.currentData(), '')
        self.assertEqual(page.queue_stage.currentData(), '工业/工业1')
        self.assertEqual(page.queue_choice.currentData(), str(industrial[0].native_choices[0].path))
        page.queue_kind.setCurrentIndex(page.queue_kind.findData('plugin'))
        self.assertTrue(page.queue_chapter.isVisibleTo(page))
        self.assertFalse(page.queue_chapter.isEnabled())
        self.assertGreater(page.queue_choice.count(), 0)

    def test_add_form_keeps_filters_aligned_and_script_choice_expanded(self):
        page = self.page
        self.context.autoroute_catalog = self._autoroute_catalog()
        page._refresh_queue_catalog()
        page.queue_category.setCurrentIndex(page.queue_category.findData('autoroute'))
        page.setAttribute(Qt.WA_DontShowOnScreen, True)
        page.show()
        self.addCleanup(page.hide)
        for width in (820, 600):
            page.resize(width, 401)
            page.ensurePolished()
            self.app.processEvents()
            page.queue_scroll.ensureWidgetVisible(page.queue_add_button)
            self.app.processEvents()
            tops = [widget.mapTo(page.queue_add_card, QPoint()).y() for widget in
                    (page.queue_kind, page.queue_category, page.queue_chapter, page.queue_stage, page.queue_repeats)]
            self.assertEqual(len(set(tops)), 1)
            heights = [widget.height() for widget in
                       (page.queue_kind, page.queue_category, page.queue_chapter, page.queue_stage, page.queue_repeats)]
            self.assertLessEqual(max(heights) - min(heights), 2)
            self.assertGreaterEqual(page.queue_choice.width(), 200)
            self.assertEqual(page.queue_choice.height(), page.queue_config_button.height())
            self.assertEqual(page.queue_choice.height(), page.queue_add_button.height())
            self.assertEqual(page.view.mapTo(page.steps_card, QPoint()).y(), 0)
            self.assertLessEqual(page.minimumSizeHint().width(), width)
            self.assertEqual(page.queue_scroll.horizontalScrollBar().maximum(), 0)

    def test_selector_geometry_stays_fixed_across_task_types_and_empty_categories(self):
        page = self.page
        self.context.autoroute_catalog = self._autoroute_catalog()
        page._refresh_queue_catalog()
        page.setAttribute(Qt.WA_DontShowOnScreen, True)
        page.show()
        self.addCleanup(page.hide)
        controls = (page.queue_kind, page.queue_category, page.queue_chapter, page.queue_stage,
                    page.queue_repeats, page.queue_choice, page.queue_config_button, page.queue_add_button)
        for width, height in ((820, 401), (600, 233)):
            page.resize(width, height)
            expected = None
            for kind, category in (('script', 'mainline'), ('script', 'autoroute'),
                                   ('module', ''), ('plugin', ''), ('script', 'event')):
                page.queue_kind.setCurrentIndex(page.queue_kind.findData(kind))
                if kind == 'script':
                    page.queue_category.setCurrentIndex(page.queue_category.findData(category))
                self.app.processEvents()
                geometry = [(field.mapTo(page.queue_add_card, QPoint()).x(), field.width())
                            for field in controls]
                if expected is None:
                    expected = geometry
                self.assertEqual(geometry, expected, (width, kind, category))
                self.assertTrue(all(field.isVisibleTo(page) for field in controls))
                self.assertEqual(page.queue_scroll.horizontalScrollBar().maximum(), 0)
            self.context.playback.running = True
            page._sync_run_controls()
            self.assertTrue(all(not field.isEnabled() for field in controls))
            self.context.playback.running = False
            page._sync_run_controls()

    def test_python_source_and_running_state_disable_queue_mutation(self):
        source = self.folder / 'source.py'
        original = b'raise RuntimeError("must stay offline")\n\ndef build_workflow():\n    pass\n'
        source.write_bytes(original)
        self.assertTrue(self.page.open_path(source))
        for button in (self.page.queue_add_button, self.page.queue_clear_button,
                       self.page.queue_edit_button, self.page.queue_config_button):
            self.assertFalse(button.isEnabled())
        self.page._queue_add()
        self.page._queue_clear()
        self.assertEqual(self.page.session.steps, [])
        self.assertEqual(source.read_bytes(), original)
        self.assertTrue(self.page.queue_run_button.isEnabled())
        self.context.playback.running = True
        self.page._sync_run_controls()
        self.assertFalse(self.page.queue_run_button.isEnabled())
        self.assertFalse(self.page.queue_import_button.isEnabled())

    def test_step_editor_saves_fractional_timeout_and_zero_removes_limit(self):
        step = {'kind': 'script', 'script': 'a.py', 'timeout_seconds': .35}
        dialog = WorkflowStepDialog(step, scripts=['a.py'], module_objects={}, parent=self.page)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.timeout_spin.value(), .35)
        self.assertEqual(dialog.step()['timeout_seconds'], .35)
        dialog.timeout_spin.setValue(90)
        self.assertEqual(dialog.step()['timeout_seconds'], 90)
        dialog.timeout_spin.setValue(0)
        self.assertNotIn('timeout_seconds', dialog.step())

    def test_plugin_choice_routes_settings_without_running(self):
        page = self.page
        page.queue_kind.setCurrentIndex(page.queue_kind.findData('plugin'))
        page.queue_choice.setCurrentIndex(page.queue_choice.findData('adventure_rooms'))
        requested = []
        page.roomSettingsRequested.connect(requested.append)
        page.queue_config_button.click()
        self.assertEqual(requested, ['adventure_rooms'])
        self.context.start_workflow.assert_not_called()
        page.queue_add_button.click()
        self.assertEqual(page.session.steps[0]['plugin'], 'adventure_rooms')

    def test_native_import_uses_existing_open_route(self):
        native = self.folder / 'workflow.json'
        native.write_text(json.dumps({'steps': [{'script': 'a.py', 'timeout_seconds': 90}]}), encoding='utf8')
        with patch.object(workflows.QFileDialog, 'getOpenFileName', return_value=(str(native), '')):
            self.page._queue_open_native()
        self.context.open_workflow.assert_called_once_with(str(native))
        self.assertEqual(self.page.session.steps[0]['timeout_seconds'], 90)

    def _parameter_menu(self, rows):
        page = self.page
        page._refresh_model()
        page._select_rows(rows)
        index = page.steps_proxy.mapFromSource(page.model.index(rows[0], 0))
        menus = []
        menu_class = workflows.QMenu

        def capture_menu(parent):
            menu = menu_class(parent)
            menu.exec = lambda *_args: menus.append(menu)
            return menu

        with patch.object(workflows, 'QMenu', capture_menu):
            page._step_context_menu(page.view.visualRect(index).center())
        self.assertEqual(len(menus), 1)
        parameters = next(action.menu() for action in menus[0].actions()
                          if action.text() == '编辑')
        return menus[0], parameters

    def test_context_timeout_applies_to_selected_supported_rows_and_persists_with_undo(self):
        page = self.page
        for step in (
            {'kind': None, 'script': 'a.py', 'timeout_seconds': 1},
            {'kind': 'global_module', 'config': {'module_key': 'global'}},
            {'kind': 'module', 'action': {'type': 'delay', 'ms': 1}},
            {'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeat_interval_ms': 700},
            {'kind': 'script', 'script': 'b.py', 'timeout_seconds': 5},
        ):
            page.session.add_step(step)
        page.session.workflow = Workflow.from_dict(page.session.snapshot())
        before = page.session.snapshot()
        root, menu = self._parameter_menu([0, 2, 3])
        action = next(action for action in menu.actions() if action.text() == '设置超时')
        self.assertTrue(action.isEnabled())
        with patch.object(workflows.QInputDialog, 'getDouble', return_value=(.375, True)), \
                patch.object(page.session, 'checkpoint', wraps=page.session.checkpoint) as checkpoint:
            action.trigger()
        checkpoint.assert_called_once_with()
        self.assertEqual([step.get('timeout_seconds') for step in page.session.steps],
                         [.375, None, .375, None, 5])
        self.assertEqual(page.session.steps[3]['repeat_interval_ms'], 700)
        self.assertEqual(page._selected_rows(), [0, 2, 3])
        target = self.folder / 'batch-timeout.json'
        page.session.save(target)
        loaded = WorkflowSession.load(target)
        self.assertEqual([step.get('timeout_seconds') for step in loaded.steps],
                         [.375, None, .375, None, 5])
        page._undo()
        self.assertEqual(page.session.snapshot(), before)
        self.context.start_workflow.assert_not_called()

    def test_timeout_cancellation_zero_and_plugin_only_applicability(self):
        page = self.page
        page.session.add_step({'script': 'a.py', 'timeout_seconds': .35})
        page.session.add_step({'kind': 'plugin', 'plugin': 'adventure_rooms',
                               'repeat_interval_ms': 700})
        root, menu = self._parameter_menu([0])
        timeout = next(action for action in menu.actions() if action.text() == '设置超时')
        before = page.session.snapshot()
        with patch.object(workflows.QInputDialog, 'getDouble', return_value=(20, False)), \
                patch.object(page.session, 'checkpoint', wraps=page.session.checkpoint) as checkpoint:
            timeout.trigger()
        checkpoint.assert_not_called()
        self.assertEqual(page.session.snapshot(), before)
        with patch.object(workflows.QInputDialog, 'getDouble', return_value=(0, True)):
            timeout.trigger()
        self.assertNotIn('timeout_seconds', page.session.steps[0])
        self.assertEqual(page.session.steps[1]['repeat_interval_ms'], 700)
        root, menu = self._parameter_menu([1])
        timeout = next(action for action in menu.actions() if action.text() == '设置超时')
        self.assertFalse(timeout.isEnabled())
        self.assertTrue(next(action for action in menu.actions()
                             if action.text() == '统一设置').isEnabled())

    def test_timeout_discards_accepted_dialog_after_session_or_busy_state_changes(self):
        page = self.page
        page.session.add_step({'script': 'a.py', 'timeout_seconds': .35})
        root, menu = self._parameter_menu([0])
        timeout = next(action for action in menu.actions() if action.text() == '设置超时')
        original = page.session
        before = original.snapshot()

        def change_session(*_args, **_kwargs):
            page.session = WorkflowSession.new()
            return 15, True

        with patch.object(workflows.QInputDialog, 'getDouble', side_effect=change_session):
            timeout.trigger()
        self.assertEqual(original.snapshot(), before)
        self.assertEqual(page.session.steps, [])
        page.session = original

        def become_busy(*_args, **_kwargs):
            self.context.playback.running = True
            return 15, True

        with patch.object(workflows.QInputDialog, 'getDouble', side_effect=become_busy):
            timeout.trigger()
        self.assertEqual(original.snapshot(), before)

    def test_context_unified_settings_uses_existing_batch_dialog_and_retains_selection(self):
        page = self.page
        page.session.add_step({'script': 'a.py', 'repeats': 1})
        page.session.add_step({'script': 'b.py', 'repeats': 2})
        root, menu = self._parameter_menu([0, 1])
        action = next(action for action in menu.actions() if action.text() == '统一设置')
        with patch.object(workflows.WorkflowBatchDialog, 'exec', return_value=QDialog.Accepted), \
                patch.object(workflows.WorkflowBatchDialog, 'values', return_value={'repeats': 4}):
            action.trigger()
        self.assertEqual([step['repeats'] for step in page.session.steps], [4, 4])
        self.assertEqual(page._selected_rows(), [0, 1])
        page.view.clearSelection()
        with patch.object(workflows.WorkflowBatchDialog, 'exec', return_value=QDialog.Accepted), \
                patch.object(workflows.WorkflowBatchDialog, 'values', return_value={'repeats': 5}):
            page._batch_settings()
        self.assertEqual([step['repeats'] for step in page.session.steps], [5, 5])
        self.assertEqual(page._selected_rows(), [])

    def test_ls2_preflight_keeps_foreign_content_offline(self):
        external = self.folder / 'tasks.ls2'
        original = b'foreign queue content'
        external.write_bytes(original)
        before = self.page.session
        report = {'row_count': 2, 'summary': {'exact_adventure': 1, 'unresolved': 1}, 'rows': []}
        with patch.object(workflows.QFileDialog, 'getOpenFileName', return_value=(str(external), '')), \
                patch('macroflow.execution.zeustool_queue.inspect_zeustool_queue', return_value=report) as inspect, \
                patch.object(workflows.QDialog, 'exec', return_value=QDialog.Rejected):
            self.page._queue_inspect_ls2()
        inspect.assert_called_once_with(external)
        self.assertIs(self.page.session, before)
        self.assertEqual(external.read_bytes(), original)
        self.context.start_workflow.assert_not_called()
        self.assertEqual(self.page.queue_preflight_result, report)

    def test_status_follows_actual_workflow_events(self):
        page = self.page
        page._add_script_step('scripts/挑战/一.py')
        workflow_id = id(page.session.workflow)
        page._on_playback({'kind': 'started', 'workflow_id': workflow_id, 'workflow_run': 1})
        page._on_playback({'kind': 'workflow_step', 'workflow_id': workflow_id, 'workflow_run': 1,
                           'source_index': 0, 'row': 1, 'total': 1, 'name': '挑战一'})
        self.assertEqual(page.model.index(0, page.model.STATUS_COLUMN).data(), '运行中')
        page._on_playback({'kind': 'paused', 'workflow_id': workflow_id, 'workflow_run': 1, 'paused': True})
        self.assertEqual(page.model.index(0, page.model.STATUS_COLUMN).data(), '已暂停')
        page._on_playback({'kind': 'finished', 'workflow_id': workflow_id, 'workflow_run': 1, 'ok': True})
        self.assertEqual(page.model.index(0, page.model.STATUS_COLUMN).data(), '已完成')

    def test_queue_start_passes_the_edited_timeout_to_native_execution(self):
        from macroflow.services.playback import PlaybackService

        native = self.folder / 'timed.json'
        native.write_text(json.dumps({'steps': [
            {'kind': 'script', 'action': {'type': 'delay', 'ms': 300}},
            {'kind': 'script', 'action': {'type': 'delay', 'ms': 1}},
        ]}), encoding='utf8')
        self.assertTrue(self.page.open_path(native))
        dialog = WorkflowStepDialog(self.page.session.steps[0], scripts=[], module_objects={}, parent=self.page)
        self.addCleanup(dialog.deleteLater)
        dialog.timeout_spin.setValue(.02)
        self.assertEqual(dialog.validation_errors(), [])
        self.page.session.update_step(0, dialog.step())
        self.context.save_workflow.side_effect = self.page.session.save
        self.assertTrue(self.page._save())
        events = []
        with patch('macroflow.core.storage.load_app_settings', return_value={}):
            playback = PlaybackService(on_event=events.append)
        playback.player.execution_display = None
        self.addCleanup(playback.shutdown)
        self.context.start_workflow.side_effect = lambda **options: playback.start_workflow(
            self.page.session.workflow, activate_target=False,
            **{**options, 'include_global_modules': False, 'include_script_globals': False})
        with patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False), \
                patch('mss.mss', side_effect=AssertionError('screenshots prohibited')), \
                patch.dict(sys.modules, {'macroflow.ui.qt.cli_execution_mini': None}):
            self.assertTrue(self.page._run_all())
            self.assertTrue(playback.wait(5))
        finished = next(event for event in reversed(events) if event['kind'] == 'finished')
        self.assertFalse(finished['ok'])
        self.assertIn('超时', finished['detail'])
        self.assertEqual([step['repeats'] for step in self.page.session.steps], [1, 0])
        self.assertEqual(json.loads(native.read_text(encoding='utf8'))['steps'][0]['timeout_seconds'], .02)

    def test_compact_queue_keeps_add_form_reachable_by_scroll(self):
        for index in range(30):
            self.page.session.add_step({'kind': 'script', 'script': f'task-{index}.py'})
        self.page._refresh_model()
        self.page.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.page.show()
        self.addCleanup(self.page.hide)
        for width, height in ((820, 480 - 39 - 40), (600, 312 - 39 - 40)):
            self.page.resize(width, height)
            self.page.ensurePolished()
            self.page.layout().activate()
            self.page.queue_scroll.widget().layout().activate()
            self.app.processEvents()
            self.assertLessEqual(self.page.minimumSizeHint().width(), width)
            self.assertGreater(self.page.view.verticalScrollBar().maximum(), 0)
            self.page.queue_scroll.ensureWidgetVisible(self.page.queue_add_button)
            self.app.processEvents()
            origin = self.page.queue_add_button.mapTo(self.page.queue_scroll.viewport(), QPoint(0, 0))
            self.assertGreaterEqual(origin.y(), 0)
            self.assertLessEqual(origin.y() + self.page.queue_add_button.height(),
                                 self.page.queue_scroll.viewport().height())

    def test_default_window_shows_three_rows_and_complete_add_form_without_scrolling(self):
        page = self.page
        for name in ('one.py', 'two.py', 'three.py'):
            page.session.add_step({'kind': 'script', 'script': name})
        page._refresh_model()
        # The normal shell reserves 39 px for its shelf and 40 px for its dock.
        page.resize(820, 480 - 39 - 40)
        page.setAttribute(Qt.WA_DontShowOnScreen, True)
        page.show()
        self.addCleanup(page.hide)
        self.app.processEvents()
        viewport = page.queue_scroll.viewport()
        self.assertEqual(page.queue_scroll.verticalScrollBar().maximum(), 0)
        for widget in (page.queue_kind, page.queue_category, page.queue_repeats,
                       page.queue_choice, page.queue_config_button, page.queue_add_button):
            origin = widget.mapTo(viewport, QPoint(0, 0))
            self.assertGreaterEqual(origin.y(), 0)
            self.assertLessEqual(origin.y() + widget.height(), viewport.height())
        self.assertIs(page.queue_file_button.menu(), page.file_menu)
        self.assertGreaterEqual(page.view.viewport().height(), 3 * page.view.verticalHeader().defaultSectionSize())


if __name__ == '__main__':
    unittest.main()
