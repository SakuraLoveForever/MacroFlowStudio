# Script editor window and Industrial 1 Implementation Plan

> **For agentic workers:** Execute only your assigned stage. Implementation and independent review use the project's required native implementer/reviewer roles.

**Goal:** Give workflow script steps a large same-process editor and a Notepad option, and simplify the Industrial 1 pilot into shared methods with configurable automatic room entry.

**Architecture:** Reuse PythonSourceEditor/ScriptSession for a dedicated modeless window and reuse it by path. Keep battle/runtime work separate from UI work. Route scripts delegate common mechanics to shared methods.

**Tech Stack:** Existing Python 3.13, PySide6, MacroFlow room and native battle services; no new dependencies.

**Spec:** `docs/superpowers/specs/2026-11-26-script-editor-window-design.md`

## Global Constraints

- User approved both UI preview images on 2026-11-26.
- No GUI/offscreen widget or game execution by agents; the user tests actual interaction.
- No rewrite of the other route scripts, bulk regeneration, build, packaging or push.
- Preserve existing WIP; baseline is HEAD `e0cb740a9bc50154070f053985be611508b5185b` plus the task baseline manifest.
- New room passwords default to `132`; explicit empty strings and saved values retain their meaning.

## Review Focus

- Reopen the same file: one buffer, no lost edits.
- Close editor/main window with unsaved changes: respect save/discard/cancel.
- Relative paths, Chinese names and spaces: correct referenced file reaches each opening method.
- Window sizing and text zoom: growing code area without forcing another main application process.
- Industrial 1: preserve waypoint/flag sequence and swift runtime behavior; no Lua archive read at runtime.

### Task 1: Dedicated editor and executable choices

**Owner:** UI implementer. `ui/qt/context.py`, `pages/scripts.py`, `pages/workflows.py`, `python_source_editor.py`, `script_picker.py`, new `script_editor_window.py`, necessary focused tests and catalog cleanup.

- [ ] Implement the two right-click opening actions using existing Notepad helper and a same-process window.
- [ ] Move existing source-editing functionality to the window; reuse session/buffer for the same path.
- [ ] Give code the expanding layout, native resize/maximize and Ctrl+wheel font zoom.
- [ ] Remove raw Lua originals from executable choice paths while preserving archive files.
- [ ] Run relevant headless tests and compilation; freeze source and write UI handoff.
- [ ] Independently review the frozen candidate and commit only accepted task changes.

### Task 2: Industrial 1 modules and room defaults

**Owner:** Industrial implementer. Industrial 1 pilot script, shared execution helper, native runner/ScriptContext and actual room/default service fields, focused tests.

- [ ] Replace Industrial 1's generated source-path repetition with readable shared method calls and route data.
- [ ] Remove the runtime dependency on Lua archive bytes without changing other route files.
- [ ] Reuse actual room APIs for configurable difficulty/password and map entry; do not invent a camp field absent from the existing API.
- [ ] Use `132` for new-room password defaults; preserve explicit empty and saved settings.
- [ ] Check with fake contexts/drivers and syntax only; freeze source and report limits.
- [ ] Independently review necessary source integration before claiming delivery; user validates gameplay.

### Task 3: Source properties and requested controls

**Owner:** Properties implementer owns new `services/script_properties.py` and its narrow test file. The UI owner consumes that service; the native owner consumes the declared source constants.

- [ ] Read `SCRIPT_PROPERTIES` statically and update only declared literal value spans, preserving Chinese comments and newlines.
- [ ] Reuse one dynamic property dialog from the workflow and dedicated source editor; save through the shared session.
- [ ] Declare and implement backpack `3`, boost sequence text, integer adjacent-key gap in milliseconds and whole-loop gap in seconds (default `20`), optional custom navigation and Chinese comments in the Industrial 1 pilot. Each boost key uses one acknowledged game Collect event, with no hold-duration field.
- [ ] Reuse the existing navigation action/minimap editor for a navigation dictionary; keep the default authored route intact until custom navigation is enabled.
- [ ] Verify source updates and real parameter consumption using focused headless checks, compile and JS syntax checks only.

### Final acceptance

- [ ] Freeze the actual candidate and inspect independent review findings; latest candidate requires PASS.
- [ ] Commit reviewed task changes without unrelated WIP, then hand actual UI/gameplay testing to the user.
