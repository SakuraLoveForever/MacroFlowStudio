"""Evaluate sign-in and free artifact rewards from ordered receipts."""

from collections.abc import Mapping
from datetime import datetime, timezone

from .lobby_artifact_essence import ACTIVITY_QUERY_SIZE, free_activity_id, free_makeup_card_id
from .receipt_replay import ReceiptReplay, RewardClaimRefused, run_receipt_step


SUCCESS_CODE = 1


def parse_server_time(values):
    if not isinstance(values, (list, tuple)) or len(values) != 2:
        raise ValueError('服务器时间回执格式无效')
    epoch, offset = values
    if (type(epoch) not in (int, float) or not 0 < epoch < 2**53
            or type(offset) not in (int, float) or not -86_400_000 <= offset <= 86_400_000):
        raise ValueError('服务器时间无效')
    return epoch / 1000, datetime.fromtimestamp((epoch + offset) / 1000, timezone.utc).day


def parse_sign_status(values):
    if (not isinstance(values, (list, tuple)) or len(values) != 2
            or type(values[0]) is not int or values[0] != SUCCESS_CODE):
        raise ValueError('每日签到状态查询失败')
    data = values[1]
    if not isinstance(data, Mapping):
        raise ValueError('每日签到状态回执格式无效')
    signed, retroactive = data.get('signInInfo'), data.get('reSignInInfo')
    if not all(type(value) in (int, float) and 0 <= value < 2**31 and value == int(value)
               for value in (signed, retroactive)):
        raise ValueError('每日签到日期位图无效')
    return int(signed) | int(retroactive)


def parse_sign_claim(values):
    if not isinstance(values, (list, tuple)) or len(values) != 3 or type(values[0]) is not int:
        raise ValueError('每日签到领取回执格式无效')
    status = values[0]
    if status == SUCCESS_CODE and not all(isinstance(row, (tuple, list)) for row in values[1:]):
        raise ValueError('每日签到奖励明细格式无效')
    return status


def _verify_sign_claim(status):
    if status != SUCCESS_CODE:
        raise RewardClaimRefused(f'服务器拒绝签到（{status}）')
    return 1, True, '今日签到成功'


def settle_sign_in(read_time, read_status, read_claim, *, on_step=None):
    _, day = run_receipt_step(on_step, 'server_time', read_time)
    signed = run_receipt_step(on_step, 'sign_status', read_status)
    if signed & (1 << (day - 1)):
        return 0, True, '今日已签到'
    status = run_receipt_step(on_step, 'claim_receipt', read_claim)
    return run_receipt_step(on_step, 'verify', _verify_sign_claim, status)


def parse_artifact_list(values):
    if (not isinstance(values, (list, tuple)) or len(values) != 2
            or not isinstance(values[1], (tuple, list))):
        raise ValueError('神器精华活动回执格式无效')
    return values[1]


def parse_artifact_eligibility(values):
    if (not isinstance(values, (list, tuple)) or len(values) != 2 or not isinstance(values[0], (tuple, list))
            or len(values[0]) != 1 or type(values[0][0]) is not int):
        raise ValueError('神器精华活动条件回执格式无效')
    return values[0][0] == SUCCESS_CODE


def parse_artifact_claim(values):
    if not isinstance(values, (list, tuple)) or len(values) != 4 or type(values[1]) is not int:
        raise ValueError('神器精华领取回执格式无效')
    return values[1]


def _verify_artifact_claim(status):
    if status != SUCCESS_CODE:
        raise RewardClaimRefused(f'服务器拒绝神器精华领取（{status}）')
    return 1, True, '今日神器精华领取成功'


def settle_artifact_essence(read_time, read_candidates, read_activities, read_eligibility, read_claim, *, on_step=None):
    epoch, _ = run_receipt_step(on_step, 'server_time', read_time)
    candidates = run_receipt_step(on_step, 'candidate_ids', read_candidates)
    for start in range(0, len(candidates), ACTIVITY_QUERY_SIZE):
        ids = list(candidates[start:start + ACTIVITY_QUERY_SIZE])
        rows = run_receipt_step(on_step, 'activity_list', read_activities, ids)
        activity_id = next((value for row in rows if (value := free_activity_id(row, epoch)) in ids), None)
        if activity_id is not None:
            break
    else:
        return 0, True, '当前没有可领取的神器精华活动'
    if not run_receipt_step(on_step, 'eligibility', read_eligibility, activity_id):
        return 0, True, '今日免费奖励当前不可领取'
    status = run_receipt_step(on_step, 'claim_receipt', read_claim, activity_id)
    return run_receipt_step(on_step, 'verify', _verify_artifact_claim, status)


def _verify_makeup_card_claim(status):
    if status != SUCCESS_CODE:
        raise RewardClaimRefused(f'服务器拒绝补签卡领取（{status}）')
    return 1, False, '补签卡领取成功'


def settle_makeup_card(read_time, read_candidates, read_activities, read_eligibility, read_claim, *, on_step=None):
    epoch, _ = run_receipt_step(on_step, 'server_time', read_time)
    candidates = run_receipt_step(on_step, 'candidate_ids', read_candidates)
    active = False
    for start in range(0, len(candidates), ACTIVITY_QUERY_SIZE):
        ids = list(candidates[start:start + ACTIVITY_QUERY_SIZE])
        rows = run_receipt_step(on_step, 'activity_list', read_activities, ids)
        for row in rows:
            activity_id = free_makeup_card_id(row, epoch)
            if activity_id not in ids:
                continue
            active = True
            if not run_receipt_step(on_step, 'eligibility', read_eligibility, activity_id):
                continue
            status = run_receipt_step(on_step, 'claim_receipt', read_claim, activity_id)
            return run_receipt_step(on_step, 'verify', _verify_makeup_card_claim, status)
    return (0, False, '等待补签卡领取条件满足') if active else (0, True, '当前没有可领取的补签卡活动')


def replay_sign_in(records, *, on_step=None):
    replay = ReceiptReplay(records, '签到', on_step)
    return replay.result(settle_sign_in(
        lambda: parse_server_time(replay.take('server_time')),
        lambda: parse_sign_status(replay.take('sign_status')),
        lambda: parse_sign_claim(replay.take('claim_receipt')),
        on_step=on_step,
    ))


def _parse_candidate_ids(values):
    if not isinstance(values, list) or any(type(value) is not int or value <= 0 for value in values):
        raise ValueError('候选活动 ID 必须是正整数数组')
    return values


def _match_artifact_reply(values, index, expected):
    if not isinstance(values, (list, tuple)) or len(values) <= index or values[index] != expected:
        raise ValueError('神器精华回执中的活动 ID 与当前查询不匹配')
    return values


def replay_artifact_essence(records, *, on_step=None):
    replay = ReceiptReplay(records, '神器精华', on_step)

    def read_activities(ids):
        return parse_artifact_list(_match_artifact_reply(replay.take('activity_list'), 0, ids))

    def read_eligibility(activity_id):
        return parse_artifact_eligibility(_match_artifact_reply(replay.take('eligibility'), 1, [activity_id]))

    def read_claim(activity_id):
        return parse_artifact_claim(_match_artifact_reply(replay.take('claim_receipt'), 0, activity_id))

    return replay.result(settle_artifact_essence(
        lambda: parse_server_time(replay.take('server_time')),
        lambda: _parse_candidate_ids(replay.take('candidate_ids')),
        read_activities, read_eligibility, read_claim, on_step=on_step,
    ))


def replay_makeup_card(records, *, on_step=None):
    replay = ReceiptReplay(records, '补签卡', on_step)
    return replay.result(settle_makeup_card(
        lambda: parse_server_time(replay.take('server_time')),
        lambda: _parse_candidate_ids(replay.take('candidate_ids')),
        lambda ids: parse_artifact_list(_match_artifact_reply(replay.take('activity_list'), 0, ids)),
        lambda activity_id: parse_artifact_eligibility(
            _match_artifact_reply(replay.take('eligibility'), 1, [activity_id])),
        lambda activity_id: parse_artifact_claim(
            _match_artifact_reply(replay.take('claim_receipt'), 0, activity_id)),
        on_step=on_step,
    ))
