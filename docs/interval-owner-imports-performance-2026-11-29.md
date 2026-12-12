# Interval metadata owner: function-local imports

## Scope and implementation

This stage changes only `src/macroflow/services/interval_plugins.py` in production.
Image matching, OCR helpers and screen-scaling helpers are imported at their actual
branches inside `module_condition_matches`. `SETTINGS_KEY`, interval math,
`Decimal`/`InvalidOperation`, `IntervalConditionPlugin`, annotations, service APIs,
validation order, scaling and matching bodies remain at their existing owners.
No metadata copy, dependency, cache, lazy-export framework or compatibility alias
was added. The five-source CLI optimization already committed before this stage
is not part of this change.

Reuse follows the coordinator's completed official CPython 3.13 import-FAQ
research: ordinary function-local imports use Python's existing import machinery.
See [the CPython programming FAQ](https://docs.python.org/3.13/faq/programming.html#what-are-the-best-practices-for-using-import-in-a-module).
No external implementation or license-bearing code was incorporated.

The real baseline is `e79635056bf7c250bf9880642985cbb9d001af07` plus the actual
preserved dirty working tree, not a clean-HEAD assumption. Original bytes are in
`.tmp/perf-remaining-20261129/next-batch/before/`; the coordinator's original
1,131 Python-file hashes are in `next-batch/baseline.json`.

Owner SHA-256:

- Before: `a414684e7b66bed021824889c23a736ed9ef61db04adeaa1a0c49d503eef6331`.
- Candidate: `d206d825a480ab9674961bb0ae3d41e0a7b3f48ec2805e4afc29183d015c2bc4`.

`interval-owner-implementation/check_ast.py` verifies identical complete
`ImportFrom` owner/name/alias multisets and identical ASTs after removing imports
from exactly the three relocated helper owners. This preserves every remaining
statement, annotation, validation and function body. `ast-proof.json` records the
result. Original `__file__`, resource paths and the storage base directory remain
unchanged.

## Consumer audit and maintained tests

Before production edits, hidden/ignored Python scans covered `src`, `tests`,
`tools`, `scripts` and `plugins`, including dynamic patch targets and
`patch.object`. Only three mocks consumed removed helper aliases: the two
`find_template` patches in `test_interval_condition_scaling.py` and one in
`test_module_reference_audit.py`. They now patch the real
`macroflow.core.image_match.find_template` owner. No assertion or skip changed;
no eager alias or `create=True` was introduced. Full scans remain in
`interval-owner-implementation/{consumer-scan,helper-alias-scan,owner-all-references}.txt`.

New `tests/test_interval_metadata_imports.py` runs fresh children without the
headless runner's preloaded imports. Each CLI child executes the full ordinary
`cli.main(['interval', 'list'])` with all registration, no owner prewarming, a
single real read of an owned synthetic settings file and no service construction.
It checks exact empty/raw JSON stdout, invalid-array stderr and command code,
including unknown nested metadata preservation. All four heavy families
(`cv2`, NumPy, MSS, player) must remain absent. There is no timing threshold.

Separate fresh image/OCR children verify math, invalid Decimal handling,
exception identity, resolved service type hints, candidates, recognition mapping,
three invalid-condition errors, real region/template scaling and first/warm
positive/negative matching. Dependencies execute naturally before their IO seams
are replaced. No fake image/OCR/player module or real OCR engine/capture is used.
Guards reject real settings stores, writes, network, processes, threads, GUI and
native input; constructors of the interval service/state machine are blocked.

### Observed RED and GREEN

- Before implementation, new tests ran as two tests with five subcases. All five
  failed at the intended heavy-import assertion, after output/error contracts
  succeeded. Log: `.tmp/test-logs/interval-owner-red.log`, exit 1.
- After implementation and real-owner seam updates: both new tests, both scaling
  tests and the interval module-binding audit passed: five tests, 1.521 seconds,
  exit 0. Log: `.tmp/test-logs/interval-owner-green.log`.

## Background verification

All commands used `C:/Python313/python.exe`, UTF-8 IO, disabled bytecode writing
for test/probe children, `MACROFLOW_DISABLE_FEISHU=1`, and:

```powershell
$env:PYTHONPATH = "$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:MACROFLOW_DISABLE_FEISHU = '1'
$env:HYPOTHESIS_STORAGE_DIRECTORY = "$PWD/.tmp/hypothesis"
```

Exact baseline command:

```powershell
& C:/Python313/python.exe -B tests/run_headless.py tests.test_interval_plugin tests.test_interval_retry tests.test_interval_pause tests.test_interval_condition_scaling tests.test_cli_interval tests.test_cli_local_imports tests.test_module_reference_audit tests.test_module_recognition_test tests.test_interval_plugin_draft tests.test_recognition tests.test_recognition_settings tests.test_recognition_replay tests.test_recognition_category tests.test_plugin_conditions tests.test_workflow_stateful
```

Observed: 208 tests in 14.180 seconds, one failure, one error, eight skipped,
exit 1. Log: `.tmp/test-logs/interval-owner-baseline.log`.

Exact RED and GREEN commands:

```powershell
& C:/Python313/python.exe -B tests/run_headless.py tests.test_interval_metadata_imports
& C:/Python313/python.exe -B tests/run_headless.py tests.test_interval_metadata_imports tests.test_interval_condition_scaling tests.test_module_reference_audit.ModuleReferenceAuditTests.test_interval_plugin_resolves_bound_recognition
```

Exact broad related command:

```powershell
& C:/Python313/python.exe -B tools/dev_check.py related tests.test_interval_plugin tests.test_interval_retry tests.test_interval_pause tests.test_interval_condition_scaling tests.test_interval_metadata_imports tests.test_cli_interval tests.test_cli_local_imports tests.test_module_reference_audit tests.test_module_recognition_test tests.test_interval_plugin_draft tests.test_recognition tests.test_recognition_settings tests.test_recognition_replay tests.test_recognition_category tests.test_plugin_conditions tests.test_qt_interval_plugins tests.test_plugin_between_actions tests.test_plugin_lifecycle_races tests.test_plugin_stop_isolation tests.test_plugin_playback_lifecycle tests.test_recognition_replay tests.test_qt_conditions tests.test_qt_module_recognition_test tests.test_page_state tests.test_save_state
```

Observed:

- Import Linter: exit 0, three contracts kept, zero broken; 514 files and 3,642
  dependencies analyzed.
- Tests: 336 tests in 22.128 seconds; one failure, five errors, nine skipped;
  stage exit 1. Controller stopped before its compile stage as designed.
- Exact commands, wrapper, timing, exit codes and logs:
  `.tmp/test-logs/dev-check-related-1795943797653995700.json`.
- Independent compilation below exited 0; log
  `.tmp/test-logs/interval-owner-compile.log`.
- Scoped `git diff --check` exited 0, with only existing LF/CRLF checkout notices.

```powershell
& C:/Python313/python.exe -m compileall -q src tools/dev_check.py tests/test_interval_metadata_imports.py tests/test_interval_condition_scaling.py tests/test_module_reference_audit.py
& C:/Python313/python.exe -B .tmp/perf-remaining-20261129/interval-owner-implementation/check_ast.py
git diff --check -- src/macroflow/services/interval_plugins.py tests/test_interval_condition_scaling.py tests/test_module_reference_audit.py
```

### All encountered failures, unchanged baseline attribution

1. `ModuleReferenceAuditTests.test_python_rejects_recognition_id_and_ambiguous_action_names`:
   existing assertion expects `不唯一`, actual error says `重名`. Reproduced before edits.
2. `PluginConditionsTests.test_text_binding_and_detection_use_module_text_rules`:
   existing fixture patches the obsolete lookup, so the actual module loader
   reports missing `module:text`. Reproduced before edits.
3. `PluginFocusTests.test_a_plugin_run_keeps_focus_mode_on_for_the_next_script`:
   fixture `AppContext` lacks `log_store`.
4. `PluginFocusTests.test_a_rejected_plugin_run_restores_the_lock`: same missing
   `log_store` fixture field.
5. `PluginFocusTests.test_plugin_actions_run_without_the_focus_lock`: same missing
   `log_store` fixture field.
6. `PluginPlaybackLifecycleTests.test_mojin_holds_fire_until_claimed_interval_plugin_needs_input`:
   existing enemy fixture lacks `boss`, used by dirty-tree `motion_geometry.py`.

Items 3–6 were rerun with the preserved original interval owner source loaded
under its real production filename, without changing any working source:

```powershell
& C:/Python313/python.exe -B .tmp/perf-remaining-20261129/interval-owner-implementation/reproduce_baseline_failures.py
```

Observed: four tests, the same four errors, exit 1. Log:
`.tmp/test-logs/interval-owner-additional-baseline-failures.log`. No failure was
fixed, hidden, reclassified as passing, skipped or weakened.

## Performance observations

The coordinator granted an exclusive timing window with both workers' source and
tests frozen and no concurrent tests/CPU work. The complete controller exited 0
in 6.614 seconds; ownership was released immediately afterward. It ran six CLI
fixture contracts, two first/warm matching contracts, five alternating complete
fresh-process CLI pairs and two separate importtime traces. All 20 children had
zero guard violations; no production-run failure or sample was discarded.

| Measured boundary | Baseline median ms | Candidate median ms |
| --- | ---: | ---: |
| Complete child process wall | **316.946** | **214.798** |
| Entry including native-crash context | 228.204 | 139.107 |
| Complete ordinary main/registration | 190.973 | 103.101 |
| Actual interval-list handler | 95.756 | 7.721 |
| Actual first `_load_configs` call | 94.495 | 6.840 |
| CLI module import | 16.645 | 15.893 |

The process-wall difference of medians is **102.147 ms**, a **32.229% reduction**.
This is a guarded fresh-interpreter result, not a bare-launch, cold-disk or GUI
claim. Internal helper timing is not a complete-CLI speedup claim. The earlier
disposable experiment's 35.323% reduction remains separate decision evidence.

Every process-wall sample is retained, including the first pair and the least
favorable candidate observation:

| Pair | Order | Baseline ms | Candidate ms | Paired difference ms |
| --- | --- | ---: | ---: | ---: |
| 1 | baseline, candidate | 316.691 | 216.592 | 100.099 |
| 2 | candidate, baseline | 316.946 | 214.798 | 102.147 |
| 3 | baseline, candidate | 308.062 | 212.173 | 95.889 |
| 4 | candidate, baseline | 331.710 | 213.046 | 118.664 |
| 5 | baseline, candidate | 316.963 | 221.244 | 95.719 |

Both variants compile only the interval owner from source under the same actual
production `spec.origin` and `__file__`: baseline uses the coordinator's preserved
original bytes, candidate uses the actual production file. Both share the same
guard/loader overhead, complete CLI registration, original resource paths and
owned settings fixtures. No owner prewarming or filtered registry is used.
Timing brackets the actual first `_load_configs` call in the complete command,
not an isolated repeated helper. The native-crash context runs normally with its
temporary empty crash log redirected to `.tmp/test-logs/` in each child. Storage
post-exec changes only `SETTINGS_PATH`; `BASE_DIR` remains real. Audit hooks reject
all actual settings-store basenames; import hooks block runtime service/state-machine construction.

All 1,474 current Python file hashes, fixtures, guard, probe and both owner inputs
matched before/after the observations. The other worker's two platform sources
were held identical on both sides, not treated as this optimization:

- `src/macroflow/input/wininput.py`:
  `7b0ba16c872eebcd54606c5612d9f75cecef69882614d671d13d323ecdbde7b4`.
- `src/macroflow/execution/microclient_window_tools.py`:
  `d07f5a81ae24993df4a0ad2d0e1143b8abd04867adf05755cf8f99c288bd38d9`.

Before the actual owner load, all four heavy families were absent on both sides.
After `_load_configs`, baseline loaded 94 cv2, 89 NumPy, seven MSS and 13 player
entries; candidate loaded zero of each. psutil remained shared. Independent
traces were run only after the timing series and were not included in medians.
Trace cumulative import times overlap and must not be summed.

Exact empty/raw/invalid stdout, stderr and command codes matched between variants.
Raw output remained 238 bytes, SHA-256
`88dafd5f908f42e0ece42b2326d90ddf7d37234506b7edf07a16aa0a815eece7`.
The command read only its owned fixture once; the expected-output verification
read it once afterward, outside the timed entry. Actual first-use image/OCR
imports, fake IO, real scale/match helpers, Decimal error identity/type hints,
validation messages and repeated warm callbacks matched across variants.

Exact controller command:

```powershell
& C:/Python313/python.exe -B .tmp/perf-remaining-20261129/interval-owner-implementation/prepare_benchmark.py
& C:/Python313/python.exe -B .tmp/perf-remaining-20261129/interval-owner-implementation/run_interval_assessment.py
```

Raw observations and commands are in `interval-owner-implementation/results.json`;
calculations and shared platform hashes are in `analysis.json`. Each child has
stdout/stderr logs under `.tmp/test-logs/interval-owner-production-*`; controller
output is `interval-owner-benchmark-controller.log`. The reused latest probe and
guard are retained next to the results. The original assessment's two diagnostic
setup failures and logs remain untouched in `cli-interval-assess/`; this stage's
first production controller run succeeded.

## Scope preservation and remaining acceptance

`actual-baseline-delta.json` compares the coordinator's 1,131 original Python
hashes. Exactly five existing files differ: this stage's one production owner and
two mock-seam tests, plus the other authorized worker's `input/wininput.py` and
`execution/microclient_window_tools.py`. The concurrent two-source change is
independent and is neither reverted nor credited as this optimization.

Combined full regression and fresh independent acceptance belong to the
coordinator after both workers freeze. This implementer has not issued a review
verdict or committed. No GUI, live workflow/game/account, actual configuration
read, capture, input, OCR engine, build, packaging or push was exercised. Overall
project performance work remains active; this bounded stage is not a claim about
GUI startup or every remaining bottleneck.

## Independent verification and combined regression

The fresh round-one reviewer independently ran the 336-test related selection:
one failure, five errors and nine skips. Its frozen-original owner reproduced
the same six failure/error identities. A reviewer-owned post-import wrapper
isolated settings/module/template paths and rejected real root stores; no audit
violation occurred. Forty additional boundary cases matched results, exception
types/messages and fake-IO callbacks. Import Linter kept three contracts;
419 source/test files compiled, with an existing `dpi_compat` escape warning;
scoped diff checks passed. No production/test change followed the freeze.

The independent exclusive benchmark ran 18 guarded fresh children: six complete
CLI fixture cases, two first/warm matching cases and five interleaved complete
CLI pairs. All exited 0 with zero guard violations. Median complete process wall
was **310.3976 to 223.9079 ms, 27.8642% lower**. Every sample is retained,
including the unfavorable 264.7159 ms candidate sample. Full outputs/errors and
source/fixture/guard/probe hashes matched. The single matching-process pair
289.8843 to 305.5443 ms is not evidence of a first-use speedup; imports are moved
to genuine matching, not removed. Evidence:
`.tmp/perf-remaining-20261129/interval-owner-review1/`.

The coordinator's combined full runner completed **8,827 tests / 425.074 s,
64 failures, 151 errors, 278 skipped**, exit 1 (process wall 428.771 s).
All 213 previous FAIL/ERROR identities remain, plus two new observed failures:
`test_automatic_workflow_handoff_keeps_the_used_lobby_replay` and
`test_every_generic_os_input_action_is_rejected_at_real_service_entry
(kind='key_press')`. Do not call this a green suite or unchanged identity count.
Raw log: `.tmp/test-logs/dev-check-full-1795944294213308900-tests.log`.

Each frozen-before/current natural narrow run passed both tests. An identical
owned thread-exit-delay fixture reproduced both assertion sites on both sides:
`finished=true` while `running=true`; fixed seed 0 includes `key_press`.
Candidate-modified functions had zero calls in the profiled probes. All six valid
runs preserved 1,133 current Python hashes. This proves the lifecycle window
exists before this batch, not the original full run's exact scheduler event or
unchanged probability. Neither playback logic nor original assertions changed.
See `next-batch/combined-full-comparison.json` and
`next-batch/regression/report.md`, retaining all setup failures and raw runs.

The final fresh verdict reviews the frozen implementation/tests and this updated
metadata before task-only integration. Overall performance work stays ACTIVE.
