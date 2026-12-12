"""Saved script edits affect the next action of an already-running workflow."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from macroflow.core.models import MacroScript
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import _run_script_step


class LiveWorkflowScriptTests(unittest.TestCase):
    def run_edited_script(self, edit):
        playback = PlaybackService()
        observed = []
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'live.json'
            actions = [{'action_id': 'a', 'type': 'delay', 'ms': 1},
                       {'action_id': 'b', 'type': 'delay', 'ms': 2},
                       {'action_id': 'c', 'type': 'delay', 'ms': 3}]
            def save(rows):
                path.write_text(json.dumps(MacroScript(name='live', actions=rows).to_dict()),
                                encoding='utf-8')
            save(actions)
            def execute(action, *_):
                observed.append((action['action_id'], action['ms']))
                if len(observed) == 1:
                    edit(path, actions, save)
            with patch.object(playback.player, '_execute_action', side_effect=execute), \
                    patch.object(playback.player, '_release_all'), \
                    patch.object(playback.player, '_validate_execution_display'):
                _run_script_step(playback, {'script': str(path)}, None, False, 0, 1,
                                 None, 0, False)
        return observed

    def test_saved_parameter_is_used_before_next_action(self):
        def edit(_path, actions, save):
            actions[1]['ms'] = 20000
            save(actions)
        self.assertEqual(self.run_edited_script(edit), [('a', 1), ('b', 20000), ('c', 3)])

    def test_native_text_dispatches_actions_in_a_workflow(self):
        playback = PlaybackService()
        observed = []
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'route.txt'
            path.write_text('寻路(1, 2, 3)\n寻路(4, 5, 6)\n', encoding='utf-8')

            def execute(action, *_):
                observed.append((action['type'], action['target']))

            with patch.object(playback.player, '_execute_action', side_effect=execute), \
                    patch.object(playback.player, '_release_all'), \
                    patch.object(playback.player, '_validate_execution_display'):
                self.assertTrue(_run_script_step(playback, {'script': str(path)}, None, False, 0, 1,
                                                 None, 0, False))
        self.assertEqual(observed, [('ssjj_mojin_navigate', [1, 2, 3]), ('ssjj_mojin_navigate', [4, 5, 6])])

    def test_deleted_pending_action_does_not_replay_previous_action(self):
        def edit(_path, actions, save):
            save([actions[0], actions[2]])
        self.assertEqual(self.run_edited_script(edit), [('a', 1), ('c', 3)])

    def test_unfinished_external_save_keeps_last_valid_script(self):
        self.assertEqual(self.run_edited_script(
            lambda path, _actions, _save: path.write_text('{', encoding='utf-8')),
            [('a', 1), ('b', 2), ('c', 3)])

    def test_reordering_does_not_repeat_a_completed_action(self):
        self.assertEqual(self.run_edited_script(
            lambda _path, actions, save: save([actions[1], actions[2], actions[0]])),
            [('a', 1), ('b', 2), ('c', 3)])

    def test_editing_rows_before_a_repeated_segment_does_not_expand_its_scope(self):
        playback = PlaybackService()
        actions = [{'type': 'delay', 'action_id': key} for key in 'abcd']
        observed, revisions = [], []
        def execute(action, *_):
            observed.append(action['action_id'])
            if len(observed) == 1:
                revisions.append([dict(row) for row in actions[1:]])
        with patch.object(playback.player, '_execute_action', side_effect=execute), \
                patch.object(playback.player, '_release_all'), \
                patch.object(playback.player, '_validate_execution_display'):
            playback.player.play(actions, repeats=2, start_index=1, segment_end=2, activate_target=False,
                                 refresh_actions=lambda: revisions.pop() if revisions else None)
        self.assertEqual(observed, ['b', 'c', 'b', 'c'])

    def test_repeat_start_tracks_its_action_id_after_a_saved_reorder(self):
        playback = PlaybackService()
        actions = [{'type': 'delay', 'action_id': key} for key in 'abc']
        observed, revisions = [], []
        def execute(action, *_):
            observed.append(action['action_id'])
            if len(observed) == 1:
                revisions.append([dict(actions[2]), dict(actions[0]), dict(actions[1])])
        with patch.object(playback.player, '_execute_action', side_effect=execute), \
                patch.object(playback.player, '_release_all'), \
                patch.object(playback.player, '_validate_execution_display'):
            playback.player.play(actions, repeats=2, repeat_start_action_id='b', activate_target=False,
                                 refresh_actions=lambda: revisions.pop() if revisions else None)
        self.assertEqual(observed, ['a', 'c', 'b', 'b'])

    def test_new_pending_action_is_not_skipped_on_reload(self):
        def edit(_path, actions, save):
            save([actions[0], {'type': 'delay', 'action_id': 'new', 'ms': 9}, *actions[1:]])
        self.assertEqual(self.run_edited_script(edit), [('a', 1), ('new', 9), ('b', 2), ('c', 3)])


if __name__ == '__main__':
    unittest.main()
