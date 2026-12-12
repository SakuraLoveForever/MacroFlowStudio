"""Save the replay-relevant portion of a failed daily reward attempt."""

from collections.abc import Mapping
from time import perf_counter
from uuid import uuid4

from .daily_reward import replay_artifact_essence, replay_makeup_card, replay_sign_in
from .mail_attachments import replay_mail_attachments
from .receipt_replay import DAILY_REWARD_FAILURE_FORMAT, receipt_error_details


_REPLAYS = {
    'sign-in': replay_sign_in,
    'artifact-essence': replay_artifact_essence,
    'mail-attachments': replay_mail_attachments,
    'makeup-card': replay_makeup_card,
}
_COMPARISON_FIELDS = ('step', 'offset', 'error_type', 'error', 'file', 'line', 'function')


def _number(value):
    return value if type(value) in (int, float) and -2**53 < value < 2**53 else None


def _array(value):
    return isinstance(value, (list, tuple))


def _numbers(value):
    return [_number(item) for item in value] if _array(value) else None


def _shape(value):
    return [] if _array(value) else None


def _presence(value):
    return ([None] if value else []) if _array(value) else None


def _fields(value, *projectors):
    if not _array(value):
        return None
    return [projectors[index](item) if index < len(projectors) else None
            for index, item in enumerate(value[:len(projectors) + 1])]


def _sign_bits(value):
    if isinstance(value, Mapping):
        bits = {}
        for name in ('signInInfo', 'reSignInInfo'):
            number = _number(value.get(name))
            bits[name] = number if number is not None and 0 <= number < 2**31 and number == int(number) else None
        return bits


def _constant(value, name, expected):
    return expected if isinstance(value, Mapping) and value.get(name) == expected else None


def _singleton(value):
    return value[0] if _array(value) and len(value) == 1 else None


def _artifact_row(row):
    if not isinstance(row, Mapping):
        return None
    name = next((label for label in ('神器碎片免费领', '神器精华免费领') if row.get('name') == label), None)
    activity = _number(row.get('id'))
    window = row.get('logicTimeRange')
    action = _singleton(row.get('actions'))
    condition = _singleton(row.get('logicConditions'))
    return {
        'id': activity,
        'name': name,
        'pay': True if row.get('pay') is not None else None,
        'logicTimeRange': {
            'type': _constant(window, 'type', 'continuous'),
            'startTime': _number(window.get('startTime')),
            'endTime': _number(window.get('endTime')),
        } if isinstance(window, Mapping) else None,
        'actions': [{'type': _constant(action, 'type', 'sendPack')}],
        'logicConditions': [{
            'type': _constant(condition, 'type', 'constant'),
            'dataType': _constant(condition, 'dataType', 7),
            'subDataType': _constant(condition, 'subDataType', activity),
            'operator': _constant(condition, 'operator', '<'),
            'compareValue': _constant(condition, 'compareValue', 1),
            'timeRange': {'type': _constant(condition.get('timeRange'), 'type', 'today')},
        }] if isinstance(condition, Mapping) else None,
    }


def _artifact_rows(value):
    return [_artifact_row(row) for row in value] if _array(value) else None


def _makeup_card_rows(value):
    if not _array(value):
        return None
    rows = []
    for row in value:
        projected = _artifact_row(row)
        if projected is not None:
            projected['name'] = _constant(row, 'name', '补签卡')
            actions = row.get('actions')
            projected['actions'] = ([{'type': _constant(action, 'type', 'sendPack')} for action in actions]
                                    if _array(actions) else None)
            conditions = row.get('logicConditions')
            projected['logicConditions'] = ([None] if conditions else []) if _array(conditions) else None
        rows.append(projected)
    return rows


class DailyRewardFailure:
    def __init__(self, reward, note):
        self.reward = reward
        self.note = note
        self.attempted = False
        self.records = []
        self.steps = []
        self.mail_ids = {}

    def __enter__(self):
        self.started = perf_counter()
        return self

    def __exit__(self, _kind, exc, _traceback):
        try:
            if self.attempted and isinstance(exc, Exception) and not isinstance(exc, InterruptedError):
                self._save(exc)
        except Exception:
            # Diagnostics must never replace the existing application failure.
            pass
        finally:
            self.records.clear()

    def mark_attempted(self):
        self.attempted = True

    def remember(self, step, values, *, offset=None):
        self.records.append((step, values, offset))

    def on_step(self, event):
        self.steps.append(event)

    def _mail_rows(self, value):
        if not _array(value):
            return None
        rows = []
        for row in value:
            if not isinstance(row, Mapping):
                rows.append(None)
                continue
            pack = _number(row.get('mailPackId'))
            flag = _number(row.get('receivePackFlag'))
            if flag not in (0, 1):
                flag = None
            mail_id = _number(row.get('id'))
            mapped_id = None
            if pack is not None and pack > 0 and flag == 0 and mail_id is not None and mail_id > 0:
                mapped_id = self.mail_ids.setdefault(mail_id, len(self.mail_ids) + 1)
            rows.append({'id': mapped_id, 'mailPackId': int(bool(pack)) if pack is not None and pack >= 0 else None,
                         'receivePackFlag': flag})
        return rows

    def _project(self, step, values):
        if step == 'server_time':
            return _fields(values, _number, _number)
        if step == 'sign_status':
            return _fields(values, _number, _sign_bits)
        if step == 'candidate_ids':
            return _numbers(values)
        if step == 'activity_list':
            projector = _makeup_card_rows if self.reward == 'makeup-card' else _artifact_rows
            return _fields(values, _numbers, projector)
        if step == 'eligibility':
            return _fields(values, _numbers, _numbers)
        if step in ('list_before', 'list_after'):
            return _fields(values, self._mail_rows, _number, _number)
        if self.reward == 'sign-in':
            return _fields(values, _number, _shape, _shape)
        if self.reward in ('artifact-essence', 'makeup-card'):
            return _fields(values, _number, _number, lambda _value: None, lambda _value: None)
        return _fields(values, _number, _presence)

    def _can_replay(self, records, failure):
        events = []
        try:
            _REPLAYS[self.reward](records, on_step=events.append)
        except Exception:
            return bool(events and not events[-1]['ok'] and all(
                events[-1].get(name) == failure.get(name) for name in _COMPARISON_FIELDS))
        return False

    def _save(self, exc):
        from macroflow.core import storage

        if not self.steps or self.steps[-1]['ok']:
            self.steps.append({'step': 'session', 'ok': False,
                               'elapsed_ms': round((perf_counter() - self.started) * 1000, 3),
                               **receipt_error_details(exc)})
        failure = self.steps[-1]
        records = []
        for step, values, offset in self.records:
            record = {'step': step, 'values': self._project(step, values)}
            if offset is not None:
                record['offset'] = offset
            records.append(record)
        replayable = self._can_replay(records, failure)
        steps = [{name: value for name, value in event.items() if name != 'error'} for event in self.steps]
        run_id = uuid4().hex
        directory = storage.BASE_DIR / 'logs' / 'daily-reward-failures'
        directory.mkdir(parents=True, exist_ok=True)
        storage._write_json(directory / f'{run_id}.json', {
            'format': DAILY_REWARD_FAILURE_FORMAT, 'reward': self.reward, 'run_id': run_id,
            'replayable': replayable, 'failure': steps[-1], 'steps': steps, 'records': records,
        })
        self.note(f'日常奖励故障记录 {run_id}')
