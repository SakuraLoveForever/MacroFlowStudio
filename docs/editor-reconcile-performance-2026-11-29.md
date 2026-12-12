# Editor action reconciliation performance

## Candidate scope

Base: `bf438396` plus preserved unrelated dirty checkout. Production change is restricted to `src/macroflow/services/source_actions.py`, exact approved candidate SHA-256 `39312508a3a2cfc18bf13e34bf9f742d19e897dbe781af870eed7b62908ae3e9`.

The complete existing parser returns its tree, model and detached spans to a private operation-local mutation core. Reconciliation reuses that known current result instead of immediately reparsing identical text/metadata. Every new rewritten text/metadata retains full validation, executable AST compile and strict span/action zip. Public signatures and return types, label/import aliases, IDs, Unicode offsets, metadata and ownership remain intact. Public logic replacement still performs its original AST parse then returns without adding final validation. The terminal reconciliation fresh parse and final Session parse both remain. Session, buffer and UI files are unchanged.

Reuse is limited to Python standard-library AST and the existing complete parser; no Rust, cache, framework, dependency, persistent result or new public API. Official reference: https://docs.python.org/3.13/library/ast.html . This does not replace validation with `load_action_plan` alone or AST-unparse authored source.


## Final performance basis and acceptance boundary

**Use the independent symmetric-loader/paired-seed experiment below as the final performance basis:** synthetic native changed100 complete pure callback **20.3879→13.2694 ms**, five of five pairs faster, **34.9153% lower (about 34.92%)**, saving 6.47985–8.31475 ms per matching pair. This is not real UI latency or a user's observed open document. Complete validations 7→4, AST parses 12→7 and three retained snapshots independently confirm the work reduction.

Earlier implementer 20.24335→12.40005 ms (38.745%) results are retained as historical measurements, **not standalone implementation-only attribution**. Before forced compile/exec, whereas current used the normal loader with cached-bytecode loading permitted; the arms also lacked matched child hash seeds. An independent same-source placebo reproduced millisecond arm differences without a code difference. Final fair evidence uses the same SourceFileLoader and source-byte compilation on both sides, with each pair sharing seed 0/1/17/42/20261129. It does not establish zero overhead or universal speedup; adverse controls remain explicit.

Review1's actual report records **PASS for the frozen five-file source-optimization scope only**, not whole-suite green, all 87 Qt files, total-objective completion or real interaction latency. This subsequent two-document refresh is separately signed off by the coordinator's final review2 gate; no review2 PASS is asserted here.

## TDD and related regression observed so far

`tests/test_source_action_reconcile_performance.py` has 13 tests. The real full `ScriptSession.source_actions()` one-action-edit path loads a complete action plan seven times before, exceeding the explicit four-load acceptance budget. Initial fixture mistakes about canonical jump key and comment retention were corrected against unchanged production behavior, with the original failed log retained. The final before run fails only `7 != 4`; current passes all 13. Additional root-requested assertions pin the single AST parse in public logic replacement and complete unchanged second-action value in scoped-route replacement.

Tests cover inline/legacy metadata, one/multiple edits, unsynchronized source deltas, import addition/insertion/deletion/reorder, hidden-only metadata changes, labels/aliases/Unicode spans, detached old/new spans and model/history/buffer/save identity, latest references on independent calls, AST compile errors, strict zip, unsupported call/type/stale-source errors and terminal validation.

The same ten related modules run on exact before/current source: **133 tests, 1 failure and 3 errors on both**, with identical failure identities, multiplicities and full trace/assert body. The three gutter fixture errors are missing `_source_window` or `library` in SimpleNamespace, also present in the previous full baseline; the PythonScript room creation assertion expects empty password but observes `132`. No existing test or assertion was weakened or skipped.

`tools/dev_check.py related` with all ten modules plus new tests: **171 tests, 1 failure and 3 errors**; imports stage exit0. Because the driver stops at test failure, its compile stage did not run. The same compile command plus the new test was then actually run separately and exited0. This is not a green related suite.

Commands from repository root, interpreter `C:/Python313/python.exe -B`, existing `.tmp/dev-deps;.deps;src;ROOT` PYTHONPATH and UTF-8:

```powershell
# Before run occurred while production was unchanged; later before checks use owned/run_before.py.
& C:/Python313/python.exe -B tests/run_headless.py tests.test_source_action_reconcile_performance
& C:/Python313/python.exe -B tests/run_headless.py tests.test_script_source_gutter tests.test_python_source_editor tests.test_script_document_save tests.test_script_authoring tests.test_native_text_scripts tests.test_named_script_references tests.test_script_module_insertion tests.test_script_properties tests.test_history_snapshot_performance tests.test_python_scripts
& C:/Python313/python.exe -B tools/dev_check.py related tests.test_script_source_gutter tests.test_python_source_editor tests.test_script_document_save tests.test_script_authoring tests.test_native_text_scripts tests.test_named_script_references tests.test_script_module_insertion tests.test_script_properties tests.test_history_snapshot_performance tests.test_python_scripts tests.test_source_action_reconcile_performance --timeout 180
& C:/Python313/python.exe -B -m compileall -q src tools/dev_check.py tests/test_dev_validation.py tests/test_workflow_stateful.py tests/test_source_action_reconcile_performance.py
```

Evidence: `.tmp/perf-remaining-20261129/editor-reconcile-implementation/related-failure-comparison.json`; prefixed red/green/before/current/dev-related/compile logs in `.tmp/test-logs/`; original dev-check batch `1795951199417738800` logs/JSON.

## Full-callback measurement status

The approved temporary spike is mechanism evidence only, not formal production acceptance. Its synthetic native changed100 pure callback median was 19.88025 to 11.94310ms across five alternating pairs, all faster; current `摸金战场.py` control was slower in all five pairs, including one 0.1463ms adverse delta. None are actual UI interaction latency. Ordinary repository examples cost about 0.550–1.349ms in the initial baseline and are not promoted to large hotspots.

Formal harness is prepared under `.tmp/perf-remaining-20261129/editor-reconcile-implementation/`: before injects frozen old source at the same real module origin/file, while current uses the actual original production loader, never a candidate copy. Guarded complete callbacks, 49 fixtures, 32 cases, 93 semantic entries, 64 seeded edits, strict typed comparison and reversible source-string table are retained. Root review/exclusive approval is required before contracts and then timing. Formal contracts and five timing pairs have now completed successfully; the next section gives the actual production-loader results.


## Historical production-loader callback record — loading-asymmetric

**Attribution limitation:** this historical before/current loading was asymmetric, so its timing percentage is not the final independent performance estimate. See the matched-loader experiment below. All original data and adverse samples remain.

Root-reviewed frozen harness: `probe.py` SHA-256 `a25b1b9df03f2093c1d011dd81433bbee4a7854f436c9e332a00b148c5ea21a3`, controller `39e3cd35bafba0ad4256713e002c9a2eff0670e0af223be07bbc8aae3c00c11b`; maintained test freeze during that A/B `a7e4d9c90729c81d4b905621236bb50375e24ee626afdd5f1117cacf35103ce7`.

```powershell
& C:/Python313/python.exe -B .tmp/perf-remaining-20261129/editor-reconcile-implementation/controller.py --exclusive --stage contracts --run-prefix formal1
& C:/Python313/python.exe -B .tmp/perf-remaining-20261129/editor-reconcile-implementation/controller.py --exclusive --stage timing --run-prefix formal1 --loops 2 --batches 3
```

Both controllers and all twelve fresh children exit0, using the unchanged headless runner before test execution. Contract arm tests take 5.456/5.201s; **32 callback cases, 93 semantic entries, all 64 bounded edits** agree under strict typed equality. Ten known AST-repr-address differences are normalized only in allowed error/status fields; raw original/normalized values and locations remain. No source text/span/value normalization. All timing-pair callback states agree with **zero** normalizations. The deterministic source table compares 94 complete strings and 57,052 ordered source-field references, not hash-only surrogates; the representation is reversible without recreating six-gigabyte repeated JSON.

Five alternating fresh-child pairs preserve same-case arms: before/current, current/before, before/current, current/before, before/current. Each case uses one untimed warm call then three batches of two **complete** callback calls. Counters are outside plain timing, with fresh endpoints for timing. Profiles run only after the last pair's plain timing. All raw wall/CPU batches and adverse samples are retained.

The endpoint includes actual unbound editor syntax/highlighter logic with inert outputs, real tokenizer/cutoff/text executable compile, the entire real bound Session getter, snapshots, reconciliation, full AST compile/extraction and action copying. Excluded: imports/fixture creation, real Qt rehighlight/render/gutter/view/cursor/toPlainText, timer waiting/scheduling, disk saves and execution. This is **pure callback data cost**, not actual interaction latency. Bare-reference discovery uses twelve real owned source reads plus the real lazy resolver, not the complete user library.

Medians below are medians of five per-child batch medians, not per-edit tails. F/S report every paired current direction, faster/slower respectively.

| Case | Before ms | Current ms | Five paired directions |
|---|---:|---:|---|
| repo_mojin_actions | 0.535500 | 0.514300 | F/S/S/S/F |
| repo_ssjj_follow_route | 0.636300 | 0.605050 | F/S/F/F/F |
| repo_摸金战场 | 1.364400 | 1.345350 | F/F/F/S/F |
| logic_n1000_multiline | 28.339800 | 28.418950 | F/S/S/S/F |
| plan_n1000 | 38.913700 | 39.551900 | F/S/F/S/S |
| logic_n5000_multiline | 169.087550 | 172.784050 | S/S/S/S/F |
| logic_n5000_same-line | 217.607550 | 218.651450 | S/S/S/F/S |
| plan_n5000 | 233.596750 | 234.963900 | F/S/S/S/F |
| logic_unicode_multiline | 0.607000 | 0.655400 | S/S/S/F/F |
| plan_unicode_multiline | 0.361900 | 0.383200 | S/S/S/F/F |
| plan_bare_reference | 7.076950 | 6.892600 | S/S/F/F/S |
| native-unchanged | 3.851650 | 3.825050 | F/S/S/S/F |
| native-changed | 20.243350 | 12.400050 | F/F/F/F/F |

Historically observed synthetic native changed100 pair differences were 6.83955–9.03305ms (20.24335 to 12.40005ms arm medians; 38.745% lower). Loader/process asymmetry prevents attributing that percentage alone to this implementation; the final fair estimate is 34.9153% below. It is not ordinary logic typing or a user's observed open document. Native unchanged is separately measured, not the before arm for changed mode.

Controls do **not** support an across-the-board improvement claim. In this formal run, logic5000 multiline is slower in four pairs (169.08755 to 172.78405ms medians); plan1000/5000 medians are also slightly slower. The same-line logic case retains a 29.2242ms pair favoring current as well as four slower-current pairs; none are trimmed. Unicode plan retains a 0.2664ms slower-current pair. Current `摸金战场.py` is 1.3644 to 1.34535ms with four faster/one slower pair, including a 0.06805ms slower-current pair. This does not erase the preceding spike's five slower pairs or its 0.1463ms adverse sample. Other real sources remain around 0.5–1.4ms, not established large hotspots.

Native changed100 counts: **7 to 4 complete validated parses, 12 to 7 AST parses/AST-only compiles, 7 to 4 executable AST compiles**. Public wrapper entries fall 7 to 2, but private complete-parser entries are counted explicitly, not hidden. All three snapshots, one reconciliation, one Session getter/token helper/text compile remain. The twelve controls retain their same parse/snapshot/discovery counts.

All twelve formal children report zero private-store/external-action/fixture-exec attempts, only the three exact preexisting storage-directory mkdir no-ops. Real module origin/file and storage BASE_DIR are equal in both arms. Full hashes of 21 direct sources/tests, all 1,135 src/tests Python files, 215 original baseline/spike artifacts and 49 copied fixtures stay unchanged before/after. No source fixture is executed, and no GUI, capture, input, thread/QThread, service, game/account/process lifecycle or network/registry operation is started. Exclusive slots were released after terminal children.

Evidence: `formal1-contract-parity.json`, `formal1-case-pairs.csv`, `formal1-paired-summary.json`, full `formal1-paired-raw.json`, per-stage execution ledgers, per-child results/profiles, normalization location lists and `formal1-all-guards-preservation.json` under the implementation temporary directory. Original spike artifacts remain read-only.


## Final independent fair comparison and scoped review

Read-only evidence: `.tmp/perf-remaining-20261129/editor-reconcile-review1/REPORT.md`, `fair/fair1-paired-summary.json`, `fair/audit-preservation.json`, full raw pair records, loader proofs and normalization lists. Review1 independently reproduced current 13/13 GREEN and old 13 with only expected 7!=4 RED, the same 133-test four-old-failure parity, seven additional boundary cases on both versions, three import contracts and in-memory compilation of 1136 files. It independently checked the final full log rather than running another full. Its PASS applies only to its frozen five-file source optimization; the final review2 gate below covers this documentation refresh.

### Why the earlier numbers are not the final attribution

The original implementation and initial independent reproduction used compile/exec of old text versus the normal current production loader, with independent process seeds. Preserving origin/file/BASE_DIR did not make those loading conditions symmetric. The independent initial reproduction retained 19.9671→12.19935 ms for changed100, but also five slower multiline5000 pairs and four slower same-line/plan5000 pairs; those are not erased.

The reviewer then ran a bounded **same-code placebo**, both arms byte-identical current 39312508..., fixed seed 0, keeping the loader asymmetry. Median controls still differed: multiline 5000: 158.6458→147.25835 ms, same-line 5000: 222.99325→219.8082 ms, plan 5000: 227.94875→231.0232 ms. This shows loading/process conditions can produce millisecond arm differences without an implementation change. It neither identifies a particular intern/GC cause nor cancels earlier negative samples; no placebo number is subtracted from a different endpoint to manufacture a corrected gain. Original/placebo raw measurements and failures remain in review1's report/artifacts.

### Matched experiment, all thirteen cases

The independent command was:

```powershell
& C:/Python313/python.exe -B .tmp/perf-remaining-20261129/editor-reconcile-review1/fair/controller.py --exclusive --stage all --run-prefix fair1 --loops 2 --batches 3
```

Both arms use the **same original SourceFileLoader.exec_module**. Its identical temporary get_data wrapper blocks the exact source module pyc path and supplies frozen old bytes only on the before side; current reads genuine production bytes. Other reads delegate normally. Both thus compile source bytes, keep actual origin/file/BASE_DIR and write no pyc. Each child records real body SHA, loader, blocked bytecode path and seed. The five pairs share seeds **0, 1, 17, 42, 20261129**, one seed per alternating fresh-child pair. No profiles contaminate these timings. Each case still has one warm call then 3 batches × 2 complete callbacks; medians are medians of five child batch medians, not individual-edit tails or confidence guarantees.

| Case | Before ms | Current ms | Five paired current directions | Largest slower-current pair ms |
|---|---:|---:|---|---:|
| repo_mojin_actions | 0.588550 | 0.560500 | S/F/F/F/F | 0.001900 |
| repo_ssjj_follow_route | 0.670800 | 0.641650 | F/S/F/F/F | 0.081950 |
| repo_摸金战场 | 1.392350 | 1.302300 | F/F/F/F/F | 0.000000 |
| logic_n1000_multiline | 28.830400 | 27.967550 | F/S/F/F/F | 2.668900 |
| plan_n1000 | 41.484400 | 38.957750 | F/S/F/F/F | 0.767500 |
| logic_n5000_multiline | 172.324800 | 173.677500 | S/S/S/F/F | 7.652800 |
| logic_n5000_same-line | 220.207050 | 223.952350 | F/S/S/F/F | 12.590750 |
| plan_n5000 | 234.486850 | 235.392250 | F/S/S/S/S | 14.443500 |
| logic_unicode_multiline | 0.618250 | 0.653600 | F/S/S/F/S | 0.094250 |
| plan_unicode_multiline | 0.367550 | 0.349850 | F/F/S/F/F | 0.068300 |
| plan_bare_reference | 7.216950 | 7.705050 | S/F/S/S/S | 0.788650 |
| native-unchanged | 3.909650 | 4.082350 | S/F/S/S/F | 0.608000 |
| native-changed | 20.387900 | 13.269400 | F/F/F/F/F | 0.000000 |

F/S means current faster/slower within that matching pair. Changed100 saves 6.47985–8.31475 ms in all five pairs; 20.3879→13.2694ms is 34.9153% lower. It remains a **synthetic native-model rewrite**, not ordinary typing, gameplay/FPS or observed UI latency. Three current repository examples show 4/5, 4/5, 5/5 faster directions at roughly 0.56–1.39 ms; these are not proof of UI improvement or major real-document hotspots.

**Controls are judged separately, not offset against the target gain.** Multiline 5000: 172.3248→173.6775 ms is +0.7850%, three slower/two faster pairs; same-line 5000: 220.20705→223.95235 ms is +1.7008%, two slower/three faster; plan 5000: 234.48685→235.39225 ms is +0.3861%, four slower/one faster. Plan5000 retains the worst +14.4435 ms pair, same-line +12.59075 ms. Bare references: 7.21695→7.70505 ms, four slower/one faster (+0.48810 ms arm medians, worst +0.78865 ms); native unchanged: 3.90965→4.08235 ms, three slower/two faster (+0.17270 ms, worst +0.60800 ms). These observations forbid a zero-overhead/across-the-board acceleration claim. Review1 judges that the fair controls do not establish a stable material regression; it does not give a statistical guarantee or actual UI tail bound. All earlier adverse observations, including the spike's five slower 摸金 pairs and +0.1463 ms, stay retained.

The fair contracts pass 32 callback cases / 93 semantic entries / all 64 seeded edits, exact typed/source-table parity. Complete validated parses 7→4, AST parse/AST-only compile 12→7, executable AST compile 7→4; snapshots remain 3, and real Session getter/reconcile/tokenizer/text compile remain. Public wrapper counts 7→2 do not hide private parsing.

All 12 fair children have completion markers / exit 0, zero private-store/external-action/fixture-exec attempts, only the exact three preexisting directory mkdir no-ops. Audits preserve 24 direct source/doc/test hashes, all 1135 src/tests Python files, 215 prior artifacts and 49 fixtures. Source/test hashes remain 39312508.../07a6cf42...; the reviewer changed no production or maintained tests/docs. Pure callback exclusions and all actual-UI/live-library/game limitations above still apply.

## Retained full-suite evidence and final acceptance boundary

The first coordinator-authorized full run is terminal (before the final new-test store-fixture correction described below):

```powershell
& C:/Python313/python.exe -B tools/dev_check.py full --timeout 900
# Driver stopped at failed tests; this missing stage was actually executed separately:
& C:/Python313/python.exe -B -m compileall -q src tools/dev_check.py tests/test_dev_validation.py tests/test_workflow_stateful.py tests/test_source_action_reconcile_performance.py
```

Full controller exit **1**; imports stage exit0 (three contracts kept, zero broken), tests stage exit1 after 342.652s. Original runner reports **8848 tests in 338.866s, 62 failures, 151 errors, 278 skips**. No timeout/restart. The thirteen added maintained tests are individually `ok` in that full log. Driver did not run compile after test failure; the separate post-full compile above actually exits0. Whole suite is **not green**.

Against exact prior 8835/64fail/151err/278skip log, identity **and occurrence counts** show **zero added failure/error identities or occurrences**, **213 shared identities/213 occurrences**, and two prior single FAIL occurrences not seen this time:

- `tests.test_homeland_crafting.HomelandCraftingTests.test_application_owned_listener_resumes_saved_recipe_and_closes_cleanly`.
- `tests.test_adventure_workflow_timeout.AdventureWorkflowTimeoutTests.test_guard_restart_with_pending_owner_replays_setup_without_host_handoff`.

Their nonappearance is not a fix or proof of equal lifecycle scheduling; original traces and previous lifecycle context remain. Exactly five common trace bodies differ textually: script API missing-documentation set order; two workspace-launch Mock IDs; plugin single-wait Mock/function addresses; compiler autocrlf owned temporary directory. The compiler error remains the same full-context `git init` exit128; no claim is made about isolated compiler behavior or unproven cause. The script API set still contains the same three missing names. Assertion results and other diagnostic content remain unchanged after only those explicit identity-specific formatting substitutions. All raw logs, exact identities/counts, raw traces and canonical originals/results are retained in `full-comparison.json`, `full-trace-differences.diff`, `full-comparison-canonical-text.json`. The first inline diagnostic regex stopped at `<locals>` and failed its own comparison assertion; it was corrected to the two exact function names, without changing logs/tests or acceptance criteria.

Current full log: `.tmp/test-logs/dev-check-full-1795951716828441800-tests.log`; imports/JSON share that stamp. Prior exact log: `.tmp/test-logs/dev-check-full-1795946954566859500-tests.log`. Post-full compile log: `.tmp/test-logs/editor-reconcile-implementation-postfull-compile.log`. That baseline is not green: 64 failures, 151 errors, 278 skips. Historical lifecycle and compiler-isolation failures must not be used to classify a newly appearing failure without exact evidence.

### Final new-test store-fixture correction

Root then identified an unnecessary real settings read in the new reference-library test: `ScriptReferences._by_name` calls `storage.load_app_settings` before the mocked discovery. The unit now mocks that exact real owner to `{}` inside the same reference test context. No production, existing test, assertion or callback probe changes. Exact minimal diff and the prior complete test are retained in `newtest-store-fixture.diff` and `newtest.pre-store-fixture.py`. Final maintained test SHA-256 is **`07a6cf427dca0ba5d55d963b27d1090205cf86907c381c315aef24572a90a689`**; production stays `39312508...`.

Final thirteen-test frozen-before run again fails only `7 != 4`; current thirteen pass. Final related171 again has the same one failure/three errors and exact original trace/assert bodies, imports0; batch `1795952351405297400`. Original A/B manifests/results are intentionally **not rewritten or rerun**: their source is identical to final production, but their maintained-test input inventory records the preceding test-setup version. Probe fixtures/guards/code and measured source have not changed. These A/B audit results apply to the guarded callback probe, not a claim that every maintained full test isolated real stores.

Root authorized a second final full solely for this test fixture correction, preserving the first full and all earlier evidence. It is terminal: **8848 tests in 331.548s, 62 failures, 151 errors, 278 skips**, controller/tests exit1, imports0; tests stage334.300s. No timeout/restart. All thirteen new tests are individually `ok`. Driver again stopped at tests, so a separate final post-full compile was actually run and exits0. Full suite remains non-green.

Final full log: `.tmp/test-logs/dev-check-full-1795952375731493300-tests.log`; corresponding imports/JSON retain that stamp. Final compile log: `.tmp/test-logs/editor-reconcile-implementation-final-postfull-compile.log`. `final-full-comparison.json` compares the exact 8835-item baseline by identity and occurrence: **0 added, 213 identities/213 occurrences retained, the same two prior lifecycle FAIL occurrences absent**. No fixes are claimed. Exactly the same five named raw diagnostic categories differ (set order, two workspace Mock IDs, plugin Mock/function addresses, compiler owned tmp pathname); `final-full-comparison-canonical-text.json` retains originals and identity-specific substitutions, yielding zero remaining body differences. Compiler still fails the same full-context git-init exit128; isolated behavior/cause is not inferred. Both full logs and both comparisons remain intact.

Final production/source and latest test are frozen; ownership manifests list the exact five maintained files and preserved 1,133 other preexisting Python sources/tests. 本报告记录实现交接；本阶段最终签收以 `.tmp/perf-remaining-20261129/editor-reconcile-review2/REPORT.md` 为准，总目标仍ACTIVE。 Actual Qt rendering/rehighlight/gutter/view/cursor/toPlainText work, debounce scheduling, a real open document, complete real-library discovery and live game/service behavior remain outside the pure callback endpoint. Whole-project and all-87-Qt-files performance acceptance remain ACTIVE.

Daily source launch remains `run.bat`; no EXE/ZIP was built. Implementer does not stage/commit/push or alter existing dependencies.
