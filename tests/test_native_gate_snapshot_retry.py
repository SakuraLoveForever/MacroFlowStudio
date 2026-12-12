"""A changed player collection is resampled within the bound gate checkpoint."""
from itertools import count
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from plugins.ssjj_memory_plugin import ssjj_pve as pve
from macroflow.execution import ssjj_challenge_progress as progress
from macroflow.execution import zeustool_native_runner as runner
from tests import test_native_gate_wait_combat as gate_tests
from tools import ssjj_challenge_battle as battle


class ChangingCollectionReader:
    """Empty real PVE collection with publication changes at its version field."""
    contexts = 100

    def __init__(self, tear_on_sample=1, persistent=False):
        self.tear_on_sample = tear_on_sample
        self.persistent = persistent
        self.samples = self.version_reads = 0
        self.version = 0

    def map_id(self):
        return 100001

    def static(self, cls):
        return 1000

    def fields(self, cls):
        return {'_sharedInstance': 8}

    def field(self, obj, name):
        return name

    def ptr(self, address):
        return {1008: 10, '<player>k__BackingField': 20, '_entities': 30, '_slots': 40}[address]

    def u32(self, address):
        if address == '_lastIndex':
            self.samples += 1
            return 0
        assert address == '_version'
        self.version_reads += 1
        value = self.version
        # Initial version is read before _lastIndex. Change only the validation
        # read, reproducing the production context_entities.check failure.
        if self.samples >= self.tear_on_sample and (self.persistent or self.version == 0):
            self.version += 1
        return value


class NativeGateSnapshotRetryTests(TestCase):
    def setUp(self):
        self.driver = gate_tests.NativeGateWaitingTests().driver(0)
        self.reader = ChangingCollectionReader()
        self.driver.session.reader = self.reader
        self.driver.session.pve = pve
        self.driver.session.active = Mock()
        self.driver.session.deadline = 10000
        self.driver.session.playback_player = None
        def frame(*args, **kwargs):
            counts = pve.read_enemy_counts(self.reader)
            if counts.map_id != self.driver.session.map_id:
                raise RuntimeError('目标计数地图已变化')
            return (1, (0, 0, 0), (0, 0), (1, 1), [], (0, 0, 0))
        self.driver.session.aim_frame = Mock(side_effect=frame)
        self.current = progress.ChallengeMessage(200, 301, 47, 1)
        self.enterContext(patch.object(progress, 'read_challenge_message',
            side_effect=lambda reader: (100001, self.current)))
        self.enterContext(patch.object(runner, 'monotonic', side_effect=count(0, 1)))
        self.enterContext(patch.object(battle, 'sleep'))
        self.point = runner.NativePoint((0, 0, 0), 6)
        self.following = runner.NativePoint((0, 1000, 0))

    def run_gate(self):
        self.driver.gate(self.point, self.following, self.driver.runtime)

    def test_real_aim_checkpoint_resamples_changed_collection_before_break_confirmation(self):
        self.reader.tear_on_sample = 2
        real_aim = battle._aim

        def aim(session, **options):
            self.current = progress.ChallengeMessage(200, 302, 48, 1)
            return real_aim(session, **options)

        with (patch.object(battle, '_aim', side_effect=aim) as shoot,
              patch.object(battle, '_AimInputs') as inputs,
              patch.object(pve, 'read_enemy_counts', wraps=pve.read_enemy_counts) as reads):
            self.run_gate()
        self.assertGreaterEqual(reads.call_count, 3)
        self.assertEqual(self.reader.version, 1)
        self.assertGreaterEqual(self.driver.session.aim_frame.call_count, 2)
        shoot.assert_called_once()
        inputs.return_value.close.assert_called_once()
        self.assertIsNone(self.driver.barrier)

    def test_persistent_publication_changes_stop_at_existing_five_attempt_budget(self):
        self.reader.persistent = True
        with (patch.object(pve, 'read_enemy_counts', wraps=pve.read_enemy_counts) as reads,
              patch.object(battle, '_aim') as shoot,
              self.assertRaises(battle._MemoryReadFailed)):
            self.run_gate()
        self.assertEqual(reads.call_count, battle.MEMORY_READ_ATTEMPTS)
        shoot.assert_not_called()
        self.assertIsNotNone(self.driver.barrier)

    def test_room_change_and_settlement_during_resample_stop_without_next_read(self):
        for error in (battle.ChallengeStopped('room changed'), battle.ChallengeBattleSettled('settled')):
            with self.subTest(error=type(error).__name__):
                self.reader.version = self.reader.samples = 0
                def active_after_count_read():
                    if self.reader.samples:
                        raise error
                self.driver.session.active = Mock(side_effect=active_after_count_read)
                with (patch.object(pve, 'read_enemy_counts', wraps=pve.read_enemy_counts) as reads,
                      self.assertRaises(type(error))):
                    self.run_gate()
                self.assertEqual(reads.call_count, 1)

    def test_other_read_errors_and_wrong_map_remain_strict(self):
        for result in (RuntimeError('bad memory'), SimpleNamespace(map_id=100002, mobs=0, bosses=0)):
            with self.subTest(result=result):
                reader = Mock(side_effect=result) if isinstance(result, Exception) else Mock(return_value=result)
                with (patch.object(pve, 'read_enemy_counts', reader), self.assertRaises(RuntimeError)):
                    self.run_gate()
                self.assertEqual(reader.call_count, 1)
