# Warehouse bulk cache persistence — 2026-11-29

## Scope and implementation

Baseline: `96ed8822` (`private-work`). Production change is restricted to `src/macroflow/execution/warehouse_protocol.py`. No service, cache schema, RPC, account/session gate, dependency, UI or navigation change.

`callbackUpdateStorages` previously called `_upsert` and copied/serialized/replaced the complete cache once per row, including unchanged rows, while holding the inventory Condition. The existing two-row warehouse fixture exercises this path; larger batch sizes below are synthetic and are not an observed traffic-frequency distribution.

The implementation retains whole-batch `_bean` validation and the original per-row item, sequence and pending-confirmation updates. It skips only each row's persistence and publishes once after a nonempty successful batch. A pending contradiction still mutates the failed live row and advances its sequence before the existing invalidation. If there was a successful prefix, the error path copies the root map once, restores/removes only the failed ID in that owned map, and publishes the last valid prefix. It does not roll back live items, sequence or the external old-pending reference. An empty prefix map is a valid override, not an instruction to use live items.

Single login/add/delete keep immediate persistence. Empty batches make no write. `_persist` remains ready-gated, copies each published row for callback ownership, ignores only `OSError`, and retains the outer receive handler's existing ValueError/KeyError/TypeError invalidation policy. There is no global batching flag, debounce, asynchronous worker, compatibility layer or new persistence framework.

Reuse: the original `WarehouseService._persist` and `write_cache`, standard-library JSON and existing `threading.Condition`. Official references: [Python 3.13 JSON](https://docs.python.org/3.13/library/json.html) and [Condition objects](https://docs.python.org/3.13/library/threading.html#condition-objects). A new serializer or native/Rust component would not remove the repeated full-cache IO; moving publication to the existing message boundary does.

## Persistence and error boundary

This is not a transactional rollback of inventory. Invalid `_bean` input anywhere in a batch still prevents all row mutations and writes; a pending contradiction is different and preserves the existing mutated failed row and invalidate state.

Cache checkpoint granularity changes. A process crash during a message can leave the previous complete-message cache, instead of a per-row prefix. A handled pending contradiction publishes the last valid prefix. Existing writes are best-effort `write_text` plus `replace`, not an fsync/durability guarantee.

Both source production callbacks use the original cache writer with validated scalar beans: `WarehouseService._persist` supplies the validated inventory account UID, while the Tk `WarehousePlugin.persist` supplies no UID. Static caller inspection found these two persistence callbacks plus a nonpersisting `HomelandChestClient` inventory. Artificial non-OSError callbacks retain exception category/propagation policy but not the old per-row failure position: with two rows, a callback that always raises RuntimeError/ValueError/KeyError/TypeError now sees both rows already applied, rather than just the first. This difference is measured and accepted as a publication-boundary change, not described as full callback-failure state equivalence. Single-row artificial failures remain state/error/cache equivalent. Uniform OSError failures keep state/cache equivalent while write attempts fall from N to one. A transient error injected at a particular old write number can also leave different cached contents; fewer external writes cannot preserve every old IO-failure checkpoint. No simulator or fallback for arbitrary future callbacks was added.

## TDD and correctness evidence

Temporary evidence directory: `.tmp/perf-remaining-20261129/warehouse-batch-implementation/`. Initial production file SHA-256: `8AEA743A61D0ACD649F9103A1A220FD67AF8A4884179C485DEA4F3BE1CE4E33E`.

- `perf-remaining-warehouse-impl-red.log`: expected failures `2 != 1` and `8 != 1` before changing production code.
- `perf-remaining-warehouse-impl-green-initial.log`: the first bulk publication test passes after minimal suppression/final publication.
- `perf-remaining-warehouse-impl-prefix-red.log`: two valid-prefix tests fail before prefix support (`[]` versus the expected prefix publication).
- `perf-remaining-warehouse-impl-prefix-green.log`: all three tests pass after prefix implementation.
- `perf-remaining-warehouse-impl-green-final.log`: eight maintained unittest methods pass, including parameterized boundary cases.
- `baseline-contracts.json`: actual source loaded with `git show 96ed8822:src/macroflow/execution/warehouse_protocol.py`, not an assumed baseline. Seventeen bulk cases compare complete snapshots (including stock), live items, update_seq, revision, pending, external old-pending reference, uncertainty, escaped error and exact real-cache bytes. Five single-entry cases additionally compare write counts. Ten callback-error cases explicitly record the boundary above. `tk-callback-contracts.json` additionally compares all seventeen bulk cases through the exact Tk callback function AST compiled from its source, with real temporary cache writes, without importing or constructing the Tk UI.

Covered bulk cases: normal, empty, unchanged, duplicate IDs, malformed later row, not ready, pending contradiction first/middle/last (and ignored tail), successful confirmation then contradiction, deletion then contradiction, failed new ID, valid empty prefix, nested gifts, type-3 stock aggregation/tid replacement, scalar normalization, UTF-8 captured text, lexical ID ordering and expiry retention. Cache ownership tests cover both retaining a previous publication across later live mutation and a callback mutating its own row list. A synthetic `open_all` callback confirms and drains a nested gift without real requests.

The initial evidence script ran all assertions but failed while serializing a Python set to JSON. That tooling-only failure is retained in `perf-remaining-warehouse-impl-contracts.log`; adding JSON `default=list` fixed serialization. The final 17-case run is `perf-remaining-warehouse-impl-contracts-v3.log`. No production behavior or test expectation was changed for that failure.

## Commands and observed checks

PowerShell environment:

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
```

```powershell
C:/Python313/python.exe tests/run_headless.py tests.test_warehouse_batch_persistence
# Final: 8 tests, OK, exit 0.
C:/Python313/python.exe tools/dev_check.py related tests.test_warehouse_batch_persistence tests.test_warehouse_protocol tests.test_warehouse_account_cache tests.test_warehouse_late_attach tests.test_warehouse_recursive tests.test_warehouse_reward_cleanup tests.test_incremental_rewards tests.test_homeland_chest tests.test_core_upgrade tests.test_role_outfit --timeout 180
# imports exit 0; 151 tests OK, exit 0; compile exit 0.
C:/Python313/python.exe -m py_compile src/macroflow/execution/warehouse_protocol.py tests/test_warehouse_batch_persistence.py
# exit 0.
git diff --check -- src/macroflow/execution/warehouse_protocol.py
# exit 0.
C:/Python313/python.exe .tmp/perf-remaining-20261129/warehouse-batch-implementation/verify_and_bench.py
# 17 bulk, 10 callback-error and 5 single-entry comparisons; exit 0.
```

All logs live under `.tmp/test-logs/`; the development-check report is `dev-check-related-1795936709155588600.json`. Imports, tests and compile raw logs share that stem. The final extra schema/expiry case was followed by the eight-method run and exact Git comparison above.

No live game/account/network, window creation, screenshot, input, packet capture, dependency installation, packaging, push or complete-project success claim. Existing service-oriented tests use fake/patched bridges and IO. The coordinator already ran the whole repository suite at the baseline; this phase runs the agreed related suite rather than repeating known unrelated failures. Independent acceptance and task-only commit belong to the coordinator; the overall performance goal remains ACTIVE.

## Performance measurements

The coordinator granted an exclusive timing window; no other team test or CPU-heavy task ran during the measurements. Command:

```powershell
C:/Python313/python.exe .tmp/perf-remaining-20261129/warehouse-batch-implementation/verify_and_bench.py --benchmark
# exit 0; 56 alternating baseline/current pairs, 8 separately instrumented count groups.
C:/Python313/python.exe .tmp/perf-remaining-20261129/warehouse-batch-implementation/verify_tk_callback.py
# exit 0; 17 Tk callback AST state/cache comparisons; no UI import/construction.
```

Each sample starts from an identical synthetic 3268-row inventory, constructs the state/message and writes its initial cache before the timer, then times the complete `WarehouseInventory.receive` → original `WarehouseService._persist` → original `write_cache` with a temporary destination. Real JSON serialization, UTF-8 write and `replace` are inside the timer. Frame decoding, service construction, initial setup and result comparisons are outside it. Stock clock is fixed only to make state and cache bytes comparable; `perf_counter_ns` and real IO are not mocked. Seven pairs per condition alternate execution order. Each pair asserts complete state, escaped-error and exact cache-byte equality after timing. This is message/cache-path evidence, not live-game latency or a throughput/traffic-frequency claim.

Median receive and Condition-held duration in milliseconds:

| Rows | Change | Baseline receive | Current receive | Speedup | Baseline lock | Current lock |
| ---: | :--- | ---: | ---: | ---: | ---: | ---: |
| 1 | changed | 4.895 | 3.790 | 1.29x | 4.872 | 3.762 |
| 2 | changed | 8.262 | 4.048 | 2.04x | 8.249 | 4.025 |
| 8 | changed | 30.033 | 3.855 | 7.79x | 30.022 | 3.843 |
| 64 | changed | 274.513 | 5.046 | 54.41x | 274.496 | 5.015 |
| 1 | unchanged | 5.507 | 5.542 | 0.99x | 5.491 | 5.528 |
| 2 | unchanged | 11.152 | 4.746 | 2.35x | 11.138 | 4.737 |
| 8 | unchanged | 42.362 | 6.428 | 6.59x | 42.351 | 6.408 |
| 64 | unchanged | 338.649 | 5.563 | 60.88x | 338.635 | 5.551 |

One unchanged row increased by 0.035 ms (0.63%) in median; changed-one-row median decreased. The one-row ranges overlap substantially: changed baseline/current 3.284–5.364 / 3.329–5.223 ms; unchanged 4.996–6.464 / 2.884–6.439 ms. No material one-row regression was observed, and no stable one-row speedup is claimed. Filesystem timing is noisy; raw samples are retained rather than replacing them with best samples. Multi-row improvement is large in both modes.

Count instrumentation runs separately from these timing samples. For either changed or unchanged batches, measured writer calls at 1/2/8/64 rows are respectively 1/2/8/64 before and 1/1/1/1 after. Published owned-row counts are 3268/6536/26144/209152 before and 3268 each after. These row-copy counts are derived from actual callback list lengths and the existing `_persist` row-copy comprehension, not an independent interception of every Python `dict` allocation. Every instrumented write observes the Condition owned; this patch shortens lock hold by eliminating repeated IO, not by moving cache writes outside the lock.

Raw data: `benchmark-raw.json`, including all 56 pairs, execution order, receive/lock timings, and separate write/copy-count groups. Log: `.tmp/test-logs/perf-remaining-warehouse-impl-benchmark.log`. Correctness artifacts retain complete state and actual cache bytes in `baseline-contracts.json` and `tk-callback-contracts.json`. All source/tests/docs and raw evidence are listed with SHA-256 in `freeze-manifest.json`; its own digest is recorded separately. Source/tests are frozen for independent review; no implementation self-approval or commit is performed by this phase.


## Independent acceptance

The fresh reviewer accepted this five-file candidate with PASS. Production source SHA-256 is `ed4a68f0e18eb647baa82eb2fa5ad3353b180170965b01f6ce52d1431179b043`; the maintained test SHA is `e73ba3be1fbeb4dc13ee0876cd9c06154d9758f1c86104ed5ba0243fc78f88f6`. Independent imports/compile and 151 related tests passed. Seven hundred randomized service/Tk callback cases with real temporary IO and forty additional envelope/single/account/error comparisons passed, including notification counts and retained old-pending references. The coordinator separately reran all eight new test methods successfully.

The independent first 24 alternating timing pairs measured multi-row gains of 2.07–64.44x, but their three-pair one-row medians were 13–15% worse. Those adverse samples remain recorded. An additional 31 pairs per one-row condition measured changed 3.2181→3.2085 ms and unchanged 3.1612→3.1931 ms, with overlapping ranges and inconsistent paired direction. Separate complete receive/owned-copy/service-to-patched-sink samples likewise showed no stable material regression. The follow-up supports the one-row acceptance gate; it does not erase the first samples or assert a one-row speedup.

Report and raw evidence: `.tmp/perf-remaining-20261129/warehouse-batch-review1/REPORT.md`, `independent-timing.json`, and `one-row-followup.json`. This PASS applies only to this local change and its documented cache-publication tradeoff. The whole-project suite still has the known baseline failures listed in the coverage ledger; the overall performance goal remains ACTIVE. Task-only commit is the next coordinator action, with no push or packaging.
