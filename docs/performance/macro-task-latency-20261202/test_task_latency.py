"""Real service Thread/Event probes. No input, protocol, AppContext init or widgets.

Only MacroPlayer.reset's input_dispatcher lookup is isolated for all workloads.
Script/workflow adapter probes additionally replace the business runner with the
same pure computation; their measurements are NOT real script/workflow execution.
"""
from __future__ import annotations
from contextlib import ExitStack
import copy
import cProfile
import hashlib
import io
import json
import os
from pathlib import Path
import pstats
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import psutil
from macroflow.core import storage
from macroflow.core.models import MacroScript, Workflow
from macroflow.execution.player import core as player_core
from macroflow.execution.recovery import WorkflowSupervisor
from macroflow.services.playback import PlaybackService
from macroflow.services.guards import GuardService, Guard
from macroflow.services.interval_plugins import IntervalPluginService
from macroflow.services.recovery import RecoveryService
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.workflow_run_state import WorkflowRunState

from run_benchmark import ROOT, OUT, WORKLOADS, manifest


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def must_wait(event):
    if not event.wait(5):
        raise AssertionError('bounded event handshake timed out')


def compute():
    return sum((i * i) % 65521 for i in range(4096))


class Trace:
    def __init__(self):
        self.started = time.perf_counter_ns()
        self.owner = threading.get_ident()
        self.rows = []
        self.lock = threading.Lock()

    def add(self, name, **value):
        with self.lock:
            self.rows.append(dict(name=name, at_ns=time.perf_counter_ns() - self.started,
                thread='owner' if threading.get_ident() == self.owner else 'worker', **value))

    def stamp(self, name):
        return next(row['at_ns'] for row in self.rows if row['name'] == name)


def context_shell(service, trace):
    """Same unbound-context pattern as test_plugin_stop_isolation, no AppContext init."""
    interval = IntervalPluginService(
        {'interval_condition_plugins': [{'id': str(i), 'name': f'probe-{i}', 'enabled': True}
                                        for i in range(8)]},
        save_settings=lambda: None, recognize=lambda _: False, perform=lambda *args: False,
        busy=lambda: service.running, on_state=lambda: trace.add('interval_disarmed'))
    recovery = RecoveryService(service, command=lambda: [], restart=lambda *args: False)
    context = SimpleNamespace(playback=service, recovery=recovery, interval_plugins=interval,
        playbackEvent=SimpleNamespace(emit=lambda event: trace.add('context_' + event['kind'])),
        statusChanged=SimpleNamespace(emit=lambda text: trace.add('context_status')),
        _pending_workflow_restart=0, workflow_session=None,
        _append_log=lambda text: trace.add('context_log', text=text))
    return context


def probe(name, directory):
    trace = Trace()
    entered, release, pause_seen = (threading.Event() for _ in range(3))
    events = []
    results = []
    guard = GuardService()
    guard.guards[:] = [Guard('a', {}), Guard('b', {})]
    def callback(event):
        events.append(dict(event))
        trace.add('event_' + event['kind'], running=service.running,
                  **{key: event[key] for key in ('ok', 'stopped', 'paused') if key in event})
        if event['kind'] == 'finished':
            # Real guard collection cleanup, not the full AppContext event receiver.
            guard.clear()
            guard.paused = False
            trace.add('guard_cleared', remaining=len(guard.guards))
    service = PlaybackService(on_event=callback)
    service.set_guard_poll(None, lambda value: setattr(guard, 'paused', value))
    cancel = name in ('background_cancel', 'background_pause_cancel') or name.startswith('context_stop_')
    paused = 'pause_' in name
    def job(*args, **kwargs):
        trace.add('worker_enter')
        entered.set()
        must_wait(release)
        if paused:
            trace.add('worker_pause_observed', paused=service.paused)
            assert service.paused
            pause_seen.set()
            service.wait_while_paused()
            trace.add('worker_resumed')
        if cancel:
            must_wait(service.player.stop_event)
            trace.add('worker_cancel_observed')
        if name == 'background_fail':
            raise ValueError('task latency diagnostic failure')
        results.append(compute())
        trace.add('worker_return')
        return {'ok': True}

    snapshot = json.loads((ROOT / 'workflows/20261116_001542.json').read_text(encoding='utf-8-sig'))
    context = context_shell(service, trace) if name.startswith('context_stop_') else None
    supervisor = None
    if name == 'context_stop_recovery_snapshot':
        supervisor = WorkflowSupervisor(directory / 'recovery.json', ['PROBE'], worker=service,
            detector=lambda: None, capture=lambda: None, paused=lambda: False,
            snapshot=lambda: copy.deepcopy(snapshot), stop=lambda: None, ready=lambda: None)
        # Do not start the health monitor/watchdog. This probe owns only a fresh
        # temp snapshot and measures real cancel persistence with an unstarted thread.
        supervisor._save(force=True)
        context.recovery._supervisor = supervisor
    process = psutil.Process()
    rss_before = process.memory_info().rss
    cpu = time.process_time_ns()
    wall = time.perf_counter_ns()
    with ExitStack() as patches:
        patches.enter_context(patch.object(player_core, 'input_dispatcher', lambda: None))
        patches.enter_context(patch.object(storage, 'BASE_DIR', directory))
        if name == 'script_adapter_complete':
            patches.enter_context(patch.object(service.player, 'play', job))
            start = lambda: service.start_script(MacroScript(name='probe', actions=[]),
                                                 activate_target=False)
        elif name == 'workflow_adapter_complete':
            patches.enter_context(patch('macroflow.services.workflow.run_workflow', job))
            start = lambda: service.start_workflow(Workflow(name='probe', steps=[]), activate_target=False)
        else:
            start = lambda: service.start_background_job(job, label='probe')
        try:
            trace.add('start_request')
            assert start()
            trace.add('start_return')
            must_wait(entered)
            assert service.running
            trace.add('busy_request')
            assert not service.start_background_job(lambda: None, label='rejected')
            trace.add('busy_return')
            if paused:
                service.pause()
                trace.add('pause_return')
            release.set()
            if paused:
                must_wait(pause_seen)
                if not cancel:
                    service.resume()
                    trace.add('resume_return')
            if cancel:
                trace.add('stop_request')
                if context is None:
                    service.stop()
                else:
                    AppContext.stop(context)
                    assert all(not plugin.armed for plugin in context.interval_plugins._plugins)
                trace.add('stop_return')
            assert service.wait(5), 'worker did not fully exit within the bounded wait'
            trace.add('worker_settled', running=service.running, finished=service._finished.is_set())
        finally:
            release.set()
            service.stop(wait=True)
    wall = time.perf_counter_ns() - wall
    cpu = time.process_time_ns() - cpu
    info = process.memory_info()
    finished = [event for event in events if event['kind'] == 'finished']
    assert len(finished) == 1, events
    assert not service.running and not guard.guards and not guard.paused
    assert finished[0]['ok'] is (not cancel and name != 'background_fail')
    assert len([event for event in events if event['kind'] == 'busy']) == 1
    if name == 'background_fail':
        assert service.last_error == 'task latency diagnostic failure'
        saved = json.loads(Path(finished[0]['diagnostic_path']).read_text(encoding='utf-8'))
        assert saved['failure']['error_type'] == 'ValueError'
    elif name == 'background_pause_cancel':
        assert results == []  # Real wait_while_paused raises PlaybackStopped before compute.
    else:
        assert results == [compute()]
    if supervisor is not None:
        saved = json.loads(supervisor.path.read_text(encoding='utf-8'))
        assert saved['phase'] == 'cancelled' and saved['workflow'] == snapshot
        assert supervisor.path.with_suffix('.cancel').exists()
        assert context.recovery._supervisor is None
    metrics = dict(start_return_ns=trace.stamp('start_return') - trace.stamp('start_request'),
        worker_enter_ns=trace.stamp('worker_enter') - trace.stamp('start_request'),
        busy_return_ns=trace.stamp('busy_return') - trace.stamp('busy_request'))
    if cancel:
        metrics.update(stop_return_ns=trace.stamp('stop_return') - trace.stamp('stop_request'),
            stop_settled_ns=trace.stamp('worker_settled') - trace.stamp('stop_request'))
    sequence = [{k: v for k, v in row.items() if k != 'at_ns'} for row in trace.rows]
    return dict(workload=name, wall_ns=wall, cpu_ns=cpu, rss_before=rss_before, rss_after=info.rss,
        process_peak_wset=info.peak_wset, metrics=metrics, events=trace.rows,
        sequence_sha256=digest(sequence), output_sha256=digest(results))


class Measurement(unittest.TestCase):
    def test_round(self):
        raw = Path(os.environ['TASK_LATENCY_RAW'])
        index = int(os.environ['TASK_LATENCY_INDEX'])
        mode = os.environ['TASK_LATENCY_MODE']
        original = manifest()
        rows = []
        for name in WORKLOADS:
            directory = OUT / mode / f'data-{index}' / name
            directory.mkdir(parents=True, exist_ok=True)
            if mode == 'profile':
                # CPython 3.13's cProfile monitoring tool cannot have concurrent
                # profilers. Use separate passes, never owner+worker at once.
                owner = cProfile.Profile()
                row = owner.runcall(probe, name, directory)
                profiles = [('owner', owner)]
                original_run = PlaybackService._run_job
                def profiled_run(service, *args):
                    profiler = cProfile.Profile()
                    try:
                        return profiler.runcall(original_run, service, *args)
                    finally:
                        profiles.append(('worker', profiler))
                with patch.object(PlaybackService, '_run_job', profiled_run):
                    probe(name, directory)
                for role, profile in profiles:
                    stream = io.StringIO()
                    pstats.Stats(profile, stream=stream).strip_dirs().sort_stats('cumulative').print_stats(25)
                    (raw.parent / f'{name}-{role}.txt').write_text(stream.getvalue(), encoding='utf-8')
            else:
                row = probe(name, directory)
            rows.append(row)
        self.assertEqual(original, manifest(), 'source changed within measurement')
        raw.write_text(json.dumps(dict(nonce=os.environ['TASK_LATENCY_NONCE'], index=index,
            source_manifest=original, mode=mode, python=os.sys.version, psutil=psutil.__version__,
            rows=rows), ensure_ascii=False, indent=2), encoding='utf-8')


class LifecycleContracts(unittest.TestCase):
    def test_real_worker_pending_cleanup_blocks_restart_and_stale_token(self):
        from PySide6.QtCore import QCoreApplication, QObject, Signal, Slot, Qt
        import shiboken6
        owned = QCoreApplication.instance() is None
        app = QCoreApplication([]) if owned else QCoreApplication.instance()
        state = WorkflowRunState()
        cleanup_entered, cleanup_release, entered = (threading.Event() for _ in range(3))
        job_release = threading.Event()
        delivered = []
        workflow = Workflow(name='contract', steps=[])
        class Bridge(QObject):
            event = Signal(dict)
            @Slot(dict)
            def receive(self, event):
                self_owner.assertEqual(threading.get_ident(), owner)
                state.apply(event, id(workflow))
                delivered.append(event)
        self_owner = self
        owner = threading.get_ident()
        bridge = Bridge()
        bridge.event.connect(bridge.receive, Qt.ConnectionType.QueuedConnection)
        guard = GuardService()
        guard.guards[:] = [Guard('pending', {})]
        def callback(event):
            bridge.event.emit(event)
            if event['kind'] == 'finished':
                cleanup_entered.set()
                must_wait(cleanup_release)
                guard.clear()
        service = PlaybackService(on_event=callback)
        def job(*args, **kwargs):
            entered.set()
            must_wait(job_release)
            return {'ok': True}
        try:
            with patch.object(player_core, 'input_dispatcher', lambda: None), \
                    patch('macroflow.services.workflow.run_workflow', job):
                self.assertTrue(service.start_workflow(workflow, activate_target=False))
                must_wait(entered)
                app.processEvents()
                old_run, old_generation = service.workflow_run, service.stop_generation
                self.assertEqual(state.phase, 'running')
                bridge.event.emit(dict(kind='workflow_stopping', workflow_id=id(workflow), workflow_run=old_run))
                service.stop()
                app.processEvents()
                self.assertEqual(state.phase, 'stopping')
                job_release.set()
                must_wait(cleanup_entered)
                app.processEvents()
                self.assertTrue(service.running)
                self.assertFalse(service.wait(0))
                self.assertFalse(state.settle(service.running))
                self.assertFalse(service.start_workflow(workflow, activate_target=False))
                self.assertFalse(service.start_workflow(workflow, restart_generation=old_generation))
                self.assertTrue(guard.guards)
                cleanup_release.set()
                self.assertTrue(service.wait(5))
                self.assertFalse(guard.guards)
                self.assertTrue(state.settle(service.running))
                self.assertEqual(state.phase, 'stopped')
                self.assertTrue(service.start_workflow(workflow, activate_target=False))
                self.assertTrue(service.wait(5))
                app.processEvents()
                self.assertEqual(state.phase, 'completed')
                old = next(event for event in delivered if event['kind'] == 'finished')
                self.assertFalse(state.apply(old, id(workflow)))
                self.assertEqual(state.phase, 'completed')
        finally:
            job_release.set()
            cleanup_release.set()
            service.stop(wait=True)
            app.processEvents()
            shiboken6.delete(bridge)
            if owned:
                shiboken6.delete(app)

    def test_context_stop_can_wait_on_real_optional_service_lock(self):
        from macroflow.services.forever_land import ForeverLandService
        trace = Trace()
        service = PlaybackService()
        context = context_shell(service, trace)
        # Exercise the owning stop method, not its constructor, listener or protocol.
        optional = ForeverLandService.__new__(ForeverLandService)
        optional.lock = threading.RLock()
        optional.generation = 0
        optional.client = SimpleNamespace(stop=threading.Event().set)
        context.forever_land_service = optional
        before_optional, returned = threading.Event(), threading.Event()
        context.interval_plugins.on_state = before_optional.set
        failures = []
        def stopping():
            try:
                AppContext.stop(context)
            except BaseException as exc:
                failures.append(exc)
            finally:
                returned.set()
        optional.lock.acquire()
        thread = threading.Thread(target=stopping)
        try:
            thread.start()
            must_wait(before_optional)
            self.assertFalse(returned.is_set())
            self.assertEqual(service.stop_generation, 1)
        finally:
            optional.lock.release()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(failures, [])
        self.assertTrue(returned.is_set())
        self.assertFalse(optional.running)
