"""Fresh, room-bound challenge messages drive gates and wave progress."""
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_challenge_progress as progress


class ChallengeMessageTests(TestCase):
    def reader(self, *, kind=47, wave=None, message=300):
        reader = Mock()
        reader.components.return_value = [200]
        reader.classof.side_effect = lambda component: component
        reader.classname.return_value = 'PveMessageComponent'
        reader.field.return_value = 208
        reader.ptr.return_value = message
        reader.nullable.side_effect = lambda obj, name, fmt, required: {'_type': kind, '_wave': wave}[name]
        check = Mock()
        reader._read_rift_context.side_effect = lambda name, sample: (83, sample([100], check))
        return reader, check

    def test_reads_stable_nullable_message_without_using_hud_text(self):
        reader, check = self.reader(wave=3)
        map_id, message = progress.read_challenge_message(reader)
        self.assertEqual(map_id, 83)
        self.assertEqual(message, progress.ChallengeMessage(200, 300, 47, 3))
        self.assertEqual(reader._read_rift_context.call_args.args[0], 'message')
        check.assert_called_once_with((100,))
        self.assertEqual(reader.nullable.call_count, 4)

    def test_missing_component_or_unpublished_message_has_no_event(self):
        for state in ('component', 'pointer', 'type'):
            reader, check = self.reader()
            if state == 'component':
                reader.components.return_value = []
            elif state == 'pointer':
                reader.ptr.return_value = 0
            else:
                reader.nullable.side_effect = lambda *args, **kw: None
            with self.subTest(state=state):
                self.assertEqual(progress.read_challenge_message(reader), (83, None))
                check.assert_called_once()

    def test_replaced_message_and_torn_value_stop_the_read(self):
        for replacement in ('pointer', 'value'):
            reader, _check = self.reader()
            if replacement == 'pointer':
                reader.ptr.side_effect = [300, 301]
            else:
                reader.nullable.side_effect = [47, 1, 48, 1]
            with self.subTest(replacement=replacement):
                with self.assertRaisesRegex(RuntimeError, '变化'):
                    progress.read_challenge_message(reader)


class ChallengeProgressTests(TestCase):
    room = (1, 2, 3)

    def collector(self):
        return progress.ChallengeProgress(Mock(), 83, self.room)

    def sample(self, collector, *messages):
        with patch.object(progress, 'read_challenge_message', side_effect=[(83, message) for message in messages]):
            return [collector.sample(self.room) for _ in messages]

    def message(self, pointer, kind, wave=None):
        return progress.ChallengeMessage(200, pointer, kind, wave)

    def test_first_snapshot_preserves_wave_but_never_credits_old_gate_or_boss(self):
        for kind in (47, 48, 31):
            collector = self.collector()
            with self.subTest(kind=kind):
                state = self.sample(collector, self.message(300, kind, 4))[0]
                self.assertEqual(state.wave, 4)
                self.assertEqual(state.sequence, 0)
                self.assertEqual(state.door_state, 'unknown')
                self.assertFalse(state.boss_ready)
                self.assertIsNone(state.event)

    def test_no_message_then_fresh_active_and_break_completes_gate(self):
        collector = self.collector()
        self.sample(collector, None)
        with patch.object(progress, 'read_challenge_message', return_value=(83, None)):
            barrier = collector.begin_door()
        active, broken = self.sample(collector, self.message(300, 47), self.message(301, 48))
        self.assertGreater(active.sequence, barrier)
        self.assertEqual(active.door_state, 'active')
        self.assertEqual(active.event, 'door_active')
        self.assertGreater(broken.sequence, active.sequence)
        self.assertEqual(broken.door_state, 'broken')
        self.assertEqual(broken.event, 'door_break')

    def test_begin_door_baselines_latest_active_and_rejects_unpaired_break(self):
        collector = self.collector()
        self.sample(collector, None)
        with patch.object(progress, 'read_challenge_message', return_value=(83, self.message(300, 47))):
            barrier = collector.begin_door()
        state = self.sample(collector, self.message(301, 48))[0]
        self.assertGreater(state.sequence, barrier)
        self.assertEqual(state.door_state, 'unknown')

    def test_duplicate_message_and_missing_snapshot_do_not_repeat_event(self):
        collector = self.collector()
        self.sample(collector, None)
        with patch.object(progress, 'read_challenge_message', return_value=(83, None)):
            collector.begin_door()
        message = self.message(300, 47, 2)
        states = self.sample(collector, message, message, None, message)
        self.assertEqual([state.sequence for state in states], [1, 1, 1, 1])
        self.assertEqual([state.event for state in states], ['door_active', None, None, None])

    def test_inactive_gate_revokes_active_and_break_needs_new_activation(self):
        collector = self.collector()
        self.sample(collector, None)
        with patch.object(progress, 'read_challenge_message', return_value=(83, None)):
            collector.begin_door()
        states = self.sample(collector, self.message(300, 47), self.message(301, 46), self.message(302, 48))
        self.assertEqual([state.door_state for state in states], ['active', 'inactive', 'inactive'])

    def test_new_gate_discards_the_previous_break(self):
        collector = self.collector()
        self.sample(collector, None)
        with patch.object(progress, 'read_challenge_message', return_value=(83, None)):
            collector.begin_door()
        last = self.message(301, 48)
        self.sample(collector, self.message(300, 47), last)
        with patch.object(progress, 'read_challenge_message', return_value=(83, last)):
            barrier = collector.begin_door()
        state = self.sample(collector, last)[0]
        self.assertEqual(state.sequence, barrier)
        self.assertEqual(state.door_state, 'unknown')

    def test_wave_advances_monotonically_and_unpublished_values_do_not_reset_it(self):
        collector = self.collector()
        states = self.sample(collector, self.message(300, 5, 2), self.message(301, 5, 3),
                             self.message(302, 2), self.message(303, 5, 1), self.message(304, 5, 0))
        self.assertEqual([state.wave for state in states], [2, 3, 3, 3, 3])

    def test_fresh_wave_credit_survives_a_second_observer_poll(self):
        collector = self.collector()
        old, fresh, repeated = self.sample(collector, self.message(300, 5, 2),
                                           self.message(301, 5, 3), self.message(301, 5, 3))
        self.assertEqual(old.wave_sequence, 0)
        self.assertEqual(fresh.wave_sequence, fresh.sequence)
        self.assertGreater(fresh.wave_sequence, old.wave_sequence)
        self.assertEqual(repeated.wave_sequence, fresh.wave_sequence)
        self.assertIsNone(repeated.event)

    def test_only_fresh_wave_or_boss_messages_credit_wave_start(self):
        collector = self.collector()
        states = self.sample(collector, None, self.message(300, 2, 3), self.message(301, 5),
                             self.message(302, 5, 2), self.message(303, 31, 4))
        self.assertEqual([state.wave_sequence for state in states[:4]], [0, 0, 0, 0])
        self.assertEqual(states[-1].wave_sequence, states[-1].sequence)

    def test_repeated_wave_with_a_new_message_identity_keeps_fresh_credit(self):
        collector = self.collector()
        states = self.sample(collector, None, self.message(300, 5, 3), self.message(301, 5, 3))
        self.assertGreater(states[-1].wave_sequence, states[-2].wave_sequence)

    def test_fresh_boss_arrival_is_latched_in_the_current_room(self):
        collector = self.collector()
        self.sample(collector, None)
        arrival, later = self.sample(collector, self.message(300, 31, 4), self.message(301, 2))
        self.assertTrue(arrival.boss_ready)
        self.assertEqual(arrival.event, 'boss')
        self.assertTrue(later.boss_ready)
        self.assertEqual(later.wave, 4)

    def test_room_or_map_change_permanently_invalidates_cached_progress(self):
        for changed in ('room', 'map'):
            collector = self.collector()
            self.sample(collector, self.message(300, 5, 3))
            with patch.object(progress, 'read_challenge_message', return_value=(62 if changed == 'map' else 83, None)):
                with self.subTest(changed=changed):
                    with self.assertRaisesRegex(RuntimeError, '对局|地图'):
                        collector.sample((1, 2, 4) if changed == 'room' else self.room)
                    with self.assertRaisesRegex(RuntimeError, '失效'):
                        collector.sample(self.room)
