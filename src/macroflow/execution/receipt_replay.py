"""Read ordered local receipts and report the step that processed them."""

import json
from pathlib import Path
from time import perf_counter
from traceback import extract_tb


DAILY_REWARD_FAILURE_FORMAT = 'daily-reward-failure'


class RewardClaimRefused(RuntimeError):
    """A complete receipt or follow-up check rejected the claim."""


def receipt_error_details(exc):
    while exc.__cause__ is not None and exc.__cause__.__traceback__ is not None:
        exc = exc.__cause__
    frames = extract_tb(exc.__traceback__)
    directory = Path(__file__).parent
    frame = next((item for item in reversed(frames) if Path(item.filename).parent == directory), frames[-1])
    return {'error_type': type(exc).__name__, 'error': str(exc),
            'file': frame.filename, 'line': frame.lineno, 'function': frame.name}


def run_receipt_step(on_step, step, action, *args, offset=None):
    if on_step is None:
        return action(*args)
    started = perf_counter()
    event = {'step': step}
    if offset is not None:
        event['offset'] = offset
    try:
        result = action(*args)
    except Exception as exc:
        elapsed_ms = round((perf_counter() - started) * 1000, 3)
        on_step({**event, 'ok': False, 'elapsed_ms': elapsed_ms, **receipt_error_details(exc)})
        raise
    on_step({**event, 'ok': True, 'elapsed_ms': round((perf_counter() - started) * 1000, 3)})
    return result


def read_receipt_file(path, *, on_step=None, reward=None):
    def read():
        with path.open(encoding='utf-8-sig') as file:
            document = json.load(file)
        if isinstance(document, dict) and document.get('format') == DAILY_REWARD_FAILURE_FORMAT:
            if document.get('reward') != reward:
                raise ValueError('故障记录的奖励类型与指定类型不符')
            if document.get('replayable') is not True:
                raise ValueError('故障记录不能离线复现，请查看保存的 failure 步骤')
            return document.get('records')
        return document

    return run_receipt_step(on_step, 'input', read)


def _invalid_records(label):
    raise ValueError(f'{label}回执记录必须是 JSON 数组')


class ReceiptReplay:
    def __init__(self, records, label, on_step):
        if not isinstance(records, list):
            run_receipt_step(on_step, 'input', _invalid_records, label)
        self.records = records
        self.label = label
        self.on_step = on_step
        self.position = 0

    def take(self, step, offset=None):
        if self.position == len(self.records):
            raise ValueError(f'缺少第 {self.position + 1} 条{self.label}回执')
        record = self.records[self.position]
        self.position += 1
        if not isinstance(record, dict) or record.get('step') != step:
            raise ValueError(f'第 {self.position} 条{self.label}回执与当前步骤不符')
        if offset is not None and (type(record.get('offset')) is not int or record['offset'] != offset):
            raise ValueError(f'第 {self.position} 条{self.label}回执偏移不符')
        return record.get('values')

    def result(self, outcome):
        if self.position != len(self.records):
            run_receipt_step(self.on_step, 'input', self._reject_unused)
        claimed, clean, note = outcome
        return {'claimed': claimed, 'clean': clean, 'note': note}

    def _reject_unused(self):
        raise ValueError(f'第 {self.position + 1} 条起仍有未使用的{self.label}回执')
