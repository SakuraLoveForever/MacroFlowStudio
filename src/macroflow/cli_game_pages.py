"""Headless entry points for fingerprinted native AIR page observation/navigation."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from threading import Event
from uuid import uuid4


TARGETS = {'冒险': 'adventure', '冒险模式': 'adventure', '战场': 'battle', '主线': 'mainline',
           '主线模式': 'mainline', '冒险/战场/主线': 'mainline',
           'adventure': 'adventure', 'battle': 'battle', 'mainline': 'mainline'}
TARGETS.update({'营地':'camp','营地大厅':'camp','武器工坊':'weapon','改装车间':'weapon2',
                '改造工坊':'armor','佣兵学院':'college','佣兵套装':'role_equip','佣兵装备':'role_equip',
                '龙骑兵':'dragoon','酒吧':'bar','实验室':'awaken','永恒之境':'forever_land',
                '试炼之塔':'trial_tower','极速模式':'zoom'})
TARGETS.update({value:value for value in tuple(TARGETS.values())})


def target_name(value):
    try:
        return TARGETS[value]
    except KeyError:
        raise ValueError('未核验的导航目的地；请用 game-page catalog 查看可用目标') from None


class PageAudit:
    def __init__(self):
        from .core.storage import BASE_DIR

        now = datetime.now().astimezone()
        folder = BASE_DIR / 'logs' / now.strftime('%Y-%m-%d')
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / f'page-navigation-{now:%H-%M-%S}-{uuid4().hex[:8]}.jsonl'
        self.stream = self.path.open('x', encoding='utf-8')

    def record(self, event, **values):
        row = {'timestamp': datetime.now(timezone.utc).isoformat(), 'event': event, **values}
        self.stream.write(json.dumps(row, ensure_ascii=False) + '\n')
        self.stream.flush()

    def close(self):
        self.stream.close()


def run_pages(args):
    from .execution.ssjj_pages import LobbyPages, load_profile

    audit = PageAudit()
    pages = None
    try:
        audit.record('command_started', command=args.page_command, pid=getattr(args, 'pid', None))
        if args.page_command == 'catalog':
            profile = load_profile()
            result = {'source': 'current_client_static_registration', 'abc_sha256': profile['abc_sha256'],
                      'roots': profile['roots'], 'scenes': profile['scenes'],
                      'verified_navigation_targets': sorted(set(TARGETS.values())),
                      'note': '注册存在不代表全部账号已解锁或全部路径已经实机验证'}
        else:
            from .execution.ssjj_lobby_modules import _Stop

            stop = _Stop(Event())
            pages = LobbyPages.connect(args.pid, stopped=stop.is_set, report=audit.record)
            if args.page_command == 'status':
                result = pages.snapshot()
            else:
                from .execution.ssjj_page_navigation import PageNavigator

                target = target_name(args.target)
                if not 1 <= args.timeout <= 60:
                    raise ValueError('每步页面确认时限须为1至60秒')
                result = PageNavigator(pages, stop, report=audit.record).navigate(target, timeout=args.timeout)
        audit.record('command_verified', result=result)
        print(json.dumps({**result, 'audit_log': str(audit.path)}, ensure_ascii=False, indent=2))
        return 0
    except KeyboardInterrupt:
        audit.record('command_cancelled', reason='KeyboardInterrupt', repeated_input=False)
        print(json.dumps({'ok': False, 'error': '页面操作已取消', 'audit_log': str(audit.path)}, ensure_ascii=False))
        return 130
    except Exception as exc:
        audit.record('command_failed', error=type(exc).__name__, detail=str(exc), repeated_input=False)
        print(json.dumps({'ok': False, 'error': str(exc), 'audit_log': str(audit.path)}, ensure_ascii=False))
        return 1
    finally:
        try:
            if pages is not None:
                pages.close()
            audit.record('command_finished', read_handle_closed=True, game_close_requested=False)
        finally:
            audit.close()


def add_game_page_commands(commands):
    parser = commands.add_parser('game-page', help='读取游戏内部页面层级，或执行已核验的后台菜单导航')
    sub = parser.add_subparsers(dest='page_command', required=True)
    catalog = sub.add_parser('catalog', help='离线列出客户端已注册RPG页面；不连接游戏')
    catalog.set_defaults(handler=run_pages)
    status = sub.add_parser('status', help='只读当前大厅/冒险子页/弹窗栈，不识图')
    status.add_argument('--pid', type=int)
    status.set_defaults(handler=run_pages)
    navigate = sub.add_parser('navigate', help='仅切换已核验的后台菜单，不开始战斗')
    navigate.add_argument('target', choices=tuple(TARGETS))
    navigate.add_argument('--pid', type=int)
    navigate.add_argument('--timeout', type=float, default=15, help='每步页面确认秒数，1至60')
    navigate.set_defaults(handler=run_pages)
