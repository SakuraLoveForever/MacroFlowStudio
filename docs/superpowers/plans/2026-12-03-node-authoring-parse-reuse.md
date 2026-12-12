# Node authoring parse reuse implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Follow the project's independent-dev-review gate.

**Goal:** Reduce the measured cost of editing an existing node-based action without changing its source, validation, route resolution, or session semantics.

**Architecture:** Reuse the validated result already returned by `source_actions._replace_action` inside the same synchronous `ScriptSession.replace_source_action` call. Keep the public two-value `replace_action` API and the current `main(context)` validation path unchanged. Do not cache any result across operations or change navigation-resource verification.

**Tech Stack:** Existing Python 3.13 services, unittest headless runner, standard-library clocks and cProfile, installed psutil. No new dependency or UI change.

**Spec:** User's measured-performance and correctness requirements, `docs/node-script-authoring.md`, and the measured five-action workload in `docs/performance/node-authoring-baseline-20261203.md`. The baseline report is being finalized before implementation.

## Design and evidence

- Baseline product: `bfe68af25bb46383cb3169d699b180cd4bec6072`; preserve all unrelated working-tree edits.
- The complete action-edit service currently performs three validated parses: original source, rewritten source, and session synchronization of that same rewritten source.
- A guarded 30-sample run and separate profiles identified three graph loads, twelve resource-index lookups, and six resource hashes per node-action edit. Profile times include instrumentation overhead and are not benchmark gains.
- Pilot and first full-run wall times differed materially. Freeze repeated raw measurements, then compare baseline and candidate in interleaved fresh processes with identical resources and workloads. Do not turn a single noisy run into a speed claim.
- Prefer existing within-call validated-result reuse over global caching, mtime-based invalidation, an asynchronous editor redesign, or a new parser. The former eliminates duplicate work without retaining stale route state or expanding UI scope.

## Global constraints

- No QApplication, QWidget, Tk, visible or offscreen UI, game launch, or real input during verification. All executable checks use `tests/run_headless.py`.
- Do not change UI files or the approved design system. No blueprint is required for this service-only change.
- Do not remove hash checks, original/new-source validation, syntax checks, module-reference checks, source-conflict checks, or real persistence.
- Keep route resources and the user's empty business-script library unchanged. Write fixtures only under owned `.tmp` locations.
- Logs: `.tmp/test-logs/`; diagnostic evidence: `.tmp/node-authoring-performance-20261203/`. No builds, packages, pushes, or unrelated commits.

## Review focus

1. `main(context)` edits must still compile and synchronize through the existing path when no validated plan is returned.
2. Stale spans, invalid actions and module references must retain the original rejection and mutation boundaries.
3. Session name, action IDs, metadata, source snapshot, dirty/history semantics, and sequential edits must match the original behavior.
4. Changes to route/mesh/geometry/index resources between operations must still be observed; no stale cross-operation cache is introduced.
5. Performance claims must cover the complete service operation, exact results and resource usage; they are not GUI frame-time or whole-application measurements.

## Task 1: Freeze baseline and prove correctness contracts

**Files:** Existing diagnostic harness and new `tests/test_source_action_edit_reuse.py`.

- [x] Finish the actual guide, median-resource and largest-resource map workloads, including raw wall/CPU/RSS, input identities, result checks and separate profiles.
- [x] Freeze the baseline services used by the comparison before changing product code.
- [x] Add a regression that counts the complete original/rewrite validation path and fails because the unchanged baseline performs an extra synchronization parse.
- [x] Add behavior coverage for all review-focus boundaries, using actual public session methods. Record red results without weakening unrelated tests.

## Task 2: Reuse the within-call validated plan

**Files:** `src/macroflow/services/session.py`, new focused regression file only. Change `source_actions.py` only if an evidenced issue makes it necessary and the coordinator agrees.

**Interfaces:** Consume `_replace_action(text, path, span, value, metadata=...) -> (text, metadata, validated)`. Keep `ScriptSession.replace_source_action(span, value)` behavior and public `replace_action` return shape.

- [x] Adopt the final validated plan into the session with the same name and snapshot semantics as `synchronize_source`.
- [x] Preserve the real synchronization path for an edit with no returned validated plan. Do not add speculative fallback branches or generic cache abstractions.
- [x] Run new regressions and related source-authoring, reconciliation, route, metadata and persistence tests through the headless runner.
- [x] Run same-input interleaved baseline/candidate full-operation measurements. Retain unfavorable and noisy samples, verify exact logical/source/persisted results, and quantify absolute as well as relative changes.

## Task 3: Independent review and task-only delivery

**Files:** Performance report, this plan, candidate manifest and diagnostic evidence.

- [x] Freeze exact candidate files, before/after input hashes, commands, full results and limitations. Verify unrelated dirty files are unchanged.
- [x] A fresh reviewer reads the original five-file diff and actual callers, runs relevant headless tests plus independent boundary checks, and returns PASS. Exact manifest: `33d88d5be8802a9cacd735721ce329fa03b92614e9e6363347e1329b5a982e74`; evidence: `.tmp/node-authoring-performance-20261203/review/review.md`.
- [x] Preserve all review evidence and the absence of blocking findings. Coordinator full-suite comparison is recorded without turning partial checks into whole-suite success: 9,204 tests, 69 FAIL / 174 ERROR / 287 skip, zero new failure/error identities against the previous full run.
- [x] Append the original-goal source-delivery audit, keeping historical library measurements distinct from current node-action measurements and retaining all unverified runtime boundaries.
- [ ] A fresh reviewer audits the final six-file documentation scope and unchanged product/test bytes before delivery. Original five-file PASS is not silently extended to this added document.
- [ ] After PASS, recheck frozen bytes and stage only this task's files. Commit with change and validation summary; do not push.
- [ ] Deliver measured gains, unchanged/no-go paths, full-suite status, and unverified GUI/game behavior. This phase does not redefine the original broad goal.
