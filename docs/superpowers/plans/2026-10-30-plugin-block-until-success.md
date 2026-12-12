# Plugin Block Until Success Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans and superpowers:test-driven-development. Execute inline under the user's standing authorization.

**Goal:** Add the approved blocking checkbox beside finite plugin detection waits.

**Architecture:** Persist `block_until_success` alongside the retained timeout. An absent runtime deadline keeps the existing detection and confirmation loops cancellable without resending operations. Disable the complete numeric field rather than only its hidden QSpinBox.

**Tech Stack:** Python, PySide6, unittest; no added dependencies.

**Spec:** `docs/superpowers/specs/2026-10-30-plugin-block-until-success-design.md`.

## Global Constraints

- Keep source changes in the current checkout used by root `run.bat`.
- Follow the approved preview; no visible UI checks, app launch, build, packaging or push.
- Preserve unrelated edits; test logs belong to `.tmp/test-logs/`.

## Review Focus

- Blocking bypasses the timeout for detection and confirmation, never bypassing stop/global restart.
- A sent operation remains single-send even after the configured finite budget passes.
- Disabling the hidden spin alone must not leave the visible numeric editor editable.
- Saved mode and timeout survive reopening and are shared by immediate/workflow execution.
- Unchecked behavior retains timeout skip and unconfirmed-result errors.

### Task 1: Add blocking mode end to end

**Files:** `src/macroflow/core/workflow_plugins.py`, `src/macroflow/execution/background_game_actions.py`, `src/macroflow/ui/qt/pages/plugins.py`, `src/macroflow/ui/qt/workflow_editor.py`, relevant plugin regression tests and `docs/background-game-plugins.md`.

**Interfaces:** `plugin_wait_options(config)` returns validated `wait_timeout_seconds` and boolean `block_until_success` (default False); `run_background_game_action(..., block_until_success=False)` uses no deadline when enabled. Settings dialog saves both fields, disables its entire timeout input/unit row on toggle and updates its explanation.

- [x] Add fake-time tests for late detection/confirmation, cancellation, shared persisted configuration and disabled editor behavior; update old expected normalized configs.
- [x] Run those tests before production changes; verify failures identify missing blocking support.
- [x] Implement the mode using the existing runtime loops and approved inline checkbox.
- [x] Run focused tests, then attempt the full background suite; compare unrelated failures against original sources.
- [x] Review the diff, compile changed Python files and run `git diff --check`; commit with validation summary.

## Execution Record

- User approved the two-state preview on 2026-10-30. Implementation stays in the existing checkout so `run.bat` loads it directly.
- Pre-flight: one end-to-end task; core normalization supplies both execution entry points. No additional runtime dependency.
- RED: affected tests failed on missing blocking keyword/config/checkbox and new validation before implementation. GREEN: 160 affected background checks pass, including delayed process/frame discovery, delayed completion, single-send confirmation, stop/global restart, actual errors, shared settings, immediate execution and offscreen controls. Final affected log: `.tmp/test-logs/plugin-block-affected.log`.
- Runtime: use `C:/Python313/python.exe`, matching `run.bat`, with `.deps` and `src` in `PYTHONPATH`. System `python` resolves to 3.14 and cannot load bundled 3.13 NumPy extensions. Early diagnostic runs were discarded; no dependencies were changed.
- Existing failures: `test_global_polish_preserves_plugin_stepper_geometry_and_buttons` fails identically with original HEAD. `test_real_global_restart_during_detection_reaches_requested_row` loops in original HEAD because workflow restart always chooses row 1; the diagnostic runner skips that test, while a new finite fake-time regression verifies blocking waits still honor global restart cancellation. The final green affected list excludes only these two known issues.
- Full background attempt used the existing `tools/run_headless_tests.py` guards plus offscreen Qt. It reached 2633 test methods, then stalled in the unchanged `tests.test_recognition.ImageTests.test_image_dialog_saves_template_region_mode_and_disabled_fallback`: Tk `_root()` traverses an endless Mock parent chain. Timeout traceback saved in `.tmp/test-logs/plugin-block-full-verified.log`; stuck diagnostic processes were terminated. Full-suite completion is not claimed.
- All 122 failing/error methods observed before that stall reproduced using original HEAD Python sources through a read-only import overlay; log `.tmp/test-logs/plugin-block-failed-original.log`. The full attempt's child-process Qt imports also lacked inherited `PYTHONPATH`; the final affected run supplies it explicitly and passes.
- Updated the secondary-dialog test's normalized settings fixture for the new boolean. That broader test already stops earlier on an invalid empty module object; its original failure reproduced in the baseline check. No unrelated module-schema, theme or workflow restart fixes are included.
- Independent read-only review found no actionable issues in changed production paths: blocking covers discovery and confirmation, cancellation/guard checkpoints and single-send state remain effective, and the visible numeric editor inherits disabled state. Visible layout checks and unrelated baseline issues were outside its verdict, matching the project prohibition on visible UI testing.
- Final verification: 160 affected checks passed; all 11 changed Python files compile; `git diff --check` passed. Only task files are included in the local commit; no application launch, build, package or push.
