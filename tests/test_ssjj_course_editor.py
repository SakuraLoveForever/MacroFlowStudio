"""Course recognition and selected-point task edits without constructing Qt widgets."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.ui.qt.ssjj_course_editor import challenge_course_source, insert_station_point, replace_station_task
from macroflow.ui.qt.ssjj_course_editor import CourseEditorDialog


class CourseEditorTests(TestCase):
    def test_literal_nearest_entry_option_keeps_the_course_editor(self):
        for value in ('True', 'False'):
            path = self.source("def main(ctx):\n    ctx.create_room(mode='1003:83')\n"
                               "    ctx.run_challenge_course('jueming', start_from_nearest=" + value + ")\n")
            self.assertEqual(challenge_course_source(path), ('jueming', 83, '绝命突袭'))
        for value in ('1', 'chosen'):
            path = self.source("def main(ctx):\n    ctx.create_room(mode='1003:83')\n"
                               "    ctx.run_challenge_course('jueming', start_from_nearest=" + value + ")\n")
            self.assertIsNone(challenge_course_source(path))

    def source(self, text):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'anything.py'
        path.write_text(text, encoding='utf-8')
        return path

    def test_only_a_literal_native_course_entry_gets_the_special_editor(self):
        path = self.source("def main(ctx):\n    ctx.create_room(mode='1003:83')\n    ctx.run_challenge_course('jueming')\n")
        self.assertEqual(challenge_course_source(path), ('jueming', 83, '绝命突袭'))
        path.write_text("def main(ctx):\n    print('side effect')\n    ctx.run_challenge_course('jueming')\n", encoding='utf-8')
        self.assertIsNone(challenge_course_source(path))

    def test_wrong_map_or_nonliteral_course_stays_in_the_source_editor(self):
        for body in ("ctx.create_room(mode='1002:62')\n    ctx.run_challenge_course('jueming')",
                     "ctx.create_room(mode='1003:83')\n    ctx.run_challenge_course(name)"):
            self.assertIsNone(challenge_course_source(self.source('def main(ctx):\n    ' + body + '\n')))

    def test_module_side_effects_are_kept_visible_as_python_source(self):
        path = self.source("print('extra')\n\ndef main(ctx):\n    ctx.create_room(mode='1003:83')\n    ctx.run_challenge_course('jueming')\n")
        self.assertIsNone(challenge_course_source(path))

    def test_edit_keeps_other_station_tasks_and_imported_phase(self):
        document = {'stations': [{'number': 7, 'phase_index': 3, 'tasks': [
            {'type': 'red_door', 'target': 'door7'}, {'type': 'clear', 'no_mobs_seconds': 3},
        ]}, {'number': 12, 'tasks': [{'type': 'boss', 'boost_enabled': False}]}]}
        replace_station_task(document, 7, 1, {'type': 'clear', 'no_mobs_seconds': 5})
        self.assertEqual(document['stations'][0]['phase_index'], 3)
        self.assertEqual(document['stations'][0]['tasks'][0], {'type': 'red_door', 'target': 'door7'})
        self.assertEqual(document['stations'][0]['tasks'][1]['no_mobs_seconds'], 5)
        self.assertFalse(document['stations'][1]['tasks'][0]['boost_enabled'])

    def test_new_task_uses_stable_point_number_and_deleting_one_keeps_the_rest(self):
        document = {'stations': []}
        replace_station_task(document, 19, 0, {'type': 'clear'})
        replace_station_task(document, 19, 1, {'type': 'boss', 'boost_enabled': False})
        replace_station_task(document, 19, 0, None)
        self.assertEqual(document['stations'], [{'number': 19, 'tasks': [{'type': 'boss', 'boost_enabled': False}]}])

    def test_editing_seeded_clear_task_still_compiles_original_authored_route(self):
        from macroflow.execution.ssjj_challenge_station_plan import compile_station_document, seed_station_document

        for course in ('titan', 'jueming'):
            document = seed_station_document(course)
            station = next(row for row in document['stations'] if any(task['type'] == 'clear' for task in row['tasks']))
            index = next(i for i, task in enumerate(station['tasks']) if task['type'] == 'clear')
            replace_station_task(document, station['number'], index, {'type': 'clear', 'no_mobs_seconds': 4})
            normalized = compile_station_document(course, document)
            edited = next(row for row in normalized['stations'] if row['number'] == station['number'])
            self.assertEqual(edited['tasks'][index]['no_mobs_seconds'], 4)
            self.assertGreater(len(edited['phase']['points']), 1)

    def test_inserting_between_points_keeps_existing_numbers_and_their_tasks(self):
        document = {'points': [{'number': 2, 'position': [1, 2, 3]}, {'number': 5, 'position': [4, 5, 6]}],
                    'stations': [{'number': 2, 'tasks': []}, {'number': 5, 'tasks': [{'type': 'boss'}]}]}
        number = insert_station_point(document, 2, [2, 3, 4])
        self.assertEqual(number, 6)
        self.assertEqual([point['number'] for point in document['points']], [2, 6, 5])
        self.assertEqual([station['number'] for station in document['stations']], [2, 6, 5])
        self.assertEqual(document['stations'][-1]['tasks'], [{'type': 'boss'}])

    def test_stale_replan_result_is_replaced_from_the_latest_document(self):
        dialog = SimpleNamespace(_planning=True, _closed=False, _plan_revision=2,
                                 _planned_legs=[], _launch_plan=Mock(), _draw_map=Mock(), status=Mock())
        CourseEditorDialog._plan_ready(dialog, 1, [{'points': [[1, 2, 3]]}], '')
        dialog._launch_plan.assert_called_once()
        self.assertEqual(dialog._planned_legs, [])
        dialog.status.setText.assert_not_called()

    def test_course_page_keeps_a_dirty_python_draft_visible(self):
        from macroflow.ui.qt.pages import scripts

        session = SimpleNamespace(path=Path('native.py'), script=SimpleNamespace(name='关卡'),
                                  uses_source_editor=True, is_python_logic_source=True,
                                  dirty=True, source_buffer=object())
        page = SimpleNamespace(_source_document=scripts.ScriptsPage._source_document,
                               current_file=Mock(), action_editor_scroll=Mock(), course_editor=Mock(),
                               mojin_route_button=Mock(), script_options=Mock(),
                               course_label=Mock(), source_info=Mock(), source_file=Mock(), python_editor=Mock(),
                               save_action=Mock(), record_action_menu=Mock(), banner=Mock())
        with patch.object(scripts, 'challenge_course_source') as recognize:
            scripts.ScriptsPage._sync_document_controls(page, session)
        recognize.assert_not_called()
        page.course_editor.setVisible.assert_called_once_with(False)
        page.python_editor.setVisible.assert_called_once_with(True)

    def test_finished_recording_inserts_after_selection_and_keeps_source_markers(self):
        document = {'points': [{'number': 2, 'position': [1, 2, 3]}, {'number': 5, 'position': [4, 5, 6]}],
                    'stations': [{'number': 2, 'tasks': []}, {'number': 5, 'tasks': [{'type': 'boss'}]}]}
        point = SimpleNamespace(position=(2, 3, 4), on_ground=False, wave=3,
                                markers=(SimpleNamespace(kind='wave', source='PveMessageData'),))
        landed = SimpleNamespace(position=(3, 4, 5), on_ground=True, wave=3, markers=())
        dialog = SimpleNamespace(_closed=False, _record_revision=1, _record_stop=object(), _record_after=2,
                                 document=document, record_button=Mock(), add_point=Mock(), remove_point=Mock(),
                                 status=Mock(), _refresh_points=Mock(), _replan=Mock(), _observed_points=[point])
        CourseEditorDialog._recording_finished(dialog, 1, (point, landed), '')
        self.assertEqual([row['number'] for row in document['points']], [2, 6, 5])
        self.assertEqual(document['points'][1]['position'], [3, 4, 5])
        self.assertEqual(document['observations'][0]['position'], [2, 3, 4])
        self.assertEqual(document['observations'][0]['markers'], [{'kind': 'wave', 'source': 'PveMessageData'}])
        self.assertEqual(document['stations'][-1]['tasks'], [{'type': 'boss'}])
        dialog._replan.assert_called_once()

    def test_red_door_target_uses_map_xy_even_when_wall_has_no_walkable_floor(self):
        task = {'type': 'red_door', 'target': 'gate'}
        chart = SimpleNamespace(unproject=Mock(return_value=(30, 40)))
        dialog = SimpleNamespace(_lookup_pending=False, _pick='target', map_view=SimpleNamespace(chart=chart),
                                 _point=lambda: {'number': 8, 'position': [1, 2, 3]},
                                 task_order=Mock(currentIndex=Mock(return_value=0)), _task=lambda: task,
                                 document={'targets': {'gate': [10, 20, 50]}}, _surface_ready=Mock())
        with patch('macroflow.ui.qt.ssjj_course_editor.resolve_navigation_surface') as surface:
            CourseEditorDialog._map_clicked(dialog, 3, 4)
        surface.assert_not_called()
        dialog._surface_ready.assert_called_once_with(('target', 8, 0), [(30, 40, 50)], '')
