# Selected module counted diagnostics — 2026-12-03

Implementation handoff, not independent acceptance. Coordinator approved keeping
historical counted diagnostics for the selected disabled action while preserving
strict ordinary/automatic execution. Implementation baseline: `38ed4b1f`.

## Scope and behavior

Exactly four product files change:

- `core/modules.py`: one context-local selected key with token/reset lifetime;
  the existing binding validator admits only that disabled **action**. A disabled
  recognition object never qualifies, including under a scope with its own key.
- `execution/player/image.py`: the existing runtime enabled check admits that
  selected key only at root `depth == 0`. Other/nested keys and recursive
  same-key references remain strict. Existing recognition/probe/branch execution
  and fresh storage reads are reused unchanged.
- `ui/qt/pages/modules.py`: a short binding-only scope exits before scheduling;
  existing `play_actions(guard_scope=...)` enters the execution scope in its job.
- `ui/app/scripts.py`: same short binding scope and a local counted-test Thread
  target closure around the existing general worker. The worker signature and
  ordinary script threads remain unchanged.

Paths above are under `src/macroflow/`. No changes to PlaybackService, core player
lifecycle, module parser/schema, storage, UI layout, action catalogue or global
runner. No new dependency, instance permission field, saved action flag, persisted
module mutation or compatibility layer is introduced. The original disabled
fixture retains `enabled=False`.

`module_ref` remains live: definitions are read at each root invocation/repeat,
including edits after UI selection and between repetitions. A flattened inline
snapshot was explicitly rejected: the existing ordinary image path does not
execute strict success/failure segments and would change freshness. The readonly
comparison is preserved in `.tmp/all-scope/disabled-module-diagnosis/DESIGN.md`.

Ordinary disabled execution and disabled automatic guard polling remain blocked.
Untrusted row fields such as `diagnostic`, `module_diagnostic` and `allow_disabled`
have no authority. Context tokens restore previous nested values on completion,
exception and `PlaybackStopped`; later ordinary jobs and player reset/reuse do
not inherit diagnostic permission. No module registry flag is toggled.

## Reuse and official evidence

Reused stdlib `ContextVar`/token-reset, existing real binding helpers and strict
player, existing playback `guard_scope`, and the existing legacy callable path.
The implementation agent checked the installed CPython 3.13 `set`/`reset`
documentation before product edits. The coordinator separately checked the
[official Python 3.13 ContextVar documentation](https://docs.python.org/3.13/library/contextvars.html)
during implementation: module-level declaration, token restoration and per-thread
contexts. The agent did not perform that online check itself. Local evidence is
`.tmp/all-scope/disabled-module-diagnosis/implementation/reuse-evidence.json`.

Default startup remains native Qt. Legacy support is not based only on an old
test: current Shell module management, root `_macroflow_app`, manager parent
lookup, public `run_module_object_test`, real detection dispatcher and standalone
implementation form a callable source path. The guarded design probe executes
that chain on fake owners without constructing an old UI. Only its counted-test
worker closure is scoped; no obsolete UI is restored.

## RED evidence and preserved failed checks

- `.tmp/test-logs/disabled-module-tdd-red.log`: before product edits, the two new
  coherent Qt/legacy tests produced **2 ERROR**, runner 0.017s, exit1. Both are
  the real `ValueError: 模块已禁用：动作甲`, not missing schema fields or API errors.
- `.tmp/test-logs/disabled-module-actual-before-replay-frozen.log`: after the fix,
  exact pre-fix owner ASTs from the implementation snapshot reproduce **2 ERROR**,
  runner 0.457s, exit1. The replay restores original frontend, resolver gate and
  player gate; active fake IO and source/AST hashes are explicit. It asserts the
  exact policy error and intended fake collection/dialog calls before re-raising.
- `.tmp/test-logs/disabled-module-actual-before-replay.log`: initial replay attempt
  produced **2 ERROR** from `IndentationError`, because raw CRLF blank lines
  defeated textual dedent. This is **invalid semantic RED**, retained, not
  credited. Compiling the unchanged original AST fixed only the scratch replay.
- `.tmp/test-logs/disabled-module-original-class-first.log`: after fixing the
  disabled fixture, the original three-case class was **2 OK / 1 ERROR**. Its
  separate special fixture still lacked strict schema and expected the retired
  direct-action result. Coordinator then explicitly authorized its minimal
  migration. The original fixture bytes and direct-action assertion remain in
  the `implementation/before/tests/test_script_editing.py` backup.

The special fixture now uses a real special action module whose configured
success segment is `end_current_script`; its counted row is the current live
module reference. Repeats and single-action assertions remain. New generated
tests execute actual special success segments, and negative tests preserve
ordinary/special nested disabled rejection.

Earlier investigation/design logs, including their scratch-oracle mistakes,
remain in `.tmp/all-scope/disabled-module-diagnosis/` and `.tmp/test-logs/`.
They are not substituted for the final implementation verification below.

## Generated domains and acceptance checks actually run

New `tests/test_module_diagnostic_scope.py`: **17 test methods**, including two
bounded generated properties; these are finite tests, not an exhaustive proof.

- Nested context keys from `a/b/甲`, list length1..12; success/error/stop;
  max24 generated cases plus an explicit repeated-key stop example. Check
  exact selected key, nested prior-token restoration and final default state.
- Categories switch/workflow_global/script_global/special; delay0..80 ms;
  max16 generated cases. Real action/recognition factories, real resolver,
  actual strict player/probe/branch/sequence; stored disabled flag stays false.
- Current Qt and legacy counted positives execute two real success branches:
  exact virtual waits `[0,7,0,7]`, fake image lookup called twice, unchanged
  registry/script/session data. Ordinary enabled behavior is also checked.
- Disabled prerequisite checked both through selected-action scope and a scope
  deliberately matching the recognition key. Other key, recursive same-key,
  ordinary/special nested reference and saved-row-marker negatives stay strict.
- Main binding scope has exited before dispatch. Real captured
  `PlaybackService.play_actions` jobs run on short joined Python workers; the
  real player image path runs inside their scope. Error/stop reset and an
  ordinary next job on the same worker are verified. General service admission
  and native input are not run by these fake scheduling-boundary tests.
- Legacy counted worker success/error/stop, cancellation/missing/busy, automatic
  guard polling, player reset and ordinary subsequent execution are checked.
- Definitions replaced between selection and dispatch, and between repeats,
  produce the fresh branch/template/region rather than a frozen UI snapshot.

All external IO for these tests is fake or fail-fast. Each test asserts zero
external boundary attempts. Original headless guards remain intact; no process
boundary violations occur. No Qt/Tk instance, live capture, process discovery,
game/network/input or persisted registry write occurs. Only bounded joined
Python threads are real.

### Scope sensitivity

`.tmp/test-logs/disabled-module-scope-sensitivity-final.log`: **9 probes OK**,
runner 0.421s, exit0; each expected semantic rejection is printed, guard0:

1. Omit token reset.
2. Admit any active key in the resolver.
3. Let disabled recognition inherit diagnostic permission.
4. Remove root-depth restriction.
5. Runtime uses the wrong key.
6. Persisted `diagnostic` row flag grants permission.
7. Scope exists only at frontend, not in worker.
8. Qt worker scope targets another key.
9. Legacy worker scope targets another key.

Replacement pattern/compile failures and external-IO guard errors cannot count
as mutation kills. Cloned runtime IO dynamically delegates to asserted active
fake storage; successful primary controls exercise actual probe/branch behavior.

## Commands and final validation

Repository root, existing local dependencies; no installation:

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
C:/Python313/python.exe tests/run_headless.py tests.test_module_diagnostic_scope tests.test_script_editing.ModuleObjectRunTests
C:/Python313/python.exe .tmp/all-scope/disabled-module-diagnosis/implementation/old_current_replay.py
C:/Python313/python.exe .tmp/all-scope/disabled-module-diagnosis/implementation/sensitivity.py
C:/Python313/python.exe tools/dev_check.py related tests.test_module_diagnostic_scope tests.test_script_editing tests.test_module_reference_audit tests.test_module_binding_schema tests.test_bound_guard_schema tests.test_module_objects --timeout 180
```

- Focused: **20 tests OK**, 0.639s, exit0; `disabled-module-focused-frozen.log`.
- Related: **439 tests OK, 15 existing headless skips**, runner13.520s,
  outer15.164s, exit0. No failure was removed or skipped for this fix.
- Import contracts: **3 kept / 0 broken**, exit0.
- Tool compile stage: exit0.
- Exact child commands/stage logs:
  `.tmp/test-logs/dev-check-related-1796311158689176500.json`.
- Explicit six-file compile: exit0; `.tmp/test-logs/disabled-module-explicit-compile.log`.
- Scoped diff and three-new-file final-newline/trailing-whitespace checks: exit0.
- Source provenance verifies original snapshots against Git and exact AST scope:
  only four assigned product methods, two added context helpers and the two
  authorized original test methods changed. No other methods were edited.
- Final hashes and concurrent-change preservation are recorded in the freeze file.

```powershell
C:/Python313/python.exe -m compileall -q src/macroflow/core/modules.py src/macroflow/execution/player/image.py src/macroflow/ui/qt/pages/modules.py src/macroflow/ui/app/scripts.py tests/test_script_editing.py tests/test_module_diagnostic_scope.py
git diff --check -- src/macroflow/core/modules.py src/macroflow/execution/player/image.py src/macroflow/ui/qt/pages/modules.py src/macroflow/ui/app/scripts.py tests/test_script_editing.py tests/test_module_diagnostic_scope.py docs/performance/all-scope-disabled-module-diagnostic-20261203.md docs/performance/all-scope-disabled-module-diagnostic-20261203.json
```

No full suite, GUI/live platform, install/build/pack, commit or push was run.
Fresh independent review and integration belong to the coordinator. Source
hashes, exact evidence and any concurrent unrelated changes are recorded in
`.tmp/all-scope/disabled-module-diagnosis/implementation/freeze.json`.
