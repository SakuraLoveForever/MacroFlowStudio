# Remaining seven fixture contracts — 2026-12-03

Implementation handoff, not an independent acceptance verdict. Current HEAD:
`55fa933e52458d5b1a4f3272842a01746b03655f`.

## Scope and implementation

This batch repairs exactly seven stale expectations in five test modules. It adds
two property modules (nine properties) and this report. No product, global runner,
UI, dependency, build, or unrelated test changes belong to this batch.

| File | Contract retained or corrected |
| --- | --- |
| `tests/test_close_deadline.py` | Shared 3-second grace plus complete 1-second drain; residual PID/denial raises; real action sequence stops before action 1. Every case patches process discovery, identity lookup, and workspace. Actual `ClosingProcessGroup` remains in use. |
| `tests/test_module_detection.py` | Exact restart action includes `restart_workflow_restore_repeats=True`. |
| `tests/test_qt_script_close.py` | Close/undo retains the original session, history and source-buffer owners; actual undo/redo remains usable. Uses existing fake page, not Qt instances. |
| `tests/test_storage_and_bindings.py` | Inventory adopts a real `new_recognition_module` with the original image path/key; original ordering, status and round-trip checks remain. |
| `tests/test_module_reference_audit.py` | Specific same-category duplicate-name diagnostic; both invalid references execute zero actions. |
| `tests/test_close_transaction_properties.py` | Four generated close-transaction/identity properties. |
| `tests/test_remaining_reader_properties.py` | Five generated config, document, inventory and reference-resolution properties. |

The close fixture uses numeric `create_time`/`ppid`, a rounded virtual clock, fake
`psutil.process_iter`/`Process`, and explicit workspace state. It does not replace
the close-group ownership algorithm. Existing snapshot, exclusion, elevation,
stop, validation, native-command argument and localized-output tests remain.
The existing localized-output test launches only its tiny Python output fixture;
game/taskkill control is still intercepted or mocked.

## Original RED and preserved failed checks

All paths in this report are repository-relative. No failed logs were overwritten.

- `.tmp/test-logs/remaining7-selected-original.log`: original seven expectations,
  guarded and native-discovery-isolated, **7 tests, 5 FAIL, 2 ERROR**, runner
  0.045 seconds, exit 1. Five original backup SHA256 values remain in
  `.tmp/all-scope/remaining7/provenance.json` and match the approved plan.
- `.tmp/test-logs/remaining7-fixtures-focused.log`: first repaired-fixture run,
  **117 tests, 1 FAIL**, runner 3.410 seconds. The only failure compared virtual
  wait sum `999.9999999999998` to integer `1000`. `assertAlmostEqual` fixes that
  floating-point assertion; exact transaction elapsed time remains `4` and force
  timeout must remain in `(0, 1]`.
- `.tmp/test-logs/remaining7-properties-first.log`: earlier nine-property run,
  **9 tests OK**, runner 1.033 seconds. Later final related checks cover the
  strengthened properties below.
- `.tmp/test-logs/remaining7-sensitivity.log`: initial sensitivity attempt,
  **9 tests, 1 FAIL**, plus **2 headless process-boundary violations**, exit 1.
  Its failclosed replacement string did not match the dedented source. Its
  copied historical globals also retained the original `kill_targets` function.
  These results are **not valid semantic sensitivity evidence**.
- `.tmp/test-logs/remaining7-sensitivity-recovered-first.log`: corrected
  historical globals exposed the same copied-globals problem in two current
  close mutants: **9 tests, 2 FAIL**, **2 boundary violations**, exit 1. The
  explicit assertion rejects these guard errors instead of counting them as
  successful mutation kills. Neither attempted taskkill reached a real backend.
  Across these two invalid attempts, four calls were blocked, not executed.
- `.tmp/test-logs/remaining7-provenance-raw-failed.log`: raw working-backup/Git
  blob equality failed, exit 1. The working backups use CRLF in three files;
  Git blobs use LF. `.tmp/test-logs/remaining7-provenance-line-endings.log`
  records the exact lengths/newline counts and unchanged backup digests. The
  final provenance check separately verifies the exact approved backup hashes
  and content equality after Git newline normalization; it does not rewrite
  backups or ignore content differences.

## Generated domains and oracles

These are bounded generated domains, not an exhaustive OS model. Every duration
and arrival uses virtual time. No child born after the finite close deadline is
claimed to be covered.

### Close transaction (four properties)

- Child arrival: `0.4`, `2.9`, `3.0`, `3.4`, `3.6` seconds; grandchild delay:
  `0.05`, `0.1`, `0.2` seconds; graceful-root outcome Boolean; maximum 20
  generated cases. Explicit examples include `3.4/3.6` and graceful `0.4/0.6`.
  Check all three owned PIDs, no duplicate command within either phase, no
  unrelated PID, exact 4-second completion, bounded force timeout and success.
  This catches returning when the initial group first becomes empty.
- Surviving grandchild: child arrival `0.4/2.9/3.0/3.4`, delay `0.1/0.2`,
  maximum 10 cases; must raise the specific PID12 residual error.
- Stop: `0.05/0.1/2.95/3.0/3.1/3.95` seconds, maximum 12 cases; both grace and
  force drain raise `PlaybackStopped`.
- Identity: root PID `10..100`, PID-reuse Boolean, child older-than-root Boolean,
  foreign-workspace Boolean, maximum 20 cases. Always include GameGuard, its
  child and an unrelated process. Assert the exact pending identity set using
  real `ClosingProcessGroup.pending` with fake discovery/lookup boundaries.

Permission-denied and partial-force outcomes also remain covered by the repaired
concrete fixtures. The latter executes the real player sequence and asserts
action-start indices exactly `[0]`, PID11 dead, PID12 alive, and denial failure.

### Readers/documents (five properties)

- Trimmed names from `abcXYZ汉字怪物Ωé123`, length `1..12`; duration
  `1..86400000` milliseconds, maximum 24 cases. Exact guard/action shape,
  500-ms interval, row 1, restore flag true, unchanged input.
- Lists of `1..14` real session edits with delay `0..1000`, maximum 15 cases;
  explicit 14-session example guarantees the cap boundary. Check LIFO/cap10,
  identical session/history/buffer owners, dirty state, real undo/redo,
  draft removal and exact save/signal counts.
- Operation lists of length `1..25`: new/close/undo/cancel/clear, maximum 18
  cases; explicit trace includes empty restore and cancellation with current
  and closed owners. Check exact session/stack and save/signal nonmutation.
- Unicode nested temporary paths (`图像`, `nested Ω`, `é`), relative/absolute
  templates, `1..4` recognition owners per image, maximum 15 cases. Check
  `.PNG`/`.jpg` inclusion, `.txt` exclusion, exact sorted paths/count/status,
  unchanged objects. Action and untyped rows deliberately carry the same
  image-looking template; non-image recognition is also excluded. No decode.
- Unicode names above and same/distinct action categories, maximum 20 cases.
  Recognition with the same display name does not execute; ambiguous names
  have branch-specific exact errors and zero execution; qualified selectors
  execute the exact action key once each. Temporary registry and fake executor.

## Valid historical/mutant sensitivity

Final command, from repository root:

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
C:/Python313/python.exe .tmp/all-scope/remaining7/sensitivity_probe.py
```

Final evidence: `.tmp/test-logs/remaining7-sensitivity-frozen.log`:
**15 tests OK, runner 0.050 seconds, exit 0, no process-boundary violations**.
These are two actual historical-function probes plus thirteen isolated mutants,
not fifteen historical repository revisions.

The historical function is the actual `_execute_close_app` from
`352c3d38^ = 2207d11dbdb7d459163733869320a07cd8af06bf`, extracted without changing
its body. `provenance_check.py` verifies it against `git show`, and verifies its
`include_descendants`/`pending_targets` helpers match the current helper ASTs.
Every cloned close function dynamically delegates its IO globals to the test's
active mocks. The delegates assert `Mock` ownership, record calls, and each
close probe asserts both collection and kill mocks were actually called.
Other copied namespaces retain only pure reader/owner logic under their normal
test patches. Guard/API/assertion-setup failures do not count as semantic RED.

| Probe | Observed rejected behavior |
| --- | --- |
| Actual pre-352 late orphan | Misses PID11 and PID12 at 3.4/3.6 seconds. |
| Actual pre-352 partial failure | `RuntimeError not raised`; real action-start indices are `[0, 1]`. |
| Return when remaining group first empties | Misses PID11/PID12. |
| Shorten force drain to 0.1 seconds | Misses PID11/PID12. |
| Remove final failclosed raise | `RuntimeError not raised` for surviving late PID12. |
| Remove child creation-age check | Incorrect extra old child. |
| Remove reused-parent exclusion | Incorrect extra descendant of reused PID. |
| Restart restore flag false | Exact action-shape mismatch. |
| Deepcopy closed session | Original session identity mismatch. |
| Cap closed stack at nine | `9 != 10`. |
| Historical-semantic inventory `pure_action` predicate | Untyped image row incorrectly adopted. |
| Inventory count fixed at one | Count/status differs for two recognition owners. |
| Inventory basename-only path | Exact relative output path/order mismatch. |
| Duplicate action selects first | Expected duplicate `ValueError` not raised. |
| Generic duplicate message | Specific same-category rename diagnostic differs. |

## Final validation

Exact final related command (same environment as above):

```powershell
C:/Python313/python.exe tools/dev_check.py related tests.test_close_deadline tests.test_process_close_late_children tests.test_module_detection tests.test_qt_script_close tests.test_storage_and_bindings tests.test_module_reference_audit tests.test_close_transaction_properties tests.test_remaining_reader_properties --timeout 180
```

`.tmp/test-logs/dev-check-related-1796306743516572200.json` records all exact child
commands, logs and exits. Console: `remaining7-related-frozen-console.log` in the
same directory.

- Imports: exit 0, **3 kept / 0 broken**, 516 files / 3669 dependencies.
- Original guarded runner: exit 0, **163 tests OK, 0 skips**, runner 9.770 seconds;
  outer stage 11.403 seconds. Includes all eight existing late-child tests,
  five fixture modules, nine properties and the dev-check's standard related set.
- Tool compile stage: exit 0; source, dev tool and standard dev tests compiled.
- Explicit compile command below: exit 0, empty output;
  `.tmp/test-logs/remaining7-explicit-compile-frozen.log`.

```powershell
C:/Python313/python.exe -m compileall -q tests/test_close_deadline.py tests/test_module_detection.py tests/test_qt_script_close.py tests/test_storage_and_bindings.py tests/test_module_reference_audit.py tests/test_close_transaction_properties.py tests/test_remaining_reader_properties.py
git diff --check -- tests/test_close_deadline.py tests/test_module_detection.py tests/test_qt_script_close.py tests/test_storage_and_bindings.py tests/test_module_reference_audit.py tests/test_close_transaction_properties.py tests/test_remaining_reader_properties.py docs/performance/all-scope-remaining7-fixtures-20261203.md
C:/Python313/python.exe .tmp/all-scope/remaining7/provenance_check.py
```

Scoped diff check exits 0. New-file final-newline/trailing-whitespace checks are
recorded in `.tmp/test-logs/remaining7-new-file-whitespace.log`. Provenance exits
0 in `remaining7-provenance-final.log`. Earlier recovered related run also passed
163 cases, recorded in `dev-check-related-1796306500128482600.json`; final evidence
above supersedes it after strengthening inventory negatives/order.

Freeze inventory: `.tmp/all-scope/remaining7/freeze.json` records raw SHA256 for
the eight owned maintained files, runtime evidence and relevant unchanged owner
sources. No independent reviewer was launched by this implementation agent.
Full-suite, GUI/Qt instance, live discovery/input/game/network, install, build,
commit and push checks were not run: they are outside this assignment. The
coordinator owns the separately completed full7 run and final review/integration.

## Reuse

No dependency added. Reused existing `FakeProcess`/virtual-clock late-child
fixtures, fake ScriptsPage, real ScriptSession and installed Hypothesis, plus
`unittest.mock.patch.object` context managers. Planning research already checked
[Python 3.13 mock documentation](https://docs.python.org/3.13/library/unittest.mock.html#patch-object)
and [psutil API](https://psutil.io/api/). Those existing capabilities cover the
boundary fixtures; no upgrade or new abstraction is needed. Version-specific
behavior was established from the repository's real owners and historical source,
not inferred from current upstream documentation.
