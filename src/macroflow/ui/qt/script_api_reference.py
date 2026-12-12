"""脚本可用的 ctx 函数说明：签名从 ScriptContext 现场读取，说明在这里维护。"""
from __future__ import annotations

import inspect

CATEGORIES = (
    ("动作与输入", ("action", "press", "click", "wait")),
    ("识别与页面", ("page", "page_is", "in_battle", "battle_uis", "ui_visible",
                    "position", "exists", "get_color", "read_text")),
    ("导航与战斗", ("navigate", "aim", "attack_point", "stop_attack", "wait_mobs_absent",
                  "turn", "follow_route", "create_room", "navigate_rift_exit")),
    ("摸金战场", ("run_mojin_loop", "run_mojin_battle", "navigate_mojin",
                  "start_mojin_aim", "stop_mojin_aim", "read_mojin_position")),
    ("大厅与后台", ("query", "run_module", "run_script", "run_zeustool_screen")),
    ("通用", ("log", "checkpoint")),
)

DESCRIPTIONS = {
    "action": ("按动作类型执行一条编辑器动作（等价于在动作表里加一行）。",
               "ctx.action('delay', ms=500)\nctx.action({'type': 'click', 'x': 100, 'y': 200})"),
    "press": ("按一次键，可指定按住时长。",
              "ctx.press('F1')\nctx.press('W', hold_ms=800)"),
    "click": ("在屏幕坐标点一下，默认左键。",
              "ctx.click(960, 540)\nctx.click(960, 540, button='right')"),
    "wait": ("等待，毫秒或秒二选一。",
             "ctx.wait(ms=500)\nctx.wait(seconds=1.5)"),
    "page": ("当前游戏页面名（与 images/全屏 下的截图同名），识别不出返回空字符串。",
             "if ctx.page() == '大厅':\n    ..."),
    "page_is": ("当前画面是否就是指定页面（整页截图相似度达标）。",
                "if ctx.page_is('结算'):\n    ..."),
    "in_battle": ("是否已连上战斗端内存：进了对局才有战斗界面状态。",
                  "if not ctx.in_battle():\n    raise RuntimeError('请先进入对局')"),
    "battle_uis": ("当前可见的战斗界面名列表（服务端下发的 UI 名）。",
                   "names = ctx.battle_uis()\n'对战战绩UI' in names"),
    "ui_visible": ("指定战斗界面当前是否可见。",
                   "ctx.ui_visible('小地图UI')"),
    "position": ("读当前地图号和角色坐标（对应 ZeusTool 的 mi_getPos），要求存活并已落地。",
                 "state = ctx.position()\nprint(state['map_id'], state['target'])\nif state['map_id'] != 47:\n    raise RuntimeError('地图不对')"),
    "exists": ("模板匹配：图片存在返回 True，可限定区域与阈值。",
               "ctx.exists('按钮.png', region=(0, 0, 400, 200), threshold=0.9)"),
    "get_color": ("读取屏幕上某点颜色，返回 #RRGGBB。",
                  "if ctx.get_color(100, 200) == '#FF0000':\n    ..."),
    "read_text": ("识别区域文字（离线 OCR）。",
                  "text = ctx.read_text(region=(0, 0, 300, 60))"),
    "navigate": ("导航到坐标并在终点战斗，默认打完这一局才返回。",
                 "ctx.navigate(6090.9, 5549.2, 1325.9, map_id=47, waypoints=[(5888, 5500, 1325)])"),
    "attack_point": ("定点攻击：对准地图坐标开火，可要求站在原开火点（对应 ZeusTool mi_attackTo）。",
                     "ctx.attack_point(16423.4, 9970.4, 5380.7, map_id=100028, duration_ms=3000)\nctx.attack_point(x, y, z, map_id=83, seconds=3, required_origin=(x, y, z))"),
    "stop_attack": ("松开左键停止攻击（对应 mi_stopAttack）。",
                    "ctx.stop_attack()"),
    "wait_mobs_absent": ("等到当前没有可打的小怪，最多等指定毫秒（对应 mi_isEnemyClear）。",
                         "ctx.wait_mobs_absent(duration_ms=5000)"),
    "turn": ("相对转动视角。",
             "ctx.turn(0, -120, steps=4, duration_ms=10)"),
    "aim": ("挑战模式自瞄；秒数 0 表示持续瞄准。",
            "ctx.aim(5, target_point='feet')"),
    "follow_route": ("按录制的坐标路线走，可要求从附近碰撞校验过的点起步。",
                     "ctx.follow_route(47, points, resume_nearby=True, final_yaw=90)"),
    "create_room": ("建房并进入对局（挑战模式等）。",
                    "ctx.create_room(channel='challenge', mode='zombie_siege', difficulty=2)"),
    "navigate_rift_exit": ("等裂隙出口出现、走过去并确认胜利。",
                           "ctx.navigate_rift_exit(timeout_seconds=900)"),
    "run_mojin_loop": ("摸金完整循环：协议匹配 → 跑图 → 瞄准 → 确认结算 → 下一局。",
                       "ctx.run_mojin_loop(protocol_matching=True)\nctx.run_mojin_loop(target=(x, y, z), waypoints=[(x, y, z)])"),
    "run_mojin_battle": ("只跑当前这一局：按保存的路线到站位并战斗。",
                         "ctx.run_mojin_battle()"),
    "navigate_mojin": ("摸金地图内的导航与战斗（等同 navigate 的摸金版本）。",
                       "ctx.navigate_mojin(6090.9, 5549.2, 1325.9)"),
    "start_mojin_aim": ("开始摸金自瞄（持续瞄准怪物脚部）。",
                        "ctx.start_mojin_aim()"),
    "stop_mojin_aim": ("停止摸金自瞄。",
                       "ctx.stop_mojin_aim()"),
    "read_mojin_position": ("读当前摸金地图 ID 和落地坐标。",
                            "state = ctx.read_mojin_position()\nprint(state['position'])"),
    "query": ("借已挂好的大厅连接发一条只读查询。",
              "rows = ctx.query('getRpgRoomList')"),
    "run_module": ("按 key 执行一个模块动作。",
                   "ctx.run_module('识别确认')"),
    "run_script": ("在当前脚本里调用另一个脚本。",
                   "ctx.run_script('python/摸金战场.py', repeats=1)"),
    "run_zeustool_screen": ("播放 ZeusTool 预设：按键位序列点击，返回完成的点击数。",
                            "ctx.run_zeustool_screen('tools/zeustool/预设.txt', preset='default',\n                        sequence='序列A', client_frame=(0, 0, 1280, 720), wait_ms=200)"),
    "log": ("往执行日志里写一行。",
            "ctx.log(f'第 {round_no} 局开始')"),
    "checkpoint": ("检查停止信号：F12 停止后在下一次调用处中断脚本。",
                   "for round_no in range(1, 100):\n    ctx.checkpoint()"),
}


def _signature(name: str) -> str:
    from macroflow.execution.python_script import ScriptContext

    method = getattr(ScriptContext, name, None)
    if method is None:
        return f"{name}(...)"
    try:
        signature = inspect.signature(method)
    except (TypeError, ValueError):
        return f"{name}(...)"
    parameters = [parameter for key, parameter in signature.parameters.items() if key != "self"]
    rendered = ", ".join(str(parameter) for parameter in parameters)
    return f"{name}({rendered})"


def entries():
    """[(分类, [(name, 签名, 作用, 用法)])]，签名现场读取，保证和代码一致。"""
    result = []
    for title, names in CATEGORIES:
        rows = []
        for name in names:
            summary, usage = DESCRIPTIONS.get(name, ("（待补充）", ""))
            rows.append((name, _signature(name), summary, usage))
        result.append((title, rows))
    return result


def documented_names() -> set[str]:
    return {name for _title, names in CATEGORIES for name in names}