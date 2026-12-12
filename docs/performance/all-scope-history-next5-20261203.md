# Historical next5: review2 candidate / 11 generated properties

## Scope

- Same five allocated subissues, not new history candidates. Original163 methods plus review1 six and review2 five =174 module tests. Original163 and review1 six function ASTs preserved; no product/UI change, weakened assertion, skip or deletion.
- Initial584 are keyword candidates, not all bugs. First20 ledger unchanged;564 others include16 temporary exclusions. Twelve of this17-item follow-up pool remain untouched; multi-issue commits retain other gaps. No whole commit/global goal complete.
- Reuse existing [Hypothesis](https://hypothesis.readthedocs.io/en/latest/tutorial/settings.html) and [stdlib mock](https://docs.python.org/3.13/library/unittest.mock.html); no dependencies installed. max_examples80..150,derandomize=True,deadline=None. Sampling is not formal proof.

## Review1 FAIL / preserved MISS

- Formal review1 FAIL: bb80 omitted generated later-retry/checkpoint/body context;38e omitted generation/prepare-reset;954 only prefixed near-misses. Old report overclaimed proposed domains. Added real-owner properties, not a narrower promise.
- Reviewer `review-history-next5-gap.log` and replay `all-scope-history-next5-r2-gap-before.log`: old fullmatch-to-match property passed (MISS), but valid150% body + UNRELATED EXIT CONFIRMATION changed False/empty to True/text. No window action executed.
- Separate-process old-property MISSes for NoCheckpoint,SwallowBody,SkipReset,IgnoreGeneration,SuffixMatch: each1OK, `all-scope-history-next5-r2-miss-*-before.log`. These old properties are unchanged; new ones catch mutations. R1 seven-file hashes/snapshots retained in `.tmp/all-scope/history-next5/review1/`.

## Actual bounded domains and owner premises

### `2c82fae7` / `tests/test_autoroute_active_battle.py`

- Generated domain: Valid adventure modes 1/2/3 and catalog-selected difficulties, bounded valid password, active/absent/unconfirmed battle, valid/wrong map/difficulty/initialization, source_globals absent/present. Do not generate invalid room schemas or add optional camp to historical replay (parent signature lacks it).
- Invariant: Central create-versus-reuse decision, not duplicate 61a6 cancellation coverage. Helper delegates room metadata to parent; validated active battle causes zero create; absent battle creates exactly once before binding; wrong/unconfirmed map/difficulty/GameInit never binds an IO owner.
- Real owner / fake boundary: Reuse real ScriptContext with in-memory strict send/recv connection and real _CreatedChallenge state. For parent admission run actual run_native_autoroute and actual native_adventure_process; patch only program loader, host battle_pids/initialized_battle_launch probes, create RPC boundary and native execution/binding boundary. All fake objects explicitly expose required fields. Do not patch battle decision, room normalization, source argument forwarding or native_adventure_process.
- Selectors: `tests.test_autoroute_active_battle.ActiveAutorouteBattleTests.test_2c82fae7_helper_delegates_room_without_child_creation` :35; `tests.test_autoroute_active_battle.ActiveAutorouteBattleTests.test_2c82fae7_parent_reuses_only_confirmed_battle_before_binding` :54
- True parent observed: mode=1,option_index=0,password=''; parent sends 2 requests (create action difficulty1014, then run without room), instead of one room-bearing run; FAILED (failures=1).
- Limit: Helper historical RED alone does not prove current parent reuse/matching gate: both generated current admission checks and gate mutant needed.

### `bb80f641` / `tests/test_ssjj_create_room_cli.py`

- Generated domain: Three generated methods: original common no-keyword pending0..8; checkpoint pending1..8, completed retries0..7 clamped to a pending retry, pause0..100sec in quarter units, pause/outer-stop/PlaybackStopped; actual room context pending0..6, success/ValueError/PlaybackStopped/InterruptedError bodies, hard cleanup error yes/no, checkpoint none/pause/cancel, bridge diagnostic yes/no.
- Invariant: One captured retiring bridge, no reconnect/replacement close, no successful handoff until its detach succeeds; outer stop survives client.close replacing/signaling its own stop Event. Fatal/cancel paths preserve identity.
- Real owner / fake boundary: Reuse real PassiveSeasonWeeklyClient/SeasonWeeklyClient.close with fake bridge.close finite transcript and Events without threads. Actual _close_client/_room_connection, fake _connect only when exercising context manager, desktop_key_down=False or explicit fake F12 state. No native retirement sessions, network, real process or Thread. Review2 context method asserts injected _connect exactly once and forbidden lobby_pid host discovery zero times before semantic outcome checks. Real error-body cleanup receives no checkpoint; documented stop+bridge-error wrapping preserves original cause.
- Selectors: `tests.test_ssjj_create_room_cli.RoomDetachHandoffTests.test_bb80f641_checkpoints_pause_or_cancel_after_bounded_retries` :1341; `tests.test_ssjj_create_room_cli.RoomDetachHandoffTests.test_bb80f641_room_context_preserves_body_identity_and_cleanup_order` :1392; `tests.test_ssjj_create_room_cli.RoomDetachHandoffTests.test_bb80f641_pending_detach_keeps_bridge_and_outer_stop_identity` :1454
- True parent observed: pending=1,outcome=stop; actual LobbyDetachPending escapes instead of honoring original outer stop with InterruptedError; success explicit case also fails with same leaked exception; FAILED (errors=1).
- Limit: Do not claim bridge runtime/native callback retirement verified by pure fake transcript; that remains external/integration validation.

### `f58a1cfd` / `tests/test_native_cursor_unlock.py`

- Generated domain: Bounded locked/unlocked sequences, initial nearby failure counter 0..MEMORY_READ_ATTEMPTS-1; valid live actor/map/session with an explicit process channel; chosen fatal error or release error at a bounded position. Do not weaken fatal/stop into no-enemy.
- Invariant: Typed cursor-unlocked exception yields None and releases bound channel exactly once; next locked valid frame recovers. Setup remains unchanged, cursor transitions do not consume memory-failure budget, fatal/release errors escape unchanged.
- Real owner / fake boundary: Reuse existing real _BattleSession.__new__ fixture with real aim_frame -> input_guard -> _input_guard_once; replace only _int/native frame acquisition, desktop key/input dispatcher boundaries and sleep with forbid spy. Do not patch input_guard/nearby_frame/_private_input. Only call nearby_frame in new property, not Runtime.run. Reset cursor/counters/channel calls/Events/F12 and setup per Hypothesis draw (setUp runs once per method).
- Selectors: `tests.test_native_cursor_unlock.NativeCursorUnlockTests.test_f58a1cfd_cursor_transitions_yield_without_spending_read_budget` :30
- True parent observed: unlocked=[True],failures=0,terminal=none; actual _CursorUnlocked escapes with no bound-channel release; FAILED (errors=1).
- Limit: Do not extend to every unlocked/missing channel case; missing background channel remains a hard stop, not yield.

### `38e3f109` / `tests/test_normal_arena_live_state.py`

- Generated domain: Three methods: original floor/quota/account/day domain; generation delta1..5 on known active floor and used0..9, real mutation_context/_scope/_prepare_floor/public stale-context sweep plus real invalidate; prepare floor0/known, used0..9, challenge quota0..3,count1..10, exactly-one eligible reset, zero active reset, repeat prepare idempotent, public sweep count min(count,10-used).
- Invariant: Floor identity follows validated currentDifficultId independently of raidNumRecord. Invalidated day/account/generation records are not progress. Only known empty floor with challenge quota may reset; active floor never resets. Expanded review2 checks real generation revocation and actual prepare/reset/send owner, with positive public raid quota precondition and synchronous in-memory reset/raid receipts.
- Real owner / fake boundary: Reuse NormalArenaLiveStateTests.fixture real NormalArenaSweep and synchronous fake server receive/send callbacks; client.refresh performs real protocol state transitions with all messages injected in memory. No real bridge/network, no Thread/Timer. For pure floor check no raid/reset request. Do not patch current_floor/_receive_arena/_scope.
- Selectors: `tests.test_normal_arena_live_state.NormalArenaLiveStateTests.test_38e3f109_generation_revokes_cached_floor_and_send_context` :19; `tests.test_normal_arena_live_state.NormalArenaLiveStateTests.test_38e3f109_prepare_resets_only_empty_with_quota_and_is_idempotent` :49; `tests.test_normal_arena_live_state.NormalArenaLiveStateTests.test_38e3f109_server_floor_ignores_raid_quota_and_rejects_changed_scope` :82
- True parent observed: floor=34021,used=0,revised_used=0,challenges=0,scope_change=none; parent returns34011, current expected34021; FAILED (failures=1).
- Limit: This does not prove all reset acknowledgement/unknown service-completion subbugs or real server schema completeness.

### `954ad304` / `tests/test_scaling_and_tools_guard.py`

- Generated domain: Generate valid warning grammar bounded percentage digits/punctuation/whitespace; prefix/suffix/near-miss text, control split positions, title/client-owner variants and reader error. Whitespace is normalized inside a control; splitting one valid sentence between two nonmatching controls must not synthesize a match. Review2 second property: valid complete body percentages100..500 plus Unicode suffix1..24 with at least one non-whitespace character, and explicit26-char UNRELATED EXIT CONFIRMATION. Independent exact-sentence oracle rejects appended unrelated text.
- Invariant: Exact complete normalized body per control only; generic Warning/client ownership, contact keyword, empty/read failure and unrelated login/exit text never become close authorization.
- Real owner / fake boundary: Call real text_matches/match_reason with immutable WindowSnapshot and injected reader; no window enumerator/closer/post/native call. Reuse current regex grammar as contract but construct an independent known-valid string family and explicit near-miss oracle, not assert function == same regex as entire property.
- Selectors: `tests.test_scaling_and_tools_guard.MatchTests.test_954ad304_complete_warning_with_nonempty_unrelated_suffix_never_matches` :316; `tests.test_scaling_and_tools_guard.MatchTests.test_954ad304_only_a_complete_single_control_body_matches` :336
- True parent observed: shape=empty,title=Warning,process=MicroClient.exe; parent reason='title' instead of ''. Explicit keyword-only case also fails; historical KEYWORDS and lenient helper restored from real parent AST; FAILED (failures=1).
- Limit: Only product warning-body subissue, not headless process guard subissue. No actual native close/window detection verified.

## Exact commands / observed results

Env: `$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"`; `$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"`. Prepend `$PWD/.tmp/all-scope/history-next5` only for scratch probes. Each JSON selector runs via `C:/Python313/python.exe tests/run_headless.py SELECTOR` in a separate process.
- Modules command: `C:/Python313/python.exe tests/run_headless.py tests.test_autoroute_active_battle tests.test_ssjj_create_room_cli tests.test_native_cursor_unlock tests.test_normal_arena_live_state tests.test_scaling_and_tools_guard`. Baseline163OK; R1 169OK; R2 174OK/0skip (`all-scope-history-next5-r2-green1.log`, before final stronger fake-connect assertions).
- Final command: `C:/Python313/python.exe tools/dev_check.py related tests.test_autoroute_active_battle tests.test_ssjj_create_room_cli tests.test_native_cursor_unlock tests.test_normal_arena_live_state tests.test_scaling_and_tools_guard`: **203OK/0skip; imports/tests/compile0/0/0**, report1796303421202166000 covers final bytes.
- All five true parents rerun:3FAIL+2 real typedERROR; old six mutants rerun:6FAIL; new nine:6FAIL+3 semanticERROR. Each probe1test/exit1. Final logs `all-scope-history-next5-r2-{parent,mutant,newmutant}-*-final.log`, source hashes/selectors in JSON.
- Owned5 py_compile, original163 +R1 six AST retention, owner/log/ledger/hash/diff checks: `.tmp/test-logs/all-scope-history-next5-r2-static.log` and `.tmp/all-scope/history-next5/freeze.json`. No application speed claim.

## Nine additional mutation witnesses

- `NoCheckpoint`: pending4/completed_retries2/cancel: PlaybackStopped not raised; checkpoint was skipped. FAILED (failures=1).
- `FirstStopOnly`: pending4/completed_retries2/outer_stop: InterruptedError not raised after later completed retries. FAILED (failures=1).
- `SwallowBody`: pending2/value body/cleanup error/checkpoint cancel: None replaces original ValueError; fake_connect1 and host_probe0 asserted before failure. FAILED (failures=1).
- `ErrorCheckpoint`: same body case: PlaybackStopped from forbidden error-cleanup checkpoint replaces original ValueError; fake_connect1/host_probe0 asserted. FAILED (failures=1).
- `IgnoreGeneration`: generation delta1 leaves mutation_context equal, revocation assertion fails. FAILED (failures=1).
- `SkipReset`: empty initialized quota loses reset; waiting-for-init RuntimeError plus wrong no-quota reason form semantic ExceptionGroup, not missing API. FAILED (errors=1).
- `ActiveReset`: active floor34021 improperly enters reset; actual before_post _check_arena rejects with SendContextChanged before send; semantic ExceptionGroup. FAILED (errors=1).
- `IgnoreQuota`: empty floor/challenges0 improperly requests reset; actual _check_arena rejects SendContextChanged instead of specified no-quota error. FAILED (errors=1).
- `SuffixMatch`: percent150 + UNRELATED EXIT CONFIRMATION: True is not false; whole-body exactness broken. FAILED (failures=1).

## Errors retained, not counted as semantic successes

- R1 green1:169tests/2ERROR in new fixtures (Event shadowing/Mock side_effect leakage); scratch kw-default TypeError and initial38-equal metadata assertion also retained. Corrected only test/probe metadata, never product behavior.
- R2 aggregate MISS probe:5tests/2 differing-executors healthcheck ERROR; corrected to fresh processes, no healthcheck suppression. [Official correctness healthcheck](https://hypothesis.readthedocs.io/en/latest/settings.html#hypothesis.HealthCheck.differing_executors).
- Initial R2 SwallowBody/ErrorCheckpoint logs are INVALID: copied context globals ignored fake_connect, attempted host lobby discovery, found no lobby before client/bridge attach. Old source/logs retained; not counted as body counterexamples. Corrected bare function uses live owner globals and original contextmanager.
- New context property asserts fake_connect exactly1 and forbidden lobby_pid zero before semantics. Valid final failures are None or PlaybackStopped replacing original ValueError. Three reset semantic errors are real missing/reset-policy/pre-send failures, never NameError/API differences.
- Long documentation command rejected before execution; `.tmp/test-logs/all-scope-history-next5-r2-report-command.txt`. Earlier failures/MISS evidence remain; no retroactive claim old coverage caught suffix.
- Final properties/probes use fresh per-draw fake clocks/clients/Events/channels/receipts/readers, no real game/network/input/GUI/window action. Existing inspected fake-service threads/isolated mutex child retain join/stop cleanup.
- Product hashes match plan; immutable first20 JSON c260e6a65574558413968166e818983bf16f0c39ebf349f6ce574b4a608589df. Initial dirty37 unchanged plus authorized Aim2fbcaafd exception; parent preservation evidence `.tmp/review-aim-environment/preservation.py`. No unrelated changes reverted.
- Not run: full suite, other12 targets/subissues, live UI/server/native binding/window closing/build. No formal proof/all-bug/all-invariant claim. Independent review2 and commit belong to coordinator.

JSON SHA-256: `5330bc4f42f6a7fbd2e94018dde5c6b6af0ae74a717ba58d6aed5f0cecb8e12b`. Seven-file freeze: `.tmp/all-scope/history-next5/freeze.json`.
