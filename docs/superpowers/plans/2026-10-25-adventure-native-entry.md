# Adventure native entry repair

> Execute inline with superpowers:executing-plans; preserve unrelated working changes.

**Goal:** Initialize the client's actual adventure mode before protocol room joining.

**Approved scope:** The user allows game UI operation and asks to reuse only
精彩活动叉叉 and 聊天 for cleanup. Keep startup, server selection, room selection,
battle observation, settlement and recovery in the existing background services.
Click the normal adventure tile after cleanup; do not launch unrelated scripts,
close Chrome, or change the user's module definitions.

**Architecture:** A small entry controller uses the existing registered image
templates and matcher. Bound game windows and fresh foreground checks protect
every click. Recognizing the adventure home is required before joining; a channel
socket alone is insufficient. Delete the raw channel-allocation entry path.

- [x] Test cleanup order, readiness, cancellation and foreground guards.
- [x] Implement entry using the two existing cleanup modules and adventure tile.
- [x] Gate protocol joins on local readiness; reset on client replacement.
- [x] Remove raw channel-allocation code and update its obsolete tests.
- [x] Run focused and full tests, then source compilation and scoped diff checks.
- [ ] With current UI authorization, verify normal entry, Unity engine/process,
  actual battle readiness and settlement, reporting missing evidence honestly.
- [ ] Commit only this task; do not build, package or push.

## Workflow integration (user-selected behavior)

The workflow plugin picker inserts an ordinary persistent adventure step at the
selected position. Its own chapter/server/settings snapshot is saved in the
workflow; configuration does not start the plugin or overwrite standalone
settings. Double-click its name to edit. The workflow waits at that step until
F12 stops it, or a plugin error fails it; later steps are not executed.

Reuse the existing workflow model, insertion/history path and adventure settings
form. No external framework is integrated: the inspected RPA Framework targets
whole automation projects and would duplicate this existing workflow runner.
Reference: https://github.com/robocorp/rpaframework (inspected 2026-10-25).

Verification: 274 focused tests and 2150 full-suite tests pass with Python 3.13
and PYTHONPATH=.deps;src. Source compilation and diff checks pass. Live game
validation was interrupted by physical Escape; the user will test real gameplay.
