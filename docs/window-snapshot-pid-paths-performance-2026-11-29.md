# Window snapshot process-image identity reuse — 2026-11-29

## Scope and decision

Implementation baseline: `e79635056bf7c250bf9880642985cbb9d001af07` plus the existing dirty tree. Only `src/macroflow/input/wininput.py`, `src/macroflow/execution/microclient_window_tools.py`, the new `tests/test_window_snapshot_pid_paths.py`, this report and the assigned plan belong to this implementation. Existing window-tool tests did not patch the former process-path use site and remain byte-identical. No commit, push, packaging or application launch was performed by the implementer. Independent acceptance and the coordinator's combined regression remain separate gates.

The rejected bare-PID memo must not return: an exited old non-target process can release its PID between `EnumWindows` and a later `EnumChildWindows`; a new cross-process child may then own that PID. The old HWND is destroyed and the new child has a different HWND. No living window changes creator. Keeping a positive-query handle until this complete snapshot ends prevents that later memo aliasing. This does not make initial PID-read/OpenProcess atomic, preserve an HWND after return, or secure subsequent window operations.

Reuse: the existing `QueryFullProcessImageNameW` API accepts the existing `PROCESS_QUERY_LIMITED_INFORMATION` right, and Python's standard-library `ExitStack.callback`/`pop_all` covers cleanup and ownership transfer. No dependency, adapter, lock, polling, wait or exit-code query was added. Microsoft explains that outstanding process-object handles retain the PID; this is the basis for pinning, not an empirically assumed PID-allocation probability. Sources: [QueryFullProcessImageNameW](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-queryfullprocessimagenamew), [PID lifetime](https://devblogs.microsoft.com/oldnewthing/20110107-00/?p=11803/), [Python 3.13 ExitStack](https://docs.python.org/3.13/library/contextlib.html#contextlib.ExitStack.pop_all). The prior source-derived spike and its rejected naive result remain in `.tmp/perf-remaining-20261129/platform-identity/report.md`; its 3.6086x pin result is historical prototype evidence, not this production result.

## Production change

`get_process_image_path(process_id)` keeps its public signature and zero-PID/open-failure/try-finally-close behavior. Its query body is extracted once to `_query_process_image_path(handle) -> str`, which neither opens nor closes a caller-owned handle.

Each `Win32WindowSource.snapshots()` creates a private dictionary and outer `ExitStack`. On a new PID, it opens a non-inheritable query-limited handle. An inner stack immediately owns cleanup. A nonempty image transfers cleanup to the snapshot stack and memoizes the path, including non-target images. Empty/failed queries close immediately and are not cached. All pins close exactly once before normal return or Python unwinding. Reentrant calls, separate instances and later calls own separate state.

The original per-HWND owner read, target class/title/geometry/visibility/minimized reads, ordering, case/filter behavior and descendant dedup remain. Only process-image query work is reused. The only production caller is `MicroClientWindowTools.snapshot`; `main`, `hide_auxiliary`, `lock_client_size` and `keepalive_tick` consume it. Guard `step_once` also obtains a snapshot before later mutations; size/keepalive still rediscover. No whole-snapshot retention or 0.4/2/1-second cadence was changed. No window-control/process-control/repair/registry/proxy code was changed.

## TDD and resource evidence

Evidence folder: `.tmp/perf-remaining-20261129/platform-pid-implementation/`; logs: `.tmp/test-logs/platform-pid-*.log`.

- Baseline copied exact two source files and the existing window-tool test, and hashed all 1,131 existing source/test files in `baseline.json`/`before/`.
- Baseline original headless runner: four original window/resident modules, 68 tests, PASS.
- Formal RED before source edits: 22 new tests, 9 failures and 2 missing-private-helper errors, exit 1. Repeated queries and absent lifecycle pins failed as expected. The naive classifier's legal PID-reuse countermodel is asserted independently, rather than treating mutable HWND ownership as a valid fixture.
- A first source-edit script extracted the helper but then stopped on a newline mismatch (the two original files use different newline styles). An intermediate test run still had 9 snapshot failures, exit 1. Both the script error and the failed test log are retained; this was not a passing phase. Source editing was corrected to preserve each original newline convention.
- Formal GREEN and final strengthened checks: 22 tests, PASS. Five public-helper paths, two caller-owned-helper paths and the unchanged signature are covered. PID zero is checked to make no open attempt. Snapshot tests cover resources, target fields/order, positive non-targets, case/custom filters, PID zero, invisible tops, repeated children, cross-call identity and all target-field refresh, separate instances and reentrancy. Empty/open failures release resources before the next owner observation. The reentrant inner call releases only its own handle.
- `frozen_fake_comparison.py` loads the exact original window module and original inline-query public helper from `before/`, then runs the current production method against the same fake API scenarios. All eight cases have equal rows, errors and every target metadata-read count, with every owned handle closed exactly once. No native I/O or process/window creation occurs. The fake kernel only allows PID reuse after exit and final handle release.

| Frozen original/current case | Queries | Successful opens/closes | Peak owned | Owned after |
| --- | ---: | ---: | ---: | ---: |
| Positive success | 4 / 2 | 4 / 2 | 1 / 2 | 0 / 0 |
| Empty then success | 4 / 3 | 4 / 3 | 1 / 2 | 0 / 0 |
| Open failure then success | 3 / 2 | 3 / 2 | 1 / 2 | 0 / 0 |
| Query exception after earlier pin | 3 / 2 | 3 / 2 | 1 / 2 | 0 / 0 |
| EnumWindows returns false | 2 / 1 | 2 / 1 | 1 / 1 | 0 / 0 |
| EnumWindows wrapper exception | 1 / 1 | 1 / 1 | 1 / 1 | 0 / 0 |
| Child wrapper exception | 3 / 2 | 3 / 2 | 1 / 2 | 0 / 0 |
| Target metadata exception | 1 / 1 | 1 / 1 | 1 / 1 | 0 / 0 |

The false-enumeration test preserves the existing partial-output behavior. Wrapper-exception cases validate Python resource unwinding, not a claim that every native callback failure raises a Python exception.

## Commands and observed outcomes

Common PowerShell environment: `$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"`; `$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"`.

1. `C:/Python313/python.exe tests/run_headless.py tests.test_microclient_window_tools tests.test_resident_services tests.test_resident_settings_persistence tests.test_resident_status_performance` — exit 0, 68 tests, `platform-pid-baseline.log`.
2. `C:/Python313/python.exe tests/run_headless.py tests.test_window_snapshot_pid_paths` — formal RED exit 1 (22 tests, 9 failures/2 errors), intermediate exit 1 (9 failures), then GREEN/final exit 0 (22 tests). Logs `platform-pid-formal-red.log`, `platform-pid-formal-green.log`, `platform-pid-formal-green2.log`, `platform-pid-formal-final.log`.
3. `C:/Python313/python.exe tests/run_headless.py tests.test_window_snapshot_pid_paths tests.test_microclient_window_tools tests.test_scaling_and_tools_guard tests.test_resident_services tests.test_resident_settings_persistence tests.test_resident_status_performance tests.test_external_plugins` — exit 0, 160 tests, `platform-pid-related.log`.
4. `C:/Python313/python.exe .tmp/perf-remaining-20261129/platform-pid-implementation/frozen_fake_comparison.py` — exit 0, eight comparison paths, `platform-pid-frozen-fake-comparison.log` and final rerun `platform-pid-frozen-fake-comparison-final.log`.
5. `C:/Python313/python.exe -c "from importlinter.cli import lint_imports_command; lint_imports_command()" .importlinter --cache-dir .tmp/import-linter-cache` — exit 0, 3 contracts kept, 0 broken; `platform-pid-imports.log`.
6. `C:/Python313/python.exe -m compileall -q src tests/test_window_snapshot_pid_paths.py` — exit 0; `platform-pid-compile.log`.
7. `git diff --check -- src/macroflow/input/wininput.py src/macroflow/execution/microclient_window_tools.py tests/test_window_snapshot_pid_paths.py` — exit 0; `platform-pid-diffcheck.log`.

## Complete native measurement

The coordinator granted an exclusive window after the independent metadata measurement released its window. `C:/Python313/python.exe .tmp/perf-remaining-20261129/platform-pid-implementation/paired_production_bench.py` exited 0; the native window was immediately released. Evidence: `paired-production-snapshots.json` and `.tmp/test-logs/platform-pid-native-paired.log`.

The benchmark loads the exact frozen original complete window module and original public **inline-query** helper, not old snapshots calling the new helper. Frozen compilation uses the original source filenames/package/`__file__`; namespaces are stable before timing. Imports/construction are outside the timer; all enumeration/Open/Query/Close/ExitStack cleanup are inside. Five interleaved pairs retain first/unfavorable samples; full field comparison stays in memory, and only aggregate counts/times/equality plus source-code hashes are saved. No extra rights or native API, process/window creation or actual churn was used.

| Pair | Order | Frozen original ms | Production pinned ms | Full rows equal in memory |
| ---: | --- | ---: | ---: | --- |
| 1 | original / pinned | 14.7113 | 3.7552 | true |
| 2 | pinned / original | 12.8145 | 3.4631 | true |
| 3 | original / pinned | 14.3020 | 3.8732 | true |
| 4 | pinned / original | 13.0445 | 3.5103 | true |
| 5 | original / pinned | 13.9381 | 5.9096 | true |

Medians: **13.9381 ms to 3.7552 ms, 3.71168x** for this complete no-target snapshot discovery/filtering call. The slower fifth candidate sample is retained. All ten timed calls had **zero real targets**, so native row equality here is empty-row equality, not verification of live target fields, descendants or churn. This is not a guard-tick, game or application speedup claim; it is also not the earlier prototype's 3.6086x or rejected naive 4.222x result.

Independent resource accounting, outside those timed calls:

| Count | Frozen original | Production pinned |
| --- | ---: | ---: |
| Open attempts / successful opens | 609 / 609 | 94 / 94 |
| Image queries | 609 | 94 |
| Close attempts / successful closes | 609 / 609 | 94 / 94 |
| Peak owned handles | 1 | 94 |
| Owned handles after return | 0 | 0 |

Both calls closed every acquired handle successfully. These counts are separate transient observations, not a promise that each timed call observed the exact same windows/PIDs. Pinning trades more simultaneous query-only handles during the call for fewer image queries; no handle survives return.

## Boundaries and handoff

No full suite was run by this worker; the coordinator owns the combined run after both implementations freeze. The coordinator reported existing full-suite failures/errors/skips; this report makes no whole-repository-green claim. Native target fields/children, actual PID churn, actual callback error delivery and complete guard/game behavior remain untested. No GUI/QApplication/Tk/widget was created, no screenshot/capture/native input/hooks ran, and no game/account network request, service operation, cleanup, registry or proxy change was performed (official documentation was browsed for reuse research). Fake tests use only owned fixtures.

The pre-freeze drift check finds only the two assigned sources plus the other worker's declared `services/interval_plugins.py`, `tests/test_interval_condition_scaling.py` and `tests/test_module_reference_audit.py`. All other pre-existing source/test bytes remain unchanged. At implementation handoff fresh reviewer acceptance was pending; the implementer did not issue it. Overall performance goal remains ACTIVE.

## Independent verification and combined regression

The fresh round-one reviewer independently ran 185 related headless tests, all passing, including the 22 new tests. Import Linter kept all three contracts; compilation and scoped diff checks passed. Five reviewer-only contract tests additionally cover 100 seeded all-field/order fixtures, eight metadata-error boundaries, open/query/BaseException cleanup and continued cleanup after a close wrapper raises. The existing maintained window-tool tests remain byte-identical. Evidence: `.tmp/perf-remaining-20261129/platform-pid-review1/REPORT.md`.

In its separate exclusive native window, the reviewer retained five complete interleaved pairs: medians **13.1032 to 3.8102 ms (3.43898x)**. All real targets were zero and all row comparisons stayed in RAM. Separate original/current opens, queries and closes were 609/94; peak owned handles 1/94 and remaining handles 0/0. These independent observations confirm the bounded no-target snapshot gain, not actual target/child/churn, guard or game performance. Raw samples, first/unfavorable observations and only aggregate native data are retained in `platform-pid-review1/paired-production-snapshots.json`.

The coordinator's unchanged full runner completed **8,827 tests in 425.074 seconds: 64 failures, 151 errors, 278 skipped** (process exit 1 / 428.771 seconds). All 213 previous FAIL/ERROR identities remain; two additional failures occurred at `test_automatic_workflow_handoff_keeps_the_used_lobby_replay` and `test_every_generic_os_input_action_is_rejected_at_real_service_entry (kind='key_press')`. This is not a green full suite. Raw log: `.tmp/test-logs/dev-check-full-1795944294213308900-tests.log`.

Frozen-before/current narrow runs each passed both tests naturally. Applying the same owned playback-thread exit-delay fixture reproduced both original assertion sites on both versions, with `finished=true` while `running=true`; fixed seed 0 includes `key_press`. The modified candidate functions were not called in those profiled probes. Six valid runs preserved all 1,133 current source/test hashes. This establishes an existing lifecycle window, **not the exact scheduler cause of the original full run or unchanged race probability**. The playback code and original failure tests were not modified. Full identity comparison, raw diagnostic setup failures and before/current evidence remain in `next-batch/combined-full-comparison.json` and `next-batch/regression/report.md`.

At the first independent verdict, sources/tests remained frozen at their original implementation hashes and the six-file candidate received PASS. The subsequent real staged preflight found one extra blank line at EOF in the new test, which earlier working-tree diff checks had not covered while that file was untracked. No commit occurred; the task-only index was restored empty. The failure is retained in `.tmp/test-logs/next-batch-staged-preflight.log`.

The mechanical correction removes only the final two-byte CRLF from `tests/test_window_snapshot_pid_paths.py`, leaving its existing last effective line ending and every other byte unchanged. Its AST and executable behavior are unchanged; production sources, all other maintained tests and benchmark inputs remain frozen. A fresh round-two reviewer must cover this latest test/report/plan version, including an actual staged check, before commit. The original round-one PASS is not reused as approval for changed test bytes. Correction evidence is under `next-batch/eof-fix/`; no live validation or overall-goal completion is implied.
