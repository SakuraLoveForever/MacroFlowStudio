# Recognition and action modules implementation plan

> **For agentic workers:** Use superpowers:executing-plans inline. Track completed steps here and in `.tmp/module-binding-implementation/progress.md`.

**Goal:** Ship the approved compact recognition/action editors, explicit action bindings, and updated existing module and script data.

**Architecture:** Add a pure schema/validation boundary for recognition and action definitions. Keep recognition probes read-only; execute ordered success/timeout lists in the existing player. Global monitoring resolves the same recognition binding while retaining scheduling at the call site. Replace the old mixed editor and remove obsolete module execution branches.

**Tech Stack:** Python, PySide6, existing ActionListEditor, RapidOCR/OpenCV/psutil, unittest.

**Spec:** `docs/superpowers/specs/2026-10-30-recognition-action-modules-design.md`; user approved the aligned compact blueprints with “可以”.

## Global constraints

- Exactly two module kinds: recognition and action. Existing scope categories remain call-site/library organization.
- Recognition supports image, text, number and process. Direct actions perform no recognition work.
- No runtime compatibility layers or automatic migrations. Perform the authorized one-off data rewrite after a recoverable snapshot and impact inventory.
- Preserve module keys, action IDs, script branches, action order and global cooldowns; move numeric comparisons into binding definitions.
- Use only background tests; never start widgets, capture the desktop, send input or build/package for validation.
- Keep compact widths 560/640 and aligned label/input columns from the approved blueprints.
- Commit only scoped source/docs/tests; user scripts and local configuration remain private. Do not push.

## Review focus

- Missing/disabled references, cycles and nested modules must report errors and cannot reuse a previous match position.
- Readable but unequal numbers must keep polling until timeout; historical comparisons use zero timeout for immediate branching.
- Direct global actions must respect polling/cooldown without capture or tight loops.
- Timeout actions finish the module, preserving script-level routing and cancellation.
- Data rewrite must cover nested lists, workflow config and in-memory drafts, with no dangling keys.

## Tasks

### Task 1: Define the new module schema

**Files:** Create `src/macroflow/core/module_schema.py`; modify `src/macroflow/core/storage.py`, `src/macroflow/core/modules.py`; tests `tests/test_module_binding_schema.py`.

**Interfaces:** `new_recognition_module(**values) -> dict`, `new_action_module(**values) -> dict`, `normalize_module(value, key='') -> dict | None`, `validate_module(obj, modules) -> None`, `resolve_recognition(obj, modules) -> dict | None`.

- [ ] Write and run failing tests for four recognition modes, two kinds, clean serialization, missing references, invalid coordinates and direct mode bypass.
- [ ] Implement schema defaults/validation and repository serialization; remove old schema normalization and key fallbacks.
- [ ] Run schema and repository tests; update assertions for deliberately removed behavior.

### Task 2: Execute bound actions and global monitoring

**Files:** Modify `execution/player/image.py`, `execution/player/modules.py`, `execution/player/core.py`, `services/guards.py`, `services/actions.py`, `core/workflow_plugins.py`; tests `tests/test_module_binding_execution.py`, affected guard/recognition tests.

**Interfaces:** Player `_execute_bound_module(action, obj, hwnd, script_stack, depth)` uses `resolve_recognition`; recognition returns a current result including number/coordinates. Success and timeout use ordered `on_success_actions`/`on_timeout_actions`.

- [ ] Write and run failing tests for recognition disabled, success/timeout once, number polling, missing reference, nested match lifetime, cancellation and scope scheduling.
- [ ] Implement binding execution and matched-position/close-process actions; preserve ordinary raw image actions while removing obsolete module recheck/hold/disappearance/second-match paths.
- [ ] Resolve global bindings against the same repository; keep cooldown and monitoring in registration metadata/config.
- [ ] Run affected execution and guard tests.

### Task 3: Implement the approved compact editors

**Files:** Replace `ui/qt/module_editor.py`; modify `ui/qt/action_editor.py`, `ui/qt/pages/modules.py`, `ui/qt/models.py`, `services/module_probe.py`, `services/module_library.py`; tests editor validation/construction with mocks.

**Interfaces:** `ModuleEditorDialog(parent, obj, modules=..., key='')` dispatches on `module_kind`, returns only current schema, tests recognition read-only and actions through the existing playback test entry.

- [ ] Add failing background tests for draft/validation, aligned form layout, optional recognition visibility and disabled save for invalid binding.
- [ ] Build recognition forms at 560 px and action forms at 640 px with common input boundaries, equal timing columns, success/timeout tabs and selected-action editing.
- [ ] Update library creation, summaries, insertion and references to use the two kinds; remove row-level numeric comparisons and redundant module overrides.
- [ ] Run related background tests and Python compilation.

### Task 4: Rewrite authorized existing configuration

**Files:** One-off script/inventory/snapshot under `.tmp/module-binding-implementation/`; local ignored module/script/workflow/settings files.

**Interfaces:** Offline rewrite uses source JSON, not normalization of old definitions; produces only the new schema and validates every reference before writing.

- [ ] Inventory definitions/references, back up affected files and store path/size/SHA-256 manifest.
- [ ] Extract recognition definitions, merge primary and success actions, preserve timeout sequences, move comparison values into dedicated bound action definitions with timeout zero.
- [ ] Update script, nested, workflow and draft references; preserve IDs and branch destinations; move global cooldowns to call sites.
- [ ] Verify all generated definitions and references, backup hashes and idempotent new-schema inventory.

### Task 5: Verify and deliver

**Files:** Design/plan progress; relevant source and tests.

- [ ] Review the diff and remove all active obsolete module branches and controls.
- [ ] Run affected tests then one complete `python -m tests.run_headless`, recording real exit codes under `.tmp/test-logs/`.
- [ ] Complete read-only review, address material findings with regression coverage, compile changed files and run `git diff --check`.
- [ ] Commit validated source/docs/tests; report source startup with `run.bat`, commit and test results.
