"""Dimensional-rift expedition planning and acknowledged lobby operations."""
from collections.abc import Mapping
from itertools import combinations
import json
from pathlib import Path

from .homeland import integer


def load_catalog():
    return json.loads(Path(__file__).with_name('rift_dispatch_catalog.json').read_text('utf-8'))


def rows(value):
    return list(value.values()) if isinstance(value, Mapping) else list(value)


def dispatch_count(task, user, stock):
    count = min(100, integer(task['maxContinueCount'], 1))
    maximum = integer(task['challengeMaxNum'])
    if maximum:
        used = integer(user['challengeNumRecord'].get(str(task['challengeNumType']), 0))
        count = min(count, max(0, maximum - used))
    for cost, amount in ((task['costCoinAmount'], user['silver']),
                         (task['actionPoint'], user['normalActionPoint'])):
        cost, amount = integer(cost), integer(amount)
        if cost:
            count = min(count, amount // cost)
    if task['costCoinType'] != 5:
        return 0  # Only the verified silver-cost task family is automated.
    if task['cardId']:
        count = min(count, integer(stock.get(task['cardId'], 0)) // integer(task['cardNum'], 1))
        return count
    return 100 if count == 100 else 0


def choose_team(guns, conditions, slots):
    conditions = rows(conditions)
    slots = integer(slots, 1)
    predicates = []
    for condition in conditions:
        key = next((key for key in ('lv', 'gunSpiritId', 'xlv', 'group', 'elementType')
                    if integer(condition.get(key, 0)) > 0), None)
        if key is None:
            raise ValueError('派遣条件缺少已核实的属性')
        value, amount = integer(condition[key], 1), integer(condition['amount'], 1)
        field = 'tid' if key == 'gunSpiritId' else key
        predicates.append((field, value, amount, key in ('lv', 'xlv')))

    def matches(gun, predicate):
        field, value, _amount, threshold = predicate
        return gun[field] >= value if threshold else gun[field] == value

    by_template = {}
    for gun in sorted(guns, key=lambda gun: (gun['lv'], gun['xlv'], gun['tid'], gun['id'])):
        by_template.setdefault(gun['tid'], gun)
    guns = list(by_template.values())
    if not guns:
        return None
    if any(sum(matches(gun, predicate) for gun in guns) < predicate[2]
           or predicate[2] > slots for predicate in predicates):
        return None
    useful = [gun for gun in guns if not predicates or any(matches(gun, rule) for rule in predicates)]
    for size in range(1, min(slots, len(useful)) + 1):
        for party in combinations(useful, size):
            if all(sum(matches(gun, rule) for gun in party) >= rule[2] for rule in predicates):
                return [gun['id'] for gun in party]
    return None


def next_dispatch(catalog, user, upgrade, running, selected_conditions, guns, stock):
    if len(running) >= upgrade['teamNum']:
        return None
    # Server task beans list template IDs; expedition requests use inventory instance IDs.
    busy = {str(key) for task in running.values() for key in task['gunSpiritIds']}
    available = [gun for gun in guns if str(gun['tid']) not in busy]
    templates = {gun['id']: str(gun['tid']) for gun in available}
    failed_conditions = set()
    for task in sorted(catalog['tasks'], key=lambda task: task['id'], reverse=True):
        if (task['id'] in running or task['diffId'] not in user['completed']
                or task['lv'] > upgrade['unlockTaskLv']):
            continue
        count = dispatch_count(task, user, stock)
        condition_key = str(selected_conditions.get(task['id']))
        condition = catalog['conditions'].get(condition_key)
        if not count or condition is None or condition['group'] != task['conditionGroup']:
            continue
        if condition_key in failed_conditions:
            continue
        members = choose_team(available, condition['gunSpiritConditions'], upgrade['slotNum'])
        if members:
            return {'task': task, 'count': count, 'members': members,
                    'member_templates': [templates[member] for member in members]}
        if members is None:
            failed_conditions.add(condition_key)
    return None


def finish_at(bean, task, upgrade, monthly_rate):
    if not 0 < monthly_rate <= 1:
        raise ValueError('派遣月卡时间倍率无效')
    duration = int(1000 * integer(task['time'], 1) * 60 * integer(bean['count'], 1)
                   / (1000 + integer(upgrade['accRate'])))
    return integer(bean['startTime'], 1) + duration * monthly_rate
