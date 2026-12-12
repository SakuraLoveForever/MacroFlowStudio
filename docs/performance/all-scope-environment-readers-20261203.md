# Group A environment-reader fixture batch — 2026-12-03

## Scope and baseline

Coordinator baseline: `e3c08fe8`. Only the authorized Group A files are changed:
`test_adventure_plugin.py`, `test_adventure_recovery.py`, `test_game_server.py`,
`test_microclient_cache_plugin.py`, `test_qt_document_file_actions.py` (SystemRoot
scope only), `test_script_picker_chapters.py`, `test_ui_shell.py`, and
`test_workshop.py`, all under tests. Extend
`tests/test_environment_fixture_isolation.py` and add this report.

No product code, original dirty source, global runner, actual Qt setup block,
or untracked compiler test is edited. No commit or push was performed. In
particular, the existing Qt initialization scope in the document-file test is
unchanged; the SystemRoot path reader is the only edited scope in that file.

## Minimal owning boundaries: 8 files, 11 sites

| Test file | Sites | Real Python owner and retained behavior |
| --- | --- | --- |
| adventure_plugin | 2 | adventure_plugin selection/tick-error paths; actual plugin.run and JSON/error/retry assertions retained. |
| adventure_recovery | 1 | adventure_recovery.microclient_launch_env; registry flags and exact explicit launch env still checked. |
| game_server | 2 | Same adventure_recovery owner; exact old-env/empty-env inputs, derived launch env, ordering and no-capture assertions retained. |
| microclient_cache_plugin | 2 | plugin.cache_guard.profile_directory; real profile construction, temporary cache deletion and Cookie retention retained. |
| qt_document_file_actions | 1 | document_files.open_file_in_notepad; real SystemRoot path construction and exact mocked Notepad command retained. |
| script_picker_chapters | 1 | Same document_files owner; original archive rejection/session/no-external-launch assertions retained. |
| ui_shell | 1 | startup.spawn_new_instance; real explicit env construction, extraction-key removal/reset flag/PATH assertions retained. |
| workshop | 1 | workshop daily-file reader; worker/connection/day-limit checks and existing cleanup ordering retained. |

All six distinct owner modules were read for every `os.` use. Their relevant
os interface is only `environ` (get/items/unpacking); no path/name/platform
attributes are required. Each fixture locally replaces its owner's os with
`SimpleNamespace(environ=...)`, never a proxy or copied whole os module.
Overlay-style fixtures copy the owner's inherited values then add their test
key. Former clear=True input scopes use only the original specified plain
mapping, preserving the exact synthetic input rather than native process state.

The game-server input-preservation assertion now checks
`adventure_recovery.os.environ` against the same old_env dictionary. This is the
actual unchanged-input contract of microclient_launch_env; checking unrelated
native os.environ would test the wrong input after local isolation. All launch
output assertions remain unchanged. Workshop cleanup registration order is
unchanged: service close/join still precedes restoration of its fixture owner.

Reuse existing standard-library `patch.object`, SimpleNamespace and subprocess,
and already pinned Hypothesis. No dependency was installed. Existing official
research applies: [Mock scoped patches](https://docs.python.org/3/library/unittest.mock.html),
[Python os environment semantics](https://docs.python.org/3.13/library/os.html),
[Microsoft empty-value removal](https://learn.microsoft.com/en-us/cpp/c-runtime-library/reference/putenv-s-wputenv-s?view=msvc-170),
and [Hypothesis settings](https://hypothesis.readthedocs.io/en/latest/settings.html).
These synthetic values are Python readers or explicit-env output inputs, not
values that a real native child must inherit. CPython, Git and product logic do
not need alteration.

## New contracts and actual RED

Extend the existing isolation module rather than creating another framework:

- A deterministic 25-example generated property supplies empty/Unicode keys
  and values and 1–3 real reader-entry sequences. One explicit example covers
  all eleven entries. Real fixture/test bodies and cleanup execute; all six
  outer reader objects and dictionaries must be restored unchanged. There is
  no per-generated-example subprocess overhead.
- A bounded native check runs all eleven actual reader entries in a fresh child
  using the original headless runner. Default-inheriting native grandchildren
  sample empty and Unicode markers before the sequence and after every entry.
  Actual original test bodies and their business assertions execute. Neither
  mocked return values nor Python cached os.environ alone authorize success.
- The existing three-fixture native regression and its original generated
  property remain and reuse the same native sequence assertion helper.

Before changing the eight fixtures, run the new native regression against their
actual old versions. Result: 1 test, 11 failed after-stage subcases. The first
old entry deletes the native empty marker; all later after snapshots remain
missing. This is a sequence RED, not a claim that all eleven old entries were
independently isolated in that single run. The after checks will identify any
later regression once earlier entries preserve the marker.

One original archive-rejection body lives in a GUI-decorated class but uses only
plain page/context objects and a mocked QProcess. The new reader checks call
that exact pure body directly, without its unrelated QApplication class setup.
The class's original skip decoration, every GUI setup method, and the global
constructor/process guards remain unchanged. Thus its pure no-launch path is
exercised while the original GUI tests still skip under their original rules.

## Exact commands and observed outcomes

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
C:/Python313/python.exe tests/run_headless.py tests.test_environment_fixture_isolation.EnvironmentFixtureIsolationTests.test_actual_reader_sequence_preserves_native_empty_and_unicode_values
C:/Python313/python.exe tests/run_headless.py tests.test_environment_fixture_isolation
C:/Python313/python.exe tools/dev_check.py related tests.test_adventure_plugin tests.test_adventure_recovery tests.test_game_server tests.test_microclient_cache_plugin tests.test_qt_document_file_actions tests.test_script_picker_chapters tests.test_ui_shell tests.test_workshop tests.test_environment_fixture_isolation tests.test_dev_environment_properties --timeout 180
C:/Python313/python.exe -m py_compile tests/test_adventure_plugin.py tests/test_adventure_recovery.py tests/test_game_server.py tests/test_microclient_cache_plugin.py tests/test_qt_document_file_actions.py tests/test_script_picker_chapters.py tests/test_ui_shell.py tests/test_workshop.py tests/test_environment_fixture_isolation.py
git diff --check -- tests/test_adventure_plugin.py tests/test_adventure_recovery.py tests/test_game_server.py tests/test_microclient_cache_plugin.py tests/test_qt_document_file_actions.py tests/test_script_picker_chapters.py tests/test_ui_shell.py tests/test_workshop.py tests/test_environment_fixture_isolation.py
```

- RED: `.tmp/test-logs/all-scope-env-readers-red.log`, exit 1, 1 test with
  11 failed subcases. Empty native marker becomes None; Unicode marker survives.
- Focused GREEN: `.tmp/test-logs/all-scope-env-readers-focused.log`, exit 0,
  4 tests, 20.482 seconds, no skips. Both actual native sequence checks and both
  generated properties pass.
- Final related:
  `.tmp/test-logs/dev-check-related-1796298784408629800.json`, imports/tests/
  compile all exit 0; 370 tests, 7 skips, test-suite time 30.384 seconds.
  Stage logs share the report prefix. This covers all eight complete modules,
  environment properties, and default dev/workflow contracts.
- Explicit py_compile and scoped diff check exit 0. Git prints its normal
  LF-to-CRLF checkout notices for several files; no diff-check errors occur.

The seven unchanged skips are the document-file actual Qt menu case, four
Qt-gated script-picker cases, and two Tk DurationVar cases. The pure archive
body is additionally exercised by the new generated/native checks as described
above. Dev-validation's intentionally asserted timeout fixtures may print
exit=124 internally; the final guarded runner did not time out.

## Remaining ledger and limits

The original 27 matching-site inventory is a specific AST-pattern result, not a
repository-wide proof. The previous batch fixed 5; this batch fixes 11. Therefore
**11 original direct sites in 7 files remain**, plus the indirect nested-runner
helper:

- run_headless.py outer lifecycle: 1.
- test_headless_environment_isolation.py: 3.
- test_headless_gui_subprocess.py: 3.
- Actual Qt initialization in test_qt_document_file_actions.py,
  test_qt_python_workflow_page.py, test_qt_task_queue.py: 1 each.
- Original dirty test_ssjj_aim.py: 1.
- Additional indirect caller: test_headless_process_boundaries.py run_guarded.

The original 27-site account and native-boundary grouping remain in
`.tmp/all-scope/test-environment/full5/classification.md` and
`.tmp/all-scope/test-environment/remaining-plan.md`. No other group was modified.

No full suite, actual UI/native input, game/protocol operation, build,
installation, commit or push was run. Actual native Qt startup and previously
reported missing compiler scripts remain unverified/unresolved; no compiler
case was rerun or edited in this Group A batch. Passing the bounded selected
reader sequences does not establish whole-suite Git environment cleanliness.
The coordinator owns fresh independent acceptance and integration.
