# Warehouse Bulk Cache Persistence Plan

> **For agentic workers:** Execute only the assigned implementation or independent-review stage. Do not recursively dispatch.

**Goal:** Avoid rewriting the entire inventory cache once for every row of one valid bulk update, without changing inventory confirmation or error-prefix semantics.

**Baseline:** `96ed8822`, private-work. Overall performance goal remains ACTIVE.

**Architecture:** Retain full `_bean` prevalidation. Apply the bulk's rows under the existing Condition lock, including pending confirmation and update-sequence behavior, but publish the final cache once. Single updates and full login retain immediate persistence. If a pending-quantity contradiction occurs after a successful prefix, publish that last valid prefix without rolling back the live failed-row mutation, then preserve existing invalidate/notify behavior. Reuse existing cache callback and writer; no Rust, new cache engine, dependency, timer or protocol change.

## Evidence and scope

Current bulk processing persists once per row, even for unchanged rows. The cache callback only calls the existing `write_cache`; ACK state is updated independently in `_upsert`. In a constructed 3268-item inventory, complete receive plus real temporary cache IO measured 2/8/64 changed rows at about 5.38/21.42/162.40 ms before, 2.66/2.72/2.73 ms with the temporary prototype. These batch sizes are synthetic; actual traffic distribution is unmeasured. Existing two-row protocol fixtures establish that repeated persistence is a real path.

Twenty pure-state and nine real-cache prototype cases matched items, seq/revision, stock, pending/external pending reference, errors and final cache. The real implementation still requires TDD, regression checks, measurements and independent review. Evidence: `.tmp/perf-remaining-20261129/protocol/`.

## Ownership and constraints

- Production ownership: `src/macroflow/execution/warehouse_protocol.py`, only bulk application and persistence coordination.
- New tests: `tests/test_warehouse_batch_persistence.py`; report: `docs/warehouse-batch-persistence-performance-2026-11-29.md` and this plan.
- Coordinator owns `docs/performance-coverage.md`; protect all other dirty files and ignored plugins.
- Do not change game requests, account/session checks, pending ACK conditions, single-add/delete/login behavior, stock observation or callbacks unrelated to persistence.
- Invalid `_bean` input remains prevalidated before any mutation/write. A pending contradiction currently mutates the failed row, then invalidates; do not silently turn this into all-or-nothing inventory behavior.
- `_persist` remains ready-gated and OSError-best-effort. Do not swallow other exception classes. An optional failure-prefix snapshot must be an independent root map, with empty maps distinguished from no override.
- No per-row full-table clones, no temporary rollback of live state, no global batching flags/cache/timer or new persistence framework.
- Cache publication moves to the complete-message boundary. A process crash midway may therefore retain the preceding message cache, not a per-row prefix. Existing writes are best-effort, not a durability guarantee; document this tradeoff and do not claim identical injected external-IO failure positions.
- No live game/account/network, GUI, screenshot, input, capture, dependency installation, EXE/ZIP or push. Real IO tests write temporary files only.

## Acceptance / steps

- [x] Record source baseline and run meaningful RED: bulk N rows produces N writes/copies instead of one.
- [x] Implement minimal suppression of row persistence and one final publish; preserve one-row entry points.
- [x] Cover normal, empty, no-op, duplicate IDs, malformed later rows, pending contradiction first/middle/last, delete/new IDs including empty valid prefix, type-3 stock and nested-gift confirmation, cache ownership, ready=False and exception policy.
- [x] Compare full state and final real cache with Git baseline for all documented boundaries, including preserving the external old-pending reference and not rolling back error-state items/update_seq.
- [x] Run original warehouse/account-cache/recursive/incremental/client tests under the existing headless runner; run import and compile checks. Attribute existing failures using actual Git baseline, not assumptions.
- [x] Measure complete receive→production cache writer using identical 3268-item synthetic base and 1/2/8/64 changed and unchanged rows, at least three alternating baseline/current pairs. Count writes/copies/lock scope separately from timing. One-row must not materially regress; multi-row improvement must be demonstrated.
- [x] Freeze source/tests/evidence and obtain a fresh independent PASS (max three rounds). No whole-project success claim; keep the overall goal active.
- [x] Coordinator task-only commit after final metadata review: `57ddbcee`, without push or packaging.

The rejected navigation decode-cache experiment remains separate: warm largest-map rejoin improved, but first-geometry latency worsened on another representative map. No navigation production change is authorized by this plan.

## Implementation handoff (2026-11-29)

Production source and maintained tests are frozen pending fresh independent review. TDD records show the original 2/8 writes and failing valid-prefix tests before their implementation. The related guarded suite passed 151 tests, imports and compile; the final eight-method test run and 17 bulk Git-baseline/real-cache comparisons passed. Five single-entry comparisons and ten callback-error comparisons document the exact exception boundary. Static caller inspection also found the Tk cache callback (same writer, without UID); seventeen callback-only AST/real-cache comparisons passed without UI imports or construction.

Seven alternating pairs for each 1/2/8/64 changed and unchanged synthetic batch (3268-row base) measured complete receive to original cache writer. Multi-row median speedups ranged from 2.04x to 60.88x. One-row unchanged median increased 0.035 ms (0.63%) with overlapping sample ranges; no material regression or stable one-row speedup is claimed. Raw samples, separate write/copy counts, lock durations and cache bytes are retained under `.tmp/perf-remaining-20261129/warehouse-batch-implementation/`.

Report: `docs/warehouse-batch-persistence-performance-2026-11-29.md`. Reviewer PASS and coordinator task-only commit remain outstanding; the final acceptance checkbox deliberately remains open. Overall performance goal stays ACTIVE.

## Independent review handoff

Fresh reviewer round 1 returned PASS on the frozen implementation/tests and five-file candidate. The coordinator updated only acceptance metadata and the coverage ledger for final reviewer recheck. Full raw evidence, including adverse initial one-row timings and the 31-pair follow-up, is retained in `.tmp/perf-remaining-20261129/warehouse-batch-review1/`. No production/test edit followed PASS. The remaining checkbox records the next coordinator action, not an unfinished implementation. The overall goal remains ACTIVE.

Coordinator recorded the completed five-file task commit `57ddbcee`. Source/test hashes remain the independently accepted candidate; no overall-goal completion is implied.
