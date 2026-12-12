# Module test count dialog implementation plan

**Goal:** Restore readable repeat counts in the user-approved aligned dialog.

**Architecture:** Reuse CompactNumberField rather than the styled native spin editor whose NoButtons edit rectangle collapses to one pixel. Keep playback behavior unchanged.

**Tech stack:** Existing PySide6 widgets and numeric controls; no new dependency.

**Approved design:** 240px dialog, 16px horizontal margins, full-width right-aligned numeric field, equal-width 确定/取消 buttons. Count range remains 1–999, initially 1. User approved the aligned blueprint on 2026-10-31.

## Steps

- [x] Add an offscreen regression covering readable editor geometry, alignment, range and confirmation/cancellation.
- [x] Implement ModuleTestCountDialog in the module page and replace QInputDialog.getInt at the counted-test entry.
- [x] Update the existing playback test to use the new dialog boundary; run related background tests and compile checks.
- [x] Review the diff and commit only task changes. Do not build, package, show windows or push.

Validation: 29 focused tests passed; py_compile and git diff --check passed. Expanded run: workflow dynamic-field test fails with an invalid module reference, reproduced with the pre-change module page. No visible UI checks, build or package performed.
