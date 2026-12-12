"""Read-only inventory for the four whole-repository engineering objectives.

Counts are transparent line metrics, not a claim of semantic code complexity.
Fix subjects and Hypothesis AST markers are discovery heuristics, not coverage.
"""
from __future__ import annotations

import argparse
import ast
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
FIX_WORDS = re.compile(r"\b(?:fix(?:es|ed)?|bug(?:fix)?s?)\b|修复|修正|纠正", re.I)
PROPERTY_NAMES = {"given", "rule", "invariant", "RuleBasedStateMachine"}


def count_lines(source: str) -> dict[str, int]:
    lines = source.splitlines()
    return {"physical_lines": len(lines), "nonempty_noncomment_lines": sum(
        bool(line.strip()) and not line.lstrip().startswith('#') for line in lines)}


def is_fix_candidate(subject: str) -> bool:
    return FIX_WORDS.search(subject) is not None


def property_markers(source: str) -> list[str]:
    tree = ast.parse(source)
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            values = node.bases if isinstance(node, ast.ClassDef) else node.decorator_list
            for value in values:
                value = value.func if isinstance(value, ast.Call) else value
                name = value.id if isinstance(value, ast.Name) else value.attr if isinstance(value, ast.Attribute) else ''
                if name in PROPERTY_NAMES:
                    names.add(name)
    return sorted(names)


def git(*args: str) -> str:
    return subprocess.check_output(['git', *args], cwd=ROOT).decode('utf-8')


def inventory() -> dict:
    tracked = sorted(path for path in git('ls-files', '-z').split('\0') if path.endswith('.py'))
    dirty = set(git('diff', 'HEAD', '--name-only', '-z').split('\0'))
    untracked = sorted(path for path in git('ls-files', '--others', '--exclude-standard', '-z').split('\0')
                       if path.startswith(('src/', 'tests/', 'tools/')) and path.endswith('.py'))
    files, groups, properties = [], defaultdict(lambda: defaultdict(int)), []
    missing = []
    for name in tracked:
        path = ROOT / name
        if not path.is_file():
            missing.append(name)
            continue
        data = path.read_bytes()
        source = data.decode('utf-8-sig')
        group = '/'.join(name.split('/')[:3]) if name.startswith('src/macroflow/') else name.split('/')[0]
        counts = count_lines(source)
        for key, value in counts.items():
            groups[group][key] += value
        groups[group]['files'] += 1
        files.append({"path": name, "sha256": hashlib.sha256(data).hexdigest(), "dirty": name in dirty, **counts})
        if name.startswith('tests/'):
            markers = property_markers(source)
            if markers:
                properties.append({"path": name, "markers": markers})
    candidates = []
    for line in git('log', '--all', '--format=%H%x09%s').splitlines():
        commit, subject = line.split('\t', 1)
        if is_fix_candidate(subject):
            candidates.append({"commit": commit, "subject": subject})
    return {
        "head": git('rev-parse', 'HEAD').strip(),
        "status_porcelain": git('status', '--porcelain=v1'),
        "metric_scope": "Currently present tracked Python files; docstrings count; untracked files reported separately.",
        "history_scope": "All locally reachable refs; subject heuristic only, neither every bug nor only bugs.",
        "groups": dict(sorted(groups.items())), "files": files, "missing_tracked_python": missing,
        "untracked_python": [{"path": name, "sha256": hashlib.sha256((ROOT / name).read_bytes()).hexdigest()}
                             for name in untracked],
        "fix_candidates": candidates, "property_test_candidates": properties,
        "coverage_warning": "AST markers do not establish historical bug, subsystem, or behavior coverage.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / '.tmp/all-scope/inventory.json')
    args = parser.parse_args()
    report = inventory()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({"head": report['head'], "groups": report['groups'],
                      "fix_candidates": len(report['fix_candidates']),
                      "property_test_candidates": len(report['property_test_candidates']),
                      "output": str(args.output.resolve())}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
