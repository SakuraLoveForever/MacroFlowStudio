# Source-editor / embedded-map fixture migration (2026-12-03)

Implementation evidence for fresh independent review, not an acceptance verdict. HEAD before freeze: `38ed4b1f8f36748ab73d5b1fc42fdc3bd122b7fd`. No product/UI-layout edits or commit.

## Scope and original guarded RED

Owned only `tests/test_script_source_gutter.py`, `tests/test_embedded_navigation_maps.py`, and this report. Both test files were Git-clean before editing. Follow `.tmp/all-scope/next-failures/after7-plan.md` source_owner/logs_reflow scope; no other failure group repaired.

Actual original command, before fixture changes:

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
C:/Python313/python.exe tests/run_headless.py tests.test_script_source_gutter.ScriptSourceGutterTests.test_canceling_a_source_parameter_dialog_keeps_the_document_clean tests.test_script_source_gutter.ScriptSourceGutterTests.test_page_gutter_handler_applies_the_existing_parameter_dialog_to_its_source_call tests.test_embedded_navigation_maps.EmbeddedNavigationMapTests.test_logs_toggle_does_not_change_model_or_preferences
```

Observed **3 tests, 3 ERROR, exit1**, `.tmp/test-logs/all-scope-source-editor-fixtures-old-red.log`:

- Source cancel/edit fakes lacked `_source_window`; real page now forwards into a shared window. Merely setting that field while continuing to patch `scripts.ActionDialog` would bypass the new owner and is not the repair.
- Log toggle fake lacked `_reflow_console`; current toggle records requested state and reflows after visibility/text updates.
- These are measured fixture/owner migrations, not a claim of three newly discovered product bugs or additional completed history candidates.

## Shared source-window owner

- Bind **actual** `ScriptEditorWindow._edit_source_action` to a complete Python fake owner with actual `ScriptSession`, buffer and parsed spans. Patch `script_editor_window.ActionDialog`, the current owner namespace, not the former page dialog.
- Bind **actual** `PythonSourceEditor.refresh_source` to a pure fake editor/cursor. Observe one begin/select/insert/end edit block, cursor preservation/clamp and syntax/control refresh callbacks. No QTextCursor/QObject/widget/application is constructed; this checks the undo-block protocol, not Qt's actual undo engine.
- Preserve accepted edit assertions: only selected call changes; nonselected values/comments remain; constructor receives selected old action and correct owner; refresh, change signal and deferred disposal happen exactly once; old span rejected after another edit.
- Preserve cancellation assertions: document remains clean, value/refresh/change signal/undo-block never invoked, dialog disposed exactly once.
- Original accepted-title rename: `test_page_gutter_handler_applies_the_existing_parameter_dialog_to_its_source_call` becomes `test_shared_window_gutter_handler_applies_the_existing_parameter_dialog_to_its_source_call`. Its original mutation/stale-span assertions remain. Cancellation retains its original title.
- Separate ordinary tests cover exact page forwarding and `_source_window=None` no-dialog behavior.

Generated property: `ScriptSourceGutterTests.test_shared_source_modal_preserves_owner_buffer_history_and_unselected_calls` (max_examples90).

Domain: 1..8 literal delay calls, values1..5000, selected row, accept/cancel/stale-before/stale-during, direct/shared-page path, prior history checkpoint and preexisting dirty buffer. Each draw constructs fresh sessions, including a distinct active/page session; the shared window remains the actual owner. Check same session/history/buffer identities and unchanged history snapshots/saved buffer metadata, unchanged active document and disk bytes, exact source prefix/suffix preservation and one signal/disposal. Stale-during uses real `ScriptSession.replace_source_action` and `_replace_action` freshness validation, not a fake rejection.

The first new-property run exposed an **incorrect test oracle**, not a product bug: cursor was placed beyond the old document and expected to jump to the new end. Source serialization can expand the selected call (including its stable action ID), so actual refresh correctly preserves/clamps the position. Fixture now uses a valid end-of-original-document position and the actual preserve-or-clamp contract. Original assertions were not weakened. `.tmp/test-logs/all-scope-source-editor-fixtures-green1.log` retains the 39-test/1FAIL result; `green2.log` records 39 OK after correction.

## Log minimap toggle collaborator

Original log test gains only the exact requested-state/reflow collaborator plus stronger no-mutation observations. It retains original visibility/text/model/context assertions.

Generated property: `EmbeddedNavigationMapTests.test_logs_toggle_trace_only_changes_requested_visibility_text_and_reflows_once` (max_examples60): Boolean traces length1..20, including repeated equal states. Actual `LogsPage._toggle_minimap` must produce exact requested state, visible/text transcript and exactly one argument-free reflow per request. The reflow spy also checks those state changes already happened when called. Model events/settings remain identical and no model/context methods run. Both minimap navigation snapshot seams are forbidden.

This intentionally does **not** execute `_reflow_console` geometry/layout or claim actual console rendering coverage.

## Reuse and sensitivity

Reused installed Hypothesis bounded strategies/[short traces](https://hypothesis.readthedocs.io/en/latest/stateful.html), existing session/parser/editor logic, and stdlib [namespace-correct patching](https://docs.python.org/3.13/library/unittest.mock.html#where-to-patch). No installation or new dependency. Python fake cursor/menu/dialog collaborators avoid real Qt objects; existing QRect/QPoint/QSize value-only objects remain allowed by coordinator clarification.

Scratch executor: `.tmp/all-scope/source-editor-fixtures/history_probe.py`. Cloned functions use **live owner globals**, not captured stale copies. Each selector runs separately:

```powershell
$env:PYTHONPATH="$PWD/.tmp/all-scope/source-editor-fixtures;$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
C:/Python313/python.exe .tmp/all-scope/source-editor-fixtures/run_probes_final.py
# Each underlying command is:
# C:/Python313/python.exe tests/run_headless.py history_probe.CLASS.METHOD
```

Exact per-selector argv, source/log hashes and counterexamples: `.tmp/all-scope/source-editor-fixtures/evidence.json`.

- Actual prior page owner from `8d3908c7^`: complete compatible fake page with distinct real session uses the old page dialog rather than current shared owner; semantic assertion fails. No absent `_session`/Qt/helper error accepted.
- Actual prior log toggle from `9c8ecd5a^`: requested state stays None instead of False; semantic assertion fails.
- **17 current mutants detected:** cancel-to-accept; ignored pre-dialog freshness; wrong active session; wrong selected span; missing disposal/refresh/change signal; ignored during-dialog freshness; missing undo block; missing page forwarding; omitted requested state; reversed visibility/text; omitted/duplicated reflow; settings write; model clear.
- All 19 prior-owner/mutant selectors exit1. Eighteen are assertion FAIL; `CancelAccept` is **ERROR1 containing only two Hypothesis AssertionError subcases** (accepted value not read, cancelled source changed). This semantic ExceptionGroup is reported accurately, not a missing-fixture error. Initial and final logs are retained separately.

## Final commands / observations

```text
C:/Python313/python.exe tests/run_headless.py tests.test_script_source_gutter tests.test_embedded_navigation_maps
C:/Python313/python.exe tools/dev_check.py related tests.test_script_source_gutter tests.test_embedded_navigation_maps
C:/Python313/python.exe .tmp/all-scope/source-editor-fixtures/check_freeze.py
```

- Complete two modules: **39 OK / 0skip**, including existing QRect corner-anchor case (`green2.log`; before final additional exact callback assertions).
- Final related command: **68 OK / 0skip; imports/tests/compile exits0/0/0**. Report `.tmp/test-logs/dev-check-related-1796310738072388000.json`; wrapper `all-scope-source-editor-fixtures-related-final.log` covers final test bytes.
- Owned2 py_compile, all unrelated original method AST retention, the three authorized method migrations, parent/mutant log hashes, owner raw hashes and owned-path diff check: `.tmp/test-logs/all-scope-source-editor-fixtures-static-final.log`. Three deliverables frozen in `.tmp/all-scope/source-editor-fixtures/freeze.json`.
- Prior source-window/reflow commits are contract provenance, not newly completed bugs. No product/UI-layout changes, independent self-approval, build/install/commit or full-suite claim.

## Unexecuted domains

No QApplication/QCoreApplication/QObject/widget, actual dialog, window/screen/event loop, navigation probe, process discovery, native/network/input/game integration or GUI rendering. Existing Qt pure value objects are distinguished from GUI/application construction. Parser/source compilation validates text without executing authored script bodies. Other agents' library-preview/disabled-module files and all unassigned product files remain untouched.
