# Draft Persistence Performance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Execute the scoped stage assigned by the coordinator.

**Result: NO-GO.** The experiment was rejected and all four production files were restored. No draft implementation code was merged. Four paired large edited-workload samples all regressed (approximately 8-14%; aggregate median +10.35%), which fails the no-significant-edited-regression gate despite the roughly 6x unchanged gain. No cache was added and the acceptance threshold was not relaxed.

**Goal:** Remove repeated copying and settings writes for unchanged dirty editor drafts without losing edits or recovery behavior.

**Architecture:** Keep the existing 3000 ms timer and Python ownership. Compare complete current draft JSON representations with stored snapshots; use temporary non-owning views only during synchronous encoding, and decode changed JSON into owned snapshots for persisted settings. Public to_draft() keeps its original owned snapshot and Python-type semantics. Never infer content from dirty flags, history length, object identity, or incomplete change signals. A failed save must remain retryable on the next tick.

**Tech Stack:** Existing Python 3.13 standard library: json, dataclasses, pathlib, unittest. No new dependency, Rust, GUI changes, or native build.

**Spec:** User-approved continuing measured optimization scope; detailed evidence and acceptance at `.tmp/perf-next-20261129/acceptance.md`.

## Global Constraints

- Baseline: private-work, 605fd437. Preserve unrelated existing dirty files and ignored plugins.
- No visible GUI/QApplication, screenshots, real input, game control, account/network requests, EXE/ZIP, or push.
- Keep current draft schema, Python-buffer fields, source revision, close/removal behavior, and recovery exclusion.
- Keep complete owned `to_draft()` behavior for existing callers; temporary views must never escape into settings.
- Use current save locking/atomic writer; do not replace the shared settings dict or introduce stale whole-settings copies.
- Diagnostics under `.tmp/perf-next-20261129/`; logs under `.tmp/test-logs/perf-next-*`.

## Review Focus

1. Same document object with in-place nested edits, undo/redo, renaming/path changes, source-text or source-metadata changes must persist.
2. JSON distinctions including true/1/1.0 and 0.0/-0.0 must not be suppressed by Python equality.
3. Stored drafts must not alias mutable live actions, settings, workflow steps, or source metadata.
4. Write failure must propagate and retry; rollback must preserve unrelated concurrent settings.
5. Gone/clean Python documents and pending recovery workflows retain current removal rules.

## Task 1: Measured, lossless draft deduplication

**Ownership:** `src/macroflow/services/document_drafts.py`, necessary draft-view methods in `services/session.py` and `services/source_buffer.py`, and only `_persist_drafts` coordination in `ui/qt/context.py`; new `tests/test_draft_persistence_performance.py`; final `docs/draft-persistence-performance-2026-11-29.md`.

- [ ] Confirm baseline and profile a representative full timer method, not only a comparison helper.
- [ ] Write and observe RED for unchanged dirty ticks: after initial persistence, no new owned draft copy or atomic write; real changes still persist.
- [ ] Implement the smallest standard-library solution. Prefer comparing actual JSON representations over a bespoke equality framework or new revisions.
- [ ] Keep failure/retry handling in the draft service; retain the existing context save callback and its settings side effects.
- [ ] Add regressions for each review-focus boundary and run related headless tests plus import/compile checks.
- [ ] Compare baseline/current actual timer methods with isolated real atomic writes: 500 and 5000 actions plus the same number of workflow steps, unchanged and edited cases, at least three alternating samples per version.
- [ ] GO requires at least 2x median improvement for the large unchanged workload and zero repeated writes/copies, with equivalent persisted output and no significant slowdown for changed ticks. Otherwise report NO-GO instead of shipping speculative machinery.
- [ ] Freeze complete candidate and evidence; fresh read-only reviewer must PASS before task-only commit. Maximum three review rounds.

## Excluded candidates

- Script discovery ancestor reuse: three pairs showed approximately 18% median improvement, but the first pair had no gain; no production change this round.
- Log pruning Python loop: measured below 0.5 ms at its bounded 4000 rows; Qt rendering not measured.
- Existing 100/250 ms timers do not call draft serialization; do not change timer intervals or runtime freshness.

## Implementation ledger

- Baseline SHA recorded before production edits in `.tmp/perf-next-20261129/implementation/baseline-sha.json`.
- RED: 16 regression tests, 6 failures including repeated owned copies/writes, write rollback and restored aliases. GREEN: 16/16 after the first implementation.
- Initial candidate used JSON comparison followed by owned `to_draft()`. Full real-write timer measurements showed approximately 6.47x unchanged improvement but 17-18% edited-tick regression: NO-GO. Original samples remain in `implementation/benchmark.json` and `perf-next-impl-benchmark.log`.
- Coordinator-approved ruling: reuse the already encoded current draft through `json.loads` to create an owned JSON tree on change, rather than encode and then make another asdict/deepcopy snapshot. Settings drafts now use their existing on-disk JSON types; public `to_draft()` still returns its original owned Python snapshot. No equality fast path, revision, cache or custom deep comparator.
- Restore-time `from_draft` copies model data once to prevent nested aliasing with stored snapshots before unchanged ticks start skipping publication.

## Final disposition

- Experiment rejected by the coordinator on the edited-tick performance gate; implementation acceptance and task-only commit were not reached. The checklist intentionally does not mark those gates complete.
- Verified all four current production files still matched the frozen candidate hashes, then restored only the assigned paths to `605fd437`. Exact original working-tree SHA values were verified; `source_buffer.py` retains its original LF bytes rather than Git's checkout CRLF conversion.
- Moved the rejected feature test to `.tmp/perf-next-20261129/rejected-draft/tests/test_draft_persistence_performance.py`, without overwriting any file. Complete candidate mirrors, manifests, TDD logs and both benchmark datasets remain intact.
- Current production contains none of this experiment's draft optimization. Unrelated dirty files were preserved. No history optimization, extra benchmark/test run, build, commit or push followed the NO-GO decision.

Historical-stage note: the four-file clean restoration above describes the end of the rejected draft experiment. A subsequent, separate [history-only ownership optimization](../../editor-history-performance-2026-11-29.md) changes only `_DocumentHistory` in `session.py`; it does not revive the rejected draft implementation.
