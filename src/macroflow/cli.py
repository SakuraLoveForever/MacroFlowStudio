"""Run MacroFlow scripts and workflows from a terminal."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from hashlib import sha256
import json
import logging
import math
import os
from pathlib import Path
import re
import sys
import threading
import time
from uuid import uuid4


_UI_POLL_SECONDS = 0.02


@contextmanager
def _command_workflow_lock(data_directory: Path):
    import win32event

    # A named mutex is released by Windows if the CLI process exits unexpectedly.
    directory = os.path.normcase(str(data_directory.resolve()))
    key = sha256(directory.encode('utf-8')).hexdigest()
    mutex = win32event.CreateMutex(None, False, f'Local\\MacroFlowWorkflowCli-{key}')
    acquired = False
    try:
        result = win32event.WaitForSingleObject(mutex, 0)
        acquired = result in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED)
        yield acquired
    finally:
        try:
            if acquired:
                win32event.ReleaseMutex(mutex)
        finally:
            mutex.Close()


def _print_playback_event(event: dict, *, trace: bool = False) -> None:
    kind = event.get('kind')
    if kind == 'started':
        message = f"[开始] {event['text']}"
    elif kind == 'finished':
        detail = event.get('detail') or ('执行完成' if event.get('ok') else '执行失败')
        message = f'[结束] {detail}'
    elif kind == 'workflow_recovery':
        message = event.get('detail') or event.get('text')
    elif kind == 'workflow_restarted':
        message = f"[重启] {event.get('detail') or event.get('text') or '重新执行工作流'}"
    elif kind in ('workflow_step', 'log', 'busy', 'notice'):
        message = event.get('text')
    elif kind == 'action_trace' and trace:
        from macroflow.cli_logs import action_trace_message

        row = action_trace_message(event)
        message = f'[动作] {row}' if row else ''
    else:
        return
    if message:
        print(message, flush=True)


def _wait_for_workflow_cleanup(playback, *, request_stop: bool, pump_events=None) -> None:
    from macroflow.services.workflow import adventure_cleanup_blocker

    previous = None
    while True:
        try:
            if request_stop:
                playback.stop()
                request_stop = False
            running = playback.running
            if pump_events is not None:
                pump_events()
            if running:
                time.sleep(_UI_POLL_SECONDS if pump_events is not None else 0.25)
                continue
            try:
                detail = adventure_cleanup_blocker(playback, retry_cleanup=True, allow_exited_lobby=True)
                if detail is None:
                    return
                from macroflow.execution.ssjj_private_rift_plugin import PrivateRiftRoomPlugin

                owner = playback._adventure_plugin
                if isinstance(owner, PrivateRiftRoomPlugin) and owner.can_exit_with_pending_cleanup() is True:
                    return
            except Exception as error:
                detail = f'暂时无法确认后台收尾（{type(error).__name__}），正在重试'
            if detail != previous:
                previous = detail
                try:
                    print(f'[收尾] {detail}', flush=True)
                except OSError:
                    pass  # A closed output pipe does not release the native owner.
            time.sleep(0.25)
        except KeyboardInterrupt:
            continue  # Keep the process and lock alive while the native owner is still active.


def _play_workflow(playback, workflow, path, hwnd, args, *, guard_options, pump_events=None, deadline=None) -> int:
    return _play_command(
        playback,
        lambda: playback.start_workflow(
            workflow, path=path, hwnd=hwnd, activate_target=False,
            **guard_options,
        ),
        timeout=args.timeout, label='工作流', pump_events=pump_events, deadline=deadline,
    )


def _play_command(playback, start, *, timeout, label, pump_events=None, deadline=None) -> int:
    from macroflow.execution.adventure_desktop import VK_F12, desktop_key_down

    if deadline is None and timeout is not None:
        deadline = time.monotonic() + timeout
    generation = playback.stop_generation
    exit_code = 130
    finished = False
    try:
        if deadline is not None and time.monotonic() >= deadline:
            finished = True
            print(f'达到 {timeout:g} 秒运行时限。', flush=True)
            return 124
        if not start():
            finished = True
            return 1
        if pump_events is not None:
            pump_events()
        interval = _UI_POLL_SECONDS if pump_events is not None else 0.1
        while True:
            remaining = interval if deadline is None else max(0.0, deadline - time.monotonic())
            if playback.wait(min(interval, remaining)):
                finished = True
                if playback.stop_generation != generation or playback.player.stop_event.is_set():
                    return 130
                return 0 if playback.last_ok else 1
            if desktop_key_down(VK_F12):
                break
            if deadline is not None and time.monotonic() >= deadline:
                print(f'达到 {timeout:g} 秒运行时限，正在停止{label}。', flush=True)
                exit_code = 124
                break
            if pump_events is not None:
                pump_events()
    except KeyboardInterrupt:
        pass
    finally:
        _wait_for_workflow_cleanup(playback, request_stop=not finished, pump_events=pump_events)
    return exit_code


def _run_workflow(args) -> int:
    from macroflow.cli_logs import CliSessionLog

    if args.recover and not args.headless:
        raise ValueError('--recover 需要同时指定 --headless。')
    with CliSessionLog(args.save_logs) as session_log:
        return _run_workflow_session(args, session_log)


def _resume_workflow(path: str) -> int:
    from types import SimpleNamespace

    from macroflow.cli_logs import CliSessionLog
    from macroflow.cli_recovery import load_resume

    resume = load_resume(path)
    source, _workflow, _checkpoint, manual_only, _options, context = resume
    if manual_only:
        print(f'自动恢复未见新进展，已保留快照：{source}', file=sys.stderr)
        return 1
    args = SimpleNamespace(headless=True, recover=True, trace=context['trace'],
                           save_logs=context['save_logs'], timeout=context.get('timeout'),
                           notify_feishu=context.get('notify_feishu', False))
    with CliSessionLog(args.save_logs) as session_log:
        return _run_workflow_session(args, session_log, resume=resume)


def _run_workflow_session(args, session_log, *, resume=None) -> int:
    from macroflow.core import storage
    from macroflow.input.wininput import resolve_window_signature
    from macroflow.execution.background_policy import apply_policy
    from macroflow.services.feishu_notifications import notify_workflow_failure
    from macroflow.services.playback import PlaybackService

    finish_event = None
    mini = None
    recovery = None

    def log_notice(text: str) -> None:
        session_log.event(text)
        print(text, flush=True)

    def on_event(event: dict) -> None:
        nonlocal finish_event
        if recovery is not None:
            recovery.handle_event(event)
        session_log.handle(event)
        if (event.get('kind') == 'finished'
                or (recovery is not None and event.get('kind') == 'workflow_recovery'
                    and event.get('phase') == 'failed')):
            finish_event = event
        if mini is not None:
            mini.post(event)
        _print_playback_event(event, trace=args.trace)

    with _command_workflow_lock(storage.BASE_DIR) as acquired:
        if not acquired:
            print('另一个命令行进程正在运行工作流。', file=sys.stderr)
            return 1
        settings = storage.load_app_settings()
        resume_source = checkpoint = None
        if resume is not None:
            resume_source, workflow, checkpoint, _manual_only, guard_options, context = resume
            if not resume_source.is_file():
                raise ValueError('恢复文件已被接管。')
            workflow_path = None
            deadline = context.get('deadline')
        else:
            selected = args.path or settings.get('workflow_path')
            if not selected:
                print('没有上次保存的工作流，请指定工作流 JSON 文件。', file=sys.stderr)
                return 2
            path = storage.resolve_path(selected)
            python_source = path.suffix.lower() == '.py'
            workflow_path = None if python_source else path
            deadline = None
            if args.timeout is not None and (args.recover or python_source):
                deadline = time.monotonic() + args.timeout
            guard_options = {
                'include_global_modules': not (args.no_globals or args.no_workflow_globals),
                'include_script_globals': not (args.no_globals or args.no_script_globals),
            }
            if python_source and not args.path:
                print('运行 工作流时请显式指定文件。', file=sys.stderr)
                return 2
            try:
                workflow = _load_workflow_code(path, args.timeout) if python_source else storage.load_workflow(path)
            except TimeoutError as exc:
                print(str(exc), file=sys.stderr)
                return 124
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                print(f'无法读取工作流 {path}。{exc}', file=sys.stderr)
                return 2

        binding = settings.get('bound_window')

        def resolve_hwnd():
            window = resolve_window_signature(binding) if isinstance(binding, dict) else None
            if args.recover and binding is not None and window is None:
                raise ValueError('无法恢复工作流，当前未找到设置中绑定的窗口。')
            return window.hwnd if window else None

        playback = PlaybackService(on_event=on_event)
        apply_policy(playback.player, settings)
        try:
            if args.recover:
                from macroflow.cli_recovery import RecoveryRun

                recovery = RecoveryRun(
                    playback, workflow, workflow_path, args=args, guard_options=guard_options,
                    deadline=deadline, resolve_hwnd=resolve_hwnd, on_event=on_event,
                    log=log_notice, wait_cleanup=_wait_for_workflow_cleanup,
                )
                result = recovery.run(resume_source=resume_source, checkpoint=checkpoint)
            else:
                hwnd = resolve_hwnd()
                if (not args.headless and settings.get('execution_mini_enabled', True)
                        and threading.current_thread() is threading.main_thread()):
                    try:
                        from macroflow.ui.qt.cli_execution_mini import CliExecutionMini

                        mini = CliExecutionMini(settings, playback)
                    except (ImportError, OSError, RuntimeError) as error:
                        logging.getLogger(__name__).warning('执行小窗无法使用：%s', error)
                    except KeyboardInterrupt:
                        return 130
                result = _play_workflow(playback, workflow, workflow_path, hwnd, args,
                                        guard_options=guard_options,
                                        pump_events=mini.pump if mini is not None else None, deadline=deadline)
        finally:
            if mini is not None:
                mini.shutdown()
    if args.notify_feishu and result == 1 and finish_event is not None:
        notify_workflow_failure(finish_event, log=log_notice)
    return result


def _load_workflow_code(path, timeout):
    from macroflow.execution.adventure_desktop import VK_F12, desktop_key_down
    from macroflow.workflow_code import DEFAULT_WORKFLOW_BUILD_TIMEOUT, load_python_workflow

    return load_python_workflow(path, timeout=timeout if timeout is not None else DEFAULT_WORKFLOW_BUILD_TIMEOUT,
                                stopped=lambda: desktop_key_down(VK_F12))


def _compile_workflow(args) -> int:
    from macroflow.core.storage import resolve_path
    from macroflow.workflow_code import save_compiled_workflow

    destination = Path(args.destination).expanduser().resolve()
    if destination.suffix.lower() != '.json' or destination.exists():
        raise ValueError('请选择尚不存在的 .json 输出文件。')
    try:
        workflow = _load_workflow_code(resolve_path(args.path), args.timeout)
    except TimeoutError as exc:
        print(str(exc), file=sys.stderr)
        return 124
    save_compiled_workflow(workflow, destination)
    print(json.dumps({'path': str(destination), 'steps': len(workflow.steps)}, ensure_ascii=False))
    return 0


def _artifact_catalog_version(value: str) -> str:
    if not re.fullmatch(r'[0-9a-f]{32}', value):
        raise argparse.ArgumentTypeError('资源版本必须是 32 位小写十六进制。')
    return value


def _add_artifact_catalog_options(parser):
    parser.add_argument('version', type=_artifact_catalog_version, help='32 位小写十六进制资源版本')
    parser.add_argument('--save-logs', action='store_true', help='将步骤日志保存到 logs/artifact-catalog/')
    parser.set_defaults(handler=_run_artifact_catalog)


@contextmanager
def _workflow_step_output(name, save_logs, **fields):
    run_id = uuid4().hex
    log_file = nullcontext()
    if save_logs:
        from macroflow.core.storage import BASE_DIR

        directory = BASE_DIR / 'logs' / name
        directory.mkdir(parents=True, exist_ok=True)
        log_file = (directory / f'{run_id}.jsonl').open('x', encoding='utf-8')

    with log_file as log:
        def report_step(event):
            line = json.dumps({'run_id': run_id, **fields, **event}, ensure_ascii=False)
            print(line, file=sys.stderr, flush=True)
            if log is not None:
                print(line, file=log, flush=True)

        yield report_step


def _run_artifact_catalog(args) -> int:
    from macroflow.execution.lobby_artifact_essence import ArtifactCatalogError, fetch_artifact_candidates

    with _workflow_step_output('artifact-catalog', args.save_logs, version=args.version) as report_step:
        try:
            candidate_ids = fetch_artifact_candidates(args.version, on_step=report_step)
        except ArtifactCatalogError:
            return 1
    print(json.dumps({'version': args.version, 'candidate_ids': candidate_ids}))
    return 0


def _add_replay_mail_attachments_options(parser):
    parser.description = (
        '读取按步骤排列的本地 JSON 回执数组。每条记录包含 step 和 values。'
        'list_before 和 list_after 还需要填写分页 offset。领取回执使用 claim_receipt。'
    )
    parser.add_argument('path', type=Path, help='本地 JSON 回执文件')
    parser.add_argument('--save-logs', action='store_true', help='将步骤日志保存到 logs/mail-attachments/')
    parser.set_defaults(handler=_run_replay_mail_attachments)


def _run_replay_mail_attachments(args) -> int:
    from macroflow.execution.mail_attachments import replay_mail_attachments

    return _run_receipt_replay(args, 'mail-attachments', replay_mail_attachments)


def _add_replay_daily_reward_options(parser):
    parser.description = '回放本地故障文件或有序的 JSON 回执数组。每条回执包含 step 和 values，邮件分页还包含 offset。'
    parser.add_argument('reward', choices=('sign-in', 'artifact-essence', 'mail-attachments', 'makeup-card'), help='日常奖励类型')
    parser.add_argument('path', type=Path, help='本地 JSON 回执文件')
    parser.add_argument('--save-logs', action='store_true', help='将步骤日志保存到 logs/daily-reward/')
    parser.set_defaults(handler=_run_replay_daily_reward)


def _run_replay_daily_reward(args) -> int:
    from macroflow.execution.daily_reward import replay_artifact_essence, replay_makeup_card, replay_sign_in
    from macroflow.execution.mail_attachments import replay_mail_attachments

    replay = {
        'sign-in': replay_sign_in,
        'artifact-essence': replay_artifact_essence,
        'makeup-card': replay_makeup_card,
        'mail-attachments': replay_mail_attachments,
    }[args.reward]
    return _run_receipt_replay(args, 'daily-reward', replay, reward=args.reward)


def _run_receipt_replay(args, log_name, replay, **fields) -> int:
    from macroflow.execution.receipt_replay import RewardClaimRefused, read_receipt_file

    with _workflow_step_output(log_name, args.save_logs, **fields) as report_step:
        try:
            records = read_receipt_file(args.path, on_step=report_step, reward=fields.get('reward'))
            result = replay(records, on_step=report_step)
        except (OSError, ValueError, OverflowError, RewardClaimRefused):
            return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


def _inspect_zeustool_workflow(args) -> int:
    from macroflow.execution.zeustool_queue import inspect_zeustool_queue

    print(json.dumps(inspect_zeustool_queue(args.path, inspect_routes=args.inspect_routes), ensure_ascii=False))
    return 0


def _script_errors(session) -> list[str]:
    errors = session.validation_errors()
    trigger = session.script.settings.get('trigger')
    if not session.actions and not (isinstance(trigger, dict) and (trigger.get('template') or trigger.get('module_key'))):
        errors.append('脚本没有可执行动作或触发条件。')
    return errors


def _load_script(path):
    from macroflow.services.session import ScriptSession

    try:
        session = ScriptSession.load(path)
        return session, _script_errors(session)
    except (OSError, ValueError, TypeError, SyntaxError, AttributeError, OverflowError) as exc:
        return None, [f'无法读取脚本 {path}。{exc}']


def _validate_script(args) -> int:
    session, errors = _load_script(args.path)
    print(json.dumps({
        'ok': not errors, 'path': str(session.path if session is not None else args.path),
        'name': session.script.name if session is not None else None,
        'action_count': len(session.actions) if session is not None else 0,
        'errors': errors,
    }, ensure_ascii=False))
    return 2 if errors else 0


def _inspect_zeustool_route(args) -> int:
    from macroflow.execution.zeustool_routes import inspect_zeustool_route

    try:
        route = inspect_zeustool_route(args.path, check_mojin=args.check_mojin, check_map=args.check_map)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(route, ensure_ascii=False))
    return 0


def _import_zeustool_screen(args) -> int:
    from macroflow.execution.zeustool_screen import import_zeustool_screen

    report = import_zeustool_screen(args.path, preset=args.preset, sequence=args.sequence,
                                   client_frame=args.client_frame, wait_ms=args.wait_ms, output=args.output)
    print(json.dumps(report, ensure_ascii=False))
    return 0


def _detect_image(args) -> int:
    from macroflow.core.image_match import crop_image_region, find_template_in_image, load_image

    threshold, scale = args.threshold, args.scale
    region = tuple(args.region) if args.region is not None else None
    if not 0 <= threshold <= 1:
        raise ValueError('--threshold 必须在 0 到 1 之间。')
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError('--scale 必须是有限正数。')
    if region is not None and (region[2] <= 0 or region[3] <= 0):
        raise ValueError('--region 的宽度和高度必须大于 0。')
    frame = load_image(args.frame)
    if frame is None:
        raise FileNotFoundError(f'无法读取截图：{args.frame}')
    template = load_image(args.template)
    if template is None:
        raise FileNotFoundError(f'无法读取模板图片：{args.template}')
    if scale > 1:
        # Check against the actual crop before the matcher allocates a resized template.
        crop = crop_image_region(frame, (0, 0), region)
        if crop is None:
            raise ValueError('识别区域不在当前截图内')
        search_height, search_width = crop[0].shape[:2]
        template_height, template_width = template.shape[:2]
        if (scale > max(search_height, search_width) + 0.5
                or round(template_height * scale) > search_height
                or round(template_width * scale) > search_width):
            raise ValueError('缩放后的模板大于可用识别区域。')
    hit = find_template_in_image(template, frame, threshold, region=region, scale=scale,
                                 all_matches=args.all_matches, strict_geometry=True, reject_flat_template=True)
    matches = []
    if hit is not None:
        matches = hit['matches'] if args.all_matches else [hit]
    print(json.dumps({'matches': matches}, ensure_ascii=False))
    return 0


def _detect_color(args) -> int:
    from macroflow.core.image_match import load_image, pixel_color

    image = load_image(args.image)
    if image is None:
        raise FileNotFoundError(f'无法读取图片：{args.image}')
    color = pixel_color(image, args.x, args.y)
    print(json.dumps({'x': args.x, 'y': args.y, 'color': color}))
    return 0


def _run_script(args) -> int:
    session, errors = _load_script(args.path)
    if errors:
        print('\n'.join(errors), file=sys.stderr)
        return 2
    if getattr(args, 'rows', None) is not None:
        if session.path.suffix.lower() != '.json' or args.restart_on_respawn:
            print('--rows 只用于 JSON 脚本的片段执行，不能与 --restart-on-respawn 同用。', file=sys.stderr)
            return 2
        if args.rows[1] > len(session.actions):
            print(f'脚本只有 {len(session.actions)} 行。', file=sys.stderr)
            return 2
    return _run_script_session(session, args)


def _run_script_session(session, args) -> int:
    from macroflow.cli_logs import CliSessionLog
    from macroflow.core import storage
    from macroflow.execution.adventure_desktop import VK_F12, desktop_key_down
    from macroflow.input.wininput import resolve_window_signature
    from macroflow.services.activation import activation_settings, resolve_activation_hwnd
    from macroflow.execution.background_policy import apply_policy, no_focus_enabled
    from macroflow.services.guards import GuardService
    from macroflow.services.playback import PlaybackService

    with _command_workflow_lock(storage.BASE_DIR) as acquired, CliSessionLog(args.save_logs) as session_log:
        if not acquired:
            print('另一个命令行进程正在运行脚本或工作流。', file=sys.stderr)
            return 1
        if desktop_key_down(VK_F12):
            return 130
        settings = storage.load_app_settings()
        binding = None if args.no_window_binding else settings.get('bound_window')
        window = resolve_window_signature(binding) if isinstance(binding, dict) else None
        if binding and window is None:
            print('当前未找到设置中绑定的窗口。无需绑定的脚本可使用 --no-window-binding。', file=sys.stderr)
            return 1
        hwnd = window.hwnd if window else None
        script = session.script
        if args.restart_on_respawn:
            script.settings['mojin_restart_on_respawn'] = True
        _, signature, activation_interval = activation_settings(script.settings)
        try:
            activation_hwnd = None if no_focus_enabled(settings) else resolve_activation_hwnd(script.settings)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        def on_event(event: dict) -> None:
            session_log.handle(event)
            _print_playback_event(event, trace=args.trace)

        playback = PlaybackService(on_event=on_event)
        apply_policy(playback.player, settings)
        playback.player.park_cursor_after_click = bool(settings.get('park_cursor_after_click', True))
        if not args.no_globals:
            guards = GuardService(
                hwnd_provider=lambda: hwnd,
                screen_provider=lambda: playback.player.execution_screen_rect(hwnd),
                emit=on_event,
            )
            playback.set_script_scope(
                lambda actions, origin_row, last_row: guards.register_actions(
                    actions, start_row=origin_row, end_row=last_row,
                ),
                guards.clear_keys,
            )
            playback.set_script_guards(guards, script.settings.get('trigger'))
            playback.set_guard_poll(guards.poll, lambda paused: setattr(guards, 'paused', paused))
        rows = getattr(args, 'rows', None)
        segment = {'segment': (rows[0] - 1, rows[1] - 1), 'segment_repeats': args.repeats} if rows else {}
        return _play_command(
            playback,
            lambda: playback.start_script(
                script, repeats=args.repeats, hwnd=hwnd,
                activate_target=bool(settings.get('activate_target_enabled', True)),
                activation_hwnd=activation_hwnd, activation_interval_ms=activation_interval,
                activation_process_name=(signature or {}).get('process_name', ''),
                **segment,
            ),
            timeout=args.timeout, label='脚本',
        )


def _list_actions(_args) -> int:
    from macroflow.core.action_catalog import ACTION_SPECS

    print(json.dumps([
        {'key': spec.key, 'label': spec.label, 'group': spec.group, 'defaults': spec.factory()}
        for spec in ACTION_SPECS.values()
    ], ensure_ascii=False))
    return 0


def _run_action(args) -> int:
    from macroflow.core.models import MacroScript
    from macroflow.services.session import ScriptSession

    try:
        action = json.loads(args.action_json)
        if not isinstance(action, dict):
            raise ValueError('动作必须是 JSON 对象。')
        session = ScriptSession(script=MacroScript(name='命令行动作', actions=[action]))
        errors = _script_errors(session)
    except (ValueError, TypeError, AttributeError, OverflowError) as exc:
        errors = [str(exc)]
    if errors:
        print('\n'.join(errors), file=sys.stderr)
        return 2
    return _run_script_session(session, args)


def _mojin_position(_args) -> int:
    from macroflow.execution.mojin_position import capture_mojin_position

    try:
        position = capture_mojin_position()
    except (OSError, RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(position, ensure_ascii=False))
    return 0


def _mojin_inspect_replay(args) -> int:
    from macroflow.execution.ssjj_battle_replay import (
        LAST_BATTLE_REPLAY_PATH, load_battle_replay, mojin_replay_path, summarize_replay,
    )

    if not math.isfinite(args.radius) or args.radius <= 0:
        raise ValueError('停留半径必须为有限正数。')
    path = args.path or mojin_replay_path(LAST_BATTLE_REPLAY_PATH)
    if not path.is_file():
        raise FileNotFoundError(f'未找到战斗回放：{path}')
    record = load_battle_replay(path)
    if not record:
        raise ValueError(f'战斗回放不可读取或格式无效：{path}')
    if args.path is None:
        from macroflow.execution.mojin_route import MOJIN_MAP_ID

        if record['map_id'] != MOJIN_MAP_ID:
            raise ValueError(f'默认回放不是摸金地图 {MOJIN_MAP_ID}：{path}')
    print(json.dumps(summarize_replay(record, min_stop=args.min_stop, radius=args.radius), ensure_ascii=False))
    return 0


def _mojin_import_route(args) -> int:
    from macroflow.execution.zeustool_routes import import_zeustool_route

    try:
        route = import_zeustool_route(args.path, node_ids=args.node, output=args.output, row=args.row,
                                      start_node=args.from_node, start_position=args.from_position, compact=args.compact,
                                      target_position=args.to_position, replay_path=args.from_replay,
                                      replay_time=args.replay_time)
    except (OSError, RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(route, ensure_ascii=False))
    return 0


def _positive_seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        seconds = 0
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError('秒数必须大于 0 且为有限数值')
    return seconds


def _positive_int(value: str) -> int:
    try:
        count = int(value)
    except ValueError:
        count = 0
    if count <= 0:
        raise argparse.ArgumentTypeError('次数必须是正整数')
    return count


def _parse_rows(value: str) -> tuple[int, int]:
    first, sep, last = value.partition(':')
    start = _positive_int(first)
    end = _positive_int(last) if sep else start
    if end < start:
        raise argparse.ArgumentTypeError('结束行不能小于起始行。')
    return start, end


def _script_run_options(parser) -> None:
    parser.add_argument('--repeats', type=_positive_int, default=1, metavar='COUNT', help='脚本执行次数')
    parser.add_argument('--no-globals', action='store_true', help='本次跳过脚本的全局检测和触发条件')
    parser.add_argument('--no-window-binding', action='store_true', help='本次跳过应用中保存的目标窗口绑定')
    parser.add_argument('--restart-on-respawn', action='store_true', help='在本局摸金复活后从脚本开头重跑')
    parser.add_argument('--timeout', type=_positive_seconds, metavar='SECONDS', help='运行指定秒数后请求停止')
    parser.add_argument('--trace', action='store_true', help='输出动作行号、类型和耗时')
    parser.add_argument('--save-logs', action='store_true', help='保存本次运行的会话日志')


def _run_command(args) -> int:
    try:
        return args.handler(args)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ['diagnose']:
        from .cli_project_diagnostics import add_project_diagnostics

        diagnose = argparse.ArgumentParser(prog='run.bat diagnose', description='离线故障诊断')
        add_project_diagnostics(diagnose, _workflow_step_output)
        return _run_command(diagnose.parse_args(argv[1:]))
    if len(argv) >= 2 and argv[0] == 'workflow':
        headless_options = {
            'artifact-catalog': _add_artifact_catalog_options,
            'replay-daily-reward': _add_replay_daily_reward_options,
            'replay-mail-attachments': _add_replay_mail_attachments_options,
        }.get(argv[1])
        if headless_options is not None:
            # These commands skip imports used by desktop commands.
            headless = argparse.ArgumentParser(prog=f'run.bat workflow {argv[1]}')
            headless_options(headless)
            return _run_command(headless.parse_args(argv[2:]))
    if argv and argv[0] in ('--watchdog', '--recover-workflow'):
        try:
            if argv[0] == '--watchdog' and len(argv) == 3:
                from macroflow.cli_recovery import watchdog_main

                return watchdog_main(argv[1], argv[2])
            if argv[0] == '--recover-workflow' and len(argv) == 2:
                return _resume_workflow(argv[1])
            raise ValueError('无效的内部恢复命令。')
        except KeyboardInterrupt:
            return 130
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    parser = argparse.ArgumentParser(prog='run.bat', description='MacroFlow 命令行')
    commands = parser.add_subparsers(dest='command', required=True)
    from .cli_project_diagnostics import add_project_diagnostics

    add_project_diagnostics(commands.add_parser('diagnose', help='离线检查故障与复现决策'), _workflow_step_output)
    workflow = commands.add_parser('workflow', help='工作流命令')
    workflow_commands = workflow.add_subparsers(dest='workflow_command', required=True)
    run = workflow_commands.add_parser('run', help='在后台运行 JSON 或 工作流')
    run.add_argument('path', nargs='?', help='工作流 JSON 或 Python 路径；省略时仅运行上次保存的 JSON')
    run.add_argument('--no-globals', action='store_true', help='本次跳过工作流和脚本的全局检测模块')
    run.add_argument('--no-workflow-globals', action='store_true', help='本次跳过工作流全局检测模块')
    run.add_argument('--no-script-globals', action='store_true', help='本次跳过各脚本的全局检测和触发条件')
    run.add_argument('--headless', action='store_true', help='本次不启动 Qt 执行小窗')
    run.add_argument('--recover', action='store_true', help='启用工作流自动恢复，需配合 --headless')
    run.add_argument('--timeout', type=_positive_seconds, metavar='SECONDS', help='运行指定秒数后请求停止')
    run.add_argument('--trace', action='store_true', help='输出动作行号、类型和耗时')
    run.add_argument('--save-logs', action='store_true', help='保存本次运行的会话日志')
    run.add_argument('--notify-feishu', action='store_true', help='仅在工作流最终失败时发送飞书通知')
    run.set_defaults(handler=_run_workflow)
    compile_workflow = workflow_commands.add_parser('compile', help='将 工作流生成新的 JSON 文件')
    compile_workflow.add_argument('path', help='工作流源码路径')
    compile_workflow.add_argument('destination', help='新 JSON 文件路径')
    compile_workflow.add_argument('--timeout', type=_positive_seconds, metavar='SECONDS', help='生成时限，默认 30 秒')
    compile_workflow.set_defaults(handler=_compile_workflow)
    _add_artifact_catalog_options(workflow_commands.add_parser('artifact-catalog', help='只读查询神器活动目录'))
    _add_replay_daily_reward_options(
        workflow_commands.add_parser('replay-daily-reward', help='离线回放大厅日常奖励回执'))
    _add_replay_mail_attachments_options(
        workflow_commands.add_parser('replay-mail-attachments', help='离线回放邮件附件领取回执'))
    inspect_zeustool = workflow_commands.add_parser('inspect-zeustool', help='离线核对 ZeusTool 队列')
    inspect_zeustool.add_argument('path', type=Path, help='与 mission.dat 和自动跑图目录同级的 .ls2 文件')
    inspect_zeustool.add_argument('--inspect-routes', action='store_true', help='同时读取匹配的路线文件并输出摘要')
    inspect_zeustool.set_defaults(handler=_inspect_zeustool_workflow)
    script = commands.add_parser('script', help='脚本命令')
    script_commands = script.add_subparsers(dest='script_command', required=True)
    run_script = script_commands.add_parser('run', help='在命令行运行 JSON 或 脚本')
    run_script.add_argument('path', help='JSON 或 脚本路径')
    _script_run_options(run_script)
    run_script.add_argument('--rows', type=_parse_rows, metavar='START[:END]', help='仅运行 JSON 脚本中指定的行，含首尾')
    run_script.set_defaults(handler=_run_script)
    validate_script = script_commands.add_parser('validate', help='校验脚本并输出 JSON')
    validate_script.add_argument('path', help='JSON 或 脚本路径')
    validate_script.set_defaults(handler=_validate_script)
    inspect_route = script_commands.add_parser('inspect-zeustool-route', help='离线查看 ZeusTool 脚本的坐标路线')
    inspect_route.add_argument('path', type=Path, help='ZeusTool 脚本文本')
    route_check = inspect_route.add_mutually_exclusive_group()
    route_check.add_argument('--check-mojin', type=int, metavar='SEGMENT',
                             help='用摸金导航网格校验指定路线段，从 1 开始编号')
    route_check.add_argument('--check-map', type=int, metavar='MAP_ID',
                             help='用指定地图校验各坐标段的几何连通性，保留门和终点标记')
    inspect_route.set_defaults(handler=_inspect_zeustool_route)
    from .core.action_parameters import SCREEN_SEQUENCES

    import_screen = script_commands.add_parser('import-zeustool-screen', help='离线查看或校准导出 ZeusTool 屏幕预设')
    import_screen.add_argument('path', type=Path, help='ZeusTool 屏幕预设 JSON')
    import_screen.add_argument('--preset', help='源预设的完整名称')
    import_screen.add_argument('--sequence', choices=SCREEN_SEQUENCES, help='要查看或导出的源坐标序列')
    import_screen.add_argument('--client-frame', type=int, nargs=4, metavar=('X', 'Y', 'WIDTH', 'HEIGHT'),
                               help='源坐标系中的客户区原点、宽度和高度')
    import_screen.add_argument('--wait-ms', type=int, metavar='MS', help='导出时相邻点击之间的等待时间（毫秒）')
    import_screen.add_argument('--output', type=Path, help='保存到指定的 MacroFlow 脚本 JSON；省略时只预览')
    import_screen.set_defaults(handler=_import_zeustool_screen)
    detect_image = script_commands.add_parser('detect-image', help='在截图文件中离线查找图像模板')
    detect_image.add_argument('frame', type=Path, help='截图文件')
    detect_image.add_argument('template', type=Path, help='模板图片文件')
    detect_image.add_argument('--region', nargs=4, type=int, metavar=('LEFT', 'TOP', 'WIDTH', 'HEIGHT'),
                              help='截图像素坐标中的搜索区域')
    detect_image.add_argument('--threshold', type=float, default=0.85, help='匹配阈值，默认 0.85')
    detect_image.add_argument('--scale', type=float, default=1.0, help='模板缩放比例，默认 1.0')
    detect_image.add_argument('--all', dest='all_matches', action='store_true',
                              help='返回全部匹配，默认只返回最佳匹配')
    detect_image.set_defaults(handler=_detect_image)
    detect_color = script_commands.add_parser('detect-color', help='读取图片文件中单个像素的颜色')
    detect_color.add_argument('image', type=Path, help='图片文件')
    detect_color.add_argument('x', type=int, help='从 0 开始的列坐标')
    detect_color.add_argument('y', type=int, help='从 0 开始的行坐标')
    detect_color.set_defaults(handler=_detect_color)
    action = commands.add_parser('action', help='动作命令')
    action_commands = action.add_subparsers(dest='action_command', required=True)
    list_actions = action_commands.add_parser('list', help='输出动作目录 JSON')
    list_actions.add_argument('--json', action='store_true', help='以 JSON 输出（默认）')
    list_actions.set_defaults(handler=_list_actions)
    run_action = action_commands.add_parser('run', help='运行一个 JSON 动作')
    run_action.add_argument('action_json', metavar='JSON', help='动作 JSON 对象')
    _script_run_options(run_action)
    run_action.set_defaults(handler=_run_action)
    from .cli_diagnostics import add_action_diagnostics

    add_action_diagnostics(action_commands, _positive_int)
    mojin = commands.add_parser('mojin', help='摸金战场命令')
    mojin_commands = mojin.add_subparsers(dest='mojin_command', required=True)
    mojin_commands.add_parser('position', help='只读采集当前落地坐标并输出 JSON').set_defaults(handler=_mojin_position)
    mojin_replay = mojin_commands.add_parser('inspect-replay', help='离线查看回放的停留点和断点')
    mojin_replay.add_argument('path', type=Path, nargs='?', metavar='FILE', help='省略时读取最近一局摸金回放')
    mojin_replay.add_argument('--min-stop', type=_positive_seconds, default=3, metavar='SECONDS',
                              help='最短停留秒数，默认 3')
    mojin_replay.add_argument('--radius', type=float, default=12, metavar='UNITS', help='三维停留半径，默认 12')
    mojin_replay.set_defaults(handler=_mojin_inspect_replay)
    mojin_import = mojin_commands.add_parser('import-route', help='离线校验并导入 ZeusTool 路线图节点')
    mojin_import.add_argument('path', type=Path, help='ZeusTool 路线图脚本文本或 .ls2 队列')
    mojin_import.add_argument('--row', type=int, metavar='N', help='.ls2 队列的行号，从 1 开始')
    route_start = mojin_import.add_mutually_exclusive_group()
    route_start.add_argument('--from-node', type=int, metavar='N', help='从起点按原图边权规划步行路线')
    route_start.add_argument('--from-position', type=float, nargs=3, metavar=('X', 'Y', 'Z'),
                             help='从输入坐标接入最近可走的路线图节点')
    route_start.add_argument('--from-replay', type=Path, metavar='FILE', help='从摸金战斗回放的采样坐标规划路线')
    mojin_import.add_argument('--replay-time', type=float, metavar='SECONDS',
                              help='使用回放中不晚于指定秒数的最后一条采样。省略时使用回放末点')
    mojin_import.add_argument('--node', type=int, action='append', default=[],
                              help='按顺序选择节点编号。有终点坐标时均为途经点，无终点坐标时可省略并使用脚本目标')
    mojin_import.add_argument('--to-position', type=float, nargs=3, metavar=('X', 'Y', 'Z'),
                              help='从最近可走的图节点接到指定终点坐标')
    mojin_import.add_argument('--compact', action='store_true', help='只省略通过 NavMesh 校验的直线路段中间点')
    mojin_import.add_argument('--output', type=Path, help='保存到指定的 MacroFlow 路线 JSON；省略时只预览')
    mojin_import.set_defaults(handler=_mojin_import_route)
    from .cli_desktop import add_desktop_commands
    from .cli_documents import add_document_commands
    from .cli_interval import add_interval_commands
    from .cli_logs import add_log_commands
    from .cli_settings import add_settings_commands

    add_document_commands(commands, _run_script, _script_run_options)
    add_desktop_commands(commands, _command_workflow_lock)
    add_settings_commands(commands, _command_workflow_lock)
    add_interval_commands(commands, _command_workflow_lock, _positive_seconds, _play_command,
                          _print_playback_event)
    from .cli_game_pages import add_game_page_commands

    add_game_page_commands(commands)
    add_log_commands(commands)
    return _run_command(parser.parse_args(argv))


if __name__ == '__main__':
    if sys.argv[1:2] == ['--watchdog']:
        raise SystemExit(main())

    from .core.native_crash_report import native_crash_report

    with native_crash_report('cli'):
        raise SystemExit(main())
