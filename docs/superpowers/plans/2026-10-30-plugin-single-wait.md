# Plugin Single Detection Wait Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans with superpowers:test-driven-development. The approved preview is binding.

**Goal:** Give finite plugins one immediate detection budget, skip undetected conditions on timeout, and retain global workflow restarts.

**Architecture:** Remove plugin pre-detection delays and the optional one-shot path. Reuse the existing monotonic deadline and cancellation callbacks; return a completion/skip outcome so the plugin page does not report skipped actions as completed. Preserve confirmation failures as explicit errors.

**Tech Stack:** Python, unittest, PySide6; no new dependencies.

**Spec:** `docs/design/plugin-single-wait-2026-10-30/design.md` (approved 2026-10-30; label is 检测等待, without a placeholder letter).

## Global Constraints

- Work in the existing source checkout so root `run.bat` uses the delivered changes; no new branch or worktree.
- No visible UI testing, application launch, build, packaging, or push.
- Run relevant tests first, then the complete background suite; save logs under `.tmp/test-logs/`.
- Preserve current plugin timeout values, remove obsolete configuration fields without compatibility paths.
- Commit only this task's changes and include validation in the commit summary.

## Review Focus

- No lobby, no usable frame, or no target consumes the configured budget and skips without stopping the workflow.
- An operation already sent without confirmation is reported as unknown, never successful or automatically resent.
- Stop, pause, and global restart work before recognition and throughout the wait, including zero-duration checkpoints.
- No send or click occurs after the budget is exhausted by slow recognition or connection setup.
- Immediate execution, workflow execution, settings, summaries, and persisted values use the same single timing contract.

### Task 1: Unify finite plugin timing end to end

**Files:**
- Modify: `src/macroflow/core/workflow_plugins.py`, `src/macroflow/services/plugin_settings.py`, `src/macroflow/services/workflow.py`.
- Modify: `src/macroflow/execution/background_game_actions.py`, `src/macroflow/execution/player/guards.py`.
- Modify: `src/macroflow/ui/qt/pages/plugins.py`, `src/macroflow/ui/qt/workflow_editor.py`, `plugin_settings.json`.
- Update: existing plugin/wait/guard regression tests, `docs/background-game-plugins.md`, approved design status.

**Interfaces:**
- `plugin_wait_options(config)` returns only `wait_timeout_seconds`.
- `run_background_game_action(kind, *, stopped, wait, progress, wait_timeout_seconds=20, paused_seconds=lambda: 0.0)` returns True when completed, False when undetected and skipped, None when cancelled; actual errors raise. The pause provider reuses the player's cumulative pause duration, excluding pauses without excluding global-handler or recognition work.
- Plugin settings no longer expose `before_ms` or `wait_until_success`.

- [x] Add fake-time regressions for no-target skip, confirmation error, shared settings, immediate detection, pause/stop/global restart, slow recognition, and UI outcome reporting.
- [x] Run the new tests before implementation. Expected: fail for the current timeout/old timing behavior.
- [x] Remove obsolete timing paths, implement skip results and confirmed UI text, correct misleading global restart logging.
- [x] Update old tests around intentionally removed one-shot and delay behavior; preserve meaningful safety assertions.
- [x] Run focused tests; record pre-existing failures separately below.
- [x] Run `python -m unittest discover -s tests -t .` with captured logs; compare failures with original sources below.
- [x] Review the final diff and check changed Python files compile; commit with summary and validation.

## Execution Record

- 2026-10-30: Approved design and wording correction incorporated; implementing in the existing source checkout as required by source-launch delivery.
- Initial RED: new single-wait regression suite failed on old one-shot/default timeout behavior and obsolete shared timing fields. Initial GREEN: 12 tests passed, extended to 16 with real global restart and pause checks.
- Read-only review found native metadata scans could send after expiry, slow home recognition could succeed after expiry, and callback overhead was mistaken for pause time. Added three narrow regressions and fixed all three in one pass; 65 affected tests passed, including pause and native notice cases.
- Final boundary regression: an expired native-window scan must preserve a previously sent but unconfirmed close result. Confirmed RED, then GREEN after preserving pending state; no capture or new send follows expiry.
- Final focused run: 144 tests, 142 passed and two errors in unchanged `AdventureEntry._match` (`KeyError: 'template'`). The same errors reproduce using original HEAD popup tests. Log: `.tmp/test-logs/plugin-single-wait-focused-final.log`.
- Full background run with final production changes: 3403 tests, 72 failure reports and 115 errors. A read-only import overlay restored original HEAD versions of all modified Python modules and reran the 163 failing methods: 162 methods reproduced existing failures/errors. The only remaining method expected the removed, incorrect restart-skipped log. It has been rewritten to exercise the real restart callback and require cancellation without a skipped log; the final 68-test regression run passes. Logs: `.tmp/test-logs/plugin-single-wait-full-verified.log`, `.tmp/test-logs/plugin-single-wait-failed-baseline.log`, `.tmp/test-logs/plugin-single-wait-review-final.log`.
- All 19 changed Python files compile; `git diff --check` passes. Existing module-schema, unrelated layout and storage failures remain outside this change. No application launch, build, packaging or push was performed.
