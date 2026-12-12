# Fresh single-key module lookup performance

## Scope and status

This is one bounded stage of the ongoing performance goal, not completion of that goal. Implementation and local verification are frozen for independent review. No independent acceptance verdict or commit is issued by the implementer.

Only `core/storage.py`, `core/modules.py`, and `execution/player/image.py` change production behavior. Every lookup still reads and parses the current JSON file once. The optional `load_module_objects(key=...)` narrows normalization to the requested module, its direct recognition binding, and both built-ins. The default no-argument loader still normalizes the full repository for editors and writers.

The action is normalized before its `recognition_key` is selected. Both objects come from the same raw read. Existing strict/legacy normalization, invalid-entry handling, obsolete fixed-name removal, custom built-ins, default seeding, read warnings, and resolver errors remain in the existing implementations. There is no cache, file stamp shortcut, recursive dependency framework, Rust port, new package, file-format change, or change to guard/script-repeat freshness.

Reuse: existing `_read_module_repository`, `_normalize_module_repository`, `_normalize_object`, and recognition resolution. The official [Python 3.13 JSON API](https://docs.python.org/3.13/library/json.html) already supplies the parser; replacing it does not address the dominant normalization/deepcopy work. No third-party license or installation is introduced. Existing [deep-copy semantics](https://docs.python.org/3.13/library/copy.html) are retained rather than replaced with shared mutable results.

## Regression evidence

All evidence is under `.tmp/perf-remaining-20261129/lookup-implementation/`; test logs are under `.tmp/test-logs/`.

- Initial clean target hashes: `initial-sha.json`.
- Meaningful structural RED: `perf-remaining-lookup-impl-red.log`. Each actual runtime path normalized 242 entries, failing the bound of four. The proposed keyword API also raised the expected pre-implementation `TypeError`; these are explicitly recorded, not described as passing tests.
- First GREEN: `perf-remaining-lookup-impl-green.log`, 214 tests, zero failures/errors, two skips.
- Final focused GREEN: `perf-remaining-lookup-impl-focused.log`, 287 tests, zero failures/errors, six skips.
- Final `tools/dev_check.py related` focused run: 356 tests, zero failures/errors, six skips; imports and compilation both exit 0. Report: `dev-check-related-1795934981095474900.json`.
- `git diff --check` on the five implementation/test files exits 0. Git reports only configured LF-to-CRLF notices.

The new 12-test module exercises bounded normalization/read count, complete values against full normalization, strict/legacy entries, missing/disabled/wrong-kind references, action and recognition snapshot consistency, default/custom built-ins, obsolete fixed names, corrupt JSON/UTF-8/non-dict/read-error warning parity, missing files, edit/replacement/deletion/path-switch visibility, independent nested returned data, and unchanged full-load/save preservation. Bound execution callbacks and errors are compared against full-repository resolution with pure execution stubs. The existing snapshot test retains its exactly-one-load assertion, updated only to expect `key='a'`.

The focused development check also includes every actual `test_row_list_*` and `test_script_ref_*` method in `tests.test_player.PlayerTests` (44 methods; exact names in `player-checks.txt`). Existing module-redesign tests cover stop/pause/continuous detection timing with controlled clocks and stubbed recognition.

### Broad related run is not all green

A wider related run, including the complete `tests.test_player`, ran 728 tests: three failures, 25 errors, eight skips. Its log is `dev-check-related-1795934677808227200-tests.log`. Imports passed; its fail-fast runner did not reach compilation.

The same existing tests were then run with only the three task-owned production modules and the pristine snapshot assertion loaded directly from `b9a25ab4` through `baseline_tests.py`. All other sources and dirty tests remained identical. Baseline: 717 tests, the same three failures, 25 errors, eight skips. All 28 failing case names, categories and final exception messages match exactly; see `wide-baseline-comparison.json`. The extra 11 current tests in that broad run passed. The twelfth test was added afterward and is covered by both final green runs. This is measured differential evidence, not an assumption that failures are historical. No failing test was changed or removed.

The three failures are the existing process-absence plugin expectation, ambiguous action-name wording, and image-inventory adoption status. The 25 errors are one old search/wait module fixture plus 24 player fixtures that fail strict action-module lookup. Their full names and messages remain in the comparison JSON and both raw logs. These failures remain unresolved outside this stage's scope.

## Complete-path measurements

Exclusive Python 3.13 run after other diagnostic/test workers stopped. Baseline functions were extracted unchanged from `b9a25ab4` using their AST, with separate module globals and the unchanged existing dependencies. Current code is the frozen candidate. Both read the same unmodified copy of the actual repository on every call:

- 147,067 bytes, 242 raw entries.
- SHA-256 `047848b443c6cfd96d27349bfacdc40d3545596276409f68bbf49908b58b2139`.
- The original `template_regions.json` was read only; its SHA-256 was checked unchanged after measurement.
- Five alternating pairs per workload, reversing baseline/current order every second pair, after one warmup each. No profiler, normalization counter, mock-call recorder, or preloaded module mapping is used during timing.
- The real row-list loop runs five or 20 constructed rows. Only capture, separator stabilization and image matching are plain pure callbacks. Left-hit/right-miss forces both conditions on every row. File reads, JSON parsing, normalization, region translation, tracing, status/failure callbacks and retained full results are inside timing. This is a pure-data representative operation, not measured game FPS or capture/OCR throughput.

| Workload | Baseline median ms | Current median ms | Speedup |
| --- | ---: | ---: | ---: |
| 20 image-recognition lookups | 45.8165 | 18.0295 | 2.541x |
| 20 disabled-action error lookups | 47.2836 | 18.2895 | 2.585x |
| Real row-list loop, 5 rows / 10 conditions | 24.3340 | 9.4656 | 2.571x |
| Real row-list loop, 20 rows / 40 conditions | 97.7434 | 38.7548 | 2.522x |

Separate instrumented counting, not mixed with wall-clock samples:

| Workload | Reads before / after | Normalized entries before / after | Capture stubs before / after |
| --- | ---: | ---: | ---: |
| 20 recognition lookups | 20 / 20 | 4,840 / 60 | 0 / 0 |
| 20 disabled-action lookups | 20 / 20 | 4,840 / 80 | 0 / 0 |
| 5-row loop | 10 / 10 | 2,420 / 30 | 1 / 1 |
| 20-row loop | 40 / 40 | 9,680 / 120 | 1 / 1 |

Both custom built-ins exist in the actual JSON, so recognition lookups normalize three raw entries and action lookups four. Every counted repository read also corresponds to exactly one `Path.read_bytes` call.

Complete Python values and exception types/messages match across all 242 actual keys plus missing/obsolete-key probes (244 cases), in `all-actual-key-parity.json`. Every timed sample retains its complete lookup results or row events, translated regions, callback arguments and return value in `benchmark-results.json`; these were compared before serialization. All row snapshots are cleared as before.

All configured actions in this repository are disabled. The disabled-action workload measures the unchanged rejection path, not active gameplay. An initial harness wrongly assumed an enabled action existed and stopped with `StopIteration` before any timing. That failure is retained in `perf-remaining-lookup-impl-benchmark.log`; the corrected complete run is `perf-remaining-lookup-impl-benchmark-2.log`.

The local operation target of at least 2x is met in these samples. Earlier investigation measured 78.116 ms for 20 queries in a different run; speedup here uses the paired 45.8165 ms baseline, not that earlier number.

## Reproduction and boundaries

Environment:

```powershell
$env:PYTHONPATH = "$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY = "$PWD/.tmp/hypothesis"
```

The benchmark command is:

```powershell
C:/Python313/python.exe .tmp/perf-remaining-20261129/lookup-implementation/benchmark.py
```

The final related-check command uses these complete modules and the recorded player method list:

```powershell
$playerChecks = Get-Content .tmp/perf-remaining-20261129/lookup-implementation/player-checks.txt
C:/Python313/python.exe tools/dev_check.py related `
  tests.test_module_lookup_performance tests.test_module_redesign tests.test_module_objects `
  tests.test_module_binding_schema tests.test_module_storage_recovery tests.test_module_integrity `
  tests.test_module_copy tests.test_module_library_performance tests.test_module_match_diagnostics `
  tests.test_module_recheck tests.test_module_timing_and_preview `
  tests.test_guard_live_modules tests.test_workflow_live_script @playerChecks --timeout 180
```

Exact expanded import/test/compile argv are in the corresponding development-check JSON reports and log headers. `commands.json` records the direct regression/baseline/benchmark commands too. Source/test hashes are frozen in `source-freeze-sha.json`; the final seven-file task manifest includes this report and the plan.

Not run here: full repository suite, live game/capture/input/OCR, GUI/QApplication, screenshots, EXE/ZIP builds, account/network operations, push, or independent acceptance. Existing six focused/eight broad skips remain skips. No real settings/library files or unrelated changes were edited. The coordinator owns final review, any additional regression scope, task-only commit, and overall goal status.
