"""Build the small participation/online achievement catalog from decoded static tables."""
import argparse
import json
from pathlib import Path

MODES = [(147, '变异联盟'), (134, '次元异变'), (6, '变异战'), (14, '终极变异'),
         (3, '经典团战'), (19, '大头英雄'), (15, '刀锋战士')]


def extract_catalog(tables):
    seasons, tasks = [], {}
    for season in tables['activity_draw'].values():
        task_ids = [int(key) for key in season.get('achievementTaskIds', '').split('|') if key]
        eligible = []
        for task_id in task_ids:
            cfg = tables['rpg_task'].get(str(task_id))
            if cfg is None or cfg.get('taskType') != 13 or cfg.get('type') not in (104, 803, 804):
                continue
            row = {key: cfg[key] for key in ('id', 'type', 'targetValue', 'description')}
            row['period'] = cfg.get('startAndEndTime')
            if cfg['type'] == 104:
                mode, filter_id, minimum_ms = [int(value) for value in cfg['params'].split('|')]
                if mode not in dict(MODES) or filter_id != -1:
                    continue
                row.update(mode_id=mode, min_seconds=minimum_ms / 1000)
            else:
                row.update(mode_id=None, min_seconds=0)
            tasks[str(task_id)] = row
            eligible.append(task_id)
        seasons.append({'id': season['id'], 'start': season['startTime'], 'end': season['endTime'],
                        'task_ids': eligible})
    return {'source': tables['source'], 'modes': [{'id': key, 'label': label} for key, label in MODES],
            'seasons': seasons, 'tasks': tasks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tables', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    result = extract_catalog(json.loads(args.tables.read_text('utf-8')))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f"Extracted {len(result['seasons'])} seasons and {len(result['tasks'])} eligible tasks.")


if __name__ == '__main__':
    main()
