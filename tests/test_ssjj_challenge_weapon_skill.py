from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from tools import ssjj_challenge_battle as challenge
from tests.test_industrial1_modules import industrial_driver


class _SnapshotChanged(RuntimeError):
    pass


def aim_session():
    """Retain actual room/cursor input guards; fake only memory/frame/focus reads."""
    session = industrial_driver().session
    session.playback_player = None
    del session.process_input
    session.control = 7
    read = session.reader.read
    def read_cursor(slot, size):
        if slot == (7, 'CursorState'):
            assert size == 4
            session.reader.events.append('cursor')
            return b'\x00' * 4
        return read(slot, size)
    session.reader.read = read_cursor
    session.pve = SimpleNamespace(SnapshotChanged=_SnapshotChanged)
    session.has_focus = Mock(return_value=True)
    session.aim_frame = Mock()
    return session


class ChallengeWeaponSkillTests(TestCase):
    def test_configured_e_skill_repeats_while_an_enemy_is_present(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                now = 0.0
                key_events = []
                mouse_events = []
                enemy = SimpleNamespace(boss=False, identity=1, feet=(20, 0, 0))
                battle = challenge.ChallengeBattle()
                session = battle._session = aim_session()

                def read(target_point, *, include_actor_position):
                    self.assertEqual(target_point, 'feet')
                    self.assertIs(include_actor_position, True)
                    tick = session.aim_frame.call_count
                    return tick, (0, 0, 0), (0, 0), (-.1, -.1), [enemy] if now >= .10 else [], (0, 0, 0)

                def advance(seconds):
                    nonlocal now
                    now += seconds

                session.aim_frame.side_effect = read
                with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
                      patch.object(challenge, 'sleep', side_effect=advance),
                      patch.object(challenge, 'desktop_key_down', return_value=False),
                      patch.object(challenge, 'send_button', side_effect=lambda *args: mouse_events.append(args)),
                      patch.object(challenge, 'send_key',
                                   side_effect=lambda vk, down: key_events.append((now, vk, down)))):
                    battle.aim(seconds=1.12, use_weapon_skill=enabled)

                self.assertIn('active', session.reader.events)
                self.assertIn('cursor', session.reader.events)
                self.assertEqual(mouse_events, [('left', True), ('left', False)])
                if enabled:
                    self.assertEqual([(vk, down) for _, vk, down in key_events],
                                     [(69, True), (69, False)] * 2)
                    first_down, first_up, second_down, second_up = [event[0] for event in key_events]
                    self.assertGreaterEqual(first_down, .10)
                    self.assertLess(first_down, .10 + challenge.POLL)
                    self.assertGreaterEqual(first_up - first_down, .05)
                    self.assertGreaterEqual(second_down - first_down, 1)
                    self.assertGreater(second_up, second_down)
                else:
                    self.assertEqual(key_events, [])

    def test_e_key_is_released_if_next_battle_sample_stops(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = aim_session()
        enemy = SimpleNamespace(boss=False, identity=1, feet=(20, 0, 0))
        session.aim_frame.side_effect = [
            (1, (0, 0, 0), (0, 0), (-.1, -.1), [enemy], (0, 0, 0)),
            challenge.ChallengeBattleSettled('对局已结束'),
        ]
        key_events = []
        with (patch.object(challenge, 'sleep'),
              patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'send_button'),
              patch.object(challenge, 'send_key', side_effect=lambda *args: key_events.append(args)),
              self.assertRaisesRegex(challenge.ChallengeBattleSettled, '对局已结束')):
            battle.aim(seconds=1, use_weapon_skill=True)
        self.assertIn('active', session.reader.events)
        self.assertIn('cursor', session.reader.events)
        self.assertEqual(session.aim_frame.call_args_list, [call('feet', include_actor_position=True)] * 2)
        self.assertEqual(key_events, [(69, True), (69, False)])

    def test_changed_room_is_rejected_before_sampling_or_sending_weapon_inputs(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = aim_session()
        session.reader.pointers['room'] = 99
        session.aim_frame.side_effect = AssertionError('changed room reached frame sampling')
        with (patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'send_button') as mouse,
              patch.object(challenge, 'send_key') as key,
              self.assertRaisesRegex(challenge.ChallengeStopped, '当前挑战参战状态已结束或发生变化')):
            battle.aim(seconds=1, use_weapon_skill=True)
        session.aim_frame.assert_not_called()
        mouse.assert_not_called()
        key.assert_not_called()
        self.assertIsNone(session.deadline)
