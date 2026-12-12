# Environment fixture isolation, bounded batch — 2026-12-03

## Scope

Only these three previously clean fixtures are changed:

- `tests/test_adventure_bridge.py`: setup LOCALAPPDATA scope.
- `tests/test_feishu_notifications.py`: setup flag scope and nested disable case.
- `tests/test_memory_plugin_discovery.py`: setup override scope and nested override case.

Add `tests/test_environment_fixture_isolation.py` and this report. No product,
global runner, Git configuration, pre-existing dirty source, or untracked compiler
test is edited. The shared repository can advance through coordinator work; this
batch owns only the five paths above. No commit or push was performed.

## Cause and minimal implementation

`patch.dict` restores the whole mapping at exit. Applied to actual `os.environ`
on Windows, this rewrites unrelated inherited empty values and can delete them
from the native process environment while the cached Python mapping still shows
`''`. This is why cached-mapping comparisons alone missed the failure.

Each owning module now receives a local `SimpleNamespace` whose only needed
attribute is `environ`, a copied ordinary dictionary. Preserve inherited values
and overlay only fixture-specific keys. Feishu and memory nested `patch.dict`
contexts now target that plain dictionary, not process state. Existing cleanup
lifetimes remain unchanged. No whole-module copying, os compatibility proxy,
global environment restoration, or product repair is introduced.

All existing business assertions are retained. Bridge packet handling and
diagnostic output, Feishu formatting/disable/worker behavior with mocked HTTPS,
and real plugin path/manifest/import validation still execute. The bridge's
unrelated local `import os` trace reads remain unchanged; they do not need the
fixture's temporary LOCALAPPDATA. These three owner modules require only Python
environment reads, not native inheritance of the synthetic values.

Reuse standard `patch.object`, `SimpleNamespace`, subprocess, unittest, and the
existing pinned Hypothesis dependency. [Python Mock documentation](https://docs.python.org/3/library/unittest.mock.html#patch.dict)
confirms dictionary restoration and scoped replacement capabilities.
[Hypothesis settings](https://hypothesis.readthedocs.io/en/latest/settings.html)
provide deterministic generated examples. No dependency was installed.
The earlier upstream investigation also checked
[Python os](https://docs.python.org/3.13/library/os.html),
[CPython's Windows putenv implementation](https://github.com/python/cpython/blob/3.13/Modules/posixmodule.c),
and [Microsoft's empty-value semantics](https://learn.microsoft.com/en-us/cpp/c-runtime-library/reference/putenv-s-wputenv-s?view=msvc-170).
The fixture is the owner of the defect; changing CPython or Git is unnecessary.

## New regression checks

- A 40-example generated property covers reader input dictionaries with Unicode
  keys, empty/Unicode values, and sequences of 1–6 actual fixture entries.
  An explicit mixed/repeated fixture sequence is included. Actual setup,
  representative business test methods, and cleanup run without per-example
  subprocess overhead. The property checks isolated copies, temporary overrides,
  preservation of unrelated values, owner restoration, and untouched actual
  Python environment identity.
- One native regression starts a fresh explicitly configured child, runs the
  original guarded runner, and executes actual bridge, Feishu-disable, and
  memory-override cases. Native grandchildren use default inheritance before
  the sequence and after each case. Empty and Unicode markers must survive.
  This does not mistake the parent's cached Python mapping for native state.
- The native regression was executed against the actual old fixtures before
  changing them: all three after-stage subcases lost the empty marker. The new
  test therefore demonstrated RED on the actual old behavior, not only a mock
  or hypothetical mutant. Prior diagnosis also isolated each old predecessor
  in a fresh process, establishing independent contamination.

## Original 27-site audit ledger and deferred scope

The preceding AST pattern scan found 27 matching sites in 17 files. This count
is a pattern-result inventory, not a complete repository invariant. Full detail
is retained in `.tmp/all-scope/test-environment/full5/classification.md` and
`ast-environ-patches-fast.json` beside it. Audit-time line numbers follow:

| File | Original lines | Status in this batch / requirement |
| --- | --- | --- |
| tests/run_headless.py | 148 | Deferred runner native-child Feishu policy; do not globally change it. |
| tests/test_adventure_bridge.py | 984 | Fixed local Python reader, 1 site. |
| tests/test_adventure_plugin.py | 1204,1228 | Deferred Python tick-error readers. |
| tests/test_adventure_recovery.py | 31 | Deferred explicit launch-env assembly, launch boundary mocked. |
| tests/test_feishu_notifications.py | 32,49 | Fixed local Python flag reader, 2 sites. |
| tests/test_game_server.py | 50,567 | Deferred explicit launch-env assembly; preserve output assertions. |
| tests/test_headless_environment_isolation.py | 18,29,78 | Deferred runpy/fake-Qt environment contracts. |
| tests/test_headless_gui_subprocess.py | 26,62,78 | Deferred policy/fake-OS scopes. |
| tests/test_memory_plugin_discovery.py | 21,50 | Fixed local Python override reader, 2 sites. |
| tests/test_microclient_cache_plugin.py | 59,68 | Deferred real Python profile reader, temporary file IO. |
| tests/test_qt_document_file_actions.py | 41,166 | Deferred Python SystemRoot reader plus actual native Qt platform selection. |
| tests/test_qt_python_workflow_page.py | 26 | Deferred native Qt initialization. |
| tests/test_qt_task_queue.py | 38 | Deferred native Qt initialization. |
| tests/test_script_picker_chapters.py | 144 | Deferred Python SystemRoot/no-launch contract. |
| tests/test_ssjj_aim.py | 833 | Pre-existing dirty file, untouched; native Qt initialization. |
| tests/test_ui_shell.py | 343 | Deferred explicit child-env assembly, Popen mocked. |
| tests/test_workshop.py | 161 | Deferred Python daily-file reader, worker lifetime. |

Five original sites are addressed; 22 original matching sites in 14 other files
remain out of scope. Actual Qt platform selection needs native semantics and
must not be replaced indiscriminately by a Python-only mapping fake. An
additional indirect clean caller, `tests/test_headless_process_boundaries.py`
`run_guarded`, invokes the global runner in-process with fake OS boundaries and
was independently shown to cause the same loss at nested runner exit. It is not
one of the 27 direct matches and is also deferred. This batch does not claim
that full-suite Git pollution is fixed.

## Exact commands and observed results

Run from project root with existing project dependency paths:

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
C:/Python313/python.exe tests/run_headless.py tests.test_environment_fixture_isolation.EnvironmentFixtureIsolationTests.test_actual_fixture_sequence_preserves_native_empty_and_unicode_values
C:/Python313/python.exe tests/run_headless.py tests.test_environment_fixture_isolation tests.test_adventure_bridge tests.test_feishu_notifications tests.test_memory_plugin_discovery
C:/Python313/python.exe tools/dev_check.py related tests.test_environment_fixture_isolation tests.test_adventure_bridge tests.test_feishu_notifications tests.test_memory_plugin_discovery tests.test_dev_environment_properties --timeout 180
C:/Python313/python.exe .tmp/all-scope/environment-fixtures/run_compiler_sequences.py
C:/Python313/python.exe -m py_compile tests/test_adventure_bridge.py tests/test_feishu_notifications.py tests/test_memory_plugin_discovery.py tests/test_environment_fixture_isolation.py
git diff --check -- tests/test_adventure_bridge.py tests/test_feishu_notifications.py tests/test_memory_plugin_discovery.py tests/test_environment_fixture_isolation.py
```

Observed outcomes:

- RED: `.tmp/test-logs/all-scope-env-fixtures-red.log`, exit 1, 1 test with
  3 failed subcases. Native empty marker becomes `None`; Unicode survives.
- GREEN: `.tmp/test-logs/all-scope-env-fixtures-green.log`, exit 0, 86 tests,
  no skips. All three complete existing modules and both new tests pass.
- First related run: `dev-check-related-1796297209972783300.json`, all stages
  exit 0, 118 tests. After matching original runner UTF-8 stream setup in the
  child probe, rerun final report
  `.tmp/test-logs/dev-check-related-1796297254612783200.json`: imports/tests/
  compile exit 0, 118 tests, no skips, 8.140 seconds for the test suite.
- Explicit py_compile and scoped diff check exit 0. Git notes that its normal
  next checkout may convert the memory test file from LF to CRLF; no diff-check
  error is reported.
- Initial scratch compiler-sequence capture failed with a UnicodeDecodeError
  (GBK stderr read as UTF-8), then TypeError from absent captured stderr. The
  scratch entry called `run_headless.main` directly and had omitted the UTF-8
  stream configuration from the real runner entry point. Corrected that entry
  configuration and reran; no product or compiler code was changed to do so.
- Final compiler-sequence driver exit 1; **this is not a passing compiler
  check**. In each of three fresh guarded sequences, before and after native
  markers remain `''`, temporary `git init` exits 0, and git stderr is empty.
  The actual unchanged compiler method gets past git init, then raises
  FileNotFoundError for
  `scripts/自动跑图/原生/工业/工业1/工业1.py`. Each sequence contains 4 tests:
  before probe, real predecessor, after probe pass; actual compiler errors.
  Detailed log: `.tmp/test-logs/all-scope-env-fixtures-compiler-sequence.log`;
  driver log: `all-scope-env-fixtures-compiler-driver.log`; structured evidence:
  `.tmp/all-scope/environment-fixtures/compiler-sequence.json`.

## Limits and handoff

No full suite, visible UI, real input, game/protocol operation, dependency
installation, build, commit, or push was run. Pure Python native-child inheritance
and temporary-repository git commands are the only native process probes.
No missing script is restored and no compiler assertion is weakened. Remaining
pollution sources and the actual compiler FileNotFoundError are explicitly
unresolved. The coordinator owns fresh independent acceptance and integration.
