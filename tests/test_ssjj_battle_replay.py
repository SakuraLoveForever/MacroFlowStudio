import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from macroflow.execution.ssjj_battle_replay import load_battle_replay, save_battle_replay


class BattleReplayFileTests(unittest.TestCase):
    def setUp(self):
        directory = Path('.tmp/battle-replay-tests')
        directory.mkdir(parents=True, exist_ok=True)
        self.path = Path(self.enterContext(TemporaryDirectory(dir=directory))) / 'replay.json'
        self.replay = ((0., (10, 20, 30), 12.5, False), (.25, (15, 25, 35), -90, True))
        self.view = dict(map_id=47, battle_id='0123456789abcdef0123456789abcdef', replay=self.replay)

    def test_round_trip_validated_own_snapshot(self):
        self.assertEqual(load_battle_replay(self.path), {})
        save_battle_replay(self.path, dict(self.view, teammates=('隐私字段',)))
        self.assertEqual(load_battle_replay(self.path), self.view)
        self.assertNotIn('隐私字段', self.path.read_text(encoding='utf-8'))

    def test_invalid_schema_or_sample_is_ignored(self):
        first, last = self.replay
        document = dict(self.view, version=1)
        for invalid in (
            dict(document, version=True), dict(document, version=2), dict(document, map_id=True),
            dict(document, map_id=0), dict(document, map_id=2**32), dict(document, battle_id='../x'),
            dict(document, source='隐私字段'), dict(document, replay=()),
            dict(document, replay=(first,) * 2049), dict(document, replay=(last, first)),
            dict(document, replay=(first, (2147483.648, last[1], last[2], last[3]))),
            dict(document, replay=(first, (float('inf'), last[1], last[2], last[3]))),
            dict(document, replay=(first, (last[0], (True, 1, 2), last[2], last[3]))),
            dict(document, replay=(first, (last[0], (1e8, 1, 2), last[2], last[3]))),
            dict(document, replay=(first, (last[0], last[1], float('nan'), last[3]))),
            dict(document, replay=(first, (last[0], last[1], last[2], 1))),
        ):
            with self.subTest(keys=tuple(invalid), preview=str(invalid)[:300]):
                self.path.write_text(json.dumps(invalid), encoding='utf-8')
                self.assertEqual(load_battle_replay(self.path), {})

    def test_malformed_duplicate_and_oversized_archives_are_ignored(self):
        valid = json.dumps(dict(self.view, version=1))
        for raw in (b'\xff', b'{', b' ' * (1024**2) + valid.encode('utf-8'),
                    valid.replace('"version": 1', '"version": 1, "version": 1').encode('utf-8')):
            with self.subTest(size=len(raw)):
                self.path.write_bytes(raw)
                self.assertEqual(load_battle_replay(self.path), {})
