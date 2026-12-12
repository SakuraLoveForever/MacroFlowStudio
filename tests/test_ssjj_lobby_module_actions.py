from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from macroflow.execution.player import MacroPlayer


class LobbyModuleActionTests(TestCase):
    def test_lobby_open_through_python_action_routes_without_taking_focus(self):
        action = {'type': 'ssjj_lobby_open', 'lobby_module': 'entertainment'}
        player = MacroPlayer()
        scratch = Path('.tmp') / 'lobby-actions'
        scratch.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=scratch) as directory:
            script = Path(directory) / 'open_module.py'
            script.write_text('def main(ctx):\n    ctx.action("ssjj_lobby_open", lobby_module="entertainment")\n',
                              encoding='utf-8')
            with (patch('macroflow.execution.ssjj_lobby_modules.run_lobby_module_action') as run,
                  patch.object(player, '_ensure_foreground_for_input') as focus):
                player._execute_action({'type': 'python_script', 'path': str(script.resolve())}, None)
        run.assert_called_once_with(player, action)
        focus.assert_not_called()
