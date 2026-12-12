# Action editor layout implementation plan

> **For agentic workers:** Use superpowers:executing-plans to implement this approved layout inline. Backend diagnosis is already delegated separately.

**Goal:** Implement the user's approved dark two-column action editor, preserving every editable action field and serialization behavior.

**Architecture:** Keep PySide6 and the existing field schema. Arrange image actions in a full-width module section, two columns of settings, and a full-width click/recovery section. Reuse the plugin's compact numeric editor rather than adding a UI dependency.

**Tech Stack:** Python, PySide6, unittest and tests.run_headless.

**Spec:** User-approved preview: C:/Users/10524/.codex/generated_images/01a187e7-267d-79e0-a5e1-975351eb470a/exec-f6cfaf74-323b-4d15-81bd-3ea609f20434.png; approval: “采用这版双列布局”.

## Global constraints

- Keep the original dark palette, compact inputs and horizontal minus/plus buttons.
- Show module inheritance explanations directly; preserve all current fields and stored values.
- Do not start the application or perform visible UI checks. Use background tests and compilation only.
- Do not change user templates, thresholds, regions or scripts to mask recognition failures.
- Commit validated task changes locally; do not push or package.

## Review focus

- Long module names must fit dropdown and completion results after options change.
- Managed input geometry must survive global style polishing and text changes.
- Both image_match and global_detect must retain every field and value.
- Conditional branch controls must keep saved values when hidden.
- Numeric editing must preserve native bounds and save through the original QSpinBox value.

## Tasks

- [x] Add a background regression for layout-managed input sizing; run it red, implement the exemption, rerun green.
- [x] Reuse CompactNumberField; implement the approved sections with QHBoxLayout/QVBoxLayout, preserving _collect and unrelated action forms.
- [x] Update editor contracts and verify field creation/conditional visibility with mocks; no QApplication or widgets may be instantiated by tests.
- [x] Review the full task diff and run relevant tests plus one full headless suite. Include validation summary in the local delivery commit.

## Execution notes

- Backend discovery and template diagnostics have separate regression coverage. Their final verification is combined with this layout change.
- Existing popup clipping/name trace fixes are already committed in the base; preserve them.
- Validation: combined targeted run 132 tests (1 skipped); full headless run 3291 tests (93 skipped), 93.953 seconds, exit 0. Changed Python files compile; diff whitespace check passes.
- Review: retained PySide6 and the existing numeric controls; no new dependency or framework migration. Read-only review found two template/numeric edge cases, both covered by regressions before the full run.
