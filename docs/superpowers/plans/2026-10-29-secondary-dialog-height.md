# Secondary Dialog Height Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Make single-line controls in secondary dialogs share one stable height while preserving content-sized widgets.

**Architecture:** Keep the change in the existing Qt stylesheet so every `QDialog` inherits it. Add a stylesheet contract test and retain the separate execution-mini position regression fix.

**Tech Stack:** PySide6, Qt stylesheet, `unittest`.

**Spec:** `docs/superpowers/specs/2026-10-29-secondary-dialog-height-design.md`

## Global Constraints

- Use existing Qt/PySide6; do not add dependencies.
- Do not change field defaults, persistence, or dialog sizing strategy.
- Do not start visible UI for validation.

## Review Focus

- `QComboBox`, `QLineEdit`, and spin boxes in the same dialog must render at one height.
- Dialog action buttons must match the single-line control rail.
- Multi-line editors and content views must keep their own heights.
- A hidden execution HUD must reload the latest saved position before the next run.

### Task 1: Secondary dialog control rail

**Files:**
- Modify: `src/macroflow/ui/qt/theme.py`
- Test: `tests/test_qt_theme.py`

- [ ] Add a stylesheet contract asserting the `QDialog` single-line rule uses 32px minimum and maximum height.
- [ ] Run the focused theme test and observe failure.
- [ ] Set `QDialog` buttons and single-line fields to `min-height: 32px; max-height: 32px;`.
- [ ] Run the focused theme test and confirm it passes.

### Task 2: Execution HUD saved position

**Files:**
- Modify: `src/macroflow/ui/qt/execution_mini.py`
- Test: `tests/test_qt_mini_window_reshow.py`

- [x] Add a regression test for changing `execution_mini_position` between two runs.
- [x] Reload saved coordinates when a hidden HUD is shown again.
- [x] Run mini-window regression tests.

### Task 3: Verification

- [ ] Run the focused Qt tests and Python compilation.
- [ ] Commit only the height and saved-position changes.
