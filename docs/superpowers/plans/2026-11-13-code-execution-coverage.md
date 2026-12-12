# Code execution coverage implementation plan

**Goal**  Run and extend MacroFlow through source files and commands, using the same services as Studio.

**Architecture**  Keep JSON as the portable document format. Python builds the existing workflow model or runs `main(ctx)` for procedural logic. CLI commands call existing playback, recording, window and storage APIs without initializing Studio.

## Reuse checked on 2026-11-13

| Project | Repository and release | Decision |
| --- | --- | --- |
| Click | 17.8k stars, BSD-3-Clause, 8.5.1 on November 6. [Repository](https://github.com/pallets/click) · [Release](https://github.com/pallets/click/releases/tag/8.5.1) | Its subcommands fit, but moving the existing parser would add a dependency and duplicate command integration work. Keep `argparse`. |
| Pydantic | 29.5k stars, MIT, 2.14.3 on November 4. [Repository](https://github.com/pydantic/pydantic) · [Release](https://github.com/pydantic/pydantic/releases/tag/v2.14.3) | Useful for a new typed schema. Existing workflow and module validation already define the on-disk format, so use those validators. |
| pynput | 2.2k stars, LGPL-3.0, the project already pins 1.8.2. [Repository](https://github.com/moses-palmer/pynput) · [Changes](https://github.com/moses-palmer/pynput/blob/master/CHANGES.rst) | Reuse through the current recorder so timing, coordinates and reserved-key handling match Studio. No dependency upgrade. |

## Acceptance

- [x] A short Python workflow can reference a sibling Python script and execute without Qt. An explicit compile command writes a reusable JSON workflow. Playback never writes counters into Python source.
- [x] A recording command uses the existing recorder. Background tests cover screen geometry, save on F8 or elapsed duration, discard on F12 or Ctrl+C, and window signatures.
- [x] Scripts and workflows can discover, update and use module definitions and existing built-in workflow plugin settings from code.
- [x] Verified input-free runs through `run.bat` and unit tests for malformed source, cleanup, persistent settings and preservation of unrelated records. Live recording and game behavior remain unverified.
- [ ] Inventory the remaining Studio entry points against callable services. Exercise resident plugin lifecycle and other remaining control paths before declaring full coverage.

## Remaining interfaces

| Studio capability | Existing implementation | Remaining proof or work |
| --- | --- | --- |
| Script editing, playback, and workspace import/export | `ScriptSession`, `PlaybackService`, `core.bundles`, `services.library` | Verified library discovery, row previews, a selected JSON range and per-action timing from the CLI. |
| Workflow editing and recovery | `WorkflowSession`, `services.workflow`, `RecoveryService` | Python and JSON execution and headless watchdog recovery verified. Workflow scheduled start was removed in `3421e8f7`. |
| Module library and recognition previews | `core.module_schema`, `services.module_library`, `services.module_probe`, `services.row_diagnostic` | CLI create/read/update, live and saved-image probes, row diagnosis, script-reference discovery and image adoption inventory. Region selection and bulk-reference writes need separate coverage. |
| Local plugins and built-in workflow steps | `core.external_plugins`, `services.plugin_settings`, `services.workflow` | Generic workflow-plugin settings covered by tests. Adventure and rift configuration use separate settings. |
| Resident plugins, rewards, and production | `services.interval_plugins`, `services.rewards`, `services.homeland`, `services.forever_land`, `services.rift_dispatch`, `services.adventure_sweep`, `services.workshop` | Standalone interval host covered by background tests. The Studio action-boundary injection and other resident service lifecycles still need code entry points and ownership checks. |
| Settings, logs, and input tools | `core.storage`, `services.app_preferences`, `services.log_store`, `services.recording`, `input.wininput` | Code paths for window binding, recording, Studio preferences and log inspection are covered. Screen tools need entry points. |

## Terminal interval plugins and log inspection

- [x] Add `interval list`, `interval put FILE`, `interval delete ID`, and `interval run [ID] [--timeout SECONDS]`. Use the existing interval configuration and recognition validators. The foreground host uses the workspace CLI mutex, runs one due action block at a time through playback, stops on F12 or Ctrl+C, and drains the worker before releasing the mutex. The CLI keeps Studio's persisted `enabled` values when stopping.
- [x] Add `logs list` and `logs tail [--stream event|trace|global] [--session ID] [--lines N]`. Read the existing session files with the standard library. Add `--save-logs` to CLI playback so these commands can inspect CLI sessions. Persist the action type, row and timings in the CLI trace without the action dictionary.
- [x] Add `library list [--kind script|workflow]` and `library preview KIND PATH` over the existing Runner discovery and row preview services. Discovery includes imported bundles. Preview reads JSON and displays Python script references without evaluating source.
- [x] Test config edits against temporary settings, timeout and cancellation while waiting or playing, log session discovery, and the CLI log output. Verified with real delay playback and simulated recognition against temporary data. 146 background tests and 78 independent review tests passed. Live recognition and game interaction remain unverified.

APScheduler and schedule provide timer APIs, but MacroFlow's existing interval service already handles recognition retries, action ownership and persisted enablement. LNAV can inspect arbitrary logs and adds a separate executable. MacroFlow needs only the three existing streams and exact session names, which the standard library can read directly. [APScheduler](https://github.com/agronholm/apscheduler/releases) · [schedule](https://github.com/dbader/schedule/blob/master/HISTORY.rst) · [LNAV](https://github.com/tstack/lnav/releases)

fd and ripgrep are maintained Rust executables for search. Runner discovery already applies document-type, category and bundle rules, so the terminal library can call it directly and keep the same results on Windows. [fd releases](https://github.com/sharkdp/fd/releases) · [ripgrep releases](https://github.com/BurntSushi/ripgrep/releases/)

## Workflow recovery and recognition diagnostics

- [x] Opt in with `workflow run PATH --headless --recover`. Wire the existing recovery service and its watchdog to the CLI, retaining capture and heartbeat checks, bounded watchdog replay, and resource ownership fences. Default workflow behavior remains unchanged.
- [x] The terminal watchdog relaunches the terminal entry point with a checkpoint and the original guard, trace, logging and timeout choices. It waits for screen recovery, keeps manual-only snapshots for inspection, and does not evaluate the Python builder on takeover. Manual stop and timeout cancel supervision before draining the worker.
- [x] Expose the existing row-list diagnosis over `action diagnose SCRIPT --row N --image SCREENSHOT`. Reuse the player's recognition-only path. Emit rows and observed regions as JSON without embedding the screenshot.
- [x] Verified 191 background tests. Ran the Windows watchdog against a disposable CLI process with an induced exit and simulated screen health, then confirmed its replacement completed a delay step. Confirmed real OCR and template matching on generated images without screen capture or input.

Supervisor targets Unix. The watchdog package observes filesystem events. psutil provides process inspection but does not implement the application's worker heartbeats, checkpointing or game resource ownership. Keep the existing recovery service. The recognition diagnosis already uses the project's OpenCV stack, so imutils adds no needed behavior. [Supervisor](https://github.com/Supervisor/supervisor) · [watchdog](https://github.com/gorakhargosh/watchdog/releases) · [psutil](https://github.com/giampaolo/psutil) · [OpenCV](https://github.com/opencv/opencv/releases) · [imutils](https://github.com/PyImageSearch/imutils)

## Python action names and the short Mojin script

- [x] Expose `ctx.action("type", field=value)` alongside the existing stored-dictionary input. Both forms send the same action dictionary to playback. Reject a conflicting `type` and dictionary plus keyword fields instead of silently overriding data.
- [x] Use `read_mojin_position()`, `navigate_mojin(x, y, z)`, `start_mojin_aim()`, and `stop_mojin_aim()`. Update the shipped examples and tests. Keep stored action types and the private RPC contract. Keep the separate whole-round helper under its existing verb-first name.
- [x] Keep the editable coordinates and duration at the top of the short script. Verify its dispatch order, action input normalization and source reload through the existing backend test path.
- [x] Let the Studio script page's existing Open dialog select Python files. Save a JSON reference without moving the source. Verify the dialog callback, source preservation, same-timestamp sibling and package edits, and actual input-free module reload with `run.bat`. 147 focused tests passed and one UI check was skipped.

Pydantic and jsonschema offer general validation. The Python shorthand just converts keyword fields into the same action dictionary the existing player accepts, so it uses the standard library and the existing action contract. [Pydantic](https://github.com/pydantic/pydantic/releases) · [jsonschema](https://github.com/python-jsonschema/jsonschema/releases)

## Studio preferences and Python workflow imports

- [x] Provide `config get [KEY]`, `config set KEY FILE` and a Python preferences service for the user-facing Studio settings. Reuse the app settings store, hotkey binding format and resolution and font size rules. Validate updates before persisting them and keep unrelated entries in the settings file.
- [x] Discover scripts in configured category directories in Studio and through `library list`. Use the same workspace-relative path rules as the script editor.
- [x] Load workflow builders' sibling source with the same fresh-source handling as Python scripts, so a same-size edit saved within the same timestamp interval is picked up on the next compile or run.

GitHub was checked again on November 14. Click 8.5.1 (November 6, BSD-3-Clause, 17.8k stars) and Typer 0.29.1 (November 11, MIT, 20.4k stars) offer nested CLI commands. Replacing the parser would add a dependency and require adapting existing subcommands. Pydantic 2.14.3 (November 4 changelog, MIT, 29.5k stars) offers typed validation and would repeat the existing preference validators. This work extends the current parser and reuses the existing storage and validation functions. [Click](https://github.com/pallets/click) · [Typer](https://github.com/fastapi/typer) · [Pydantic](https://github.com/pydantic/pydantic)

## Offline module recognition

- [x] Probe registered image, text and number recognition modules with `module probe KEY --image FILE` and the Python recognition service. Use the stored region and the saved image's coordinate system. Report input errors separately from observed misses.
- [x] Route both editor implementations through the same recognition service and retain the live probe path. Share region cropping with template matching, global checks and list-row diagnostics. Verified real OpenCV and RapidOCR with generated screenshots in an isolated `run.bat` run.

Reviewed OpenCV (91.6k stars, Apache-2.0, 5.1.0), scikit-image (6.6k stars, BSD-3-Clause, 0.26.0) and Pillow (14.0k stars, HPND, 13.0.0) on November 14. Use the already installed OpenCV matcher and RapidOCR wrapper. scikit-image would add another matching engine. Pillow can decode and crop images, which the current image code already supports. [OpenCV](https://github.com/opencv/opencv/releases/tag/5.1.0) · [scikit-image](https://github.com/scikit-image/scikit-image/releases/tag/v0.26.0) · [Pillow](https://github.com/python-pillow/Pillow/releases/tag/13.0.0)

## Script references and image inventory

- [x] Expose `module references KEY [SCRIPT ...]` and `module images [--directory DIR] [--status all|adopted|unused]`. Read through the module manager's services and emit JSON without action parameters.
- [x] Share script discovery, reference listing and removal, and pinyin sorting across both editors. Verified that the real `run.bat` commands list references and image adoption and preserve all input files.

Reviewed Click, JMESPath and Pydantic on November 14. Click can build nested commands, JMESPath can select fields from JSON and Pydantic can validate models. The existing parser, script loader and module manager already cover this path. [Click](https://github.com/pallets/click) · [JMESPath](https://github.com/jmespath/jmespath.py) · [Pydantic](https://github.com/pydantic/pydantic)
