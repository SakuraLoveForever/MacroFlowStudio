from contextlib import nullcontext
from pathlib import Path
import shutil
import subprocess
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_rift_input as backend
from macroflow.execution.ssjj_workspace_input import WorkspaceBattle, workspace_battle
from tools import ssjj_challenge_battle as challenge


class WorkspaceInputTests(unittest.TestCase):
    def setUp(self):
        self.process = Mock(pid=2)
        self.process.is_running.return_value = True
        self.reader = Mock(pid=2)
        self.reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=47, position=(0, 0, 0), yaw=0, pitch=0, dead=False,
            on_ground=True, client_time=100)
        self.player = Mock(paused=False, stop_event=Event())
        self.player.wait_while_paused.return_value = None
        self.exports = Mock()
        for name, value in {
            'status': {'frames': 1}, 'enable_combat': {'enabled': True},
            'revoke_route_input': {'disarmed': True}, 'release_combat_input': {'released': True},
            'release_user_keys': {'released': True}, 'set_combat_input': {'armed': True},
            'set_user_key': {'accepted': True}, 'dispose': {'disposed': True, 'disarmed': True},
            'set_route_input': 11,
        }.items():
            getattr(self.exports, name).return_value = value
        self.session = Mock()
        self.session.create_script.return_value.exports_sync = self.exports
        self.enterContext(patch('frida.attach', return_value=self.session))
        self.enterContext(patch.object(backend, 'frida_native_deadline', side_effect=lambda *_: nullcontext()))
        self.verify = Mock(return_value=True)
        guard = Mock()
        guard.valid.return_value = True
        self.enterContext(patch('macroflow.execution.ssjj_workspace_input.protect_workspace_cursor', return_value=guard))
        for name in ('send_key', 'send_button', 'send_move_relative', 'activate_window'):
            self.enterContext(patch('macroflow.input.wininput.' + name,
                                    side_effect=AssertionError('Unexpected desktop input')))
            self.enterContext(patch.object(challenge, name, side_effect=AssertionError('Unexpected desktop input')))

    def open(self):
        context = backend.open_workspace_input(self.player, self.reader, 47,
                                                process=self.process, background_check=self.verify)
        self.addCleanup(context.close)
        return context

    def test_private_route_aim_fire_slow_walk_and_cleanup_use_only_process_rpc(self):
        context = self.open()
        context.move(forward=True, slow_walk=True, dx=5, dy=8, lease_seconds=.24)
        self.exports.set_route_input.assert_called_with(['W', 'CapsLock'], 5, -8, 240)
        context.turn(4, -6)
        self.exports.set_route_input.assert_called_with([], 4, 6, 150)
        context.combat(fire=True, skill=True)
        context.key(80, True)
        context.key(80, False)
        context.release()
        self.exports.release_combat_input.assert_called()
        self.exports.release_user_keys.assert_called()
        context.close()
        self.session.detach.assert_called_once()

    def test_identity_failure_revokes_armed_route_and_combat(self):
        context = self.open()
        context.move(forward=True)
        context.combat(fire=True)
        self.verify.return_value = False
        with self.assertRaises(RuntimeError):
            context.turn(1, 2)
        self.exports.revoke_route_input.assert_called()
        self.exports.release_combat_input.assert_called()

    def test_bad_route_cancel_ack_still_releases_fire_and_user_keys(self):
        context = self.open()
        context.move(forward=True)
        self.exports.revoke_route_input.return_value = {'disarmed': False}
        with self.assertRaises(RuntimeError):
            context.release()
        self.exports.release_combat_input.assert_called()
        self.exports.release_user_keys.assert_called()
        self.exports.revoke_route_input.return_value = {'disarmed': True}

    def test_private_checkpoint_skips_desktop_guards_and_focus_recovery(self):
        context = self.open()
        battle = SimpleNamespace(process_input=context, playback_player=self.player)
        self.assertFalse(challenge._session_checkpoint(battle))
        self.player._poll_guards.assert_not_called()
        self.player._settle_after_guard.assert_not_called()
        self.player._between_actions.assert_not_called()
        with patch.object(challenge, '_focus_window', side_effect=AssertionError('focus')):
            challenge.ChallengeBattle()._acquire_focus(battle, force=True)

    def test_private_aim_lease_and_skill_do_not_send_os_input(self):
        context = self.open()
        battle = SimpleNamespace(process_input=context, playback_player=self.player,
                                 input_guard=Mock(), deadline=challenge.monotonic() + 1)
        inputs = challenge._AimInputs(battle)
        try:
            self.assertTrue(inputs.hold_fire(fresh_until=challenge.monotonic() + challenge.AIM_LEASE))
            self.assertTrue(inputs.pulse_skill(fresh_until=challenge.monotonic() + challenge.AIM_LEASE))
            self.assertFalse(inputs.hold_fire(fresh_until=challenge.monotonic() + challenge.AIM_LEASE))
            inputs.release()
        finally:
            inputs.close()
        self.exports.set_combat_input.assert_called()
        self.exports.release_combat_input.assert_called()

    def test_pause_releases_all_process_lanes(self):
        context = self.open()
        context.combat(fire=True)
        self.player.paused = True
        context.checkpoint()
        self.exports.release_combat_input.assert_called()
        self.exports.release_user_keys.assert_called()

    def test_failed_enable_ack_closes_attached_session(self):
        self.exports.enable_combat.return_value = {'enabled': False}
        with self.assertRaises(RuntimeError):
            self.open()
        self.session.detach.assert_called_once()

    def test_native_vm_lease_and_field_semantics(self):
        node = shutil.which('node')
        self.assertIsNotNone(node)
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run([node, 'tests/fixtures/ssjj_workspace_input.cjs',
                                 'src/macroflow/execution/ssjj_rift_input.js'], cwd=root,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_ordinary_route_pins_real_room_pointers_before_process_input(self):
        from macroflow.execution import ssjj_navigation as navigation
        from unittest.mock import MagicMock
        session = object.__new__(challenge._BattleSession)
        session.reader = self.reader
        session.map_id, session.race_type = 47, 1
        session.map_route_room = session.combat_room = None
        session.expected_process = self.process
        session.shared_slot, session.room_slot, session.data_slot = 1, 2, 3
        session.shared, session.room, session.data = 10, 20, 30
        session.game, session.result, session.room_data = 40, 50, 60
        session.check_room, session.check_control, session.check_camera = Mock(), Mock(), Mock()
        session.playback_player = self.player
        session.input_guard = Mock()
        session.player = Mock(return_value=self.reader.snapshot_stable.return_value)
        session.nearby_frame = Mock(return_value=None)
        pointers = {1: 10, 2: 20, 3: 30}
        self.reader.ptr.side_effect = pointers.__getitem__
        self.reader.map_id.return_value = 47
        self.reader.read.return_value = b'\x00'
        workspace = Mock(process=self.process)
        workspace.verify.return_value = True
        reader_factory = MagicMock()
        reader_factory.return_value.__enter__.return_value = self.reader
        context = None

        def open_input(player, reader, map_id, *, process, background_check):
            nonlocal context
            context = backend._ProcessRoute(player, reader, map_id, process, background_check, Mock())
            context._exports = self.exports
            context.combat_enabled = True
            return context

        def follow(ctx, _route, **options):
            ctx.move(forward=True)
            self.exports.set_route_input.assert_called_once()
            self.assertEqual(session.combat_room, (47, 10, 20, 40, 30))
            pointers[2] = 21  # Same PID and map, a different actual battleRoom pointer.
            ctx.move(dx=5)
            self.fail('Changed battle room was allowed to arm another input')

        with (patch.object(navigation, 'plugin', SimpleNamespace(SSJJReader=reader_factory,
                                                                GameUnavailable=OSError)),
              patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=workspace),
              patch.object(challenge, 'import_plugin', return_value=SimpleNamespace(__name__='memory', GameUnavailable=OSError, SnapshotChanged=RuntimeError)),
              patch.object(challenge, 'import_module'),
              patch.object(challenge, '_BattleSession', return_value=session),
              patch.object(challenge, '_int', return_value=1),
              patch.object(challenge, '_battle_status', return_value=(True, False)),
              patch.object(backend, 'open_workspace_input', side_effect=open_input),
              patch.object(navigation, 'follow_route', side_effect=follow)):
            with self.assertRaises(challenge.ChallengeStopped):
                navigation.run_route_action(self.player, {'map_id': 47, 'points': [(0, 0, 0), (100, 0, 0)]})
        self.exports.set_route_input.assert_called_once()
        self.exports.revoke_route_input.assert_called_once()
        self.exports.release_combat_input.assert_called()
        self.exports.release_user_keys.assert_called()
        self.assertTrue(context._closed)

    def test_route_rebind_cannot_replace_the_pinned_battle_identity(self):
        session = object.__new__(challenge._BattleSession)
        session.reader = self.reader
        session.map_id = 47
        session.shared, session.room, session.game, session.data = 10, 20, 40, 30
        session.active = Mock()
        workspace = Mock()
        with patch.object(challenge, 'import_plugin', return_value=SimpleNamespace(__name__='memory', GameUnavailable=OSError, SnapshotChanged=RuntimeError)), \
                patch.object(challenge, 'import_module'), \
                patch.object(challenge, '_BattleSession', return_value=session):
            check = challenge.bind_route_session(self.reader, 47, workspace)
        self.assertEqual(session.combat_room, (47, 10, 20, 40, 30))
        session.room = 21
        session.map_route_room = None
        session.expected_process = self.process
        # The active implementation rejects the rebound room before reading memory.
        session.active = lambda: challenge._BattleSession._active_once(session)
        with self.assertRaises(challenge.ChallengeStopped):
            check()



class WorkspaceMembershipTests(unittest.TestCase):
    def test_reused_pid_or_departed_desktop_fails_identity(self):
        process = Mock()
        process.create_time.return_value = 5
        battle = WorkspaceBattle(process, 'MacroFlowWorkspace-test')
        process.create_time.return_value = 6
        self.assertFalse(battle.verify())
        process.create_time.return_value = 5
        with patch('macroflow.execution.ssjj_workspace_input._desktop_names', return_value={'Default'}):
            self.assertFalse(battle.verify())

    def test_foreground_game_uses_existing_backend(self):
        with patch('psutil.Process'), patch('macroflow.execution.ssjj_workspace_input._desktop_names',
                                            return_value={'Default'}), \
                patch('macroflow.execution.workspace_instance.current_workspace', return_value=None):
            self.assertIsNone(workspace_battle(4))

    def test_private_client_cannot_fall_back_to_foreground_game(self):
        with patch('psutil.Process'), patch('macroflow.execution.ssjj_workspace_input._desktop_names',
                                            return_value={'Default'}), \
                patch('macroflow.execution.workspace_instance.current_workspace', return_value=Mock()):
            with self.assertRaises(RuntimeError):
                workspace_battle(4)


class WorkspaceCursorTests(unittest.TestCase):
    def setUp(self):
        from macroflow.execution import ssjj_workspace_input
        self.module = ssjj_workspace_input
        self.process = Mock(pid=22)
        self.process.create_time.return_value = 5
        self.enterContext(patch.object(self.module, '_cursor_guards', {}))
        self.thread = self.enterContext(patch.object(self.module, 'Thread'))
        self.enterContext(patch.object(self.module, 'frida_native_deadline', side_effect=lambda *_: nullcontext()))

    def test_guard_is_installed_once_across_actions_and_pid_reuse_gets_new_guard(self):
        first, second = Mock(), Mock()
        with patch.object(self.module, '_CursorGuard', side_effect=[first, second]) as create:
            self.assertIs(self.module.protect_workspace_cursor(self.process), first)
            self.assertIs(self.module.protect_workspace_cursor(self.process), first)
            self.assertEqual(create.call_count, 1)
            self.process.create_time.return_value = 6
            self.assertIs(self.module.protect_workspace_cursor(self.process), second)
            self.assertEqual(create.call_count, 2)
        first.session.detach.assert_not_called()

    def test_failed_install_is_not_cached_and_can_be_retried(self):
        with patch.object(self.module, '_CursorGuard', side_effect=[RuntimeError('install'), Mock()]):
            with self.assertRaises(RuntimeError):
                self.module.protect_workspace_cursor(self.process)
            self.assertEqual(self.module._cursor_guards, {})
            self.module.protect_workspace_cursor(self.process)
            self.assertEqual(len(self.module._cursor_guards), 1)

    def test_guard_verifies_exact_pid_exe_and_four_native_hooks(self):
        session = Mock(is_detached=False)
        script = session.create_script.return_value
        script.exports_sync.install.return_value = {'state': 'ready', 'hooks': 4}
        with patch('frida.attach', return_value=session):
            guard = self.module._CursorGuard(self.process)
        script.exports_sync.install.assert_called_once_with(22, self.process.exe())
        self.assertTrue(guard.valid())
        self.process.create_time.return_value = 7
        self.assertFalse(guard.valid())

    def test_bad_install_ack_starts_cleanup_without_caching(self):
        session = Mock()
        session.create_script.return_value.exports_sync.install.return_value = {'state': 'failed'}
        with patch('frida.attach', return_value=session):
            with self.assertRaises(RuntimeError):
                self.module.protect_workspace_cursor(self.process)
        self.assertEqual(self.module._cursor_guards, {})
        self.thread.return_value.start.assert_called_once()

    def test_exit_monitor_retires_guard_and_removes_cache(self):
        guard = object.__new__(self.module._CursorGuard)
        guard.process, guard.created, guard.ready = self.process, 5, True
        guard.valid = Mock(return_value=False)
        guard._retire = Mock()
        self.module._cursor_guards[(22, 5)] = guard
        guard.watch()
        guard._retire.assert_called_once()
        self.assertEqual(self.module._cursor_guards, {})

    def test_detach_failure_is_retried_until_confirmed(self):
        guard = object.__new__(self.module._CursorGuard)
        guard.process, guard.session, guard.ready = self.process, Mock(), True
        first = Mock(pending=False)
        first.wait.return_value = False
        second = Mock()
        second.wait.return_value = True
        with patch.object(self.module, 'BattleSessionDetach', side_effect=[first, second]), \
                patch.object(self.module.time, 'sleep'):
            guard._retire()
        self.assertFalse(guard.ready)
        first.wait.assert_called_once_with(timeout=.5)
        second.wait.assert_called_once_with(timeout=.5)


    def test_already_detached_guard_can_be_reinstalled_without_permanent_cache(self):
        old = Mock()
        old.valid.return_value = False
        old.session.is_detached = True
        self.module._cursor_guards[(22, 5)] = old
        new = Mock()
        with patch.object(self.module, '_CursorGuard', return_value=new):
            self.assertIs(self.module.protect_workspace_cursor(self.process), new)
        self.assertIs(self.module._cursor_guards[(22, 5)], new)

    def test_already_detached_session_does_not_retry_native_detach(self):
        guard = object.__new__(self.module._CursorGuard)
        guard.process, guard.session, guard.ready = self.process, Mock(is_detached=True), True
        with patch.object(self.module, 'BattleSessionDetach') as detach:
            guard._retire()
        detach.return_value.wait.assert_not_called()
        self.assertFalse(guard.ready)
