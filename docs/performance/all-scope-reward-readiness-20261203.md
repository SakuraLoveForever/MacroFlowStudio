# Reward readiness: one real product fix — 2026-12-03

## Scope

Baseline HEAD `2fbcaafd`. Only `src/macroflow/services/rewards.py`,
`tests/test_reward_startup.py`, new `tests/test_reward_readiness_properties.py`,
and this report are changed. All were clean before this task. No unrelated
fixture fix, original dirty change, global runner change, full suite, build,
installation, git add, commit, or push is included.

The other seven selected failure titles (close_deadline three, module_detection,
qt_script_close, storage_and_bindings, module_reference_audit) are paused and
untouched. The one-second late-descendant drain/fail-closed close behavior and
the existing storage-inventory failure are not part of this product fix.

## Proven failure, not fixture/order speculation

The actual original reward_startup single case fails alone under the original
headless runner: after warehouse failure, loop becomes false before selected
remote rewards initialize. `.tmp/test-logs/remaining8-reward-single.log` retains
that original-source RED.

The real scheduler probe in `remaining8-reward-probe.log` independently checks
both the original fixture and a coherent ready=False snapshot. Both show:

- Loop initially true; remote selections enabled; `_remote_session()` is None;
  warehouse is ready.
- Warehouse claim fails once; no remote claim is made.
- `_claim_after_login`'s old idle fallback increments idle to one and calls the
  actual stop_loop with completed, not failed or pending.
- When remote ready later becomes true, loop is already false, so remote claims
  still do not run. The listener was never started.

The coherent snapshot also fails, ruling out the original snapshot/ready
inconsistency as the cause. No predecessor sequence or shared test pollution is
needed to reproduce this product bug.

## History and unchanged product intent

- `3abd6376`: added the empty-cycle fallback to prevent repeated reward popups.
- `47731756`: changed its threshold from three to **one**, intentionally limiting
  popup repetition. The threshold remains one in this change.
- `b6659b84`: added makeup-card-only scheduling and excluded that mode from the
  fallback; it did not add remote-session eligibility to empty-cycle accounting.

The bug is the unqualified empty-cycle fallback outside the batch: an empty
claimed list from a partial warehouse-only startup attempt is not evidence that
selected remote rewards were checked.

## Minimal fix and phase preservation

The normal `_run_batch` return moves after its existing finally. Immediately
after busy is cleared and the batch lock is released, the empty-cycle fallback
uses that batch's **actual captured remote `(session, generation)`**. It runs only
for an automatic, empty, still-current, nonclosed, still-looping, non-makeup batch
whose non-None remote identity still matches `_remote_session()`.

No outer approximate readiness capture, new result type, persistent field,
callback abstraction, helper, compatibility default, or retry policy is added.
The `_finish_batch` signature and its two existing calls remain unchanged.
Existing exceptions and early returns naturally bypass the new post-finally
normal path. In particular, makeup-only retains its existing early return and
throttle.

The original automatic claimed-result counter reset remains exactly in
`_claim_after_login`; manual claim does not newly execute that reset. Manual
pending work still calls the existing start_loop, with its existing counter
reset. Warehouse-only completion/failure, unknown-result fail-closed behavior,
closed/stop-generation boundaries and lock cleanup remain enforced.

The repository call-site audit found only `_claim_after_login` as the automatic
product caller of `_run_batch`, and public claim as its manual caller. No direct
automatic test/product consumer outside that scheduler was found. One existing
unknown-result test spies on `_run_batch` to assert it is not called. Its behavior
is unchanged. Internally, direct private automatic `_run_batch` now owns the
empty-cycle finalization, after resource release and before return; that private
responsibility migration is explicit, not a claimed unchanged private API.

### Callback/resource order

Moving idle completion into `_finish_batch` was considered but rejected because
it would notify while claim_busy and the batch lock were still held. Actual
callbacks can observe busy/reentrancy; current UI consumers persist settings or
emit notices, while user UI actions also inspect busy state.

The baseline and candidate both execute real on_loop_changed/on_message callbacks
and record:

```text
preference(False): busy=False, nonblocking lock acquisition succeeds
completion message: busy=False, nonblocking lock acquisition succeeds
```

Baseline evidence: `reward-readiness-callback-before.log`; candidate evidence is
in the focused/final related logs. The test acquires and releases the actual lock,
not a lock mock. Only the idle fallback's phase is being compared here: existing
explicit clean/failure notifications inside `_finish_batch` remain in their
original earlier phase. The final design preserves both phases.

## Tests and reuse

The original startup assertions remain. Its fixture is now initialized with
ready=False coherently; repeated partial polls must keep looping with idle zero,
make no remote claims, and avoid retrying the failed warehouse revision. A later
ready transition must check remote rewards and preserve the warehouse failure
result.

New deterministic properties execute real `_claim_after_login` and `_run_batch`:

- Repeated partial warehouse success/failure and remote-ready-next transitions.
- No-work polls followed by remote and warehouse readiness.
- Readiness/session/generation changes inside warehouse IO **before** the actual
  remote capture are positive complete-batch cases. The same changes during
  remote claim or popup cleanup invalidate empty-cycle completion.
- Stop/restart generation changes and closed state prevent the old batch's
  `_finish_batch` call and idle completion. A wrapping spy observes actual finish
  calls without replacing its result.
- Manual empty/claimed/pending cases preserve original counter behavior, using
  actual prior empty-cycle completion where needed.
- Makeup-only completion/throttle and unknown-result fail-closed behavior.
- Actual callback resource state and both removed-guard mutants.

The property example budgets are 20/12/20/12/12/8, with explicit transition
examples; finite domains may exhaust sooner. No real listener, transport, GUI,
game or reward request is started. Existing fixture IO mocks and a fake clock
are reused; scheduler/batch results are not mocked to manufacture success.

Two isolated in-memory mutants remove the final readiness predicate or session/
generation comparison. The same oracles fail for them. They are test sensitivity
checks, not replacements for replaying the actual old code.

No dependency change. Existing standard-library Event, Lock and scoped Mock
wraps/side_effect capabilities suffice; official documentation checked:
[threading](https://docs.python.org/3/library/threading.html),
[unittest.mock](https://docs.python.org/3/library/unittest.mock.html).

## Actual original method pair for independent replay

Under `.tmp/all-scope/reward-readiness/`:

- `rewards-before.py`: exact pre-edit full service file.
- `before-functions.py`: complete original `_run_batch` and `_claim_after_login`.
- `current-functions.py`: complete candidate versions of those same two methods.
- `replay_before_pair.py`: loads **both** original methods together, using current
  unchanged module globals/finish logic, into a fresh original guarded runner.

The actual-pair replay still fails the coherent startup regression (1 test,
exit 1), `reward-readiness-before-pair-replay.log`. It does not merely delete a
guard from the relocated candidate structure.

Method-pair SHA-256 values:

```text
before-functions.py  481f8b8f51a1dc14f5cf5db5431523d2f2bff5c47b338c12f5a9e1b67db56ad0
current-functions.py 38bb2432ba08552af83c63e36a84c3e110660660e7a213fcb719df58660e6736
```

## Exact commands and observed outcomes

Direct guarded runs use:

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
C:/Python313/python.exe tests/run_headless.py tests.test_reward_startup.RewardStartupTests.test_warehouse_failure_before_remote_initialization_does_not_prevent_later_claims
C:/Python313/python.exe .tmp/all-scope/remaining8/reward_probe.py
C:/Python313/python.exe tests/run_headless.py tests.test_rewards tests.test_unified_rewards tests.test_reward_startup tests.test_reward_loop_preferences tests.test_incremental_rewards
C:/Python313/python.exe tests/run_headless.py tests.test_reward_readiness_properties
C:/Python313/python.exe tests/run_headless.py tests.test_reward_readiness_properties.RewardReadinessProperties.test_idle_completion_callbacks_observe_released_resources
C:/Python313/python.exe tests/run_headless.py tests.test_reward_startup tests.test_reward_readiness_properties
C:/Python313/python.exe tools/dev_check.py related tests.test_rewards tests.test_unified_rewards tests.test_reward_startup tests.test_reward_loop_preferences tests.test_incremental_rewards tests.test_reward_readiness_properties --timeout 180
C:/Python313/python.exe .tmp/all-scope/reward-readiness/replay_before_pair.py
C:/Python313/python.exe -m py_compile src/macroflow/services/rewards.py tests/test_reward_startup.py tests/test_reward_readiness_properties.py
git diff --check -- src/macroflow/services/rewards.py tests/test_reward_startup.py tests/test_reward_readiness_properties.py
```

Outcomes, with logs in `.tmp/test-logs/`:

1. Original single: exit 1, 1 test/1 failure. Coherent diagnosis probe: exit 0,
   reproducing the same stop reason and missed later claims without listeners.
2. Baseline five modules: `reward-readiness-baseline.log`, exit 1, 80 tests,
   only the known startup failure. That bounded subprocess completed within its
   60-second cap. The outer console attempt to print its UTF-8 log hit a GBK emoji
   encoding error afterward; the original complete log was retained and read
   directly. No timeout or test failure was hidden or retried away.
3. New properties against old source: `reward-readiness-properties-red.log`,
   exit 1, 8 tests/3 failing properties (partial readiness, session drift, old
   generation completion). Callback-order baseline alone: exit 0, 1 test.
4. Candidate focused: `reward-readiness-focused.log`, exit 0, 15 tests,
   0.444 seconds. Original startup and new readiness/cleanup checks pass.
5. First related: `dev-check-related-1796302638469366200.json`, tests exit 1,
   119 tests/1 failure. The removed-readiness mutant unintentionally also edited
   the earlier makeup-only predicate, so it failed to reproduce the intended
   final-guard mutation. Restrict the mutation to the last predicate; product
   code was not changed to silence this test.
6. Final related: `dev-check-related-1796302684114424500.json`, imports/tests/
   compile all exit 0; 119 tests, no skips, 7.223 seconds inside the runner.
   Stage logs share the report prefix. Both mutants are caught.
7. Exact original-pair replay: exit 1, 1 test/1 startup failure, as expected.
8. Explicit py_compile and scoped diff check exit 0. Git's ordinary LF/CRLF
   notice for the startup test is not a diff-check error.

The coordinator's saved-image quiet interval was respected; no new tests were
started during that interval. All results above are offline correctness evidence,
not performance measurements or live reward verification.

## Limits and handoff

One confirmed product bug is fixed; the other seven selected fixture titles are
not mixed into this batch. No full-suite, real network/protocol/listener, GUI,
input/game, packaging or deployment check was run. The coordinator must arrange
fresh independent review of actual worktree changes and both full method pairs.
No independent approval or merge/commit is issued by this implementation report.
