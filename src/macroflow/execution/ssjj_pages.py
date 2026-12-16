"""Native lobby hierarchy, separate from network-channel readiness and image pages."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import lru_cache
import gzip
import json
from pathlib import Path
import time

from .air_lobby_memory import AirMemoryError, AirObjects, ReadOnlyAirProcess, discover, slot_layout


class SceneChanged(AirMemoryError):
    pass


# Literal id2uiDic entries and corresponding registered classes in the pinned ABC.
# No action within these systems is performed: only entry and reviewed Back.
CAMP_TARGETS = {
    'weapon': (3, '武器工坊', 'RpgWeapon'),
    'weapon2': (7, '改装车间', 'RpgWeapon2'),
    'armor': (1, '改造工坊', 'RpgArmor'),
    'bar': (9, '酒吧', 'RpgBar'),
    'awaken': (10, '实验室', 'RpgAwaken'),
    'college': (11, '佣兵学院', 'RpgRoleCollege'),
    'role_equip': (16, '佣兵装备', 'RpgRoleGalaxySuit'),
    'dragoon': (14, '龙骑兵', 'RpgDragoonSystemView'),
}
CAMP_PAGES = {'weapon':0,'weapon2':0,'armor':1,'college':1,'role_equip':1,'dragoon':1,'bar':2,'awaken':2}
BATTLE_TARGETS = {'forever_land':(18,'永恒之境'), 'trial_tower':(20,'试炼之塔'),
                  'zoom':(15,'极速挑战')}
ROOT_TARGETS = {
    'hall':('HallModePanel','gameHallBtn','游戏大厅',(.43,0,.56,.06)),
    'store':('NewShopPanel','mallBtn','游戏商城',(.77,0,.90,.06)),
    'warehouse':('NewStorageSubView','storageBtn','个人仓库',(.89,0,1.0,.06)),
}


@dataclass(frozen=True)
class SceneState:
    mode: str | None
    view: str | None
    mediator: str | None
    scene: str | None
    submap: str | None = None
    overlays: tuple[str, ...] = ()
    switch_limited: bool = False
    root_view: str | None = None
    requested_ui: str | None = None
    camp_page: int | None = None
    camp_entries: tuple[int, ...] = ()


def identify_page(state):
    if state.overlays:
        if state.overlays == ('TrialTowerPanel',):
            return 'trial_tower'
        return 'popup:' + state.overlays[-1]
    if state.mode == 'hall_mode' and state.view == 'HallModePanel' and state.mediator == 'HallModeMediator':
        return 'hall'
    for key,(cls,_button,_label,_region) in ROOT_TARGETS.items():
        if key != 'hall' and state.root_view == cls:
            return key
    if state.mode == 'rpg_mode':
        if state.view != 'RpgView' or state.mediator != 'RpgMediator' or not state.scene:
            return 'transition'
        if state.scene == 'RpgMapLobby':
            return 'map:' + state.submap if state.submap else 'battle'
        camp = next((key for key, (_id, _label, cls) in CAMP_TARGETS.items() if cls == state.scene), None)
        if camp:
            return camp
        return {'NewPlayerFastScene': 'adventure_guide', 'RpgMainLineSelect': 'mainline_select',
                'RpgMainLineScene': 'mainline', 'RpgCamp': 'camp',
                'RpgTeamCamp': 'team_camp',
                'ForeverLandScene':'forever_land','RpgZoom':'zoom'}.get(state.scene, 'rpg:' + state.scene)
    return 'view:' + state.view if state.view else 'unknown'


def route_step(state, target):
    if target not in {'adventure', 'battle', 'mainline', 'camp', 'team_camp', *CAMP_TARGETS, *BATTLE_TARGETS, *ROOT_TARGETS}:
        raise ValueError('尚未实测该导航目的地；请用 game-page catalog 查看可用目标')
    if state.switch_limited:
        raise SceneChanged('客户端正在限制页面切换，未发送输入')
    if state.overlays:
        if state.overlays == ('TrialTowerPanel',):
            return None if target == 'trial_tower' else 'trial_close'
        if state.overlays == ('ActivityPanel',):
            return 'close_activity'
        raise SceneChanged('当前有未授权自动关闭的弹窗，未点击底下的页面')
    page = identify_page(state)
    if page == target or target == 'adventure' and state.mode == 'rpg_mode' and page != 'transition':
        return None
    if target in ROOT_TARGETS:
        return 'top_' + target
    if page in {'store','warehouse'}:
        return 'top_hall'
    if page == 'hall':
        return 'enter_adventure'
    if page == 'forever_land':
        return 'forever_back'
    if page == 'zoom':
        return 'zoom_back'
    if target in BATTLE_TARGETS:
        if page == 'battle':
            return 'battle_entry_' + target
        target = 'battle'
    if page in CAMP_TARGETS:
        return 'camp_back'
    if page == 'camp' and target in CAMP_TARGETS:
        if CAMP_TARGETS[target][0] in state.camp_entries:
            return 'camp_entry_' + target
        if state.camp_page == CAMP_PAGES[target]:
            raise SceneChanged('目标不在当前客户端营地配置中，不猜测旧版入口')
        return 'camp_prev' if state.camp_page is not None and state.camp_page > CAMP_PAGES[target] else 'camp_next'
    if target in CAMP_TARGETS:
        target = 'camp'
    if page in {'battle','camp','team_camp'}:
        if target in {'camp','team_camp'}:
            return 'tab_' + target
        if page != 'battle' and target in {'battle','mainline'}:
            return 'tab_battle'
    if page == 'adventure_guide':
        return 'guide_back'
    if page == 'battle' and target == 'mainline':
        return 'open_mainline'
    if page == 'mainline_select' and target == 'mainline':
        return 'select_mainline'
    if page == 'mainline' and target in {'battle','camp','team_camp'}:
        return 'mainline_back'
    raise SceneChanged(f'当前页面 {page} 尚无已验证的安全返回路径，未猜测点击')


@lru_cache(maxsize=1)
def load_profile():
    profile = json.loads(gzip.decompress(Path(__file__).with_name('ssjj_pages_profile.json.gz').read_bytes()))
    if profile.get('schema') != 1 or profile.get('architecture') != 'ia32':
        raise AirMemoryError('页面配置版本无效')
    return profile


class LobbyPages:
    """One exact existing lobby. Use off the GUI thread and close the read handle."""
    def __init__(self, memory, objects, profile):
        self.memory, self.objects, self.profile = memory, objects, profile
        self._main_type = objects.traits(objects.main)
        self._popup_type = objects.traits(objects.popup)

    @classmethod
    def connect(cls, pid=None, *, stopped=lambda: False, report=lambda *_args, **_kw: None):
        from .adventure_recovery import game_processes

        if pid is None:
            lobbies = game_processes({'airlobbypreloader.exe'})
            if len(lobbies) != 1:
                raise AirMemoryError('需要且只能有一个现开游戏大厅；不会启动或重启游戏')
            pid = lobbies[0].pid
        begin = time.monotonic()
        report('page_discovery_started', pid=int(pid), method='read_process_memory')
        memory = ReadOnlyAirProcess(pid, stopped=stopped)
        try:
            profile = load_profile()
            main, popup = discover(memory, profile)
            objects = AirObjects(memory, profile, main, popup)
            session = cls(memory, objects, profile)
            session.observe()
            report('page_discovery_verified', pid=int(pid), elapsed_ms=round((time.monotonic()-begin)*1000),
                   abc_sha256=profile['abc_sha256'], injected=False)
            return session
        except BaseException:
            memory.close()
            raise

    def close(self):
        self.memory.close()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def _sample(self):
        o = self.objects
        if o.traits(o.main) != self._main_type or o.traits(o.popup) != self._popup_type:
            raise SceneChanged('页面根已释放或替换，必须重新寻址')
        mode, view = o.field(o.main, '_curModeScene'), o.field(o.main, '_curChildViewName')
        child = o.object_field(o.main, 'curChildSceneMediator')
        mediator = o.type_name(child)
        root_view = o.object_field(child, 'viewComponent') if child else 0
        scene = submap = requested_ui = camp_page = None
        camp_entries = ()
        if mediator == 'RpgMediator':
            current = o.object_field(root_view, '_curUI')
            scene = o.type_name(current)
            requested_ui = o.field(root_view, '_preUIName')
            if scene == 'RpgMapLobby':
                submap = o.type_name(o.object_field(current, '_rpgMap'))
            if scene == 'RpgCamp':
                camp_page = o.field(current, '_curPageIdx')
                cfg = o.object_field(current, '_cfgCfgPage')
                camp_entries = tuple(o.field(item, 'id') for item in o.object_vector(o.object_field(cfg, '_entraceList')))
        stack = o.object_array(o.object_field(o.popup, 'children'))
        top = o.object_field(o.popup, 'topPopPanel')
        current_popup = o.object_field(o.popup, 'currentWin')
        if current_popup and current_popup not in stack or top and top not in stack:
            raise SceneChanged('顶层弹窗与弹窗栈尚未一致')
        if top:
            stack = [obj for obj in stack if obj != top] + [top]
        overlays = tuple(o.type_name(obj) for obj in stack)
        state = SceneState(mode, view, mediator, scene, submap, overlays,
                           bool(o.field(o.main, '_isSwitchSceneLimited')), o.type_name(root_view), requested_ui,
                           camp_page, camp_entries)
        # Object identities participate in coherence even when names happen to match.
        return state, (child, root_view, current if mediator == 'RpgMediator' else 0, tuple(stack))

    def observe_bound(self):
        self.memory.check()
        before, identity = self._sample()
        after, after_identity = self._sample()
        self.memory.check()
        if before != after or identity != after_identity:
            raise SceneChanged('页面在读取期间发生切换，不返回旧页面')
        return after, after_identity

    def observe(self):
        return self.observe_bound()[0]

    def snapshot(self):
        state = self.observe()
        row = asdict(state)
        ids = [item['id'] for item in self.profile['scenes']
               if item['class'].rsplit(':', 1)[-1] == (state.overlays[-1] if state.overlays else state.scene)]
        row.update(page=identify_page(state), pid=self.memory.identity[0], source='native_air_memory',
                   page_scope='air_lobby_only_not_battle_client',
                   ui_id=ids[0] if len(ids) == 1 else None, ui_id_candidates=ids,
                   pixels_used=False, server_channel_state='not inferred from local UI')
        return row

    def rpg_objects(self):
        o = self.objects
        child = o.object_field(o.main, 'curChildSceneMediator')
        if o.type_name(child) != 'RpgMediator':
            raise SceneChanged('当前不在冒险页面')
        view = o.object_field(child, 'viewComponent')
        return view, o.object_field(view, '_curUI')
