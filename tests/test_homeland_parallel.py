"""Two workbench recipes use independent server timers, without any GUI."""
import unittest
from unittest.mock import patch

from macroflow.execution.homeland import HomelandClient
from macroflow.services.homeland import HomelandService
from tests.test_homeland_crafting import Clock, Lobby


class ParallelWorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.client = HomelandClient(clock=self.clock, timeout=.02)
        self.lobby = Lobby(self.client, self.clock)
        self.saved = {}
        self.service = HomelandService(client=self.client, clock=self.clock,
            persist_state=lambda state: self.saved.update(state))
        self.addCleanup(self.service.close)

    def test_two_recipes_claim_and_restart_on_their_own_deadlines(self):
        self.service.start([9, 113])
        self.service.tick()
        self.assertEqual([row[:2] for row in self.lobby.mutations()], [
            ('makeHomelandFormula', [9]), ('makeHomelandFormula', [113])])
        self.clock.now += 60
        self.service.tick()
        self.assertEqual(self.lobby.mutations()[-2:][0][:2], ('onGameCoolDownCompleted', [117]))
        rows = self.service.snapshot()['workbench']
        self.assertEqual([row['next_action_in'] for row in rows], [60, 3540])
        self.assertEqual([row['cycles'] for row in rows], [1, 0])
        self.assertEqual(self.saved['recipe_ids'], [9, 113])

    def test_rejected_first_recipe_does_not_disable_other_recipe(self):
        send = self.lobby.send
        def reject_first(socket, packet, token):
            from macroflow.execution.adventure_protocol import FrameStream
            message = FrameStream().feed(bytes(packet))[0]
            if message['functionName'] == 'makeHomelandFormula' and list(message['parameters']) == [9]:
                self.lobby.receive('callbackMakeHomelandFormula', [5, 9])
                return len(packet)
            return send(socket, packet, token)
        self.lobby.wire.side_effect = reject_first
        self.service.start([9, 113])
        self.service.tick()
        self.assertTrue(self.service.running)
        rows = self.service.snapshot()['workbench']
        self.assertEqual([row['phase'] for row in rows], ['failed', 'making'])
        self.clock.now += 3600
        self.service.tick()
        self.assertEqual(self.service.snapshot()['workbench'][1]['cycles'], 1)

    def test_restart_restores_selected_pair_and_confirmed_claim_history(self):
        self.service.start([9, 113])
        self.service.tick()
        self.clock.now += 60
        with patch('macroflow.services.homeland.time.time', return_value=1800000000):
            self.service.tick()
        state = dict(self.saved)
        restored = HomelandService(client=self.client, clock=self.clock, resume_state=state)
        self.addCleanup(restored.close)
        with patch.object(restored, 'start_listening'):
            self.assertTrue(restored.resume())
        snapshot = restored.snapshot()
        self.assertEqual(snapshot['selected_recipe_ids'], [9, 113])
        self.assertEqual(snapshot['workbench'][0]['last_claimed_at'], 1800000000)
        self.assertEqual(snapshot['workbench'][0]['cycles'], 1)
        self.assertTrue(any(row['kind'] == 'claimed' and row['recipe_id'] == 9
                            for row in snapshot['history']))

    def test_ambiguous_first_make_never_starts_second_recipe(self):
        self.lobby.on_send = lambda name, values: setattr(self.lobby, 'reply', name != 'makeHomelandFormula')
        self.service.start([9, 113])
        self.service.tick()
        self.assertTrue(self.client.unknown)
        self.assertFalse(self.service.running)
        self.assertEqual(len(self.lobby.mutations()), 1)

    def test_selection_update_while_running_waits_for_existing_cooldowns(self):
        self.service.start([9])
        self.service.tick()
        self.service.start([9, 113])
        self.service.tick()
        self.assertEqual([row[:2] for row in self.lobby.mutations()], [
            ('makeHomelandFormula', [9]), ('makeHomelandFormula', [113])])

    def test_selection_change_during_confirmation_does_not_make_removed_recipe(self):
        def change_on_first_make(name, values):
            if name == 'makeHomelandFormula' and values == [9]:
                self.service.start([9, 112])
        self.lobby.on_send = change_on_first_make
        self.service.start([9, 113])
        self.service.tick()
        self.service.tick()
        self.assertEqual([row[:2] for row in self.lobby.mutations()], [
            ('makeHomelandFormula', [9]), ('makeHomelandFormula', [112])])

    def test_invalid_saved_recipe_does_not_block_application_start_or_consume(self):
        restored = HomelandService(client=self.client, clock=self.clock, selected_recipe_ids=[99999])
        self.addCleanup(restored.close)
        self.assertFalse(restored.resume())
        restored.tick()
        self.assertEqual(self.lobby.mutations(), [])

    def test_invalid_duplicate_or_more_than_two_recipes_never_consume(self):
        for ids in ([], [9, 9], [9, 112, 113], [True], [99999]):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                self.service.start(ids)
        self.assertEqual(self.lobby.mutations(), [])

    def test_edited_slot_claims_its_old_recipe_before_making_only_latest_choice(self):
        self.service.start([113, 9])
        self.service.tick()
        self.service.start([112, 9])
        self.service.start([114, 9])
        self.service.tick()
        self.assertEqual([row[:2] for row in self.lobby.mutations()], [
            ('makeHomelandFormula', [113]), ('makeHomelandFormula', [9])])

        self.clock.now += 60
        self.service.tick()
        self.assertEqual([row[:2] for row in self.lobby.mutations()[-2:]], [
            ('onGameCoolDownCompleted', [117]), ('makeHomelandFormula', [9])])
        self.clock.now += 3540
        self.service.tick()
        self.assertEqual([row[:2] for row in self.lobby.mutations()[-2:]], [
            ('makeHomelandFormula', [114]), ('makeHomelandFormula', [9])])
        mutations = [row[:2] for row in self.lobby.mutations()]
        self.assertIn(('onGameCoolDownCompleted', [113]), mutations)
        self.assertNotIn(('makeHomelandFormula', [112]), mutations)
        self.assertLess(mutations.index(('onGameCoolDownCompleted', [113])),
                        mutations.index(('makeHomelandFormula', [114])))

    def test_restart_preserves_old_workbench_when_first_slot_is_empty(self):
        self.service.start([None, 113])
        self.service.tick()
        self.service.set_recipes([None, 112])
        self.service.set_recipes([])
        self.service.set_recipes([None, 114])
        restored = HomelandService(client=self.client, clock=self.clock, resume_state=self.saved,
                                   selected_recipe_ids=[112, None])
        self.assertEqual(restored.snapshot()['selected_recipe_ids'], [None, 114])
        with patch.object(restored, 'start_listening'):
            self.assertTrue(restored.resume())
        restored.tick()
        self.assertEqual([row[:2] for row in self.lobby.mutations()], [('makeHomelandFormula', [113])])
        self.assertEqual(restored.snapshot()['workbench'][0]['slot'], 2)
        self.clock.now += 3600
        restored.tick()
        self.assertEqual([row[:2] for row in self.lobby.mutations()[-2:]], [
            ('onGameCoolDownCompleted', [113]), ('makeHomelandFormula', [114])])
        restored.close()

    def test_rejected_old_claim_does_not_allow_replacement(self):
        self.service.start(113)
        self.service.tick()
        self.service.start(112)
        self.lobby.code = 3
        self.clock.now += 3600
        self.service.tick()
        self.clock.now += 5
        self.service.tick()
        self.assertEqual([row[:2] for row in self.lobby.mutations()], [
            ('makeHomelandFormula', [113]), ('onGameCoolDownCompleted', [113])])

    def test_confirmed_old_claim_waits_until_making_state_clears_without_resending(self):
        self.service.start(113)
        self.service.tick()
        self.service.set_recipes([112])
        original_send = self.lobby.send

        def late_build_update(socket, packet, token):
            result = original_send(socket, packet, token)
            if self.lobby.requests[-1][0] == 'onGameCoolDownCompleted':
                self.lobby.making.append(113)
            return result

        self.lobby.wire.side_effect = late_build_update
        self.clock.now += 3600
        self.service.tick()
        queries = len(self.lobby.requests)
        self.service.tick()
        self.assertEqual(len(self.lobby.requests), queries)
        self.clock.now += 5
        self.service.tick()
        self.assertEqual([row[:2] for row in self.lobby.mutations()], [
            ('makeHomelandFormula', [113]), ('onGameCoolDownCompleted', [113])])
        self.assertEqual(self.service.snapshot()['cycles'], 1)
        self.lobby.making.clear()
        self.clock.now += 5
        self.service.tick()
        self.assertEqual(self.lobby.mutations()[-1][:2], ('makeHomelandFormula', [112]))

    def test_swap_does_not_adopt_other_slots_current_craft(self):
        self.service.start([9, 113])
        self.service.tick()
        self.service.set_recipes([113, 9])
        self.clock.now += 60
        self.service.tick()
        self.assertEqual([row[:2] for row in self.lobby.mutations()], [
            ('makeHomelandFormula', [9]), ('makeHomelandFormula', [113]),
            ('onGameCoolDownCompleted', [117])])
        self.clock.now += 3540
        self.service.tick()
        self.assertEqual([row[:2] for row in self.lobby.mutations()[-3:]], [
            ('onGameCoolDownCompleted', [113]), ('makeHomelandFormula', [113]),
            ('makeHomelandFormula', [9])])


if __name__ == '__main__':
    unittest.main()
