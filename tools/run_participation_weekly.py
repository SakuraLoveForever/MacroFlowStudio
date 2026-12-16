"""Run calibrated background room routes, track participation, and claim rewards."""
import argparse
import json
import sys
from pathlib import Path
import time

from macroflow.services.participation_weekly import ParticipationWeeklyClient, ParticipationWeeklyPlugin


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, help='Current extracted seasonal catalog JSON')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--check', action='store_true', help='Offline catalog check only; no game connection')
    actions.add_argument('--native', action='store_true', help='Native protocol room entry, Unity natural rounds and rewards; no input')
    actions.add_argument('--routes', type=Path, help='Calibrated native background room routes')
    actions.add_argument('--calibrate', type=Path, help='Create routes interactively; no automatic game actions')
    args = parser.parse_args(argv)
    catalog = json.loads(args.catalog.read_text('utf-8')) if args.catalog else None
    if args.check or args.calibrate:
        client = ParticipationWeeklyClient(catalog=catalog)
        client.server_ms, client.server_at = time.time() * 1000, client.clock()
        try:
            rows = client.tasks()
        except RuntimeError as exc:
            print(str(exc), flush=True)
            return 2
        modes = {row['id']: row['label'] for row in client.catalog['modes']}
        if args.calibrate:
            from macroflow.execution.weekly_routes import calibrate
            selected = {row['mode_id'] for row in rows if row['targetValue'] == 3}
            calibrate(args.calibrate, {mode: label for mode, label in modes.items() if mode in selected})
            return 0
        print(json.dumps([dict(task_id=row['id'], mode_id=row['mode_id'],
                               mode=modes[row['mode_id']], rounds=row['targetValue'],
                               min_seconds=row['min_seconds'], period=row['period'])
                          for row in rows], ensure_ascii=False, indent=2))
        return 0
    options = {"native": True} if args.native else {}
    if args.routes:
        from macroflow.execution.weekly_routes import WeeklyRoutes
        options['routes'] = WeeklyRoutes(args.routes)
    plugin = ParticipationWeeklyPlugin(catalog=catalog, **options)
    previous = None
    try:
        plugin.start(listen=False)
        while plugin.running:
            from macroflow.execution.adventure_desktop import VK_F12, desktop_key_down
            if desktop_key_down(VK_F12):
                plugin.stop()
                break
            plugin.tick()
            status = plugin.snapshot()['status']
            if status != previous:
                print(status, flush=True)
                previous = status
            if plugin.running:
                plugin.closed.wait(.5)
        return 0 if plugin.completed_run else 1
    except KeyboardInterrupt:
        return 130
    finally:
        plugin.stop()
        from macroflow.services.weekly_native import retire_weekly_resources
        cleanup_errors = set()
        previous_cleanup = None

        def pending(error):
            nonlocal previous_cleanup
            kind = type(error).__name__ if error is not None else 'pending'
            if error is not None:
                cleanup_errors.add(kind)
            if kind != previous_cleanup:
                print(f'正在释放后台资源，尚未确认完成（{kind}）；未重发游戏操作', file=sys.stderr, flush=True)
                previous_cleanup = kind

        retire_weekly_resources(plugin.client, plugin.native_rounds, on_pending=pending)
        if cleanup_errors:
            raise RuntimeError('原生资源释放曾失败；本次停止已退休，需核对原失败记录')


if __name__ == '__main__':
    raise SystemExit(main())
