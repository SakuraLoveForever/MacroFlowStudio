# Read-only CLI branch imports implementation plan

> Execute only the assigned implementer or fresh independent-review phase. Do not recursively dispatch. Use test-driven development; the coordinator owns final integration.

**Goal:** Remove measured, unrelated workflow initialization from explicit-plugin configuration and script preview, without changing either command's output or requested execution.

**Architecture:** Use existing function-local imports at the branch that consumes them. Move `PLUGIN_LABELS` inside the all-plugin branch of `_show_plugin_config`; move `workflow_step_label` inside the workflow branch of `execution_preview`. Preserve constants, modules, public signatures, parser registration, action catalogue and every non-import statement. No framework, metadata copy, cache, Rust or new dependency.

**Tech stack:** Windows, Python 3.13, existing CLI/storage/services and standard-library import machinery.

**Spec/design:** This plan's architecture and acceptance sections implement the user's approved measured-hotspot/Python-first strategy. Reuse research: [CPython 3.13 import FAQ](https://docs.python.org/3.13/faq/programming.html#what-are-the-best-practices-for-using-import-in-a-module). Prototype evidence is `.tmp/perf-remaining-20261129/cli-readonly-branches/`; it is not production acceptance.

## Evidence and baseline

Five alternating fresh-process pairs per command, using the full ordinary parser and identical source loaders/original filenames: explicit-plugin config wall median 450.154 to 274.539 ms; JSON script preview 460.419 to 275.422 ms. Both commands improved in every pair. Fourteen complete output/error/fixture contracts and four import traces complete the 38 guarded children, all exit 0 / guard violations 0. Workflow preview and all-plugin configuration still import their real workflow dependencies; their single observations are not performance claims. Every original source/fixture/guard/probe hash matched before/after. Retain all raw observations, not just favorable samples.

Formal baseline: `c197fc6cba8033f56b68438666f63127987a1541` plus the existing dirty checkout. Exact originals, status and 1,133 source/test hashes are in `readonly-cli-implementation/baseline.json` and `before/`. Both production targets were clean at this boundary; unrelated dirty `cli_documents.py`, actions, aim and private scripts must remain untouched.

## Ownership

- Modify only `src/macroflow/cli_settings.py` and `src/macroflow/services/library.py`, the two specified import locations.
- Create `tests/test_readonly_cli_imports.py`, guarding cold branches and genuine first use.
- Create `docs/readonly-cli-branches-performance-2026-11-29.md`; update this plan with observed commands/results.
- Coordinator owns `docs/performance-coverage.md` and full regression/integration. No other maintained test edit without a proven seam failure and explicit scope expansion.

## Acceptance and review focus

1. Fresh explicit-plugin read and script JSON/Python-source preview do not import the workflow/player/vision family just to obtain unused labels. All ordinary subcommands remain registered; requested action catalogue is natural, not prewarmed solely for an assertion.
2. Raw JSON, exact stdout/stderr, status, syntax/shape errors, source validation without execution, order and field types match. Do not execute the deliberately raising Python fixture.
3. All-plugin and workflow previews retain real labels and requested imports; do not optimize them by bypassing services or changing public ownership.
4. Non-import AST and the complete import/alias multiset equal frozen originals. Read-only probes never normalize/drop raw configuration, start workers or mutate stores.
5. Relevant existing tests and new cold/first-use tests run under original headless guards. Attribute old failures to the exact frozen owner, retaining initial failures. New untracked files must also pass a real isolated-index whitespace check, not just unstaged `git diff --check`.
6. Repeat complete production-before/current measurements in an exclusive window, with the same original filenames/fixture/guard on both sides. Include handler/import transfer, errors and all first/unfavorable samples; do not use the temporary prototype as the only final timing evidence.
7. After sources/tests freeze, coordinator runs necessary combined full regression. Latest prior full: 8,827 tests, 64 failures / 151 errors / 278 skips. Preserve identity multiplicities and changed messages; two previously observed lifecycle assertion failures are nondeterministic and do not become claimed fixes when absent.
8. Fresh reviewer independently reads the complete candidate, runs allowed checks and returns PASS/FAIL/BLOCKED within three rounds. Only latest PASS allows a task-only commit. Overall goal stays ACTIVE regardless of stage outcome.

## Steps

- [x] Snapshot exact originals and inspect existing helper consumers/mock seams.
- [x] Write new guarded cold/first-use tests; observe the expected eager-import RED before production edits.
- [x] Move only the two existing imports, then observe GREEN; preserve original comments and line-ending conventions.
- [x] Run relevant original headless modules, import contracts, compilation and actual staged whitespace checks, including new files. Freeze implementation/tests.
- [x] Run bounded exclusive full-CLI production pairs and contracts; record untouched-source/fixture hashes.
- [x] Coordinator compares full regression against the previous raw log and frozen originals where needed.
- [ ] Fresh independent reviewer signs the latest whole candidate; coordinator commits only owned files after preservation audit.

## Implementer execution evidence

- Prototype assessment and all original 38 observations remain unchanged in `cli-readonly-branches/assessment.md`, `results.json` and logs.
- New test first ran against untouched production: `C:/Python313/python.exe -B tests/run_headless.py tests.test_readonly_cli_imports` exited 1, 8 tests / 11 expected subtest failures, all `Unused workflow/player/vision imports`. Raw log: `.tmp/test-logs/readonly-cli-tdd-red.log`.
- Only the two specified imports moved. Same new-test command then exited 0, 8 tests passed; `.tmp/test-logs/readonly-cli-tdd-green.log`. A fixture self-check changed the nominal empty plugin fixture from `{'lobby_popup_cleanup': {}}` to truly `{}`; a distinct rerun passed all 8 in 4.040 seconds, log `readonly-cli-tdd-green-empty-store.log`. No production behavior changed in that correction.
- Existing relevant modules: `tests.test_cli_settings tests.test_cli_documents tests.test_cli_local_imports tests.test_cli_interval tests.test_qt_services tests.test_qt_python_workflow tests.test_library_category_index`. Before: 86 tests / one failure; after plus new module: 94 tests / the identical one failure. Both exit 1. The existing `ActionCatalogueTests.test_every_action_has_unique_menu_placement_and_nonempty_summary` failure has byte-identical identity/traceback/message, saved in `readonly-cli-implementation/unchanged-existing-failure.txt`; it concerns pre-existing dirty action grouping. No old mock/test repair was needed or made.
- `readonly-cli-implementation/ast-proof.json` confirms identical non-import AST, complete import/alias multiset, comment lines and EOL convention. Compilation passed for both production files/new test and the guarded formal harness.
- Formal measurements used frozen originals under `readonly-cli-implementation/before/` versus current actual production paths, not a prototype after-copy. After true-empty-fixture GREEN and re-freeze, coordinator explicitly granted exclusive execution. `C:/Python313/python.exe -u -B .tmp/perf-remaining-20261129/readonly-cli-implementation/run_assessment.py --exclusive-approved` completed session 96001, controller and all 38 children exit 0: 14 exact contracts, 20 timing samples, 4 attribution traces. No timeout/retry/guard violation/discard; exclusive released immediately at terminal exit. Source/test (1,134 files), fixture and harness before/after hashes match.
- Formal wall medians: explicit plugin 474.830 to 278.977 ms (41.25% lower), delay script preview 459.168 to 281.278 ms (38.74% lower), 5/5 faster pairs each. Workflow/all-plugin negative controls still import real workflow/vision/player and retain slower current observations (450.785 to 484.306 ms; 475.250 to 478.003 ms). Neither is a speedup claim. Complete samples/import transfer/errors/output/status are retained in formal `results.json`, `observations.jsonl`, `analysis.json`, `assessment.md`; controller log `.tmp/test-logs/readonly-cli-assessment-20261129-180812.log`.
- Production/new-test freeze is `implementation-freeze.json`: cli_settings `48fc06709ded495eabc89e9aa575fc760a764831c75b0c40a1e89916727a436d`, library `afde09c01e78bd41b764040b7bf11bcd55c94534c4ba2338b0c114873e4c5432`, new test `c1571616a6c66cb951a67ee680f0c699e977c9de22b0e1c4c551831e35ddaf16`. Earlier nominal-empty-fixture manifest is preserved separately as `.v1.json`.
- Full regression, independent acceptance and commit remain coordinator-owned and pending. Maintained explanation: `docs/readonly-cli-branches-performance-2026-11-29.md`.
- Real isolated-index check stages the complete six-file maintained candidate (two owners, new test, new performance document, plan, coordinator-owned coverage) under `GIT_INDEX_FILE=readonly-cli-implementation/candidate.index`. `git read-tree HEAD`, `git add -- ...`, `git diff --cached --check` all exited 0; all three new files are included. Real index remains empty with unchanged raw SHA-256. Final manifest/log: `candidate-check.json`, `.tmp/test-logs/readonly-cli-isolated-index-final-v2.log`. No actual staging/commit/push/build was performed by the implementer.
- The slower workflow negative-control point is +7.44%; stable regression is not established or excluded. Coordinator reserves five alternating fresh pairs each for genuine workflow/all-plugin controls to the fresh reviewer after the running full suite ends. Existing unfavorable points remain immutable history. No assertion of unchanged performance on every path is made.

## Execution limits

Use `C:/Python313/python.exe` and existing `.tmp/dev-deps;.deps;src;root` dependency paths. No dependency installation, GUI/QApplication/Tk/widget creation, capture/OCR, input/hooks, real game/account/network, actual service/plugin/workflow lifecycle, process/window control, registry/proxy or root/account store access. Pure fake-IO tests and owned temporary fixtures are allowed. Probes redirect stores after import while retaining real `BASE_DIR`; no plugin list, which can seed files. Artifacts under `.tmp/perf-remaining-20261129/readonly-cli-implementation/`, logs under `.tmp/test-logs/`. No build/package/push or worker commit. On observation timeout poll the same live handle rather than restarting.

## Coordinator verification handoff

Full runner session 81906 terminated with exit 1: 8,835 tests in 398.399 seconds, 64 failures, 151 errors and 278 skips. The count of 215 is unchanged, but identities are not: 213 retained, two new liveness assertions, and two previous liveness assertions absent without being credited as fixes. Canonical/raw comparisons preserve the original logs and invalid native output bytes. Implementer and reviewer each independently ran natural before/current pairs (both pass) and identical owned 100 ms post-target delay models (both versions reproduce both new sites). Changed-helper call counts were zero and all threads were cleaned up. This proves an existing window, not the original full scheduler or unchanged probability. No out-of-scope lifecycle fix or assertion/timeout change is included.

The fresh reviewer independently ran 94 relevant tests and the exact 86 before tests, reproducing the same old grouping failure. All three import contracts, compilation of 1,134 files and the six-file isolated-index whitespace gate pass. Its exclusive 54-child series retains all contracts and samples. Optimized plugin/script medians are 458.417 to 283.284 ms and 477.032 to 280.699 ms. Genuine workflow/all-key controls each have three faster and two slower pairs, with medians 506.846 to 487.750 ms and 514.660 to 477.943 ms. Adverse initial/control points remain; no control speedup or universal no-regression guarantee is claimed. The prior single 7.44% slowdown is not supported as a systematic material regression by these bounded pairs.

Sources and the new test remain at the implementation freeze. Only coordinator report/plan/coverage metadata changes for the final six-file hash review. The latest formal verdict and final hash record live in `readonly-cli-review1/`; commit only after PASS, leaving the global goal ACTIVE.
