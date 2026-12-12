# Special action log provenance

## Approved behavior

Workflow restart events identify the triggering module and branch (recognition success, recognition failure, global timeout, or a directly executed special action), plus the active script when available. Runtime metadata belongs to copied requests, not saved module actions. Workflow restart behavior and module settings remain unchanged.

Special-action event text uses purple `#D6B4FF` in the workflow log table and plain-text log consoles. Severity labels retain their normal colors and filter semantics. The user approved this palette on 2026-10-31; the preview is `.tmp/restart-log-context/blueprint.png`.

Keep a separate scoped log-provenance context alongside the existing recognition context and Qt's foreground roles / syntax highlighter; adding a logging framework would not resolve the missing execution context and would add an unnecessary dependency.

## Implementation and validation

- [x] Inspect the latest event, global and execution-detail logs and module settings.
- [x] Add failing provenance and presentation checks.
- [x] Carry module/branch context through guard handlers and module branches into copied special-action requests.
- [x] Format restart messages consistently in both workflow service and application context.
- [x] Highlight special-action event text in both log presentations.
- [x] Run relevant background tests and compile checks without showing windows or packaging.

The 03:26:34 and 03:26:36 restart events followed successful global detections of 正在加载资源. Its configured success branch restarts the workflow; 结算的开启跳过 only clicks on successful recognition.

Validation: 89 focused tests passed. Four expanded log-follow tests also fail with the previous logs-page code because their test contexts lack `settings`. Full discovery encountered other failures/errors and reached the 60-second timeout in `test_long_wait_does_not_recheck_foreground`; details and stack are in `.tmp/test-logs/special-action-full.log` and the failure list in `special-action-full-summary.txt` in the same folder. Compile and diff checks passed. No build, packaging, visible UI test or remote push.

Read-only review found and corrected nested special-wrapper source loss and recognition-context changes in legacy segments. Added regressions for both; execution paths retain their original recognition context.
