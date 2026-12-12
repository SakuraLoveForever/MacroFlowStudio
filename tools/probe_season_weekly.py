"""Check the running lobby's season tasks and room channel without joining or claiming.

Run from the project root with the same PYTHONPATH as run.bat.
"""
import argparse
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from ipaddress import IPv4Address
import json
import time

import psutil

from macroflow.execution.adventure_bridge import AdventureBridge, SendContextChanged
from macroflow.execution.adventure_battle_exit import AdventureBattleExit, initialized_battle_launch
from macroflow.execution.adventure_protocol import (FrameStream, ROOM_STATUS_BATCH_SIZE, WEEKLY_SEARCH_MODES,
                                                   WEEKLY_SELF_RANK_ID, arguments, encode_rpc)
from macroflow.execution.lobby_rewards import lobby_pid
from macroflow.execution.season_weekly import SeasonWeeklyClient, load_catalog, number

if __package__:
    from .unity_game_init import GameInitEvidence
else:
    from unity_game_init import GameInitEvidence


READ_PACKETS = frozenset(encode_rpc(name, []) for name in (
    'getClientRpgUserInfo', 'getRoomChannel', 'getGlobalRoomChannel',
    'syncServerTime', 'getActivityDrawTasks', 'roomList',
)) | frozenset(encode_rpc('searchRoomListAllChannel', [mode, 0, 0]) for mode in WEEKLY_SEARCH_MODES) | {
    encode_rpc('getReducedRankOverviewInfo', [WEEKLY_SELF_RANK_ID]),
}
# Lobby RoomLogic.getChannelIdByRoomId uses the upper bits of the room number.
NORMAL_ROOM_CHANNEL_WIDTH = 2**38
ENGINE_CONFIG_KEYS = ('microUseUnityClient', 'normalChannelUseUnity')


class ReadOnlyBridge(AdventureBridge):
    def _send_packet(self, target, packet, stopped, **kwargs):
        if packet not in READ_PACKETS:
            if kwargs.get('operation') != 'refreshRoomStatus':
                raise ValueError('Only verified read requests are allowed')
            rpc, = FrameStream().feed(packet)
            if (rpc['functionName'] != 'refreshRoomStatus'
                    or packet != encode_rpc('refreshRoomStatus', arguments(rpc))):
                raise ValueError('Only the exact room status query is allowed')
        return super()._send_packet(target, packet, stopped, **kwargs)


@dataclass(frozen=True)
class NaturalBattleStart:
    room_id: int
    mode_id: int
    scene_id: int
    team: int
    peer: tuple[str, int] = field(repr=False)


class PassiveSeasonWeeklyClient(SeasonWeeklyClient):
    """Accept one natural start on the verified ordinary channel; reuse the normal report checks."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.watch_context = None
        self.baseline = []
        self.baseline_sequence = 0
        self.started = False
        self.start_observed = False
        self.roster_room = None
        self.roster_scene = None
        self.roster_seats = {}
        self._natural_start = None
        self.combat_role_lost = False
        self.engine_context = None
        self._engine_flags = None
        self._identity_context = None
        self._identity_posted = False
        self._combat_identity = None
        self._room_owner_account = None
        self._room_owner_posted = False
        self._room_owner_id = None

    @property
    def combat_role_confirmed(self):
        return (self.started and not self.combat_role_lost and self.roster_room == self.room_id
                and self.combat_identity_confirmed and self._combat_seat(self.character_id))

    @property
    def combat_identity_confirmed(self):
        return self._combat_identity is not None and self._identity_context == self.connection_context()

    @property
    def natural_start(self):
        with self.condition:
            start = self._natural_start
            if (start is not None and self.watch_context == self.connection_context()
                    and self.combat_role_confirmed and self.roster_scene == start.scene_id
                    and self.roster_seats[self.character_id][0] == start.team):
                return start
        return None

    def _combat_seat(self, character):
        team, observer = self.roster_seats.get(character) or (None, None)
        return type(team) in (int, float) and team in (1, 2) and observer is False

    def connection_context(self):
        bridge = self.bridge
        if bridge is None:
            return None
        tokens = tuple(bridge.socket_tokens.get(socket) for socket in
                       (bridge.master_socket, bridge.normal_socket))
        if bridge.session is None or bridge.normal_socket is None or None in tokens:
            return None
        return self.mutation_context(), tokens

    def _authenticated_master(self):
        bridge = self.bridge
        if bridge is None or bridge.closed or bridge.script is None:
            return None
        account = bridge._normal_account()
        if None not in account:
            return bridge.script, account

    @property
    def room_owner_id(self):
        with self.condition:
            return self._room_owner_id if self._room_owner_account == self._authenticated_master() else None

    def read_room_owner_identity(self):
        with self.rpc_lock:
            with self.condition:
                account = self._authenticated_master()
                if account is None or self._room_owner_account not in (None, account):
                    raise SendContextChanged('读取房主角色时大厅账号连接已变化')
                if self._room_owner_account is not None:
                    return self._room_owner_id is not None
                self._room_owner_account = account

            def mark_posted():
                with self.condition:
                    if self._authenticated_master() != account:
                        raise SendContextChanged('读取房主角色时大厅账号连接已变化')
                    if self.stopped.is_set():
                        return False
                    self._room_owner_posted = True
                    return True

            try:
                if self.bridge.send('master', 'onUserEtherBeanInfo', [], self.stopped,
                                    before_post=mark_posted) is False:
                    return False
                deadline = time.monotonic() + self.timeout
                with self.condition:
                    while self._authenticated_master() == account and not self.stopped.is_set():
                        if self._room_owner_id is not None:
                            return True
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self.condition.wait(min(.05, remaining))
                    if self._authenticated_master() != account:
                        raise SendContextChanged('读取房主角色时大厅账号连接已变化')
                    return False
            finally:
                with self.condition:
                    self._room_owner_posted = False

    def read_combat_identity(self):
        with self.rpc_lock:
            with self.condition:
                context = self.connection_context()
                if context is None or self.tasks_context != context[0] or self.server_ms is None:
                    return False
                if self._identity_context is not None:
                    return self.combat_identity_confirmed
                self._identity_context = context

            deadline = None

            def mark_posted():
                with self.condition:
                    if (context != self.connection_context() or self.stopped.is_set()
                            or self.combat_identity_confirmed
                            or (deadline is not None and time.monotonic() >= deadline)):
                        return False
                    self._identity_posted = True
                    return True

            def send():
                return self.bridge.send('master', 'getReducedRankOverviewInfo', [WEEKLY_SELF_RANK_ID], self.stopped,
                                        expected_context=context[0], before_post=mark_posted)

            def wait_for_identity(until):
                with self.condition:
                    while context == self.connection_context() and not self.stopped.is_set():
                        if self.combat_identity_confirmed:
                            return True
                        remaining = until - time.monotonic()
                        if remaining <= 0:
                            break
                        self.condition.wait(min(.05, remaining))
                return False

            try:
                if send() is False:
                    return False
                now = time.monotonic()
                deadline = now + self.timeout
                if wait_for_identity(now + min(4, self.timeout / 2)):
                    return True
                with self.condition:
                    if context != self.connection_context() or self.stopped.is_set() or time.monotonic() >= deadline:
                        return False
                # The authenticated self-rank read is idempotent. Keep the
                # same reply context and overall deadline for one repeat.
                send()
                return wait_for_identity(deadline)
            finally:
                with self.condition:
                    self._identity_posted = False

    def _receive_combat_identity(self, message):
        try:
            code, rank, overview = arguments(message)
            if number(code) != 1 or number(rank) != WEEKLY_SELF_RANK_ID:
                return
            bean = overview['infoBean']
            operator, login, character = (number(bean[key]) for key in ('operatorId', 'loginId', 'charId'))
            if login >= 10**4 or not 0 < character < 10**8:
                return
            global_character = operator * 10**12 + login * 10**8 + character
            if global_character < 2**53:
                self._combat_identity = global_character
                self.condition.notify_all()
        except (KeyError, TypeError, ValueError):
            return

    def _receive_room_owner_identity(self, message):
        try:
            bean, = arguments(message)
            owner = number(bean['gCid'])
        except (KeyError, TypeError, ValueError):
            return
        if owner > 0:
            self._room_owner_id = owner
            self.condition.notify_all()

    def arm_engine_watch(self):
        with self.condition:
            context = self.connection_context()
            if context is None or self.tasks_context != context[0] or self.server_ms is None:
                return False
            self.engine_context = context
            self._engine_flags = None
            return True

    @property
    def engine_flags(self):
        if self.engine_context is not None and self.engine_context == self.connection_context():
            return self._engine_flags
        return None

    @staticmethod
    def _engine_flag(value):
        if type(value) in (bool, int, float) and value in (0, 1):
            return bool(value)
        if type(value) is str:
            return {'0': False, 'false': False, '1': True, 'true': True}.get(value)
        return None

    def arm_round(self, mode_id):
        with self.condition:
            context = self.connection_context()
            if (context is None or self.tasks_context != context[0] or self.server_ms is None
                    or not self.combat_identity_confirmed
                    or self.phase != 'idle' or self.watch_context is not None):
                raise RuntimeError('尚未在同一账号和普通频道同步周常')
            self.baseline = [(task, self.task_value(task)) for task in self.tasks()
                             if task['type'] == 104 and task['mode_id'] == mode_id
                             and self.task_value(task) < task['targetValue']]
            if not self.baseline:
                return False
            self.baseline_sequence = self.sequences['tasks']
            self.mode_id, self.watch_context = mode_id, context
            return True

    @staticmethod
    def _seat(row):
        if not isinstance(row, Mapping):
            raise ValueError('Invalid room roster row')
        return number(row['characterId']), (row.get('team'), row.get('observerFlag'))

    def _replace_roster(self, roster):
        if isinstance(roster, Mapping):
            roster = [roster] if 'characterId' in roster else roster.values()
        seats = {}
        for row in roster:
            character, seat = self._seat(row)
            seats[character] = None if character in seats else seat
        self.roster_seats = seats

    def _observe_room(self, message):
        name = message.get('functionName')
        if name in ('callBackLeaveRoom', 'callBackWasKickedRoom'):
            self.roster_room = None
            self.roster_scene = None
            self.roster_seats.clear()
        elif name in ('callBackJoinRoom', 'callBackRefreshCurrentRoom'):
            values = arguments(message)
            joined = name == 'callBackJoinRoom'
            if joined and (len(values) != 3 or values[0] != 1):
                return
            room = values[1] if joined else values[0]
            room_id = number(room.get('id', room.get('roomId'))) if room['raceType'] == self.mode_id else None
            if joined or room_id != self.roster_room:
                self.roster_seats.clear()
                self.roster_scene = None
            self.roster_room = room_id
            if room_id and 'sceneId' in room:
                scene = number(room['sceneId'])
                self.roster_scene = scene if 0 < scene < 2**31 else None
            if joined and self.roster_room:
                self._replace_roster(values[2])
        elif name == 'callBackStartGame' and self.phase == 'idle' and not self.start_observed:
            values = arguments(message)
            if len(values) != 7:
                return
            character, room = number(values[0]), number(values[1])
            if not character or not room:
                return
            self.start_observed = True
            if room == self.roster_room and character == self._combat_identity and self._combat_seat(character):
                self.room_id = room
                self.phase, self.started = 'joined', True
                try:
                    address = IPv4Address(values[2]) if isinstance(values[2], str) else None
                    port = number(values[3])
                except ValueError:
                    return
                if address and not (address.is_unspecified or address.is_multicast) and 0 < port <= 65535 and self.roster_scene:
                    team = int(self.roster_seats[character][0])
                    self._natural_start = NaturalBattleStart(room, self.mode_id, self.roster_scene,
                                                             team, (str(address), port))
        elif self.roster_room is not None:
            if name == 'callBackRefreshUser':
                self._replace_roster(arguments(message)[0])
            elif name == 'callBackUserJoin':
                character, seat = self._seat(arguments(message)[0])
                self.roster_seats.setdefault(character, seat)
            elif name in ('callBackChangeTeam', 'callBackChangeGameToObserver'):
                if name == 'callBackChangeGameToObserver':
                    character, observer = arguments(message)
                    team = -1
                else:
                    character, team, observer = arguments(message)
                character = number(character)
                previous = self.roster_seats.get(character)
                if previous is not None:
                    self.roster_seats[character] = (previous[0] if team == -1 else team, observer)
            elif name in ('callBackUserLeave', 'callBackUserWasKicked'):
                # LobbyLogic passes the departing character last in either callback.
                self.roster_seats.pop(number(arguments(message)[-1]), None)

    def receive(self, message, *, channel_kind='normal', channel_socket=None):
        with self.condition:
            name = message.get('functionName')
            if channel_kind == 'master' and self.bridge is not None and channel_socket == self.bridge.master_socket:
                if (name == 'callbackUserEtherBeanInfo' and self._room_owner_posted and self._room_owner_id is None
                        and self._room_owner_account == self._authenticated_master()):
                    self._receive_room_owner_identity(message)
                    return
                if (name == 'callbackGetMyRankOverviewInfo' and self._identity_posted and self._combat_identity is None
                        and self._identity_context == self.connection_context()):
                    self._receive_combat_identity(message)
                    return
            if (self.engine_context is not None and message.get('functionName') == 'onGetHallConfig'
                    and channel_kind == 'master' and channel_socket == self.bridge.master_socket
                    and self.engine_context == self.connection_context()):
                try:
                    values = arguments(message)
                except ValueError:
                    return
                if len(values) == 1 and isinstance(values[0], Mapping):
                    self._engine_flags = {key: self._engine_flag(values[0].get(key)) for key in ENGINE_CONFIG_KEYS}
                    self.condition.notify_all()
                return
            if (self.watch_context is not None and self.watch_context == self.connection_context()
                    and self.phase in ('idle', 'battle') and self.report is None
                    and channel_kind == 'normal' and channel_socket == self.bridge.normal_socket):
                try:
                    self._observe_room(message)
                except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                    self.roster_seats.clear()
                if self.phase == 'battle' and not self.combat_role_confirmed:
                    self.combat_role_lost = True
                if self.phase == 'battle' and self.natural_start is None:
                    self._natural_start = None
            super().receive(message, channel_kind=channel_kind, channel_socket=channel_socket)

    def progress_evidence(self):
        with self.condition:
            if (not self.combat_role_confirmed or self.watch_context is None
                    or self.watch_context != self.connection_context()
                    or self.tasks_context != self.watch_context[0]
                    or self.sequences['tasks'] <= self.baseline_sequence):
                return []
            return [{'task': task['id'], 'before': before, 'after': before + 1}
                    for task, before in self.baseline if self.progress.get(task['id']) == before + 1
                    and self.result_qualifies(task['min_seconds'])]


def watch_round(client, mode_id, seconds, *, check_opening=None):
    bridge = client.bridge
    if AdventureBattleExit.find_battle(bridge.pid) is not None:
        return {'round_status': 'battle_already_running'}
    client.refresh()
    if not client.read_combat_identity():
        return {'round_status': 'combat_identity_unconfirmed', 'combat_identity_confirmed': False}
    if not client.arm_round(mode_id):
        return {'round_status': 'no_incomplete_participation_task'}
    if AdventureBattleExit.find_battle(bridge.pid) is not None and not client.started:
        return {'round_status': 'start_not_observed'}

    deadline = time.monotonic() + seconds
    saw_battle = False
    wire_start = None
    while time.monotonic() < deadline:
        if client.watch_context != client.connection_context():
            return {'round_status': 'connection_changed'}
        if client.start_observed and not client.combat_role_confirmed:
            break
        start = client.natural_start if check_opening is not None else None
        if client.phase in ('battle', 'finished') and (not saw_battle or (start is not None and wire_start is None)):
            battle = AdventureBattleExit.find_battle(bridge.pid)
            if battle is not None:
                try:
                    process = psutil.Process(battle)
                    if initialized_battle_launch(process, str(client.room_id)):
                        saw_battle = True
                        if start is not None:
                            proof = check_opening(process, start)
                            if proof == GameInitEvidence(start.scene_id, start.team):
                                wire_start = start
                except psutil.NoSuchProcess:
                    pass
        if client.report is not None:
            break
        if client.phase == 'failed':
            return {'round_status': 'room_cancelled'}
        time.sleep(.25)

    result = {'start_confirmed': client.started, 'start_observed': client.start_observed,
              'combat_identity_confirmed': client.combat_identity_confirmed,
              'combat_role_confirmed': client.combat_role_confirmed, 'bound_battle_seen': saw_battle,
              'unity_combat_confirmed': wire_start is not None and wire_start == client.natural_start,
              'settlement_confirmed': client.report is not None}
    if client.start_observed and not client.combat_role_confirmed:
        return {**result, 'round_status': 'combat_role_unconfirmed'}
    if not client.started or not saw_battle or client.report is None:
        return {**result, 'round_status': 'round_not_confirmed'}
    if not any(client.result_qualifies(task['min_seconds']) for task, _ in client.baseline):
        return {**result, 'round_status': 'settlement_not_qualified'}
    for attempt in range(5):
        if client.watch_context != client.connection_context():
            return {**result, 'round_status': 'connection_changed'}
        if attempt:
            time.sleep(2)
        client.refresh()
        changes = client.progress_evidence()
        if changes:
            result['unity_combat_confirmed'] &= wire_start == client.natural_start
            status = 'progress_confirmed' if result['unity_combat_confirmed'] else 'progress_observed'
            return {**result, 'round_status': status, 'task_progress_changes': changes}
    return {**result, 'round_status': 'progress_not_confirmed'}


def watch_engine(client, seconds):
    client.refresh()
    if not client.arm_engine_watch():
        return {'engine_status': 'ordinary_account_context_unavailable'}
    deadline = time.monotonic() + seconds
    with client.condition:
        while True:
            if client.engine_context != client.connection_context():
                return {'engine_status': 'connection_changed'}
            flags = client.engine_flags
            if flags is not None and None not in flags.values():
                status = 'ordinary_unity_config_observed' if all(flags.values()) else 'unity_config_disabled'
                return {'engine_status': status, 'engine_flags': flags}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if flags is not None:
                    return {'engine_status': 'engine_config_incomplete', 'engine_flags': flags}
                return {'engine_status': 'engine_config_not_observed'}
            client.condition.wait(min(.25, remaining))


def refresh_waiting_rooms(bridge, mode, rows, stopped, *, expected_context):
    def waiting_ids(rooms):
        selected = set()
        for room in rooms:
            try:
                key, status, access, limit = (number(room[field]) for field in
                                              ('roomId', 'status', 'accessNumber', 'limitNumber'))
            except (TypeError, KeyError, ValueError):
                continue
            if (key >= NORMAL_ROOM_CHANNEL_WIDTH and status == 0 and access < limit
                    and room.get('raceType') == mode and room.get('isEncrypt') is False
                    and room.get('onlyGMJoinObserver') is not True and room.get('isGmCreated') is not True):
                selected.add(key)
        return selected

    ids = sorted(waiting_ids(rows))[:ROOM_STATUS_BATCH_SIZE]
    updated = bridge.refresh_normal_rooms(mode, ids, stopped, expected_context=expected_context) if ids else []
    channels = {}
    for room_id in waiting_ids(updated).intersection(ids):
        channel = room_id // NORMAL_ROOM_CHANNEL_WIDTH
        channels[channel] = channels.get(channel, 0) + 1
    return {'waiting_ids_requested': len(ids), 'rooms_returned': len(updated), 'waiting_rooms_by_channel': channels}


def probe(observe_mode=None, watch_seconds=1800, *, search_mode=None, observe_engine=False, refresh_waiting=False,
          opening_watch=None):
    pid = lobby_pid()
    if pid is None:
        status = 'engine_status' if observe_engine else 'round_status'
        return {'lobby_present': False, 'task_read_confirmed': False, status: 'lobby_unavailable'}

    client_type = PassiveSeasonWeeklyClient if observe_mode is not None or observe_engine else SeasonWeeklyClient
    client = client_type(timeout=6)
    bridge = client.bridge = ReadOnlyBridge(client, require_unity=False)
    result = {'lobby_present': True}
    try:
        result['established_remote_ports'] = sorted({
            c.raddr.port for c in psutil.Process(pid).net_connections()
            if c.raddr and c.status == psutil.CONN_ESTABLISHED
        })
        bridge.connect(pid)
        deadline = time.monotonic() + 26
        while time.monotonic() < deadline:
            if bridge.master_socket is None:
                bridge.probe_master(client.stopped)
            elif search_mode is not None:
                context = client.mutation_context()
                rows = bridge.search_normal_rooms(search_mode, client.stopped, expected_context=context)
                channels = {}
                for row in rows:
                    if row.get('raceType') != search_mode:
                        continue
                    try:
                        channel = number(row['roomId']) // NORMAL_ROOM_CHANNEL_WIDTH
                    except (KeyError, ValueError):
                        continue
                    if channel > 0:
                        channels[channel] = channels.get(channel, 0) + 1
                result['all_area_search'] = {'mode': search_mode, 'rooms_by_channel': channels}
                if refresh_waiting:
                    result['waiting_refresh'] = refresh_waiting_rooms(bridge, search_mode, rows, client.stopped,
                                                                     expected_context=context)
                break
            else:
                bridge.discover_normal(client.stopped)
                bridge.discover_global(client.stopped)
                bridge.probe_normal(client.stopped)
                bridge.probe_global(client.stopped)
                if client.tasks_context is None:
                    client.refresh()
                if bridge.normal_socket is not None or (bridge.global_socket is not None and not observe_engine):
                    break
            time.sleep(.15)

        if not observe_engine and bridge.global_socket is not None and bridge.normal_socket is None:
            client.channel_kind = 'global'
            client._query('roomList', 'rooms', role='global')
            result['global_modes_with_available_room'] = [
                m['id'] for m in client.catalog['modes'] if client._global_room(m['id']) is not None
            ]
        if observe_engine:
            if bridge.normal_socket is None:
                result['engine_status'] = 'ordinary_channel_unavailable'
            else:
                result.update(watch_engine(client, watch_seconds))
        elif observe_mode is not None:
            if client.tasks_context is None:
                result['round_status'] = 'task_baseline_unavailable'
            elif bridge.normal_socket is None:
                result['round_status'] = 'ordinary_channel_unavailable'
            else:
                with (opening_watch(client) if opening_watch is not None else nullcontext()) as check_opening:
                    result.update(watch_round(client, observe_mode, watch_seconds, check_opening=check_opening))
    except (RuntimeError, OSError, psutil.Error) as exc:
        result['error_type'] = type(exc).__name__
        if observe_engine:
            result['engine_status'] = 'probe_failed'
        elif observe_mode is not None:
            result['round_status'] = 'probe_failed'
    finally:
        result.update(
            normal_channel_catalog_entries=len(bridge.normal_channels),
            global_channel_catalog_entries=len(bridge.global_channels),
            normal_room_channel_confirmed=bridge.normal_socket is not None,
            global_room_channel_confirmed=bridge.global_socket is not None,
            task_read_confirmed=client.tasks_context is not None and client.server_ms is not None,
        )
        bridge.close()

    if result['task_read_confirmed']:
        result.update(progress_entries=len(client.progress), claimed_entries=len(client.claimed),
                      claimable_weekly_task_ids=client.claimable_tasks(), weekly_tasks=[
            {'task': task['id'], 'mode': task['mode_id'], 'min_seconds': task['min_seconds'],
             'progress': client.task_value(task), 'target': task['targetValue'],
             'claimed': task['id'] in client.claimed}
            for task in client.tasks()
        ])
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    diagnostic = parser.add_mutually_exclusive_group()
    diagnostic.add_argument('--observe-mode', type=int, choices=[m['id'] for m in load_catalog()['modes']],
                            help='observe one naturally started ordinary-channel round for the given mode')
    diagnostic.add_argument('--search-mode', type=int, choices=sorted(WEEKLY_SEARCH_MODES),
                            help='read the all-area room search for the given mode')
    diagnostic.add_argument('--watch-engine', action='store_true',
                            help='wait for the authenticated ordinary lobby to receive Unity config')
    parser.add_argument('--refresh-waiting', action='store_true',
                        help='refresh exact waiting room candidates from --search-mode')
    parser.add_argument('--watch-seconds', type=int, default=1800, help='observation limit in seconds')
    args = parser.parse_args()
    if not 1 <= args.watch_seconds <= 7200:
        parser.error('--watch-seconds must be between 1 and 7200')
    if args.refresh_waiting and args.search_mode is None:
        parser.error('--refresh-waiting requires --search-mode')
    result = probe(args.observe_mode, args.watch_seconds, search_mode=args.search_mode,
                   observe_engine=args.watch_engine, refresh_waiting=args.refresh_waiting)
    print(json.dumps(result, indent=2))
    if args.search_mode is not None:
        confirmed = 'all_area_search' in result
    elif args.watch_engine:
        confirmed = result.get('engine_status') == 'ordinary_unity_config_observed'
    elif args.observe_mode is not None:
        confirmed = result.get('round_status') == 'progress_confirmed'
    else:
        confirmed = result['task_read_confirmed']
    raise SystemExit(0 if confirmed and 'error_type' not in result else 1)
