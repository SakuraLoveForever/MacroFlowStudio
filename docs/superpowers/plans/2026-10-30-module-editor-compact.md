# Compact Module Editor Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan in the current checkout.

**Goal:** Apply the compact module editor blueprint approved by the user on October 30, 2026.

**Architecture:** Keep recognition and action data unchanged. Apply shared form alignment and bounded controls within ModuleEditorDialog, and use the existing bound_actions context to give module action lists a single-line toolbar without changing script editor toolbars.

**Tech Stack:** Python, PySide6, existing unittest and headless test guard. No new dependencies.

**Spec:** docs/design/module-editor-compact-2026-10-30/README.md

## Global Constraints

- Recognition width 440 px; action width 480 px; margins 16 px, labels 64 px, label gap 12 px, row gap 8 px.
- Buttons 72 × 32 px; keep current font, use the approved alignment and compact spacing.
- Do not create application windows, take screenshots, build executables, or package archives for verification.
- Existing authorization covers implementation, background validation and local commit in the current checkout; do not push.

## Review Focus

- Long field contents must keep their complete values without controlling window width.
- Embedded spin/combo editors must keep native geometry rather than receiving outer control sizing.
- Composite template, region and process rows must share consistent spacing and button widths.
- Recognition mode / direct action switches must shrink away hidden rows without clipping active content.
- Script and plugin action list toolbars must retain their existing layout; module toolbars stay single-line.

## Task 1: Apply approved form and toolbar geometry

**Files:** src/macroflow/ui/qt/module_editor.py; src/macroflow/ui/qt/action_editor.py; tests/test_qt_module_editor.py

- [ ] Run existing module editor and control regression tests before implementation; verify approved dimensions against source and blueprint. Do not add implementation-mirroring tests for this reversible layout change.
- [ ] Set approved dialog dimensions and unify all form rows through ModuleEditorDialog._row, including recognition-specific forms.
- [ ] Configure only module editor controls with layout-managed widths, fixed heights and button sizes; reuse existing compact combo handling for full text popups.
- [ ] In bound action lists use a QHBoxLayout toolbar, omit duplicate headings, and bound the list height; preserve the shared list's other contexts.
- [ ] Run affected tests through tests/run_headless.py; compile changed modules; run the guarded complete suite once and record pre-existing failures without fixing unrelated code.
- [ ] Review the diff, update blueprint approval/implementation status and commit only this task's files with validation summary.

## Execution notes

Using the existing clean codex/unified-rewards checkout keeps run.bat pointed at the modified source. No new branch or worktree is necessary for this bounded approved layout change. Native Qt widget creation is explicitly blocked by the repository's headless runner; verification uses fake-widget unit tests and compilation instead.
