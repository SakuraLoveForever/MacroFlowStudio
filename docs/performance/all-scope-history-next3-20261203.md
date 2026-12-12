# Historical properties: next three subissues (2026-12-03)

Implementation evidence, not an independent acceptance verdict. HEAD at freeze: `55fa933e52458d5b1a4f3272842a01746b03655f`. Fresh independent review remains pending. No product/runner changes or commit.

## Scope and reuse

- Same immutable first20 ledger; add three **subissue** mappings, not three whole-commit completions. Prior eight partially mapped commits become eleven; nine first20 commits remain unmapped. Original 584 candidates are not reclassified wholesale. `0a258bb9` and `0623ac1e` remain separate, untouched tasks.
- Add seven Hypothesis methods in three existing files. Retain all 63 original test methods and all preexisting function ASTs unchanged. One original QtCore-child method is deliberately outside execution scope; selected baseline contains 62 original tests.
- Reuse existing installed [Hypothesis strategies and bounded traces](https://hypothesis.readthedocs.io/en/latest/stateful.html), existing fixtures, and [stdlib patch.object/side_effect](https://docs.python.org/3.13/library/unittest.mock.html). Existing Hypothesis uses [MPL-2.0](https://github.com/HypothesisWorks/hypothesis/blob/master/LICENSE.txt). No dependency installation, library source copy, framework replacement, or custom state-machine layer.
- Existing `tests.test_environment_boundary_properties.EnvironmentBoundaryProperties.test_policy_keeps_explicit_empty_environment_distinct` is referenced, not rerun or recounted. This batch extends case-key/argv/OS-boundary axes. `81735f4e` publication cancellation is distinct from `aa98fc41` pending-operation capture.

## Generated domains and contracts

### `81735f4e`: cancellation before catalog publication

Two methods in `tests/test_collection_client.py`, class `CatalogPublicationProperties`:

- `test_81735f4e_reload_publishes_only_in_live_uncancelled_context`: valid recipe input amounts 1..20 and stock 1..100; stable, stop-before-refresh, stop-at-loader-entry, stop-immediately-before-return, login drift, or connection drift. Every draw creates a new real client, catalog, and stop Event.
- `test_81735f4e_injected_catalog_never_loads_and_stop_beats_ready`: injected catalog identity, stock 1..100, and cancellation immediately after the final synchronous read reply.
- Actual `refresh`, cancellation, context, locking and reconciliation code execute. Fake only in-memory bridge replies and catalog acquisition; discovery/bridge creation are forbidden. Stable reload publishes the exact candidate once and becomes ready. Cancelled reload leaves no catalog and remains not ready; context drift rejects publication. Injected catalog stays identical without loading, including cancellation. No exchange/activation writes.
- Actual parent `aa98fc41` method uses the same declared fake `load(*, pid, stopped=None)`. Stable context plus `stop_return` yields `(error=None, ready=True, candidate_published=True)` instead of `(InterruptedError, False, False)`. This is a publication defect, not a loader signature error.
- Uncovered portions: catalog indexing/performance, decoder/cache/process lifecycle, real resource acquisition and current Rust decoder binding. No speed or whole-mixed-commit claim.

### `bf924b36`: platform policy and fake native boundaries

Three policy methods and one OS-boundary method in `tests/test_headless_gui_subprocess.py`:

- `test_bf924b36_key_case_and_explicit_precedence_preserve_mappings`: independently vary each letter's case in the exact environment key, platform `offscreen/minimal/windows`, explicit versus inherited mapping, and near-name suffixes. Neither dictionary changes.
- `test_bf924b36_platform_argv_common_api`: argv list or shell string; split/equal platform option, missing value, empty value, or unrelated `--platform`. Uses the common **one-argument** API with an isolated empty fake environment.
- `test_bf924b36_python_ast_distinguishes_calls_from_text`: four constructor names, real/aliased calls versus comments/string literals; snippets are parsed, never executed.
- `test_bf924b36_generated_os_boundary_never_launches_gui_or_game`: four Popen/CreateProcess keyword/positional environment locations; inherited platform present/absent; GUI environment, split/equal platform argv, benign near-name mapping, or game request. Real runner `main` executes against existing `run_guarded` fake native backends, with process discovery forbidden. GUI reaches zero fake native calls; benign reaches exactly its selected backend; game remains failure, never successful skip.
- Actual parent `bcbcc636`, one-argument call with benign Python command plus `-platform offscreen`, returns False instead of True. No newer environment argument is passed to the older signature.
- Limits: no arbitrary imported-function detection or general sandbox claim. `PureQtCoreChildTests` remains byte/AST-preserved but unexecuted: it creates a real QCoreApplication child. Therefore **no full `test_headless_gui_subprocess` module green claim**.

### `a1c7f950`: visual-only circle state and finish

`tests.test_engage_circle_toggle.EngageCircleToggleTests.test_a1c7f950_visual_trace_preserves_navigation_and_same_signature_plan`:

- Generate chart present/absent, editor open/closed, terminal None/A/B, test start None/A/B, and 1..12 toggle/radius/repeat-refresh/finish operations. Radius text includes bounded finite values and invalid text. Always finish at the end.
- Reuse real unbound `_refresh_target`, `finish`, value/draft methods, `_refresh_plan_preview`, `_plan_resolved`, and map preview methods. Fake offline graph/network acquisition as in the existing fixture; QSignalBlocker is a nullcontext. Thread construction/start only records the scheduling name and never runs its closure. Navigation acquisition and graph IO are forbidden. No Qt object/application construction or rendering.
- Independent model: enabled exactly when open with chart; disabled clears checked; explicit terminal wins; otherwise a checked circle follows the test start without inventing a point. Invalid radius gives None. Finish clears enabled/checked/center. Value target/node_target, drafts, nodes/edges/dirty state remain unchanged; only the engagement-distance value may change. Same-signature resolved plans never restart on visual-only steps.
- Actual parent `ca5f9bc5` `_refresh_target` disables a chart-present open editor without terminal. Its actual `finish` leaves an enabled/checked circle stale. Both methods replay against compatible pure fixtures, with no missing-helper/Qt-constructor failure accepted.
- Limits: actual Qt signal delivery, rendering, layout and native route calculation are not verified.

## Exact commands and observed outcomes

Environment:

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
```

- Recovered baseline, not redundantly rerun: selected collection/engage modules plus two headless classes, **62 tests OK**, `.tmp/test-logs/all-scope-history-next3-baseline.log`.
- Initial focused command: `C:/Python313/python.exe tests/run_headless.py tests.test_collection_client.CatalogPublicationProperties tests.test_headless_gui_subprocess.GuiSubprocessPolicyTests tests.test_headless_gui_subprocess.GuiSubprocessOSBoundaryTests tests.test_engage_circle_toggle.EngageCircleToggleTests`: **29 OK/0 skips**, `all-scope-history-next3-green1.log`. This preceded the extra explicit witnesses and discovery forbid.
- Final command: `C:/Python313/python.exe tools/dev_check.py related tests.test_collection_client tests.test_headless_gui_subprocess.GuiSubprocessPolicyTests tests.test_headless_gui_subprocess.GuiSubprocessOSBoundaryTests tests.test_engage_circle_toggle`: **98 OK/0 skips; imports/tests/compile exits 0/0/0**. Final report `.tmp/test-logs/dev-check-related-1796306834724435800.json`; wrapper log `all-scope-history-next3-related-final.log`. Prior related run also passed 98 tests, report `1796306678799138100`.
- Each final replay selector runs separately as `C:/Python313/python.exe tests/run_headless.py history_probe.CLASS.METHOD`, after prepending `$PWD/.tmp/all-scope/history-next3` to PYTHONPATH. Exact selectors, commands and source/log SHA-256 are in the paired JSON. `C:/Python313/python.exe .tmp/all-scope/history-next3/run_probes_final.py` orchestrated these isolated commands.
- Four actual-parent method replays: **4 semantic assertion failures, each exit 1**. Ten current-source mutants: **10 semantic assertion failures, each exit 1**. Three extra minimum cases: **3 assertion failures, each exit 1**. No TypeError, AttributeError, NameError, absent helper or real Qt skip counted as historical sensitivity.
- Original functions/63 tests AST retention, 3 owned-file py_compile, owner/ledger/test/log hashes, raw dirty-file preservation and owned-path `git diff --check`: recorded in `.tmp/test-logs/all-scope-history-next3-static-final.log` and `.tmp/all-scope/history-next3/freeze.json`.

## Mutation witnesses

| Isolated change | Observed violated contract |
| --- | --- |
| `NoStop` | stopped candidate becomes ready/published |
| `NoContext` | login-drift candidate becomes ready/published |
| `NoCase` | mixed/lowercase exact platform key missed |
| `NoArgv` | split platform argv missed |
| `NoShell` | shell-string platform option missed |
| `NoPopenEnv` | GUI request reaches fake Popen |
| `NoCreateEnv` | explicit benign mapping wrongly inherits GUI selection; separate minimum also proves GUI reaches fake CreateProcess |
| `NoGamePriority` | game request becomes successful GUI skip instead of runner failure |
| `OldTargetGate` | circle state depends on terminal instead of open/chart state |
| `NoFinishRefresh` | finish leaves enabled/checked preview stale |

Initial replay logs are retained separately from `*-final.log`. Early `NoCreateEnv` caught incorrect benign skipping; the extra final minimum establishes the positive fake-native bypass as well. Native-call recordings are fake transcripts, not real child launches. Game-priority skip is the mutated semantic failure, not an accepted historical replay result.

One evidence-script check initially failed by comparing raw CRLF worktree bytes with LF Git blobs. The checker now verifies normalized Git text and separately verifies exact raw owner hashes against the read-only plan. No owner code or acceptance contract changed to address that diagnostic mismatch.

## Preservation and excluded checks

- Initial dirty inventory: 38 files. Original 37 remain exact SHA-256 matches; only the coordinator-owned `tests/test_ssjj_aim.py` differs. This batch did not edit that file or other concurrent work.
- Product owners and runner stay unchanged; raw hashes match plan. Original ledger and prior historical batches stay unchanged. Five deliverable files are frozen in the scratch manifest for fresh review.
- Not run: full suite; real Qt/GUI/QCore child, process discovery, game, native/network/input integration, real resource-decoder child, install/build/package, or commit. Existing source/run.bat delivery path is unchanged. No application-performance or formal-proof claim.
