"""Unified sweeps use mocked services only, no game connections."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from macroflow.services.unified_adventure_sweep import UnifiedAdventureSweep


class UnifiedAdventureSweepTests(TestCase):
    def fixture(self):
        adventure = Mock(running=False, busy=False)
        adventure.snapshot.return_value = dict(enabled={'trial': False, 'forbidden': False}, status='idle', rows=[], running=False, busy=False, outcome='idle')
        arena = Mock()
        arena.snapshot.return_value = dict(busy=False, outcome='idle', status='arena', result='', used=0, remaining=10)
        adventure.start.side_effect = lambda *args, **kwargs: adventure.snapshot.return_value.update(running=True, outcome='running')
        arena.sweep.side_effect = lambda count: arena.snapshot.return_value.update(busy=True, outcome='running')
        service = UnifiedAdventureSweep(adventure, arena, thread_factory=Mock())
        return service, adventure, arena

    def test_combined_scope_waits_for_adventure_including_endless(self):
        service, adventure, arena = self.fixture()
        service.start({'trial': True}, normal_arena=True, endless_zone_modes=('multi',))
        adventure.start.assert_called_once_with({'trial': True}, endless_zone_modes=('multi',))
        arena.sweep.assert_not_called()
        service.advance()
        arena.sweep.assert_not_called()
        adventure.snapshot.return_value.update(running=False, outcome='completed')
        service.advance()
        arena.sweep.assert_called_once_with(1)
        service.advance()
        self.assertEqual(arena.sweep.call_count, 1)

    def test_stop_drops_queued_scope_and_never_restarts(self):
        service, adventure, arena = self.fixture()
        service.start({'trial': True}, normal_arena=True)
        service.stop()
        adventure.snapshot.return_value.update(running=False, outcome='completed')
        service.advance()
        arena.sweep.assert_not_called()
        arena.stop.assert_called_once()
        adventure.stop.assert_called_once()
        self.assertFalse(service.running)

    def test_error_or_unknown_never_starts_next_scope(self):
        for outcome in ('error', 'stopped'):
            with self.subTest(outcome=outcome):
                service, adventure, arena = self.fixture()
                service.start({'trial': True}, normal_arena=True)
                adventure.snapshot.return_value.update(running=False, outcome=outcome, status='结果未知')
                service.advance()
                arena.sweep.assert_not_called()
                self.assertEqual(service.snapshot()['status'], '结果未知')

    def test_arena_only_completes_without_starting_legacy(self):
        service, adventure, arena = self.fixture()
        service.start({'trial': False}, normal_arena=True)
        arena.snapshot.return_value.update(busy=False, outcome='completed', result='完成10次')
        service.advance()
        adventure.start.assert_not_called()
        self.assertFalse(service.running)
        self.assertEqual(service.snapshot()['status'], '完成10次')

    def test_legacy_only_delegates_unchanged_and_busy_prevents_overlap(self):
        service, adventure, arena = self.fixture()
        arena.snapshot.return_value['busy'] = False
        service.start({'trial': True}, mainline_level_ids=(1,))
        adventure.start.assert_called_once_with({'trial': True}, mainline_level_ids=(1,))
        arena.sweep.assert_not_called()
        adventure.busy = True
        with self.assertRaisesRegex(RuntimeError, '收尾'):
            service.start({'trial': True})

    def test_close_cancels_queue_and_closes_adventure(self):
        service, adventure, arena = self.fixture()
        service.start({'trial': True}, normal_arena=True)
        service.close()
        adventure.snapshot.return_value.update(running=False, outcome='completed')
        service.advance()
        arena.sweep.assert_not_called()
        adventure.close.assert_called_once()

    def test_sequence_thread_failure_stops_started_service_and_releases_reservation(self):
        service, adventure, arena = self.fixture()
        service.thread_factory.return_value.start.side_effect = RuntimeError('thread limit')
        with self.assertRaisesRegex(RuntimeError, 'thread limit'):
            service.start({'trial': True}, normal_arena=True)
        adventure.stop.assert_called_once()
        arena.stop.assert_called_once()
        arena.sweep.assert_not_called()
        self.assertFalse(service._arena_phase)
        self.assertIsNone(service._pending)

    def test_arena_only_snapshot_does_not_restore_old_scope(self):
        service, adventure, arena = self.fixture()
        adventure.snapshot.return_value['enabled'] = {'trial': True, 'forbidden': True}
        service.start({'trial': False, 'forbidden': False}, normal_arena=True)
        self.assertEqual(service.snapshot()['enabled'],
                         {'trial': False, 'forbidden': False, 'normal_arena': True})

    def test_arena_waits_for_other_game_tasks_and_stop_drops_wait(self):
        service, adventure, arena = self.fixture()
        service.busy_provider = Mock(return_value=True)
        service.start({'trial': False}, normal_arena=True)
        arena.sweep.assert_not_called()
        self.assertTrue(service.running)
        service.advance()
        arena.sweep.assert_not_called()
        service.busy_provider.return_value = False
        service.advance()
        arena.sweep.assert_called_once_with(1)

    def test_busy_arena_queue_can_be_stopped_before_dispatch(self):
        service, adventure, arena = self.fixture()
        service.busy_provider = Mock(return_value=True)
        service.start({'trial': False}, normal_arena=True)
        service.stop()
        service.busy_provider.return_value = False
        service.advance()
        arena.sweep.assert_not_called()

    def test_arena_only_scope_restores_after_restart_without_old_scopes_or_progress_loss(self):
        from copy import deepcopy
        from macroflow.core import storage
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        service, adventure, arena = self.fixture()
        progress = {'account:date': {'trial': {'free': 3}, 'pending': None}}
        settings = {'adventure_sweep': {'enabled': {'trial': True, 'forbidden': True},
                    'mainline_level_ids': [12], 'progress': deepcopy(progress)}}
        with TemporaryDirectory() as directory, patch.object(storage, 'SETTINGS_PATH', Path(directory) / 'settings.json'):
            service.persist_selection = lambda scope: storage.update_app_settings(settings, {'adventure_sweep_scope': scope})
            service.start({'trial': False, 'forbidden': False}, normal_arena=True)
            saved = storage.load_app_settings()
            self.assertEqual(saved['adventure_sweep']['progress'], progress)
            old_adventure, old_arena = Mock(running=False, busy=False), Mock()
            old_adventure.snapshot.return_value = dict(enabled={'trial': True, 'forbidden': True},
                mainline_level_ids=[12], endless_zone_modes=('multi',), status='idle')
            old_arena.snapshot.return_value = dict(busy=False)
            reopened = UnifiedAdventureSweep(old_adventure, old_arena, selection=saved['adventure_sweep_scope'])
            state = reopened.snapshot()
            self.assertEqual(state['enabled'], {'trial': False, 'forbidden': False, 'normal_arena': True})
            self.assertEqual(state['mainline_level_ids'], [])
            self.assertEqual(state['endless_zone_modes'], ())
            old_adventure.start.assert_not_called()
            old_arena.sweep.assert_not_called()

    def test_full_scope_persistence_failure_prevents_every_job_and_keeps_selection(self):
        service, adventure, arena = self.fixture()
        service.persist_selection = Mock(side_effect=PermissionError('read only'))
        before = service.snapshot()['enabled'].copy()
        with self.assertRaisesRegex(PermissionError, 'read only'):
            service.start({'trial': False, 'forbidden': False}, normal_arena=True)
        adventure.start.assert_not_called()
        arena.sweep.assert_not_called()
        self.assertEqual(service.snapshot()['enabled'], before)
        self.assertIsNone(service._pending)
        self.assertFalse(service.running)
