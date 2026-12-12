from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_rift_room_launch as launch
from macroflow.execution.adventure_battle_exit import BattleProcessPending


class RiftRoomLaunchTests(TestCase):
    def setUp(self):
        self.lobby = Mock(pid=20)
        self.background = Mock(guarded_process=None, suppressed_without_child=False)
        self.unity = Path('fixture/battle/1_64/SSJJ_BattleClient_Unity.exe').resolve()
        self.background.installation.unity_path = self.unity
        self.background.status.return_value = {'state': 'armed', 'launcher_pid': None, 'unity_pid': None}
        self.background.prepare.return_value = self.background.arm.return_value = True
        self.background.start.return_value = self.background.reset.return_value = True
        self.enterContext(patch.object(launch, 'RiftBackground', return_value=self.background))
        self.candidates = self.enterContext(patch.object(launch.psutil, 'process_iter', return_value=[]))
        self.stock = self.enterContext(patch.object(launch.AdventureBattleExit, 'find_battle', return_value=None))
        self.owner = launch.RiftRoomLaunch(self.lobby)
        self.room = {'roomId': '1234'}
        self.session = SimpleNamespace(lock=RLock(), target=self.room, joined_room=None, battle_start_target=None,
                                       phase='joining', pending=('joinRpgRoom', 45), running=True,
                                       identity=7, raw_player={'uid': 9}, report_shard=(4, 3),
                                       join_ack_missing=False, ended=False, returned=False, battle_returned_at=None)
        self.bridge = SimpleNamespace(lock=RLock(), pid=20, session=object(), master_socket='m', rpg_socket='r',
                                      socket_tokens={'m': 1, 'r': 2}, rpg_authenticated=True, battle_engine=1)
        self.owner.prepare()

    def arm(self):
        self.assertTrue(self.owner.arm(self.bridge, self.session, self.room))

    def accepted(self):
        self.session.phase, self.session.pending = 'occupied', None
        self.session.joined_room = self.session.battle_start_target = self.room
        self.bridge.battle_engine = 1

    def advance(self, allowed=lambda: True):
        return self.owner.advance(self.bridge, self.session, allowed=allowed)

    def test_arm_and_advance_require_exact_visit_unity_and_current_tokens(self):
        self.arm()
        self.assertIsNone(self.bridge.battle_engine)
        self.background.arm.assert_called_once_with('1234', 3_000_400_000_007)
        self.assertFalse(self.advance())
        self.accepted()
        self.session.battle_start_target = dict(self.room)
        self.assertFalse(self.advance())
        self.session.battle_start_target = self.room
        self.session.join_ack_missing = True
        self.assertFalse(self.advance())
        self.session.join_ack_missing = False
        self.bridge.socket_tokens['r'] = 3
        self.assertFalse(self.advance())
        self.bridge.socket_tokens['r'] = 2
        self.bridge.battle_engine = 0
        self.assertFalse(self.advance())
        self.bridge.battle_engine = 1

        def start(*_, before_start):
            self.assertFalse(self.bridge.lock._is_owned())
            self.assertFalse(self.session.lock._is_owned())
            return before_start()

        self.background.start.side_effect = start
        self.assertTrue(self.advance())
        self.assertFalse(self.advance())
        self.background.start.assert_called_once()
        self.assertEqual(self.background.start.call_args.args, ('1234', 3_000_400_000_007))

    def test_activity_stop_or_new_socket_during_capture_prevents_native_start(self):
        self.arm()
        self.accepted()
        active = True

        def stopped(*_, before_start):
            nonlocal active
            active = False
            return before_start()

        def replaced(*_, before_start):
            self.bridge.socket_tokens['m'] += 1
            return before_start()

        self.background.start.side_effect = stopped
        self.assertFalse(self.advance(lambda: active))
        active = True
        self.background.start.side_effect = replaced
        self.assertFalse(self.advance(lambda: active))

    def test_return_scope_never_accepts_missing_uid_during_join_or_fresh_changed_account(self):
        self.arm()
        self.session.raw_player = None
        self.assertFalse(self.owner.same_connection(self.bridge, self.session, returning=True))
        self.session.phase = 'exiting'
        self.assertFalse(self.owner.same_connection(self.bridge, self.session))
        self.assertTrue(self.owner.same_connection(self.bridge, self.session, returning=True))
        self.session.report_shard = (5, 3)
        self.assertFalse(self.owner.same_connection(self.bridge, self.session, returning=True))
        self.session.report_shard = (4, 3)
        self.session.raw_player = {'uid': 10}
        self.assertFalse(self.owner.same_connection(self.bridge, self.session, returning=True))

    def test_pending_is_never_absent_and_exact_bound_process_cannot_be_replaced(self):
        self.assertIsNone(self.owner.find_battle(20))
        self.stock.assert_called_once_with(20)
        self.arm()
        with self.assertRaises(BattleProcessPending):
            self.owner.find_battle(20)
        self.accepted()
        self.advance()
        process = Mock(pid=42)
        process.name.return_value = self.unity.name
        process.exe.return_value = str(self.unity)
        self.background.guarded_process = process
        self.candidates.return_value = [process]
        self.assertEqual(self.owner.find_battle(20), 42)
        self.owner.protect(42)
        self.assertIs(self.owner.bound_process, process)
        other = Mock(pid=43)
        other.name.return_value = self.unity.name
        other.exe.return_value = str(self.unity)
        self.candidates.return_value = [process, other]
        with self.assertRaises(BattleProcessPending):
            self.owner.find_battle(20)
        self.background.guarded_process = None
        self.background.suppressed_without_child = True
        self.candidates.return_value = []
        self.stock.return_value = 43
        with self.assertRaises(BattleProcessPending):
            self.owner.find_battle(20)
        self.stock.return_value = None
        self.assertIsNone(self.owner.find_battle(20))
        self.background.status.assert_not_called()

    def test_uncertain_arm_retains_attempt_until_confirmed_terminal_reset(self):
        self.background.arm.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.owner.arm(self.bridge, self.session, self.room)
        self.assertIs(self.owner.attempt.target, self.room)
        self.background.reset.side_effect = [False, True]
        self.assertFalse(self.owner.reset_terminal())
        self.assertIsNotNone(self.owner.attempt)
        self.assertTrue(self.owner.reset_terminal())
        self.assertIsNone(self.owner.attempt)
