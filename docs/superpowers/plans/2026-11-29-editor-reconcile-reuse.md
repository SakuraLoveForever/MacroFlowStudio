# Editor reconciliation validated-result reuse

## Scope

Adopt only the approved `source_actions.py` temporary candidate (`39312508a3a2cfc18bf13e34bf9f742d19e897dbe781af870eed7b62908ae3e9`). No Session/buffer/UI/Rust/cache/API changes. Preserve public signatures, return types, error ordering, full AST compilation/strict zip/spans, metadata, labels, source ownership and latest references. Keep reconciliation's final fresh validation and Session's final parse; do not add final validation to public logic replacement.

Owned maintained files: `src/macroflow/services/source_actions.py`, `tests/test_source_action_reconcile_performance.py`, this plan, `docs/editor-reconcile-performance-2026-11-29.md`, and `docs/performance-coverage.md`. Keep unrelated dirty files and real Git index unchanged. No staging, commit, push, build, install or GUI execution by implementer.

## Steps and acceptance

1. Freeze current sources/tests and ownership. Add maintained tests at the real public Session/parser boundary. Run them on unchanged source: expect the real one-action Session callback to fail a four-complete-plan-load budget (before performs seven), not because a private helper is missing. Run the coordinator's ten related modules on the same before source and retain every failure.
2. Copy the exact approved candidate. Run new tests green and `tools/dev_check.py related` with all ten modules plus the new module. If existing failures stop later stages, execute imports/compile separately and record real outcomes. Reproduce every relevant existing failure with the exact frozen old source at the same module origin; do not weaken tests.
3. Prepare a copy of the reviewed guarded callback harness under `.tmp/perf-remaining-20261129/editor-reconcile-implementation/`. Before injects frozen old source; current uses the real production loader. Both retain real module origin/file/BASE_DIR. Freeze complete manifests and show root the minimal harness diff/hashes. Await exclusive approval before contracts, then separate approval before five alternating fresh-child timing pairs (13 cases, loops2/batches3). Retain all controls and adverse samples.
4. Freeze sources/tests, await root's full-suite approval, then run full once through the unchanged headless runner. Compare failure/error identity **and multiplicity** against the exact latest 8,835-test baseline; investigate newly appearing/missing identities rather than relying on totals or generic old-failure labels. Poll the same live session on observation timeout.
5. Document only verified outcomes. Keep performance coverage/overall objective ACTIVE; trace NoGo and unmeasured rendering/remaining modules stay explicit. Submit exact five-file hashes/diff, ownership, commands/results and remaining gaps to root for a fresh independent reviewer. No self-approval.

## Evidence and limits

Use the existing complete parser and Python standard library; official AST documentation was checked during the approved spike: https://docs.python.org/3.13/library/ast.html . No dependency addition. The spike's synthetic changed100 pure callback measured 19.88025 to 11.94310 ms, but is not formal production acceptance or actual UI latency. Its current `摸金战场.py` control was slower in five pairs, including a 0.1463 ms adverse pair; retain these observations and do not claim ordinary source editing improves.

Temporary diagnostics belong only to `.tmp/perf-remaining-20261129/editor-reconcile-implementation/`, logs to `.tmp/test-logs/editor-reconcile-implementation-*` or unchanged dev-check-generated logs. No synthetic document execution in callback probes; original headless guards remain installed. Full suite remains non-green; independent acceptance is coordinator-owned and recorded in `.tmp/perf-remaining-20261129/editor-reconcile-review1/REPORT.md`.


## Implementation evidence and handoff status

Production exact candidate and 13 maintained tests are frozen. Real before RED is 7 complete plan loads versus budget4, current GREEN; related before/current133 both1fail3err with exact four trace/assert bodies. Dev-related171 retains the same failures; imports0 and separate compile0. Two reviewed new-test assertions pin public logic replacement's one AST parse and scoped second-action value preservation.

Formal current-loader A/B contracts32/93/64 and five 13-case pairs completed under exclusive grants, every child exit0/guard0/hash stable. Synthetic changed100 medians20.24335→12.40005ms, snapshots3 unchanged. Every adverse control and the prior spike's slower real-source samples remain documented.

Coordinator-authorized full completed once:8848/62fail151err278skip, imports0; driver stopped before compile, then separate compile0. Baseline comparison retains213 old failure/error identities and occurrences, adds0, and misses2 prior lifecycle FAIL occurrences without claiming fixes. Five raw diagnostic-text differences are explicitly retained/canonicalized; whole suite remains non-green. Actual commands/logs and constraints are in the performance report and owned evidence. Final independent review and acceptance are coordinator-owned; implementation handoff is not a PASS verdict, and implementer does not stage/commit.


Final fixture-only follow-up: mock the reference unit's exact `storage.load_app_settings` owner to `{}`; no production/assertion/existing-test change. New13 before RED/current GREEN and related171 exact-old-failure parity were rerun. Earlier A/B source is identical but test-setup inventory is prior version; original evidence stays frozen. Root specifically authorized one second final full for this fixture correction; it is terminal8848/62fail151err278skip,331.548s (stage334.300s), imports0 and actual separate compile0. Exact baseline comparison remains0new/213retained/2oldFAIL absent; same5raw diagnostic differences, no claimed lifecycle fixes. Latest five-file freeze is now ready for coordinator fresh independent review. No further scope expansion or application/test execution by implementer.


本报告记录实现交接；本阶段最终签收以 `.tmp/perf-remaining-20261129/editor-reconcile-review1/REPORT.md` 为准，总目标仍ACTIVE。
