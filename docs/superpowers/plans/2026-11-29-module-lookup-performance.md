# Targeted Module Lookup Performance Plan

> **For agentic workers:** Use the assigned implementation or independent-review stage only. Do not recursively dispatch this plan.

**Goal:** Stop normalizing an entire module repository for a single runtime image condition, while preserving immediate edits and a consistent action/recognition snapshot.

**Architecture:** Continue reading and parsing the current repository once on every lookup. Narrow only the normalization input to the requested item and its direct recognition dependency, retaining built-in behavior. Reuse current normalization and read/error handling. Keep default full-repository loading for editors and writers. No cache, extra process, Rust port, or file format change.

**Baseline:** `b9a25ab4`, private-work. Scope of this stage is not the entire ongoing performance goal.

## Evidence

The local repository is 147,067 bytes and contains 242 entries. A pure-stub row-list fixture with 20 rows and two image conditions per row makes 40 repository loads and normalizes 9,680 entries. Twenty unmocked single-key lookups measured 78.116 ms median; profiling points primarily to normalization/deepcopy, not JSON parsing. Evidence: `.tmp/perf-remaining-20261129/execution/`.

The real configured global actions are disabled, so this is a representative operation workload, not a claim that 40 conditions currently run in the user's game. Image/OCR scene inspection found no repeated active ROI/template workload warranting a new cache.

## Ownership and constraints

- Production: `src/macroflow/core/storage.py`, `src/macroflow/core/modules.py`, `src/macroflow/execution/player/image.py`, limited to the measured lookup path.
- New regression tests: `tests/test_module_lookup_performance.py`; necessary exact call-contract expectations in clean existing module tests may be updated without weakening snapshot/error assertions.
- Documentation: `docs/module-lookup-performance-2026-11-29.md` and this plan. Coordinator owns `docs/performance-coverage.md`.
- Preserve all unrelated dirty files, private plugins, default full loader, error messages, built-ins, legacy/default normalization, mutable ownership, timers, fresh frames and script repeat reloads.
- One repository read must supply both action and referenced recognition; never call a single-item reader twice across an edit.
- No permanent cache, mtime shortcut, speculative fallback or dependency installation. No GUI, screenshot, real input, game/account operations, EXE/ZIP or push.
- Temporary data `.tmp/perf-remaining-20261129/lookup-implementation/`; logs `.tmp/test-logs/perf-remaining-lookup-*`.

## Acceptance

1. Requested image/action resolution matches full normalization in complete values, types and nested data, including built-ins and removed old fixed names.
2. Disabled/missing/wrong-type references and absent/corrupt/non-dict/unreadable repositories retain current errors/read behavior. Full editor/writer loads remain unchanged.
3. Consecutive lookups immediately see edits, replacement, deletion and path changes; returned objects remain independent across calls. Action and recognition come from the same raw read.
4. Structural regression proves normalization is bounded by the requested dependency set rather than all 242 items; each lookup still performs exactly one read.
5. Complete single-key and row-list paths are measured before/after using the same repository, not just an internal normalizer. Target at least 2x improvement without execution behavior regression. Preserve all samples and overhead boundaries.
6. Related headless tests and import/compile checks run; full-suite comparison when needed does not assume all failures historical. Fresh independent reviewer must PASS the latest candidate before commit, at most three rounds.

## Steps

- [x] Record clean target hashes and observe meaningful performance-structure RED.
- [x] Implement minimal narrowing, sharing existing repository handling and normalizers.
- [x] Test fresh edits, one-snapshot references, errors, built-ins, strict/legacy values, ownership and unchanged full writes.
- [x] Compare real lookup/row-list paths with alternating baseline/current samples; retain only a demonstrated win.
- [ ] Freeze complete files and evidence; run fresh independent review and required regressions.
- [ ] Commit task-only changes after latest PASS. Keep the overall goal active and coverage gaps explicit.

Implementation source/tests frozen; independent review is pending. Evidence and boundaries: `docs/module-lookup-performance-2026-11-29.md`. Five paired samples show 2.522–2.585x improvement; final focused development checks pass 356 tests with six skips plus imports/compile. The wider 728-test run is not all green: its three failures and 25 errors match the 717-test baseline exactly by case and final message. No unrelated tests or acceptance criteria were changed.
