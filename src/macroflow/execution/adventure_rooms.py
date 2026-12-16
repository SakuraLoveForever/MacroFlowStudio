"""Chapter priority, eligibility and a server-confirmed adventure joining state machine."""
from collections.abc import Mapping
import hashlib
import json
import math
from pathlib import Path
import threading
import time

from .adventure_protocol import arguments

MAX_VIP_LEVEL = 18  # 4399 VIP 11–18 release, 2025-08-21 (see research evidence).
ROOM_DIFFICULTY_RANK = {1: 1, 2: 2, 3: 3, 6: 4, 9: 5}
ROOM_ACK_SECONDS = 60
JOIN_REQUESTS = {'joinRpgRoom', 'joinRpgRestrictionRoom'}
TEAM_PREPARATION_REQUESTS = {'createRpgTeam', 'createMultipleRpgTeam', 'changeRpgTeam', 'changeMultipleRpgTeam'}
JOIN_CHECKS = 3
JOIN_CHECK_SECONDS = 5


def load_catalog():
    return json.loads(Path(__file__).with_name('adventure_catalog.json').read_text('utf-8'))


def stage_quota_info(rows):
    return max((row for row in rows if row['difficulty_type'] in ROOM_DIFFICULTY_RANK),
               key=lambda row: (bool(row['challenge_type']), ROOM_DIFFICULTY_RANK[row['difficulty_type']]),
               default=None)


def level_quota_rows(policy, player):
    quotas = []
    records = player.get('challengeNumRecord') if player is not None else None
    for key, info in policy.difficulties.items():
        quota_type, maximum = info['challenge_type'], info['challenge_max']
        used = records.get(str(quota_type), 0) if isinstance(records, Mapping) else None
        known = type(used) in (int, float) and math.isfinite(used) and used >= 0
        kind = info.get('difficulty_name') or {
            1: '普通', 2: '困难', 3: '噩梦', 6: '专家', 9: '飞升',
        }.get(info['difficulty_type'], '')
        quotas.append(dict(difficulty_id=int(key), chapter_id=info['chapter_id'],
                           label=f'{policy.stage_name(info)} · {kind}', maximum=maximum,
                           unlimited=quota_type == 0,
                           remaining=max(0, maximum - used) if known and quota_type != 0 else None))
    return quotas


def chapter_sort_value(value):
    if value not in ('asc', 'desc'):
        raise ValueError('章节顺序须为升序或降序')
    return value


def min_peer_vip_value(value):
    if type(value) is not int or not 7 <= value <= MAX_VIP_LEVEL:
        raise ValueError(f'队友 VIP 门槛须为 7 至 {MAX_VIP_LEVEL} 的整数')
    return value


def array(value):
    if isinstance(value, Mapping):
        if set(value) != {str(i) for i in range(len(value))}:
            raise ValueError('数组序号不连续')
        return [value[str(i)] for i in range(len(value))]
    if isinstance(value, (tuple, list)):
        return list(value)
    raise ValueError('缺少数组数据')


def room_id(value):
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return str(int(value))
    if type(value) in (float, int) and math.isfinite(value) and int(value) == value and 0 < value <= 2**53:
        return str(int(value))
    raise ValueError('房间 ID 无效')


def _account_number(value, *, minimum=1):
    if isinstance(value, str) and len(value) <= 16 and value.isascii() and value.isdigit():
        value = int(value)
    if type(value) in (int, float) and minimum <= value < 2**53 and int(value) == value:
        return int(value)
    return None


def stay_minutes_value(value):
    try:
        minutes = float(value)
    except (ValueError, TypeError):
        raise ValueError('停留时间须为 1 至 10080 分钟') from None
    if isinstance(value, bool) or not math.isfinite(minutes) or not 1 / 60 <= minutes <= 10080:
        raise ValueError('停留时间须为 1 至 10080 分钟')
    return minutes


def min_peer_level_value(value):
    text = str(value).strip()
    if not text.isascii() or not text.isdigit() or not 1 <= int(text) <= 10000:
        raise ValueError('队友最低冒险等级须为 1 至 10000 的整数')
    return int(text)


class RoomPolicy:
    keep_initial_bonus = True
    profile_fields = ()
    require_report_room_id = False
    rotate_room_ids = False

    def __init__(self, catalog):
        self.catalog = catalog
        self.chapters = {int(c['id']): c for c in catalog['chapters']}
        self.difficulties = catalog['difficulties']
        stages = {}
        for info in self.difficulties.values():
            stages.setdefault((info['chapter_id'], info['level_id']), []).append(info)
        self.stage_quotas = {key: stage_quota_info(rows) for key, rows in stages.items()}

    def info(self, room):
        return self.difficulties.get(str(room.get('rpgGameDifficultyId'))) if room is not None else None

    def stage_name(self, info):
        if info is None:
            return ''
        return f'{self.chapters[info["chapter_id"]]["name"]} · {info["name"]}'

    def multiple(self, room, info):
        mid = room.get('multipleId')
        if type(mid) is not int:
            return None
        if mid <= 1:
            return {'ordinal': 1, 'multipleCost': 1}
        local = next((m for m in info['multiples'] if int(m['id']) == mid), None)
        return local or self.catalog.get('multiples', {}).get(str(mid))

    def unlocked_multiple(self, room, info, player):
        if room['multipleId'] <= 1:
            return True
        nodes = set(player.get('active_nodes') or [])
        for rule in self.catalog.get('multiple_unlock_nodes', []):
            if rule['mapId'] != info['chapter_id']:
                continue
            if rule['difficulty_multiples'].get(str(info['id'])) != room['multipleId']:
                continue
            required = [int(n) for n in str(rule.get('lmtNodeList') or '').split('|') if n]
            if (required and all(n in nodes for n in required)) or (not required and rule['id'] in nodes):
                return True
        return False

    def candidates(self, rooms, chapters, player, guild):
        if not isinstance(player, Mapping) or not isinstance(player.get('challengeNumRecord'), Mapping):
            return []
        if any(type(player.get(key)) not in (int, float) or not math.isfinite(player[key])
               or player[key] < 0 for key in ('bonus', 'lv')):
            return []
        positions = {int(key): index for index, key in enumerate(chapters)}
        rows = []
        for row in rooms:
            try:
                info = self.info(row)
                if info is None or info['chapter_id'] not in positions:
                    continue
                rank = ROOM_DIFFICULTY_RANK.get(info['difficulty_type'])
                if rank is None:
                    continue
                if any(type(row.get(k)) is not bool for k in ('isPswRoom', 'isTeamMember', 'isFriend', 'isBlackList')):
                    continue
                if row['isPswRoom'] or row['isFriend'] or row['isBlackList']:
                    continue
                if row['isTeamMember'] and (not guild or row.get('ownerTeamName') != guild):
                    continue
                if any(type(row.get(key)) not in (int, float) or not math.isfinite(row[key])
                       or row[key] < 0 for key in ('bonus', 'rpgLevel')):
                    continue
                if (row['roomStatus'] < 0 or not 0 < row['currentUserCount'] < row['capacity']
                        or row['capacity'] <= 1):
                    continue
                if (player['bonus'] < row['bonus'] or player['lv'] < row['rpgLevel']
                        or player['lv'] < info.get('limit_lv', 0)):
                    continue
                before = info.get('pre_difficulty_ids') or []
                completed = set(player.get('completed') or [])
                if before and info['id'] not in completed and not any(key in completed for key in before):
                    continue
                multiple = self.multiple(row, info)
                if multiple is None:
                    continue
                map_type = info.get('map_type', self.chapters[info['chapter_id']]['map_type'])
                if map_type == 27 and not self.unlocked_multiple(row, info, player):
                    continue
                cost = multiple.get('multipleCost', 1) if map_type == 27 else 1
                if type(cost) is not int or cost < 1:
                    continue
                # Quota-free difficulties still obey the stage quota shown in the chapter tree.
                quota = info if info['challenge_type'] else self.stage_quotas[info['chapter_id'], info['level_id']]
                quota_type = quota['challenge_type']
                used = player['challengeNumRecord'].get(str(quota_type), 0)
                if type(used) not in (int, float) or not math.isfinite(used) or used < 0:
                    continue
                if quota_type != 0 and quota['challenge_max'] - used < cost:
                    continue
                multiplier_rank = cost if map_type == 27 else multiple.get('ordinal', 1)
                priority = (positions[info['chapter_id']], -rank, -multiplier_rank,
                            info['level_id'], int(room_id(row['roomId'])))
                rows.append((priority, dict(row, roomId=room_id(row['roomId']))))
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
        return [row for _, row in sorted(rows, key=lambda entry: entry[0])]


class RoomSession:
    """All requests leave via next_request; receive only updates facts, never sends."""
    def __init__(self, policy, *, run_state=None, chapter_minutes=None):
        self.policy = policy
        self.run_state = run_state
        self.chapter_minutes = dict(chapter_minutes or {})
        self.lock = threading.RLock()
        self.running = False
        self.chapters = []
        self.difficulty_ids = None
        self.power_baseline = None
        self.status = '请选择章节后开始；先在游戏中进入冒险大厅'
        self.phase = 'idle'
        self.rooms = {}
        self.rooms_ready = False
        self.player = None
        self._quota_snapshot = None
        self.guild = None
        self.team = None
        self.battle_loaded = False
        self.battle_process_seen = False
        self.join_ack_missing = False
        self.join_sync_pending = False
        self.battle_return_pending = False
        self.team_known = False
        self.pending = None
        self.join_checks = 0
        self.join_timeout_leave = None
        self.keep_join_on_idle = False
        self.target = None
        self.joined_room = None
        self.battle_start_target = None
        self.rejected = set()
        self.raw_player = None
        self.account_reply_seen = False
        self.postbattle_refresh_complete = False
        self.identity = None
        self.report_shard = None
        self._rift_identity_profile = None
        self.battle_started = self.returned = self.ended = False
        self.clock = time.monotonic
        self.stay_seconds = 7 * 60
        self.entered_at = None
        self.min_peer_level = 60
        self.peer_level_enabled = True
        self.peer_vip_enabled, self.min_peer_vip = True, 7
        self._clear_peer_snapshot()
        self.peer_activity = None
        self.leader_id = self.leader_deaths = self.leader_snapshot_at = None
        self.skipped_rooms = set()
        self.room_visits = {}
        self.last_joined_room_id = None
        self.battle_returned_at = None
        # 后台插件从外部推回包：会话不再自己等，只负责记录和通知。
        self.notify = lambda kind, result: None
        self.quota_wait_started = None
        self.settlement = ''
        self._returned_report = None
        self._returned_account = None
        self._report_fingerprints = set()

    def start(self, chapters, stay_minutes=7, min_peer_level=60, *, peer_level_enabled=True,
              peer_vip_enabled=True, min_peer_vip=7, difficulty_ids=None):
        with self.lock:
            self.stay_seconds = stay_minutes_value(stay_minutes) * 60
            self.min_peer_level = min_peer_level_value(min_peer_level)
            if type(peer_level_enabled) is not bool:
                raise ValueError('队友等级筛选开关无效')
            self.peer_level_enabled = peer_level_enabled
            if type(peer_vip_enabled) is not bool:
                raise ValueError('队友 VIP 筛选开关无效')
            self.peer_vip_enabled = peer_vip_enabled
            self.min_peer_vip = min_peer_vip_value(min_peer_vip)
            if self.phase == 'uncertain':
                raise RuntimeError('上次进房结果未确认，请先退出冒险频道再重新进入')
            checked = list(dict.fromkeys(int(c) for c in chapters))
            if not checked or any(c not in self.policy.chapters for c in checked):
                raise ValueError('请至少勾选一个有效章节')
            if difficulty_ids is not None:
                if (not isinstance(difficulty_ids, list) or not difficulty_ids
                        or any(type(key) is not int or str(key) not in self.policy.difficulties
                               or self.policy.difficulties[str(key)]['chapter_id'] not in checked
                               for key in difficulty_ids)):
                    raise ValueError('请至少勾选一个有效关卡')
                # Stored difficulty IDs identify the selected stages. Include
                # every difficulty of those stages in the existing room policy.
                selected = (self.policy.difficulties[str(key)] for key in difficulty_ids)
                stages = {(row['chapter_id'], row['level_id']) for row in selected}
                difficulty_ids = [row['id'] for row in self.policy.difficulties.values()
                                  if (row['chapter_id'], row['level_id']) in stages]
            self.difficulty_ids = difficulty_ids
            self.power_baseline = self.run_state.get('power_baseline') if self.run_state is not None else None
            self.chapters, self.running = checked, True
            self.rejected.clear()
            self.skipped_rooms.clear()
            self.room_visits.clear()
            self.last_joined_room_id = None
            self.battle_returned_at = None
            self.battle_start_target = None
            self._returned_report = None
            self._returned_account = None
            self._report_fingerprints.clear()
            self._clear_peer_snapshot()
            self.leader_id = self.leader_deaths = self.leader_snapshot_at = None
            self.quota_wait_started = None
            self.status = '等待当前战斗结束后继续找房' if self.phase == 'occupied' else '正在等待房间和账号数据'

    def stop(self):
        with self.lock:
            self.running = False
            self.quota_wait_started = None
            if self.pending:
                self.phase = 'uncertain'
                self.status = '已停止；在途请求结果尚待确认，不会重发'
            else:
                self.status = '已停止'

    def invalidate(self, reason, *, preserve_account=False):
        with self.lock:
            uncertain = self.pending is not None or self.phase == 'uncertain'
            self.rooms.clear()
            self.rooms_ready = False
            self.player = self.guild = self.team = None
            self.raw_player = None
            self.account_reply_seen = False
            self.postbattle_refresh_complete = False
            self._rift_identity_profile = None
            self.quota_wait_started = None
            self.battle_returned_at = None
            self._returned_report = None
            self._returned_account = None
            self._report_fingerprints.clear()
            self.join_checks = 0
            self.join_timeout_leave = None
            if not preserve_account:
                self.identity = None
                self.report_shard = None
            self.battle_started = self.returned = self.ended = False
            self.battle_process_seen = False
            self.join_ack_missing = False
            self.join_sync_pending = False
            self.battle_return_pending = False
            self.entered_at = None
            self.joined_room = self.battle_start_target = None
            self._clear_peer_snapshot()
            self.leader_id = self.leader_deaths = self.leader_snapshot_at = None
            self.team_known = False
            if not uncertain:
                self.target = None
                self.pending = None
            else:
                self.running = False
            self.phase = 'uncertain' if uncertain else 'idle'
            self.status = reason + ('；在途请求结果未知，请重新进入冒险频道后再开始' if uncertain else '')

    def _refresh_player(self):
        if self.raw_player is None:
            return
        previous = self.player
        self.player = dict(self.raw_player)
        if self.policy.keep_initial_bonus:
            if self.power_baseline is None:
                self.power_baseline = self.player['bonus']
                if self.run_state is not None:
                    self.run_state['power_baseline'] = self.power_baseline
            self.player['bonus'] = self.power_baseline
        if previous is not None and previous != self.player:
            self.rejected.clear()

    def room_key(self, row):
        info = self.policy.info(row)
        return (room_id(row['roomId']), int(info['level_id']),
                int(row['rpgGameDifficultyId']), int(row['multipleId']))

    def _exclude_target(self):
        if self.target is not None:
            key = self.room_key(self.target)
            if key not in self.skipped_rooms:
                self.skipped_rooms.add(key)

    def observe_manual_return(self):
        with self.lock:
            if self.running and self.phase == 'occupied':
                self._exclude_target()

    def _clear_peer_snapshot(self):
        self.peer_levels = self.peer_vips = self.peer_snapshot_at = self.alone_since = None

    def update_peer_levels(self, levels, now, *, activity=None, vips=None):
        with self.lock:
            if type(activity) is int and activity >= 0:
                if self.peer_activity is not None and activity != self.peer_activity:
                    self.alone_since = None
                self.peer_activity = activity
            if (self.peer_snapshot_at is None or now - self.peer_snapshot_at > 3
                    or levels is None or levels):
                self.alone_since = None
            if (not isinstance(levels, list) or any(
                    value is not None and (type(value) is not int or value < 1) for value in levels)):
                self._clear_peer_snapshot()
                return
            self.peer_levels, self.peer_snapshot_at = list(levels), now
            self.peer_vips = (list(vips) if isinstance(vips, list) and len(vips) == len(levels)
                              and all(v is None or type(v) is int and 0 <= v <= MAX_VIP_LEVEL
                                      for v in vips) else None)
            if not self.battle_loaded and self.running and self.phase == 'occupied' and not self.ended:
                self.status = f'Unity 战斗已就绪：{self.target_name()}；等待本局自然结算'
            self.battle_loaded = True
            if not levels and self.alone_since is None:
                self.alone_since = now

    def update_leader(self, leader, now):
        with self.lock:
            if (not isinstance(leader, Mapping) or type(leader.get('id')) is not int or leader['id'] <= 0
                    or type(leader.get('deaths')) is not int or leader['deaths'] < 0):
                self.leader_id = self.leader_deaths = self.leader_snapshot_at = None
                return
            self.leader_id, self.leader_deaths = leader['id'], leader['deaths']
            self.leader_snapshot_at = now

    def room_stay_seconds(self, room=None):
        if self.chapter_minutes:
            if room is None:
                room = self.joined_room or self.target
            info = self.policy.info(room) if room is not None else None
            if info is not None and info['chapter_id'] in self.chapter_minutes:
                return self.chapter_minutes[info['chapter_id']] * 60
        return self.stay_seconds

    def loading_expired(self, now, timeout=20):
        with self.lock:
            return (self.running and self.phase == 'occupied' and self.entered_at is not None
                    and not self.battle_loaded and now - self.entered_at >= min(timeout, self.room_stay_seconds()))

    def recover_loading(self, now, *, battle_exists, timeout=20):
        with self.lock:
            if not self.loading_expired(now, timeout):
                return None
            reason = '进房后未确认加载完成，已达到加载等待时限'
            if battle_exists:
                return self._begin_exit(now, reason, skip_room=True)
            if self.target is not None:
                self._exclude_target()
            self.entered_at = None
            self.phase = 'leaving_team'
            self.joined_room = self.battle_start_target = None
            self.status = reason + '；战斗端未启动，正在退队'
            return None

    def _begin_exit(self, now, reason, *, skip_room=False):
        if skip_room and self.target is not None:
            self._exclude_target()
        abandoning = self.battle_started and not self.ended and not self.returned
        self.phase = 'exiting'
        self.entered_at = None
        self.returned = self.returned if self.ended else self.battle_return_pending
        self.pending = ('return_to_lobby', now + 30)
        note = '（本局将被放弃，服务器不会结算本局奖励）' if abandoning else ''
        self.status = reason + note + '，正在正常退出战斗返回大厅'
        return 'battle', 'return_to_lobby', []

    def _returned_from_battle(self):
        if self.phase in ('exiting', 'leaving_team'):
            return  # Native return and team leave require their own confirmations.
        if self.battle_started and self.returned and self.ended:
            self._remember_returned_report()
            self.battle_return_pending = True
            self.phase = 'idle'
            self.player = self.raw_player = None
            self.quota_wait_started = self.clock()
            self.rejected.clear()
            self.battle_started = self.returned = self.ended = False
            self.entered_at = None
            self.battle_start_target = None
            self._clear_peer_snapshot()
            self.status = '已结束战斗，等待刷新挑战次数后继续'
            if self.settlement:
                self.status += '；' + self.settlement
            self.battle_returned_at = self.quota_wait_started

    @property
    def reused_room(self):
        return (self.joined_room is not None
                and self.room_visits.get(self.joined_room['roomId'], 0) > 1)

    def _remember_returned_report(self):
        if self.battle_return_pending:
            return
        self.account_reply_seen = self.postbattle_refresh_complete = False
        self._returned_account = self._known_account()
        room = self.joined_room or self.battle_start_target
        if room is not None:
            stage_name = self.policy.stage_name(self.policy.info(room))
            account = self.identity, self.report_shard
            self._returned_report = room['roomId'], self.settlement, set(self._report_fingerprints), stage_name, account

    def _known_account(self):
        uid = _account_number((self.raw_player or {}).get('uid'))
        if uid is None and self._rift_identity_profile is not None and self._rift_identity_profile[1] == self.identity:
            uid = self._rift_identity_profile[0]
        return self.identity, self.report_shard, uid

    def _remember_team_owner_identity(self, team):
        if self.report_shard is not None:
            return  # Keep the identity established by a full lobby login.
        owner = team.get('owner')
        uid = (self.raw_player or {}).get('uid')
        if not isinstance(owner, Mapping) or type(uid) not in (int, float) or _account_number(uid) is None:
            return
        owner_uid, global_id = owner.get('uid'), owner.get('gCid')
        if type(owner_uid) not in (int, float) or owner_uid != uid or type(global_id) not in (int, float):
            return
        global_id = _account_number(global_id)
        if global_id is None:
            return
        # UserIdUtil.generateGCid uses the operator, login shard and character in this order.
        operator, local_id = divmod(global_id, 1_000_000_000_000)
        shard, character = divmod(local_id, 100_000_000)
        if character and self.identity in (None, character):
            self.identity, self.report_shard = character, (shard, operator)

    @property
    def rift_identity_profile(self):
        with self.lock:
            uid = _account_number((self.raw_player or {}).get('uid'))
            if uid is not None and self.identity is not None and (uid, self.identity) == self._rift_identity_profile:
                return self._rift_identity_profile
            return None

    def confirm_rift_report_shard(self, profile, bean):
        with self.lock:
            if (not self.running or self.phase not in ('idle', 'restoring_team') or self.pending is not None
                    or self.report_shard is not None or profile is None or self.rift_identity_profile != profile
                    or not isinstance(bean, Mapping)):
                return False
            values = [bean.get(key) for key in ('operatorId', 'loginId', 'charId')]
            if any(type(value) not in (int, float) for value in values):
                return False
            operator, shard, character = (_account_number(value, minimum=0) for value in values)
            if (operator is None or shard is None or shard >= 10**4 or character != profile[1]
                    or not 0 < character < 10**8 or operator * 10**12 + shard * 10**8 + character >= 2**53):
                return False
            self.report_shard = shard, operator
            return True

    def _settlement_text(self, data, stage_name='', *, account=None):
        """Read the server's own battle report; rewards are granted there, never requested."""
        try:
            rows = array(data.get('userReportList') or {}) if isinstance(data, Mapping) else []
        except ValueError:
            rows = []
        reports = [row for row in rows if isinstance(row, Mapping)]
        if not reports:
            return ''
        title = f'{stage_name} · 本局结算：' if stage_name else '本局结算：'
        eligible = sum(row.get('canGetAward') is True for row in reports)
        identity, report_shard = (self.identity, self.report_shard) if account is None else account
        identity = _account_number(identity)
        matches = []
        for row in reports:
            if identity is None or _account_number(row.get('characterId')) != identity:
                continue
            shard = tuple(_account_number(row.get(key, 0), minimum=0) for key in ('dId', 'operatorId'))
            if shard == (0, 0) or shard == report_shard:
                matches.append(row)
        if len(matches) != 1:
            summary = f'{title}{len(reports)} 人参战'
            if any('canGetAward' in row for row in reports):
                summary += f'，{eligible} 人符合奖励条件'
            return summary + '；本账号奖励未确认（无法匹配本人战报）'
        mine = matches[0]
        if mine.get('canGetAward') is False:
            return title + '未获得奖励（服务器判定不满足结算条件）'
        if mine.get('canGetAward') is not True:
            return title + '奖励未确认（本人战报未提供奖励资格）'
        award = mine.get('rpgUserReport')
        award = award if isinstance(award, Mapping) else {}
        parts = []
        for key, label in (('exp', '经验'), ('silver', '银币')):
            value = award.get(key)
            if type(value) in (int, float) and math.isfinite(value) and value > 0:
                parts.append(f'{label} +{int(value)}')
        pack = _account_number(award.get('packId'))
        if pack is not None:
            parts.append(f'礼包 #{pack}')
        drop_rows = 0
        for key in ('dropItemList', 'dropItemBeanList'):
            try:
                drops = array(award.get(key) or [])
            except ValueError:
                continue
            drop_rows += sum(isinstance(item, Mapping) and _account_number(item.get('tid')) is not None
                             and _account_number(item.get('num')) is not None for item in drops)
        if drop_rows:
            parts.append(f'掉落战报 {drop_rows} 条')
        multiple = award.get('multipleRwd')
        if parts and type(multiple) in (int, float) and math.isfinite(multiple) and multiple > 1:
            parts.append(f'奖励 ×{int(multiple)}')
        if not parts and all(type(award.get(key)) in (int, float) and award[key] == 0
                             for key in ('exp', 'silver', 'packId')):
            return title + '战报显示银币和经验均为 0，未列出礼包或掉落'
        return title + ('、'.join(parts) if parts else '奖励未确认（战报未提供奖励数量）')

    def _receive_battle_end(self, data):
        active = self.phase in ('occupied', 'exiting')
        room = self.joined_room or self.battle_start_target
        current_room = (room or {}).get('roomId')
        fingerprint = None
        if isinstance(data, Mapping) and 'roomId' in data:
            try:
                reported_room = room_id(data['roomId'])
            except ValueError:
                return
            if self.room_visits.get(reported_room, 0) > 1:
                return  # This report has no round ID that identifies a visit to the same room.
            try:
                fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode('utf-8')).digest()
            except (TypeError, ValueError, RecursionError):
                pass  # A report can still carry a valid room and reward without a stable representation.
            if self._returned_report is not None and reported_room == self._returned_report[0]:
                _, previous, fingerprints, stage_name, account = self._returned_report
                if fingerprint in fingerprints:
                    return
                if (not active or reported_room != current_room
                        or not (self.battle_started or self.battle_loaded or self.battle_start_target is not None)):
                    if fingerprint is not None:
                        fingerprints.add(fingerprint)
                    summary = self._settlement_text(data, stage_name, account=account)
                    if summary and summary != previous:
                        self._returned_report = reported_room, summary, fingerprints, stage_name, account
                        if not active:
                            self.settlement = summary
                        self.notify('late_settlement', {'room_id': reported_room, 'message': summary})
                    return
            if reported_room != current_room and (current_room is not None or self.policy.require_report_room_id):
                return
        elif self.policy.require_report_room_id:
            return
        if not active:
            return
        if fingerprint is not None:
            self._report_fingerprints.add(fingerprint)
        summary = self._settlement_text(data, self.policy.stage_name(self.policy.info(room)))
        if self.ended and self.settlement and not summary:
            return
        self.ended = True
        self.settlement = summary
        self.entered_at = None
        self.status = '战斗已结束，等待战斗端关闭并刷新挑战次数'
        if self.settlement:
            self.status += '；' + self.settlement
        self._returned_from_battle()

    def confirm_battle_process_end(self):
        """A previously bound process ended. The temporary team can be reused."""
        with self.lock:
            if (self.phase == 'occupied' or self.battle_return_pending) and self.pending is None:
                self._ready_for_next_room()

    def confirm_exit_process(self):
        with self.lock:
            if self.phase == 'exiting':
                self._ready_for_next_room()

    def _ready_for_next_room(self):
        # Refresh the same RPG stream before another result-only join callback
        # can be applied to a new room after a battle with a missing reply.
        self._remember_returned_report()
        self.join_sync_pending = self.join_ack_missing
        self.pending = None
        self.phase = 'idle'
        self.battle_loaded = self.battle_return_pending = False
        self.battle_process_seen = False
        self.join_ack_missing = False
        self.battle_started = self.returned = self.ended = False
        self.entered_at = None
        self.joined_room = self.battle_start_target = None
        self._clear_peer_snapshot()
        self.player = self.raw_player = None
        self.battle_returned_at = self.quota_wait_started = self.clock()
        self.rejected.clear()
        reuse = '保留队伍，' if self.team_known and self.team is not None else ''
        self.status = f'战斗端已退出，{reuse}等待刷新挑战次数后继续'
        if self.settlement:
            self.status += '；' + self.settlement

    @property
    def reusing_battle_team(self):
        with self.lock:
            return (self.phase == 'idle' and self.battle_returned_at is not None
                    and not self.battle_return_pending and self.team_known and self.team is not None)

    def _set_pending(self, now, role, name, params):
        self.pending = (name, now + ROOM_ACK_SECONDS)
        if name in JOIN_REQUESTS:
            # Three read-only channel checks share the same sixty-second budget.
            self.pending = (name, now + ROOM_ACK_SECONDS - JOIN_CHECKS * JOIN_CHECK_SECONDS)
            self.phase = 'joining'
            self.join_checks = 0
        self.status = ('正在退队并返回冒险大厅' if name == 'leaveRpgTeam' else
                       '正在准备冒险队伍' if 'Team' in name else f'正在加入：{self.target_name()}')
        return role, name, params

    def _accept_join(self, now):
        self.pending = None
        self.phase = 'occupied'
        self.entered_at = now
        self.joined_room = self.target
        if self.policy.rotate_room_ids and self.joined_room is not None:
            rid = self.joined_room['roomId']
            self.room_visits[rid] = self.room_visits.get(rid, 0) + 1
            self.last_joined_room_id = rid
        self.battle_loaded = self.battle_return_pending = self.battle_process_seen = False
        self.join_ack_missing = False
        self.battle_returned_at = None
        self._returned_account = None
        self.leader_id = self.leader_deaths = self.leader_snapshot_at = None
        self._clear_peer_snapshot()
        self.battle_started = self.returned = self.ended = False
        self.settlement = ''
        self._report_fingerprints.clear()

    def _accept_rpg_idle(self):
        self.team_known = True
        self.team = self.pending = self.target = None
        self.joined_room = self.battle_start_target = None
        self.phase = 'idle'

    def confirm_join_from_battle(self, pending, now):
        with self.lock:
            if not self.running or self.pending is not pending:
                return
            self._accept_join(self.entered_at if self.entered_at is not None else now)
            self.battle_started = self.battle_process_seen = True
            self.join_ack_missing = True
            self.status = '已检测到当前大厅的 Unity 战斗，等待本局结束或服务器补发进房确认'

    def target_name(self):
        if self.target is None:
            return ''
        info = self.policy.info(self.target)
        multiple = self.policy.multiple(self.target, info)
        label = info.get('difficulty_name', {1: '普通', 2: '困难', 3: '噩梦', 6: '专家', 9: '飞升'}.get(info['difficulty_type'], ''))
        if info.get('map_type') == 27:
            label += f' X{multiple.get("multipleCost", 1)}'
        elif info['difficulty_type'] == 6:
            label += str(multiple['ordinal'])
        return f'{self.policy.stage_name(info)} · {label}'

    def _no_room_candidates(self):
        self.status = '暂无有次数且符合条件的房间，等待更新'

    def wait_for_postbattle_team(self, now):
        with self.lock:
            if (not self.running or self.phase not in ('idle', 'restoring_team')
                    or self.battle_returned_at is None or self.battle_return_pending or self.joined_room is not None
                    or self.pending is None
                    or self.pending[0] not in TEAM_PREPARATION_REQUESTS):
                return False
            if now < self.pending[1]:
                self.status = '返厅后的冒险队伍尚未确认，持续等待服务器回执（最多 60 秒）；不会重复组队'
                return True
            # Keep ownership of the in-flight request; never resend it as a retry.
            self.phase, self.running = 'uncertain', False
            self.status = '返厅后的冒险队伍确认超时（60 秒），已停止；未重复组队'
            return True

    def next_request(self, now, *, allow_join=True):
        with self.lock:
            if not self.running or (self.phase == 'idle' and self.battle_return_pending):
                return None
            if self.join_sync_pending:
                self.status = '战斗端已退出，正在同步冒险频道后继续找房'
                return None
            if self.pending:
                if (self.pending[0] in JOIN_REQUESTS
                        and now >= self.pending[1] + (JOIN_CHECKS - self.join_checks) * JOIN_CHECK_SECONDS):
                    self.phase, self.running = 'uncertain', False
                    self.status = f'进房结果仍未确认，已核查 {self.join_checks} 次；60 秒确认时限已到，未重发进房'
                    return None
                if now >= self.pending[1]:
                    if self.pending[0] in JOIN_REQUESTS:
                        if self.join_checks < JOIN_CHECKS:
                            self.join_checks += 1
                            self.pending = (self.pending[0], self.pending[1] + JOIN_CHECK_SECONDS)
                            self.status = f'等待进房确认，正在核查冒险频道（{self.join_checks}/{JOIN_CHECKS}）'
                            return 'rpg', 'getRpgRoomList', []
                        self.phase, self.running = 'uncertain', False
                        self.status = f'进房结果仍未确认，已在当前频道核查 {JOIN_CHECKS} 次；已停止自动进房，请检查当前大厅'
                        return None
                    self.phase, self.running = 'uncertain', False
                    operation = '退出' if self.pending[0] in ('return_to_lobby', 'leaveRpgTeam') else '进房或组队'
                    self.status = f'{operation}结果未确认，已停止，未重发；请退出冒险频道再重新进入'
                return None
            if self.phase in ('occupied', 'uncertain'):
                if self.phase == 'occupied' and self.entered_at is not None:
                    if (self.leader_snapshot_at is not None and now - self.leader_snapshot_at <= 3
                            and self.leader_deaths > 5):
                        return self._begin_exit(now, '当前第一名死亡次数超过 5 次', skip_room=True)
                    if self.leader_snapshot_at is not None and now - self.leader_snapshot_at > 3:
                        self.leader_id = self.leader_deaths = self.leader_snapshot_at = None
                    if self.peer_snapshot_at is not None and now - self.peer_snapshot_at > 3:
                        self._clear_peer_snapshot()
                        self.leader_id = self.leader_deaths = self.leader_snapshot_at = None
                    if self.peer_level_enabled and self.peer_levels and all(
                            level is not None and level < self.min_peer_level for level in self.peer_levels):
                        return self._begin_exit(now, f'其他玩家冒险等级全部低于 {self.min_peer_level} 级', skip_room=True)
                    if (self.peer_vip_enabled and self.peer_vips and all(v is not None for v in self.peer_vips)
                            and max(self.peer_vips) < self.min_peer_vip):
                        return self._begin_exit(now, f'其他玩家最高 VIP 低于 VIP{self.min_peer_vip}', skip_room=True)
                    if self.alone_since is not None and now - self.alone_since > 10:
                        return self._begin_exit(now, '只剩自己且已连续等待超过 10 秒无人加入', skip_room=True)
                    if now - self.entered_at >= self.room_stay_seconds():
                        # 停留时限是硬上限：到点就走，不为一局未结束的战斗继续等。
                        return self._begin_exit(now, '已达到停留时限')
                return None
            if self.phase == 'leaving_team':
                return self._set_pending(now, 'rpg', 'leaveRpgTeam', [])
            if not self.rooms_ready or self.player is None or self.guild is None:
                missing = []
                if not self.rooms_ready:
                    missing.append('房间数据')
                if self.player is None:
                    missing.append('战力和挑战次数')
                if self.guild is None:
                    missing.append('战队资料')
                self.status = '等待' + '、'.join(missing)
                return None
            if not self.team_known and self.team is not None:
                self.status = '冒险队伍资料尚未确认，等待服务器同步'
                return None
            candidates = self.policy.candidates(list(self.rooms.values()), self.chapters, self.player, self.guild)
            if self.difficulty_ids is not None:
                candidates = [row for row in candidates if row['rpgGameDifficultyId'] in self.difficulty_ids]
            candidates = [r for r in candidates if r['roomId'] not in self.rejected
                          and self.room_key(r) not in self.skipped_rooms]
            if not candidates:
                self._no_room_candidates()
                return None
            if self.policy.rotate_room_ids:
                self.target = min(candidates, key=lambda row: (row['roomId'] in self.room_visits,
                                                              row['roomId'] == self.last_joined_room_id))
            else:
                self.target = candidates[0]
            self.battle_start_target = None
            diff, multiple = self.target['rpgGameDifficultyId'], self.target['multipleId']
            if self.phase == 'restoring_team':
                method = 'changeMultipleRpgTeam' if multiple > 1 else 'changeRpgTeam'
                return self._set_pending(now, 'rpg', method, [diff, multiple] if multiple > 1 else [diff])
            if self.team is None:
                # Creating a team is server-checked (-2 means already in a team).
                # A fresh channel login callback is not emitted when reopening
                # an already connected channel. Wait for create success before joining.
                method = 'createMultipleRpgTeam' if multiple > 1 else 'createRpgTeam'
                return self._set_pending(now, 'rpg', method, [diff, multiple] if multiple > 1 else [diff])
            if self.team.get('rpgGameDifficultyId') != diff or self.team.get('multipleId') != multiple:
                method = 'changeMultipleRpgTeam' if multiple > 1 else 'changeRpgTeam'
                return self._set_pending(now, 'rpg', method, [diff, multiple] if multiple > 1 else [diff])
            if not allow_join:
                return None
            limited = any(self.target.get(k) for k in ('bonus', 'rpgLevel', 'isTeamMember', 'isFriend', 'isBlackList'))
            method = 'joinRpgRestrictionRoom' if limited else 'joinRpgRoom'
            return self._set_pending(now, 'rpg', method, [self.target['roomId'], ''])

    def receive(self, message):
        name = message.get('functionName')
        if not isinstance(name, str):
            return
        try:
            values = arguments(message)
        except ValueError:
            # 缺参数/序号不符的回包只丢这一条：bridge 会把任何逃出去的异常记成
            # 插件失败并停掉整个挂机，而单条推送的格式错误不该有那个后果。
            return
        with self.lock:
            closing_battle = self.phase in ('exiting', 'leaving_team') or self.join_timeout_leave is not None
            between_battles = self.battle_returned_at is not None and self.phase in ('idle', 'restoring_team', 'joining')
            if closing_battle or between_battles:
                # Late battle/channel snapshots cannot acknowledge an in-flight
                # native return or team leave, nor start another round's timer.
                if closing_battle and name in ('callBackStartRpgGame', 'callbackEnterRpgServerSuccess'):
                    return
                if name == 'callbackRpgUserChangeInGameServer' and values[0] is True:
                    return
                if name == 'callbackRpgTeamChangeStatus' and values[0] == 3:
                    return
            if name == 'callbackGetRpgRoomList':
                rooms = array(values[0])
                self.rooms = {room_id(r['roomId']): dict(r, roomId=room_id(r['roomId'])) for r in rooms}
                self.rooms_ready = True
                self.join_sync_pending = False
            elif name == 'callbackAddRpgRoom':
                # A late attachment may receive only live additions, with no
                # initial snapshot reply. Each addition contains a complete room.
                row = values[0]
                self.rooms[room_id(row['roomId'])] = dict(row, roomId=room_id(row['roomId']))
                self.rooms_ready = True
            elif name == 'callbackDeleteRpgRoom':
                self.rooms.pop(room_id(values[0]), None)
            elif name == 'callbackUpdateRpgRoom':
                row = values[0]
                cached = self.rooms.get(room_id(row['roomId']))
                if cached is not None:
                    for field in ('rpgGameDifficultyId', 'capacity', 'currentUserCount', 'roomStatus'):
                        cached[field] = row[field]
            elif name == 'callbackGetClientRpgUserInfo':
                self.account_reply_seen = True
                data = values[0] if values else None
                bean = data.get('rpgBean') if isinstance(data, Mapping) else None
                if (not isinstance(bean, Mapping)
                        or not isinstance(bean.get('challengeNumRecord'), Mapping)
                        or any(type(bean.get(key)) not in (int, float)
                               or not math.isfinite(bean[key]) or bean[key] < 0
                               for key in ('bonus', 'lv'))):
                    return
                raw_player = dict(bean)
                raw_player.update((key, data.get(key)) for key in self.policy.profile_fields)
                raw_player['active_nodes'] = [int(node) for node in
                    array(values[0].get('rpgLevelTelnetNodeList') or [])]
                raw_player['completed'] = array(values[0].get('rpgCompletedGameDifficultyIdArray') or [])
                self.raw_player = raw_player
                self._refresh_player()
                self.quota_wait_started = None
                scuffle = data.get('kingScuffleBean')
                self._rift_identity_profile = None
                if not isinstance(scuffle, Mapping):
                    return
                # A profile read can recover the local character after a late attach.
                # Its RPG user ID differs from the report's character ID.
                uid = _account_number(bean.get('uid'))
                character = _account_number(scuffle.get('charId'))
                if uid is not None and character is not None and uid == _account_number(scuffle.get('uid')):
                    self._rift_identity_profile = uid, character
                    if self.identity is None:
                        self.identity = character
            elif name in ('callBackGetUserDataByLogin', 'callBackLoginSuccess'):
                data = values[0] if values else None
                self._rift_identity_profile = None
                if not isinstance(data, Mapping):
                    return
                identity = _account_number(data.get('characterId'))
                reporter = data.get('pluginReporter')
                operator = data.get('operatorId', reporter.get('operatorId') if isinstance(reporter, Mapping) else None)
                shard = _account_number(data.get('loginId'), minimum=0), _account_number(operator, minimum=0)
                if identity and self.run_state is not None:
                    previous_identity = self.run_state.get('identity')
                    if previous_identity is not None and identity != previous_identity:
                        self.power_baseline = None
                        self.run_state.pop('power_baseline', None)
                        self.player = self.raw_player = None
                    self.run_state['identity'] = identity
                if self.identity is not None and identity != self.identity:
                    self.invalidate('登录账号已变化，请重新开始插件')
                    self.running = False
                self.identity = identity
                self.report_shard = shard if identity is not None and None not in shard else None
                if 'teamId' in data and data['teamId'] in (None, 0, '0', ''):
                    self.guild = ''
            elif name == 'onGetTeamInfo':
                self.guild = str(values[0].get('name') or '') if values[0] is not None else ''
            elif name == 'callbackEnterRpgServerSuccess':
                if values[0] is False:
                    # This idle snapshot has no round ID and can belong to the previous visit.
                    if self.reused_room:
                        return
                    if (self.keep_join_on_idle and self.phase != 'uncertain'
                            and self.pending is not None and self.pending[0] in JOIN_REQUESTS):
                        return
                    if (between_battles and self.phase == 'joining' and self.target is not None
                            and self.target['roomId'] in self.room_visits):
                        return
                    self._accept_rpg_idle()
                else:
                    self.team_known = False
                    self.phase = 'occupied'
                    if self.entered_at is None:
                        # The client was already inside an adventure game when the
                        # plugin attached: count the stay time and the settlement
                        # wait from now instead of restarting the whole pipeline.
                        self.entered_at = self.clock()
                        self.battle_started = True
                        self.battle_loaded = False
                        self.status = '检测到已在冒险对局中，从当前进度继续挂机；等待本局自然结算'
                    else:
                        self.status = '存在尚未结束的对局，等待游戏中的重连处理'
            elif name == 'callbackJoinRpgTeam':
                if values[0] >= 0 and isinstance(values[1], Mapping):
                    self.team = dict(values[1])
                    self.team_known = True
                    if type(values[0]) is int and values[0] == 1:
                        self._remember_team_owner_identity(self.team)
            elif name == 'callbackCreateRpgTeam':
                creating = self.pending and self.pending[0] in ('createRpgTeam', 'createMultipleRpgTeam')
                if values[0] >= 0 and isinstance(values[1], Mapping):
                    self.team = dict(values[1])
                    self.team_known = True
                    if creating and type(values[0]) is int:
                        self._remember_team_owner_identity(self.team)
                if creating:
                    self.pending = None
                    if self.phase == 'uncertain':
                        self.phase = 'idle'
                    if values[0] == -2:
                        # The server knows an existing temporary team. Confirm its
                        # difficulty through the normal change ACK before joining.
                        self.team = None
                        self.team_known = False
                        self.phase = 'restoring_team'
                        self.status = '检测到已有冒险队伍，正在同步队伍难度后加入房间'
                    elif values[0] < 0:
                        self.running = False
                        self.status = f'组队失败（{values[0]}），已停止'
            elif name == 'callbackChangeRpgTeam':
                changing = self.pending and self.pending[0] in ('changeRpgTeam', 'changeMultipleRpgTeam')
                if values[0] >= 0 and (self.team is not None or changing):
                    if self.team is None:
                        self.team = {}
                    self.team.update(rpgGameDifficultyId=values[1], multipleId=values[2])
                    self.team_known = True
                if changing:
                    self.pending = None
                    if self.phase in ('uncertain', 'restoring_team'):
                        self.phase = 'idle'
                    if values[0] < 0 or self.team is None:
                        self.phase = 'idle'
                        self.running = False
                        self.status = f'调整队伍失败（{values[0]}），已停止'
            elif name == 'callbackJoinRpgRoom':
                if not values or not (type(values[0]) is int or
                                      type(values[0]) is float and values[0].is_integer()):
                    return
                if self.pending and self.pending[0] in JOIN_REQUESTS:
                    if values[0] == 1:
                        self._accept_join(self.clock())
                        self.status = f'服务器已接受进房：{self.target_name()}；等待 Unity 战斗端加载就绪'
                    else:
                        self.pending = None
                        self.phase = 'idle'
                        self.battle_start_target = None
                        self.rejected.add(self.target['roomId'])
                        self.status = f'服务器拒绝此房间（{values[0]}），寻找下一间'
                elif self.join_ack_missing and self.phase == 'occupied' and values[0] == 1:
                    self.join_ack_missing = False
                    self.status = f'服务器已确认当前进房：{self.target_name()}'
            elif name == 'callBackStartRpgGame':
                pending_join = self.pending is not None and self.pending[0] in JOIN_REQUESTS
                joined_target = self.phase == 'occupied' and self.joined_room is self.target
                if (values and self.running and self.target is not None and not self.returned and not self.ended
                        and (pending_join or joined_target)):
                    try:
                        started_room = room_id(values[0])
                    except ValueError:
                        pass
                    else:
                        previous_room = self._returned_report[0] if self._returned_report is not None else None
                        if started_room == self.target['roomId'] and (
                                not between_battles or previous_room is not None and started_room != previous_room):
                            self.battle_start_target = self.target
                if between_battles:
                    return  # Remember an exact early start without acknowledging the new join.
                if self.phase != 'exiting':
                    self.phase = 'occupied'
                self.battle_started = True
                if self.entered_at is None:
                    self.entered_at = self.clock()
            elif name == 'callbackRpgUserChangeInGameServer':
                if values[0] is True:
                    self.battle_started = True
                    if self.entered_at is None:
                        self.entered_at = self.clock()
                    if self.phase != 'exiting':
                        self.phase = 'occupied'
                elif values[0] is False and not self.reused_room and (self.battle_started or self.phase == 'exiting'):
                    self.returned = True
                self._returned_from_battle()
            elif name == 'callbackRpgTeamChangeStatus':
                if values[0] == 3:
                    if self.phase != 'exiting':
                        self.phase = 'occupied'
                elif values[0] == 0 and self.battle_started and not self.reused_room:
                    self.returned = True
                self._returned_from_battle()
            elif name == 'callBackBattleEnd':
                self._receive_battle_end(values[0] if values else None)
            elif name == 'callbackLeaveRpgTeam':
                if values:
                    return  # The server's leave acknowledgement has no arguments.
                if self.phase == 'exiting':
                    self.team = None
                    self.team_known = True
                    return
                leaving = self.pending and self.pending[0] == 'leaveRpgTeam'
                if self.phase != 'leaving_team' and not leaving:
                    return  # A late leave reply cannot discard the next room or its fresh quota.
                if leaving and self.join_timeout_leave is not None:
                    self.skipped_rooms.add(self.room_key(self.join_timeout_leave))
                    self.pending = self.team = None
                    self.phase = 'idle'
                    self.team_known = True
                    self.join_sync_pending = True
                    self.status = '已确认退队，正在刷新冒险房间列表后换房'
                    return
                if self._returned_account is None:
                    self._returned_account = self._known_account()
                self.team, self.team_known, self.player, self.raw_player = None, True, None, None
                self.account_reply_seen = self.postbattle_refresh_complete = False
                self.quota_wait_started = self.clock()
                self.pending = None
                self.phase = 'idle'
                self.battle_returned_at = self.quota_wait_started
                self.entered_at = None
                self.joined_room = self.battle_start_target = None
                self._clear_peer_snapshot()
                self.rejected.clear()
                self.status = '已退出队伍，等待刷新挑战次数后继续'

    def snapshot(self):
        with self.lock:
            stay_seconds = self.room_stay_seconds()
            remaining = (max(0, stay_seconds - (self.clock() - self.entered_at))
                         if self.entered_at is not None and self.battle_loaded else None)
            records = self.player.get('challengeNumRecord') if self.player is not None else None
            quota_key = (tuple((key, type(value), value) for key, value in records.items())
                         if isinstance(records, Mapping) else None)
            if self._quota_snapshot is None or quota_key != self._quota_snapshot[0]:
                self._quota_snapshot = quota_key, level_quota_rows(self.policy, self.player)
            return dict(running=self.running, status=self.status, phase=self.phase,
                        level_quotas=[dict(row) for row in self._quota_snapshot[1]],
                        battle_loaded=self.battle_loaded,
                        remaining_seconds=remaining, stay_minutes=stay_seconds / 60,
                        min_peer_level=self.min_peer_level,
                        peer_level_enabled=self.peer_level_enabled,
                        peer_vip_enabled=self.peer_vip_enabled, min_peer_vip=self.min_peer_vip,
                        room_count=len(self.rooms), rooms_ready=self.rooms_ready,
                        settlement=self.settlement)
