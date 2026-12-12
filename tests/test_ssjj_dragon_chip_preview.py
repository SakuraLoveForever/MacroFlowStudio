import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "ssjj_dragon_chip_preview.py"


class DragonChipPreviewTests(TestCase):
    def run_preview(self, source, encoding="utf-8"):
        original = source.encode(encoding)
        with TemporaryDirectory() as folder:
            inventory = Path(folder) / "dragon chips.csv"
            inventory.write_bytes(original)
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(inventory)],
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(inventory.read_bytes(), original)
            return result

    def test_matches_all_preset_grades_and_reports_level_gaps_in_input_order(self):
        result = self.run_preview(
            'id,color,grade,level\n'
            '"芯片,1", 白 , b , 4 \n'
            '02,白,c,10\n'
            '03,白,D,12\n'
            '04,绿,B,9\n'
            '05,绿,C,1\n'
            '06,白,A,3\n'
            '07,绿,D,9\n'
            '08,蓝,B,1\n',
            encoding="utf-8-sig",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "target_level": 10,
            "candidates": [
                {"id": "芯片,1", "color": "白", "grade": "B", "level": 4, "levels_to_target": 6},
                {"id": "02", "color": "白", "grade": "C", "level": 10, "levels_to_target": 0},
                {"id": "03", "color": "白", "grade": "D", "level": 12, "levels_to_target": 0},
                {"id": "04", "color": "绿", "grade": "B", "level": 9, "levels_to_target": 1},
                {"id": "05", "color": "绿", "grade": "C", "level": 1, "levels_to_target": 9},
            ],
            "unmatched_count": 3,
        })

    def test_rejects_invalid_rows_without_printing_partial_results(self):
        for invalid_row in (
            ',白,C,1', '02,,C,1', '02,白, ,1', '02,白,C',
            '02,白,C,0', '02,白,C,-1', '02,白,C,3.5', '02,白,C,1_0',
            '02,白,C,3,extra', '02,白,C,"3',
        ):
            with self.subTest(invalid_row=invalid_row):
                result = self.run_preview(f'id,color,grade,level\n01,白,B,1\n{invalid_row}\n')
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, b'')
                self.assertIn(b'error:', result.stderr)

    def test_rejects_missing_or_ambiguous_required_headers(self):
        for header in ('id,color,grade', 'id,color,grade,level,level'):
            with self.subTest(header=header):
                result = self.run_preview(header + '\n')
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, b'')
                self.assertIn(b'id, color, grade, level', result.stderr)
