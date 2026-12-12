# Playback Wait Completion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make external PlaybackService.wait callers observe the captured worker's exit after Event completion within the original timeout budget.

**Architecture:** Capture worker A at wait entry and retain the Event.wait→stop/deadline loop. After Event success, join only external A with the same deadline's remaining budget, then check is_alive; no-thread/self-thread callers keep Event semantics and replacement B is never joined.

**Tech Stack:** Python 3.13 standard-library threading/time/unittest, original tests/run_headless.py and tools/dev_check.py; no new dependencies.

**Spec:** [Playback.wait 完成与 worker 退出合同（2026-11-29）](../../playback-wait-lifecycle-2026-11-29.md).

## Global Constraints

- Correctness only; no speedup/Rust candidate. Baseline HEAD `9ffb0435`, original playback `ca77cb44...`; whole goal remains ACTIVE and the full suite is non-green.
- Keep all unrelated dirty and original tests, especially `tests/test_player.py`. Implementer must not stage/commit, build, push or spawn subagents; root owns fresh review and isolated commit.
- No visible GUI or actual game/network operations. New tests use no real Thread/sleep; existing selected modules retain their original owned real Thread/Timer fixtures.
- Keep running/_start/stop/shutdown/_finished, owner/focus/event order unchanged. No monitor thread, persistent run token, cache or compatibility layer; synchronous finished callbacks still run inside the live worker.
- Completed stopped jobs may return True. None remains unlimited, exhausted budget zero; no-thread/self-thread retain Event semantics and the self criterion matches the existing helper.
- Source `72bf7df9...` and test `7d199230...` remain frozen through review. Inherit default TEMP/TMP without override; no full rerun or scope expansion without root authorization.

## Review Focus

These five classes map only to already completed tests/related coverage; they request no new cases or acceptance criteria.

- **Deadline:** `test_event_and_join_share_one_deadline`, `test_exhausted_event_budget_uses_zero_join_timeout`, `test_unlimited_budget_uses_event_and_join_none`; existing `tests.test_workflow_step_timeout` preserves bounded waits. Event and join must share one budget, including zero/None.
- **Captured A:** `test_event_takeover_joins_only_entry_worker` and existing `tests.test_playback_restart` takeover coverage; replacement B must not be joined by A's waiter.
- **No-thread Event:** `test_no_worker_still_waits_for_event_success_or_timeout` and existing `tests.test_plugin_perform_result` succeeded/Event/Timer coverage; absence of a worker must not bypass Event waiting.
- **Cancellation:** `test_stopped_but_completed_job_can_still_return_true`; existing restart/fresh-restart/shutdown-nonblocking tests preserve completion versus success, busy/no-reset and stop behavior. Stop must not override an already successful Event.
- **Self versus external worker:** `test_self_worker_preserves_event_success_without_join`, `test_completed_event_joins_external_worker_before_returning_true`, `test_worker_still_alive_after_join_returns_false`; self skips join, external callers check post-join liveness. Existing plugin lifecycle/Qt background-start/owner-replay coverage remains unchanged; callback completion is not native-thread exit.

---

## Executed sequence and evidence

- [x] **Step 1: Preserve baseline and establish actual RED/GREEN.** Preserved exact original bytes, ownership and 44 tracked dirty hashes. Added 9 pure fake/no-Thread/no-sleep contracts. Actual original headless RED: 7 FAIL/2 PASS; candidate GREEN: 9 PASS.
- [x] **Step 2: Compare the fixed existing scope.** Original 11 modules before/current: 108 each, 2 FAIL/6 ERROR → 1 FAIL/6 ERROR; retained 7 identities/counts/raw traces identical, no added failures. Normal SourceFileLoader, original file/origin/BASE_DIR and exact pyc miss on both arms. Only new tests are thread-free.
- [x] **Step 3: Implement the minimal change and run related checks.** Changed only wait plus directly related doc/comment; other functions AST unchanged. Original dev_check related 142 tests: 1 FAIL/6 ERROR, imports 3 kept; driver skipped compile, then separate compile actually exited 0. Old assertions and all original errors/logs retained.
- [x] **Step 4: Run the separately authorized unique full with frozen source/test.** Inherited default TEMP/TMP, no override. Actual 8876 tests: 62 FAIL/151 ERROR/278 SKIP, exit 1, imports 3 kept, separate compile exit 0. Vs latest 8863: 0 added/213 retained/target FAIL1 not present. Raw 204 equal/9 specific differences preserved, no global canonicalization. This is not a historical scheduling/frequency proof or whole-project green.
- [x] **Step 5: Hand implementation evidence to root.** Final five-file diff/SHA and exact commands/results are handed over. This docs-only header/checkbox supplement changes no implementation, tests, standards or measured facts; no app/tests/compile/full rerun.
- [ ] **Step 6: Root obtains fresh independent review.** `.tmp/perf-remaining-20261129/playback-wait-completion-review1/REPORT.md` is the final acceptance authority; no verdict prefilled and no later documentation change planned after acceptance.
- [ ] **Step 7: Root performs the isolated commit after acceptance.** Preserve unrelated dirty/index ownership; no implementer commit or push.

## Contract coverage / limits

The nine tests and original related scope retain no-thread succeeded/Event/Timer, cancellation, takeover, busy/no-reset, shutdown nonblocking and owner/replay assertions. Full still has 62 FAIL/151 ERROR; no GUI/game/manual custom callback validation or benchmark. Correctness change, not speedup measurement.

Exact argv/env/loader/trace evidence and narrow/full comparison live in `.tmp/perf-remaining-20261129/playback-wait-completion-implementation/`; all logs are under `.tmp/test-logs/`. Do not rerun full or expand scope without root authorization. Maintain source/test frozen through final review.
