# Draft persistence performance — 2026-11-29

## Candidate status

**Experiment NO-GO. Production has been restored to its pre-experiment state; no draft implementation code was merged.** The unchanged-workload gain does not offset the failed edited-tick gate: the large edited workload regressed 10.35%, with all four pairs slower by approximately 8-14%. No cache or acceptance-threshold change was added to rescue this candidate. The implementation, test and measurements described below are retained experimental evidence, not current production behavior.

Baseline: `605fd437` on `private-work`. Measurements use constructed scaling workloads, not the user's currently open documents.

## Rejected experimental implementation

- Keep the 3000 ms timer, current save callback, settings write lock and atomic writer.
- Encode the complete synchronous non-owning draft view using standard-library JSON. Compare against the stored draft's JSON representation, preserving numeric type, signed zero and mapping order.
- When changed, reuse that encoding with `json.loads` to create a fully owned JSON tree. No live action/settings/step/metadata references escape into app settings. Settings drafts consequently use their existing on-disk JSON types (tuple becomes list; JSON object keys become strings).
- Public `to_draft()` still defaults to the original independent owned Python snapshot, including tuple and integer-key types. `owned=False` is a temporary synchronous view, not a persistent snapshot.
- Use `dataclasses.fields/getattr` for shallow model views and JSON `default` for nested model dataclasses, retaining the existing `asdict` field shape without a custom deep comparator.
- Copy model data once in `from_draft` so restored sessions cannot mutate the stored snapshot through nested aliases.
- A small service transaction retains only the previous two draft-key references. On any update/write error it restores those keys and re-raises, preserving unrelated settings mutations and retry on the next tick. It neither replaces nor clones the complete shared settings dict.
- No revision, change-signal assumption, history-length heuristic, cross-tick cache, new dependency, Rust, UI/layout, input, game operation or packaging.

Reuse: [Python 3.13 dataclasses shallow-copy recipe](https://docs.python.org/3.13/library/dataclasses.html#dataclasses.asdict) and [JSON encoder/decoder](https://docs.python.org/3.13/library/json.html). Existing standard-library capabilities cover the requirement; no third-party integration is needed.

## TDD and correctness evidence

- Before production edits, target files were clean and SHA-256 was saved in `implementation/baseline-sha.json`.
- Initial RED: 16 tests, 6 expected failures: unchanged owned copying/writing; equivalent tuple/list repeated writes; nested dataclass repeated writes; restored nested aliasing; initial-save rollback; update/removal rollback.
- Current targeted GREEN: 17/17. The additional canonical JSON ownership test was also run against the real git-baseline updater and failed as expected (`json-owned-red.txt`).
- Covered: initial persistence, repeated unchanged dirty ticks, direct nested edits, names/paths, workflow fields, undo/redo, bounded history, bool/int/float, signed zero, mapping order, tuple/list equivalence, nested dataclasses, all source-buffer persisted fields, revision, independent stored/default snapshots, normalized recovery, closing/removal, clean ordinary/Python sessions, pending recovery exclusion, save failure propagation/retry and unrelated settings survival.

## Full timer measurements

Both versions execute actual `AppContext._persist_drafts` and `save_settings` bodies extracted by AST, using `SimpleNamespace` rather than Qt objects. Baseline session/updater code comes from `git show 605fd437`. The existing `storage.save_app_settings/_write_json` performs real atomic writes only under `.tmp/perf-next-20261129/implementation/`.

Each workload contains the indicated number of script actions plus the same number of workflow steps. Initial persistence is outside timing. Four alternating old/new pairs each contain six timer ticks. Edited ticks change nested fields at the last action and last step before each call. All resulting old/new files are byte-identical within each workload/case, including order and numeric representations.

Initial candidate: JSON comparison followed by a separate owned `to_draft()` copy. Rejected: unchanged large workload improved 6.47x, but edited ticks regressed approximately 17–18%. Original samples remain untouched in `implementation/benchmark.json` and `.tmp/test-logs/perf-next-impl-benchmark.log`.

Current JSON-owned candidate:

| Rows per document | Case | Baseline sample medians (ms) | Candidate sample medians (ms) | Median old / new (ms) | Result |
| --- | --- | --- | --- | --- | --- |
| 500 | unchanged | 9.953 / 9.636 / 9.042 / 10.750 | 1.365 / 1.464 / 1.487 / 1.277 | 9.794 / 1.414 | 6.92x faster |
| 500 | edited | 9.658 / 9.372 / 9.128 / 8.821 | 10.341 / 9.755 / 9.538 / 9.620 | 9.250 / 9.688 | 4.73% slower |
| 5000 | unchanged | 88.367 / 84.387 / 163.872 / 158.511 | 14.527 / 14.434 / 25.094 / 24.879 | 123.439 / 19.703 | 6.27x faster |
| 5000 | edited | 156.036 / 156.963 / 153.837 / 157.498 | 169.568 / 174.888 / 175.387 / 170.515 | 156.499 / 172.701 | 10.35% slower |

Every current unchanged sample performed zero owned `to_draft()` calls and zero atomic writes after initial persistence; the baseline performed six per document and six writes. Edited current samples used six owned JSON decodes and six atomic writes, with zero redundant `to_draft()` copies. All raw tick samples, file hashes/paths and per-sample counts are retained in `implementation/benchmark-json-owned.json`; reproduction scripts are `benchmark.py` and `benchmark-json-owned.py` in that folder.

No peak-memory/allocation measurements were performed. The runtime was visibly variable across sample pairs; both versions drifted together, so all samples and paired ordering are retained rather than dropping slower samples.

## Commands and observed outcomes

All commands use `C:/Python313/python.exe`. Test environment:

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
```

1. `tests/run_headless.py tests.test_draft_persistence_performance`: RED exit 1, 16 tests / 6 failures (`perf-next-impl-red.log`); current GREEN exit 0, 17 tests (`perf-next-impl-json-owned-green.log`).
2. `.tmp/perf-next-20261129/implementation/benchmark.py`: exit 0; first candidate is performance NO-GO for edited ticks. `.tmp/perf-next-20261129/implementation/benchmark-json-owned.py`: exit 0; current raw results above.
3. Broader related headless command (exit 1, 116 tests / 1 failure / 3 errors; `perf-next-impl-related-final.log`):

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_draft_persistence_performance tests.test_qt_drafts tests.test_python_source_editor tests.test_script_source_gutter tests.test_qt_services.SessionTests tests.test_qt_services_regressions.QtServiceDataSafetyTests tests.test_resident_settings_persistence tests.test_plugin_settings_concurrency tests.test_storage_and_bindings.StorageTests tests.test_workflow_recovery.WorkflowRecoveryTests
```

4. Development check (exit 0; imports pass, 92 tests pass, compile pass; `perf-next-impl-dev-check.log` and `dev-check-related-1795888961087884500*.log/json`):

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_draft_persistence_performance tests.test_qt_drafts tests.test_python_source_editor tests.test_qt_services.SessionTests tests.test_qt_services_regressions.QtServiceDataSafetyTests tests.test_resident_settings_persistence tests.test_plugin_settings_concurrency tests.test_project_audit.StorageIntegrityTests tests.test_workflow_recovery.WorkflowRecoveryTests
```

5. `-m compileall -q src/macroflow/services/document_drafts.py src/macroflow/services/session.py src/macroflow/services/source_buffer.py src/macroflow/ui/qt/context.py tests/test_draft_persistence_performance.py`: exit 0.
6. Scoped `git diff --check`: exit 0.

### Broader-suite failures retained, not hidden

- `tests.test_script_source_gutter.ScriptSourceGutterTests.test_canceling_a_source_parameter_dialog_keeps_the_document_clean`: stub lacks `_source_window`.
- `tests.test_script_source_gutter.ScriptSourceGutterTests.test_page_gutter_handler_applies_the_existing_parameter_dialog_to_its_source_call`: stub lacks `_source_window`.
- `tests.test_script_source_gutter.ScriptSourceGutterTests.test_settings_only_save_reconciles_clean_buffer_before_serialization` (`through_context=True`): stub lacks `library`.
- All three were observed in the coordinator's pre-edit baseline (`perf-next-coordinator-baseline.log`). No unrelated fixture was modified.
- `tests.test_storage_and_bindings.StorageTests.test_module_image_directory_round_trip_and_inventory_status`: expected adopted image, got two unused entries. The exact same existing fixture failed identically with the git-baseline and current `module_image_inventory`; their ASTs are identical. The fixture supplies `category=switch` but omits required `module_kind=recognition`. Evidence: `inventory-baseline-evidence.json`, script `inventory_compare.py`, log `perf-next-impl-inventory-baseline.log`. The guarded attribution command adds the implementation folder to `PYTHONPATH` and runs `tests/run_headless.py inventory_compare.InventoryEvidenceTests` (exit 0 while explicitly asserting/reporting both original failures).

## Unperformed / pending

- No whole-repository full suite was run in this implementation stage. Earlier whole-repository failures remain outside this candidate's verification; no project-wide green claim.
- No GUI/QApplication, real input, screenshot, user-document runtime, active game/account, memory benchmark, build, EXE/ZIP, commit or push.
- Coordinator rejected this experiment on the edited-tick performance gate before acceptance review. No implementation is approved or merged.
- Only the four assigned production files were restored, after verifying they still matched the frozen candidate SHA. Their exact pre-edit SHA values are restored; unrelated changes were preserved.
- The feature-specific test was moved out of `tests/` to `.tmp/perf-next-20261129/rejected-draft/tests/test_draft_persistence_performance.py` (SHA-256 `8ac8171278cafa206bcea343997a1202757ad5553990711fa20cd31b313f84c5`). The original complete candidate mirror and raw measurements remain unchanged. Restoration evidence is in `implementation/rejection-restoration.json`.
- No additional benchmark, test suite, build or commit was run after the NO-GO decision; restoration was verified by hashes and Git status only.

Historical-stage note: the four-file clean restoration above describes the end of the rejected draft experiment. A subsequent, separate [history-only ownership optimization](editor-history-performance-2026-11-29.md) changes only `_DocumentHistory` in `session.py`; it does not revive the rejected draft implementation.
