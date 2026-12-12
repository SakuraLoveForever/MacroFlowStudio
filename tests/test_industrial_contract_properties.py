"""Generated native receipt and checkpoint contracts, with no game or desktop IO."""
import inspect
import textwrap
from unittest import TestCase
from unittest.mock import patch

from hypothesis import example, given, settings, strategies as st

from macroflow.execution.player import PlaybackStopped
from macroflow.execution.zeustool_native_runner import NativeBattleDriver
from tests.test_industrial1_modules import industrial_driver
from tools import ssjj_challenge_battle as battle


class ReceiptChannel:
    """Collector boundary with explicit request ownership and terminal receipts."""

    def __init__(self):
        self.keys = []
        self.state = 'queued'

    def queue_key(self, key):
        self.keys.append(key)
        return len(self.keys)

    def queued_key_status(self, receipt):
        assert receipt == len(self.keys), 'only the owned request may be polled'
        return self.state


STATES = ('queued', 'in-flight', 'cancelled', 'expired', 'applied')
TRACES = st.lists(st.tuples(st.sampled_from(STATES), st.integers(0, 300)), min_size=1, max_size=45)


class IndustrialContractProperties(TestCase):
    def check_receipt_trace(self, trace, interval=50, cooldown=2):
        driver = industrial_driver()
        channel = driver.channel = ReceiptChannel()
        driver.configure_boost('2v', interval, cooldown)
        now = 0
        driver.tick_boost(now)
        expected = [50]
        index, phase, ready, cycles = 0, 'pending', 0, 0
        keys = [50, 86, 49]
        for state, elapsed in trace:
            now += elapsed / 1000
            channel.state = state
            if phase == 'pending':
                if state in ('cancelled', 'expired'):
                    expected.append(keys[index])
                elif state == 'applied':
                    if index == len(keys) - 1:
                        phase, ready, cycles = 'cooldown', now + cooldown, cycles + 1
                    else:
                        phase, ready = 'waiting', now + interval / 1000
            elif now >= ready:
                index = 0 if phase == 'cooldown' else index + 1
                expected.append(keys[index])
                phase = 'pending'
            driver.tick_boost(now)
            self.assertEqual(channel.keys, expected, (trace, now, state, phase))
            self.assertEqual(driver.boost_cycles, cycles)
            self.assertEqual(driver.combat.actions_blocked, phase != 'cooldown')
            self.assertEqual(driver.boost_pending,
                             len(expected) if phase == 'pending' else None)
            if phase == 'cooldown':
                self.assertEqual(driver.boost._ready_at[0], ready)
        return driver

    @settings(max_examples=100, derandomize=True, deadline=None)
    @example(interval=50, cooldown=2, trace=[('queued', 0), ('in-flight', 100), ('cancelled', 0),
                    ('expired', 0), ('applied', 0), ('queued', 50),
                    ('applied', 0), ('queued', 50), ('in-flight', 300),
                    ('applied', 0), ('queued', 300)])
    @given(trace=TRACES, interval=st.integers(1, 300), cooldown=st.integers(0, 5))
    def test_receipt_traces_follow_consumption_and_full_cooldown(self, trace, interval, cooldown):
        self.check_receipt_trace(trace, interval, cooldown)

    @settings(max_examples=30, derandomize=True, deadline=None)
    @given(cancel_phase=st.sampled_from(('before', 'heartbeat')),
           paused=st.booleans(), prior_checks=st.integers(0, 6))
    def test_real_checkpoint_stops_before_memory_reads(self, cancel_phase, paused, prior_checks):
        driver = industrial_driver()
        reader, player = driver.session.reader, driver.player
        with patch('tools.ssjj_mojin_attack.desktop_key_down', return_value=False):
            for _ in range(prior_checks):
                driver.checkpoint(driver.runtime)
            self.assertEqual(reader.events, ['active', 'message', 'active'] * prior_checks)
            reader.events.clear()
            if paused:
                player.pause()
            if cancel_phase == 'before':
                player.stop_event.set()
            else:
                player.on_heartbeat = player.stop_event.set
            with self.assertRaises(PlaybackStopped):
                driver.checkpoint(driver.runtime)
        self.assertTrue(player.stop_event.is_set())
        self.assertEqual(reader.events, [])
        self.assertEqual(driver.channel.release.call_count, 2 if paused else 0)

    @settings(max_examples=20, derandomize=True, deadline=None)
    @given(pointer=st.sampled_from(('shared', 'room', 'data')), replacement=st.integers(20, 1000))
    def test_room_identity_is_rechecked_after_real_progress_read(self, pointer, replacement):
        driver = industrial_driver()
        reader = driver.session.reader
        reader.after_message = lambda: reader.pointers.__setitem__(pointer, replacement)
        with patch('tools.ssjj_mojin_attack.desktop_key_down', return_value=False):
            with self.assertRaises(battle.ChallengeStopped):
                driver.checkpoint(driver.runtime)
        self.assertEqual(reader.events, ['active', 'message'])
        self.assertEqual(driver.runtime._io_revision, 0)

    def test_trace_oracle_catches_pre_61a6ba44_receipt_state_mutant(self):
        # Reproduce the two receipt branches verified with git show 61a6ba44^.
        # Keep the test independent of git availability and caller environment.
        source = textwrap.dedent(inspect.getsource(NativeBattleDriver.tick_boost))
        waiting = "if state in ('queued', 'in-flight'):"
        retry = "if state in ('cancelled', 'expired'):"
        self.assertIn(waiting, source)
        self.assertIn(retry, source)
        source = source.replace(waiting, "if state == 'queued':")
        source = source.replace(retry, "if state == 'cancelled':")
        namespace = {'__name__': NativeBattleDriver.__module__, '__package__': 'macroflow.execution'}
        exec(compile(source, '<historical-receipt-state-mutant>', 'exec'), namespace)
        with patch.object(NativeBattleDriver, 'tick_boost', namespace['tick_boost']):
            for state in ('in-flight', 'expired'):
                with self.subTest(state=state), self.assertRaisesRegex(RuntimeError, state):
                    self.check_receipt_trace([(state, 100)])

    def test_trace_oracle_catches_premature_applied_mutant(self):
        source = textwrap.dedent(inspect.getsource(NativeBattleDriver.tick_boost))
        old = "if state in ('queued', 'in-flight'):"
        self.assertIn(old, source)
        source = source.replace(old, "if False:").replace("if state != 'applied':", "if False:")
        namespace = {'__name__': NativeBattleDriver.__module__, '__package__': 'macroflow.execution'}
        exec(compile(source, '<premature-applied-mutant>', 'exec'), namespace)
        with patch.object(NativeBattleDriver, 'tick_boost', namespace['tick_boost']):
            with self.assertRaises(AssertionError):
                self.check_receipt_trace([('queued', 100)])
