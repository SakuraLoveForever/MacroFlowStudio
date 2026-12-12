# Remove Action Detection Limit Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task under the existing execution authorization.

**Goal:** Remove the action module detection deadline while retaining optional sustained matching.

**Architecture:** Delete the deadline from the strict schema, Qt editor, local execution loop and global guard state. Reuse the existing sustained detection helper and interruption mechanisms.

**Tech Stack:** Python 3.13, unittest, PySide6 offscreen.

**Spec:** `docs/superpowers/specs/2026-10-31-module-no-detection-limit.md`

## Global Constraints

- No compatibility layers, new dependencies, visible UI testing, build, package or push.
- Test logs go to `.tmp/test-logs/`; temporary artifacts go to `.tmp/module-remove-detection-limit/`.
- Deliver source through `run.bat`; commit only this task's changes after verification.

## Review Focus

- A target appearing after the former deadline must still succeed.
- A missed observation must restart the continuous timer.
- Stopping a long wait must not execute either result branch.
- Pending global detection must allow other guards to trigger.
- Saved duration must remain valid above the former five-second limit.

### Task 1: Remove the limit end to end

**Files:**
- Modify `src/macroflow/core/module_schema.py`: strict action defaults and validation.
- Modify `src/macroflow/ui/qt/module_editor.py`: remove the approved UI controls and draft field.
- Modify `src/macroflow/execution/player/image.py`: remove strict action deadline and retain interruptible waits.
- Modify `src/macroflow/services/guards.py` and `src/macroflow/services/workflow.py`: remove strict deadline state and reset.
- Test `tests/test_module_redesign.py`, `tests/test_qt_module_editor.py` and `tests/test_qt_secondary_dialogs.py`.

**Interfaces:** Consumes `sustained_detection(state, detected, condition, duration_ms, now)`; produces unchanged success/failure routes and normalized strict action dictionaries without `timeout_ms`.

- [x] Write regressions for late matching, reset, stop, global coexistence, validation/storage and editor states.
- [x] Run regressions before implementation and confirm failures caused by the old deadline.
- [x] Remove strict deadline fields, UI controls, local/global deadline branches and obsolete state.
- [x] Run focused headless regressions; 29 passed.
- [x] Run broader background checks and compile/diff validation; 81 related checks completed (79 passed, 2 skipped). Full suite stalled; all 118 observed failing methods also failed against original source. See `docs/module-no-detection-limit-verification.md`.
- [x] Obtain read-only review; no introduced issues found. Deliver with a local commit and validation summary.

Command environment: `C:/Python313/python.exe`, `PYTHONPATH=.deps;src`, `QT_QPA_PLATFORM=offscreen`.

Focused command: `C:/Python313/python.exe tools/run_headless_tests.py tests.test_module_redesign tests.test_qt_module_editor tests.test_qt_secondary_dialogs.SecondaryDialogTests.test_module_continuous_editor_has_no_detection_deadline`.

Review exclusions accepted: other feature deadlines, existing wall-clock timing during pauses/guard handlers and the existing global polling cadence remain outside this removal. Visible UI checks are prohibited; offscreen editor coverage ran successfully.
