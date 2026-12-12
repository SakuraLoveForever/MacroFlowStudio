# Interval Metadata Owner Imports Plan

> Execute only the assigned implementation or fresh independent-review phase. Do not recursively dispatch.

**Goal:** Avoid importing image/OCR/player dependencies just to read interval settings and metadata. Keep Python, existing constants/service APIs and full CLI registration.

**Baseline:** `e7963505` plus the preserved dirty working tree. Evidence `.tmp/perf-remaining-20261129/cli-interval-assess/assessment.md`: a one-file disposable variant measured five alternating complete `interval list` wall medians329.666→213.219ms, about35.3% less. Internal `_load_configs`96.189→7.193ms is not a whole-command13x result. Six fixture/error contracts and two first/warm matching probes passed. Two diagnostic setup failures and every raw sample remain retained; none changed production.

**Architecture/reuse:** Ordinary Python function-local imports in `services/interval_plugins.py`, only where `module_condition_matches` actually uses image, OCR or screen scaling. Keep SETTINGS_KEY, lightweight IntervalConditionPlugin, Decimal errors/type annotations and all class/functions at their current owner. No constant copy, lazy-export framework, package, cache or Rust. Official CPython 3.13 import FAQ supports this initialization optimization.

## Ownership

- Production only `src/macroflow/services/interval_plugins.py`.
- Existing tests `tests/test_interval_condition_scaling.py` and `tests/test_module_reference_audit.py`, only actual-owner mock lookup changes and relevant boundary checks.
- New test `tests/test_interval_metadata_imports.py`.
- Report `docs/interval-owner-imports-performance-2026-11-29.md` and this plan; coordinator owns coverage.
- A separate worker owns the two Win32 snapshot sources. Do not edit/revert their files or any other dirty source/tests. If broader mock consumers are found, report exact paths before expanding ownership.

## Gates

- [x] Capture original bytes/hashes and baseline relevant headless tests; statically scan all removed helper globals and their mock/real consumers, including ignored plugins.
- [x] Formal RED on real fresh-process full interval list using owned settings: complete empty/raw/invalid outputs/error codes unchanged, no unnecessary cv2/NumPy/MSS/player import. No wall-time threshold in tests. Do not prewarm the owner before the command.
- [x] Move only the three runtime-import groups; preserve non-import AST, public APIs/types, validation, scale math and actual matching first/warm behavior. Patch actual owner seams, never create=True/eager aliases or weaken assertions/skips.
- [x] Run broad relevant interval/CLI/module-reference/recognition/scaling/state tests with the existing headless runner, import checks, project compilation and scoped diff check. Attribute baseline failures exactly.
- [x] In an exclusive granted window, run five alternating complete fresh-process baseline/current pairs with identical source-loading/guards, original filename/resource paths and owned settings. Block real settings reads and service construction, preserve all samples, compare full stdout/stderr/error/type behavior and first-use fake IO. Internal13x is never a CLI claim.
- [ ] Freeze actual candidate/evidence; fresh reviewer PASS within three rounds and coordinator task-only commit. The two independent optimizations receive combined full regression before delivery, without hiding old failures.

## Restrictions

Use C:/Python313/python.exe, .tmp/dev-deps/.deps/src and original tests/run_headless.py. No GUI/application/widgets, capture, native input/hooks, actual game/account/network/user service/workflow/plugin start, dependency install, packaging, push or worker commit. Fully fake IO unit services and owned temporary fixtures are permitted. No real app/runner/plugin/module/template settings read in probes. Avoid plugin list because it can seed/update files. Logs `.tmp/test-logs/`; diagnostics `.tmp/perf-remaining-20261129/interval-owner-implementation/`.

Overall performance goal remains ACTIVE. A stage PASS is not whole-project completion.

## Implementation evidence ledger

- Baseline: 208 headless tests, one failure, one error, eight skipped. All raw
  output remains in `.tmp/test-logs/interval-owner-baseline.log`.
- TDD: two new tests/five fresh-process cases failed because heavy imports were
  present; `.tmp/test-logs/interval-owner-red.log`. Then five focused tests passed;
  `.tmp/test-logs/interval-owner-green.log`.
- Consumer audit found only the three assigned mock seams. No broader edit was
  needed. Hidden/ignored scans and AST/alias proof are retained under
  `.tmp/perf-remaining-20261129/interval-owner-implementation/`.
- Related: 336 tests, one failure, five errors, nine skipped. The two initial
  failures were observed before implementation; all four additional errors were
  reproduced with the preserved original owner. Exact names, causes, commands and
  raw evidence are in `docs/interval-owner-imports-performance-2026-11-29.md`.
  The checked gate records execution/attribution, not a passing full suite.
- Import Linter kept all three contracts. Separate source/test compilation and
  scoped diff checks exited 0. `dev_check related` correctly stopped after its
  test stage exit 1, so its own compile stage did not run.
- Production source is frozen at SHA-256
  `d206d825a480ab9674961bb0ae3d41e0a7b3f48ec2805e4afc29183d015c2bc4`.
  Baseline hash comparison shows only this stage's three existing files plus
  the other authorized worker's two sources changed; unrelated bytes remain.
- Exclusive production timing completed in the granted window: six CLI fixture
  contracts, two first/warm matching contracts, five alternating complete fresh
  CLI pairs and two independent traces; all 20 children had zero guard violations.
  Full process-wall medians were 316.946 to 214.798 ms, 32.229% lower; every
  sample is retained, and all 1,474 current Python hashes matched before/after.
  Both platform-worker sources were current and identical on both sides.
  Timing ownership was released immediately after the controller exited 0.
- Fresh review and coordinator integration remain pending. No worker commit,
  application launch or live workflow validation.

## Independent verification handoff

Fresh round-one related selection: 336 tests, one failure/five errors/nine skips;
the same six identities reproduced with the frozen original owner and owned
stores. Forty extra boundary comparisons, three import contracts and compilation
of 419 files passed. Independent complete CLI five-pair medians were 310.3976 to
223.9079 ms (27.8642% lower), all 18 children exit 0 / guard violations 0;
single matching-process latency is not claimed improved.

Combined full: 8,827 tests, 64 failures/151 errors/278 skips, exit 1. The old 213
identities remain plus two newly observed playback-thread assertions. Natural
paired narrow tests pass, while the same owned exit-delay fixture reproduces
the original sites on both versions. This proves a frozen-before lifecycle
window, not the exact original full-run scheduler cause. Candidate-modified
functions were uncalled in the profiled probes, and all source/test hashes held.
No playback fix or assertion edit is included. See `next-batch/regression/report.md`.
Final independent verdict/hash audit includes this metadata and is pending;
production/tests remain frozen and the overall goal stays ACTIVE.
