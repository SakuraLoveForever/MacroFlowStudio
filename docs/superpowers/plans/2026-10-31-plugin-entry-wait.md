# Plugin Entry Wait Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans and superpowers:test-driven-development under the existing continuous execution authorization.

**Goal:** Add an optional per-plugin entry wait, disabled by default and initially three seconds.

**Architecture:** Extend the existing shared plugin options with `entry_wait_enabled` and `entry_wait_seconds`. Perform the interruptible wait in `run_background_game_action` before creating the detection deadline, so both entry points reuse it.

**Tech Stack:** Python 3.13, PySide6, unittest; no additional dependencies.

**Spec:** `docs/superpowers/specs/2026-10-31-plugin-entry-wait.md`

## Global Constraints

- Approved preview: `docs/design/plugin-entry-wait/preview.png`.
- No visible UI launch/inspection, build, package or push. Tests use fake clocks, native mocks and offscreen Qt only.
- Logs `.tmp/test-logs/`; scratch `.tmp/plugin-entry-delay/`; commit task changes after verification.

## Review Focus

- Default disabled must start detection without a forced wait.
- Entry wait cannot consume the detection budget, including a shorter detection budget.
- Stop/global restart during entry wait must prevent discovery or sends.
- Pause extends entry wait; each reentry starts a fresh wait.
- Visible numeric editor and hidden spin must enable together and retain saved values.

### Task 1: Configure and execute entry waiting

**Files:** `src/macroflow/core/workflow_plugins.py`, `src/macroflow/execution/background_game_actions.py`, `src/macroflow/ui/qt/pages/plugins.py`, `src/macroflow/ui/qt/workflow_editor.py`; tests `test_plugin_entry_wait.py` and existing option/Qt contracts.

**Interfaces:** `plugin_wait_options(config)` returns timeout, blocking and the two entry-wait fields; `run_background_game_action` accepts those fields as keyword arguments. Existing settings normalization and callers forward the shared options unchanged.

- [x] Write failing tests for defaults, validation, per-plugin persistence, execution order/budgets, blocking, stop/pause/restart, both entry points, and Qt state/roundtrip.
- [x] Run new tests and confirm missing entry-wait support causes failures.
- [x] Extend options and runner; add the approved row, hint and workflow summary; update existing full-dictionary expectations.
- [x] Run focused and related background checks, compile and diff checks; attempt full safe suite with known stalls bounded and report existing failures.
- [x] Obtain read-only review, address introduced issues, record verification and commit.

Verification: `docs/plugin-entry-wait-verification-2026-10-31.md`. The 11 new tests pass; related tests: 137 pass, 1 existing hang skipped, 2 baseline failures reproduced. Full safe suite reached a separate baseline hang at the 240-second limit; all 118 failure/error methods seen before abort also reproduce on baseline source. No new issue found by read-only review. Compile and diff checks pass.
