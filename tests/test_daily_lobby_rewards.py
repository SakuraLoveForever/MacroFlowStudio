from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from macroflow.core import storage
from macroflow.execution.lobby_artifact_essence import _candidate_ids
from macroflow.execution.lobby_rewards import LobbyRewards, RewardQueryTimeout, RewardRefused


SERVER_MS = int(datetime(2026, 11, 16, 16, tzinfo=timezone.utc).timestamp() * 1000)
CLOCK = ('callBackSyncServerTime', [SERVER_MS, 28_800_000])
SIGN_READ = 'callbackNewSignInInfo'
MAIL_READ = 'callbackGetMailList'
ESSENCE_ID = 52640
ESSENCE_READ = 'onGetCustomAvailableActivityList'
ELIGIBILITY = 'callbackCheckActivityLogicConditions'
ESSENCE_WRITE = 'callbackPlayActivityNew'


def sign_info(mask=0, retroactive=0):
    return SIGN_READ, [1, {'signInInfo': mask, 'reSignInInfo': retroactive}]


def mail(mail_id, pack=100, received=0):
    return {'id': mail_id, 'mailPackId': pack, 'receivePackFlag': received}


def essence_catalog(**overrides):
    epoch = SERVER_MS / 1000
    free_reward = {
        'id': ESSENCE_ID,
        'name': '神器碎片免费领',
        'pay': None,
        'logicTimeRange': {'type': 'continuous', 'startTime': epoch - 3600, 'endTime': epoch + 3600},
        'logicConditions': [{'type': 'constant', 'dataType': 7, 'subDataType': ESSENCE_ID,
                             'operator': '<', 'compareValue': 1, 'timeRange': {'type': 'today'}}],
        'actions': [{'type': 'sendPack', 'params': ['140443', '4']}],
    } | overrides
    return ESSENCE_READ, [[ESSENCE_ID], [free_reward]]


class ReplyBridge:
    master_socket = 10
    pid = 12

    def __init__(self, owner, replies):
        self.owner = owner
        self.replies = iter(replies)
        self.calls = []

    def send(self, role, name, params, stopped, *, before_post, post_scope):
        if not before_post():
            return False
        self.calls.append((role, name, params))
        payload = next(self.replies)
        if payload is None:
            return
        if payload == 'invalidate':
            self.owner.invalidate('account changed')
            return
        callback, values = payload
        self.owner.receive({'functionName': callback, 'parameters': values})


class DailyLobbyRewardsTests(unittest.TestCase):
    def setUp(self):
        root = Path('.tmp/daily-reward-failures/tests')
        root.mkdir(parents=True, exist_ok=True)
        base = Path(self.enterContext(tempfile.TemporaryDirectory(dir=root))).resolve()
        self.enterContext(patch.object(storage, 'BASE_DIR', base))
        self.rewards = LobbyRewards()

    def bridge(self, *responses):
        bridge = self.rewards.bridge = ReplyBridge(self.rewards, responses)
        return bridge

    def test_signs_only_if_today_is_unset_in_both_bitmasks(self):
        bridge = self.bridge(CLOCK, sign_info(1), ('callbackNewSignIn', [1, [], []]),
                             CLOCK, sign_info(1 << 16))
        self.assertTrue(self.rewards.claim_daily_sign_in(timeout=.02)['done'])
        self.assertTrue(self.rewards.reward_popup_pending)
        self.assertTrue(self.rewards.snapshot()['daily_rewards']['daily_sign_in']['clean'])
        self.assertFalse(self.rewards.claim_daily_sign_in(timeout=.02)['done'])
        self.assertEqual(self.rewards.snapshot()['daily_rewards']['daily_sign_in']['note'], '今日签到成功')
        self.assertEqual([call[1] for call in bridge.calls],
                         ['syncServerTime', 'getNewSignInInfo', 'newSignIn',
                          'syncServerTime', 'getNewSignInInfo'])

    def test_retroactive_bit_skips_sign_write(self):
        bridge = self.bridge(CLOCK, sign_info(retroactive=1 << 16))
        self.assertFalse(self.rewards.claim_daily_sign_in(timeout=.02)['done'])
        self.assertEqual(len(bridge.calls), 2)

    def test_sign_in_explicit_refusal_does_not_mark_claim_unknown(self):
        self.bridge(CLOCK, sign_info(), ('callbackNewSignIn', [-2, None, None]))
        with self.assertRaisesRegex(RewardRefused, '服务器拒绝签到'):
            self.rewards.claim_daily_sign_in(timeout=.02)
        self.assertFalse(self.rewards.unknown)
        self.assertFalse(self.rewards.reward_popup_pending)
        self.assertTrue(self.rewards.snapshot()['daily_rewards']['daily_sign_in']['failed'])

    def test_high_sign_in_bit_may_arrive_as_amf_double(self):
        timestamp = int(datetime(2026, 12, 30, 16, tzinfo=timezone.utc).timestamp() * 1000)
        bridge = self.bridge(('callBackSyncServerTime', [timestamp, 28_800_000]),
                             sign_info(float(1 << 30)))
        self.assertFalse(self.rewards.claim_daily_sign_in(timeout=.02)['done'])
        self.assertEqual(len(bridge.calls), 2)

    def test_sign_receipt_timeout_stops_automatic_claims(self):
        bridge = self.bridge(CLOCK, sign_info(), None)
        with self.assertRaises(TimeoutError):
            self.rewards.claim_daily_sign_in(timeout=.001)
        self.assertTrue(self.rewards.unknown)
        self.assertTrue(self.rewards.snapshot()['daily_rewards']['daily_sign_in']['failed'])
        self.rewards.receive({'functionName': 'callbackReadAndFetchAllMail', 'parameters': [1, ['reward']]})
        self.assertFalse(self.rewards.reward_popup_pending)
        self.rewards.receive({'functionName': 'callbackNewSignIn', 'parameters': [1, [], []]})
        self.assertTrue(self.rewards.reward_popup_pending)
        self.assertTrue(self.rewards.unknown)
        with self.assertRaises(RewardRefused):
            self.rewards.claim_daily_sign_in(timeout=.001)
        self.assertEqual([row[1] for row in bridge.calls].count('newSignIn'), 1)

    def test_read_timeout_is_retryable_without_ambiguity(self):
        self.bridge(None)
        with self.assertRaises(RewardQueryTimeout):
            self.rewards.claim_daily_sign_in(timeout=.001)
        self.assertFalse(self.rewards.unknown)
        state = self.rewards.snapshot()['daily_rewards']['daily_sign_in']
        self.assertFalse(state['clean'])
        self.assertFalse(state['failed'])

    def test_popup_receipt_already_buffered_when_transport_reports_uncertain(self):
        class UncertainSignBridge(ReplyBridge):
            def send(self, role, name, params, stopped, **kwargs):
                super().send(role, name, params, stopped, **kwargs)
                if name == 'newSignIn':
                    raise OSError('缺少原生发送回执')

        self.rewards.bridge = UncertainSignBridge(
            self.rewards, (CLOCK, sign_info(), ('callbackNewSignIn', [1, [], []])))
        with self.assertRaises(OSError):
            self.rewards.claim_daily_sign_in(timeout=.02)
        self.assertTrue(self.rewards.unknown)
        self.assertTrue(self.rewards.reward_popup_pending)

    def test_mail_claims_attachments_across_pages_and_rechecks_eligibility(self):
        bridge = self.bridge((MAIL_READ, [[mail(1, pack=0)], 2, 0]),
                             (MAIL_READ, [[mail(2, pack=100.0)], 2, 1]),
                             ('callbackReadAndFetchAllMail', [1, ['reward']]),
                             (MAIL_READ, [[mail(1, pack=0), mail(2, received=1)], 2, 0]))
        self.assertEqual(self.rewards.claim_mail_attachments(timeout=.02)['claimed'], 1)
        self.assertTrue(self.rewards.reward_popup_pending)
        self.assertTrue(self.rewards.snapshot()['daily_rewards']['mail_attachments']['clean'])
        self.assertEqual([(name, params) for _, name, params in bridge.calls],
                         [('getMailList', [0]), ('getMailList', [1]),
                          ('readAndFetchAllMail', []), ('getMailList', [0])])

    def test_empty_mailbox_has_no_bulk_read_or_mutation(self):
        bridge = self.bridge((MAIL_READ, [[mail(1, pack=0), mail(2, received=1.0)], 2, 0]))
        self.assertFalse(self.rewards.claim_mail_attachments(timeout=.02)['done'])
        self.assertTrue(self.rewards.snapshot()['daily_rewards']['mail_attachments']['clean'])
        self.assertEqual(len(bridge.calls), 1)

    def test_mail_refusal_does_not_repeat_a_bulk_claim(self):
        bridge = self.bridge((MAIL_READ, [[mail(1)], 1, 0]),
                             ('callbackReadAndFetchAllMail', [2, []]),
                             (MAIL_READ, [[mail(1)], 1, 0]))
        with self.assertRaises(RewardRefused):
            self.rewards.claim_mail_attachments(timeout=.02)
        self.assertFalse(self.rewards.unknown)
        self.assertTrue(self.rewards.snapshot()['daily_rewards']['mail_attachments']['failed'])
        self.assertEqual([row[1] for row in bridge.calls].count('readAndFetchAllMail'), 1)

    def test_account_change_during_mail_claim_is_uncertain(self):
        self.bridge((MAIL_READ, [[mail(1)], 1, 0]), 'invalidate')
        with self.assertRaises(RuntimeError):
            self.rewards.claim_mail_attachments(timeout=.02)
        self.assertTrue(self.rewards.unknown)
        self.assertFalse(self.rewards.snapshot()['daily_rewards']['mail_attachments']['clean'])

    def test_mail_late_receipt_arms_popup_only_in_the_original_session(self):
        for account_changed in (False, True):
            with self.subTest(account_changed=account_changed):
                self.rewards = LobbyRewards()
                bridge = self.bridge((MAIL_READ, [[mail(1)], 1, 0]), None)
                with self.assertRaises(TimeoutError):
                    self.rewards.claim_mail_attachments(timeout=.001)
                if account_changed:
                    self.rewards.invalidate('account changed')
                self.rewards.receive({'functionName': 'callbackReadAndFetchAllMail',
                                      'parameters': [1, ['reward']]})
                self.assertEqual(self.rewards.reward_popup_pending, not account_changed)
                self.assertTrue(self.rewards.unknown)
                self.assertEqual([row[1] for row in bridge.calls].count('readAndFetchAllMail'), 1)

    def test_artifact_checks_daily_condition_and_only_claims_free_send_pack(self):
        bridge = self.bridge(CLOCK, essence_catalog(), (ELIGIBILITY, [[1], [ESSENCE_ID]]),
                             (ESSENCE_WRITE, [ESSENCE_ID, 1, 0, {}]))
        with patch('macroflow.execution.lobby_rewards.daily_artifact_candidates', return_value=[ESSENCE_ID]):
            self.assertTrue(self.rewards.claim_daily_artifact_essence(timeout=.02)['done'])
        self.assertTrue(self.rewards.reward_popup_pending)
        self.assertEqual([(name, args) for _, name, args in bridge.calls],
                         [('syncServerTime', []), ('getCustomAvailableActivityList', [[ESSENCE_ID]]),
                          ('checkActivityLogicConditions', [0, [ESSENCE_ID]]),
                          ('playActivityNew', [ESSENCE_ID, []])])

    def test_makeup_card_claim_requires_positive_server_condition_and_preserves_wait(self):
        row = essence_catalog(name='本月补签卡福利')[1][1][0]
        row['logicConditions'] = [{'dataType': 11}, {'dataType': 7, 'compareValue': 5}]
        bridge = self.bridge(CLOCK, (ESSENCE_READ, [[ESSENCE_ID], [row]]),
                             (ELIGIBILITY, [[1], [ESSENCE_ID]]),
                             (ESSENCE_WRITE, [ESSENCE_ID, 1, 0, {}]))
        with patch('macroflow.execution.lobby_rewards.daily_artifact_candidates', return_value=[ESSENCE_ID]) as candidates:
            self.assertTrue(self.rewards.claim_makeup_card(timeout=.02)['done'])
        candidates.assert_called_once_with(bridge.pid, label='补签卡')
        state = self.rewards.snapshot()['daily_rewards']['makeup_card']
        self.assertEqual(state['note'], '补签卡领取成功')
        self.assertFalse(state['clean'])
        self.assertTrue(self.rewards.reward_popup_pending)
        self.assertEqual(bridge.calls[-1][1:], ('playActivityNew', [ESSENCE_ID, []]))

    def test_makeup_card_ineligible_waits_without_writing(self):
        bridge = self.bridge(CLOCK, essence_catalog(name='补签卡'), (ELIGIBILITY, [[0], [ESSENCE_ID]]))
        with patch('macroflow.execution.lobby_rewards.daily_artifact_candidates', return_value=[ESSENCE_ID]):
            self.assertFalse(self.rewards.claim_makeup_card(timeout=.02)['done'])
        self.assertFalse(self.rewards.snapshot()['daily_rewards']['makeup_card']['clean'])
        self.assertEqual(len(bridge.calls), 3)

    def test_makeup_card_missing_event_finishes_without_activity_queries(self):
        bridge = self.bridge(CLOCK)
        with patch('macroflow.execution.lobby_rewards.daily_artifact_candidates', return_value=[]):
            self.assertFalse(self.rewards.claim_makeup_card(timeout=.02)['done'])
        self.assertTrue(self.rewards.snapshot()['daily_rewards']['makeup_card']['clean'])
        self.assertEqual([call[1] for call in bridge.calls], ['syncServerTime'])

    def test_makeup_card_skips_inactive_paid_and_nonreward_activities(self):
        for overrides in ({'pay': {'gold': 1}},
                          {'logicTimeRange': {'type': 'continuous', 'startTime': 0, 'endTime': 1}},
                          {'actions': [{'type': 'sendPack'}, {'type': 'changeGamePoint'}]},
                          {'actions': []}):
            with self.subTest(overrides=overrides):
                self.rewards = LobbyRewards()
                bridge = self.bridge(CLOCK, essence_catalog(**({'name': '补签卡'} | overrides)))
                with patch('macroflow.execution.lobby_rewards.daily_artifact_candidates', return_value=[ESSENCE_ID]):
                    self.assertFalse(self.rewards.claim_makeup_card(timeout=.02)['done'])
                self.assertTrue(self.rewards.snapshot()['daily_rewards']['makeup_card']['clean'])
                self.assertEqual(len(bridge.calls), 2)

    def test_makeup_card_receipt_timeout_stops_repeats_and_matches_late_id(self):
        bridge = self.bridge(CLOCK, essence_catalog(name='补签卡'), (ELIGIBILITY, [[1], [ESSENCE_ID]]),
                             (ESSENCE_WRITE, [ESSENCE_ID + 1, 1, 0, {}]))
        with patch('macroflow.execution.lobby_rewards.daily_artifact_candidates', return_value=[ESSENCE_ID]):
            with self.assertRaises(TimeoutError):
                self.rewards.claim_makeup_card(timeout=.001)
            with self.assertRaises(RewardRefused):
                self.rewards.claim_makeup_card(timeout=.001)
        self.assertTrue(self.rewards.unknown)
        self.assertFalse(self.rewards.reward_popup_pending)
        self.rewards.receive({'functionName': ESSENCE_WRITE, 'parameters': [ESSENCE_ID, 1, 0, {}]})
        self.assertTrue(self.rewards.reward_popup_pending)
        self.assertEqual(len(bridge.calls), 4)

    def test_makeup_card_candidates_use_current_rotating_activity_groups(self):
        xml = '''<root>
          <child><btnIndex>补签卡</btnIndex><isTabShow>2</isTabShow><activity>21|30</activity></child>
          <child><btnIndex>神器精华免费领</btnIndex><isTabShow>2</isTabShow><activity>50</activity></child>
          <child><btnIndex>补签卡</btnIndex><isTabShow>2</isTabShow><activity>65</activity></child>
        </root>'''
        self.assertEqual(_candidate_ids(xml, '补签卡'), (65, 30, 21))

    def test_artifact_catalog_uses_the_current_list_instead_of_a_fixed_month(self):
        xml = '''
        <root>
          <child><btnIndex>神器精华免费领</btnIndex><isTabShow>2</isTabShow><activity>12|17</activity></child>
          <child><btnIndex>神器精华免费领</btnIndex><isTabShow>2</isTabShow><activity>28|33</activity></child>
          <child><btnIndex>其它福利</btnIndex><isTabShow>2</isTabShow><activity>40</activity></child>
          <child><btnIndex>神器精华免费领</btnIndex><isTabShow>1</isTabShow><activity>50</activity></child>
        </root>
        '''
        self.assertEqual(_candidate_ids(xml), (33, 28, 17, 12))

    def test_artifact_noneligible_today_skips_claim(self):
        bridge = self.bridge(CLOCK, essence_catalog(), (ELIGIBILITY, [[-2], [ESSENCE_ID]]))
        with patch('macroflow.execution.lobby_rewards.daily_artifact_candidates', return_value=[ESSENCE_ID]):
            self.assertFalse(self.rewards.claim_daily_artifact_essence(timeout=.02)['done'])
        self.assertEqual(len(bridge.calls), 3)
        self.assertTrue(self.rewards.snapshot()['daily_rewards']['daily_artifact_essence']['clean'])

    def test_artifact_explicit_refusal_does_not_mark_claim_unknown(self):
        self.bridge(CLOCK, essence_catalog(), (ELIGIBILITY, [[1], [ESSENCE_ID]]),
                    (ESSENCE_WRITE, [ESSENCE_ID, -2, 0, {}]))
        with patch('macroflow.execution.lobby_rewards.daily_artifact_candidates', return_value=[ESSENCE_ID]):
            with self.assertRaisesRegex(RewardRefused, '服务器拒绝神器精华领取'):
                self.rewards.claim_daily_artifact_essence(timeout=.02)
        self.assertFalse(self.rewards.unknown)
        self.assertFalse(self.rewards.reward_popup_pending)
        self.assertTrue(self.rewards.snapshot()['daily_rewards']['daily_artifact_essence']['failed'])

    def test_artifact_does_not_touch_paid_or_expired_rows(self):
        for overrides in ({'pay': {'gold': 1}},
                          {'logicTimeRange': {'type': 'continuous', 'startTime': 0, 'endTime': 1}},
                          {'actions': [{'type': 'sendPack'}, {'type': 'changeGamePoint'}]}):
            with self.subTest(overrides=overrides):
                bridge = self.bridge(CLOCK, essence_catalog(**overrides))
                with patch('macroflow.execution.lobby_rewards.daily_artifact_candidates', return_value=[ESSENCE_ID]):
                    self.assertFalse(self.rewards.claim_daily_artifact_essence(timeout=.02)['done'])
                self.assertEqual(len(bridge.calls), 2)

    def test_unrelated_activity_ack_does_not_confirm_free_claim(self):
        bridge = self.bridge(CLOCK, essence_catalog(), (ELIGIBILITY, [[1], [ESSENCE_ID]]),
                             (ESSENCE_WRITE, [ESSENCE_ID + 1, 1, 0, {}]))
        with patch('macroflow.execution.lobby_rewards.daily_artifact_candidates', return_value=[ESSENCE_ID]):
            with self.assertRaises(TimeoutError):
                self.rewards.claim_daily_artifact_essence(timeout=.001)
        self.assertTrue(self.rewards.unknown)
        self.rewards.receive({'functionName': ESSENCE_WRITE, 'parameters': [ESSENCE_ID + 1, 1, 0, {}]})
        self.assertFalse(self.rewards.reward_popup_pending)
        self.rewards.receive({'functionName': ESSENCE_WRITE, 'parameters': [ESSENCE_ID, 1, 0, {}]})
        self.assertTrue(self.rewards.reward_popup_pending)
        original = self.rewards.reason
        with self.assertRaises(RewardRefused):
            self.rewards.claim_mail_attachments(timeout=.001)
        self.assertEqual(self.rewards.reason, original)
        self.assertEqual(len(bridge.calls), 4)
