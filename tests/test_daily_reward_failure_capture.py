"""Exercise actual lobby reward callers with in-memory replies."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from macroflow import cli
from macroflow.core import storage
from macroflow.execution.lobby_rewards import LobbyRewards, RewardQueryError, RewardRefused
from tests.test_daily_lobby_rewards import (
    CLOCK, ELIGIBILITY, ESSENCE_ID, ESSENCE_WRITE, MAIL_READ, SIGN_READ,
    ReplyBridge, essence_catalog, mail, sign_info,
)


class DailyRewardFailureCaptureTests(unittest.TestCase):
    def setUp(self):
        root = Path('.tmp/daily-reward-failures/tests')
        root.mkdir(parents=True, exist_ok=True)
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(dir=root))).resolve()
        self.enterContext(patch.object(storage, 'BASE_DIR', self.base))
        self.owner = LobbyRewards()
        self.directory = self.base / 'logs' / 'daily-reward-failures'

    def bridge(self, *replies):
        self.owner.bridge = ReplyBridge(self.owner, replies)
        return self.owner.bridge

    def document(self):
        paths = list(self.directory.glob('*.json'))
        self.assertEqual(len(paths), 1)
        path = paths[0]
        content = path.read_text(encoding='utf-8')
        self.assertNotIn('PRIVATE-', content)
        data = json.loads(content)
        self.assertEqual(path.stem, data['run_id'])
        self.assertTrue(any(data['run_id'] in note for note in self.owner.messages))
        return path, data

    def replay(self, path, reward):
        output, trace = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(trace):
            status = cli.main(['workflow', 'replay-daily-reward', reward, str(path)])
        self.assertEqual((status, output.getvalue()), (1, ''))
        return [json.loads(line) for line in trace.getvalue().splitlines()][-1]

    def assert_location(self, error, step):
        self.assertEqual(error['step'], step)
        self.assertTrue(error['error_type'])
        self.assertTrue(error['function'])
        self.assertGreater(error['line'], 0)
        self.assertTrue(Path(error['file']).is_file())

    def test_success_and_no_attempt_do_not_create_recordings(self):
        with self.assertRaises(RewardQueryError):
            self.owner.claim_daily_sign_in(timeout=.02)
        self.bridge(CLOCK, sign_info(), ('callbackNewSignIn', [1, [], []]))
        self.assertTrue(self.owner.claim_daily_sign_in(timeout=.02)['done'])
        self.owner.unknown = True
        with self.assertRaises(RewardRefused):
            self.owner.claim_daily_sign_in(timeout=.02)
        self.assertFalse(self.directory.exists())

    def test_malformed_sign_reply_matches_live_failure(self):
        self.bridge(CLOCK, (SIGN_READ, [1, {'signInInfo': 'PRIVATE-BITS', 'reSignInInfo': 0,
                                          'player': 'PRIVATE-NAME'}]))
        with self.assertRaisesRegex(RewardQueryError, '每日签到日期位图无效'):
            self.owner.claim_daily_sign_in(timeout=.02)
        path, data = self.document()
        self.assertTrue(data['replayable'])
        self.assertEqual(data['reward'], 'sign-in')
        self.assertNotIn('error', data['failure'])
        self.assert_location(data['failure'], 'sign_status')
        self.assert_location(self.replay(path, 'sign-in'), 'sign_status')
        self.assertFalse(self.owner.unknown)

    def test_mail_refusal_replays_with_anonymous_mail_ids(self):
        row = mail(443220099) | {'subject': 'PRIVATE-SUBJECT', 'sender': 'PRIVATE-SENDER'}
        self.bridge((MAIL_READ, [[row], 1, 0]),
                    ('callbackReadAndFetchAllMail', [2, ['PRIVATE-REWARD']]),
                    (MAIL_READ, [[row], 1, 0]))
        with self.assertRaisesRegex(RewardRefused, '仍有本次待领附件'):
            self.owner.claim_mail_attachments(timeout=.02)
        path, data = self.document()
        self.assertTrue(data['replayable'])
        records = data['records']
        self.assertEqual([entry.get('offset') for entry in records], [0, None, 0])
        self.assertEqual(records[0]['values'][0][0], {'id': 1, 'mailPackId': 1, 'receivePackFlag': 0})
        self.assertEqual(records[-1]['values'][0][0], records[0]['values'][0][0])
        self.assert_location(self.replay(path, 'mail-attachments'), 'verify')

    def test_makeup_card_denial_replays_without_private_activity_fields(self):
        response = essence_catalog(name='补签卡', title='PRIVATE-TITLE')
        response[1][1][0]['logicConditions'] = [{'dataType': 11, 'private': 'PRIVATE-CONDITION'},
                                             {'dataType': 7}]
        self.bridge(CLOCK, response, (ELIGIBILITY, [[1], [ESSENCE_ID]]),
                    (ESSENCE_WRITE, [ESSENCE_ID, -2, 0, 'PRIVATE-REWARD']))
        with patch('macroflow.execution.lobby_rewards.daily_artifact_candidates', return_value=[ESSENCE_ID]):
            with self.assertRaisesRegex(RewardRefused, '服务器拒绝补签卡领取'):
                self.owner.claim_makeup_card(timeout=.02)
        path, data = self.document()
        self.assertTrue(data['replayable'])
        self.assertEqual(data['reward'], 'makeup-card')
        self.assert_location(self.replay(path, 'makeup-card'), 'verify')

    def test_artifact_denial_keeps_only_fields_needed_to_replay(self):
        self.bridge(CLOCK, essence_catalog(title='PRIVATE-TITLE'),
                    (ELIGIBILITY, [[1], [ESSENCE_ID]]), (ESSENCE_WRITE, [ESSENCE_ID, 2, 0, 'PRIVATE-REWARD']))
        with patch('macroflow.execution.lobby_rewards.daily_artifact_candidates', return_value=[ESSENCE_ID]):
            with self.assertRaisesRegex(RewardRefused, '服务器拒绝神器精华领取'):
                self.owner.claim_daily_artifact_essence(timeout=.02)
        path, data = self.document()
        self.assertTrue(data['replayable'])
        self.assertEqual(data['records'][1], {'step': 'candidate_ids', 'values': [ESSENCE_ID]})
        self.assert_location(self.replay(path, 'artifact-essence'), 'verify')
        self.assertFalse(self.owner.unknown)

    def test_missing_write_reply_keeps_unknown_and_does_not_invent_reply(self):
        bridge = self.bridge(CLOCK, sign_info(), None)
        with self.assertRaisesRegex(TimeoutError, '等待服务器回执超时'):
            self.owner.claim_daily_sign_in(timeout=.002)
        path, data = self.document()
        self.assertFalse(data['replayable'])
        self.assertEqual([entry['step'] for entry in data['records']], ['server_time', 'sign_status'])
        self.assert_location(data['failure'], 'claim_receipt')
        self.assertIn('不能离线复现', self.replay(path, 'sign-in')['error'])
        self.assertTrue(self.owner.unknown)
        self.assertEqual(len(bridge.calls), 3)
        before = path.read_bytes()
        self.owner.receive({'functionName': 'callbackNewSignIn', 'parameters': [1, [], []]})
        self.assertTrue(self.owner.reward_popup_pending)
        self.assertEqual(path.read_bytes(), before)

    def test_failed_storage_keeps_original_error(self):
        self.bridge(CLOCK, sign_info(), ('callbackNewSignIn', [-2, None, None]))
        with patch.object(storage, '_write_json', side_effect=PermissionError('PRIVATE-PATH')):
            with self.assertRaisesRegex(RewardRefused, '服务器拒绝签到'):
                self.owner.claim_daily_sign_in(timeout=.02)
        self.assertFalse(self.owner.unknown)
        self.assertEqual(list(self.directory.glob('*.json')), [])

    def test_user_stop_during_active_query_does_not_create_recording(self):
        class StoppedBridge(ReplyBridge):
            def send(self, _role, _name, _params, stopped, *, before_post, post_scope):
                before_post()
                stopped.set()

        self.owner.bridge = StoppedBridge(self.owner, ())
        with self.assertRaises(InterruptedError):
            self.owner.claim_daily_sign_in(timeout=.02)
        self.assertFalse(self.owner.unknown)
        self.assertFalse(self.directory.exists())

    def test_transport_error_text_is_excluded_from_document(self):
        owner = self.owner

        class FailingBridge(ReplyBridge):
            def send(self, role, name, params, stopped, *, before_post, post_scope):
                if name == 'newSignIn':
                    before_post()
                    raise OSError('PRIVATE-SESSION')
                return super().send(role, name, params, stopped, before_post=before_post, post_scope=post_scope)

        owner.bridge = FailingBridge(owner, (CLOCK, sign_info()))
        with self.assertRaisesRegex(OSError, 'PRIVATE-SESSION'):
            owner.claim_daily_sign_in(timeout=.02)
        _, data = self.document()
        self.assertFalse(data['replayable'])
        self.assertTrue(owner.unknown)
        self.assert_location(data['failure'], 'claim_receipt')


if __name__ == '__main__':
    unittest.main()
