"""Real native dispatch sequence with mocked OS boundaries and changing ownership."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_entry import (BackgroundClickTimeout, BackgroundClickReceipt,
                                                BackgroundClickUnconfirmed, AdventureModeEntry)
from macroflow.execution.background_game_guards import GuardFrame, background_game_guard_scope
from macroflow.execution.player.control import PlaybackStopped


class BackgroundGuardOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.surface = SimpleNamespace(hwnd=11, window_rect=(0, 0, 1024, 650),
            client_size=(1024, 650), process_path='game.exe', class_name='ApolloRuntimeContentWindow')
        self.lobby = Mock(pid=7, **{'is_running.return_value': True})
        self.recovery = SimpleNamespace(lobby=self.lobby, desktop=None)
        self.identity = (11, 7, 'game.exe')
        self.frame = GuardFrame(None, (0, 0), self.surface, self.identity, self.lobby)
        self.cancelled = False
        self.wait = lambda _: False
        self.send = lambda *_: None
        self.token = SimpleNamespace(is_set=lambda: self.cancelled, wait=lambda seconds: self.wait(seconds))
        self.info = self.enterContext(patch('macroflow.input.wininput.get_window_info', return_value=self.surface))
        self.identity_query = self.enterContext(patch('macroflow.input.game_window_focus.window_identity', side_effect=lambda _: self.identity))
        self.enterContext(patch('win32gui.ScreenToClient', side_effect=lambda _, point: point))
        self.native = self.enterContext(patch('win32gui.SendMessageTimeout', side_effect=lambda *args: self.send(*args)))
        self.post = self.enterContext(patch('win32gui.PostMessage'))
        self.source = self.enterContext(background_game_guard_scope())
        self.source.bind(self.recovery, self.token)

    def messages(self):
        return [call.args[1] for call in self.native.call_args_list]

    def test_rebind_during_interval_never_sends_a_second_press(self):
        def wait(seconds):
            if seconds == 1:
                self.recovery.lobby = Mock(pid=8)
            return False
        self.wait = wait
        receipt = self.source.click(self.frame, 5, 5, 'left', 2, interval_ms=1000)
        self.assertIsInstance(receipt, BackgroundClickReceipt)
        self.assertTrue(receipt.press_attempted)
        self.assertEqual(self.messages(), [0x200, 0x201, 0x202])

    def test_rebind_during_move_never_sends_a_press(self):
        def send(_hwnd, message, *_):
            if message == 0x200:
                self.recovery.lobby = Mock(pid=8)
        self.send = send
        self.assertFalse(self.source.click(self.frame, 5, 5, 'left', 1))
        self.assertEqual(self.messages(), [0x200])

    def test_reused_hwnd_during_hold_never_receives_release(self):
        def wait(_seconds):
            self.identity = (11, 8, 'game.exe')
            return False
        self.wait = wait
        self.assertIsInstance(self.source.click(self.frame, 5, 5, 'left', 1), BackgroundClickReceipt)
        self.assertEqual(self.messages(), [0x200, 0x201])
        self.post.assert_not_called()

    def test_cancel_during_hold_releases_the_unchanged_original_window(self):
        def wait(_seconds):
            self.cancelled = True
            return True
        self.wait = wait
        with self.assertRaises(PlaybackStopped):
            self.source.click(self.frame, 5, 5, 'left', 1)
        self.assertEqual(self.messages(), [0x200, 0x201, 0x202])

    def test_source_rebind_after_press_still_releases_original_surviving_window(self):
        def send(_hwnd, message, *_):
            if message == 0x201:
                self.recovery.lobby = Mock(pid=8)
        self.send = send
        self.source.click(self.frame, 5, 5, 'left', 1)
        self.assertEqual(self.messages(), [0x200, 0x201, 0x202])

    def test_release_timeout_never_queues_a_release_to_replacement_identity(self):
        import pywintypes
        def send(_hwnd, message, *_):
            if message == 0x202:
                self.identity = (11, 8, 'game.exe')
                raise pywintypes.error(1460, 'SendMessageTimeout', 'timeout')
        self.send = send
        receipt = self.source.click(self.frame, 5, 5, 'left', 1)
        self.assertIsInstance(receipt, BackgroundClickReceipt)
        self.assertIn('up', receipt.detail)
        self.post.assert_not_called()

    def test_rebind_during_post_move_owner_query_cannot_authorize_a_press(self):
        moved = [False]
        self.send = lambda _hwnd, message, *_: moved.__setitem__(0, message == 0x200)
        def info(_hwnd):
            if moved[0]:
                self.recovery.lobby = Mock(pid=8)
            return self.surface
        self.info.side_effect = info
        self.assertFalse(self.source.click(self.frame, 5, 5, 'left', 1))
        self.assertEqual(self.messages(), [0x200])

    def test_release_checks_identity_after_the_last_process_liveness_query(self):
        holding = [False]
        self.wait = lambda _: holding.__setitem__(0, True) or False
        def alive():
            if holding[0]:
                self.identity = (11, 8, 'game.exe')
            return True
        self.lobby.is_running.side_effect = alive
        self.assertIsInstance(self.source.click(self.frame, 5, 5, 'left', 1), BackgroundClickReceipt)
        self.assertEqual(self.messages(), [0x200, 0x201])

    def test_rebind_during_last_identity_query_is_checked_before_press(self):
        def identity(_hwnd):
            if self.messages() == [0x200]:
                self.recovery.lobby = Mock(pid=8)
            return self.identity
        self.identity_query.side_effect = identity
        self.assertFalse(self.source.click(self.frame, 5, 5, 'left', 1))
        self.assertEqual(self.messages(), [0x200])

    def test_identity_change_during_coordinate_conversion_never_retargets_a_new_pid(self):
        def convert(_hwnd, point):
            self.identity = (11, 8, 'game.exe')
            return point
        with patch('win32gui.ScreenToClient', side_effect=convert):
            self.assertFalse(self.source.click(self.frame, 5, 5, 'left', 1))
        self.assertEqual(self.messages(), [])

    def test_cancellation_during_each_validation_boundary_cannot_create_a_press_or_cleanup_up(self):
        original_source = self.source._source_current
        boundaries = ('geometry', 'geometry-missing', 'geometry-error', 'identity',
                      'source', 'source-false', 'source-error', 'liveness', 'liveness-false',
                      'liveness-error', 'conversion', 'initial-missing', 'initial-error')
        for boundary in boundaries:
            with self.subTest(boundary=boundary):
                self.cancelled = False
                self.native.reset_mock()
                self.recovery.lobby = self.lobby
                self.identity = self.frame.identity
                self.lobby.is_running.side_effect = None
                self.lobby.is_running.return_value = True
                self.info.side_effect = None
                self.info.return_value = self.surface
                self.identity_query.side_effect = lambda _: self.identity
                self.wait = lambda _: False
                self.send = lambda *_: None
                def triggered():
                    return self.messages() == [0x200]
                def info(_hwnd):
                    if (boundary.startswith('geometry') and triggered()) or boundary.startswith('initial'):
                        self.cancelled = True
                        if boundary.endswith('missing'):
                            return None
                        if boundary.endswith('error'):
                            raise OSError('mock owner query interrupted')
                    return self.surface
                def identity(_hwnd):
                    if boundary == 'identity' and triggered():
                        self.cancelled = True
                    return self.identity
                def source(frame):
                    if boundary.startswith('source') and triggered():
                        self.cancelled = True
                        if boundary.endswith('error'):
                            raise RuntimeError('mock source interrupted')
                        if boundary.endswith('false'):
                            return False
                    return original_source(frame)
                def alive():
                    if boundary.startswith('liveness') and triggered():
                        self.cancelled = True
                        if boundary.endswith('error'):
                            raise OSError('mock process query interrupted')
                        return not boundary.endswith('false')
                    return True
                def convert(_hwnd, point):
                    if boundary == 'conversion':
                        self.cancelled = True
                    return point
                self.info.side_effect = info
                self.identity_query.side_effect = identity
                self.lobby.is_running.side_effect = alive
                with patch.object(self.source, '_source_current', side_effect=source), \
                        patch('win32gui.ScreenToClient', side_effect=convert):
                    with self.assertRaises(PlaybackStopped):
                        self.source.click(self.frame, 5, 5, 'left', 1)
                self.assertNotIn(0x201, self.messages())
                self.assertNotIn(0x202, self.messages())

    def test_hold_duration_count_and_interval_reach_native_dispatch(self):
        waits = []
        self.wait = lambda seconds: waits.append(seconds) or False
        self.assertTrue(self.source.click(self.frame, 5, 5, 'left', 2, hold_ms=500, interval_ms=200))
        self.assertEqual(waits, [.5, .2, .5])

    def test_module_default_hold_and_other_native_default_remain_distinct(self):
        waits = []
        self.wait = lambda seconds: waits.append(seconds) or False
        self.assertTrue(self.source.click(self.frame, 5, 5, 'left', 1))
        self.assertEqual(waits, [.03])
        waits.clear()
        self.assertTrue(self.source.entry.click_surface(self.surface, (5, 5), self.token))
        self.assertEqual(waits, [.05])

    def test_completed_native_dispatch_is_not_downgraded_after_window_movement(self):
        def send(_hwnd, message, *_):
            if message == 0x202:
                self.surface = SimpleNamespace(**(vars(self.surface) | {'window_rect': (20, 0, 1024, 650)}))
        self.send = send
        self.info.side_effect = lambda _: self.surface
        self.assertIs(self.source.entry.click_surface(self.surface, (5, 5), self.token), True)
        self.assertEqual(self.messages(), [0x200, 0x201, 0x202])

    def test_native_possible_press_cannot_return_the_definitely_unsent_result(self):
        self.wait = lambda _: setattr(self, 'identity', (11, 8, 'game.exe')) or False
        with self.assertRaises(BackgroundClickUnconfirmed) as error:
            self.source.entry.click_surface(self.surface, (5, 5), self.token)
        self.assertTrue(error.exception.press_attempted)
        self.assertEqual(self.messages(), [0x200, 0x201])

    def test_post_press_non_timeout_os_error_retains_attempt_information(self):
        import pywintypes
        def send(_hwnd, message, *_):
            if message == 0x201:
                raise pywintypes.error(5, 'SendMessageTimeout', 'mock denied after dispatch attempt')
        self.send = send
        with self.assertRaises(BackgroundClickUnconfirmed) as error:
            self.source.entry.click_surface(self.surface, (5, 5), self.token)
        self.assertTrue(error.exception.press_attempted)
        self.assertEqual(error.exception.phase, 'down')
        self.assertEqual(self.messages(), [0x200, 0x201, 0x202])

    def test_adventure_mode_never_retries_an_uncertain_press(self):
        entry = self.source.entry
        entry._match = Mock(side_effect=lambda name, _: {'center_x': 5, 'center_y': 5}
                            if name == '板块_冒险模式' else None)
        mode = AdventureModeEntry(entry)
        self.wait = lambda _: setattr(self, 'identity', (11, 8, 'game.exe')) or False
        click = lambda *_: entry.click_surface(self.surface, (5, 5), self.token)
        for _ in range(2):
            self.assertFalse(mode.observe('frame', self.token, allowed=lambda: True, click=click, progress=Mock()))
        self.assertIs(mode.click_sent, True)
        self.assertEqual(self.messages().count(0x201), 1)

    def test_cancel_during_long_hold_or_release_validation_still_releases_original_target(self):
        for phase in ('hold', 'release-query', 'down-dispatch'):
            with self.subTest(phase=phase):
                self.native.reset_mock()
                self.cancelled = False
                self.lobby.is_running.side_effect = None
                waits = []
                def wait(seconds):
                    waits.append(seconds)
                    if phase == 'hold':
                        self.cancelled = True
                    return self.cancelled
                def alive():
                    if phase == 'release-query' and self.messages() == [0x200, 0x201]:
                        self.cancelled = True
                    return True
                def send(_hwnd, message, *_):
                    if phase == 'down-dispatch' and message == 0x201:
                        self.cancelled = True
                self.wait, self.send = wait, send
                self.lobby.is_running.side_effect = alive
                with self.assertRaises(PlaybackStopped):
                    self.source.click(self.frame, 5, 5, 'left', 1, hold_ms=500)
                self.assertEqual(self.messages(), [0x200, 0x201, 0x202])
                self.assertEqual(waits, [.5])

    def test_uncertain_base_entry_toggle_is_latched_but_safely_unsent_can_retry(self):
        entry = self.source.entry
        entry._capture = Mock(return_value=(None, (0, 0), 11, self.surface.window_rect))
        entry._match = Mock(side_effect=lambda name, _: {'center_x': 5, 'center_y': 5}
                            if name == '板块_冒险模式' else None)
        entry._click = Mock(side_effect=BackgroundClickUnconfirmed('press attempted'))
        self.assertFalse(entry.step(self.recovery, self.token, 0))
        self.assertFalse(entry.step(self.recovery, self.token, 2))
        entry._click.assert_called_once()
        entry.adventure_click_sent = False
        entry._click = Mock(side_effect=[False, True])
        self.assertFalse(entry.step(self.recovery, self.token, 4))
        self.assertFalse(entry.step(self.recovery, self.token, 6))
        self.assertFalse(entry.step(self.recovery, self.token, 8))
        self.assertEqual(entry._click.call_count, 2)
        self.assertFalse(entry.ready)

    def test_finite_adventure_confirms_instead_of_repeating_a_release_lost_press(self):
        from macroflow.execution import background_game_actions as actions
        from macroflow.execution.adventure_entry import AdventureEntry
        now = [0.]
        def send(_hwnd, message, *_):
            if message == 0x201:
                self.identity = (11, 8, 'game.exe')
        self.send = send
        def wait(seconds):
            now[0] += seconds
            return now[0] < 3.1
        progress = Mock()
        with patch.object(actions, 'AdventureRecovery', return_value=Mock(platform_supported=True, desktop=None)), \
                patch.object(actions, 'game_processes', return_value=[SimpleNamespace(pid=7)]), \
                patch.object(AdventureEntry, 'find_surface', return_value=self.surface), \
                patch.object(AdventureEntry, '_capture', return_value=None), \
                patch.object(AdventureEntry, '_match', return_value=None), \
                patch('time.monotonic', side_effect=lambda: now[0]), \
                patch('time.sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)):
            actions.run_background_game_action('lobby_adventure_open', stopped=lambda: False,
                wait=wait, progress=progress, wait_timeout_seconds=60, block_until_success=True)
        self.assertEqual(self.messages(), [0x200, 0x201])
        self.assertTrue(any('结果未确认' in call.args[0] for call in progress.call_args_list))
