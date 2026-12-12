# L3 test environment isolation — 2026-12-03

## Scope and cause

Baseline: `2f46b972`. This batch changes only
`tests/test_dev_validation.py`, adds `tests/test_dev_environment_properties.py`,
and writes this report. Scratch evidence is under
`.tmp/all-scope/test-environment/`; logs remain in `.tmp/test-logs/`.

The original environment test used `patch.dict(os.environ, ...)`. Its exit
restores the whole dictionary, not merely PYTHONPATH. That mutates the native
process environment. On Windows, rewriting an inherited empty value deletes
the native entry while Python's cached mapping can still report an empty string.
The coordinator's original probe reproduced git exit 0 before the test and
exit 128 afterward (`missing config value GIT_CONFIG_VALUE_0`), even though the
Python mapping still listed empty keys 0 and 5. See
`.tmp/test-logs/all-scope-git-env-pollution-probe.log`.

The owning fixture now replaces only `dev_check.os` with a `SimpleNamespace`
containing a normal dictionary and the existing `pathsep`. All four original
environment assertions remain unchanged. The real `environment()` function
still executes; no actual process variable is edited by this fixture.

## Upstream reuse and implementation decision

- [Python 3.13 os documentation](https://docs.python.org/3.13/library/os.html)
  documents the environment cache and the automatic putenv calls on mutation.
- [Mock patch.dict documentation](https://docs.python.org/3/library/unittest.mock.html#patch.dict)
  documents full dictionary restoration. Standard `patch.object` and
  `SimpleNamespace` already provide the needed local boundary replacement.
- [CPython 3.13 posixmodule.c](https://github.com/python/cpython/blob/3.13/Modules/posixmodule.c)
  implements Windows putenv with `_wputenv` and notes that it updates both the
  native process environment and CRT copies.
- [Microsoft CRT documentation](https://learn.microsoft.com/en-us/cpp/c-runtime-library/reference/putenv-s-wputenv-s?view=msvc-170)
  documents removal when the value is empty.

The defect is an over-broad test fixture, not development environment assembly
or Git configuration. Therefore no CPython patch, Git setting change, product
change, new dependency, global repair, or compatibility layer is warranted.
Generated checks reuse the existing pinned Hypothesis dependency.

## Regression coverage

1. Deterministic generated calls to the actual `environment()` cover arbitrary
   empty and Unicode values, original-input preservation, output-copy
   independence, path prefix ordering, existing PYTHONPATH preservation,
   Feishu disable flag and Hypothesis storage directory. An explicit Unicode
   and empty-value example supplements the 60-example generation budget.
2. A missing-PYTHONPATH example retains other empty/Unicode inputs and checks
   the existing trailing separator behavior; no behavior change is proposed.
3. A pure Python subprocess starts with an explicit empty native marker and a
   Unicode marker. It probes inherited values in native children before and
   after executing the actual original test method. Probes use default native
   inheritance, not an explicit environment copied from the Python mapping.
   This tests the observed failure mechanism rather than only cached values.

The regression was run before the fix against the actual old test. It failed
because the second native probe returned `None` instead of `''`. No source
rollback or product mutation was needed. All subprocesses are pure Python;
the separate sequence probe also runs read-only `git rev-parse HEAD`.

## Exact verification commands and results

Direct guarded commands use:

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
C:/Python313/python.exe tests/run_headless.py tests.test_dev_environment_properties
C:/Python313/python.exe tests/run_headless.py tests.test_dev_validation tests.test_dev_environment_properties
C:/Python313/python.exe .tmp/all-scope/test-environment/sequence_probe.py
C:/Python313/python.exe tools/dev_check.py related tests.test_dev_environment_properties tests.test_industrial1_modules tests.test_industrial_contract_properties --timeout 180
C:/Python313/python.exe -m py_compile tests/test_dev_validation.py tests/test_dev_environment_properties.py
git diff --check -- tests/test_dev_validation.py tests/test_dev_environment_properties.py
```

- RED, `.tmp/test-logs/all-scope-l3-red.log`: exit 1, 3 tests, 1 failure.
  Native marker before `''`, afterward `None`; Unicode survives. Both direct
  environment properties passed. This is the only failed check in this batch.
- GREEN, `.tmp/test-logs/all-scope-l3-green.log`: exit 0, 22 tests, no skips.
  Existing test module executes before the native-child regression.
- Sequence, `.tmp/test-logs/all-scope-l3-sequence.log`: exit 0, 1 guarded test.
  Read-only git before and after the actual original test both exit 0, produce
  HEAD `2f46b972b20887b135785b372346a2dec9c3b29c`, and have empty stderr.
  The scratch script invokes the unchanged headless runner and keeps its guards.
- Related report,
  `.tmp/test-logs/dev-check-related-1796295986804629900.json`: imports/tests/
  compile all exit 0. Tests: 50, no skips, 5.188 seconds. Corresponding stage
  logs share this prefix. Timeout-fixture diagnostic lines within
  test_dev_validation are expected asserted outcomes, not runner timeouts.
- Explicit py_compile and scoped git diff --check both exit 0.

## Limits and handoff

No full suite, UI, input, game process, protocol operation, build, commit, or
push was run. No change was made to `tools/dev_check.py`, global Git config,
unrelated dirty files, or the pre-existing untracked compiler test. These
results do not establish that every full-suite compiler/Git failure is fixed;
that needs its own actual rerun. This report hands implementation evidence to
the coordinator for fresh independent acceptance, not a reviewer verdict.
