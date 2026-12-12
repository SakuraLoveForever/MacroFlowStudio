# Environment boundaries B + C — 2026-12-03

## Scope and baseline

Baseline `1849470b`. This batch changes only six authorized clean test files:
`test_headless_environment_isolation.py`, `test_headless_gui_subprocess.py`,
`test_headless_process_boundaries.py`, `test_qt_document_file_actions.py` (only
the Qt constructor scope), `test_qt_python_workflow_page.py`, and
`test_qt_task_queue.py`. Add `tests/test_environment_boundary_properties.py`
and this report. No previously delivered environment-reader logic is changed.

Product source, original dirty AimEditor source, global run_headless.py, global
Git configuration, and other concurrent work remain untouched. No commit/push.

## Boundary B: Python policy and fake-OS harnesses

Six original direct sites plus the indirect run_guarded helper are isolated:

- The three runpy/editor isolation scopes replace Python's os.environ attribute
  with a copied plain dictionary. They no longer clear/repopulate actual native
  process environment entries. This deliberately reaches local `import os`
  readers in the unmodified dirty AimEditor method while its constructors are
  mocked or guarded. Existing success/error/SkipTest/existing-app and constructor
  guard assertions are retained; input loops now explicitly include absent,
  empty, windows, and offscreen states.
- Three subprocess-policy scopes replace only run_headless.os with a local
  `SimpleNamespace(environ=copy plus platform)`. The policy's real omitted vs
  explicit-empty environment behavior continues to execute.
- The fake-OS run_guarded helper replaces only that same local owner for the
  nested runner. Its inner runner's patch.dict now targets an ordinary dictionary
  and cannot rewrite native inherited empty values when returning to the outer
  suite. Popen/CreateProcess/lifecycle boundaries remain fakes as before.

All original native_calls, caught-violation, GUI skip vs game failure, explicit
and inherited env, argument, and constructor-guard assertions remain intact.
No global runner policy changes and no native inheritance policy is replaced
for real guarded children. The local fake exists only in already fake-OS tests.

## Boundary C: native Qt platform selection, without creating a real GUI

Three missing-QApplication branches now use:

```python
QApplication([__file__, '-platform', 'offscreen'])
```

This is Qt's own native constructor option, not a Python mapping pretending to
configure native QPA. Each original branch forced offscreen during construction,
so the argument preserves that forced override of inherited windows/empty/etc.
Existing application reuse and existing type checks remain unchanged. No unittest
arguments are forwarded and no process environment variable is edited.

### Why argv[0] is __file__, not sys.argv[0]

The installed PySide6_Essentials metadata reports 6.12.0. The official
[Shiboken 6.12 helper.cpp](https://github.com/pyside/pyside-setup/blob/6.12/sources/shiboken6/libshiboken/helper.cpp)
implements empty-list conversion by obtaining the caller frame globals' __file__
for argv[0], falling back to its default app name only when absent. All three
owning test modules have __file__. Choosing sys.argv[0] would instead select the
guarded runner's name and could change applicationName. The explicit __file__
keeps the same source-derived argv[0] string for the current ASCII workspace
paths. Source evidence was saved to
`.tmp/all-scope/environment-boundaries/upstream-helper.cpp` (lines 515–539).
The locally shipped helper header also documents script-name inference.

[Qt QGuiApplication documentation](https://doc.qt.io/qt-6/qguiapplication.html)
states that -platform overrides QT_QPA_PLATFORM.
[Qt's parser source](https://github.com/qt/qtbase/blob/6.8/src/gui/kernel/qguiapplication.cpp)
reads options from argv[1] and subsequently overrides the environment-derived
platform. Thus argv[0] must be present; passing only ['-platform', 'offscreen']
would not be the same command line. Qt consumes its platform arguments.

This is source/argument-level evidence, not a measurement of an actual
QApplication.applicationName or actual QPA startup. The existing prohibition on
constructing a real GUI application remains in force. A hypothetical non-ASCII
workspace's binding-level argv encoding was not tested; no compatibility layer
or environment fallback is introduced for it.

## Separate regression evidence for each boundary

### B properties and native sequence

The new native policy sequence executes ten actual original fixture cases in a
fresh child under the unchanged guarded runner. It covers model runpy, editor
success/error/SkipTest/existing application, the original constructor guard,
subprocess policy, both fake OS creation boundaries, and nested runner return.
Native grandchildren use default inheritance before/after each case. Empty and
Unicode markers must survive; cached Python os.environ is not used as proof.

The generated policy property explicitly covers absent/empty/windows/offscreen
and keeps explicit empty environment distinct from omitted inheritance. It
operates on the real gui_subprocess_requested function with a local input owner.

### C properties and native failure sequence

The constructor property generates entry/platform/existing-app/outcome cases
(40-example budget plus four explicit platform examples). It invokes the actual
three owning setup prefixes using plain Python application classes. It asserts
exact argv including owner __file__, no construction when reusing an app,
identity of the selected application, queue theme-call behavior, unchanged
platform dictionary, and identical propagated RuntimeError/SkipTest objects.

For the document menu case, a sentinel stops the unchanged original test at its
first WorkflowsPage construction boundary. No real widget body runs. Queue theme
application is mocked. Class app attributes and module bindings are restored by
scoped test patches; no Shiboken application object is created by these helpers.

A separate native C sequence invokes every entry with RuntimeError and SkipTest
fake-constructor failures. Default-inheriting native grandchildren verify empty
and Unicode markers after all six exits. An additional check forwards fake
construction to the original headless constructor guard and verifies that all
three entries still raise its SkipTest. The real guard is never replaced by a
permissive implementation.

The four platform inputs are modeled in Python and checked at the constructor
argument boundary; no actual native Qt initialization for those states is claimed.

### Actual old-fixture RED

Before the six fixture edits, run both new native sequences against actual old
source: 2 tests, 16 failed after-stage subcases (10 B, 6 C). Native empty marker
changes from '' to None while Unicode survives. This is two independent sequence
REDs; after the first contaminating stage, subsequent snapshots in that sequence
remain missing, not sixteen separately isolated processes. The fixed sequences
then require every stage to preserve the marker.

## Exact commands and results

Reuse standard-library patches/namespaces/subprocesses and already installed
Hypothesis; no install. Upstream dictionary semantics were checked in
[Mock docs](https://docs.python.org/3/library/unittest.mock.html#patch.dict) and
[Python os docs](https://docs.python.org/3.13/library/os.html).

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
C:/Python313/python.exe tests/run_headless.py tests.test_environment_boundary_properties.EnvironmentBoundaryProperties.test_native_policy_fixture_sequence_preserves_empty_values tests.test_environment_boundary_properties.EnvironmentBoundaryProperties.test_native_qt_failure_sequence_preserves_empty_values
C:/Python313/python.exe tests/run_headless.py tests.test_environment_boundary_properties tests.test_headless_environment_isolation tests.test_headless_gui_subprocess tests.test_headless_process_boundaries
C:/Python313/python.exe tools/dev_check.py related tests.test_headless_environment_isolation tests.test_headless_gui_subprocess tests.test_headless_process_boundaries tests.test_qt_document_file_actions tests.test_qt_python_workflow_page tests.test_qt_task_queue tests.test_environment_boundary_properties --timeout 180
C:/Python313/python.exe -m py_compile tests/test_headless_environment_isolation.py tests/test_headless_gui_subprocess.py tests/test_headless_process_boundaries.py tests/test_qt_document_file_actions.py tests/test_qt_python_workflow_page.py tests/test_qt_task_queue.py tests/test_environment_boundary_properties.py
git diff --check -- tests/test_headless_environment_isolation.py tests/test_headless_gui_subprocess.py tests/test_headless_process_boundaries.py tests/test_qt_document_file_actions.py tests/test_qt_python_workflow_page.py tests/test_qt_task_queue.py tests/test_environment_boundary_properties.py
```

- RED: `.tmp/test-logs/all-scope-env-boundaries-red.log`, exit 1, 2 tests,
  16 failed subcases. No GUI construction occurred.
- Focused GREEN: `.tmp/test-logs/all-scope-env-boundaries-focused.log`, exit 0,
  32 tests, no skips, 6.841 seconds.
- Related: `.tmp/test-logs/dev-check-related-1796299740007655400.json`, imports,
  tests and compile all exit 0. 70 tests in 9.876 seconds; 3 original GUI skips:
  document-menu actual GUI case, workflow-page setUpClass, queue-widget
  setUpClass. All six complete modules and the new properties are included.
- Explicit py_compile and diff check exit 0; ordinary LF/CRLF Git notices are
  warnings, not failures. Dev-validation's asserted timeout fixtures are not
  runner timeouts.
- During source research, a GitHub API directory listing hit its rate limit;
  direct official raw source retrieval succeeded. That API listing is not used
  as source evidence. No test result depends on an online API.

The related suite includes the existing pure QCoreApplication child test, which
is non-GUI and still passes. No QApplication/QGuiApplication or QWidget was
actually initialized for acceptance by this batch.

## Remaining ledger, limits, handoff

From the original 27-site AST-pattern inventory, previous batches addressed 16
direct sites. This batch addresses 9 more plus the additional indirect nested
helper. Two original direct scopes remain intentionally untouched:

1. Original dirty tests/test_ssjj_aim.py AimEditor setUpClass. The clean fake
   wrapper now isolates calls made through it; standalone direct execution of
   that dirty method can still restore actual process environment.
2. Global tests/run_headless.py outer terminal lifecycle. Its real-child Feishu
   disable policy remains. In the owning CLI there is no later native child
   command after its final scope exit; the nested fake caller is now separately
   isolated. This is not a claim about all third-party exit hooks.

These inventory counts do not prove a whole-repository environment invariant.
No full suite, real UI/native input, game/protocol operation, build, global Git
mutation, installation, commit, push, or compiler check was run. Actual Qt
startup/applicationName and remaining dirty scope still need separately
authorized verification/work. Do not report the whole suite as environment-clean.
Fresh independent acceptance and integration belong to the coordinator.
