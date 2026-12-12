"""Pin private execution policy before desktop input preparation begins."""
from contextlib import contextmanager
from functools import wraps

from .workspace_instance import current_workspace


def private_execution_requested(hwnd=None):
    if current_workspace() is not None:
        return True
    if not hwnd:
        return False
    import psutil
    import pywintypes
    import win32gui
    import win32process
    from .ssjj_workspace_input import workspace_battle

    try:
        # Only a bound Unity window warrants process/desktop identity inspection.
        if win32gui.GetClassName(hwnd) != 'UnityWndClass':
            return False
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return workspace_battle(pid) is not None
    except (pywintypes.error, psutil.NoSuchProcess):
        return False


def is_private_execution(player=None, hwnd=None):
    selected = vars(player).get('_private_execution') if player is not None else None
    return selected is True if selected is not None else private_execution_requested(hwnd)


def workspace_guard_actions_supported(actions):
    """Only existing bound clicks and delays can run in a workspace guard."""
    return isinstance(actions, list) and all(
        isinstance(action, dict) and action.get('type') in {'match_click', 'delay'}
        for action in actions)


def workspace_guard_module_supported(module, recognition):
    return (isinstance(module, dict) and module.get('module_kind') == 'action'
            and module.get('enabled', True)
            and isinstance(recognition, dict) and recognition.get('recognize') == 'image'
            and recognition.get('enabled', True)
            and all(workspace_guard_actions_supported(module.get(key, []))
                    for key in ('on_success_actions', 'on_timeout_actions')))


def workspace_guard_hit_supported(hit):
    return (current_workspace() is not None
            and hit.get('_guard_workspace') is current_workspace()
            and workspace_guard_module_supported(hit.get('action_module'), hit.get('recognition'))
            and workspace_guard_actions_supported(hit.get('actions', []))
            and not any(hit.get(key) for key in (
                'click', 'second', 'activation_hwnd', 'close_process_name', 'script',
                'jump_action_id', 'jump_row', '_plugin_complete')))


@contextmanager
def private_execution_scope(player, hwnd=None):
    previous = vars(player).get('_private_execution')
    player._private_execution = is_private_execution(player, hwnd)
    try:
        yield player._private_execution
    finally:
        if previous is None:
            vars(player).pop('_private_execution', None)
        else:
            player._private_execution = previous


def private_playback(method):
    @wraps(method)
    def play(player, actions, *args, **options):
        hwnd = options.get('hwnd', args[1] if len(args) > 1 else None)
        with private_execution_scope(player, hwnd):
            return method(player, actions, *args, **options)
    return play
