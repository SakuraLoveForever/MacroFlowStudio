# Editor history ownership performance — 2026-11-29

## Status and scope

Implementation and tests are frozen for independent review. This report records measured results, not an independent acceptance verdict. No commit, packaging or push was performed by the implementer. The coordinator handles final full-suite comparison and acceptance.

Baseline: `605fd437`. Production diff is limited to `_DocumentHistory` in `src/macroflow/services/session.py`: remove five redundant whole-document `deepcopy` calls and document ownership transfer. The rest of that file has identical AST to the baseline (`source-boundary-evidence.json`).

## Why the ownership transfer is valid

The private history has exactly six production snapshot consumers: each of `ScriptSession` and `WorkflowSession` calls `checkpoint`, `_take_undo` and `_take_redo` with an immediate `self.snapshot()`. The caller does not retain that result. `snapshot()` still invokes the existing model `to_dict()` / `dataclasses.asdict`, which already recursively detaches mutable model data.

Checkpoint therefore takes ownership of the supplied detached snapshot. Undo and redo transfer the fresh current snapshot to the opposite stack and transfer the popped historical snapshot into the restored live model. That popped object is no longer retained by history. Other stack entries remain independently owned.

Only these duplicate copies were removed: checkpoint input (one), undo current and popped state (two), redo current and popped state (two). There is no new public flag, cache, revision, compatibility path or custom comparator. Initial `asdict` snapshots, row-input copies, validation, source-buffer synchronization, IDs, history cap 200, redo invalidation and both-stack reference remapping remain unchanged.

Reuse: the existing standard-library [dataclasses.asdict ownership behavior](https://docs.python.org/3.13/library/dataclasses.html#dataclasses.asdict) already supplies the needed independent snapshot; the [CPython asdict performance discussion](https://github.com/python/cpython/issues/103000) reinforces using its existing optimized traversal rather than replacing it. No dependency was added and no snapshot serializer was rewritten.

## TDD and behavior checks

- Saved the clean source baseline SHA before production edits: `c9cc8711a1013b4a22dded6c37560c88b727ca67d8b2ef60f6bfa434ef2da731` (`baseline-sha.json`).
- Initial test-authoring run: nine tests, seven failing subtests. Four were the intended structural failures; three exposed fixture assumptions about source-call formatting with generated action IDs and the existing coordinator's separate live-reference remapping. The fixtures were corrected while production was still unchanged; the initial log remains `perf-next-history-impl-red-initial-fixtures.log`.
- Meaningful pre-implementation RED: nine tests, four failing subtests, all intended. Both Session types still made five whole-document copies; checkpoint did not transfer the already detached snapshot object. Log: `perf-next-history-impl-red.log`.
- After removing only those five copies: nine tests pass (`perf-next-history-impl-green.log`). No wall-time threshold is asserted by the unit tests.
- Covered: exact full-state roundtrip with types/order/row IDs, nested mutable live/undo/redo pairwise isolation, caller row mutation after add/update, history independence from restored draft data, empty stack behavior, dirty/mark-saved state, new edit clearing redo, 205 edits retaining 200 and correct undo/redo boundaries, references in both stacks, and real source-buffer synchronization/reconciliation across undo/redo.
- Structural instrumentation of real update/undo/redo paths: whole-document copies **5 to 0**, with the required supplied-row copy **1 to 1** for both Session types. Counts are measured separately from timing.

## Unprofiled real-operation benchmark

`history-implementation/benchmark.py` loads the complete original Session source with `git show 605fd437` and compares it with the current source. It runs actual Session update, undo and redo methods on Script and Workflow documents with 500 and 5000 rows. Input preparation, fixture creation, correctness serialization and instrumentation are outside the timed intervals. Production work remains inside the timer boundaries: `update_action` validation (`validate_executable_module_references`), initial `asdict` snapshots, required row copies, and undo/redo `from_dict` restoration/validation are included. The raw benchmark metadata's phrase "validation outside timed intervals" refers only to test-only trace/equality/ownership checks, not production validation. No GUI or settings/disk writer is involved.

Each workload has four alternating baseline/candidate pairs, reversing pair order each time. Each sample has five fresh edit/undo/redo cycles. All raw operation and per-cycle total times are retained in `benchmark.json`. Correctness checks compare the complete before/update/undo/redo trace including Python container/value types, mapping order, IDs and signed zero. Final complete live/history JSON hashes match across baseline/current samples, and nested ownership is checked separately.

| Document | Rows | Operation | Baseline sample medians (ms) | Candidate sample medians (ms) | Aggregate old / new (ms) | Measured ratio |
| --- | --- | --- | --- | --- | --- | --- |
| script | 500 | update | 6.366 / 6.354 / 6.399 / 6.375 | 1.892 / 1.744 / 1.869 / 1.952 | 6.370 / 1.880 | 3.39x |
| script | 500 | undo | 10.942 / 10.901 / 11.306 / 11.538 | 1.953 / 1.794 / 1.887 / 1.938 | 11.124 / 1.912 | 5.82x |
| script | 500 | redo | 10.650 / 10.854 / 10.933 / 10.922 | 1.986 / 1.795 / 1.815 / 1.925 | 10.888 / 1.870 | 5.82x |
| script | 500 | total | 28.468 / 28.491 / 28.697 / 28.794 | 5.828 / 5.439 / 5.632 / 5.829 | 28.594 / 5.730 | 4.99x |
| script | 5000 | update | 69.485 / 73.107 / 70.110 / 81.878 | 21.304 / 21.812 / 21.356 / 22.286 | 71.609 / 21.584 | 3.32x |
| script | 5000 | undo | 123.812 / 129.320 / 123.195 / 130.608 | 21.761 / 21.731 / 22.384 / 23.012 | 126.566 / 22.073 | 5.73x |
| script | 5000 | redo | 132.333 / 433.903 / 125.068 / 134.650 | 21.805 / 22.489 / 21.372 / 22.349 | 133.492 / 22.077 | 6.05x |
| script | 5000 | total | 630.497 / 630.356 / 634.530 / 673.823 | 64.920 / 67.590 / 65.852 / 338.740 | 632.514 / 66.721 | 9.48x |
| workflow | 500 | update | 8.508 / 9.083 / 8.947 / 8.118 | 2.631 / 2.520 / 2.478 / 2.536 | 8.728 / 2.528 | 3.45x |
| workflow | 500 | undo | 15.512 / 16.538 / 15.688 / 14.546 | 3.157 / 2.919 / 2.847 / 3.058 | 15.600 / 2.989 | 5.22x |
| workflow | 500 | redo | 15.599 / 15.768 / 14.984 / 14.729 | 3.195 / 2.876 / 2.854 / 2.895 | 15.291 / 2.885 | 5.30x |
| workflow | 500 | total | 39.705 / 42.915 / 40.280 / 37.319 | 9.306 / 8.452 / 8.282 / 8.593 | 39.992 / 8.523 | 4.69x |
| workflow | 5000 | update | 97.985 / 93.936 / 92.678 / 100.356 | 28.074 / 28.603 / 27.264 / 27.749 | 95.961 / 27.911 | 3.44x |
| workflow | 5000 | undo | 173.559 / 164.111 / 602.531 / 168.088 | 32.999 / 34.780 / 34.514 / 33.615 | 170.823 / 34.065 | 5.01x |
| workflow | 5000 | redo | 159.313 / 164.100 / 165.772 / 163.585 | 37.630 / 33.450 / 33.231 / 33.299 | 163.843 / 33.374 | 4.91x |
| workflow | 5000 | total | 888.578 / 901.404 / 874.070 / 904.547 | 106.678 / 98.251 / 97.476 / 98.088 | 894.991 / 98.169 | 9.12x |

**Timing interpretation:** automatic garbage collection remained enabled in both versions. Large baseline cycles show substantial occasional pauses; the candidate also has a retained paused sample. The observed 5000-row cycle-total ratios (9.48x Script, 9.12x Workflow) include these allocation/GC effects and are not a general latency guarantee. More conservative individual-operation ratios at 5000 rows are 3.32x/5.73x/6.05x for Script update/undo/redo and 3.44x/5.02x/4.91x for Workflow. No slow sample was removed. Total medians are calculated from per-cycle sums, so they need not equal sums of separately calculated operation medians.

Peak memory and allocation volumes were not measured. This is a constructed scaling workload, not a claim about the size or latency of the user's currently open document. No profiler timing enters any reported ratio.

## Verification commands and results

Environment:

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
```

All commands use `C:/Python313/python.exe`:

1. `tests/run_headless.py tests.test_history_snapshot_performance`: initial fixture run exit 1 / seven failing subtests; corrected RED exit 1 / four structural failures; GREEN exit 0 / nine passing tests. Logs listed above.
2. `.tmp/perf-next-20261129/history-implementation/benchmark.py`: exit 0. Four alternating pairs for each document/size; complete state/type/order checks and separate copy-count assertions pass. Log: `perf-next-history-impl-benchmark.log`.
3. Explicit related headless suite: exit 0, **85 tests pass** (`perf-next-history-impl-related.log`):

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_history_snapshot_performance tests.test_script_authoring tests.test_workflow_history tests.test_workflow_document_save tests.test_script_document_save tests.test_python_source_editor tests.test_qt_services.SessionTests tests.test_qt_drafts tests.test_qt_services_regressions.QtServiceDataSafetyTests
```

4. Development check: imports exit 0; **110 tests pass**; compile exit 0. Logs: `perf-next-history-impl-dev-check.log` and `dev-check-related-1795889711204223900*.log/json`:

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_history_snapshot_performance tests.test_script_authoring tests.test_workflow_history tests.test_workflow_document_save tests.test_script_document_save tests.test_python_source_editor tests.test_qt_services.SessionTests tests.test_qt_drafts tests.test_qt_services_regressions.QtServiceDataSafetyTests
```

5. `-m compileall -q src/macroflow/services/session.py tests/test_history_snapshot_performance.py`: exit 0.
6. Static source-boundary audit: exactly six private history consumers, all immediate `self.snapshot()` calls; AST outside `_DocumentHistory` unchanged. Evidence: `source-boundary-evidence.json`.

## Coordinator and independent validation after source/test freeze

These results were supplied by the coordinator and independent reviewer against the unchanged frozen source/test hashes. This documentation-only update did not run another test or benchmark.

### Complete guarded suite: still red

The coordinator ran `C:/Python313/python.exe tests/run_headless.py` with the existing headless guard. Log: `.tmp/test-logs/perf-next-history-full.log`.

| Run | Tests | Seconds | Failures | Errors | Skipped | Exit | Reported headless boundary footer |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Earlier `native-perf-full.log` | 8772 | 513.304 | 72 | 151 | 278 | 1 | 10 violations |
| Frozen history candidate | 8781 | 338.978 | 62 | 151 | 278 | 1 | No footer |

The runner prints the boundary-violation footer only for a nonzero violation count; the current log has no such footer. The suite is **not green**: 62 failures and 151 errors remain. The coordinator's identity/count comparison (`.tmp/perf-next-20261129/history-full-comparison.json`) found no new or increased FAIL/ERROR identity and ten disappeared/reduced failure identities. Their complete names remain in that JSON rather than being silently omitted. The two runs did not control the surrounding environment: neither the shorter full-suite duration nor the ten fewer failures is attributed to these five removed copies.

### One changed failure reason: original failures preserved

The same existing owner, `tests.test_workflow_display_barrier.WorkflowDisplayBarrierTests.test_start_style_runs_before_first_row_and_again_before_full_recovery`, had previously stopped at the headless process-control guard assertion; the current complete run reached an event-list mismatch instead. Two other apparent reason differences in `WorkspaceGameLaunchTests` were only changing numeric `Mock` object IDs, not different failure mechanisms. See `.tmp/perf-next-20261129/history-full-reason-comparison.json`.

The coordinator then reran the exact display-barrier test under the original headless guard, once with current history methods and once with the real `605fd437` history methods extracted by AST. Both original executions still failed identically:

```text
['first', 'last', 'first', 'last'] != ['display', 'first', 'last', 'display', 'first', 'last', 'display']
```

History method invocation counts were zero in both runs. The diagnostic outer test passed 1/1 because it asserted and preserved both original failures; this is **not** a pass of the original display-barrier test. No claim is made about why the older uncontrolled environment stopped at the guard first. Evidence: `.tmp/perf-next-20261129/history-full-reason-baseline-probe.json`, `history_reason_probe.py`, and `.tmp/test-logs/perf-next-history-reason-probe.log`.

### Independent related checks and benchmark

- Coordinator related suite: **77/77 pass**, `.tmp/test-logs/perf-next-history-coordinator-related.log`.
- Reviewer independent related suite: **85/85 pass**, `.tmp/test-logs/perf-next-history-review1-related.log`.
- Reviewer development check: **110/110 pass**, imports and compile exit 0; `.tmp/test-logs/perf-next-history-review1-dev-check.log` and `dev-check-related-1795890160543597200*.log/json`.
- Reviewer temporary benchmark regression: **1/1 pass**, `.tmp/test-logs/perf-next-history-review1-benchmark.log`; full raw data in `.tmp/perf-next-20261129/history-review1/independent-benchmark.json`.

The independent benchmark used three alternating baseline/candidate pairs for each 500/5000-row Script/Workflow workload, three cycles per sample: **72 total cycles**. It called `gc.collect()` before each cycle outside timing, equally for both versions, with automatic GC enabled. Complete live, undo, redo and dirty-state traces matched.

| 5000-row document | Update speedup | Undo speedup | Redo speedup |
| --- | --- | --- | --- |
| Script | 3.44x | 5.05x | 7.66x |
| Workflow | 3.24x | 4.37x | 5.49x |

This independently supports the real Session-operation gain without relying on the implementer's GC-sensitive total-cycle ratios. It does not measure visible GUI responsiveness, real game behavior or FPS. Final scoped review/acceptance is delivered separately by the independent reviewer and coordinator; this implementation report does not issue its own PASS verdict.

## Scan decisions retained

- **Rejected draft deduplication remains NO-GO.** It improved unchanged dirty timer ticks about 6x but slowed large edited ticks 10.35% across four consistently slower pairs. Its production changes were fully restored before this separate history task. See [draft experiment report](draft-persistence-performance-2026-11-29.md) and [draft plan](superpowers/plans/2026-11-29-draft-persistence-performance.md). The current history-only change to `session.py` is unrelated to that rejected draft feature; source-buffer, draft-service and context files retain their pre-draft state.
- **Discovery ancestor reuse was not implemented.** Read-only samples showed about 18% median improvement but no improvement in the first pair, insufficient stability for this round. Evidence: `.tmp/perf-next-20261129/discovery/evidence.json`. AST parsing mostly processed distinct real files; repeated parses were a small part of discovery cost.
- **Log pruning was not implemented.** The bounded 4000-row Python-only loop measured below 0.5 ms; no evidence established a large rendering-path gain. See `.tmp/perf-next-20261129/polling/evidence.json`.

## Handoff and limits

- Source/test freeze hashes: `source-test-manifest.json`; final complete six-file candidate manifest and mirrored files: `candidate-manifest.json` and `frozen/` in `.tmp/perf-next-20261129/history-implementation/`.
- Source: `520ea356d6177b4068ad2d03908f3236dc27d6692294ba6f04ae661f1c6779e2`. New test: `a3a72e9c6e3a5965b1aa701a84a67a099d5eee8da20eeb525ec22ede4f3d3f9f`.
- Coordinator full-suite comparison and independent follow-up results are recorded above. The implementer did not rerun the full suite during documentation finalization; the whole-repository suite remains red and unrelated failures were not edited.
- Independent execution evidence is recorded above; the final scoped review verdict and acceptance are delivered separately by the reviewer/coordinator. No self-approval or implementer commit.
- No UI/QApplication, screenshot, input, game/account operation, dependency installation, Rust/native build, EXE/ZIP, or push.
