"""Verified menu-only AIR navigation; native page state is the postcondition."""
from __future__ import annotations

from dataclasses import dataclass
import math
import time

from .ssjj_pages import CAMP_TARGETS, BATTLE_TARGETS, ROOT_TARGETS, SceneChanged, identify_page, route_step
from .air_lobby_memory import AirMemoryError


@dataclass(frozen=True)
class MenuTarget:
    point: tuple[int, int]
    identity: tuple
    basis: str


def fgui_center(objects, root, button, *, anchor):
    """One direct child of a version-verified, untransformed FairyGUI root."""
    if objects.object_field(button, '_parent') != root:
        raise SceneChanged('导航控件不再属于原页面')
    for obj in (root, button):
        for name, expected in (('_scaleX', 1), ('_scaleY', 1), ('_pivotX', 0), ('_pivotY', 0), ('_rotation', 0),
                               ('_visible', 1), ('_internalVisible', 1)):
            if objects.field(obj, name) != expected:
                raise SceneChanged('导航控件的可见状态或变换尚未核验')
    bounds = [objects.field(obj, name) for obj in (root, button) for name in ('_x', '_y', '_width', '_height')]
    if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in bounds):
        raise SceneChanged('导航控件坐标无效')
    rx, ry, _rw, _rh, x, y, width, height = bounds
    if width < 8 or height < 8:
        raise SceneChanged('导航控件太小或尚未载入')
    point = round(anchor[0] + rx + x + width / 2), round(anchor[1] + ry + y + height / 2)
    if not 0 < point[0] < 1024 or not 0 < point[1] < 650:
        raise SceneChanged('导航坐标超出游戏客户区')
    return MenuTarget(point, (root, button, *bounds), 'live_fairygui_bounds')


class OwnedAirInput:
    def __init__(self, pages, stopped, *, desktop=None):
        from .adventure_entry import AdventureEntry

        self.pages, self.stopped, self.desktop = pages, stopped, desktop
        self.entry = AdventureEntry(capture_timeout=1, capture_desktop=getattr(desktop, 'name', None))

    def check(self):
        from .adventure_recovery import game_processes
        from .ssjj_lobby_modules import BATTLE_PROCESSES

        self.pages.memory.check()
        if game_processes(BATTLE_PROCESSES):
            raise SceneChanged('战斗客户端仍在运行，禁止操作底下的大厅')

    def surface(self):
        import win32gui
        from macroflow.input.wininput import get_window_info
        from .adventure_recovery import _windows_for

        self.check()
        candidates = [window for hwnd in _windows_for({self.pages.memory.identity[0]}, self.desktop)
                      if (window := get_window_info(hwnd)) and window.class_name == 'ApolloRuntimeContentWindow'
                      and window.client_size == (1024, 650) and win32gui.IsWindowVisible(hwnd)]
        if len(candidates) != 1:
            raise SceneChanged('需要唯一、已核验的1024×650 AIR客户区；不会移动或激活窗口')
        return candidates[0]

    def click(self, surface, target):
        import win32gui
        import win32process

        if self.stopped.is_set():
            raise InterruptedError('页面导航已取消')
        current = self.surface()
        if (current.hwnd, current.window_rect, current.process_path) != (surface.hwnd, surface.window_rect, surface.process_path):
            raise SceneChanged('原游戏内容窗口已变化')
        if win32process.GetWindowThreadProcessId(surface.hwnd)[1] != self.pages.memory.identity[0]:
            raise SceneChanged('输入窗口不属于原大厅')
        foreground, cursor = win32gui.GetForegroundWindow(), win32gui.GetCursorPos()
        try:
            sent = self.entry.click_surface(surface, target.point, self.stopped)
        finally:
            if win32gui.GetForegroundWindow() != foreground or win32gui.GetCursorPos() != cursor:
                raise SceneChanged('页面输入意外改变了前台或鼠标，已停止后续导航')
        if not sent:
            raise SceneChanged('游戏没有确认后台窗口消息；不重复点击')

    def mainline_menu(self, surface):
        """Legacy Flash buttons lack exposed coordinates: one owned-frame OCR fallback."""
        return self.menu_label(surface, '主线关卡', (.28, .75, .50, 1.0))

    def camp_arrow(self, surface, step):
        """One checked legacy arrow; no label or whole-desktop recognition."""
        import cv2
        import numpy as np
        import win32gui
        from pathlib import Path

        frame = self.entry.capture_surface(surface)
        if frame is None:
            raise SceneChanged('营地翻页后台帧不可用')
        image, origin, hwnd, rect = frame
        if hwnd != surface.hwnd or rect != surface.window_rect or image.shape[1] != 1024:
            raise SceneChanged('营地翻页帧归属或尺寸已变化')
        left = 910 if step == 'camp_next' else 290
        template = cv2.imdecode(np.frombuffer(Path(__file__).with_name('ssjj_' + step + '.png').read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
        roi = image[520:600, left:left+40]
        scores = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
        _low, score, _minloc, loc = cv2.minMaxLoc(scores)
        if score < .92:
            raise SceneChanged('营地下一页箭头未匹配，未点击')
        distinct = scores.copy()
        x,y = loc
        distinct[max(0,y-template.shape[0]//2):y+template.shape[0]//2+1,
                 max(0,x-template.shape[1]//2):x+template.shape[1]//2+1] = -1
        if cv2.minMaxLoc(distinct)[1] >= .92:
            raise SceneChanged('营地翻页箭头匹配不唯一，未点击')
        client_origin = win32gui.ClientToScreen(hwnd, (0,0))
        point = (origin[0]-client_origin[0]+left+loc[0]+template.shape[1]//2,
                 origin[1]-client_origin[1]+520+loc[1]+template.shape[0]//2)
        return MenuTarget(point,(hwnd,rect), 'owned_window_template_camp_arrow')

    def menu_label(self, surface, label, region):
        """Explicit reviewed legacy menu label, restricted to its owned-frame region."""
        import cv2
        import win32gui
        from macroflow.core.ocr import recognize_image_with_boxes

        frame = self.entry.capture_surface(surface)
        if frame is None:
            raise SceneChanged('没有取得后台内容帧；不会读取前台桌面')
        image, origin, hwnd, rect = frame
        if hwnd != surface.hwnd or rect != surface.window_rect:
            raise SceneChanged('后台内容帧已过期')
        height, width = image.shape[:2]
        left, top, right, bottom = region
        x1, y1, x2, y2 = round(left*width), round(top*height), round(right*width), round(bottom*height)
        crop = image[y1:y2,x1:x2]
        zoom = 1500 / (x2-x1)
        resized = cv2.resize(crop, (1500, round(crop.shape[0] * zoom)), interpolation=cv2.INTER_CUBIC)
        _text, boxes = recognize_image_with_boxes(resized)
        matches = [box for box in boxes if box['score'] >= .85
                   and ''.join(box['text'].split()) == label
                   and 0 < box['center_x'] < 1500
                   and 0 < box['center_y'] < resized.shape[0]]
        if len(matches) != 1:
            raise SceneChanged(f'无法从绑定窗口菜单唯一识别“{label}”')
        client_origin = win32gui.ClientToScreen(surface.hwnd, (0, 0))
        point = (round(origin[0] - client_origin[0] + x1 + matches[0]['center_x'] / zoom),
                 round(origin[1] - client_origin[1] + y1 + matches[0]['center_y'] / zoom))
        if not 0 < point[0] < 1024 or not 0 < point[1] < 650:
            raise SceneChanged('后台识别坐标超出原游戏客户区')
        return MenuTarget(point, (hwnd, rect, width, height), 'owned_window_ocr_legacy_menu')


class PageNavigator:
    def __init__(self, pages, stopped, *, report=lambda *_args, **_kw: None, io=None, desktop=None,
                 checkpoint=lambda: 0.0):
        self.pages, self.stopped, self.report = pages, stopped, report
        self.checkpoint = checkpoint
        self.io = io if io is not None else OwnedAirInput(pages, stopped, desktop=desktop)

    def _target(self, step):
        p, o = self.pages, self.pages.objects
        if step.startswith('top_'):
            key = step.removeprefix('top_')
            _cls,field,_label,_region = ROOT_TARGETS[key]
            root = o.object_field(o.main,'viewComponent')
            top = o.object_field(root,'topButtonPanel')
            button = o.object_field(top,field)
            if (o.type_name(root) != 'NewMainView' or o.type_name(top) != 'TopButtonPanel'
                    or o.type_name(button) != 'UIButton' or not o.field(button,'_enabled')):
                raise SceneChanged('顶栏导航控件身份或启用状态无效')
            rpg = o.object_field(o.main,'_rpgMainView')
            if rpg:
                room = o.object_field(rpg,'_rpgRoomProxy')
                if not room or o.object_field(room,'_teamInfo'):
                    raise SceneChanged('未确认无冒险队伍，不触发顶栏离开冒险')
            return MenuTarget((0,0),(root,top,button),'native_top_button_without_flash_coordinates')
        if step == 'trial_close':
            stack = o.object_array(o.object_field(o.popup, 'children'))
            if len(stack) != 1 or o.type_name(stack[0]) != 'TrialTowerPanel':
                raise SceneChanged('试炼之塔弹窗栈已变化')
            ui = o.object_field(stack[0], '_view')
            if o.type_name(ui) != 'UI_TrialTowerPanel':
                raise SceneChanged('试炼之塔弹窗控件类型已变化')
            if (o.object_field(ui, '_parent') or any(o.field(ui,key)!=val for key,val in
                    (('_x',0),('_y',0),('_width',1024),('_height',638)))):
                raise SceneChanged('弹窗坐标根尚未核验，不猜测屏幕位置')
            # BasePanel centers this 1024x638 native-hosted FGUI root in the
            # verified 1024x650 client. Owned-frame evidence agrees on y=6.
            button = o.object_field(ui,'m_closeBtn')
            if o.type_name(button) != 'UI_CloseBtn':
                raise SceneChanged('试炼之塔关闭按钮类型已变化')
            return fgui_center(o, ui, button, anchor=(0,6))
        if step.startswith('tab_'):
            main = o.object_field(o.main, '_rpgMainView')
            name = {'tab_camp':'btnCamp','tab_battle':'btnMap','tab_team_camp':'btnTeamCamp'}[step]
            button = o.object_field(main, name)
            if (o.type_name(main) != 'RpgMainView' or o.type_name(button) != 'UIButton'
                    or not o.field(button, '_enabled') or o.field(button, '_selected')
                    or (o.field(button, '_width'), o.field(button, '_height')) != (207, 28)):
                raise SceneChanged('冒险页签未启用或已选中；不以选中样式冒充目标页面')
            room = o.object_field(main, '_rpgRoomProxy')
            if not room or o.type_name(room) != 'RpgChannelProxy' or o.object_field(room, '_teamInfo'):
                raise SceneChanged('未确认无冒险队伍，拒绝可能退出队伍的页签切换')
            if step == 'tab_battle':
                fight = o.object_field(main, '_rpgFightChannelProxy')
                if fight and o.object_field(fight, '_team'):
                    raise SceneChanged('未确认无战斗队伍，拒绝战场页签切换')
                # The cache is lazy. The reviewed onBtnMap checks the real
                # proxy and shows an Alert (without quitting) if in a team.
                # An uninitialized cache is not evidence of no team; the
                # transition waiter stops on that alert and never confirms it.
            return MenuTarget((0,0), (main,button,room), 'native_tab_without_flash_coordinates')
        if step == 'enter_adventure':
            child = o.object_field(o.main, 'curChildSceneMediator')
            view = o.object_field(child, 'viewComponent')
            ui = o.object_field(view, '_view')
            helper = o.object_field(view, '_modeList')
            candidates = []
            for item in o.object_vector(o.object_field(helper, '_itemList')):
                cfg = o.object_field(item, '_data')
                if o.type_name(cfg) == 'CfgHallMode' and o.field(cfg, 'modeId') == 2 and o.field(cfg, 'comment') == '冒险模式':
                    candidates.append(o.object_field(item, '_view'))
            if len(candidates) != 1 or o.type_name(ui) != 'UI_HallModePanel':
                raise SceneChanged('当前大厅没有唯一的已核验冒险入口')
            # Exact loaded HallModeMediator constructor sets x=302,y=135.
            return fgui_center(o, ui, candidates[0], anchor=(302, 135))
        if step == 'close_activity':
            popup = o.object_array(o.object_field(o.popup, 'children'))
            if len(popup) != 1 or o.type_name(popup[0]) != 'ActivityPanel':
                raise SceneChanged('活动弹窗身份已变化')
            ui = o.object_field(popup[0], '_view')
            button = o.object_field(ui, 'm_closeBtn')
            if (o.type_name(ui) != 'UI_ActivityPanel' or o.type_name(button) != 'UI_closeBtn'
                    or [o.field(button, key) for key in ('_x', '_y', '_width', '_height')] != [905, 9, 66, 32]
                    or [o.field(ui, key) for key in ('_width', '_height')] != [995, 621]):
                raise SceneChanged('活动关闭控件与实测布局不符')
            # The checked owned frame and native control metadata agree on this
            # point inside the modal's close button, not the host window control.
            return MenuTarget((956, 32), (popup[0], ui, button), 'verified_activity_close_control')
        _view, current = p.rpg_objects()
        if step == 'zoom_back':
            if o.type_name(current) != 'RpgZoom':
                raise SceneChanged('极速模式返回控件不属于当前页面')
            button = o.object_field(current,'btnBack')
            if o.type_name(button) != 'UIButton' or not o.field(button,'_enabled'):
                raise SceneChanged('极速模式返回控件不可用')
            return MenuTarget((0,0),(current,button),'native_zoom_back_to_camp')
        if step == 'forever_back':
            if o.type_name(current) != 'ForeverLandScene':
                raise SceneChanged('未验证嵌套永恒之境的返回路径')
            ui = o.object_field(current, '_view')
            button = o.object_field(ui, 'm_btnBack')
            if o.type_name(ui) != 'UI_ForeverLandScene' or o.type_name(button) != 'UI_backBtn':
                raise SceneChanged('永恒之境返回控件身份已变化')
            return fgui_center(o, ui, button, anchor=(288,65))
        if step.startswith('battle_entry_'):
            key = step.removeprefix('battle_entry_')
            expected_id, label = BATTLE_TARGETS[key]
            if o.type_name(current) != 'RpgMapLobby' or o.object_field(current, '_rpgMap'):
                raise SceneChanged('战场入口列表不在当前可操作层')
            manager = o.object_field(current, '_funcManager')
            cfg = o.object_field(manager, '_cfgCfgPage')
            entries = o.object_vector(o.object_field(cfg, '_funcList'))
            found = [e for e in entries if o.field(e,'id') == expected_id and o.field(e,'name') == label]
            if len(found) != 1:
                raise SceneChanged('战场当前配置无此唯一入口')
            return MenuTarget((0,0),(current,manager,cfg,*entries),'native_battle_config_without_flash_coordinates')
        if step in ('camp_next','camp_prev'):
            if o.type_name(current) != 'RpgCamp':
                raise SceneChanged('不是营地功能分页')
            button = o.object_field(current, 'btnNextPage' if step == 'camp_next' else 'btnPrePage')
            if o.type_name(button) != 'UIButton' or not o.field(button, '_enabled'):
                raise SceneChanged('营地下一页按钮不可用')
            return MenuTarget((0,0),(current,button,o.field(current,'_curPageIdx')), 'native_camp_page_control')
        if step.startswith('camp_entry_'):
            key = step.removeprefix('camp_entry_')
            expected_id, _label, _scene = CAMP_TARGETS[key]
            if o.type_name(current) != 'RpgCamp':
                raise SceneChanged('营地功能入口不属于当前页面')
            cfg = o.object_field(current, '_cfgCfgPage')
            entries = o.object_vector(o.object_field(cfg, '_entraceList'))
            found = [item for item in entries if o.field(item, 'id') == expected_id]
            if len(found) != 1:
                raise SceneChanged('当前营地页没有唯一对应入口')
            return MenuTarget((0,0), (current, cfg, *entries), 'native_camp_config_without_flash_coordinates')
        if step == 'camp_back':
            if o.type_name(current) not in {row[2] for row in CAMP_TARGETS.values()}:
                raise SceneChanged('当前系统未核验通用返回处理器')
            bar = o.object_field(current, '_currencyBar')
            callback = o.object_field(bar, '_backHandler') if bar else 0
            # Pinned RpgArmor constructor binds onBackHandle (method 55312):
            # it sends RPG_ARMOR_SELECTED(null), clearing UI selection only.
            known_callback = o.type_name(current) == 'RpgArmor'
            if (not bar or o.type_name(bar) != 'CurrencyBar' or o.field(bar, '_shieldBackHandle')
                    or callback and not known_callback):
                raise SceneChanged('系统返回被屏蔽或绑定了自定义回调，禁止猜测执行')
            button = o.object_field(bar, 'btnBack')
            if not o.field(button, '_enabled'):
                raise SceneChanged('系统返回控件不可用')
            return MenuTarget((0,0),(current,bar,button,callback),'native_currency_bar_reviewed_back')
        if step == 'mainline_back':
            proxy = o.object_field(current, '_rpgRoomProxy')
            # The real onBackBtnClick quits an existing team before UI_MAP.
            # Only the no-team branch is authorized as menu-only navigation.
            if (not proxy or o.type_name(proxy) != 'RpgChannelProxy'
                    or o.object_field(proxy, '_teamInfo')):
                raise SceneChanged('未确认无冒险队伍，禁止触发会退出队伍的返回操作')
            ui = o.object_field(current, '_view')
            button = o.object_field(ui, 'm_backBtn')
            if o.type_name(ui) != 'UI_RpgMainLineScene' or o.type_name(button) != 'UI_backBtn':
                raise SceneChanged('主线返回控件类型已变化')
            target = fgui_center(o, ui, button, anchor=(288, 65))
            return MenuTarget(target.point, (*target.identity, proxy), target.basis)
        if step in ('guide_back', 'select_mainline'):
            ui = o.object_field(current, '_view')
            field, root_type, button_type, anchor = (
                ('m_btnBack', 'UI_NewPlayerFastScene', 'UI_backBtn', (288, 35)) if step == 'guide_back' else
                ('m_newMianLineBtn', 'UI_RpgMainLineSelect', 'UI_NewMainLineBtn', (288, 65)))
            button = o.object_field(ui, field)
            if o.type_name(ui) != root_type or o.type_name(button) != button_type:
                raise SceneChanged('冒险导航控件类型已变化')
            return fgui_center(o, ui, button, anchor=anchor)
        if step == 'open_mainline':
            if o.type_name(current) != 'RpgMapLobby' or o.object_field(current, '_rpgMap'):
                raise SceneChanged('当前不是战场模式入口列表')
            manager = o.object_field(current, '_funcManager')
            page = o.object_field(manager, '_cfgCfgPage')
            entries = o.object_vector(o.object_field(page, '_funcList'))
            if (o.field(manager, '_curPageIdx') != 0 or len(entries) != 5
                    or o.field(entries[0], 'id') != 1 or o.field(entries[0], 'name') != '主线关卡'):
                raise SceneChanged('当前战场菜单配置与实测入口不符')
            return MenuTarget((0, 0), (current, manager, page, *entries), 'legacy_menu_requires_owned_frame')
        raise ValueError('未核验的导航操作')

    def _wait_change(self, before, *, timeout, step):
        expected = {'guide_back':{'battle'},'mainline_back':{'battle'},
                    'open_mainline':{'mainline_select'},'select_mainline':{'mainline'},
                    'tab_camp':{'camp'},'tab_team_camp':{'team_camp'},'tab_battle':{'battle'},
                    'camp_back':{'camp'},'zoom_back':{'camp'},'forever_back':{'battle'},'trial_close':{'battle'}}.get(step)
        if step.startswith('camp_entry_'):
            expected = {step.removeprefix('camp_entry_')}
        if step.startswith('battle_entry_'):
            expected = {step.removeprefix('battle_entry_')}
        if step.startswith('top_'):
            expected = {step.removeprefix('top_')}
        deadline, stable, last = time.monotonic() + timeout, 0, None
        while time.monotonic() < deadline:
            deadline += float(self.checkpoint() or 0)
            if self.stopped.is_set():
                raise InterruptedError('页面导航已取消')
            try:
                state = self.pages.observe()
            except AirMemoryError:
                # GC/scene mutation can invalidate a sampled object, but a dead
                # process must fail rather than be treated as a loading page.
                self.pages.memory.check()
                self.stopped.wait(.1)
                continue
            page = identify_page(state)
            if state.overlays and state.overlays != before.overlays and (not expected or page not in expected):
                raise SceneChanged('切换期间出现弹窗，停止后续输入：' + page)
            arrived = page in expected if expected else (
                state.scene == 'RpgCamp' and state.camp_page != before.camp_page and bool(state.camp_entries) if step in ('camp_next','camp_prev') else
                state.mode == 'rpg_mode' and state.scene is not None if step == 'enter_adventure'
                else not state.overlays if step == 'close_activity' else False)
            if arrived and not state.switch_limited:
                stable = stable + 1 if state == last else 1
                if stable >= 2:
                    return state
                last = state
            self.stopped.wait(.1)
        raise SceneChanged('后台输入后未到达稳定新页面；未重复点击')

    def navigate(self, target, *, timeout=15):
        from .adventure_entry import BackgroundClickTimeout
        seen, transitions = set(), []
        for _ in range(8):
            self.checkpoint()
            if self.stopped.is_set():
                raise InterruptedError('页面导航已取消')
            self.io.check()
            state, binding = self.pages.observe_bound()
            step = route_step(state, target)
            if step is None:
                result = self.pages.snapshot()
                if self.pages.observe_bound() != (state, binding):
                    raise SceneChanged('确认到达时页面已变化，不报告旧页面成功')
                self.report('page_navigation_verified', target=target, state=result, transitions=transitions)
                return result
            marker = (state, binding, step)
            if marker in seen:
                raise SceneChanged('页面导航出现重复环节，停止而不是循环点击')
            seen.add(marker)
            self.report('page_step_started', step=step, target=target, before=identify_page(state),
                        native_scene=state.scene, native_overlays=state.overlays, camp_page=state.camp_page)
            surface = self.io.surface()
            candidate = self._target(step)
            if step.startswith('top_'):
                _cls,_field,label,region = ROOT_TARGETS[step.removeprefix('top_')]
                target_point = self.io.menu_label(surface,label,region)
            elif step.startswith('tab_'):
                label, region = {'tab_camp':('营地大厅',(.28,.06,.49,.105)),
                                 'tab_team_camp':('战队营地',(.49,.06,.69,.105)),
                                 'tab_battle':('战场',(.69,.06,.90,.105))}[step]
                target_point = self.io.menu_label(surface, label, region)
            elif step in ('camp_next','camp_prev'):
                target_point = self.io.camp_arrow(surface, step)
            elif step.startswith('camp_entry_'):
                # Use the actual current configuration name, not a translated guess.
                cfg = candidate.identity[1]
                item = next(item for item in candidate.identity[2:]
                            if self.pages.objects.field(item, 'id') == CAMP_TARGETS[step.removeprefix('camp_entry_')][0])
                label = self.pages.objects.field(item, 'name')
                if step == 'camp_entry_awaken' and label == '研究室':
                    label = '实验室'  # Actual current graphic label, reviewed with native id=10.
                if step == 'camp_entry_role_equip' and label == '佣兵装备':
                    label = '佣兵套装'  # Current graphic label for native id=16.
                target_point = self.io.menu_label(surface, label, (.28,.78,.90,.95))
            elif step.startswith('battle_entry_'):
                label = BATTLE_TARGETS[step.removeprefix('battle_entry_')][1]
                if step == 'battle_entry_zoom':
                    label = '极速模式'  # Native id=15, graphic label differs from config name.
                target_point = self.io.menu_label(surface, label, (.28,.78,.90,.95))
            elif step in ('camp_back','zoom_back'):
                target_point = self.io.menu_label(surface, '返回', (.28,.10,.39,.155))
            else:
                target_point = self.io.mainline_menu(surface) if step == 'open_mainline' else candidate
            self.checkpoint()
            # Recognition/capture may take time; recheck both scope and the actual control.
            if self.pages.observe_bound() != (state, binding) or self._target(step) != candidate:
                raise SceneChanged('识别期间页面或导航控件已变化，未发送输入')
            self.report('page_input_intent', step=step, page=identify_page(state),
                        point=target_point.point, basis=target_point.basis, pid=self.pages.memory.identity[0])
            uncertain = False
            try:
                self.io.click(surface, target_point)
            except BackgroundClickTimeout as exc:
                uncertain = True
                self.report('page_dispatch_uncertain', step=step, error=str(exc), repeated_input=False)
            except BaseException as exc:
                self.report('page_input_failed', step=step, error=type(exc).__name__, detail=str(exc), repeated_input=False)
                raise
            else:
                self.report('page_input_dispatched', step=step, page_arrival_confirmed=False)
            after = self._wait_change(state, timeout=timeout, step=step)
            if uncertain:
                self.report('page_verified_after_dispatch_timeout', step=step, repeated_input=False)
            self.report('page_step_observed', step=step, before=identify_page(state), after=identify_page(after),
                        before_scene=state.scene, after_scene=after.scene,
                        before_camp_page=state.camp_page, after_camp_page=after.camp_page,
                        before_overlays=state.overlays, after_overlays=after.overlays)
            transitions.append({'step': step, 'before': identify_page(state), 'after': identify_page(after)})
        raise SceneChanged('页面导航超过步骤预算，已停止')


def run_page_action(player, target):
    """Use the existing Python/workflow action entry, pause hook and durable audit."""
    import json
    from .adventure_recovery import _windows_for, game_processes
    from .private_execution import current_workspace, is_private_execution
    from .ssjj_lobby_modules import _Stop
    from .ssjj_pages import LobbyPages
    from macroflow.cli_game_pages import PageAudit
    from macroflow.input.wininput import get_window_info

    workspace = current_workspace()
    desktop = getattr(workspace, 'desktop', None)
    base_stop = _Stop(player.stop_event)

    class ScopedStop:
        def is_set(self):
            return (base_stop.is_set() or current_workspace() is not workspace
                    or getattr(workspace, 'desktop', None) is not desktop)
        def wait(self, seconds):
            return base_stop.wait(seconds)

    stop, pages, audit = ScopedStop(), None, PageAudit()
    def report(event, **values):
        audit.record(event, **values)
        player._log_event('后台页面导航：' + json.dumps({'event': event, **values}, ensure_ascii=False))
    try:
        report('action_started', target=target)
        if is_private_execution(player) and desktop is None:
            raise SceneChanged('私有执行缺少绑定桌面，不会操作默认桌面的大厅')
        player.wait_while_paused()
        if stop.is_set():
            raise InterruptedError('页面导航已取消或执行工作区已变化')
        candidates = game_processes({'airlobbypreloader.exe'})
        if desktop is not None:
            candidates = [process for process in candidates if any(
                (window := get_window_info(hwnd)) and window.class_name == 'ApolloRuntimeContentWindow'
                for hwnd in _windows_for({process.pid}, desktop))]
        if len(candidates) != 1:
            raise SceneChanged('当前执行范围内没有唯一大厅；不会启动或重启游戏')
        pages = LobbyPages.connect(candidates[0].pid, stopped=stop.is_set, report=report)
        return PageNavigator(pages, stop, report=report, desktop=desktop,
                             checkpoint=player.wait_while_paused).navigate(target)
    except BaseException as exc:
        report('action_failed', error=type(exc).__name__, detail=str(exc), repeated_input=False)
        raise
    finally:
        try:
            if pages is not None:
                pages.close()
            report('action_finished', read_handle_closed=True, game_close_requested=False, audit_log=str(audit.path))
        finally:
            audit.close()
