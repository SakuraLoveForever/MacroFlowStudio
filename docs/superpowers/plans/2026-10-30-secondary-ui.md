# Secondary UI Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task. The user approved execution and the representative blueprints on 2026-10-30.

**Goal:** Apply the approved Fluent-inspired secondary-window design to all 28 custom dialogs and the inline workflow library while preserving the main UI and existing behavior.

**Architecture:** Reuse PySide6 and RemPalette. Share content sizing, stacked form labels, scoped dialog styling and a small scrollable page navigator in widgets/dialog.py; keep field construction, persistence and execution in their existing owners.

**Tech Stack:** Existing PySide6, unittest, Pillow blueprints; no added runtime dependencies.

**Spec:** docs/superpowers/specs/2026-10-30-secondary-ui-qfluent-design.md

## Global Constraints

- Preserve main navigation, palette, cards and portrait; scope new styles to secondary dialogs.
- 32px controls, 18px checkbox indicators, labels above long fields, no extra numeric +/- buttons.
- Complex editors use a roughly 124px rail with independent scrolling and a fixed footer; simple forms have no rail.
- Preserve image/text/number/process modes, direct actions without recognition, all action fields and validation.
- Preserve capture cancellation/restoration, tool focus, shortcuts, autosave and task lifetime.
- No visible application testing, screenshots, exe build, packaging or push. Run offscreen regressions and background tests with C:/Python313/python.exe and PYTHONPATH=.deps;src.

## Tasks

- [x] 1. Shared shell: add DialogPages, scoped preparation and stacked forms; offscreen tests for page navigation, hidden-page selection, small screens, persistent footer and main-style isolation. Remove obsolete numeric step buttons while retaining validated input and pending edits.
- [x] 2. Editors: migrate ActionDialog and ModuleEditorDialog to approved layouts. Test all schema fields, independent/reference mode, success/timeout branches, direct-action mode and all recognition types.
- [x] 3. Forms and managers: migrate workflow, plugin, trigger, route, settings, script/module pickers, workflow library, processes, regions, diagnostics and screen pickers. Preserve field collection, selection and dynamic visibility; background contracts check inventory coverage.
- [x] 4. Tools and overlays: migrate adventure/rewards/homeland and coordinate tools, keeping existing timers, task lifetime, input capture and restoration. Test geometry and mocked lifecycle without visible windows.
- [x] 5. Verification: run relevant regressions, compile changed sources, then full background suite once; review full task diff, record pre-existing failures separately, update inventory and commit only task files.

## Verification

Each task starts with failing regression coverage for its changed behavior and ends with the affected test modules. Full suite: `C:/Python313/python.exe -X utf8 -m unittest discover -s tests -t .`, with Qt offscreen and native screenshot/input side effects guarded where needed. Logs go under `.tmp/test-logs/`.

## Review Focus

- Long Chinese module names, long template paths and three-action field rows must fit without horizontal clipping.
- Turning recognition off from an active timeout page must select a visible direct-action page and preserve serialized semantics.
- Hidden fields retain original values but cannot impose minimum widths or heights on active pages.
- Capture cancel/error restores nested modal owners; background tool close does not stop a task unless existing behavior does.
- Widgets reused on the main page must not inherit dialog layout sizing or styles.

## Execution Record

- Baseline: Python 3.14 is incompatible with repository NumPy binaries; use the run.bat interpreter C:/Python313/python.exe. Existing focused tests fail in stale module fixtures, numeric suffix/step expectations and nested-wheel expectations; logs: `.tmp/test-logs/secondary-dialog-baseline-py313-2026-10-30.log` and `secondary-dialog-action-baseline-utf8-2026-10-30.log`.
- Ruling: implement in the current clean branch, without an additional worktree; the user is working from this source checkout and approved continuous implementation.
- Ruling: use native PowerShell commands and record verification here; installed plan helper scripts require unavailable /bin/bash.
- Task 1: complete. New contracts failed before implementation and passed afterwards; 41 relevant tests passed (`secondary-shell-regression.log`). Native numeric bounds and pending edit commits remain covered; removed obsolete +/- controls and their button-specific tests/styles.
- Task 2: complete. Recognition actions use scrollable recognition/result/timeout/advanced pages; action modules use front/success/timeout pages and switch away from hidden timeout pages. All four recognition types remain compact forms. 51 relevant tests passed (`secondary-editors-regression.log`), including numeric units/unbounded comparisons and nested capture restoration. Updated stale module fixtures to the already-existing strict schema; no runtime compatibility path added.
- Task 3: complete. Settings/pickers/managers now use the shared presentation; workflow steps separate execution from repeat/wait configuration, and global-only steps omit the navigation rail. Window picker has a disabled choose button and an explicit empty state. Tall simple forms acquire a body scroll area while keeping their footer reachable; height is recalculated at the final compact width. 99 targeted tests passed (`secondary-managers-focused.log`). Wider initial sampling exposed pre-existing strict-schema fixtures in trigger/workflow validation and an old nested-wheel expectation; these are retained for final reporting rather than changing runtime semantics.
- Ruling: remove the trigger editor's duplicate region-pick button, whose callback referenced a nonexistent method. RegionEdit already supplies working pick and show controls; the new constructor regression exposed this while migrating the form.
- Task 4: complete. Rewards, homeland and adventure use compact settings/status pages with fixed footers; coordinate reader retains nonactivating flags and the capture overlay uses a compact theme-colored prompt. Autosave, timers and existing close/task semantics remain covered. 35 relevant tests passed (`secondary-tools-verified.log`); failing-first evidence is in `secondary-tools-red.log`.
- Task 5: complete. Embedded action, route, row-list and recorded-input editors now wrap long tool rows; repeated dialog fitting discovers existing body scrolling; numeric wrappers commit pending values; combo popup fitting tolerates an absent completer popup; standard dialog buttons are localized. Focused regression set passed 39 tests (`secondary-regression-check.log`); Qt sources compile cleanly. Guarded full suite ran 3405 tests with 38 failures, 108 errors and 106 skips; failures are retained for existing non-UI contracts and legacy environment coverage (`secondary-final-full-headless.log`).
- Final review: fresh read-only reviewer found no Critical or Important defects. Minor deferred: action editors retain a 240px minimum editor height on hidden stacked pages, and plugin settings retain a 440px minimum width under the 480px compact cap; both remain within their fixed dialog limits.
