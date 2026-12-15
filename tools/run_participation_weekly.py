"""Run calibrated background room routes, track participation, and claim rewards."""
import argparse
import json
from pathlib import Path
import time

from macroflow.services.participation_weekly import ParticipationWeeklyClient, ParticipationWeeklyPlugin


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, help='Current extracted seasonal catalog JSON')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--check', action='store_true', help='Offline catalog check only; no game connection')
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
    options = {}
    if args.routes:
        from macroflow.execution.weekly_routes import WeeklyRoutes
        options['routes'] = WeeklyRoutes(args.routes)
    plugin = ParticipationWeeklyPlugin(catalog=catalog, **options)
    previous = None
    try:
        plugin.start(listen=False)
        while plugin.running:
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
        plugin.close()


if __name__ == '__main__':
    raise SystemExit(main())
