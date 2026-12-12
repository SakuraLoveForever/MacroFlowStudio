"""Retry incomplete progress frames without crediting a gate or another room."""
import struct
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from plugins.ssjj_memory_plugin.ssjj_state import GameUnavailable, SnapshotChanged, SSJJReader
from macroflow.execution import ssjj_challenge_progress as progress
from macroflow.execution import zeustool_native_runner as runner
from tools import ssjj_challenge_battle as battle


class ProgressFrameReader:
    contexts = 1

    def __init__(self, failures=1):
        self.failures = failures
        self.frames = 0
        self.sampled = False
        self.shared = 10
        self.kind, self.data, self.map = 47, 300, 100002

    def _read_rift_context(self, name, sample):
        self.frames += 1
        self.sampled = False
        return SSJJReader._read_rift_context(self, name, sample)

    def map_id(self):
        return self.map

    def static(self, cls):
        return 1000

    def fields(self, cls):
        return {'_sharedInstance': 8}

    def field(self, obj, name):
        if obj == 10 and name == '<message>k__BackingField' and self.sampled and self.failures:
            if self.failures > 0:
                self.failures -= 1
            # Exact012 consistency-check boundary: real context_entities.check
            # reaches the real invalid-address typed error after frame fields.
            return SSJJReader.read(self, 0, 8)
        return obj, name

    def ptr(self, address):
        return {1008: self.shared, (10, '<message>k__BackingField'): 20,
                (20, '_entities'): 30, (30, '_slots'): 0x9000,
                0x9018: 1, (200, 'PveMessageData'): self.data}[address]

    def u32(self, address):
        return {'_version': 0, '_lastIndex': 1}[address[1]]

    def read(self, address, size):
        assert address == 0x9020 and size == 16
        return struct.pack('<iiQ', 0, -1, 100)

    def components(self, entity):
        return [200]

    def classof(self, component):
        return component

    def classname(self, cls):
        return 'PveMessageComponent'

    def nullable(self, obj, name, fmt, **options):
        self.sampled = True
        return {'_type': self.kind, '_wave': 1}[name]


class NativeProgressReadReadyTests(TestCase):
    def setUp(self):
        self.reader = ProgressFrameReader()
        self.room = (100002, 1, 2, 3, 4)
        self.driver = runner.NativeBattleDriver(Mock(), {})
        self.driver._progress_errors = (GameUnavailable,)
        self.driver.session = SimpleNamespace(reader=self.reader, map_room=self.room, active=Mock())
        self.driver.progress = progress.ChallengeProgress(self.reader, 100002, self.room)
        self.enterContext(patch.object(battle, '_session_checkpoint', return_value=False))
        self.sleep = self.enterContext(patch.object(battle, 'sleep'))

    def test_real_frame_collection_check_failure_then_new_message_completes_checkpoint(self):
        self.driver.checkpoint(None)
        self.assertEqual(self.reader.frames, 2)
        self.assertEqual(self.driver.progress._message.kind, 47)
        self.assertEqual(self.driver.progress._sequence, 0)
        self.assertEqual(self.driver.progress._door_state, 'unknown')
        self.assertEqual(self.driver.session.active.call_count, 3)
        self.sleep.assert_called_once_with(battle.MEMORY_RETRY_PAUSE)

    def test_five_failed_complete_frames_do_not_credit_a_break_or_release_barrier(self):
        self.reader.failures, self.reader.kind = -1, 48
        self.driver.progress._primed = self.driver.progress._door_armed = True
        self.driver.progress._door_state = 'active'
        self.driver.barrier = 7
        with self.assertRaises(battle._MemoryReadFailed) as caught:
            self.driver.checkpoint(None)
        self.assertIsInstance(caught.exception.__cause__, GameUnavailable)
        self.assertEqual(self.reader.frames, battle.MEMORY_READ_ATTEMPTS)
        self.assertEqual(self.driver.progress._sequence, 0)
        self.assertEqual(self.driver.progress._door_state, 'active')
        self.assertIsNone(self.driver.progress._message)
        self.assertEqual(self.driver.barrier, 7)

    def test_arm_retries_before_committing_barrier_then_keeps_active_until_fresh_break(self):
        point = runner.NativePoint((1, 2, 3), 6)
        self.driver._arm_gate(point)
        self.assertEqual(self.reader.frames, 2)
        self.assertEqual(self.driver.progress._door_state, 'active')
        barrier = self.driver.barrier
        self.driver._arm_gate(point)
        self.assertEqual(self.reader.frames, 2, 'same station must retain its active observation')
        self.reader.kind, self.reader.data = 48, 301
        self.driver.checkpoint(None)
        self.assertEqual(self.driver.progress._door_state, 'broken')
        self.assertGreater(self.driver.progress._sequence, barrier)

    def test_changed_room_or_settled_after_partial_frame_prevents_a_second_read(self):
        for error in (battle.ChallengeStopped('room changed'), battle.ChallengeBattleSettled('settled')):
            with self.subTest(error=type(error).__name__):
                self.reader.frames, self.reader.failures = 0, 1
                self.driver.session.active = Mock(side_effect=[None, error])
                with self.assertRaises(type(error)) as caught:
                    self.driver.checkpoint(None)
                self.assertIs(caught.exception, error)
                self.assertEqual(self.reader.frames, 1)
                self.assertIsNone(self.driver.progress._message)

    def test_ready_path_and_other_errors_stay_strict_without_extra_delay(self):
        self.reader.failures = 0
        self.driver.checkpoint(None)
        self.assertEqual(self.reader.frames, 1)
        self.sleep.assert_not_called()
        for error in (RuntimeError('message invalid'), SnapshotChanged('context changed'),
                      battle.ChallengeStopped('stop'), battle.ChallengeBattleSettled('settled')):
            with self.subTest(error=type(error).__name__):
                with (patch.object(self.driver.progress, 'sample', side_effect=error) as read,
                      self.assertRaises(type(error)) as caught):
                    self.driver.checkpoint(None)
                self.assertIs(caught.exception, error)
                read.assert_called_once()
        self.reader.map = 100003
        with self.assertRaisesRegex(RuntimeError, '地图已变化'):
            self.driver.checkpoint(None)

    def test_real_shared_context_replacement_is_not_retried_or_committed(self):
        self.reader.failures = 0
        nullable = self.reader.nullable

        def change_context(*args, **kwargs):
            value = nullable(*args, **kwargs)
            self.reader.shared = 11
            return value

        with (patch.object(self.reader, 'nullable', side_effect=change_context),
              self.assertRaises(SnapshotChanged)):
            self.driver.checkpoint(None)
        self.assertEqual(self.reader.frames, 1)
        self.assertIsNone(self.driver.progress._message)
        self.assertEqual(self.driver.progress._sequence, 0)
        self.sleep.assert_not_called()
