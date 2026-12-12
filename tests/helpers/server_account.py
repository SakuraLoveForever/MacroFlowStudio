"""Explicit account RPC fixture for tests of server/process/window ownership."""
from unittest.mock import Mock, patch

from macroflow.execution import game_server


def confirmed_account(test):
    def bridge(receiver, **kwargs):
        result = Mock(closed=False, transport_usable=True, adventure_user_id=None)
        result.connect.side_effect = lambda *args, **options: setattr(result, 'adventure_user_id', 501)
        result.close.side_effect = lambda **options: setattr(result, 'closed', True)
        return result
    return test.enterContext(patch.object(game_server, 'RoomCreationBridge', side_effect=bridge))
