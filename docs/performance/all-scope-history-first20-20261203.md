# Historical bug candidates: first 20 reviewed; three measured properties

## Scope and provenance

- Initial inventory contains **584 keyword-selected commit candidates**, not an exhaustive bug denominator. This batch reviewed **20** actual bodies/diffs/parent versions; **564** remain unreviewed by this batch.
- The **16** temporarily excluded to avoid duplicate report mentions remain in that 564; mapping completeness still needs verification. New commits stay outside the initial denominator; keyword misses remain open.
- [Machine ledger](all-scope-history-first20-20261203.json) preserves full commit/parent/body, classifications, subissues, source hashes/pointers, raw-diff SHA and reproducible Git commands, **63 existing selectors**, premises and replay/asset limits.
- One commit can contain multiple bugs, features, performance or contract changes. Three tested subissues do **not** close three whole commits; the other **17** have no historical replay in this task.
- Existing example assertions remain unchanged. Existing seeded graph/aim differential tests are generated checks without Hypothesis shrinking; the room-entry cancellation property does not prove room reuse. Retired business scripts remain retired.

## Twenty commit-level reviews

| Commit | Actual issue / contract distinction | Historical replay here |
|---|---|---|
| `3aa2506c` | Collapse category defaults: UX contract change, not independent old logic-bug evidence. | Not run; ledger prerequisites/plan only |
| `0a258bb9` | Defer event-filter registration until constructor fields exist. | Not run; ledger prerequisites/plan only |
| `bf924b36` | Headless Qt env/argv and native process boundaries; environment work delegated separately. | Not run; ledger prerequisites/plan only |
| `b095d34a` | Captured worker and shared completion deadline (measured here). | Specified subissue RED |
| `81735f4e` | Directory/dependency short circuits plus decoder isolation/cache/cancel publication race. | Not run; ledger prerequisites/plan only |
| `aa98fc41` | Volatile operation/catalog/journal/detach issues plus logging feature; only operation snapshot measured. | Specified subissue RED |
| `bb80f641` | Retain bridge identity while detach is pending; preserve stop/error handling. | Not run; ledger prerequisites/plan only |
| `38e3f109` | Server arena floor/reset/context confirmation; RPC extension distinguished. | Not run; ledger prerequisites/plan only |
| `78df660f` | Vertical yaw bug measured; heap routing performance and math dedup distinguished. | Specified subissue RED |
| `c9ebb551` | Avoid duplicate hold_fire on an already-used fresh sample. | Not run; ledger prerequisites/plan only |
| `fae8fba2` | Continuous-fire lease and turn-confirmation fence across target transitions. | Not run; ledger prerequisites/plan only |
| `a1c7f950` | Circle toggle/temporary preview contract; no persisted target mutation. | Not run; ledger prerequisites/plan only |
| `954ad304` | Headless game-process guard plus exact scaling-warning matching. | Not run; ledger prerequisites/plan only |
| `7714db43` | Retire implicit adventure-entry contract; exclude pause time from protocol budget. | Not run; ledger prerequisites/plan only |
| `1b68e0c9` | Natural engine bytes/home confirmation/error propagation; default entry later retired. | Not run; ledger prerequisites/plan only |
| `f58a1cfd` | Cursor-unlocked transient probe yields and releases the same input channel. | Not run; ledger prerequisites/plan only |
| `0623ac1e` | Explicit native background input independent of global preference; missing channel stops. | Not run; ledger prerequisites/plan only |
| `2c82fae7` | Create/reuse room delegation; existing cancellation property is partial, not reuse proof. | Not run; ledger prerequisites/plan only |
| `db09c6bc` | No-endpoint ordered preview extension, not independently proven old algorithm bug. | Not run; ledger prerequisites/plan only |
| `ef19ebe9` | 50 to 200ms default-only config change in retired script; no current owner restored. | Not run; ledger prerequisites/plan only |

## Implemented actual-owner properties

All three reuse installed Hypothesis (`given`/`example`/bounded strategies), `settings(max_examples=120, deadline=None, derandomize=True)`. New properties use no real worker/thread/sleep/network/native/GUI. Formal tests contain no Git calls.

### `b095d34a` — `tests.test_playback_wait_lifecycle.PlaybackWaitLifecycleTests.test_b095d34a_successful_event_uses_entry_worker_and_one_budget`

- Actual owner: `PlaybackService.wait`. Captured entry worker completion and single deadline remainder only; successful-Event domain. Existing finite failed-Event/stop tests remain intact.
- Generated premise/domain: successful Event; none/self/external entry; timeout None or 0..10 in 1/8 units; elapsed 0..20 in 1/8 units; alive-after-join, takeover and stop booleans.
- Real parent `9ffb0435` function reloaded only in scratch with the same fakes. Minimal counterexample: `worker_kind=external, timeout=0, elapsed=0, alive_after_join=True, takeover=False, stopped=False`; observed `(True, [], []) instead of (False, [0.0], [])`. **1 test / 1 FAIL / exit 1**, not a dependency/signature failure.
- Current source: `tests/test_playback_wait_lifecycle.py:74`. RED log: `.tmp/test-logs/all-scope-history-properties-parent-OldWait-final.log`.
- Additional isolated current-function mutants: reuse original timeout instead of remainder; read `_thread` after the Event. Each **1 test / 1 FAIL / exit 1**, caught by explicit budget/takeover examples. None/self/alive/stopped branches and existing failed-Event examples retained.

### `aa98fc41` — `tests.test_collection_client.CollectionPendingSnapshotProperties.test_aa98fc41_pending_snapshot_reads_operation_once_before_clear_or_replace`

- Actual owner: `CollectionVouchersClient.pending_operations`, `CollectionVouchersClient.blocked_items`, `CollectionVouchersService._journal`, `CollectionVouchersClient._result_event`, `_LobbyAccountConfirmation.ready`. Only pending_operations volatile attribute snapshot subbug, not catalog/journal/detach/logging subissues. Minimal dict id payload: this owner only returns references and does not validate operation schemas.
- Generated premise/domain: operation absent/present; field becomes None/replacement/same immediately after load; unchanged captured dictionaries; 0..8 unique blocked ids 0..100.
- Real parent `bb80f641` function reloaded only in scratch with the same fakes. Minimal counterexample: `present=True, transition=clear, blocked_ids=[]`; observed `([None], 2 reads) instead of ([captured operation], 1 read)`. **1 test / 1 FAIL / exit 1**, not a dependency/signature failure.
- Current source: `tests/test_collection_client.py:649`. RED log: `.tmp/test-logs/all-scope-history-properties-parent-OldPending.log`.

### `78df660f` — `tests.test_motion_hotpaths.AimMathHotPathTests.test_78df660f_vertical_noncoincident_target_preserves_yaw`

- Actual owner: `aim_error`, `_shortest_walk`. Strictly vertical noncoincident aim only; coincident legacy example preserved. No float extremes or all routing equivalence proof.
- Generated premise/domain: exact integer camera components -10000..10000; nonzero signed dz -10000..10000; yaw -180..180; pitch -89..89.
- Real parent `739767ae` function reloaded only in scratch with the same fakes. Minimal counterexample: `camera=(0,0,0), yaw=1, pitch=0, dz=1`; observed `(-1.0, 90.0) instead of (0, 90)`. **1 test / 1 FAIL / exit 1**, not a dependency/signature failure.
- Current source: `tests/test_motion_hotpaths.py:76`. RED log: `.tmp/test-logs/all-scope-history-properties-parent-OldAim.log`.

## Commands and observed verification

PowerShell environment: `$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"`; `$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"`. For RED probes, prepend `$PWD/.tmp/all-scope/history-properties` to PYTHONPATH.

| Command / scope | Observed | Evidence |
|---|---|---|
| `C:/Python313/python.exe tests/run_headless.py tests.test_playback_wait_lifecycle tests.test_collection_client tests.test_motion_hotpaths` before additions | 58 OK, 0 skip | `.tmp/test-logs/all-scope-history-properties-baseline.log` |
| Same direct command after additions | 61 OK, 0 skip | `.tmp/test-logs/all-scope-history-properties-green.log` (before two extra explicit wait examples) |
| `C:/Python313/python.exe tests/run_headless.py history_probe.OldWait.test_b095d34a_successful_event_uses_entry_worker_and_one_budget` | 1 FAIL, exit 1 | `all-scope-history-properties-parent-OldWait.log` and `...-OldWait-final.log`; both preserved |
| Same runner: `history_probe.OldPending.test_aa98fc41_pending_snapshot_reads_operation_once_before_clear_or_replace` | 1 FAIL, exit 1 | `.tmp/test-logs/all-scope-history-properties-parent-OldPending.log` |
| Same runner: `history_probe.OldAim.test_78df660f_vertical_noncoincident_target_preserves_yaw` | 1 FAIL, exit 1 | `.tmp/test-logs/all-scope-history-properties-parent-OldAim.log` |
| Same runner: `history_probe.FreshBudget.test_b095d34a_successful_event_uses_entry_worker_and_one_budget` and `history_probe.LateCapture.test_b095d34a_successful_event_uses_entry_worker_and_one_budget` separately | each 1 FAIL, exit 1 | `.tmp/test-logs/all-scope-history-properties-mutant-{FreshBudget,LateCapture}.log` |
| `C:/Python313/python.exe tools/dev_check.py related tests.test_playback_wait_lifecycle tests.test_collection_client tests.test_motion_hotpaths` final candidate | 90 OK, 0 skip; imports/tests/compile exit 0/0/0 | `.tmp/test-logs/dev-check-related-1796299815582045300.json` |
| Explicit owned-file `py_compile` + static ledger/hash check + `git diff --check` | See freeze evidence below | `.tmp/test-logs/all-scope-history-properties-static.log` |

- Existing collection-module threads/timer use injected fake bridge/warehouse/services, temporary logs, synchronization and complete joins; inspected before running the complete modules. No live transport was opened.
- Original 38 dirty Python hashes remain unchanged. No product owner changed (including dirty motion geometry); test diffs are additive only. No skip/deletion/loosened assertion or new dependency.
- Official reuse references: [Hypothesis API](https://hypothesis.readthedocs.io/en/latest/reference/api.html#hypothesis.given), [stdlib mock](https://docs.python.org/3.13/library/unittest.mock.html#unittest.mock.Mock), [monotonic clock](https://docs.python.org/3.13/library/time.html#time.monotonic). Existing fakes suffice; no library replacement.
- Not run: other 17 historical replays, remaining 564 candidates, full suite, live UI/game/protocol/input, builds. No formal proof, whole-app speedup, all-bugs or all-invariants completion claim. Parent owns independent acceptance and commit.

## Freeze evidence

Owned test SHA-256 values and owner snapshots are in the JSON; initial read-only JSON provenance and probe SHA are retained. Machine ledger SHA-256: `c260e6a65574558413968166e818983bf16f0c39ebf349f6ce574b4a608589df`. Static checks and frozen-file hashes are additionally recorded in `.tmp/all-scope/history-properties/freeze.json`.
