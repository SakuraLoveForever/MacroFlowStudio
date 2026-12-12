# AimEditor environment setup: isolated dirty-file hunk — 2026-12-03

## Scope and explicit dirty-file protection

The coordinator authorized only AimEditorTests.setUpClass in the already dirty
`tests/test_ssjj_aim.py`. Initial HEAD at inspection was `1e44b5ee`; the target
block was unchanged from HEAD apart from working-tree CRLF. Existing user test
hunks were earlier in the file and did not overlap this block.

An additional explicit authorization permits only Aim wrapper parameter and
no-environment-side-effect assertions in clean
`tests/test_headless_environment_isolation.py`. Those assertions previously
required [] arguments and a transient Python environment write, which no longer
represent the desired native-argument contract. They were synchronized and
strengthened with exception identity checks, not removed.

Add `tests/test_aim_editor_environment.py` and this report. No other permanent
file, product source, global runner, Git config, or original user hunk is edited.
No git add, commit, push, index update, or application build was performed.

## Before evidence and exact preservation

Before writing the target file, save under `.tmp/all-scope/aim-environment/`:

- `before-working.bin`: exact 44,957-byte working file.
- `head.bin`: HEAD version.
- `before-user.patch`: the original raw git diff, including user changes.
- `before-dirty-hashes.json`: all 38 original dirty Python file hashes.
- `before-working.bin-block.bin` and `head.bin-block.bin`: exact setup blocks.

Initial worktree SHA-256:
`328c414596ef089af0d99f150b678180d0ad6331c2997a1ae3553a1739d06e47`.
This equals both initial inventory and reviewer-inventory hashes for the file.
All 38 original dirty hashes matched before this task. Working setup lines
829–835 and HEAD setup lines 804–810 are identical after CRLF normalization.
The modification is written by replacing only those exact working block bytes;
the file's CRLF and every prefix/suffix byte are preserved.

Post-edit SHA-256:
`371c5fb2069a288e21e1312c4afa283e438b93a7b3570c0a271483166b770887`.
The verification script proves:

1. Replacing only the new block with the old block restores the entire original
   file byte-for-byte, including every user hunk and line ending.
2. Full before/after ASTs are identical when only this method body is masked.
3. The other 37 original dirty file hashes still match initial inventory.

Evidence: `preservation-result.json` and
`.tmp/test-logs/all-scope-aim-env-preservation.log`. The promise is now **37
unchanged original dirty files plus this one exact authorized hunk**, not
"all 38 unchanged".

## Minimal behavior, preserving setdefault semantics

The replacement is:

```python
arguments = [__file__]
if 'QT_QPA_PLATFORM' not in os.environ:
    arguments += ['-platform', 'offscreen']
cls.app = QApplication.instance() or QApplication(arguments)
```

The prior setdefault treated presence separately from truthiness. Accordingly:

- Missing key: request offscreen using Qt's native constructor option.
- Present empty key: add no platform option; preserve inherited/default native
  selection rather than forcing offscreen.
- Present windows/offscreen: add no override and preserve inheritance.
- Existing application: retain the original instance-or-construction expression
  and reuse its result without construction.
- Constructor failure/SkipTest: propagate the original exception object and do
  not replace prior class app state.

No native or Python environment entry is written by the setup. argv[0] remains
__file__, matching Shiboken's prior empty-list script-name inference, rather than
switching to the unittest runner's sys.argv[0]. Only required standard-library
and installed Qt/Hypothesis capabilities are reused, with no dependency changes.

Official evidence: [dict.setdefault](https://docs.python.org/3/library/stdtypes.html#dict.setdefault)
distinguishes absent keys; [Qt platform options](https://doc.qt.io/qt-6/qguiapplication.html)
support a native -platform override; [Shiboken 6.12 conversion source](https://github.com/pyside/pyside-setup/blob/6.12/sources/shiboken6/libshiboken/helper.cpp)
derives empty argv[0] from caller __file__. This extends the earlier B/C source
research. Actual QApplication/applicationName/native-QPA startup is not measured.

## Regression coverage

New generated properties model missing/empty/windows/offscreen keys, new vs
existing application, and success/RuntimeError/SkipTest. They check exact argv,
instance reuse, original exception identity, unchanged prior class app state on
failure, and unchanged empty/Unicode environment values. Plain Python application
classes stand in for Qt constructors; the actual setUpClass body executes.
Another check routes construction to the original headless constructor guard.

The separate native test starts a fresh child under the unchanged original
headless runner. Default-inheriting native grandchildren sample empty/Unicode
markers before setup and after new success, error, SkipTest, and existing-app
success. It is not a comparison of cached Python os.environ alone. Against the
actual old method before its edit, the four after stages lost the empty marker.
No real QApp or window is created.

The native child has an unchanged 30-second outer timeout, and each grandchild
probe has 10 seconds. Final related-run observation: native child 7.280 seconds,
22.720 seconds below its 30-second limit. No timeout was raised, no retry was
added, and no business code or timeout value was changed for machine latency.

## Exact commands and outcomes

Direct runs use the documented project-local paths:

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
C:/Python313/python.exe tests/run_headless.py tests.test_aim_editor_environment.AimEditorEnvironmentTests.test_actual_setup_preserves_native_empty_values_on_all_exits
C:/Python313/python.exe tests/run_headless.py tests.test_ssjj_aim
C:/Python313/python.exe tests/run_headless.py tests.test_aim_editor_environment tests.test_headless_environment_isolation
C:/Python313/python.exe tests/run_headless.py tests.test_ssjj_aim
C:/Python313/python.exe .tmp/all-scope/aim-environment/verify_preservation.py
C:/Python313/python.exe tools/dev_check.py related tests.test_aim_editor_environment tests.test_headless_environment_isolation tests.test_environment_boundary_properties --timeout 180
C:/Python313/python.exe -m py_compile tests/test_ssjj_aim.py tests/test_headless_environment_isolation.py tests/test_aim_editor_environment.py
git apply --check --cached .tmp/all-scope/aim-environment/owned.patch
git diff --check -- tests/test_ssjj_aim.py tests/test_headless_environment_isolation.py tests/test_aim_editor_environment.py
```

- Actual old-method native RED: `all-scope-aim-env-red.log`, exit 1,
  1 test, 4 failed subcases. Empty marker becomes None; Unicode survives.
- Full Aim module BEFORE: `all-scope-aim-env-before-module.log`, exit 0,
  56 tests, 1 original GUI class skip, 0.255 seconds.
- Focused modified setup/wrapper: `all-scope-aim-env-focused.log`, exit 0,
  9 tests, no skips, 41.909 seconds. It completed normally; it was not a timeout
  or benchmark result and was not rerun merely to replace that timing sample.
- Full Aim module AFTER: `all-scope-aim-env-after-module.log`, exit 0,
  56 tests, same 1 original skip, 4.909 seconds. All 57 named outcomes (including
  setUpClass skip) match exactly. `module-outcome-comparison.json` retains them;
  there were no existing module failures to conceal or repair in these runs.
- Preservation script exit 0.
- Related report `dev-check-related-1796300860208617400.json`: imports/tests/
  compile exit 0, 43 tests, no skips, 41.479 seconds inside runner; test stage
  total 48.946 seconds. Native child elapsed=7.280s is logged explicitly.
- Explicit py_compile, HEAD/index patch applicability check, and diff check all
  exit 0. The latter emits only the ordinary LF/CRLF notice for the clean
  wrapper file. No index content is changed by the --check invocation.

All logs above are under `.tmp/test-logs/`. Initial observation commands were
slow to return, but their existing sessions completed normally. No process was
killed, no duplicate test/probe was restarted, and no real GUI was used.

## Isolated staging artifacts: coordinator only

**Do not stage the whole dirty tests/test_ssjj_aim.py.** The coordinator must
review and stage only the owned block, leaving user changes unstaged.

Artifacts under `.tmp/all-scope/aim-environment/`:

- `old-block.py`, `new-block.py`: normalized exact old/new method block.
- `owned.patch`: one HEAD-applicable hunk, no user diff.
- `head-with-owned.bin`: HEAD plus only that hunk, with no user modifications.
- `after-working.bin`: full edited working copy, retaining user modifications;
  this is evidence, not the staging candidate.

Owned patch SHA-256:
`668d37fb7c3c49d24585f395f4a30c69059130ff1666d0763ae30a97bb08fde0`.
HEAD-only candidate SHA-256:
`ed038b8c029eef65d47e7f6be08d0ea03c7c28dbb8d879548f2a2ba90c4697d9`.
Fresh independent review must inspect both the actual worktree and this proposed
owned-only candidate, not approve the user's pre-existing diff as our changes.

## Limits

No full repository suite, visible UI, game/input/protocol operation, build,
global Git mutation, install, git add, commit or push. The single terminal
global-runner scope in the original 27-site inventory remains untouched. Removing
this last known nonterminal point is not proof of a whole-repository environment
invariant or full-suite Git/compiler success. Integration and independent
acceptance remain the coordinator's responsibility.
