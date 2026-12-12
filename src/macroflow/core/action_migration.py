"""Rewrite legacy action rows to the merged action kinds.

Saved scripts, workflows and Python/text action plans may still contain the
old aim or close-process rows. They are rewritten when loaded and again when a
row reaches the player, so only the merged actions execute.
"""
from __future__ import annotations

from macroflow.core.action_parameters import (
    DEFAULT_FIRE_MODE, DEFAULT_HOLD_MS, DEFAULT_HOLD_UNTIL_SETTLE, DEFAULT_INTERVAL_MS,
    DEFAULT_SECONDS, DEFAULT_SKILL, DEFAULT_TARGET,
)

_DROP = object()


def _aim_action(**values):
    return {
        'type': 'ssjj_aim',
        'fire_mode': DEFAULT_FIRE_MODE,
        'target_point': DEFAULT_TARGET,
        'seconds': DEFAULT_SECONDS,
        'use_weapon_skill': DEFAULT_SKILL,
        'hold_until_settle': DEFAULT_HOLD_UNTIL_SETTLE,
        'hold_ms': DEFAULT_HOLD_MS,
        'interval_ms': DEFAULT_INTERVAL_MS,
        **values,
    }


def _migrate_one(action):
    kind = action.get('type')
    if kind not in {'ssjj_mojin_aim_start', 'ssjj_mojin_aim_stop', 'ssjj_challenge_aim',
                    'close_process'}:
        return action
    if kind == 'ssjj_mojin_aim_stop':
        return _DROP
    if kind == 'close_process':
        name = str(action.get('process_name') or '').strip()
        migrated = {'type': 'close_app', 'name': name, 'wait_for_processes': []}
        for key in ('id', 'delay_ms', 'execution_note'):
            if key in action:
                migrated[key] = action[key]
        return migrated
    if kind == 'ssjj_mojin_aim_start':
        migrated = _aim_action()
    else:
        migrated = _aim_action(
            target_point=str(action.get('target_point') or DEFAULT_TARGET),
            seconds=int(action.get('seconds') or 0),
            use_weapon_skill=bool(action.get('use_weapon_skill', DEFAULT_SKILL)),
        )
    for key in ('id', 'delay_ms', 'execution_note'):
        if key in action:
            migrated[key] = action[key]
    return migrated


def _walk(value):
    if isinstance(value, dict):
        migrated = _migrate_one(value)
        if migrated is _DROP:
            return _DROP
        return {key: _walk(item) for key, item in migrated.items()}
    if isinstance(value, list):
        result = []
        for item in value:
            walked = _walk(item)
            if walked is not _DROP:
                result.append(walked)
        return result
    return value


def migrate_actions(actions):
    """Return a migrated copy of one action list, dropping retired stop rows."""
    result = []
    for action in actions or []:
        if not isinstance(action, dict):
            result.append(action)
            continue
        walked = _walk(dict(action))
        if walked is not _DROP:
            result.append(walked)
    return result


def migrate_runtime_action(action):
    """Migrate rows produced at runtime; the retired challenge aim keeps its old runtime."""
    if not isinstance(action, dict):
        return action
    kind = action.get('type')
    if kind == 'ssjj_challenge_aim':
        return dict(action)
    walked = _walk(dict(action))
    return None if walked is _DROP else walked


def migrate_structure(value):
    """Migrate action rows inside a raw script/workflow document."""
    walked = _walk(value)
    return {} if walked is _DROP else walked
