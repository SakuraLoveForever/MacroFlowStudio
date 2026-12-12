"""Contracts for the read-only whole-repository inventory."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import audit_all_scope
from tools.audit_all_scope import count_lines, is_fix_candidate, property_markers


class AuditAllScopeTests(unittest.TestCase):
    def test_line_metrics_keep_docstrings_and_inline_comments(self):
        self.assertEqual(count_lines('# comment\n\n"""doc"""\nx = 1 # inline\n'),
                         {"physical_lines": 4, "nonempty_noncomment_lines": 2})

    def test_empty_source_has_zero_lines(self):
        self.assertEqual(count_lines(''), {"physical_lines": 0, "nonempty_noncomment_lines": 0})

    def test_candidate_search_is_explicitly_subject_heuristic(self):
        for subject in ('fix: a', 'Fix held key', '修复逻辑', 'test: bug regression'):
            self.assertTrue(is_fix_candidate(subject), subject)
        for subject in ('prefix names', 'feat: add button', 'docs: before/after'):
            self.assertFalse(is_fix_candidate(subject), subject)

    def test_property_markers_are_ast_based_not_comment_search(self):
        source = '# @given ignored\nfrom hypothesis import given\n@given(x=values)\ndef test_x(x): pass\n'
        self.assertEqual(property_markers(source), ['given'])

    def test_qualified_stateful_markers(self):
        source = 'class Machine(stateful.RuleBasedStateMachine):\n @stateful.invariant()\n def valid(self): pass\n'
        self.assertEqual(property_markers(source), ['RuleBasedStateMachine', 'invariant'])

    def test_inventory_keeps_dirty_hashes_missing_files_and_untracked_separate(self):
        answers = {
            ('ls-files', '-z'): 'src/a.py\0src/deleted.py\0tests/test_a.py\0',
            ('diff', 'HEAD', '--name-only', '-z'): 'src/a.py\0src/deleted.py\0',
            ('ls-files', '--others', '--exclude-standard', '-z'): 'src/new.py\0notes.txt\0',
            ('log', '--all', '--format=%H%x09%s'): 'abc\tfix: a\ndef\tfeat: b\n',
            ('rev-parse', 'HEAD'): 'head\n',
            ('status', '--porcelain=v1'): ' M src/a.py\n',
        }
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'src').mkdir()
            (root / 'tests').mkdir()
            (root / 'src/a.py').write_text('x = 1\n', encoding='utf-8')
            (root / 'src/new.py').write_text('y = 2\n', encoding='utf-8')
            (root / 'tests/test_a.py').write_text('@given(x=values)\ndef test_x(x): pass\n', encoding='utf-8')
            before = sorted(str(path.relative_to(root)) for path in root.rglob('*'))
            with patch.object(audit_all_scope, 'ROOT', root), patch.object(
                    audit_all_scope, 'git', side_effect=lambda *args: answers[args]):
                report = audit_all_scope.inventory()
            self.assertEqual(before, sorted(str(path.relative_to(root)) for path in root.rglob('*')))
        self.assertEqual(report['head'], 'head')
        self.assertEqual(report['missing_tracked_python'], ['src/deleted.py'])
        self.assertTrue(report['files'][0]['dirty'])
        self.assertEqual(len(report['files'][0]['sha256']), 64)
        self.assertEqual(report['untracked_python'][0]['path'], 'src/new.py')
        self.assertEqual(report['fix_candidates'], [{'commit': 'abc', 'subject': 'fix: a'}])
        self.assertEqual(report['property_test_candidates'][0]['markers'], ['given'])
