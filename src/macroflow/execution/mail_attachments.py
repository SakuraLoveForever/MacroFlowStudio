"""Evaluate mail attachment receipts and replay an ordered local recording."""

from collections.abc import Mapping

from .receipt_replay import ReceiptReplay, RewardClaimRefused, run_receipt_step


class MailClaimRefused(RewardClaimRefused):
    """The after-claim list still contains an attachment from the before-claim list."""


def parse_mail_page(values, offset):
    if not isinstance(values, (list, tuple)) or len(values) != 3 or not isinstance(values[0], (list, tuple)):
        raise ValueError('邮件列表回执格式无效')
    rows, total, start = values
    if (type(start) is not int or start != offset or type(total) is not int
            or total < start + len(rows) or (not rows and total > start)):
        raise ValueError('邮件列表分页无效')
    pending = set()
    for row in rows:
        if type(row) is not dict and not isinstance(row, Mapping):
            raise ValueError('邮件条目回执格式无效')
        pack = row.get('mailPackId')
        if type(pack) not in (int, float) or not 0 <= pack < 2**53:
            raise ValueError('邮件附件编号无效')
        flag = row.get('receivePackFlag')
        if type(flag) not in (int, float) or flag not in (0, 1):
            raise ValueError('邮件领取标记无效')
        if pack and flag == 0:
            mail_id = row.get('id')
            if type(mail_id) not in (int, float) or not 0 < mail_id < 2**53:
                raise ValueError('邮件编号无效')
            pending.add(mail_id)
    return pending, offset + len(rows), total


def parse_claim_receipt(values):
    if (not isinstance(values, (list, tuple)) or len(values) != 2 or type(values[0]) is not int
            or not isinstance(values[1], (list, tuple))):
        raise ValueError('邮件领取回执格式无效')
    return values[0], bool(values[1])


def _list_unclaimed(step, read_page, on_step):
    pending, offset, total = run_receipt_step(on_step, step, read_page, step, 0, offset=0)
    while offset != total:
        page, offset, total = run_receipt_step(on_step, step, read_page, step, offset, offset=offset)
        pending.update(page)
    return pending


def _verify_claim(before, after, status, reward_items):
    if not before.isdisjoint(after):
        raise MailClaimRefused(f'领取后仍有本次待领附件（回执 {status}）')
    claimed = len(before) if reward_items else 0
    note = f'已领取 {claimed} 封邮件的附件' if claimed else '邮件附件已领完'
    return claimed, not after, note


def settle_mail_attachments(read_page, read_claim, *, on_step=None):
    """Read pending mail, evaluate the claim receipt and verify prior IDs."""
    before = _list_unclaimed('list_before', read_page, on_step)
    if not before:
        return 0, True, '没有可领取的邮件附件'
    status, reward_items = run_receipt_step(on_step, 'claim_receipt', read_claim)
    after = _list_unclaimed('list_after', read_page, on_step)
    return run_receipt_step(on_step, 'verify', _verify_claim, before, after, status, reward_items)


def replay_mail_attachments(records, *, on_step=None):
    """Evaluate the same steps with a local sequence of receipt records."""
    replay = ReceiptReplay(records, '邮件', on_step)

    def read_page(step, offset):
        return parse_mail_page(replay.take(step, offset), offset)

    def read_claim():
        return parse_claim_receipt(replay.take('claim_receipt'))

    return replay.result(settle_mail_attachments(read_page, read_claim, on_step=on_step))
