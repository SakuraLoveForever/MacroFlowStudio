# Window Snapshot PID Path Reuse Plan

> Execute only the assigned implementation or fresh independent-review phase. Do not recursively dispatch.

**Goal:** Remove repeated executable-image queries for one PID inside one read-only snapshot. Keep Python and existing native APIs; do not cache windows across operations or reduce polling.

**Status:** Production implementation and focused checks complete; native measurement complete; fresh independent acceptance pending. Baseline `e7963505` plus the pre-existing dirty tree. Overall goal stays ACTIVE.

## Evidence and design

The original path-only PID memo is **NoGo**. A documented-contract model proves that an old process can exit after top-level enumeration, its PID can be reused by a new cross-process child created before child enumeration, and the naive memo misclassifies that new child. No existing HWND changes owner. This is a model of allowed Windows behavior, not live churn reproduction.

The new prototype pins successful process-image identity by retaining its query-only process handle for this one snapshot. Five alternating complete native calls measured 17.1274 to 4.7463 ms, about 3.6086x. Separate accounting: original 619 opens/queries/closes and peak one owned handle; pinned 97 and peak 97; both return with zero owned handles. Real targets were zero. Target/child fields and churn use fake APIs; do not claim whole-guard/game gains or reuse the naive 4.222x figure. Evidence: `.tmp/perf-remaining-20261129/platform-identity/report.md`.

Extract `_query_process_image_path(handle) -> str` in wininput, querying but never closing a caller-owned handle. The existing public `get_process_image_path(pid)` keeps its signature and open/query/finally-close behavior through that shared implementation. Snapshot opens only QUERY_LIMITED_INFORMATION, keeps successful-path handles in a call-local ExitStack and closes failed/empty queries immediately. Preserve fresh per-HWND PID/title/class/geometry/visibility and descendant dedup. No handle or path survives the call, no extra rights or polling changes.

Reuse research: [Microsoft QueryFullProcessImageName](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-queryfullprocessimagenamew), [Microsoft PID lifetime explanation](https://devblogs.microsoft.com/oldnewthing/20110107-00/?p=11803), and Python 3.13 ExitStack/pop_all. Existing psutil oneshot does not remove repeated calls through this facade. Use the current native APIs and standard library, not an adapter, framework or Rust.

## Ownership and acceptance

- Production: `src/macroflow/execution/microclient_window_tools.py` snapshot method and `src/macroflow/input/wininput.py` shared handle-query extraction only.
- New tests: `tests/test_window_snapshot_pid_paths.py`.
- Report: `docs/window-snapshot-pid-paths-performance-2026-11-29.md`, plus this plan. Coordinator owns coverage.
- Preserve all other dirty files. Do not change cadence, start/tick/step, hide/size/keepalive, repair, registry/proxy, cleanup or process-control code.

- [x] Capture exact source/test/Git baseline and inspect every snapshot caller.
- [x] Formal TDD on the actual method with fake user32/callbacks: repeated top/child PID queries fail before reuse, then pass. No native constructor needed.
- [x] Prove the naive lifecycle counterexample and pinned result; cover ordering/all fields, duplicate children, filters/case/PID0, positive non-targets, empty/open failure then success, query/metadata/enumeration exceptions, cross-call image/geometry changes, reentrancy and separate ownership. Keep per-HWND PID/target reads and close all acquired handles without double close.
- [x] Implement only call-local successful-path reuse with identity-pinning handles and the shared query primitive. Test the old public helper's zero/success/empty/error close contract and the new private helper's nonownership.
- [x] Run relevant original headless window/guard/resident suites, import checks, project compilation and scoped whitespace checks. Attribute old failures exactly.
- [x] In a coordinator-granted exclusive window, run five alternating full original/current read-only native calls using the already inspected safe entry. Preserve first/unfavorable samples. Compare rows in memory; save aggregate counts/times/equality only, never real paths/titles/PIDs/handles. Instrument separately from timing and report target coverage honestly.
- [ ] Freeze evidence and obtain a fresh reviewer PASS within three rounds before a task-only coordinator commit. Full combined regression is coordinated with the independent interval-owner task; stage results never complete the global goal.

## Restrictions

Use Windows Python 3.13 and the original headless runner. No application/widget creation, screenshot/capture, native input/hooks, live game/account/network/request, actual guard start, window control, cleanup, registry/proxy work, dependency install, packaging, push or worker commit. Fake-IO unit services and owned temporary files are permitted. Logs go to `.tmp/test-logs/`; diagnostics to `.tmp/perf-remaining-20261129/platform-pid-implementation/`.

The full performance goal remains ACTIVE regardless of this stage.

## Implementation evidence

See `docs/window-snapshot-pid-paths-performance-2026-11-29.md` and `.tmp/perf-remaining-20261129/platform-pid-implementation/`. Formal RED: 22 tests, 9 failures/2 errors; GREEN: 22 pass. Related original-runner selection: 160 pass. Frozen original/current fake resource comparisons: all 8 equal rows/errors/metadata reads and no leaked handles. Import contracts 3/3, project compilation and scoped diff checks pass. An intermediate source-edit newline error and 9-failure run are retained, not hidden. Existing window-tool tests are untouched. Coordinator owns full combined regression and final acceptance/commit.

Production native evidence (exclusive window released): five complete frozen-original/current pairs, 13.9381 to 3.7552 ms medians (3.71168x), including the 5.9096 ms unfavorable candidate sample. All real target counts zero; full rows equal in memory. Separate original/current opens/queries/closes 609/94, peaks 1/94, both return with zero owned handles. Exact original public inline-query helper was restored before timing. This is a function-level no-target measurement, not guard/game acceptance. Sources/tests frozen for coordinator review.

Fresh round-one independent verification: 185 related tests and five extra contract tests pass; imports/compile/scoped diff pass. Independent complete native medians 13.1032 to 3.8102 ms (3.43898x), again zero real targets and 0 handles after return. Coordinator full: 8,827 tests, 64 failures/151 errors/278 skips, not green. The prior 213 identities remain plus two newly observed thread-lifecycle assertions. Natural paired narrow tests both pass; the same owned exit-delay fixture reproduces both sites on frozen-before and current, with modified functions uncalled. The original full scheduler cause is not proven. See `next-batch/regression/report.md`; no playback fix is included. Final verdict/hash audit of report/plan/coverage is pending; implementation/tests remain unchanged.

## Staged preflight correction after round-one PASS

Round one signed the exact six-file candidate. Before any commit, real staged `git diff --cached --check` found a new blank line at EOF in the previously untracked new test; earlier working-tree checks had missed untracked bytes. The index was restored empty and the failed check retained. Only its final extra CRLF is removed, preserving all other bytes and identical AST. No production or benchmark input changes. The implementer reruns the 22 tests and real staged check; a new reviewer round two must approve the latest test/report/plan version before commit. See `next-batch/eof-fix/` and `.tmp/test-logs/next-batch-staged-preflight.log`. Overall goal remains ACTIVE.
