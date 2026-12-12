"""Narrow, click-free adventure RPC codec; optional Py3AMF stays decode-only."""
from collections.abc import Mapping
import re
import zlib

from .core_upgrade_catalog import CORE_LEVELS

MAX_FRAME = 16 * 1024 * 1024
WEEKLY_SEARCH_MODES = frozenset({147, 134, 6, 14, 3, 19, 15})
WEEKLY_SELF_RANK_ID = 2043001
# Keep a batch of 16-digit IDs below the bridge's 1024-byte native send limit.
ROOM_STATUS_BATCH_SIZE = 48
# A length up to 16 MiB starts with 0 or 1; the fifth byte is the compression flag.
_FRAME_PREFIX = re.compile(rb'[\x00\x01]...[\x00\x01]', re.DOTALL)
REQUESTS = {
    'getRpgRoomList': (), 'getClientRpgUserInfo': (), 'getTeamInfo': (),
    'createRpgTeam': (int,), 'createMultipleRpgTeam': (int, int),
    'changeRpgTeam': (int,), 'changeMultipleRpgTeam': (int, int),
    'joinRpgRoom': (str, str), 'joinRpgRestrictionRoom': (str, str),
    'leaveRpgTeam': (),
    # 客户端进房前会发这条：不使用极速/剧情战备武器，改用角色自己的装配。
    'notUsePlotWeapon': (int, int),   # 客户端实测发 [1, 1]，回包 [1]
    'kingScuffleStartAfk': (), 'kingScuffleStopAfk': (),
    # 月卡“领取福利”按钮 RpgMonthRewardPanel.onGiveBtn → ServersLogic.claimMonthlyCardPack()。
    'claimMonthlyCardPack': (),
    'getNewSignInInfo': (), 'newSignIn': (),
    'getMailList': (int,), 'readAndFetchAllMail': (),
    'getCustomAvailableActivityList': (list,), 'checkActivityLogicConditions': (int, list),
    'playActivityNew': (int, list),
    'completeTask': (int, bool),
    'getWeeklyActiveTask': (),
    # gainForFree → gainReward(1)：参数为免费选择类型，不是事件下标。
    'getRpgAdventureEvent': (), 'fetchRpgAdventureReward': (int,),
    'getHomelandBuildData': (), 'getGameCoolDownInfo': (), 'syncServerTime': (),
    'onUserEtherBeanInfo': (), 'onGiveTitaniumGift': (int,),
    'searchHomelandBox': (list,),
    'makeHomelandFormula': (int,), 'onGameCoolDownCompleted': (int,),
    'getForeverLandUserBean': (), 'getForeverLandPickBeans': (list,),
    'pickForeverLandItem': (int,),
    'raidRpgBattleField': (int, int, int), 'useStorageItem': (str, int),
    'getRpgArenaInfo': (), 'resetRpgArenaData': (int,),
    # 赛季权益卡池（星祈）：状态查询与抽奖，回包为 callbackGetStarPrayData / callbackDrawStarPray。
    'getStarPrayData': (int,), 'drawStarPray': (int, int, int),
    # 赛季权益（RpgVip）奖池抽一次：用道具兑换，回包为 callbackExchangeStorageItem。
    'exchangeStorageItem': (int, int), 'getFestivalVipBean': (int,),
    'getRoomChannel': (), 'getGlobalRoomChannel': (), 'channelAvaliable': (int,), 'roomList': (),
    'searchRoomListAllChannel': (int, int, int), 'refreshRoomStatus': (str,),
    'getReducedRankOverviewInfo': (int,),
    'getActivityDrawTasks': (),
    'getExpeditionTaskBeans': (), 'getUpgradeInfo': (str,),
    'queryExpeditionConditions': (list,), 'expediteTask': (int, int, list),
    'acquireExpeditionReward': (int,),
    'getRpgCoreSystemInfo': (), 'strengthCoreLv': (int, str, int),
    'updateRpgBody': (str,),
    'getFavoriteBean': (), 'activeFavorite': (int,),
}


def arguments(message):
    params = message.get('parameters')
    if params is None and message.get('functionName') in ('callbackLeaveRpgTeam', 'callbackLeaveChannelTeam'):
        return []  # This server callback has arity zero; a null vector is valid.
    if isinstance(params, Mapping):
        if set(params) != {str(i) for i in range(len(params))}:
            raise ValueError('协议参数序号无效')
        return [params[str(i)] for i in range(len(params))]
    if isinstance(params, (tuple, list)):
        return list(params)
    raise ValueError('协议参数缺失')


def _u29(value):
    if value < 0x80:
        return bytes([value])
    if value < 0x4000:
        return bytes([0x80 | value >> 7, value & 127])
    if value < 0x200000:
        return bytes([0x80 | value >> 14, 0x80 | value >> 7 & 127, value & 127])
    return bytes([0x80 | value >> 22, 0x80 | value >> 15 & 127, 0x80 | value >> 8 & 127, value & 255])


def _utf8(text):
    data = text.encode('utf-8')
    return _u29(len(data) * 2 + 1) + data


def encode_rpc(name, params):
    signature = ((int, int, str) if name == 'exchangeStorageItem' and len(params) == 3
                 else REQUESTS.get(name))
    if signature is None or len(params) != len(signature):
        raise ValueError('不支持的冒险请求')
    for value, kind in zip(params, signature):
        # AMF3 整数按 u29 编码，客户端普遍传 -1 表示“未选中/无效下标”。
        if type(value) is not kind or (kind is int and not -2**28 <= value < 2**29):
            raise ValueError('冒险请求参数无效')
    if name == 'resetRpgArenaData' and params != [18901]:
        raise ValueError('只允许初始化普通角斗场')
    if name.startswith('join') and (not params[0].isdigit() or params[1] != ''):
        raise ValueError('只允许加入无密码房间')
    if name == 'fetchRpgAdventureReward' and params != [1]:
        raise ValueError('只允许免费领取冒险日志（选择类型 1）')
    if name == 'getMailList' and params[0] < 0:
        raise ValueError('邮件列表起始位置无效')
    if name == 'getCustomAvailableActivityList':
        ids = params[0]
        if not 1 <= len(ids) <= 128 or any(type(value) is not int or not 0 < value < 2**28 for value in ids):
            raise ValueError('活动目录查询编号无效')
    if name == 'checkActivityLogicConditions' and (
            params[0] != 0 or len(params[1]) != 1 or type(params[1][0]) is not int or not 0 < params[1][0] < 2**28):
        raise ValueError('只允许查询单项每日活动条件')
    if name == 'playActivityNew' and (params[0] <= 0 or params[1]):
        raise ValueError('只允许领取无需选择的免费活动奖励')
    if name in ('makeHomelandFormula', 'onGameCoolDownCompleted') and params[0] <= 0:
        raise ValueError('配方或冷却组 ID 无效')
    if name == 'onGiveTitaniumGift' and params[0] < 0:
        raise ValueError('以钛果实下标无效')
    if name == 'searchHomelandBox':
        ids = params[0]
        if not 1 <= len(ids) <= 5 or any(type(key) is not str or not key.isascii() or not key.isdigit() or str(int(key)) != key or not 0 < int(key) < 2**53 for key in ids):
            raise ValueError('宝箱材料实例 ID 无效')
    if name == 'getForeverLandPickBeans':
        ids = params[0]
        if not 1 <= len(ids) <= 8 or len(set(ids)) != len(ids) or any(type(key) is not int or not 0 < key < 2**28 for key in ids):
            raise ValueError('采集点 ID 列表无效')
    if name == 'pickForeverLandItem' and params[0] <= 0:
        raise ValueError('采集点 ID 无效')
    if name == 'channelAvaliable' and params[0] <= 0:
        raise ValueError('普通频道 ID 无效')
    if name == 'searchRoomListAllChannel' and (params[0] not in WEEKLY_SEARCH_MODES or params[1:] != [0, 0]):
        raise ValueError('只允许按已核实的周常玩法全区找房')
    if name == 'refreshRoomStatus':
        ids = params[0].split('|')
        if (not 1 <= len(ids) <= ROOM_STATUS_BATCH_SIZE or len(set(ids)) != len(ids)
                or any(not re.fullmatch(r'[1-9][0-9]{0,15}', key) or int(key) >= 2**53 for key in ids)):
            raise ValueError('房态查询仅接受以竖线分隔的有效房间编号')
    if name == 'getReducedRankOverviewInfo' and params != [WEEKLY_SELF_RANK_ID]:
        raise ValueError('仅接受已核实的本人榜单查询')
    if name == 'getUpgradeInfo' and params[0] not in ('gunSpiritExpedition', 'gunSpiritService'):
        raise ValueError('派遣升级系统名称无效')
    if name == 'queryExpeditionConditions' and (not 1 <= len(params[0]) <= 8
            or any(type(key) is not int or key <= 0 for key in params[0])
            or len(set(params[0])) != len(params[0])):
        raise ValueError('派遣条件查询关卡无效')
    if name == 'expediteTask':
        if (params[0] <= 0 or not 1 <= params[1] <= 100 or not 1 <= len(params[2]) <= 4
                or any(type(key) is not str or not key.isascii() or not key.isdigit()
                       or str(int(key)) != key or not 0 < int(key) < 2**53 for key in params[2])
                or len(set(params[2])) != len(params[2])):
            raise ValueError('派遣次数或枪灵实例 ID 无效')
    if name == 'acquireExpeditionReward' and params[0] <= 0:
        raise ValueError('派遣领取关卡无效')
    if name == 'strengthCoreLv':
        core_id, instance, count = params
        if (core_id not in CORE_LEVELS or not re.fullmatch(r'[1-9][0-9]{0,15}', instance)
                or int(instance) >= 2**53 or not 0 < count < 2**28):
            raise ValueError('核心升级参数无效')
    if name == 'getFestivalVipBean' and params[0] <= 0:
        raise ValueError('赛季权益活动编号无效')
    if name == 'exchangeStorageItem':
        item, count = params[:2]
        if len(params) == 3 and params[2] != '':
            raise ValueError('藏品合成只使用无附加参数的配方请求')
        if item <= 0 or not 1 <= count <= 100:
            raise ValueError('兑换道具或数量无效')
    if name == 'activeFavorite' and params[0] <= 0:
        raise ValueError('藏品编号无效')
    if name in ('getStarPrayData', 'drawStarPray') and params[0] <= 0:
        raise ValueError('星祈活动编号无效')
    if name == 'drawStarPray':
        activity, pool, tier = params
        if pool <= 0:
            raise ValueError('星祈卡池编号无效')
        if tier not in (1, 10):
            raise ValueError('星祈只允许抽一次或抽十次')
    if name == 'updateRpgBody' and params[0] != 'lv':
        raise ValueError('只允许已核实的普通超能强化')
    return _packet(name, params)


def encode_channel_entry():
    """Adventure channel initialization; unreachable through encode_rpc."""
    return _packet('getGameChannelServerInfo', ['rpg', None])


def encode_festival_entry():
    return _packet('getGameChannelServerInfo', ['festival', None])


def _packet(name, params):
    if name in ('fastJoinRoom', 'joinRoom', 'startGame', 'leaveRoom'):
        raise ValueError('周常房间请求已停用，等待验证客户端的 Unity 参战和结算流程')
    body = bytearray(b'\x0a\x2b')
    body += _utf8('common.net.APC') + _utf8('functionName') + _utf8('parameters')
    body += b'\x06' + _utf8(name)
    # ServersLogic.kingScuffleStartAfk passes null, not an empty Array.
    body += b'\x01' if name in ('kingScuffleStartAfk', 'getHomelandBuildData',
                               'getGameCoolDownInfo', 'syncServerTime',
                               'getRoomChannel', 'getGlobalRoomChannel', 'roomList',
                               'onUserEtherBeanInfo', 'getExpeditionTaskBeans', 'getFavoriteBean') else b'\x09' + _u29(len(params) * 2 + 1) + b'\x01'
    for value in params:
        if type(value) is list:
            body += b'\x09' + _u29(len(value) * 2 + 1) + b'\x01'
            for key in value:
                body += b'\x04' + _u29(key) if type(key) is int else b'\x06' + _utf8(key)
            continue
        body += (b'\x03' if value else b'\x02') if type(value) is bool else (
            b'\x01' if value is None else (b'\x06' + _utf8(value)) if isinstance(value, str) else b'\x04' + _u29(value))
    body += _utf8('isTrace') + b'\x03\x01'
    return (len(body) + 1).to_bytes(4, 'big') + b'\0' + body


class FrameStream:
    def __init__(self):
        self.buffer = bytearray()
        self.aligned = False

    def feed(self, data):
        import pyamf
        self.buffer.extend(data)
        if len(self.buffer) > MAX_FRAME + 4:
            raise ValueError('大厅数据超过上限')
        result, offset, pending_start = [], 0, None
        while len(self.buffer) - offset >= 5:
            if not self.aligned:
                match = _FRAME_PREFIX.search(self.buffer, offset)
                if match is None:
                    offset = len(self.buffer) - 4  # A partial header may straddle two chunks.
                    break
                offset = match.start()
            size = int.from_bytes(self.buffer[offset:offset + 4], 'big')
            flag = self.buffer[offset + 4]
            if not 2 <= size <= MAX_FRAME or flag not in (0, 1):
                if self.aligned:
                    raise ValueError('大厅消息分帧失效')
                offset += 1
                continue
            end = offset + size + 4
            if end > len(self.buffer):
                if self.aligned:
                    break
                if pending_start is None:
                    pending_start = offset
                offset += 1
                continue
            body = bytes(self.buffer[offset + 5:end])
            try:
                if flag:
                    decoder = zlib.decompressobj()
                    body = decoder.decompress(body, MAX_FRAME + 1)
                    if len(body) > MAX_FRAME or not decoder.eof or decoder.unused_data:
                        raise ValueError('压缩消息无效')
                objects = list(pyamf.decode(body, encoding=pyamf.AMF3))
                if len(objects) != 1 or not isinstance(objects[0], Mapping) or not isinstance(objects[0].get('functionName'), str):
                    raise ValueError('不是大厅 APC 消息')
            except Exception as exc:
                if self.aligned:
                    raise ValueError('大厅消息解码失败') from exc
                offset += 1
                continue
            result.append(objects[0])
            self.aligned, offset = True, end
            pending_start = None
        if not self.aligned and pending_start is not None:
            offset = pending_start
        del self.buffer[:offset]
        return result
