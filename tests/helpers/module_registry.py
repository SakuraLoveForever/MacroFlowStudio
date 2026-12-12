"""Explicit strict module registries for tests; never touch the user's registry."""
from contextlib import ExitStack, contextmanager
from unittest.mock import patch
from macroflow.core.module_schema import new_action_module, new_recognition_module
from tests.helpers.patches import package_patch


def action_registry(recognitions, *, actions=None):
    """Create a separate recognition object for each declared action key."""
    modules = {}
    for key, recognition in recognitions.items():
        recognition_key = f'recognition:{key}'
        modules[recognition_key] = new_recognition_module(name=recognition_key, **recognition)
        modules[key] = new_action_module(name=key, recognition_key=recognition_key,
                                         **(actions or {}).get(key, {}))
    return modules


@contextmanager
def isolated_registry(modules):
    """Patch the registry at actual consumer imports, including save validation."""
    with ExitStack() as stack:
        for consumer in ('macroflow.core.storage', 'macroflow.core.modules',
                         'macroflow.execution.player.image', 'macroflow.ui.app.guards',
                         'macroflow.ui.app.global_detect'):
            stack.enter_context(patch(f'{consumer}.load_module_objects', return_value=modules))
        stack.enter_context(package_patch('modules', 'registered_module_object', side_effect=modules.get))
        yield modules
