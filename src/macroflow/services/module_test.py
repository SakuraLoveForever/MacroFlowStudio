"""Run one action-module diagnostic through the normal exclusive player."""
import copy
from contextlib import contextmanager

from macroflow.core import module_schema as schema, storage
from macroflow.core.models import ensure_action_ids
from macroflow.core.modules import module_action_for_key, module_diagnostic_scope
from .actions import validate_action


def start_module_test(playback, obj, modules, *, key='', label='模块测试', hwnd=None):
    if playback.running:
        return False
    snapshot = copy.deepcopy(modules)
    key = key or '__module_test_draft__'
    snapshot[key] = copy.deepcopy(obj)
    schema.validate_module(snapshot[key], snapshot, validate_action=validate_action)
    with module_diagnostic_scope(key):
        action = module_action_for_key(key, 'switch', snapshot[key], snapshot)
    actions = [action]
    ensure_action_ids(actions)

    @contextmanager
    def scope():
        # play_actions enters this on its own worker, not on the Qt caller.
        with storage.module_snapshot(snapshot), module_diagnostic_scope(key):
            yield

    return playback.play_actions(actions, repeats=1, label=label, hwnd=hwnd, guard_scope=scope)
