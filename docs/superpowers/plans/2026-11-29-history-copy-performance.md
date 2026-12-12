# Editor History Ownership Performance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Perform only the assigned implementation or review stage.

**Goal:** Speed up document editing, undo and redo by eliminating proven redundant full-document copies.

**Architecture:** ScriptSession and WorkflowSession already pass fresh `dataclasses.asdict` snapshots to their private history. Transfer those detached snapshots into/between history stacks, then transfer popped snapshots into restored live models. Keep the initial owned snapshot, row-input copies, validation, history limit, branch invalidation and reference remapping.

**Tech Stack:** Existing Python 3.13 standard-library ownership and document models. No new dependency, Rust, UI, storage format or timer change.

**Spec:** Continuing measured project optimization. Baseline 605fd437; read-only assessment `.tmp/perf-next-20261129/history-assess/`.

## Global Constraints

- Preserve all unrelated dirty files and ignored plugins; use the current private-work checkout.
- Production ownership only `src/macroflow/services/session.py`, `_DocumentHistory` methods and their ownership documentation.
- Do not remove `Session.snapshot()` isolation or row-input copies; do not introduce cache/revision/copy-on-write machinery.
- No GUI/QApplication, screenshots, real input, game/account/network operations, EXE/ZIP, dependency installation or push.
- Keep the rejected draft experiment rejected; its four production files were restored exactly. Its reports remain as honest NO-GO evidence.
- Diagnostics `.tmp/perf-next-20261129/history-implementation/`; logs `.tmp/test-logs/perf-next-history-*`.

## Review Focus

1. All actual callers must supply owned snapshots; no live or caller-owned mutable container may enter history.
2. Live models, undo entries, redo entries and later row-input mutations stay independent after ownership transfer.
3. Undo/redo source-buffer synchronization and snapshot restoration keep complete data, types, row IDs and order.
4. New edits clear redo; 200-entry history limit and reference remapping in both stacks remain unchanged.
5. Empty-history behavior, restored drafts and ownership of transferred/popped objects remain well defined.

## Task 1: Transfer private history snapshots

**Files:** Modify `src/macroflow/services/session.py`; create `tests/test_history_snapshot_performance.py` and `docs/editor-history-performance-2026-11-29.md`.

- [x] Save clean baseline source SHA and inspect all direct/private-history callers.
- [x] Observe structural RED for redundant copies in real Session checkpoint/update/undo/redo paths; avoid wall-time assertions in unit tests.
- [x] Remove only the five redundant full-tree deepcopy calls, documenting transfer ownership. Keep the first asdict snapshot and all non-redundant copies.
- [x] Add isolation, roundtrip, empty-stack, redo invalidation, cap, remap, restoration and source-buffer regression tests.
- [x] Run new tests plus existing authoring/history/save/source tests and `tools/dev_check.py related` import/test/compile stages.
- [x] Measure real Session update/undo/redo with 500 and 5000 rows, at least three alternating baseline/current samples, full state equality and copy counts. GO requires substantial real-operation improvement with no behavior regression.
- [x] Freeze full candidate and evidence; preserve source/test SHA throughout full-suite comparison and documentation finalization.
- [x] Record coordinator complete-suite comparison and independent related tests/benchmark with all remaining failures reported.
- [ ] Obtain the independent reviewer's final scoped verdict on the latest candidate before task-only commit; at most three rounds. The implementer does not issue that verdict.

## Evidence and prior rejection

The read-only ownership-transfer experiment showed 5000-row Script update/undo/redo approximately 51.6/90.8/88.2 ms to 18.4/19.2/17.6 ms, Workflow 66.8/133.2/120.1 ms to 23.5/27.1/28.2 ms. These are exploratory samples, not production acceptance measurements.

The earlier draft deduplication experiment sped up unchanged dirty ticks about 6x but slowed large edited ticks 10.35%; it was rejected and restored, rather than weakening its acceptance gate.

Coordinator baseline related tests: 56 passed (`test_script_authoring`, `test_workflow_history`, `test_workflow_document_save`, `test_script_document_save`, `test_python_source_editor`). Previous whole-repository suite was not green; compare new full results against `.tmp/test-logs/native-perf-full.log` without assuming all differences are historical.

## Implementation-stage evidence

- Baseline source was clean and matched the recorded pre-edit SHA. Exactly six private history consumers were confirmed, all passing immediate owned `self.snapshot()` values. AST outside `_DocumentHistory` is unchanged.
- Corrected pre-production RED: nine tests, four structural failing subtests. GREEN: nine tests pass. Initial fixture-assumption failures and their correction remain explicitly documented and logged.
- Related suite: 85 tests pass. Development check: imports pass, 110 tests pass, compile pass. Targeted compile passes.
- Four alternating unprofiled pairs per Script/Workflow and 500/5000 rows show complete state/type/order equality. Whole-tree history deepcopy counts fall from five to zero; required row copies remain one.
- At 5000 rows individual-operation speedups are Script update/undo/redo 3.32x/5.73x/6.05x and Workflow 3.44x/5.02x/4.91x. Raw total-cycle medians have larger GC-sensitive ratios; retain all samples and do not generalize those pauses into a universal speed guarantee.
- Full implementation report: [editor-history-performance-2026-11-29.md](../../editor-history-performance-2026-11-29.md). Source/tests frozen before coordinator full-suite and fresh independent review. Final scoped review verdict/acceptance and commit remain outside the implementer stage; the last checklist item is intentionally unchecked.

## Coordinator validation recorded after freeze

- Complete headless run: 8781 tests in 338.978 seconds, 62 failures, 151 errors, 278 skipped, exit 1, no nonzero headless-boundary footer. Against the earlier 8772-test baseline (72 failures, 151 errors, 278 skipped, 10 boundary violations), FAIL/ERROR identity counts have no new/increased entries and ten disappear. The whole suite remains red; uncontrolled run duration/failure-count differences are not attributed to the history optimization.
- The changed display-barrier failure reason was reproduced under the original guard with current and real git-baseline history methods: identical original event-list failures and zero history calls. The 1/1 diagnostic pass retains both original failures, not a pass of that original test. Two other textual differences are only Mock object ID numbers.
- Coordinator related 77/77; independent reviewer related 85/85 and development-check 110/110 with imports/compile passing. The independent 72-cycle benchmark (three alternating pairs per workload, GC collected before each cycle outside timing, automatic GC enabled) preserves full live/undo/redo/dirty traces and shows 5000-row Script update/undo/redo 3.44x/5.05x/7.66x, Workflow 3.24x/4.37x/5.49x. These are Session operations, not real GUI/game FPS results.
- Full evidence paths and the explicit remaining-failure status are in the performance report. Source/test hashes remain frozen; final reviewer/coordinator scoped verdict is separate.
