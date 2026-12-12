"""Run the internal Mojin plugin through confirmed match and settlement cycles."""
from itertools import count
from time import monotonic

from macroflow.services.actions import validate_action
from tools.ssjj_mojin_attack import _player_checkpoint, run_mojin_plugin

from .mojin_combat import MojinCombat
from .mojin_match import MojinMatch, MojinProtocolMatch, MojinReconnectDetected
from .mojin_route import MOJIN_MAP_ID, require_mojin_route
from .ssjj_navigation import rounded_point
from .player.control import PlaybackStopped


def run_mojin_loop(player, *, target=None, waypoints=(), protocol_matching=False, combat_options=None):
    custom = target is None
    if custom:
        points = require_mojin_route()
        target, waypoints = points[-1], points[:-1]
    errors = validate_action({"type": "ssjj_mojin_navigate", "map_id": MOJIN_MAP_ID,
                              "target": target, "waypoints": waypoints})
    if errors:
        raise ValueError(" ".join(errors))
    target = rounded_point(target)
    waypoints = tuple(rounded_point(point) for point in waypoints)
    combat_kwargs = {}
    if combat_options is not None:
        MojinCombat(log=player._log_event, **combat_options)
        combat_kwargs['combat_options'] = combat_options

    def checkpoint():
        _player_checkpoint(player)

    def wait_for_confirmation(operation, *args, **kwargs):
        try:
            return operation(*args, **kwargs)
        except InterruptedError:
            raise PlaybackStopped() from None

    checkpoint()
    log = player._log_event
    match_type = MojinProtocolMatch if protocol_matching else MojinMatch
    with match_type(checkpoint=checkpoint, log=log, stopped=player.stop_event) as match:
        for round_number in count(1):
            checkpoint()
            identity = wait_for_confirmation(match.adopt_current_battle) if round_number == 1 else None
            if identity is None:
                started = monotonic()
                log(f'摸金第 {round_number} 局：开始匹配。')
                identity = wait_for_confirmation(match.wait_for_battle)
                checkpoint()
                entered = monotonic()
                log(f'摸金第 {round_number} 局：已进入战斗，匹配用时 {entered - started:.1f} 秒。')
            else:
                checkpoint()
                entered = monotonic()
                log(f'摸金第 {round_number} 局：接续当前摸金对局。')

            def reconnect_check():
                wait_for_confirmation(match.check_reconnect, identity)

            def resume_matching():
                if wait_for_confirmation(match.resume_matching_if_returned, identity):
                    log(f'摸金第 {round_number} 局：战斗端已退出并返回大厅，继续匹配；本局结算未确认。')
                    return True
                return False

            try:
                try:
                    settled = run_mojin_plugin(
                        player, target=target, waypoints=waypoints, expected_pid=identity[0],
                        reconnect_check=reconnect_check, panel_upgrades=False,
                        destination='路线终点' if custom else '二楼台子',
                        **combat_kwargs,
                    )
                except (OSError, RuntimeError, KeyError):
                    wait_for_confirmation(match.check_reconnect, identity, wait=True)
                    if resume_matching():
                        continue
                    raise
                if not settled:
                    wait_for_confirmation(match.check_reconnect, identity, wait=True)
                    if resume_matching():
                        continue
                    raise RuntimeError(f'摸金第 {round_number} 局：未确认本局结算，停止连续匹配。')
                wait_for_confirmation(match.wait_for_settlement, identity)
            except MojinReconnectDetected:
                # Combat and route finally blocks have released their inputs here.
                wait_for_confirmation(match.recover_reconnect, identity)
                log(f'摸金第 {round_number} 局：已在断线后返回匹配页，用时 {monotonic() - entered:.1f} 秒。')
            else:
                log(f'摸金第 {round_number} 局：已确认本局结算并返回匹配页，用时 {monotonic() - entered:.1f} 秒。')
