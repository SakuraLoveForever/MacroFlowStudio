from struct import pack
from unittest import TestCase
from unittest.mock import Mock

from macroflow.execution.adventure_wave import read_adventure_wave


class AdventureWaveTests(TestCase):
    def reader(self, *samples):
        reader = Mock()
        reader.components.return_value = [200]
        reader.classname.return_value = 'RpgTanlanJinWuComponent'
        reader.field.side_effect = lambda obj, field: obj + {'TotalWave': 0, 'Wave': 4, 'IsUIShow': 8}[field]
        reader.read.side_effect = samples
        check = Mock()
        reader._read_rift_context.side_effect = lambda name, sample: (101, sample([100], check))
        return reader, check

    def test_reads_only_visible_stable_positive_wave_counts(self):
        for first, second, expected in (
            ((5, 2, 1), (5, 2, 1), (2, 5)),
            ((5, 2, 0), (5, 2, 0), None),
            ((5, 0, 1), (5, 0, 1), None),
            ((4, 5, 1), (4, 5, 1), None),
            ((5, 2, 1), (5, 3, 1), None),
        ):
            with self.subTest(first=first, second=second):
                reader, check = self.reader(pack('<iiB', *first), pack('<iiB', *second))
                self.assertEqual(read_adventure_wave(reader), expected)
                self.assertEqual(reader._read_rift_context.call_args.args[0], 'gameRule')
                check.assert_called_once_with((100,))
