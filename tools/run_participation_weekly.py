"""Track three-round achievements and claim ready rewards; room entry is unavailable."""
import argparse
import json
from pathlib import Path
import time

from macroflow.services.participation_weekly import ParticipationWeeklyClient, ParticipationWeeklyPlugin


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, help='Current extracted seasonal catalog JSON')
    parser.add_argument('--check', action='store_true', help='Offline catalog check only; no game connection')
    args = parser.parse_args(argv)
    catalog = json.loads(args.catalog.read_text('utf-8')) if args.catalog else None
    if args.check:
        client = ParticipationWeeklyClient(catalog=catalog)
        client.server_ms, client.server_at = time.time() * 1000, client.clock()
        try:
            rows = client.tasks()
        except RuntimeError as exc:
            print(str(exc), flush=True)
            return 2
        modes = {row['id']: row['label'] for row in client.catalog['modes']}
        print(json.dumps([dict(task_id=row['id'], mode_id=row['mode_id'],
                               mode=modes[row['mode_id']], rounds=row['targetValue'],
                               min_seconds=row['min_seconds'], period=row['period'])
                          for row in rows], ensure_ascii=False, indent=2))
        return 0
    plugin = ParticipationWeeklyPlugin(catalog=catalog)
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
